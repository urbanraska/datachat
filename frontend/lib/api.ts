import type { DocAnswer, DocInfo, DocsConfig, Result, SchemaPayload, Stage } from "./types";

export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {}
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return res.json() as Promise<T>;
}

export const connectDemo = (sample_values = true) =>
  fetch(`${API}/api/connect/demo`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sample_values }),
  }).then((r) => json<SchemaPayload>(r));

export const connectCoffee = (sample_values = true) =>
  fetch(`${API}/api/connect/coffee`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sample_values }),
  }).then((r) => json<SchemaPayload>(r));

export const uploadDb = (file: File, sampleValues = true) => {
  const fd = new FormData();
  fd.append("file", file);
  return fetch(`${API}/api/connect/upload?sample_values=${sampleValues}`, { method: "POST", body: fd }).then((r) =>
    json<SchemaPayload>(r),
  );
};

export const setVisibility = (session: string, hidden_tables: string[], hidden_columns: [string, string][]) =>
  fetch(`${API}/api/schema/visibility`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session, hidden_tables, hidden_columns }),
  }).then((r) => json<SchemaPayload>(r));

export const putGlossary = (session: string, entries: Record<string, string>) =>
  fetch(`${API}/api/glossary`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session, entries }),
  }).then((r) => json<Record<string, string>>(r));

export const runSql = (session: string, sql: string, question: string) =>
  fetch(`${API}/api/query`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session, sql, question }),
  }).then((r) => json<Result>(r));

export const sendFeedback = (session: string, history_id: number, value: 1 | -1 | 0) =>
  fetch(`${API}/api/feedback`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session, history_id, value }),
  }).then((r) => json<{ ok: boolean; verified_count: number }>(r));

/** POST /api/chat and parse the SSE stream: `stage` events as they happen, then one `result`. */
export async function chat(
  session: string,
  question: string,
  confidence: boolean,
  agentic: boolean,
  onStage: (s: Stage) => void,
  onResult: (r: Result) => void,
): Promise<void> {
  const res = await fetch(`${API}/api/chat`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ session, question, confidence, agentic }),
  });
  if (!res.ok || !res.body) {
    await json(res);
    return;
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const ev = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (!ev || !data) continue;
      const payload = JSON.parse(data);
      if (ev === "stage") onStage(payload as Stage);
      else if (ev === "result") onResult(payload as Result);
      else if (ev === "error") throw new Error(payload.message);
    }
  }
}

// ---- Phase 3b: ask your documents ----
export const docsConfig = () => fetch(`${API}/api/docs/config`).then((r) => json<DocsConfig>(r));

export const docsList = (workspace: string) =>
  fetch(`${API}/api/docs?workspace=${encodeURIComponent(workspace)}`).then((r) => json<{ workspace: string; documents: DocInfo[] }>(r));

export const docsUpload = (file: File, workspace?: string) => {
  const fd = new FormData();
  fd.append("file", file);
  const q = workspace ? `?workspace=${encodeURIComponent(workspace)}` : "";
  return fetch(`${API}/api/docs/upload${q}`, { method: "POST", body: fd }).then((r) =>
    json<{ workspace: string; document: DocInfo; documents: DocInfo[] }>(r),
  );
};

export const docsDelete = (workspace: string, id: string) =>
  fetch(`${API}/api/docs/${encodeURIComponent(id)}?workspace=${encodeURIComponent(workspace)}`, { method: "DELETE" }).then((r) =>
    json<{ workspace: string; documents: DocInfo[] }>(r),
  );

export const docsAsk = (workspace: string, question: string) =>
  fetch(`${API}/api/docs/ask`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ workspace, question }),
  }).then((r) => json<DocAnswer>(r));
