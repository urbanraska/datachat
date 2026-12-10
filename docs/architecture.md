# DataChat architecture

```mermaid
flowchart LR
  subgraph FE["Frontend · Next.js + TypeScript"]
    UI["Answer cards<br/>plain-language answer · table · chart<br/>CSV download · 👍/👎"]
    SP["Schema visibility<br/>(hide tables / columns)"]
    GL["Shop terms (glossary)"]
  end

  subgraph BE["Backend · FastAPI"]
    API["/connect · /chat (SSE) · /query<br/>/schema · /glossary · /feedback · /history"]
    subgraph PIPE["Pipeline (one correction round max)"]
      direction TB
      G1["1 GROUND (classic)<br/>introspect · select tables + FK expand<br/>glossary · verified few-shot · PII-masked samples"]
      GA["1 RESEARCH (agentic RAG)<br/>model starts from table names only and calls tools:<br/>search_schema · sample_values · lookup_term · find_similar_questions<br/>step cap · repeat refusal · no SQL tool · falls back to classic"]
      G2["2 GENERATE<br/>Gemini structured output<br/>sql · explanation · assumptions · chart"]
      G3["3 VALIDATE<br/>sqlglot AST: single SELECT<br/>names resolve vs visible schema"]
      G4["4 CORRECT<br/>real error → model, once"]
      G5["5 PLAN<br/>EXPLAIN QUERY PLAN flags<br/>row cap (LIMIT)"]
      G6["6 EXECUTE"]
      G7["7 CONFIDENCE (optional)<br/>n-sample agreement vs<br/>conformal threshold τ"]
      G1 --> G2
      GA --> G2
      G2 --> G3
      G3 -- fail --> G4 --> G3
      G3 -- ok --> G5 --> G6 --> G7
    end
    ADP["DatabaseAdapter (SQLite)<br/>mode=ro · query_only · trusted_schema=OFF<br/>authorizer allow-list · step/time budget"]
  end

  LLM[("Gemini API<br/>google-genai")]
  TDB[("Target SQLite<br/>coffee roaster demo DB or uploaded file")]
  APP[("App store (SQLite)<br/>sessions · history · glossary<br/>verified queries · hidden")]
  EVAL["Eval harness<br/>45 gold Qs · ablations A–F (F = agentic)<br/>conformal calibration"]

  UI -- "question" --> API
  SP --> API
  GL --> API
  API --> PIPE
  G2 <--> LLM
  G6 --> ADP --> TDB
  PIPE <--> APP
  GA <--> LLM
  API -. "SSE stage events + result" .-> UI
  EVAL -. "drives" .-> PIPE
```

## Safety layers (strongest first)

| # | Layer | Where | Holds even if... |
|---|---|---|---|
| 1 | Engine refuses writes: `mode=ro`, `query_only`, authorizer allow-list, no extension loading, `trusted_schema=OFF` | `adapter.py` | the validator and the LLM are both wrong |
| 2 | AST validation + name resolution against *visible* schema | `validate.py` | (gives precise errors for the correction round) |
| 3 | Resource limits: row cap, VM-step + wall-clock budget, result byte cap | `adapter.py` | a valid query is expensive |
| 4 | Plan flags: full scans, cartesian joins | `adapter.py` / `validate.py` | (warnings, not blocks) |
| 5 | Hostile uploads: size cap, header sniff, integrity check, per-session files with TTL | `main.py` / `store.py` | the file is malformed |


## Deployment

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

Authentication from GitHub to Google uses Workload Identity Federation, restricted to this repository, so no key file exists anywhere. The Gemini key is stored in Secret Manager and injected into the API container at runtime.
