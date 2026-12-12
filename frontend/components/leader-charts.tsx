"use client";

import Link from "next/link";
import { useState } from "react";
import { useWidth } from "@/components/charts";

// 순위 열지도: 보라 단일 색상(진할수록 높은 순위). 칸마다 순위 숫자를 함께 적어 색만으로 전달하지 않는다.
// 대비: #3f2a99·#6a4ce2 위 흰 글자 10.5·5.6:1, 나머지 칸은 본문색 6.7:1 이상.
const RAMP = [
  { max: 3, bg: "#3f2a99", fg: "#ffffff", label: "1~3위" },
  { max: 10, bg: "#6a4ce2", fg: "#ffffff", label: "4~10위" },
  { max: 20, bg: "#a996ec", fg: "#1c1c1a", label: "11~20위" },
  { max: 50, bg: "#d4cbf6", fg: "#1c1c1a", label: "21~50위" },
  { max: Infinity, bg: "#efebfc", fg: "#1c1c1a", label: "51위~" },
];

function cell(rank: number | null) {
  if (rank == null) return null;
  return RAMP.find((r) => rank <= r.max)!;
}

export type RankSeries = { code: string; name: string; points: { date: string; rank: number | null; score: number | null }[] };

const short = (d: string) => `${d.slice(5, 7)}.${d.slice(8, 10)}`;

/** 종목(행) × 계산일(열) 순위 열지도. 주도권이 누구에게서 누구로 옮겨 가는지 본다. */
export function RankHeatmap({ dates, series, linkBase }: { dates: string[]; series: RankSeries[]; linkBase?: string }) {
  const [tip, setTip] = useState<{ s: RankSeries; i: number; x: number; y: number } | null>(null);
  if (series.length === 0 || dates.length === 0) return <p className="py-4 text-sm text-muted">순위 이력이 없습니다.</p>;
  const shown = dates.length > 20 ? dates.slice(-20) : dates;
  const off = dates.length - shown.length;
  return (
    <figure>
      <div className="relative overflow-x-auto" onPointerLeave={() => setTip(null)}>
        <table className="border-separate text-xs" style={{ borderSpacing: 2, fontVariantNumeric: "tabular-nums" }}
          aria-label="주도주 순위 변화(행: 종목, 열: 계산일, 값: 전체 순위)">
          <thead>
            <tr>
              <th className="sticky left-0 bg-paper pr-2 text-left font-medium text-muted">종목</th>
              {shown.map((d) => <th key={d} className="min-w-[30px] px-0.5 text-center font-normal text-muted">{short(d)}</th>)}
            </tr>
          </thead>
          <tbody>
            {series.map((s) => (
              <tr key={s.code}>
                <th scope="row" className="sticky left-0 max-w-[9rem] truncate bg-paper pr-2 text-left font-medium">
                  {linkBase ? <Link href={`${linkBase}/${s.code}`} className="hover:underline">{s.name}</Link> : s.name}
                </th>
                {s.points.slice(off).map((p, i) => {
                  const c = cell(p.rank);
                  return (
                    <td
                      key={p.date}
                      tabIndex={0}
                      className="h-7 min-w-[30px] rounded text-center outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
                      style={c ? { background: c.bg, color: c.fg } : { border: "1px dashed #e4e1d8", color: "#6b6a65" }}
                      onPointerEnter={(e) => setTip({ s, i: i + off, x: (e.currentTarget as HTMLElement).offsetLeft, y: (e.currentTarget as HTMLElement).offsetTop })}
                      onFocus={(e) => setTip({ s, i: i + off, x: e.currentTarget.offsetLeft, y: e.currentTarget.offsetTop })}
                      onBlur={() => setTip(null)}
                      aria-label={`${s.name} ${p.date} ${p.rank ? `${p.rank}위` : "순위 밖"}`}
                    >
                      {p.rank ?? "·"}
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
        {tip && (
          <div className="pointer-events-none absolute z-10 rounded border border-line bg-white px-2.5 py-1.5 text-xs shadow-sm"
            style={{ left: Math.max(0, tip.x - 40), top: tip.y + 32 }} role="status">
            <div className="font-semibold text-ink">{tip.s.name} · {tip.s.points[tip.i].rank ? `${tip.s.points[tip.i].rank}위` : "순위 밖"}</div>
            <div className="text-muted">{tip.s.points[tip.i].date}{tip.s.points[tip.i].score != null && ` · 점수 ${tip.s.points[tip.i].score}`}</div>
          </div>
        )}
      </div>
      <ul className="mt-2 flex flex-wrap gap-3 text-xs text-muted">
        {RAMP.map((r) => (
          <li key={r.label} className="flex items-center gap-1.5">
            <span className="inline-block h-2.5 w-3.5 rounded-sm" style={{ background: r.bg }} />{r.label}
          </li>
        ))}
        <li className="flex items-center gap-1.5"><span className="inline-block h-2.5 w-3.5 rounded-sm border border-dashed border-line" />순위 밖(·)</li>
      </ul>
    </figure>
  );
}

export type Component = {
  available: boolean;
  score?: number;
  reason?: string;
  [k: string]: unknown;
};

/** 점수 구성: 지표별 백분위 점수(0~100) 막대 + 적용 가중치. 미확보 지표는 점선 칸과 사유. */
export function ScoreBars({ components, labels, weights }: {
  components: Record<string, Component>;
  labels: Record<string, string>;
  weights: Record<string, number>;
}) {
  return (
    <ul className="space-y-2.5">
      {Object.keys(labels).map((k) => {
        const c = components[k];
        if (!c) return null;
        return (
          <li key={k} className="grid grid-cols-[8.5rem_1fr_5.5rem] items-center gap-3 text-sm max-sm:grid-cols-[6.5rem_1fr_5rem]">
            <span className="truncate">{labels[k]}</span>
            {c.available && c.score != null ? (
              <span className="relative h-3.5 rounded bg-line/60" role="img" aria-label={`${labels[k]} ${c.score}점`}>
                <span className="absolute inset-y-0 left-0 rounded" style={{ width: `${c.score}%`, background: "#6a4ce2" }} />
              </span>
            ) : (
              <span className="truncate rounded border border-dashed border-line px-2 text-xs leading-5 text-muted" title={c.reason}>
                미확보 — {c.reason}
              </span>
            )}
            <span className="whitespace-nowrap text-right text-xs" style={{ fontVariantNumeric: "tabular-nums" }}>
              {c.available && c.score != null ? <><b className="text-ink">{Math.round(c.score)}</b><span className="text-muted"> · {Math.round(weights[k] ?? 0)}%</span></> : <span className="text-muted">제외</span>}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

/** 순매수(+)/순매도(−) 막대. 한국 시장 관례대로 매수 빨강·매도 파랑, 기준선 0. 단일 계열. */
export function NetBars({ title, points, format, posLabel = "▲ 순매수", negLabel = "▼ 순매도", xLabel = (x) => x.slice(5) }: {
  title: string;
  points: { x: string; y: number }[];
  format: (v: number) => string;
  posLabel?: string;
  negLabel?: string;
  xLabel?: (x: string) => string;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  if (points.length === 0) return <p className="py-4 text-sm text-muted">데이터 없음</p>;
  const H = 120;
  const m = { top: 8, bottom: 18, left: 4, right: 4 };
  const W = Math.max(width, 100);
  const ih = H - m.top - m.bottom;
  const maxAbs = Math.max(...points.map((p) => Math.abs(p.y)), 1);
  const zero = m.top + ih / 2;
  const slot = (W - m.left - m.right) / points.length;
  const bw = Math.max(2, slot - 2);
  const h = hover != null ? points[hover] : null;
  return (
    <figure className="min-w-0">
      <figcaption className="mb-1 text-xs font-medium text-muted">{title}</figcaption>
      <div ref={ref} className="relative w-full" onPointerLeave={() => setHover(null)}>
        {width > 0 && (
          <svg width={W} height={H} role="img" aria-label={`${title}: ${points.length}개, 마지막 ${format(points[points.length - 1].y)}`}>
            <line x1={m.left} x2={W - m.right} y1={zero} y2={zero} stroke="#6b6a65" strokeWidth={1} />
            {points.map((p, i) => {
              const hgt = (Math.abs(p.y) / maxAbs) * (ih / 2);
              const x = m.left + i * slot + (slot - bw) / 2;
              return (
                <g key={p.x}>
                  <rect x={x} y={p.y >= 0 ? zero - hgt : zero} width={bw} height={Math.max(hgt, 0.5)} rx={Math.min(2, bw / 2)}
                    fill={p.y >= 0 ? "#c62828" : "#1565c0"} opacity={hover == null || hover === i ? 1 : 0.45} />
                  <rect x={m.left + i * slot} y={m.top} width={slot} height={ih} fill="transparent"
                    onPointerEnter={() => setHover(i)} />
                </g>
              );
            })}
            <text x={m.left} y={H - 4} fontSize={10} fill="#6b6a65">{xLabel(points[0].x)}</text>
            <text x={W - m.right} y={H - 4} fontSize={10} fill="#6b6a65" textAnchor="end">{xLabel(points[points.length - 1].x)}</text>
          </svg>
        )}
        {h && hover != null && (
          <div className="pointer-events-none absolute top-0 rounded border border-line bg-white px-2 py-1 text-xs shadow-sm"
            style={{ left: Math.min(Math.max(m.left + hover * slot - 50, 0), W - 130) }} role="status">
            <div className="font-semibold">{h.y >= 0 ? posLabel : negLabel} {format(Math.abs(h.y))}</div>
            <div className="text-muted">{h.x}</div>
          </div>
        )}
      </div>
      <details className="mt-1 text-xs text-muted">
        <summary className="cursor-pointer select-none">표로 보기</summary>
        <table className="mt-1 w-full" style={{ fontVariantNumeric: "tabular-nums" }}>
          <tbody>
            {[...points].reverse().map((p) => (
              <tr key={p.x} className="border-b border-line/60">
                <td className="py-0.5 pr-3">{p.x}</td>
                <td className="py-0.5 text-right text-ink">{p.y >= 0 ? "▲ " : "▼ "}{format(Math.abs(p.y))}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
