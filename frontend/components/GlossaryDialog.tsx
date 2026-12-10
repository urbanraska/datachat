"use client";
import { useState } from "react";

type Props = { initial: Record<string, string>; onSave: (g: Record<string, string>) => Promise<void>; onClose: () => void };

export default function GlossaryDialog({ initial, onSave, onClose }: Props) {
  const [rows, setRows] = useState<[string, string][]>(Object.entries(initial).length ? Object.entries(initial) : [["", ""]]);
  const [saving, setSaving] = useState(false);
  const set = (i: number, j: 0 | 1, v: string) => setRows((r) => r.map((x, k) => (k === i ? (j === 0 ? [v, x[1]] : [x[0], v]) : x)));
  return (
    <div className="modal-back" onClick={onClose}>
      <div className="modal" role="dialog" aria-label="Glossary" onClick={(e) => e.stopPropagation()}>
        <h2>Business glossary</h2>
        <p className="muted">Define terms once ("revenue", "repeat customer"). They're added to every prompt verbatim, and shown as <i>assumptions</i> on answers.</p>
        {rows.map(([t, d], i) => (
          <div key={i} className="gl-row">
            <input placeholder="term" value={t} onChange={(e) => set(i, 0, e.target.value)} />
            <textarea placeholder="definition, in terms of real tables/columns" value={d} rows={2} onChange={(e) => set(i, 1, e.target.value)} />
            <button className="link" onClick={() => setRows((r) => r.filter((_, k) => k !== i))}>remove</button>
          </div>
        ))}
        <div className="modal-actions">
          <button className="btn" onClick={() => setRows((r) => [...r, ["", ""]])}>+ Add term</button>
          <span className="grow" />
          <button className="btn" onClick={onClose}>Cancel</button>
          <button
            className="btn ember"
            disabled={saving}
            onClick={async () => {
              setSaving(true);
              await onSave(Object.fromEntries(rows.filter(([t, d]) => t.trim() && d.trim())));
              setSaving(false);
              onClose();
            }}
          >
            Save
          </button>
        </div>
      </div>
    </div>
  );
}
