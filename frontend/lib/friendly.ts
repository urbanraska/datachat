import type { Result, Stage } from "./types";

/** Plain-language progress line while the assistant works. */
export function progressText(stages: Stage[]): string {
  const last = stages[stages.length - 1];
  if (!last) return "Reading your question";
  if (last.name === "validate" && last.status === "fail") return "Fixing a small hiccup";
  if (last.name === "retrieve") {
    switch (last.tool) {
      case "search_schema":
        return "Finding the right parts of your data";
      case "lookup_term":
        return "Checking what your shop terms mean";
      case "sample_values":
        return "Checking how things are recorded";
      case "find_similar_questions":
        return "Remembering similar questions";
      default:
        return "Working out the best way to answer";
    }
  }
  switch (last.name) {
    case "ground":
      return "Working out the best way to answer";
    case "generate":
      return "Checking the approach";
    case "validate":
    case "correct":
      return "Looking it up";
    case "plan":
    case "execute":
      return "Putting your answer together";
    case "review":
      return "Getting a second opinion";
    case "confidence":
      return "Making sure I understood you";
    default:
      return "Working on it";
  }
}

/** "avg_order_value" -> "Avg order value" */
export function humanize(col: string): string {
  const s = col.replace(/_/g, " ").replace(/\s+/g, " ").trim();
  return s ? s.charAt(0).toUpperCase() + s.slice(1) : col;
}

const MONEY_YES = /(revenue|price|amount|spent|spend|sales|value|cost|total|aov)/i;
const MONEY_NO = /(count|orders|qty|quantity|units|days|rate|pct|percent|customers|number|share|stock)/i;

export function isMoney(col: string): boolean {
  return MONEY_YES.test(col) && !MONEY_NO.test(col);
}

export function formatValue(col: string, v: string | number | null): string {
  if (v === null || v === undefined) return "–";
  if (typeof v !== "number") return String(v);
  if (isMoney(col)) return v.toLocaleString("en-US", { style: "currency", currency: "USD" });
  return v.toLocaleString("en-US", { maximumFractionDigits: 2 });
}

export function friendlyError(failure: string | null): { title: string; hint: string } {
  switch (failure) {
    case "not_select":
    case "not_authorized":
    case "multi_statement":
      return {
        title: "I can only look things up",
        hint: "I can read your shop data but never change or delete anything, so I can't do that one.",
      };
    case "timeout":
      return {
        title: "That question was too big to answer quickly",
        hint: "Try narrowing it down, for example to one month, one product or one customer group.",
      };
    default:
      return {
        title: "I couldn't work that one out",
        hint: "Try rephrasing it, or name the product, customer group or time period you mean.",
      };
  }
}

/** "Checked: Orders and Payments; your definition of revenue" from the agent's lookups. */
export function checkedLine(agent: Result["agent"]): string {
  if (!agent || agent.fallback || !agent.tables.length) return "";
  const list = (xs: string[]) => (xs.length > 1 ? `${xs.slice(0, -1).join(", ")} and ${xs[xs.length - 1]}` : xs[0]);
  const tables = list(agent.tables.map((t) => humanize(t).toLowerCase()));
  const terms = agent.terms.length ? `, plus your own meaning of ${list(agent.terms.map((t) => `"${t}"`))}` : "";
  return `I looked at ${tables}${terms}.`;
}

export function toCsv(r: Result): string {
  const esc = (v: unknown) => {
    const s = v === null || v === undefined ? "" : String(v);
    return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  return [r.columns.map(humanize).map(esc).join(","), ...r.rows.map((row) => row.map(esc).join(","))].join("\n");
}

export function downloadCsv(r: Result, name = "answer") {
  const blob = new Blob([toCsv(r)], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${name}.csv`;
  a.click();
  URL.revokeObjectURL(url);
}
