# Monitoring (Phase 1: written, not yet created or tested on Google Cloud)

The API writes one JSON line per event to stdout. On Cloud Run these go to Cloud Logging, which keeps every field as `jsonPayload.<name>`. Nothing in this file has been applied to a real project yet.

## Fields you can filter on
`message` (`http_request`, `pipeline_stage`, `pipeline_result`, `vector_search_failed`, `postgres_unreachable`), `request_id`, `status`, `failure_type`, `latency_ms`, `rounds`, `tokens_in`, `tokens_out`, `session_kind`, `dialect`.
Never present: question text, SQL, sample values, result rows. Only `question_hash` and `question_chars`.

## Log-based metrics to create
| Metric | Filter | Why |
|---|---|---|
| `datachat_questions` | `jsonPayload.message="pipeline_result"` | Volume |
| `datachat_question_errors` | `jsonPayload.message="pipeline_result" AND jsonPayload.status="error"` | Failures the user saw |
| `datachat_refused_by_database` | `jsonPayload.failure_type="not_authorized"` | Someone is probing private columns |
| `datachat_latency_ms` (distribution) | `pipeline_result`, field `jsonPayload.latency_ms` | Speed |
| `datachat_postgres_unreachable` | `jsonPayload.message="postgres_unreachable"` | Database down |

Log-based metrics can lag by several minutes, so use them for trends, not instant alerts.

## Alerts to start with
1. Error ratio above 10% for 15 minutes.
2. p95 `latency_ms` above 20 s for 15 minutes.
3. Any `postgres_unreachable` for 5 minutes.
4. More than 5 `not_authorized` in 10 minutes.

## Try the same questions locally
`docker compose` prints nothing about the API; run the backend and read its terminal, or pipe it: `python -m uvicorn app.main:app | findstr pipeline_result`.
