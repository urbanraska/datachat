export type View = "overview" | "orders" | "products" | "customers" | "ask" | "docs";

const I = (d: string) => (
  <svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d={d} />
  </svg>
);
const ICONS: Record<View, React.ReactNode> = {
  overview: I("M3 10.5 10 4l7 6.5M5 9v7h4v-4h2v4h4V9"),
  orders: I("M4 6h12l-1 10H5L4 6Zm3 0a3 3 0 0 1 6 0"),
  products: I("M10 3c3.5 0 6 3 6 7s-2.5 7-6 7-6-3-6-7 2.5-7 6-7Zm-1.5 1.5c2 2 2 4 0 5.5s-2 3.5 0 5.5"),
  customers: I("M7.5 9a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM3 16c0-2.5 2-4.5 4.5-4.5S12 13.5 12 16M13.5 8.5a2 2 0 1 0 0-4M14 11.7c1.8.3 3 1.8 3 3.8"),
  ask: I("M4 5h12v8H9l-3 3v-3H4V5Zm3 3h6M7 10.5h4"),
  docs: I("M6 3h6l3 3v11H6V3Zm6 0v3h3M8.5 10h4M8.5 13h4"),
};

const ITEMS: { id: View; label: string; hint?: string }[] = [
  { id: "overview", label: "Overview" },
  { id: "orders", label: "Orders" },
  { id: "products", label: "Products" },
  { id: "customers", label: "Customers" },
  { id: "ask", label: "Ask your data" },
  { id: "docs", label: "Ask your documents" },
];

export default function Sidebar({ view, onView, demo, dbLabel, onUpload, onReset }: {
  view: View; onView: (v: View) => void; demo: boolean; dbLabel: string; onUpload: () => void; onReset: () => void;
}) {
  return (
    <aside className="sidebar">
      <div className="logo">
        <svg viewBox="0 0 32 32" width="34" height="34" aria-hidden="true">
          <ellipse cx="16" cy="16" rx="9" ry="13" transform="rotate(32 16 16)" fill="#C98F55" />
          <path d="M9 9c5 3 5 7 1 10s-1 6 4 8" transform="rotate(10 16 16)" fill="none" stroke="#2A3320" strokeWidth="2.2" strokeLinecap="round" />
        </svg>
        <div>
          <div className="logo-name">Ember Lane</div>
          <div className="logo-sub">Coffee Roasters admin</div>
        </div>
      </div>
      <nav aria-label="Admin sections">
        {ITEMS.map((it) => {
          const disabled = !demo && it.id !== "ask" && it.id !== "docs";
          return (
            <button key={it.id} className={`nav ${view === it.id ? "active" : ""}`} disabled={disabled}
              title={disabled ? "These pages are built for the demo shop's data" : undefined}
              aria-current={view === it.id ? "page" : undefined} onClick={() => onView(it.id)}>
              {ICONS[it.id]}
              <span>{it.label}</span>
              {it.id === "docs" && <em className="nav-new">new</em>}
            </button>
          );
        })}
      </nav>
      <div className="side-foot">
        <div className="side-db" title={dbLabel}>{dbLabel}</div>
        <p>Every figure here is invented demo data. Nothing connects to a real shop.</p>
        {demo ? (
          <button className="link-light" onClick={onUpload}>Connect your own SQLite file</button>
        ) : (
          <button className="link-light" onClick={onReset}>Back to the demo shop</button>
        )}
      </div>
    </aside>
  );
}
