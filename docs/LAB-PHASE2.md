# Hands-on lab: the reviewer agent (Phase 2, Windows)

You will install Google ADK, run the tests, see the trap set, and watch the reviewer work in the app. Phase 1 must already run: Docker Desktop up, the coffee data seeded, your `.env` working.

Every command runs in PowerShell, in `backend`, with the virtual environment active.

## Step 1. Install ADK
```powershell
pip install -r requirements-reviewer.txt
python -c "import google.adk; print(google.adk.__version__)"
```
You should see a version number such as `2.16.1`. ADK needs Python 3.11 or newer.

## Step 2. Run the reviewer tests
```powershell
python -m pytest tests/test_reviewer.py -v
```
Expect 12 passed. No key is used. A fake model plays Gemini, so you can read exactly what the auditor and judge are sent.

Then the whole suite, with the database up:
```powershell
$env:DATACHAT_PG_TEST="1"; python -m pytest -q
```
Expect 190 passed.

## Step 3. Meet the trap set (no model)
```powershell
docker compose up -d
python -m eval.review_traps --check
```
Each case has a wrong SQL ("bad") and a correct one ("good"). Look at the first number of each pair. Revenue is 73168.41 for the wrong one and 64716.36 for the right one. Both are valid SELECTs, so the validator accepts both. Only a reader who knows the definition can tell them apart.

## Step 4. Ask the real reviewer
```powershell
python -m eval.review_traps
```
This makes about 38 Gemini calls (two per SQL). On the free tier you may hit a per-minute limit. A row marked REVIEWER ERROR means the call failed, not that the reviewer disagreed. Wait a minute and run it again, or use a lighter model with `--model`.

At the end you get a line like `caught 6/8 bad answers; false alarms on 1/11 good answers`. Your numbers will differ from mine. They will also differ between runs. Treat them as a measurement of these 19 cases only.

## Step 5. Turn it on in the app
Add one line to `backend/.env`:
```
DATACHAT_REVIEWER=on
```
Restart the backend, open `http://localhost:3000/?db=coffee`, and ask:

1. What was our total revenue?
2. How many units did we sell?
3. How many active subscriptions are there?

Open the trace under each answer. A step called "Second opinion" appears after "Execute". Green means the reviewer agreed. An amber step means it doubted the answer, and the reason shows in the warnings.

## Step 6. Read the log
In the backend window, find lines with `reviewer_verdict`. They hold the verdict and a count. They never hold your question or the SQL.

## Step 7. Turn it off
Set `DATACHAT_REVIEWER=off` and restart. The app behaves exactly as in Phase 1.

## What is real, and what is not yet

| Part | State |
|---|---|
| ADK workflow (auditor then judge) | Built; tested with a fake model |
| Fail-open, one revision, no loop | Built and tested |
| Live Gemini through ADK | Run by the owner: trap set and one app question |
| Trap-set result (16 Dec 2026) | 8 of 8 wrong flagged, 0 of 11 correct flagged. Small, author-written set |
| Revise path inside the app | Tested offline only |
| ADK dev UI and ADK evaluation | Not used |
