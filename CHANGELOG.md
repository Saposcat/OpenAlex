# Changelog
- 2026-12-12: first version of pull_panel.py (tested offline against a fake API only).
- 2026-12-12: send the API key as an Authorization: Bearer header instead of an api_key URL parameter (keeps it out of URLs and works with proxy-injected credentials).
- 2026-12-13: retry on connection resets, incomplete reads and bad JSON (ConnectionResetError crashed a run mid-stage 2).
- 2026-12-14: progress.json counted finished stage-2 strata by pages fetched, so fields with fewer works than the sample kept stage 2 stuck at 99.5%; finished strata now count as complete.
