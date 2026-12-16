# ADR 0001: Add Postgres, pgvector, masking and structured logs (Phase 1)

Status: accepted. Date: December 2026.

## Context
DataChat reads a SQLite demo shop. A real shop's data lives in a server database, and a server database brings problems SQLite hides: many users, long queries, private columns, and no built-in "authorizer" that can veto a statement.

## Decisions and the reasons

| Choice | Why this | Why not the alternative |
|---|---|---|
| Postgres 16 | The common production database; has column-level privileges and `statement_timeout` | Staying on SQLite cannot show real safety controls |
| Safety in layers: read-only role, column grants, read-only transaction, timeout, cursor caps, validator | Postgres has no authorizer hook, so no single layer is trusted | Relying only on the SQL validator: one parser bug would expose data |
| Column-level GRANT for `bank_iban` | The database refuses the column, whatever SQL the model writes | Hiding it only in the prompt |
| pgvector inside Postgres | One system to run, back up and secure; schema is small (about 100 documents) | A separate vector database: more to operate for no gain at this size |
| Vector index in a separate database `datachat_app` | The read-only role can never see the index tables | Same database: mixes app data with shop data |
| Hybrid search with reciprocal rank fusion (c=60) | Needs no score tuning; keeps keyword hits for exact names | Weighted score sum: needs tuning per embedder |
| Masking before prompts, regex by default, Sensitive Data Protection optional | Works offline; the cloud service is opt-in and falls back to regex if it fails | Cloud-only masking: breaks local runs |
| Personal columns declared by name, never sampled | Safer than guessing from values | Detect personal data after reading it |
| Structured JSON logs, no question text or SQL | Cloud Logging reads JSON; avoids storing what people typed | Plain-text logs; logging questions |

## Not decided yet
Connection pooling, moving the app store to Postgres, sign-in and row-level security, and which embedding model to keep. The offline embedder cannot answer that last one.

## Consequences
Postgres mode needs Docker. The vector comparison is only meaningful with real embeddings. Cloud pieces (Sensitive Data Protection, Cloud Logging metrics) are documented but untested here.
