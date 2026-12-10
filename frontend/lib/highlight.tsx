import type { ReactNode } from "react";

const KEYWORDS = new Set(
  `select from where group by order having limit offset join left right inner outer cross on using as and or not in is null
   like glob between exists case when then else end distinct union all intersect except with recursive over partition asc desc
   cast true false`.split(/\s+/),
);

const TOKEN = /(--[^\n]*)|('(?:[^']|'')*')|("(?:[^"]|"")*")|(\b\d+(?:\.\d+)?\b)|([A-Za-z_][A-Za-z0-9_]*)(\s*\()?|(\s+)|(.)/g;

/** Tiny dependency-free SQL highlighter (display only). */
export function highlightSql(sql: string): ReactNode[] {
  const out: ReactNode[] = [];
  let m: RegExpExecArray | null;
  let i = 0;
  TOKEN.lastIndex = 0;
  while ((m = TOKEN.exec(sql))) {
    const [full, comment, str, ident, num, word, paren] = m;
    const key = i++;
    if (comment) out.push(<span key={key} className="tok-comment">{full}</span>);
    else if (str) out.push(<span key={key} className="tok-str">{full}</span>);
    else if (ident) out.push(<span key={key} className="tok-ident">{full}</span>);
    else if (num) out.push(<span key={key} className="tok-num">{full}</span>);
    else if (word) {
      const lower = word.toLowerCase();
      if (KEYWORDS.has(lower)) out.push(<span key={key} className="tok-kw">{word}{paren ?? ""}</span>);
      else if (paren) out.push(<span key={key} className="tok-fn">{word}{paren}</span>);
      else out.push(<span key={key}>{full}</span>);
    } else out.push(<span key={key}>{full}</span>);
  }
  return out;
}
