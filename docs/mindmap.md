# DataChat mindmap

```mermaid
mindmap
  root((DataChat))
    Problem
      Everyone has a database
      Few can write SQL
      Founders and ops wait on devs
    Product
      Chat in plain English
      Answer card
        Editable SQL + re-run
        Explanation
        Assumptions
        Live pipeline trace
        Table + chart
        👍/👎 feedback
      Schema panel
        Hide tables / columns
      Glossary
      Coffee roaster demo DB + upload
    Pipeline
      Ground
        Introspect schema
        PII-masked samples
        Table selection + FK expand
      Research (agentic RAG)
        Starts from table names only
        Tools: search_schema, sample_values
        Tools: lookup_term, find_similar_questions
        Step cap + repeat refusal
        No SQL tool
        Falls back to classic ground
      Generate
        Gemini structured output
        Same call explains
      Validate
        sqlglot AST
        Names vs real schema
      Correct once
      Plan + row cap
      Execute
      Confidence
        n-sample agreement
        Conformal threshold
        Ask instead of guess
    Safety
      Engine layer
        mode=ro
        query_only
        Authorizer allow-list
        trusted_schema OFF
      Parser layer
      Resource limits
        Step budget
        Row cap
      Hostile uploads
      Prompt-injection aware
    Learning loop
      Verified queries
      Few-shot retrieval
      Glossary
    Evaluation
      45 gold questions
      Execution accuracy
      Ablations A to E
      Safety attack corpus
      Calibration
    Stack
      Next.js + TypeScript
      FastAPI
      Gemini google-genai
      sqlglot
      SQLite
    Interview story
      How do you stop DROP
      How do you know it is accurate
      Hallucinated columns
      Confidently wrong
      Postgres adapter
```
