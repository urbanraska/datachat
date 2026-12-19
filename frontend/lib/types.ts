export type Stage = {
  type: "stage";
  name: string;
  status: "ok" | "fail" | "warn" | "running" | "skipped";
  detail: string;
  ms: number;
  failure_type?: string;
  tool?: string;
};

export type Chart = { type: "bar" | "line" | "pie"; x: string; y: string } | null;

export type Alternative = { sql: string; explanation: string; votes: number };

export type Result = {
  type: "result";
  history_id: number;
  status: "ok" | "error" | "clarify" | "low_confidence";
  question: string;
  sql: string;
  executed_sql?: string;
  explanation: string;
  assumptions: string[];
  tables_used: string[];
  warnings: string[];
  error: string;
  failure_type: string | null;
  rounds: number;
  correction: { first_sql: string; first_error: string } | null;
  confidence: { agreement: number; nonconformity: number; threshold: number; samples: number } | null;
  alternatives: Alternative[];
  clarification: { question: string; options: string[] } | null;
  trace: Stage[];
  latency_ms: number;
  tokens: { in: number; out: number };
  columns: string[];
  rows: (string | number | null)[][];
  truncated: boolean;
  chart: Chart;
  review?: { verdict: "approve" | "revise"; issues: string[]; suggestion: string; revised: boolean; first_sql?: string } | null;
  agent?: { steps: number; tools: string[]; tables: string[]; terms: string[]; fallback: boolean } | null;
};

export type Column = { name: string; type: string; pk: boolean; hidden: boolean; pii?: boolean };
export type TableInfo = {
  name: string;
  kind: string;
  rows: number;
  hidden: boolean;
  fks: { column: string; ref_table: string; ref_column: string }[];
  columns: Column[];
};
export type SchemaPayload = {
  session: string;
  kind: string;
  label: string;
  provider: string;
  tables: TableInfo[];
  glossary: Record<string, string>;
  verified_count: number;
};

export type Message = {
  id: number;
  question: string;
  running: boolean;
  stages: Stage[];
  result?: Result;
  feedback?: 1 | -1 | 0;
  edited?: boolean;
  error?: string;
};

// ---- Phase 3b: ask your documents ----
export interface DocInfo { id: string; name: string; pages: number; chunks: number; uploaded_at: number }
export interface DocsConfig { enabled: boolean; accept: string; max_mb: number; max_files: number; ttl_hours: number; ai_answers: boolean; sends_text_to_google: boolean }
export interface DocSource { n: number; file: string; page: number | null; similarity: number; text: string; cited: boolean }
export interface DocAnswer { answer: string; found: boolean; mode: string; ms: number; sources: DocSource[] }
