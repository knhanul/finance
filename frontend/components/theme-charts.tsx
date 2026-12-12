"use client";

import Link from "next/link";
import { useState } from "react";
import { useWidth } from "@/components/charts";

// 테마 온도는 크기(0~100)이므로 보라 단일 색상 단계(연→진)를 쓴다. 상승/하락 의미의 빨강·파랑은 쓰지 않는다.
const RAMP = ["#efebfc", "#d4cbf6", "#a996ec", "#6a4ce2", "#3f2a99"];
const TRACK = "#efebfc";
const EDGE = "#c9c5ba";
const SURFACE = "#fbfaf7";

export function tempColor(score: number | null | undefined): string {
  if (score == null) return "#e4e1d8";
  return RAMP[Math.min(4, Math.floor(score / 20))];
}

/** 온도 막대: 0~100 고정 축, 값은 텍스트(잉크 색)로 함께 표시. */
export function TempBar({ score, label }: { score: number | null | undefined; label?: string }) {
  return (
    <div className="flex items-center gap-2" title={label ? `${label} 온도 ${score ?? "—"}` : undefined}>
      <div className="h-2 w-24 shrink-0 overflow-hidden rounded-full" style={{ background: TRACK }} aria-hidden>
        <div className="h-full rounded-full" style={{ width: `${Math.max(0, Math.min(100, score ?? 0))}%`, background: "#6a4ce2" }} />
      </div>
      <span className="w-9 text-right font-semibold" style={{ fontVariantNumeric: "tabular-nums" }}>{score == null ? "—" : score.toFixed(1)}</span>
    </div>
  );
}

export type GraphNode = { id: number; slug: string; name: string; score: number | null };
export type GraphEdge = { a: number; b: number; type: string; shared: number };
const EDGE_LABEL: Record<string, string> = { similar: "유사 테마", related: "연관 테마", shared: "구성 종목 공유" };

/** 연관 테마 관계도: 원형 배치, 원 크기·진하기 = 온도, 선 = 관계(굵기 = 공유 종목 수). 표 보기 제공. */
export function RelationGraph({ nodes, edges }: { nodes: GraphNode[]; edges: GraphEdge[] }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  const linked = new Set(edges.flatMap((e) => [e.a, e.b]));
  const shown = nodes.filter((n) => linked.has(n.id)).slice(0, 16);
  if (shown.length < 2) return <p className="py-4 text-sm text-muted">표시할 테마 관계가 아직 없습니다(유사·연관 지정 또는 구성 종목 2개 이상 공유).</p>;
  const W = Math.max(width, 300);
  const H = Math.min(420, Math.max(280, W * 0.6));
  const cx = W / 2, cy = H / 2, R = Math.min(W, H) / 2 - 70;
  const pos = new Map(shown.map((n, i) => {
    const t = (i / shown.length) * Math.PI * 2 - Math.PI / 2;
    return [n.id, { x: cx + R * Math.cos(t), y: cy + R * Math.sin(t), t }];
  }));
  const byId = new Map(shown.map((n) => [n.id, n]));
  const vis = edges.filter((e) => pos.has(e.a) && pos.has(e.b));
  const near = hover == null ? null : new Set([hover, ...vis.filter((e) => e.a === hover || e.b === hover).flatMap((e) => [e.a, e.b])]);
  return (
    <figure>
      <div ref={ref} className="relative w-full">
        <svg width={W} height={H} role="img" aria-label="연관 테마 관계도" onPointerLeave={() => setHover(null)}>
          {vis.map((e) => {
            const p = pos.get(e.a)!, q = pos.get(e.b)!;
            const on = near == null || (near.has(e.a) && near.has(e.b) && (e.a === hover || e.b === hover));
            return <line key={`${e.a}-${e.b}`} x1={p.x} y1={p.y} x2={q.x} y2={q.y} stroke={on && hover != null ? "#6b6a65" : EDGE}
              strokeWidth={Math.min(5, 1 + (e.shared || 1) * 0.6)} strokeDasharray={e.type === "shared" ? undefined : "4 3"} opacity={on ? 1 : 0.25} />;
          })}
          {shown.map((n) => {
            const p = pos.get(n.id)!;
            const r = 7 + ((n.score ?? 0) / 100) * 11;
            const dim = near != null && !near.has(n.id);
            const right = Math.cos(p.t) >= 0;
            return (
              <g key={n.id} opacity={dim ? 0.3 : 1} onPointerEnter={() => setHover(n.id)} onFocus={() => setHover(n.id)} style={{ cursor: "pointer" }}>
                <a href={`/themes/${n.slug}`} aria-label={`${n.name} 온도 ${n.score ?? "—"}`}>
                  <circle cx={p.x} cy={p.y} r={r + 8} fill="transparent" />
                  <circle cx={p.x} cy={p.y} r={r} fill={tempColor(n.score)} stroke={SURFACE} strokeWidth={2} />
                  <text x={p.x + (right ? r + 5 : -r - 5)} y={p.y + 4} textAnchor={right ? "start" : "end"} fontSize={12} fill="#1c1c1a">{n.name}</text>
                </a>
              </g>
            );
          })}
        </svg>
        {hover != null && byId.get(hover) && (
          <div className="pointer-events-none absolute left-2 top-2 rounded border border-line bg-white px-3 py-2 text-xs shadow-sm">
            <p className="font-semibold">{byId.get(hover)!.name} · 온도 {byId.get(hover)!.score ?? "—"}</p>
            {vis.filter((e) => e.a === hover || e.b === hover).map((e) => {
              const o = byId.get(e.a === hover ? e.b : e.a)!;
              return <p key={o.id} className="text-muted">{o.name} — {EDGE_LABEL[e.type] ?? e.type}{e.shared ? ` (공유 ${e.shared}종목)` : ""}</p>;
            })}
          </div>
        )}
      </div>
      <figcaption className="mt-1 flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
        <span>원이 크고 진할수록 온도가 높습니다. 실선 = 구성 종목 공유(굵을수록 많이), 점선 = 관리자가 지정한 유사·연관 테마.</span>
        <button className="underline" onClick={() => setTable(!table)}>{table ? "표 닫기" : "표로 보기"}</button>
      </figcaption>
      {table && (
        <table className="mt-2 w-full text-sm">
          <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1 font-medium">테마</th><th className="py-1 font-medium">관계</th><th className="py-1 font-medium">테마</th></tr></thead>
          <tbody>
            {vis.map((e) => (
              <tr key={`${e.a}-${e.b}`} className="border-b border-line/60">
                <td className="py-1"><Link href={`/themes/${byId.get(e.a)!.slug}`} className="hover:underline">{byId.get(e.a)!.name}</Link></td>
                <td className="py-1 text-xs text-muted">{EDGE_LABEL[e.type] ?? e.type}{e.shared ? ` · 공유 ${e.shared}종목` : ""}</td>
                <td className="py-1"><Link href={`/themes/${byId.get(e.b)!.slug}`} className="hover:underline">{byId.get(e.b)!.name}</Link></td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </figure>
  );
}
