"use client";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import * as api from "@/lib/api";
import type { DocAnswer, DocInfo, DocsConfig } from "@/lib/types";

const WS_KEY = "datachat_doc_workspace";

type Turn = { id: number; question: string; running: boolean; answer?: DocAnswer; error?: string };

const SUGGESTIONS = ["Summarise the main points of this document", "What dates or deadlines are mentioned?", "What numbers or prices are mentioned?"];

/** Turns "30 days [1][2]" into text with small numbered badges that match the source list below the answer. */
function WithCitations({ text }: { text: string }) {
  const parts = text.split(/(\[\d+\])/g);
  return (
    <>
      {parts.map((p, i) => {
        const m = /^\[(\d+)\]$/.exec(p);
        return m ? <sup key={i} className="cite" title={`Source ${m[1]}`}>{m[1]}</sup> : <Fragment key={i}>{p}</Fragment>;
      })}
    </>
  );
}

export default function DocsPage() {
  const [cfg, setCfg] = useState<DocsConfig | null>(null);
  const [workspace, setWorkspace] = useState("");
  const [docs, setDocs] = useState<DocInfo[]>([]);
  const [busy, setBusy] = useState("");        // text such as "Reading report.pdf..." while a file is being indexed
  const [error, setError] = useState("");
  const [input, setInput] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [drag, setDrag] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const nextId = useRef(1);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    let live = true;
    api.docsConfig().then((c) => live && setCfg(c)).catch((e) => live && setError(String(e.message ?? e)));
    let ws = "";
    try { ws = sessionStorage.getItem(WS_KEY) ?? ""; } catch {}
    if (ws) {
      setWorkspace(ws);
      api.docsList(ws).then((r) => live && setDocs(r.documents)).catch(() => {});
    }
    return () => { live = false; };
  }, []);

  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" }); }, [turns]);

  const upload = useCallback(async (files: FileList | File[]) => {
    setError("");
    let ws = workspace;
    for (const f of Array.from(files)) {
      setBusy(`Reading ${f.name}…`);
      try {
        const r = await api.docsUpload(f, ws || undefined);
        ws = r.workspace;
        setWorkspace(ws);
        try { sessionStorage.setItem(WS_KEY, ws); } catch {}
        setDocs(r.documents);
      } catch (e) {
        setError(`${f.name}: ${e instanceof Error ? e.message : String(e)}`);
        break;
      }
    }
    setBusy("");
  }, [workspace]);

  const remove = async (id: string) => {
    setError("");
    try { setDocs((await api.docsDelete(workspace, id)).documents); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  };

  const ask = async (q: string) => {
    const question = q.trim();
    if (!question || !workspace || docs.length === 0) return;
    const id = nextId.current++;
    setTurns((t) => [...t, { id, question, running: true }]);
    setInput("");
    try {
      const answer = await api.docsAsk(workspace, question);
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, running: false, answer } : x)));
    } catch (e) {
      setTurns((t) => t.map((x) => (x.id === id ? { ...x, running: false, error: e instanceof Error ? e.message : String(e) } : x)));
    }
  };

  if (cfg && !cfg.enabled) {
    return (
      <div className="page">
        <header className="page-head"><h1>Ask your documents</h1></header>
        <div className="banner bad">Document questions are switched off on this server.</div>
      </div>
    );
  }

  const atLimit = !!cfg && docs.length >= cfg.max_files;

  return (
    <div className="page docs">
      <header className="page-head">
        <h1>Ask your documents</h1>
        <p>Upload a PDF, Word file or text file, then ask questions about it. Every answer shows where in your file it came from.</p>
      </header>

      <div className="docs-grid">
        <section className="docs-files" aria-label="Your documents">
          <div
            className={`dropzone ${drag ? "over" : ""}`}
            onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
            onDragLeave={() => setDrag(false)}
            onDrop={(e) => { e.preventDefault(); setDrag(false); if (!atLimit && e.dataTransfer.files.length) upload(e.dataTransfer.files); }}
          >
            <p><strong>Drop a file here</strong> or</p>
            <button className="btn ember" disabled={!!busy || atLimit || !cfg} onClick={() => fileRef.current?.click()}>Choose a file</button>
            <input ref={fileRef} type="file" hidden multiple accept={cfg?.accept ?? ".pdf,.docx,.txt,.md"} aria-label="Choose documents to upload"
              onChange={(e) => { const f = e.target.files; if (f?.length) upload(f); e.target.value = ""; }} />
            {cfg && <p className="muted small">PDF, Word (.docx), .txt or .md. Up to {cfg.max_mb} MB each, {cfg.max_files} files.</p>}
            {atLimit && <p className="small">You have reached the file limit. Delete one to add another.</p>}
          </div>
          <div aria-live="polite">{busy && <p className="docs-busy">{busy}</p>}</div>
          {error && <div className="banner bad">{error}</div>}

          {docs.length > 0 && (
            <ul className="doc-list">
              {docs.map((d) => (
                <li key={d.id}>
                  <div>
                    <div className="doc-name" title={d.name}>{d.name}</div>
                    <div className="muted small">{d.pages > 1 ? `${d.pages} pages, ` : ""}{d.chunks} passages</div>
                  </div>
                  <button className="link-btn" onClick={() => remove(d.id)} aria-label={`Delete ${d.name}`}>Delete</button>
                </li>
              ))}
            </ul>
          )}

          {cfg && (
            <p className="muted small docs-note">
              Delete your files when you are done. Old files are removed after {cfg.ttl_hours} hours. Please do not upload private or confidential files.
              {cfg.sends_text_to_google
                ? " To answer, passages from your files and your question are sent to Google's Gemini API."
                : " This server is in offline mode: you get the best matching sentences, not an AI summary."}
            </p>
          )}
        </section>

        <section className="docs-chat" aria-label="Questions and answers">
          {turns.length === 0 && (
            <div className="welcome">
              <h2>{docs.length ? "What would you like to know?" : "Upload a file to begin"}</h2>
              <p className="muted">{docs.length ? "Ask in plain English. If the answer is not in your files, I will say so instead of guessing." : "Your questions will be answered only from the files you upload."}</p>
              {docs.length > 0 && (
                <div className="chips">
                  {SUGGESTIONS.map((s) => <button key={s} className="chip" onClick={() => ask(s)}>{s}</button>)}
                </div>
              )}
            </div>
          )}
          {turns.map((t) => (
            <article key={t.id} className="card doc-turn">
              <div className="card-q"><p>{t.question}</p></div>
              {t.running && <p className="muted">Looking through your documents…</p>}
              {t.error && <div className="banner bad">{t.error}</div>}
              {t.answer && (
                <>
                  <p className={`doc-answer ${t.answer.found ? "" : "unfound"}`}>
                    {t.answer.found ? <WithCitations text={t.answer.answer} /> : t.answer.answer}
                  </p>
                  {t.answer.found && (
                    <ol className="doc-sources">
                      {t.answer.sources.filter((s) => s.cited).map((s) => (
                        <li key={s.n}>
                          <div className="doc-src-head"><sup className="cite">{s.n}</sup> <strong>{s.file}</strong>{s.page ? `, page ${s.page}` : ""}</div>
                          <blockquote>{s.text.length > 320 ? `${s.text.slice(0, 320)}…` : s.text}</blockquote>
                        </li>
                      ))}
                    </ol>
                  )}
                  {t.answer.mode === "extractive" && t.answer.found && <p className="muted small">Offline mode: these are the best matching sentences.</p>}
                </>
              )}
            </article>
          ))}
          <div ref={endRef} />
          <form className="composer" onSubmit={(e) => { e.preventDefault(); ask(input); }}>
            <input value={input} onChange={(e) => setInput(e.target.value)} disabled={docs.length === 0}
              placeholder={docs.length ? "Ask a question about your documents" : "Upload a document first"} aria-label="Question about your documents" maxLength={500} />
            <button className="btn ember" disabled={!input.trim() || docs.length === 0}>Ask</button>
          </form>
        </section>
      </div>
    </div>
  );
}
