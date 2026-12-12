# Prompt for each daily run

Run the daily OpenAlex pull in this repo (Saposcat/OpenAlex).

1. Check that OPENALEX_API_KEY is set. Never print it, and never write it to a file, commit or message.
2. Read progress.json. If its status is "done", say so in one line and stop.
3. If this is the first run (no state/checkpoint.json yet), run `python3 pull_panel.py --test`
   first and check the rows in test/ look sensible. Fix any bug, commit the fix with a short
   message, then go on.
4. Run `python3 pull_panel.py --git-commit-every 15`. It stops by itself when the daily budget
   is used up and commits and pushes the data, state and progress.json.
5. If it stops with an error other than the budget, fix the cause in pull_panel.py if it is a
   bug, note it in CHANGELOG.md, commit, and run it again. If you can't fix it, commit what
   exists and report the error (without the key).
6. Make sure everything is committed and pushed. End with the last [progress] line, the
   overall % done, and whether the pull is done.
