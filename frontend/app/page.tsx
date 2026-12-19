"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import AnswerCard from "@/components/AnswerCard";
import DataPage from "@/components/DataPage";
import DocsPage from "@/components/DocsPage";
import GlossaryDialog from "@/components/GlossaryDialog";
import Overview from "@/components/Overview";
// DISABLED with "What I can see": the right-hand panel that lists tables and columns.
// import SchemaPanel from "@/components/SchemaPanel";
import Sidebar, { type View } from "@/components/Sidebar";
import * as api from "@/lib/api";
import type { Message, Result, SchemaPayload } from "@/lib/types";

const SUGGESTIONS = [
  "What is our revenue each month of 2026?",
  "Which 5 customers have spent the most on delivered orders?",
  "How many stuck orders are there?",
  "Which roast level sells the most units?",
  "What is the average delivery time in days for each carrier?",
  "Which discount code was used on the most orders?",
  "What is the average order value?",
  "Who are our active customers?",
];

const PAGES = {
  orders: {
    title: "Orders",
    blurb: "The 100 most recent orders.",
    sql: "SELECT o.id AS order_id, c.name AS customer, o.created_at AS placed, o.status, o.total, COALESCE(o.discount_code, '') AS code FROM orders o JOIN customers c ON c.id = o.customer_id ORDER BY o.created_at DESC, o.id DESC LIMIT 100",
  },
  products: {
    title: "Products",
    blurb: "Beans and brewing gear in the shop.",
    sql: "SELECT name, category, roast, size_g AS grams, price, stock FROM products ORDER BY category, name",
  },
  customers: {
    title: "Customers",
    blurb: "The 100 newest customers. Retail, subscriber and wholesale cafes.",
    sql: "SELECT name, segment, city, country, signup_date AS joined FROM customers ORDER BY signup_date DESC, id DESC LIMIT 100",
  },
} as const;

export default function Home() {
  const [schema, setSchema] = useState<SchemaPayload | null>(null);
  const [view, setView] = useState<View>("overview");
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [confidence, setConfidence] = useState(false);
  const [agentic, setAgentic] = useState(true);
  const [glossaryOpen, setGlossaryOpen] = useState(false);
  // DISABLED ("What I can see"): whether the schema side panel is open.
  // const [showData, setShowData] = useState(false);
  const [error, setError] = useState("");
  const [connecting, setConnecting] = useState(true);
  const nextId = useRef(1);
  const endRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const started = useRef(false);

  const connect = useCallback(async (fn: () => Promise<SchemaPayload>, firstView: View) => {
    setConnecting(true);
    setError("");
    try {
      setSchema(await fn());
      setMessages([]);
      setView(firstView);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setConnecting(false);
    }
  }, []);

  useEffect(() => {
    if (started.current) return;
    started.current = true;
    // Open http://localhost:3000/?db=coffee to use the Postgres coffee-shop database (docs/LAB.md). Default: SQLite demo.
    const wantsCoffee = new URLSearchParams(window.location.search).get("db") === "coffee";
    // The Overview, Orders, Products and Customers pages are written for the SQLite demo shop, so the coffee database opens on "Ask your data".
    connect(() => (wantsCoffee ? api.connectCoffee(true) : api.connectDemo(true)), wantsCoffee ? "ask" : "overview");
  }, [connect]);

  useEffect(() => {
    if (view === "ask") endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, view]);

  const patch = useCallback((id: number, fn: (m: Message) => Message) => setMessages((ms) => ms.map((m) => (m.id === id ? fn(m) : m))), []);

  const ask = useCallback(
    async (q: string) => {
      if (!schema || !q.trim()) return;
      setView("ask");
      const id = nextId.current++;
      setMessages((ms) => [...ms, { id, question: q.trim(), running: true, stages: [] }]);
      setInput("");
      const send = (session: string) =>
        api.chat(
          session,
          q.trim(),
          confidence,
          agentic,
          (s) => patch(id, (m) => ({ ...m, stages: [...m.stages, s] })),
          (r) => patch(id, (m) => ({ ...m, running: false, result: r })),
        );
      try {
        try {
          await send(schema.session);
        } catch (e) {
          // The server may have restarted while this page stayed open (hosted demos sleep when idle),
          // which forgets the session. For the demo, quietly start a fresh one and ask again.
          if (!(schema.kind === "demo" && e instanceof Error && /unknown or expired session/i.test(e.message))) throw e;
          const fresh = await api.connectDemo(true);
          setSchema(fresh);
          patch(id, (m) => ({ ...m, stages: [] }));
          await send(fresh.session);
        }
        patch(id, (m) => ({ ...m, running: false }));
      } catch (e) {
        patch(id, (m) => ({ ...m, running: false, error: e instanceof Error ? e.message : String(e) }));
      }
    },
    [schema, confidence, agentic, patch],
  );

  const rerun = async (id: number, sql: string) => {
    if (!schema) return;
    const msg = messages.find((m) => m.id === id);
    const r: Result = await api.runSql(schema.session, sql, msg?.question ?? "");
    patch(id, (m) => ({ ...m, result: { ...r, explanation: m.result?.explanation ?? r.explanation, assumptions: m.result?.assumptions ?? [] }, edited: true, feedback: 0 }));
  };

  const feedback = async (id: number, value: 1 | -1) => {
    if (!schema) return;
    const msg = messages.find((m) => m.id === id);
    if (!msg?.result) return;
    const next = msg.feedback === value ? 0 : value;
    patch(id, (m) => ({ ...m, feedback: next }));
    const res = await api.sendFeedback(schema.session, msg.result.history_id, next);
    setSchema((s) => (s ? { ...s, verified_count: res.verified_count } : s));
  };

  /* DISABLED ("What I can see"): called by the schema panel when someone hides or shows a table/column.
     It tells the backend which parts of the database the assistant is not allowed to look at.
  const visibility = async (tables: string[], cols: [string, string][]) => {
    if (!schema) return;
    setSchema(await api.setVisibility(schema.session, tables, cols));
  };
  */

  if (!schema) {
    return (
      <main className="boot">
        <div className="boot-card">
          <h1>Ember Lane admin</h1>
          {connecting ? (
            <p>Opening the demo shop…</p>
          ) : (
            <>
              <div className="banner bad">{error || "Could not reach the API server."}</div>
              <p>Start the backend (<code>python -m uvicorn app.main:app --port 8000</code> in the <code>backend</code> folder), then try again.</p>
              <button className="btn ember" onClick={() => connect(() => api.connectDemo(true), "overview")}>Try again</button>
            </>
          )}
        </div>
      </main>
    );
  }

  const demo = schema.kind === "demo";

  return (
    <div className="shell">
      <Sidebar view={view} onView={setView} demo={demo} dbLabel={schema.label}
        onUpload={() => fileRef.current?.click()} onReset={() => connect(() => api.connectDemo(true), "overview")} />
      <input ref={fileRef} type="file" accept=".db,.sqlite,.sqlite3" hidden
        onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ""; if (f) connect(() => api.uploadDb(f, true), "ask"); }} />
      {error && <div className="toast banner bad">{error}</div>}

      <div className="main">
        {view === "overview" && demo && <Overview session={schema.session} onAsk={ask} />}
        {view !== "overview" && view !== "ask" && view !== "docs" && demo && <DataPage key={view} session={schema.session} {...PAGES[view]} />}

        {view === "docs" && <DocsPage />}

        {view === "ask" && (
          <div className="ask">
            <header className="ask-head">
              <div>
                <h1>Ask your data</h1>
                <p>Ask about your sales, products or customers in plain English. I can look things up, but I never change anything.</p>
              </div>
              <div className="ask-tools">
                {schema.provider === "mock" && <span className="badge" title="Answers come from a built-in demo script, not a live AI model">Demo mode</span>}
                <label className="check" title="I look up the right tables, your shop terms and similar past questions before answering">
                  <input type="checkbox" checked={agentic} onChange={(e) => setAgentic(e.target.checked)} /> Look things up first
                </label>
                <label className="check" title="Slower, but I will ask you when a question could mean more than one thing">
                  <input type="checkbox" checked={confidence} onChange={(e) => setConfidence(e.target.checked)} /> Double-check unclear questions
                </label>
                <button className="btn" onClick={() => setGlossaryOpen(true)}>Shop terms ({Object.keys(schema.glossary).length})</button>
                {/* DISABLED: "What I can see" button. It toggled the schema side panel (table and column list
                    with eye icons to hide private data from the assistant).
                <button className="btn" onClick={() => setShowData((v) => !v)} aria-pressed={showData}>{showData ? "Hide data list" : "What I can see"}</button>
                */}
              </div>
            </header>
            {/* "with-schema" (two-column layout with the side panel) is only added while "What I can see" is enabled. */}
            <div className="ask-body">
              <section className="chat" aria-live="polite">
                {messages.length === 0 && (
                  <div className="welcome">
                    <h2>What would you like to know?</h2>
                    <p className="muted">Tap a question to try it, or type your own below. Press 👍 on answers that look right and I will remember them{schema.verified_count > 0 ? ` (${schema.verified_count} saved so far)` : ""}.</p>
                    <div className="chips">
                      {(demo ? SUGGESTIONS : []).map((s) => <button key={s} className="chip" onClick={() => ask(s)}>{s}</button>)}
                    </div>
                  </div>
                )}
                {messages.map((m) => (
                  <AnswerCard key={m.id} msg={m} onRerun={rerun} onFeedback={feedback} onAsk={ask} onPickAlternative={rerun} />
                ))}
                <div ref={endRef} />
              </section>
              {/* DISABLED: schema side panel ("What I can see").
              {showData && <SchemaPanel tables={schema.tables} onChange={visibility} />}
              */}
            </div>
            <form className="composer" onSubmit={(e) => { e.preventDefault(); ask(input); }}>
              <input value={input} onChange={(e) => setInput(e.target.value)} placeholder="Ask a question, or a follow-up like “now just subscribers and wholesale”" aria-label="Question" maxLength={1000} />
              <button className="btn ember" disabled={!input.trim()}>Ask</button>
            </form>
          </div>
        )}
      </div>

      {glossaryOpen && (
        <GlossaryDialog
          initial={schema.glossary}
          onClose={() => setGlossaryOpen(false)}
          onSave={async (g) => setSchema({ ...schema, glossary: await api.putGlossary(schema.session, g) })}
        />
      )}
    </div>
  );
}
