# ADR 0002: A reviewer agent built with Google ADK (Phase 2)

Status: accepted. Date: December 2026.

## Context
The guards in `validate.py` catch the mistakes we thought of: double counting, `SUM(DISTINCT)`, hidden columns, invented names. A model can still write SQL that is valid and safe but wrong in meaning. Examples: revenue that includes refunded payments, "units sold" that ignores order status, a missing month filter. No rule in the validator can see these, because the SQL is legal.

## Decision
After a query runs, a second set of agents reads the question, the SQL, the business definitions that applied, and a small summary of the result. It answers "approve" or "revise". On "revise" the pipeline asks the SQL writer once more, with the reviewer's reason as feedback. The new SQL goes through the same guards. It is not reviewed again.

The reviewer is a Google ADK `Workflow` with two agents:

| Agent | Job | Output |
|---|---|---|
| auditor | Walks a six-line checklist: definition, filter, grain, double counting, result, anything else | Short text saved in session state as `audit` |
| judge | Reads `{audit}` and returns a structured verdict | `Verdict` (approve or revise, issues, suggestion) |

## Why ADK, and why not one more prompt
A single prompt could do the same job. ADK is used here for four reasons that I can show in the code, not for fashion:

- The two-step shape (list findings, then decide) is a graph with named nodes and shared state. ADK gives that without hand-written plumbing.
- `output_schema` makes the judge return a validated object, not free text to parse.
- `adk web` and ADK's evaluation tools can replay a review later. This project does not use them yet.
- It is a skill employers ask for, and it is learned best on a small, real task.

The cost is real: two extra model calls per answer, and a larger install. A single-agent version is a valid alternative. `eval/review_traps.py` can compare them once someone writes that variant.

## Alternatives rejected

| Option | Why not |
|---|---|
| More rules in the validator | Cannot read the meaning of a question |
| Self-consistency sampling (already built, `confidence_n`) | Catches instability, not a consistent wrong reading |
| Rewrite the whole pipeline in ADK | Large risk for no new behaviour; the hand-written loop is tested and teaches more |
| Reviewer always on | Adds latency and cost; off by default, switched with `DATACHAT_REVIEWER=on` |

## Safety and privacy rules
- Fails open. If the reviewer errors or times out, the answer is shown as before and the trace says "skipped".
- At most one revision. No loops.
- The reviewer sees numbers, column names, and text values only for small categorical columns (12 distinct values or fewer), through the masker. A column of names or emails is hidden.
- The reviewer cannot run SQL and has no tools.
- The revised SQL still goes through the validator and the read-only database. The reviewer cannot widen access.
- Logs hold the verdict and counts, never the question, SQL or issue text.

## What this does not do
- It is a model's second opinion. It is not a proof, and it can be wrong in both directions: miss a bad answer, or flag a good one.
- Accuracy is only measured on a small trap set (8 wrong answers, 11 correct ones), written by the author. In the run of 16 Dec 2026 it flagged 8 of 8 wrong answers and 0 of 11 correct ones. An earlier run, on an earlier prompt, flagged one correct answer by claiming a table did not exist; the prompt now says names are already proven by the validator. Results vary between runs, so one clean run is not a guarantee.
- Every wrong answer in the set breaks a rule written in the glossary the reviewer receives. That is the easy case. Wrong answers with no written rule are untested.
- Latency: a review took 2.5 to 18.5 seconds (median 10) in the trap-set run, and 7.1 seconds inside the app on a quiet day. The app gives up after 20 seconds and shows the answer unreviewed. Once a 20 second wait was hit while Gemini was slow.
- The revised answer is not reviewed again.
- The user-edited SQL path has no model and is not reviewed.
- Offline tests use a fake ADK model. A live Gemini run through the app approved a correct answer; the revise path has been run live only through the trap set, not inside the app.

## Consequences
`google-adk` is installed from `requirements-reviewer.txt`, not from the main requirements. The app starts without it. Turning the reviewer on adds about two model calls per answer.
