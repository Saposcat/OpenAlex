# Saposcat/OpenAlex

OpenAlex data for a study of whether AI tools change the size and makeup of research teams.
Pulled a little each day within OpenAlex's free $1/day key budget, by `pull_panel.py`.

## What gets pulled
1. **Stage 1, aggregates:** for each of the 26 OpenAlex fields and each year (2015 on) and quarter,
   the number of journal articles by number of authors, and by every field the articles are tagged with.
   `data/stage1/authors_dist_{year,quarter}.csv.gz`, `data/stage1/field_mixing_{year,quarter}.csv.gz`.
2. **Stage 2, seed papers:** a reproducible random sample (seed 42) of 10,000 articles per field
   and year, 2019 to 2021: 780,000 papers. `data/stage2/field{ID}_{YEAR}_{works,authorships}.csv.gz`.
3. **Stage 3, author panel:** 2,000 random authors per field drawn from the seed papers
   (`state/authors_sample.csv`), with all their works from 2015 on.
   `data/stage3/batch{NNNN}_{works,authorships}.csv.gz`, 100 authors per batch.

Works files: one row per work (ids, date, type, language, number of authorships, primary topic,
subfield, field, domain, all tagged fields, citations, distinct countries and institutions).
Authorships files: one row per work and author (author id, position, corresponding flag,
institution ids, countries). Ids are OpenAlex short ids (W..., A..., I..., field numbers).

## Running
- Needs Python 3 (standard library only), network access to api.openalex.org, and the key in
  the environment variable `OPENALEX_API_KEY`. The script never prints the key.
- `python3 pull_panel.py --git-commit-every 15` runs until the day's budget is used, committing
  and pushing every 15 minutes and at the end. Rerun after midnight UTC and it carries on.
- `python3 pull_panel.py --test` makes a few calls per stage into `test/` (ignored by git).
- `python3 pull_panel.py --progress` prints `progress.json`.

## Resuming and progress
- `state/checkpoint.json` records finished strata, the page reached in each stage 2 stratum,
  and the batch and cursor reached in stage 3. Every page saves it.
- On a budget 429 the script saves and exits 0 with status `paused_budget`.
- `progress.json`: overall % (stages weighted by estimated calls; stage 3's size is a guess
  until it runs), each stage's done and target, calls and estimated dollars used today (UTC).

## Known limits
- A crash between writing a page and saving the checkpoint can repeat that page: drop duplicate
  rows by work id (and work id + author id) before analysis.
- OpenAlex list responses may cut very long author lists; `n_authorships` is the count returned.
- Field labels come from OpenAlex's topic classifier, which can change between snapshots.
- Costs and limits were taken from OpenAlex's docs on 2026-12-12: list and group_by calls
  $0.0001 each, free key $1/day, reset at midnight UTC, 30 requests a second.
