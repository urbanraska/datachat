import type { Stage } from "@/lib/types";

const LABEL: Record<string, string> = {
  ground: "Ground",
  retrieve: "Look up",
  generate: "Generate",
  validate: "Validate",
  correct: "Correct",
  plan: "Plan check",
  execute: "Execute",
  review: "Second opinion",
  confidence: "Confidence",
  reply: "Reply",
};

const ICON: Record<string, string> = { ok: "✓", fail: "✕", warn: "!", running: "…", skipped: "–" };

export default function Trace({ stages, running }: { stages: Stage[]; running: boolean }) {
  // `correct` emits "running" then "ok"; show only the latest status per consecutive name
  const shown = stages.filter((s, i) => !(s.name === "correct" && s.status === "running" && stages[i + 1]?.name === "correct"));
  return (
    <div className="trace" aria-label="Pipeline trace">
      {shown
        .filter((s) => s.name !== "reply")
        .map((s, i) => (
          <div key={i} className={`stage stage-${s.status}`} title={s.detail}>
            <span className="stage-icon">{ICON[s.status] ?? "·"}</span>
            <span className="stage-name">{LABEL[s.name] ?? s.name}</span>
            {s.ms > 0 && <span className="stage-ms">{s.ms} ms</span>}
          </div>
        ))}
      {running && <div className="stage stage-running"><span className="stage-icon spin">◌</span><span className="stage-name">working</span></div>}
    </div>
  );
}

export function TraceDetails({ stages }: { stages: Stage[] }) {
  return (
    <details className="trace-details">
      <summary>Safety & pipeline details</summary>
      <ul>
        {stages
          .filter((s) => s.name !== "reply")
          .map((s, i) => (
            <li key={i} className={`d-${s.status}`}>
              <b>{LABEL[s.name] ?? s.name}</b> <span className="muted">{s.status}</span> — {s.detail}
            </li>
          ))}
      </ul>
    </details>
  );
}
