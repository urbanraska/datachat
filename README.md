# DataChat

**Chat with your SQL database.** Ask a question in plain English and get a checked, read-only SQL query, the answer, a table and a chart. Text-to-SQL with agentic retrieval, self-correction and layered safety.

[![Deploy](https://github.com/urbanraska/datachat/actions/workflows/deploy.yml/badge.svg)](https://github.com/urbanraska/datachat/actions/workflows/deploy.yml)
![Python](https://img.shields.io/badge/python-3.11-blue) ![Next.js](https://img.shields.io/badge/next.js-15-black) ![License](https://img.shields.io/badge/license-MIT-green)

**Demo:** a hosted copy is available on request (it uses a paid model key, so it is not left open to the public). You can run the whole app locally with no key at all: see [Run it locally](#run-it-locally). A short screen recording and screenshots are in [`docs/`](docs/).

`Next.js` · `TypeScript` · `FastAPI` · `Gemini` · `sqlglot` · `SQLite` · `Docker` · `Google Cloud Run` · `GitHub Actions`

## The problem

Shop owners and managers have questions about their own data ("Which product category sells the most?", "Who ordered more than once this quarter?") and no way to ask them without an analyst or SQL. A language model can write the SQL, but a wrong or unsafe query is worse than none: a confident wrong number gets acted on, and a model with write access is a liability.

DataChat is a chat box that answers from a real database and is built so that the model **cannot change anything** and **tells you when it isn't sure**.

## The demo

The app is the admin panel of a fictional coffee roaster, **Ember Lane Coffee**. Overview, Orders, Products and Customers are ordinary pages. **Ask your data** is the add-on. A business user sees plain language only: the answer, a table or chart, what was looked at, and a CSV download. All people, orders and figures are invented demo data.

## How it works

```mermaid
flowchart LR
  Q["Question"] --> R["Research<br/>tools: schema, values,<br/>shop terms, past answers"]
  R --> G["Generate SQL<br/>(Gemini, structured output)"]
  G --> V["Validate<br/>sqlglot AST"]
  V -- "error" --> C["Correct once"] --> V
  V -- "ok" --> E["Execute<br/>read-only engine"]
  E --> A["Answer + table + chart"]
```

1. **Research (agentic RAG).** The model starts from the table names only and calls retrieval tools to find the right tables, exact stored values, the shop's own definition of a business word, and earlier answers a person marked correct. Only what it gathered goes into the SQL-writing call.
2. **Generate.** Gemini returns structured output: SQL, a plain-English explanation, assumptions and a chart hint.
3. **Validate.** The SQL is parsed into an AST: one statement, SELECT only, every table and column must exist in the schema the user is allowed to see.
4. **Correct.** If validation or execution fails, the real error goes back to the model once.
5. **Execute.** The query runs on a read-only engine with row, size and time limits.
6. **Confidence (optional).** Several samples are compared; if they disagree, the app asks a clarifying question instead of guessing.

## Safety

The model is treated as untrusted. Layers, strongest first:

| Layer | What it does |
|---|---|
| Read-only engine | SQLite opened with `mode=ro`, `query_only`, `trusted_schema=OFF`, an authorizer allow-list, no extension loading. Holds even if every other layer is wrong. |
| AST validation | One statement, root must be SELECT, no write nodes, function allow-list, names resolve against the visible schema. |
| Resource limits | Row cap, byte cap, VM-step and wall-clock budget, with the limit injected into the query. |
| Write-intent guard | "Delete all customers" gets an immediate refusal without calling the model. |
| Hidden schema | Tables and columns can be hidden; they are invisible to the model, the tools and the validator. |
| PII masking and rate limiting | Samples are masked and truncated before reaching the model; per-IP rate limit on the API. |
| Agent guardrails | Step cap, repeated tool calls refused, tool output capped and treated as data, and no tool can run SQL. |

An attack corpus (stacked statements, `ATTACH`, `PRAGMA`, `VACUUM INTO`, `load_extension`, CTE-wrapped writes, `sqlite_master`, `randomblob` bombs and more) is tested at both the validator and the raw engine.

## Evaluation

45 hand-written questions (easy, medium, hard) on the 7-table demo database, scored by **execution accuracy**: the generated SQL must return the same rows as a trusted query. Model: Gemini 3.5 Flash-Lite. Each configuration adds one idea to the previous one.

*Strict* needs the same columns, and the same order when the reference query sorts (ties may swap). *Lenient* compares the rows as a set and allows extra columns, because a model that returns an id next to a name has not answered wrongly. Both are shown so the loosening is visible.

| Config | What it adds | Strict | Lenient |
|---|---|---|---|
| A | table names only | 11% | 18% |
| B | + full schema | 76% | 84% |
| C | + validation and one correction | 82% | 91% |
| D | + verified-answer memory | 84% | 91% |
| E | + business glossary | 84% | 93% |
| F | agentic retrieval (tools) | 89% | 100% |

What to take from it:

- **Showing the model the real schema is the big win** (11% to 76%).
- **Agentic retrieval scored highest** but at roughly 3x the input tokens and several times the latency (median about 6 s against about 1 s for the plain approach, including rate-limit waits). The gaps between C, D and E (one or two questions) are within noise.
- These are single runs on a small synthetic database with author-written questions, not a public benchmark. A difference of one question is about 2 points.
- Along the way, reading failures showed the checker itself was too strict (sort ties, extra columns) and flagged infrastructure errors (API overload) as model errors. Those were fixed in the scoring, not by editing the questions.

Reproduce:

```bash
cd backend
python -m eval.run_eval --provider gemini --configs A,B,C,D,E,F --sleep 2
python -m eval.rescore            # strict and lenient scores from the saved run, no API calls
```

## Architecture and deployment

```mermaid
flowchart LR
  Dev["git push to main"] --> GH["GitHub Actions"]
  GH -- "tests, typecheck, build" --> GH
  GH -- "keyless login (OIDC)" --> GCP["Google Cloud"]
  GH -- "docker push" --> AR["Artifact Registry"]
  AR --> API["Cloud Run: API (FastAPI)"]
  AR --> WEB["Cloud Run: web (Next.js)"]
  SM["Secret Manager<br/>Gemini key"] --> API
  WEB -- "HTTPS" --> API
  API --> LLM["Gemini API"]
```

- Two containers, built from `backend/Dockerfile` and `frontend/Dockerfile`.
- **CI** (`.github/workflows/ci.yml`) runs the backend tests and the frontend typecheck and build on every pull request.
- **CD** (`.github/workflows/deploy.yml`) runs on every push to `main`: CI first, then build, push and deploy both services, then a smoke check of the health endpoint, the web page and CORS. A failing test blocks the deploy.
- **No stored cloud credentials.** GitHub authenticates to Google with Workload Identity Federation (short-lived tokens, restricted to this repository). The Gemini key lives in Secret Manager and is injected at runtime.
- One-time cloud setup is in [`infra/gcp-bootstrap.sh`](infra/gcp-bootstrap.sh).

More diagrams: [`docs/architecture.md`](docs/architecture.md), [`docs/mindmap.md`](docs/mindmap.md). Design reasoning: [`SPEC.md`](SPEC.md).

## Run it locally

No API key is needed. Without one, an offline mock model answers the demo questions so you can see the whole flow.

```bash
# terminal 1: backend (Python 3.11)
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000

# terminal 2: frontend
cd frontend
cp .env.local.example .env.local
npm install
npm run dev                                            # http://localhost:3000
```

Use real Gemini by putting a key in `backend/.env` (copy `.env.example`):

```
GEMINI_API_KEY=your-key
GEMINI_MODEL=gemini-3.5-flash-lite
```

Or with Docker:

```bash
docker build -t datachat-api ./backend
docker build --build-arg NEXT_PUBLIC_API_URL=http://localhost:8080 -t datachat-web ./frontend
docker run --rm -p 8080:8080 -e DATACHAT_PROVIDER=mock datachat-api
docker run --rm -p 3000:8080 datachat-web
```

## Tests

```bash
cd backend && python -m pytest -q
```

137 offline tests plus 41 that need the Postgres lab database (`DATACHAT_PG_TEST=1`): the attack corpus above, query timeouts and row caps, hidden-schema enforcement, the agent tools (including poisoned samples and a tool that tries to run SQL), the write-intent guard, scoring logic, end-to-end pipeline paths with the mock model, API tests with hostile uploads, and a Monte-Carlo check of the conformal coverage property.

## Project layout

```
backend/
  app/        FastAPI app, pipeline, tools (agent), validate, adapter, schema, llm, store, conformal
  eval/       gold questions, run_eval, rescore, calibrate
  tests/
frontend/     Next.js app (admin panel + Ask your data)
infra/        one-time Google Cloud setup
.github/      CI and CD workflows
docs/         architecture and mind map
```

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | none | Enables the real model (otherwise the offline mock) |
| `GEMINI_MODEL` | `gemini-3.8-flash` | Model name |
| `DATACHAT_PROVIDER` | `auto` | `gemini`, `mock` or `auto` |
| `DATACHAT_AGENTIC` | `1` | Agentic retrieval on by default; `0` for the fixed pipeline |
| `DATACHAT_MAX_AGENT_STEPS` | `6` | Cap on tool calls per question |
| `DATACHAT_MAX_ROWS` | `500` | Row cap per query |
| `DATACHAT_QUERY_TIMEOUT_S` | `5` | Wall-clock budget per query |
| `DATACHAT_RATE_LIMIT_PER_MIN` | `30` | Per-IP limit on the question endpoints |
| `DATACHAT_CORS` | `localhost:3000` | Allowed browser origins |
| `DATACHAT_REVIEWER` | `off` | `on` adds the ADK reviewer (needs `requirements-reviewer.txt`) |
| `DATACHAT_REVIEWER_MODEL` | same as `GEMINI_MODEL` | Model for the reviewer |
| `DATACHAT_REVIEWER_TIMEOUT_S` | `20` | Reviewer gives up after this long and the answer is shown unreviewed |
| `DATACHAT_DOCS` | `on` | `off` hides the documents feature |
| `DATACHAT_DOCSTORE` | `pg` | `pg` (pgvector) or `memory` (no database; tests) |
| `DATACHAT_EMBEDDER` / `DATACHAT_EMBED_DIM` | `hash` / `256` | Use `gemini` / `768` for real meaning-based search (the Cloud Run deploy sets this) |
| `DATACHAT_DOC_MAX_MB`, `_MAX_FILES`, `_MAX_CHUNKS`, `_MAX_PAGES` | `5`, `5`, `400`, `150` | Upload limits per file and per workspace |
| `DATACHAT_DOC_TTL_HOURS` | `24` | Uploads older than this are removed |

## Limitations

- The demo database and user sessions live on the container's local disk. When Cloud Run sleeps or redeploys, they reset (the page reconnects on its own). Runs as a single instance for that reason.
- No authentication: sessions are anonymous. Add auth and per-user databases before real use.
- SQLite has no per-statement timeout or cost model, so the step and time budget are approximations. The Postgres mode has a real 5 second timeout.
- Hiding schema objects stops the model and engine from reading them; it is not row-level security.
- The confidence threshold (split-conformal) guarantees recall of correct answers, not that accepted answers are correct.
- Evaluation is small and author-written; see the notes above.

## Postgres coffee shop (Phase 1)

A second, optional mode that runs the same pipeline against a real Postgres database. It is a local lab: you start it with Docker, and nothing here is deployed to the cloud.

- **Data:** 13 tables for the same shop (online bean orders, roast batches, subscriptions, café till sales, suppliers). 25 gold questions in `backend/eval/golden_coffee.jsonl`, including a double-counting trap (a naive join reports $178,445 revenue; the correct figure is $64,716).
- **Safety on Postgres has no SQLite-style authorizer, so it is rebuilt in layers:** a SELECT-only role with column-level grants (`suppliers.bank_iban` is refused by the database itself), a read-only transaction, a 5 second statement timeout, a row and byte cap through a server-side cursor, and a validator with a Postgres function allow-list.
- **Schema search:** `DATACHAT_SEARCH_MODE=keyword|vector|hybrid`. Vectors live in pgvector (a separate `datachat_app` database); hybrid merges both rankings by reciprocal rank fusion. `python -m eval.schema_retrieval` compares the modes. The offline embedder matches word pieces, not meaning, so real gains need `DATACHAT_EMBEDDER=gemini` (not verified here).
- **Masking:** personal columns are declared by name and never sampled; other sample values pass a masker before reaching a prompt. The regex masker is tested. The Google Sensitive Data Protection masker is written and unit-tested with a fake client only; it has not been run against the live service.
- **Logs:** one JSON line per stage and request, with a request id. Question text, SQL and values are never logged, only a short hash. `docs/monitoring.md` lists the metrics and alerts to create; those have not been created or tested on Google Cloud.
- **Not built yet:** sign-in, Terraform, document upload with LangChain, moving the app store to Postgres, a connection pool, and masking of result rows shown to the owner.

Hands-on guide for Windows with Docker Desktop: [`docs/LAB.md`](docs/LAB.md). Design reasons: [`docs/adr/0001-postgres-phase-1.md`](docs/adr/0001-postgres-phase-1.md).

## Reviewer agent (Phase 2)

An optional second opinion on each answer, built with Google ADK 2. Off by default: set `DATACHAT_REVIEWER=on` and install `requirements-reviewer.txt`.

- **What it does:** after a query runs, an ADK `Workflow` of two agents (an auditor, then a judge) checks the SQL against the question, the business definitions and a small summary of the result. It catches valid but wrong answers, such as revenue that includes refunds, which no validator rule can see.
- **What happens on a doubt:** the SQL writer is asked once more with the reviewer's reason. The new SQL goes through the same guards and is not reviewed again. If the new SQL fails, the first answer is kept with a warning.
- **Safety:** it fails open (an error or timeout shows the answer as before), cannot run SQL, and sees text values only from small categorical columns, through the masker.
- **Honest limits:** it is a model's opinion, not a proof. It costs about two extra model calls per answer. Tested offline with a fake ADK model, and live against Gemini. On the 19-case trap set (`python -m eval.review_traps`, run 16 Dec 2026, model recorded in `eval/review_traps_results.json`) it flagged 8 of 8 wrong answers and 0 of 11 correct ones. Read that as "on these cases" only: the set is small, written by the author, and every wrong answer breaks a rule that is written in the glossary the reviewer is given. It is not evidence about wrong answers that no definition covers. One review took 2.5 to 18.5 seconds (median 10) in that run, and 7 seconds inside the app on a quiet day.

Hands-on guide: [`docs/LAB-PHASE2.md`](docs/LAB-PHASE2.md). Design reasons: [`docs/adr/0002-reviewer-agent.md`](docs/adr/0002-reviewer-agent.md).

## Live Postgres on Google Cloud (Phase 3a)

Infrastructure code to run the Postgres version on Cloud SQL, with Terraform and four numbered scripts in `infra/cloud/`. Run live in December 2026: Terraform created 23 resources, and the live API reached the database.

- **Cost first:** step 0 creates a budget alert, and the creation script refuses to run without it. An alert only sends email. `99_teardown.sh` is what stops the cost.
- **Database:** Cloud SQL for PostgreSQL 16, smallest shared-core size, one zone, disk auto-grow off. No direct internet connections; Cloud Run reaches it through the Cloud SQL socket.
- **Roles:** created with SQL, not Terraform, so the read-only role is not given administrator rights. The running API never receives the owner password.
- **Checked live:** `plan`, `apply`, the budget command, the role script on Cloud SQL, the seeder, and the deployed API listing the shop tables. **Not yet confirmed:** the monthly price, and the browser questions on the live site.

Guide: [`docs/LAB-PHASE3.md`](docs/LAB-PHASE3.md). Reasons: [`docs/adr/0003-cloud-sql-terraform.md`](docs/adr/0003-cloud-sql-terraform.md).

## Ask your documents (Phase 3b)

Upload a PDF, Word or text file, then ask questions about it. Answers cite the passage and page they came from, and the app says "not in the documents" when it cannot find the answer.

- **Pipeline:** LangChain loaders and `RecursiveCharacterTextSplitter` cut the file into overlapping chunks. Gemini embeds each chunk. Postgres with pgvector stores them. A question retrieves the 5 closest chunks, and Gemini answers from those only.
- **Safety:** excerpts are fenced and treated as untrusted text. Every query is limited to one workspace id. Limits: 5 MB, 5 files, 400 chunks. Files are removed after 24 hours.
- **Offline mode:** with no key, the app returns the best matching sentences. It works and is tested, but it does not reason.
- **Tested here:** loaders on real PDF and Word files, both stores (including PostgreSQL 16 with pgvector), the API, and the 8-question sample check offline. **Not run here:** real Gemini embeddings and answers. Run `python eval/doc_questions.py` to measure them.

Guide: [`docs/LAB-PHASE3B.md`](docs/LAB-PHASE3B.md). Reasons: [`docs/adr/0004-document-qa.md`](docs/adr/0004-document-qa.md).

## Next steps

Sign-in and row-level security, a connection pool, cloud dashboards, and reading scanned documents (OCR). Larger multi-table schemas to measure where agentic retrieval pays off.

## License

MIT. See [LICENSE](LICENSE).