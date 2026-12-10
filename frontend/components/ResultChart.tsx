"use client";
import { Bar, BarChart, CartesianGrid, Cell, Legend, Line, LineChart, Pie, PieChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { humanize, isMoney } from "@/lib/friendly";
import type { Result } from "@/lib/types";

const COLORS = ["#6F4528", "#6B7A3A", "#B9772F", "#2A3320", "#A8896B", "#C9B58A", "#8A9A5B"];
const ROAST = ["#E3C48F", "#A8703E", "#4A2B17"];

export default function ResultChart({ result, palette }: { result: Result; palette?: "roast" }) {
  const spec = result.chart;
  if (!spec) return null;
  const xi = result.columns.indexOf(spec.x);
  const yi = result.columns.indexOf(spec.y);
  if (xi < 0 || yi < 0) return null;
  const data = result.rows.slice(0, 60).map((r) => ({ x: String(r[xi]), y: Number(r[yi] ?? 0) }));
  const money = isMoney(spec.y);
  const fmt = (v: number) => (money ? v.toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }) : v.toLocaleString("en-US", { maximumFractionDigits: 2 }));
  const tip = (v: unknown) => fmt(Number(v));
  return (
    <div className="chart" role="img" aria-label={`${spec.type} chart of ${humanize(spec.y)} by ${humanize(spec.x)}`}>
      <ResponsiveContainer width="100%" height={260}>
        {spec.type === "pie" ? (
          <PieChart>
            <Pie data={data} dataKey="y" nameKey="x" outerRadius={90} label={{ fill: "#5E513C", fontSize: 12 }}>
              {data.map((_, i) => <Cell key={i} fill={(palette === "roast" ? ROAST : COLORS)[i % (palette === "roast" ? ROAST : COLORS).length]} />)}
            </Pie>
            <Legend verticalAlign="bottom" iconType="square" />
            <Tooltip formatter={tip} />
          </PieChart>
        ) : spec.type === "line" ? (
          <LineChart data={data}>
            <CartesianGrid strokeDasharray="3 3" stroke="#E6DCC9" />
            <XAxis dataKey="x" tick={{ fontSize: 11 }} />
            <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => fmt(Number(v))} width={money ? 64 : 48} />
            <Tooltip formatter={tip} />
            <Line type="monotone" dataKey="y" name={humanize(spec.y)} stroke={COLORS[0]} strokeWidth={2} dot={false} />
          </LineChart>
        ) : (
          <BarChart data={data}>
            <CartesianGrid strokeDasharray="3 3" stroke="#E6DCC9" />
            <XAxis dataKey="x" tick={{ fontSize: 11 }} />
            <YAxis tick={{ fontSize: 11 }} tickFormatter={(v) => fmt(Number(v))} width={money ? 64 : 48} />
            <Tooltip formatter={tip} />
            <Bar dataKey="y" name={humanize(spec.y)} fill={COLORS[0]} radius={[3, 3, 0, 0]} />
          </BarChart>
        )}
      </ResponsiveContainer>
    </div>
  );
}
