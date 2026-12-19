# DataChat — Text-to-SQL Query Assistant (Spec v2)

Ask your database a question in plain English. Get the SQL, a plain-English explanation, the result table, and a chart. Every query is validated and sandboxed before it runs, and every answer carries a trace of the safety checks it passed.

**Stack:** Next.js + TypeScript (frontend) · FastAPI (backend) · Gemini via `google-genai` with Pydantic structured output · `sqlglot` · SQLite.

**What changed from v1 (and why)**

| v1 | v2 | Reason |
|---|---|---|
| Four "independent" safety layers incl. parser | Engine-level `set_authorizer` + `mode=ro` + `query_only` + AST validation + resource limits | Parser checks are the weakest layer; SQLite itself must refuse writes |
| `sqlparse` | `sqlglot` AST with column/table resolution | Real resolution against the schema, not string matching |
| "Statement timeout" and "cost estimate" via EXPLAIN | `set_progress_handler` step budget; plan *flags* (full scans, cartesian joins) | SQLite has no statement timeout and no cost model; the old wording was wrong |
| "Swap dialect for Postgres in one line" | `DatabaseAdapter` interface + a documented list of what Postgres needs | Honest, defensible claim |
| Uploads and sample values trusted | Uploads treated as hostile; sample values truncated, PII-masked, optional | Prompt-injection and data-leak channel |
| No evaluation | Eval harness with gold set and ablations | The single strongest interview artifact |
| Model guesses ambiguous terms | Semantic layer (glossary) + "assumptions" field + clarification question | Most wrong answers are valid-but-wrong SQL that no validator catches |
| Silent single answer | Self-consistency confidence with a conformal-calibrated threshold | Ties to thesis (BetaConform); honest abstention |
| No learning from use | Verified-query memory (thumbs-up → few-shot) | Measurable improvement loop |
| LangChain | Thin pipeline on `google-genai` + Pydantic (LangGraph optional) | Fewer moving parts; LangChain chains added little |

---

## 1. Problem and users

Developers lose time on throwaway queries ("signups last week by segment?"). Non-developers (founders, support, ops) can't write SQL and wait on someone who can. Both groups already have the data; the friction is the query language.

First customers: small teams with one database and no BI budget. Pitch: *ask your database a question, get the SQL and the answer — and see why you can trust it.*

## 2. What the user sees

Each answer is a card with:

1. **Generated SQL** — syntax-highlighted, editable, with "Run edited version".
2. **Explanation** and **assumptions made** (date ranges, status filters, glossary terms applied).
3. **Pipeline trace** — each stage (ground → generate → validate → correct → plan check → execute) with pass/fail, streamed live.
4. **Results table** with a model-suggested **chart** (validated spec: type, x, y).
5. **Feedback** — 👍 saves it as a verified query (used as a few-shot example later), 👎 logs a failure.
6. When confidence is low: a **clarifying question** with the competing interpretations instead of a guess.

Side panel: schema browser with per-table and per-column **hide** toggles (hidden objects never reach the model *or* the validator's allow-list), and a **glossary** editor ("revenue = sum of completed payments").

## 3. Architecture

```
Browser (Next.js)  ──SSE──▶  FastAPI
                               │
   ┌───────────────────────────┴───────────────────────────────┐
   │ Pipeline                                                   │
   │ 1 GROUND     schema + glossary + verified examples          │
   │ 2 GENERATE   Gemini → {sql, explanation, tables, assumptions, chart}
   │ 3 VALIDATE   sqlglot: single SELECT, names resolve          │
   │ 4 CORRECT    one round with the real error                  │
   │ 5 PLAN       EXPLAIN QUERY PLAN flags, LIMIT injection      │
   │ 6 EXECUTE    read-only conn + authorizer + step budget      │
   │ 7 CONFIDENCE n-sample agreement vs calibrated threshold      │
   └───────────────────────────┬───────────────────────────────┘
                               ▼
        Target SQLite (mode=ro)        App store (history, glossary, verified queries)
```

See `docs/architecture.md` and `docs/mindmap.md` for the diagrams.

### 3.1 Backend endpoints

| Route | Purpose |
|---|---|
| `POST /api/connect/demo` | Create a session on the seeded coffee-roaster demo DB |
| `POST /api/connect/upload` | Upload a `.db`/`.sqlite` file (size-capped, sniffed, opened read-only) |
| `GET /api/schema?session=` | Introspected schema with visibility flags |
| `PUT /api/schema/visibility` | Hide/show tables and columns |
| `GET/PUT /api/glossary` | Business definitions injected into prompts |
| `POST /api/chat` | SSE stream: `stage` events, then one `result` event |
| `POST /api/query` | Validate and run user-edited SQL (same guard path, no LLM) |
| `GET /api/history` | Past questions and outcomes |
| `POST /api/feedback` | 👍/👎; 👍 stores a verified (question, SQL) pair |

### 3.2 Schema grounding

On connect: introspect tables, columns, types, PK/FKs, row counts, and up to 3 sample values per low-cardinality text column. Sample values are **truncated (40 chars), PII-masked** (emails, phone-like strings), and can be disabled per session. Cell values are data, never instructions: the prompt frames them as examples inside a delimited block.

Table selection: if the schema has ≤ 8 tables, send all of it. Above that, score tables lexically against the question (plus glossary terms and verified examples), take the top-k, then **expand across foreign keys** so joins stay possible.

### 3.3 Safety model (defense in depth, ordered by strength)

1. **Engine refuses writes** — connection opened with URI `mode=ro`, `PRAGMA query_only=ON`, extension loading disabled, and `sqlite3.set_authorizer()` allowing only `SELECT`, `READ`, and a whitelist of pure functions. `ATTACH`, `PRAGMA`, `INSERT/UPDATE/DELETE`, DDL, `load_extension`, and anything not whitelisted return `SQLITE_DENY`. *This layer holds even if every other layer has a bug.*
2. **AST validation** — `sqlglot` parse; exactly one statement; root must be `SELECT` (or `UNION`/`WITH … SELECT`); no write node anywhere in the tree (catches `WITH x AS (…) DELETE`); every table and column must resolve against the *visible* schema, including through CTEs and aliases.
3. **Resource limits** — injected `LIMIT` (default 500, applied via subquery wrap when the top-level has none), a VM-step budget through `set_progress_handler` that aborts runaway queries (e.g. recursive CTEs), and a result byte cap.
4. **Plan flags** — `EXPLAIN QUERY PLAN` is parsed for full table scans on large tables and cartesian joins; these become warnings in the trace (not blocks).
5. **Uploads are hostile** — size cap, SQLite header sniff, `PRAGMA integrity_check`, copy to a per-session temp dir with TTL cleanup, views/triggers never executed with write access (the connection can't write).

**Honest limits:** SQLite has no per-statement timeout or cost model, so the step budget and plan flags are approximations. Information-disclosure (a query returning columns the user shouldn't see) is handled by the hide list, not by row-level security.

### 3.4 Generation

One Gemini call with structured output (Pydantic):

```
SQLAnswer { sql, explanation, tables_used[], assumptions[], chart{type,x,y}|null, needs_clarification: {question, options[]}|null }
```

Prompt contents: grounded schema, glossary, up to 3 retrieved verified examples (token-overlap similarity), conversation context (prior question + final SQL) for follow-ups. Explanation comes from the same call so it can't drift from the executed query.

**One correction round**: if validation or execution fails, the original SQL and the real error message go back once. If it fails again the user sees the error and edits the SQL. Bounded autonomy; no silent retry loops.

### 3.4b Agentic retrieval (agentic RAG)

An optional research step before generation. The model receives the table names and five tools (`search_schema`, `sample_values`, `lookup_term`, `find_similar_questions`, `finish`) and calls them in a bounded loop (default cap 6, one tool per turn, repeat calls refused). It decides what to look up; only the evidence it gathered is rendered into the final structured-output call. Sample values are shown only for columns the agent inspected.

Why it is safe to let a model choose: the tools are read-only functions over data DataChat already holds (schema, glossary, verified queries); none runs SQL; hidden objects are invisible; tool output is capped and treated as data; and the generated SQL still goes through the validator, one correction round and the read-only engine. If the agent errors or finds no tables, the classic grounding is used instead. Implementation: `app/tools.py` (tools + `ToolBox`), `Pipeline._agentic_ground` (loop), `LLMProvider.agent_step` (Gemini function calling with automatic calling disabled; deterministic policy in the mock).

### 3.5 Confidence and abstention (thesis tie-in)

For each question, draw *n* candidates (default 3, temperature > 0), execute them, and compute **agreement** = share of candidates whose result sets match the primary answer. `nonconformity = 1 − agreement`.

`eval/calibrate.py` runs **split conformal calibration** on labelled eval results: with α = 0.1, the threshold τ is the ⌈(1−α)(m+1)⌉-th smallest nonconformity among the *correct* calibration answers. At serving time, an answer with `nonconformity ≤ τ` is shown directly; otherwise DataChat asks a clarifying question or flags "low confidence".

What this guarantees (and doesn't): under exchangeability, at least 1−α of *correct* answers are accepted (a recall guarantee). It does **not** by itself guarantee that accepted answers are correct; the eval reports precision-at-accept separately. Disabled by default to keep latency low; toggled per session.

### 3.6 Memory and semantic layer

- **Glossary**: key → definition, stored per connection, injected verbatim; the trace shows which terms fired.
- **Verified queries**: 👍 stores (question, SQL, schema fingerprint). Retrieval is TF-IDF-style token overlap (no embeddings needed). Eval ablation measures the lift.

### 3.7 Data model (app store, separate SQLite)

`sessions(id, db_path, created, ttl)` · `history(id, session, question, sql, status, rounds, latency_ms, tokens_in, tokens_out, failure_type)` · `glossary(session, term, definition)` · `verified(id, session, question, sql, fingerprint)` · `hidden(session, table, column)`

### 3.8 Observability

Phase 1 adds structured JSON logs (`app/obs.py`): one line per pipeline stage and per request, with a request id; question text, SQL and values are never logged.

Every run logs latency per stage, token counts, correction rounds, and failure type (`syntax`, `unknown_name`, `not_select`, `timeout`, `empty`, `other`). A `/api/stats` summary powers the README numbers.

## 4. Evaluation (the credibility layer)

`eval/golden.jsonl`: 45 question → gold SQL pairs on the seeded DB, tagged by difficulty (single table, join, aggregate, window, subquery/CTE, glossary-dependent). Metric: **execution accuracy** (result sets equal; order-insensitive unless the gold SQL has `ORDER BY`).

Ablation configs run by `eval/run_eval.py`:

| Config | Grounding | Validate + correct | Few-shot memory | Glossary |
|---|---|---|---|---|
| A baseline | table names only | – | – | – |
| B | full schema | – | – | – |
| C | full schema | ✓ | – | – |
| D | full schema | ✓ | ✓ | – |
| E | full schema | ✓ | ✓ | ✓ |
| F agentic | model gathers it with tools | ✓ | ✓ (tool) | ✓ (tool + safety net) |

The harness also reports: correction success rate, mean latency, tokens per question, and (with `--confidence`) the conformal threshold and precision-at-accept. Results are written to `eval/results/*.json` and rendered as a README table. **The repo ships with the harness and verified gold SQL; the numbers table is filled after you run it with your own Gemini key.**

Safety tests (`tests/`) are separate from accuracy evals: a corpus of malicious inputs (stacked statements, `ATTACH`, `PRAGMA`, `load_extension`, CTE-wrapped writes, recursive-CTE bombs, quoted-identifier tricks) that must all be refused.

## 5. Why these decisions

- **Why engine-level enforcement first?** Validators have bugs; the database refusing the operation is the guarantee. The parser exists to give better errors and to catch invented names, not to be the last line of defense.
- **Why ground *and* validate?** Grounding makes invented columns rarer; validation turns the remainder into a caught, auto-corrected error.
- **Why show and edit the SQL?** Developers want a fast first draft they can fix, and nothing is hidden.
- **Why one correction round?** If the real error message can't fix it in one try, a human edit is cheaper than silent retries.
- **Why a semantic layer?** Valid-but-wrong SQL ("active user", "revenue") is the dominant real-world failure and no validator sees it.
- **Why abstain?** A wrong confident answer costs more trust than a clarifying question.
- **Why SQLite?** Zero setup, ships with a seeded demo DB. The `DatabaseAdapter` interface isolates dialect, connection mode, and limits. A Postgres adapter would need: sqlglot dialect `postgres`, a read-only role plus `default_transaction_read_only`, `statement_timeout`, `EXPLAIN (FORMAT JSON)` cost parsing, and schema introspection via `information_schema`.
- **Why no LangChain?** One structured call and a small state machine don't need it. If you want the agentic framing, the `Pipeline.run` stages map one-to-one onto LangGraph nodes.

## 6. Build order (2 weekends)

1. Seed DB, introspection, authorizer guard, validator, tests *(safety first)*
2. Gemini provider, pipeline, `/chat` SSE, mock provider for offline dev
3. Eval harness and gold set → first ablation numbers
4. Frontend: chat cards, trace, schema panel, edited-SQL rerun
5. Glossary, verified memory, charts
6. Confidence + conformal calibration (optional, thesis tie-in)
7. Deploy: free-tier host with ephemeral disk (per-session temp dirs + TTL), rate limit, demo DB as the default path

## 7. Interview talking points

- *"How do you stop it dropping a table?"* — Engine refuses (authorizer + read-only URI), parser is secondary; show the malicious-input test corpus.
- *"How do you know it's accurate?"* — Execution-accuracy eval with ablations; show the table.
- *"Hallucinated columns?"* — Grounding plus AST name resolution plus one correction round; show a trace.
- *"What if it's confidently wrong?"* — Glossary, assumptions line, self-consistency abstention with conformal calibration, and what that does and doesn't guarantee.
- *"Is it agentic RAG?"* — Yes: the model chooses retrieval tools in a bounded loop; show the trace and config F vs E (accuracy, tokens, tool calls). Be ready to say where it does not help (small schemas) and what the guardrails are.
- *"Postgres?"* — Adapter interface and the exact list of what changes.

## 8. Phase 1 addendum: Postgres coffee shop

Dialect-aware pipeline (`sqlite` | `postgres`); `app/pg.py` adapter with a read-only role, column grants, 5 s timeout, server-side cursor caps; `app/coffee_pg.py` dataset (13 tables) and glossary; `app/vecsearch.py` (pgvector, HashEmbedder, GeminiEmbedder); `app/masking.py` (regex, Sensitive Data Protection); 25 gold questions in `eval/golden_coffee.jsonl`; retrieval comparison in `eval/schema_retrieval.py`. Endpoint: `POST /api/connect/coffee`. See `docs/adr/0001-postgres-phase-1.md` and `docs/LAB.md`.

## 9. Phase 2 addendum: reviewer agent

`app/reviewer.py`: a Google ADK 2 `Workflow` (auditor, then judge) that reviews a finished answer and returns a `Verdict`. Hooked into `pipeline.py` as stage `review`, after execute and before confidence. Opt-in (`DATACHAT_REVIEWER=on`, `PipelineConfig.review`). One revision at most; fails open; the reviewer sees result numbers and only small categorical text columns. Offline tests: `tests/test_reviewer.py` (fake ADK model). Trap set: `eval/review_traps.py` (8 wrong and 11 correct answers). See `docs/adr/0002-reviewer-agent.md` and `docs/LAB-PHASE2.md`.

## 10. Phase 3a addendum: Cloud SQL with Terraform

`infra/terraform/` (Cloud SQL for PostgreSQL 16, generated passwords in Secret Manager, connection-string secrets, IAM) and `infra/cloud/` (00 budget alert, 01 create, 02 init database, 99 teardown). Roles are made by `infra/cloud/init_roles.sql`, not by Terraform. `deploy.yml` adds the Cloud SQL socket and secrets only when the repository variable `SQL_CONNECTION` is set. Not run against Google Cloud when written. See `docs/adr/0003-cloud-sql-terraform.md` and `docs/LAB-PHASE3.md`.

## 11. Phase 3b addendum: ask your documents

`app/doc_loaders.py` (LangChain `BaseLoader` loaders for PDF, Word, text; `RecursiveCharacterTextSplitter`), `app/docstore.py` (memory and pgvector stores, workspace-scoped, exact search), `app/docqa.py` (retrieve, fenced prompt, structured answer with citations, offline extractive fallback). Endpoints: `GET /api/docs/config`, `POST /api/docs/upload`, `GET /api/docs`, `DELETE /api/docs/{id}`, `POST /api/docs/ask`. Page: `components/DocsPage.tsx`. Tests: 43 new (38 offline, 5 need local Postgres), in `tests/test_doc_*.py`. Check: `eval/doc_questions.py` with 8 sample questions (2 not in the file). Real Gemini embeddings and answers were not run when this was written. See `docs/adr/0004-document-qa.md` and `docs/LAB-PHASE3B.md`.

