"use client";
// DISABLED with "Behind the scenes": useState was only used by the SQL editor below.
// import { useState } from "react";
import { checkedLine, downloadCsv, formatValue, friendlyError, humanize, progressText } from "@/lib/friendly";
// DISABLED with "Behind the scenes": the SQL syntax highlighter is only used in that panel.
// import { highlightSql } from "@/lib/highlight";
import type { Message, Result } from "@/lib/types";
import ResultChart from "./ResultChart";
import ResultTable from "./ResultTable";
// DISABLED with "Behind the scenes": the technical step list is only shown in that panel.
// import { TraceDetails } from "./Trace";

type Props = {
  msg: Message;
  onRerun: (id: number, sql: string) => Promise<void>;
  onFeedback: (id: number, value: 1 | -1) => void;
  onAsk: (q: string) => void;
  onPickAlternative: (id: number, sql: string) => Promise<void>;
};

// NOTE: `onRerun` is still part of Props (page.tsx passes it) but is not destructured while the
// "Behind the scenes" panel is disabled, because only the SQL editor used it.
// To bring the panel back, add `onRerun` to the destructured props, uncomment the three imports above,
// the editor state/handlers below, and the <details className="behind"> block in the footer.
export default function AnswerCard({ msg, onFeedback, onAsk, onPickAlternative }: Props) {
  const r: Result | undefined = msg.result;

  /* DISABLED: state and handlers for the editable SQL box inside "Behind the scenes".
  const [editing, setEditing] = useState(false);   // is the SQL box in edit mode?
  const [draft, setDraft] = useState("");          // the SQL text being edited
  const [busy, setBusy] = useState(false);         // true while the edited SQL is running

  // Copy the generated SQL into the editor and switch to edit mode.
  const startEdit = () => {
    setDraft(r?.sql ?? "");
    setEditing(true);
  };
  // Send the edited SQL back through the same safety checks (/api/query) and show the new answer.
  const rerun = async () => {
    setBusy(true);
    try {
      await onRerun(msg.id, draft);
      setEditing(false);
    } finally {
      setBusy(false);
    }
  };
  */

  const answered = r && (r.status === "ok" || r.status === "low_confidence");
  const single = answered && r.rows.length === 1 && r.columns.length === 1 && typeof r.rows[0][0] === "number";
  const err = r?.status === "error" ? friendlyError(r.failure_type) : null;

  return (
    <section className="card">
      <header className="card-q">
        <span className="who">You asked</span>
        <p>{msg.question}</p>
      </header>

      {msg.running && (
        <div className="thinking" role="status">
          <span className="dots" aria-hidden="true"><i /><i /><i /></span>
          {progressText(msg.stages)}
        </div>
      )}

      {msg.error && (
        <div className="notice bad">
          <b>I couldn&apos;t reach the assistant</b>
          <span>Check that the backend is running, then ask again.</span>
        </div>
      )}

      {r && (
        <>
          {r.status === "clarify" && r.clarification && (
            <div className="notice info">
              <b>Quick check before I answer</b>
              <span>{r.clarification.question}</span>
              <div className="chips">
                {r.clarification.options.map((o) => (
                  <button key={o} className="chip" onClick={() => onAsk(o)}>{o}</button>
                ))}
              </div>
            </div>
          )}

          {r.status === "low_confidence" && r.alternatives.length > 0 && (
            <div className="notice warn">
              <b>That could mean a few things</b>
              <span>I picked the most likely one below. If you meant something else, choose it:</span>
              <div className="alts">
                {r.alternatives.map((a, i) => (
                  <button key={i} className="alt" onClick={() => onPickAlternative(msg.id, a.sql)}>
                    <span>{a.explanation || "Another way to read your question"}</span>
                    <small>Show me this one</small>
                  </button>
                ))}
              </div>
            </div>
          )}

          {err && (
            <div className="notice bad">
              <b>{err.title}</b>
              <span>{err.hint}</span>
            </div>
          )}

          {answered && (
            <div className="answer">
              {single ? (
                <div className="big">
                  <span className="big-n">{formatValue(r.columns[0], r.rows[0][0])}</span>
                  <span className="big-l">{humanize(r.columns[0])}</span>
                </div>
              ) : null}
              {r.explanation && <p className="answer-line">{r.explanation}</p>}
              {r.assumptions.length > 0 && (
                <p className="how-read">How I read this: {r.assumptions.join("; ")}.</p>
              )}
              {checkedLine(r.agent) && <p className="how-read">{checkedLine(r.agent)}</p>}
              {!single && (
                <>
                  {r.chart && r.rows.length > 1 && <ResultChart result={r} />}
                  <ResultTable result={r} />
                </>
              )}
            </div>
          )}

          <footer className="card-foot">
            <div className="foot-left">
              {answered && (
                <span className="fb">
                  <span className="muted">Was this right?</span>
                  <button className={msg.feedback === 1 ? "on" : ""} title="Yes. Remember this answer" aria-label="Yes, this was right" onClick={() => onFeedback(msg.id, 1)}>👍</button>
                  <button className={msg.feedback === -1 ? "on" : ""} title="No" aria-label="No, this was wrong" onClick={() => onFeedback(msg.id, -1)}>👎</button>
                </span>
              )}
              {answered && r.rows.length > 0 && (
                <button className="link" onClick={() => downloadCsv(r, "ember-lane-answer")}>Download as spreadsheet</button>
              )}
            </div>

            {/* DISABLED: "Behind the scenes" panel (developer-only details). Uncomment to bring it back.
                It shows, for each answer: the automatic fix if the first attempt failed, the generated database
                query (with Copy and an editor that re-runs through the same safety checks), technical error text,
                the confidence score, warnings, the list of pipeline steps (including the agent's "Look up" tool
                calls), and timing/token counts. Needs the three imports and the editor code disabled above.
            <details className="behind">
              <summary>Behind the scenes</summary>
              <div className="behind-body">
                <p className="muted small-note">For your IT person or developer. You don&apos;t need this to use the answer.</p>
                {r.correction && (
                  <p className="small-note">The first attempt hit a problem ({r.correction.first_error}) and was fixed automatically.</p>
                )}
                {r.sql && (
                  <div className="sql-block">
                    <div className="sql-head">
                      <span>Database query{msg.edited ? " (edited)" : ""}</span>
                      <div className="sql-actions">
                        <button className="link" onClick={() => navigator.clipboard?.writeText(r.sql)}>Copy</button>
                        {!editing ? <button className="link" onClick={startEdit}>Edit</button> : <button className="link" onClick={() => setEditing(false)}>Cancel</button>}
                      </div>
                    </div>
                    {editing ? (
                      <>
                        <textarea className="sql-edit" value={draft} onChange={(e) => setDraft(e.target.value)} spellCheck={false} rows={Math.min(14, draft.split("\n").length + 1)} />
                        <button className="btn ember" disabled={busy} onClick={rerun}>{busy ? "Running…" : "Run edited version"}</button>
                      </>
                    ) : (
                      <pre className="sql">{highlightSql(r.sql)}</pre>
                    )}
                  </div>
                )}
                {r.status === "error" && r.error && <p className="small-note">Technical reason: {r.error}</p>}
                {r.confidence && (
                  <p className="small-note">Agreement across sampled answers: {Math.round(r.confidence.agreement * 100)}%.</p>
                )}
                {r.warnings.map((w) => <p key={w} className="small-note">{w}</p>)}
                <TraceDetails stages={r.trace} />
                <p className="muted small-note">{r.latency_ms} ms{r.tokens.in > 0 ? `, ${r.tokens.in}/${r.tokens.out} tokens` : ""}</p>
              </div>
            </details>
            */}
          </footer>
        </>
      )}
    </section>
  );
}
