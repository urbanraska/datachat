"use client";
import { useState } from "react";
import type { TableInfo } from "@/lib/types";

type Props = {
  tables: TableInfo[];
  onChange: (hiddenTables: string[], hiddenColumns: [string, string][]) => void;
};

export default function SchemaPanel({ tables, onChange }: Props) {
  const [open, setOpen] = useState<Record<string, boolean>>({});

  const emit = (next: TableInfo[]) =>
    onChange(
      next.filter((t) => t.hidden).map((t) => t.name),
      next.flatMap((t) => t.columns.filter((c) => c.hidden).map((c) => [t.name, c.name] as [string, string])),
    );

  const toggleTable = (name: string) => emit(tables.map((t) => (t.name === name ? { ...t, hidden: !t.hidden } : t)));
  const toggleCol = (tn: string, cn: string) =>
    emit(tables.map((t) => (t.name === tn ? { ...t, columns: t.columns.map((c) => (c.name === cn ? { ...c, hidden: !c.hidden } : c)) } : t)));

  return (
    <aside className="schema">
      <h3>What I can see <span className="muted">Hide anything private with the eye icon and I will not use it</span></h3>
      {tables.map((t) => (
        <div key={t.name} className={`tbl ${t.hidden ? "is-hidden" : ""}`}>
          <div className="tbl-row">
            <button className="tbl-name" onClick={() => setOpen((o) => ({ ...o, [t.name]: !o[t.name] }))} aria-expanded={!!open[t.name]}>
              <span className="caret">{open[t.name] ? "▾" : "▸"}</span> {t.name}
              <small className="muted"> {t.rows.toLocaleString()} rows</small>
            </button>
            <button className="eye" title={t.hidden ? "Show table to the model" : "Hide table from the model"} onClick={() => toggleTable(t.name)}>
              {t.hidden ? "🚫" : "👁"}
            </button>
          </div>
          {open[t.name] && (
            <ul>
              {t.columns.map((c) => {
                const fk = t.fks.find((f) => f.column === c.name);
                return (
                  <li key={c.name} className={c.hidden ? "is-hidden" : ""}>
                    <span>
                      {c.pk && <span title="primary key">🔑 </span>}
                      {c.name} <small className="muted">{c.type.toLowerCase()}</small>
                      {fk && <small className="fk"> → {fk.ref_table}</small>}
                    </span>
                    <button className="eye" title={c.hidden ? "Show column" : "Hide column"} onClick={() => toggleCol(t.name, c.name)}>
                      {c.hidden ? "🚫" : "👁"}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>
      ))}
    </aside>
  );
}
