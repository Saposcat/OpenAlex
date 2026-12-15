#!/usr/bin/env python3
"""Resumable, budget-aware OpenAlex pull for the AI and research team size study.

Standard library only. Reads the API key from OPENALEX_API_KEY and never prints it.
Run it from the repo root; all state lives in the repo so a fresh session can resume:

  state/checkpoint.json   where each stage stopped
  state/fields.json       the 26 OpenAlex fields
  state/authors_sample.csv  stage 3 author draw (made once stage 2 is done)
  data/stage1/...         aggregates by field and year or quarter
  data/stage2/...         seed paper sample, gzipped CSV per field-year
  data/stage3/...         author histories, gzipped CSV per batch of 100 authors
  progress.json           % done, calls and dollars today, status

Stages
  1. Aggregates: works by authors_count, and by tagged field (mixing), for each
     field x year (2015..now) and field x quarter. type:article.
  2. Seed papers: sample=10000, seed=42 per field x year 2019-2021, 100 per page.
  3. Author panel: 2,000 random authors per field from stage 2; all their works
     from 2015 on, 100 author ids per filter, cursor paging.

On the daily budget 429 it saves and exits with code 0 (status paused_budget).
Re-run after the budget resets (midnight UTC) and it carries on.

Usage:
  python3 pull_panel.py                      # run until done or out of budget
  python3 pull_panel.py --test               # a few calls per stage, writes to test/
  python3 pull_panel.py --git-commit-every 15  # also commit+push every 15 minutes
  python3 pull_panel.py --progress           # just print progress.json
"""
import argparse, csv, gzip, io, json, os, random, subprocess, sys, time
import http.client, urllib.error, urllib.parse, urllib.request
from datetime import date, datetime, timezone

BASE = "https://api.openalex.org"
UA = "research-extract/0.2 (team-size study)"
COST_PER_CALL = 0.0001  # list and group_by, per OpenAlex docs (Dec 2026)
START_YEAR = 2015
SEED_YEARS = [2019, 2020, 2021]
SEED_SAMPLE = 10000
AUTHORS_PER_FIELD = 2000
AUTHOR_BATCH = 100
TYPE_FILTER = "type:article"
SELECT = ("id,publication_date,publication_year,type,language,authorships,"
          "primary_topic,topics,cited_by_count,countries_distinct_count,institutions_distinct_count")
# rough call estimates used only to weight overall % done
EST_CALLS = {"stage1": 3500, "stage2": 7800, "stage3": 25000}

ROOT = os.getcwd()
P = lambda *a: os.path.join(ROOT, *a)


class BudgetExhausted(Exception):
    pass


class Api:
    def __init__(self, key):
        self.key = key
        self.calls = 0
        self.remaining_usd = None
        self.resets_at = None

    def get(self, path, params):
        q = dict(params)
        url = BASE + path + "?" + urllib.parse.urlencode(q, safe=":,|*")
        for attempt in range(8):
            try:
                hdrs = {"User-Agent": UA}
                if self.key:
                    hdrs["Authorization"] = "Bearer " + self.key
                req = urllib.request.Request(url, headers=hdrs)
                with urllib.request.urlopen(req, timeout=90) as r:
                    self.calls += 1
                    rem = r.headers.get("X-RateLimit-Remaining")
                    if rem is not None:
                        self.remaining_usd = rem
                    return json.load(r)
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:800]
                if e.code == 429:
                    try:
                        reason = json.loads(body).get("reason", "")
                    except ValueError:
                        reason = ""
                    if reason == "daily_budget" or "budget" in body.lower():
                        raise BudgetExhausted(body)
                    time.sleep(float(e.headers.get("Retry-After", "1")) + 0.5)
                    continue
                if e.code >= 500:
                    time.sleep(2 ** min(attempt, 5)); continue
                # 4xx other than 429: show the error (never the key) and stop
                safe_url = BASE + path + "?" + urllib.parse.urlencode(params, safe=":,|*")
                sys.exit(f"HTTP {e.code} for {safe_url}\n{body}")
            except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError):
                time.sleep(2 ** min(attempt, 5))
        sys.exit("OpenAlex kept failing; state is saved, rerun later.")

    def rate_status(self):
        try:
            d = self.get("/rate-limit", {})
            rl = d.get("rate_limit", {})
            self.remaining_usd = rl.get("daily_remaining_usd", self.remaining_usd)
            self.resets_at = rl.get("resets_at")
        except SystemExit:
            pass


def load_json(path, default):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def tail(url):
    return str(url).rstrip("/").split("/")[-1] if url else ""


def append_gz(path, header, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with gzip.open(path, "at", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(header)
        w.writerows(rows)


WORK_HDR = ["work_id", "publication_date", "publication_year", "type", "language", "n_authorships",
            "primary_topic_id", "primary_subfield_id", "primary_field_id", "primary_domain_id",
            "topic_field_ids", "cited_by_count", "countries_distinct_count", "institutions_distinct_count"]
AUTH_HDR = ["work_id", "author_id", "author_position", "is_corresponding", "institution_ids", "countries"]


def flatten(works):
    wrows, arows = [], []
    for w in works:
        wid = tail(w.get("id"))
        pt = w.get("primary_topic") or {}
        auths = w.get("authorships") or []
        tf = sorted({tail((t.get("field") or {}).get("id")) for t in (w.get("topics") or [])} - {""})
        wrows.append([wid, w.get("publication_date"), w.get("publication_year"), w.get("type"), w.get("language"),
                      len(auths), tail(pt.get("id")), tail((pt.get("subfield") or {}).get("id")),
                      tail((pt.get("field") or {}).get("id")), tail((pt.get("domain") or {}).get("id")),
                      "|".join(tf), w.get("cited_by_count"), w.get("countries_distinct_count"),
                      w.get("institutions_distinct_count")])
        for a in auths:
            arows.append([wid, tail((a.get("author") or {}).get("id")), a.get("author_position"),
                          a.get("is_corresponding"),
                          "|".join(tail(i.get("id")) for i in (a.get("institutions") or []) if i.get("id")),
                          "|".join(a.get("countries") or [])])
    return wrows, arows


def periods():
    today = date.today().isoformat()
    out = []
    for y in range(START_YEAR, date.today().year + 1):
        out.append((str(y), f"from_publication_date:{y}-01-01,to_publication_date:{y}-12-31"))
    for y in range(START_YEAR, date.today().year + 1):
        for q, (a, b) in enumerate([("01-01", "03-31"), ("04-01", "06-30"), ("07-01", "09-30"), ("10-01", "12-31")], 1):
            if f"{y}-{a}" <= today:
                out.append((f"{y}Q{q}", f"from_publication_date:{y}-{a},to_publication_date:{y}-{b}"))
    return out


class Runner:
    def __init__(self, api, test=False, commit_every=None):
        self.api = api
        self.test = test
        self.out = "test" if test else "data"
        self.cp_path = P("state", "checkpoint_test.json" if test else "checkpoint.json")
        self.cp = load_json(self.cp_path, {"stage1_done": [], "stage2": {}, "stage3_batch": 0, "stage3_cursor": "*",
                                           "stage3_authors_done": 0, "calls_by_day": {}})
        self.commit_every = commit_every
        self.last_commit = time.time()
        self.t0 = time.time()
        self.calls_at_start = 0

    # ---------- bookkeeping ----------
    def save(self, status="running"):
        day = datetime.now(timezone.utc).date().isoformat()
        byday = self.cp.setdefault("calls_by_day", {})
        byday[day] = byday.get(day, 0) + (self.api.calls - self.calls_at_start)
        self.calls_at_start = self.api.calls
        save_json(self.cp_path, self.cp)
        if not self.test:
            self.write_progress(status)
        if self.commit_every and time.time() - self.last_commit > self.commit_every * 60:
            git_commit(f"pull progress {datetime.now(timezone.utc):%Y-%m-%d %H:%M}Z")
            self.last_commit = time.time()

    def fields(self):
        path = P("state", "fields.json")
        f = load_json(path, None)
        if f is None:
            d = self.api.get("/fields", {"per_page": 200})
            f = [{"id": tail(x["id"]), "name": x["display_name"]} for x in d["results"]]
            save_json(path, f)
        return f

    def write_progress(self, status):
        fields = load_json(P("state", "fields.json"), [])
        n_fields = len(fields) or 26
        s1_total = n_fields * len(periods())
        s1_done = len(self.cp["stage1_done"])
        s2_total = n_fields * len(SEED_YEARS) * (SEED_SAMPLE // 100)
        # a finished stratum counts as full even if the field had fewer works than the sample
        s2_done = sum((SEED_SAMPLE // 100) if v.get("done") else v.get("page", 0) for v in self.cp["stage2"].values())
        s3_total = n_fields * AUTHORS_PER_FIELD
        s3_done = self.cp.get("stage3_authors_done", 0)
        pct = lambda d, t: (min(d / t, 1.0) if t else 0.0)
        p1, p2, p3 = pct(s1_done, s1_total), pct(s2_done, s2_total), pct(s3_done, s3_total)
        overall = (p1 * EST_CALLS["stage1"] + p2 * EST_CALLS["stage2"] + p3 * EST_CALLS["stage3"]) / sum(EST_CALLS.values())
        day = datetime.now(timezone.utc).date().isoformat()
        calls_today = self.cp.get("calls_by_day", {}).get(day, 0)
        left_calls = sum(EST_CALLS.values()) * (1 - overall)
        prog = {
            "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "status": status,
            "overall_pct": round(100 * overall, 1),
            "stage1": {"done": s1_done, "target": s1_total, "pct": round(100 * p1, 1), "unit": "field-periods"},
            "stage2": {"done": s2_done * 100, "target": s2_total * 100, "pct": round(100 * p2, 1), "unit": "seed papers"},
            "stage3": {"done": s3_done, "target": s3_total, "pct": round(100 * p3, 1), "unit": "authors"},
            "calls_today_utc": calls_today,
            "usd_today_est": round(calls_today * COST_PER_CALL, 4),
            "api_remaining_today": self.api.remaining_usd,
            "est_days_left": round(left_calls / 9500, 1),
            "note": "overall_pct weights stages by estimated calls; stage 3 size is a guess until it runs",
        }
        save_json(P("progress.json"), prog)
        line = (f"[progress] {status}: overall {prog['overall_pct']}% | s1 {prog['stage1']['pct']}% "
                f"s2 {prog['stage2']['pct']}% s3 {prog['stage3']['pct']}% | calls today {calls_today} "
                f"(~${prog['usd_today_est']}) | ~{prog['est_days_left']} days left")
        print(line, flush=True)

    # ---------- stage 1 ----------
    def grouped(self, flt, group_by):
        out, cursor = [], "*"
        while cursor:
            d = self.api.get("/works", {"filter": flt, "group_by": group_by, "per_page": 200, "cursor": cursor})
            out.extend(d.get("group_by", []))
            cursor = (d.get("meta") or {}).get("next_cursor")
        return out

    def stage1(self):
        fields = self.fields()
        done = set(self.cp["stage1_done"])
        todo = [(f, p) for f in fields for p in periods()]
        if self.test:
            todo = todo[:2]
        for f, (plabel, pflt) in todo:
            key = f"{f['id']}|{plabel}"
            if key in done:
                continue
            base = f"{TYPE_FILTER},primary_topic.field.id:{f['id']},{pflt}"
            dist = self.grouped(base, "authors_count")
            mix = self.grouped(base, "topics.field.id")
            kind = "quarter" if "Q" in plabel else "year"
            append_gz(P(self.out, "stage1", f"authors_dist_{kind}.csv.gz"),
                      ["field_id", "field_name", "period", "authors_count", "works"],
                      [[f["id"], f["name"], plabel, g.get("key"), g.get("count")] for g in dist])
            append_gz(P(self.out, "stage1", f"field_mixing_{kind}.csv.gz"),
                      ["primary_field_id", "period", "tagged_field_id", "tagged_field_name", "works"],
                      [[f["id"], plabel, tail(g.get("key")), g.get("key_display_name"), g.get("count")] for g in mix])
            self.cp["stage1_done"].append(key)
            done.add(key)
            self.save()

    # ---------- stage 2 ----------
    def stage2(self):
        fields = self.fields()
        strata = [(f, y) for f in fields for y in SEED_YEARS]
        if self.test:
            strata = strata[:1]
        last_page = 2 if self.test else SEED_SAMPLE // 100
        for f, y in strata:
            key = f"{f['id']}|{y}"
            st = self.cp["stage2"].setdefault(key, {"page": 0, "done": False})
            while not st["done"]:
                page = st["page"] + 1
                d = self.api.get("/works", {
                    "filter": f"{TYPE_FILTER},primary_topic.field.id:{f['id']},publication_year:{y}",
                    "sample": SEED_SAMPLE, "seed": 42, "per_page": 100, "page": page, "select": SELECT})
                res = d.get("results", [])
                wrows, arows = flatten(res)
                stem = P(self.out, "stage2", f"field{f['id']}_{y}")
                append_gz(stem + "_works.csv.gz", WORK_HDR, wrows)
                append_gz(stem + "_authorships.csv.gz", AUTH_HDR, arows)
                st["page"] = page
                if not res or page >= last_page:
                    st["done"] = True
                self.save()

    # ---------- stage 3 ----------
    def draw_authors(self):
        path = P("state", "authors_sample.csv")
        if os.path.exists(path):
            with open(path) as f:
                return list(csv.DictReader(f))
        fields = self.fields()
        by_field = {f["id"]: {} for f in fields}
        for f in fields:
            for y in SEED_YEARS:
                p = P(self.out, "stage2", f"field{f['id']}_{y}_authorships.csv.gz")
                if not os.path.exists(p):
                    continue
                with gzip.open(p, "rt") as fh:
                    for r in csv.DictReader(fh):
                        if r["author_id"]:
                            by_field[f["id"]].setdefault(r["author_id"], None)
        rng = random.Random(42)
        rows, seen = [], set()
        n = 3 if self.test else AUTHORS_PER_FIELD
        for fid in sorted(by_field, key=lambda x: int(x) if x.isdigit() else x):
            pool = sorted(a for a in by_field[fid] if a not in seen)
            pick = rng.sample(pool, min(n, len(pool)))
            seen.update(pick)
            rows += [{"author_id": a, "seed_field_id": fid} for a in pick]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not self.test:
            with open(path, "w", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["author_id", "seed_field_id"]); w.writeheader(); w.writerows(rows)
        return rows

    def stage3(self):
        authors = self.draw_authors()
        batches = [authors[i:i + AUTHOR_BATCH] for i in range(0, len(authors), AUTHOR_BATCH)]
        if self.test:
            batches = batches[:1]
        b = self.cp.get("stage3_batch", 0)
        while b < len(batches):
            ids = "|".join(a["author_id"] for a in batches[b])
            cursor = self.cp.get("stage3_cursor", "*")
            pages = 0
            while cursor:
                d = self.api.get("/works", {"filter": f"authorships.author.id:{ids},from_publication_date:{START_YEAR}-01-01",
                                            "per_page": 100, "cursor": cursor, "select": SELECT})
                wrows, arows = flatten(d.get("results", []))
                stem = P(self.out, "stage3", f"batch{b:04d}")
                append_gz(stem + "_works.csv.gz", WORK_HDR, wrows)
                append_gz(stem + "_authorships.csv.gz", AUTH_HDR, arows)
                cursor = (d.get("meta") or {}).get("next_cursor")
                self.cp["stage3_cursor"] = cursor or "*"
                pages += 1
                if self.test and pages >= 2:
                    cursor = None
                if cursor:
                    self.save()
            b += 1
            self.cp["stage3_batch"] = b
            self.cp["stage3_cursor"] = "*"
            self.cp["stage3_authors_done"] = min(b * AUTHOR_BATCH, len(authors))
            self.save()

    def run(self):
        self.api.rate_status()
        try:
            self.stage1()
            self.stage2()
            self.stage3()
        except BudgetExhausted:
            self.save("paused_budget")
            print("Daily OpenAlex budget used up; state saved. Rerun after midnight UTC.")
            return "paused_budget"
        self.save("done")
        print("All stages done.")
        return "done"


def git_commit(msg):
    try:
        subprocess.run(["git", "add", "-A", "data", "state", "progress.json"], check=True)
        r = subprocess.run(["git", "diff", "--cached", "--quiet"])
        if r.returncode != 0:
            subprocess.run(["git", "commit", "-q", "-m", msg], check=True)
            subprocess.run(["git", "push", "-q", "origin", "HEAD"], check=True)
    except subprocess.CalledProcessError as e:
        print("git commit/push failed:", e, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--git-commit-every", type=float, default=None, help="minutes between commit+push")
    ap.add_argument("--progress", action="store_true")
    a = ap.parse_args()
    if a.progress:
        print(json.dumps(load_json(P("progress.json"), {}), indent=1)); return
    key = os.environ.get("OPENALEX_API_KEY")
    if not key:
        sys.exit("OPENALEX_API_KEY is not set.")
    r = Runner(Api(key), test=a.test, commit_every=a.git_commit_every)
    status = r.run()
    if a.git_commit_every and not a.test:
        git_commit(f"pull {status} {datetime.now(timezone.utc):%Y-%m-%d %H:%M}Z")


if __name__ == "__main__":
    main()
