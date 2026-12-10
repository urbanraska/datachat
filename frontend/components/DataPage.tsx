"use client";
import { useEffect, useState } from "react";
import * as api from "@/lib/api";
import type { Result } from "@/lib/types";
import ResultTable from "./ResultTable";

export default function DataPage({ session, title, blurb, sql }: { session: string; title: string; blurb: string; sql: string }) {
  const [res, setRes] = useState<Result | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    let live = true;
    setRes(null);
    setErr("");
    api.runSql(session, sql, `page: ${title}`).then((r) => live && (r.status === "ok" ? setRes(r) : setErr(r.error || "The page query failed."))).catch((e) => live && setErr(String(e.message ?? e)));
    return () => { live = false; };
  }, [session, sql, title]);
  return (
    <div className="page">
      <header className="page-head">
        <h1>{title}</h1>
        <p>{blurb}</p>
      </header>
      {err && <div className="banner bad">{err}</div>}
      {!res && !err && <div className="empty">Loading {title.toLowerCase()}…</div>}
      {res && <ResultTable result={res} />}
    </div>
  );
}
