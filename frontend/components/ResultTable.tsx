import { formatValue, humanize } from "@/lib/friendly";
import type { Result } from "@/lib/types";

export default function ResultTable({ result }: { result: Result }) {
  if (!result.columns.length) return null;
  if (!result.rows.length) return <div className="empty">Nothing matched that question.</div>;
  const n = result.rows.length;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>{result.columns.map((c, i) => <th key={c} className={typeof result.rows[0]?.[i] === "number" ? "num" : ""}>{humanize(c)}</th>)}</tr>
        </thead>
        <tbody>
          {result.rows.slice(0, 200).map((r, i) => (
            <tr key={i}>
              {r.map((v, j) => (
                <td key={j} className={typeof v === "number" ? "num" : ""}>{formatValue(result.columns[j], v)}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <div className="table-foot muted">
        {n} result{n === 1 ? "" : "s"}
        {result.truncated ? ". Showing the first 500, so try narrowing the question" : ""}
      </div>
    </div>
  );
}
