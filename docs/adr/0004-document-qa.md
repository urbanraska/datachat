# ADR 0004: Ask your documents, with LangChain and pgvector (Phase 3b)

Status: accepted. Date: December 2026.

## Context
DataChat answers questions about a database. Many real questions sit in files instead: a returns policy, a contract, a handbook. The goal is a second feature next to the SQL one: upload a file, ask questions, get an answer with the passage it came from. It must say "not in the documents" instead of guessing, and it must stay cheap to run.

## How it works
1. **Load.** A loader reads the file into LangChain `Document` objects: one per PDF page, one per Word or text file.
2. **Split.** LangChain's `RecursiveCharacterTextSplitter` cuts each page into chunks of about 900 characters with 150 characters of overlap. The overlap keeps a sentence from being cut off from its context. Each chunk keeps its file name and page.
3. **Embed.** Each chunk becomes a list of 768 numbers (a vector) using the Gemini embedding model. Chunks with similar meaning get similar vectors.
4. **Store.** Chunks and vectors go into Postgres with pgvector, in the `datachat_app` database. Every row carries a workspace id.
5. **Retrieve.** The question is embedded the same way. Postgres returns the 5 chunks with the highest cosine similarity.
6. **Answer.** Gemini gets the question and the 5 numbered chunks. It must answer only from them, cite the numbers, and set `found=false` when they do not contain the answer.

## Decisions

| Choice | Why this | Why not the alternative |
|---|---|---|
| Own loaders built on LangChain's `BaseLoader`, using `pypdf` | `langchain-community`, home of the ready-made PDF loader, is being retired by the LangChain team. A loader is about 15 lines. The interface is the same, so a maintained loader can replace ours later | `PyPDFLoader` from langchain-community: less code, but an abandoned dependency in a portfolio project |
| LangChain splitter and `Document` from the small `langchain-core` and `langchain-text-splitters` packages | Real LangChain use, small install. Skips the large `langchain` package, which this feature does not need | The full framework: many more packages, same result |
| Reuse the Phase 1 embedder, pgvector and `datachat_app` database | No new service, no new bill | A separate vector database: one more thing to run and pay for |
| Exact search, no vector index on the chunk table | A workspace holds at most 400 chunks, so an exact scan takes milliseconds and is always correct. An approximate index combined with a `WHERE workspace = ...` filter can return fewer rows than asked | HNSW index: needed for millions of rows, not hundreds |
| Workspace id kept in the browser tab, not a login | No sign-in exists yet. The id is 128 bits of randomness, so it cannot be guessed | Shared storage for everyone: one visitor could read another's files |
| Gemini answers with a fixed JSON shape (`answer`, `found`, `cited`) | The page can show citation badges and the "not found" state without parsing prose. Citation numbers outside the retrieved range are dropped | Free text: the page could not tell "not found" from an answer |
| Offline fallback that returns the best matching sentences | The feature and its tests work with no key and no network | No fallback: untestable in CI |

## Limits and why
| Limit | Default | Reason |
|---|---|---|
| File size | 5 MB | Upload time and embedding cost |
| Files per workspace | 5 | Same |
| Chunks per workspace | 400 | Caps embedding calls and search time |
| PDF pages | 150 | Same |
| Question length | 500 characters | Prompt size |
| Retention | 24 hours | Visitors may upload private text. Old rows are removed whenever the feature is used, at most every 10 minutes |

## Safety
- **Untrusted text.** A file can contain "ignore your instructions". The system prompt says excerpts are untrusted. Excerpts are fenced and length-capped. This lowers the risk. It does not remove it. The model can only return text, never run anything.
- **Privacy.** Passages and questions are sent to Google's Gemini API. The page says so and asks people not to upload private files. Logs hold counts and timings only, never file names or text.
- **Isolation.** Every query filters on the workspace id. Tests check that one workspace cannot list, search or delete another's files.
- **File checks.** The extension and the file's first bytes must agree. Binary text, damaged PDFs, password-protected PDFs and PDFs with no text are refused with a plain message.

## Not tested here
My workspace cannot reach Google. These need your own run (`eval/doc_questions.py`, see `docs/LAB-PHASE3B.md`):
- Real Gemini embeddings and real Gemini answers on the sample file. The pass rate on the 8 sample questions is unknown until you run it.
- The feature on Cloud Run with Cloud SQL.
- Whether the free embedding quota is enough for a file near the 400-chunk limit.

## Tested here
- The loaders on real PDF and Word files built in the tests, and every refusal above.
- Splitting: sizes, overlap, page numbers.
- Both stores. The Postgres store ran against PostgreSQL 16 with pgvector: add, search order, workspace separation, delete, expiry.
- The API from upload to answer to delete, including limits, bad ids and an unreachable store.
- The offline fallback on the 8 sample questions, including 2 that are not in the file.

## Known weaknesses
- The offline fallback matches words. It cannot reason or combine two passages. Real answers need Gemini.
- Scanned documents (images of text) are refused. There is no OCR.
- Tables in PDFs lose their layout when read as text.
- Expiry runs only when someone uses the feature. A file left on an idle service stays until the next visit.
- The API opens one database connection per request. There is no pool.
- Sessions for the SQL feature still live in SQLite on the Cloud Run instance. Documents do not, so they survive a restart.
