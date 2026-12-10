"use client";
import { useEffect, useState } from "react";
import * as api from "@/lib/api";
import type { Result } from "@/lib/types";
import ResultChart from "./ResultChart";

const AS_OF = "2026-11-30";
const Q = {
  revenue: `SELECT ROUND(SUM(amount), 2) FROM payments WHERE status = 'completed' AND paid_at >= date('${AS_OF}', '-30 days')`,
  orders: `SELECT COUNT(*) FROM orders WHERE created_at >= date('${AS_OF}', '-30 days')`,
  repeat: `SELECT COUNT(*) FROM (SELECT customer_id FROM orders WHERE status IN ('paid','shipped','delivered') GROUP BY customer_id HAVING COUNT(*) >= 2)`,
  stuck: `SELECT COUNT(*) FROM orders WHERE status = 'paid' AND created_at < date('${AS_OF}', '-3 days')`,
  monthly: `SELECT strftime('%Y-%m', paid_at) AS month, ROUND(SUM(amount), 2) AS revenue FROM payments WHERE status = 'completed' AND paid_at >= '2026-01-01' AND paid_at <= '${AS_OF}' GROUP BY month ORDER BY month`,
  roast: `SELECT p.roast, SUM(oi.quantity) AS units FROM order_items oi JOIN products p ON p.id = oi.product_id WHERE p.roast <> 'none' GROUP BY p.roast ORDER BY CASE p.roast WHEN 'light' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END`,
};
type Data = Record<keyof typeof Q, Result>;
const money = (n: number) => n.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });

export default function Overview({ session, onAsk }: { session: string; onAsk: (q: string) => void }) {
  const [d, setD] = useState<Data | null>(null);
  const [err, setErr] = useState("");
  const [q, setQ] = useState("");
  useEffect(() => {
    let live = true;
    Promise.all(Object.entries(Q).map(async ([k, sql]) => [k, await api.runSql(session, sql, `overview: ${k}`)] as const))
      .then((e) => live && setD(Object.fromEntries(e) as Data))
      .catch((e) => live && setErr(String(e.message ?? e)));
    return () => { live = false; };
  }, [session]);
  const n = (k: keyof Data) => Number(d?.[k]?.rows?.[0]?.[0] ?? 0);
  const stuck = n("stuck");
  return (
    <div className="page">
      <header className="page-head">
        <h1>Overview</h1>
        <p>Figures as of 30 Nov 2026. This is demo data for a made-up roaster.</p>
      </header>
      {err && <div className="banner bad">{err}</div>}
      {stuck > 0 && (
        <div className="alert">
          <div><b>{stuck} paid order{stuck === 1 ? "" : "s"} still waiting to ship</b> after 3 or more days.</div>
          <button className="btn ember" onClick={() => onAsk("How many stuck orders does each segment have?")}>Ask which customers</button>
        </div>
      )}
      <section className="stats" aria-label="Key figures">
        <div><span className="stat-n">{d ? money(n("revenue")) : "…"}</span><span className="stat-l">revenue, last 30 days</span></div>
        <div><span className="stat-n">{d ? n("orders").toLocaleString() : "…"}</span><span className="stat-l">orders placed, last 30 days</span></div>
        <div><span className="stat-n">{d ? n("repeat").toLocaleString() : "…"}</span><span className="stat-l">repeat customers</span></div>
        <div><span className="stat-n">{d ? stuck.toLocaleString() : "…"}</span><span className="stat-l">orders stuck at "paid"</span></div>
      </section>
      <div className="two">
        <section className="panel">
          <h2>Revenue by month, 2026</h2>
          {d ? <ResultChart result={{ ...d.monthly, chart: { type: "bar", x: "month", y: "revenue" } }} /> : <div className="empty">Loading…</div>}
        </section>
        <section className="panel">
          <h2>Units sold by roast</h2>
          {d ? <ResultChart result={{ ...d.roast, chart: { type: "pie", x: "roast", y: "units" } }} palette="roast" /> : <div className="empty">Loading…</div>}
        </section>
      </div>
      <section className="quick">
        <h2>Need something that isn't on a page?</h2>
        <p>Ask in plain English. I can only look things up, so nothing here can change your data.</p>
        <form onSubmit={(e) => { e.preventDefault(); if (q.trim()) onAsk(q.trim()); }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Which discount code was used on the most orders?" aria-label="Ask your data" maxLength={1000} />
          <button className="btn ember" disabled={!q.trim()}>Ask</button>
        </form>
      </section>
    </div>
  );
}
