"use client";

import { useEffect, useRef, useState } from "react";

// 단일 계열 선은 상승(빨강)/하락(파랑) 의미가 없는 보라색을 쓴다(검증: validate_palette.js, 배경 #fbfaf7).
const SERIES = "#6a4ce2";
const GRID = "#e4e1d8";
const AXIS_TEXT = "#6b6a65";
const SURFACE = "#fbfaf7";

export function useWidth<T extends HTMLElement>(): [React.RefObject<T | null>, number] {
  const ref = useRef<T>(null);
  const [w, setW] = useState(0);
  useEffect(() => {
    if (!ref.current) return;
    const ro = new ResizeObserver(([e]) => setW(Math.floor(e.contentRect.width)));
    ro.observe(ref.current);
    return () => ro.disconnect();
  }, []);
  return [ref, w];
}

function niceTicks(min: number, max: number, count = 4): number[] {
  if (min === max) {
    const pad = Math.abs(min) * 0.01 || 1;
    min -= pad;
    max += pad;
  }
  const raw = (max - min) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((s) => s >= raw) ?? raw;
  const start = Math.floor(min / step) * step;
  const out: number[] = [];
  // 마지막 눈금이 최댓값 이상이 될 때까지(데이터가 그림 영역 밖으로 나가지 않도록)
  for (let v = start; out.length === 0 || out[out.length - 1] < max; v += step) out.push(Number(v.toFixed(10)));
  return out;
}

function tickLabel(v: number): string {
  const a = Math.abs(v);
  if (a >= 10000) return v.toLocaleString("ko-KR", { maximumFractionDigits: 0 });
  if (a >= 100) return v.toLocaleString("ko-KR", { maximumFractionDigits: 0 });
  return v.toLocaleString("ko-KR", { maximumFractionDigits: 2 });
}

export type Point = { x: string; y: number };

/** 단일 계열 선 차트: 2px 선, 10% 면, 끝점 r4 + 표면 링, 끝값 라벨, 십자선 툴팁, 표 보기. */
export function LineChart({
  title,
  points,
  height = 180,
  format = (v) => v.toLocaleString("ko-KR", { maximumFractionDigits: 2 }),
  xLabel = (x) => x,
  invert = false,
}: {
  title: string;
  points: Point[];
  height?: number;
  format?: (v: number) => string;
  xLabel?: (x: string) => string;
  /** 값이 작을수록 위(순위 등). 면 채우기는 생략한다. */
  invert?: boolean;
}) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  if (points.length < 2) {
    return <p className="py-6 text-sm text-muted">그래프를 그릴 데이터가 부족합니다(2개 미만).</p>;
  }
  const m = { top: 12, right: 64, bottom: 24, left: 52 };
  const W = Math.max(width, 280);
  const iw = W - m.left - m.right;
  const ih = height - m.top - m.bottom;
  const ys = points.map((p) => p.y);
  const ticks = niceTicks(Math.min(...ys), Math.max(...ys));
  const y0 = ticks[0];
  const y1 = ticks[ticks.length - 1];
  const sx = (i: number) => m.left + (i / (points.length - 1)) * iw;
  const sy = (v: number) =>
    invert ? m.top + ((v - y0) / (y1 - y0 || 1)) * ih : m.top + ih - ((v - y0) / (y1 - y0 || 1)) * ih;
  const path = points.map((p, i) => `${i ? "L" : "M"}${sx(i).toFixed(1)},${sy(p.y).toFixed(1)}`).join("");
  const area = `${path}L${sx(points.length - 1).toFixed(1)},${m.top + ih}L${m.left},${m.top + ih}Z`;
  const last = points[points.length - 1];
  const xIdx = [0, Math.floor((points.length - 1) / 2), points.length - 1];

  function pick(clientX: number, rect: DOMRect) {
    const x = clientX - rect.left - m.left;
    setHover(Math.max(0, Math.min(points.length - 1, Math.round((x / iw) * (points.length - 1)))));
  }

  const h = hover != null ? points[hover] : null;
  return (
    <figure className="w-full">
      <div ref={ref} className="relative w-full">
        {width > 0 && (
          <svg
            width={W}
            height={height}
            role="img"
            aria-label={`${title}: ${xLabel(points[0].x)}부터 ${xLabel(last.x)}까지, 최근값 ${format(last.y)}`}
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key === "ArrowLeft") setHover((v) => Math.max(0, (v ?? points.length) - 1));
              if (e.key === "ArrowRight") setHover((v) => Math.min(points.length - 1, (v ?? -1) + 1));
              if (e.key === "Escape") setHover(null);
            }}
            onBlur={() => setHover(null)}
            className="outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
          >
            {ticks.map((t) => (
              <g key={t}>
                <line x1={m.left} x2={m.left + iw} y1={sy(t)} y2={sy(t)} stroke={GRID} strokeWidth={1} />
                <text x={m.left - 8} y={sy(t)} dy="0.32em" textAnchor="end" fontSize={11} fill={AXIS_TEXT}
                  style={{ fontVariantNumeric: "tabular-nums" }}>
                  {tickLabel(t)}
                </text>
              </g>
            ))}
            {xIdx.map((i, k) => (
              <text key={i} x={sx(i)} y={height - 6} fontSize={11} fill={AXIS_TEXT}
                textAnchor={k === 0 ? "start" : k === 2 ? "end" : "middle"}>
                {xLabel(points[i].x)}
              </text>
            ))}
            {!invert && <path d={area} fill={SERIES} opacity={0.1} />}
            <path d={path} fill="none" stroke={SERIES} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
            {h && hover != null && (
              <line x1={sx(hover)} x2={sx(hover)} y1={m.top} y2={m.top + ih} stroke={AXIS_TEXT} strokeWidth={1} />
            )}
            <circle cx={sx(points.length - 1)} cy={sy(last.y)} r={4} fill={SERIES} stroke={SURFACE} strokeWidth={2} />
            {h && hover != null && hover !== points.length - 1 && (
              <circle cx={sx(hover)} cy={sy(h.y)} r={4} fill={SERIES} stroke={SURFACE} strokeWidth={2} />
            )}
            <text x={sx(points.length - 1) + 8} y={sy(last.y)} dy="0.32em" fontSize={12} fontWeight={600} fill="#1c1c1a">
              {format(last.y)}
            </text>
            <rect
              x={m.left}
              y={m.top}
              width={iw}
              height={ih}
              fill="transparent"
              onPointerMove={(e) => pick(e.clientX, e.currentTarget.ownerSVGElement!.getBoundingClientRect())}
              onPointerLeave={() => setHover(null)}
            />
          </svg>
        )}
        {h && hover != null && (
          <div
            className="pointer-events-none absolute top-1 rounded border border-line bg-white px-2.5 py-1.5 text-xs shadow-sm"
            style={{ left: Math.min(Math.max(sx(hover) - 60, 0), W - 140) }}
            role="status"
          >
            <div className="font-semibold text-ink">{format(h.y)}</div>
            <div className="flex items-center gap-1.5 text-muted">
              <span className="inline-block h-0.5 w-3" style={{ background: SERIES }} />
              {xLabel(h.x)}
            </div>
          </div>
        )}
      </div>
      <details className="mt-1 text-xs text-muted">
        <summary className="cursor-pointer select-none">표로 보기</summary>
        <div className="mt-2 max-h-56 overflow-auto">
          <table className="w-full text-left" style={{ fontVariantNumeric: "tabular-nums" }}>
            <thead>
              <tr className="border-b border-line">
                <th className="py-1 pr-4 font-medium">기준</th>
                <th className="py-1 text-right font-medium">{title}</th>
              </tr>
            </thead>
            <tbody>
              {[...points].reverse().map((p) => (
                <tr key={p.x} className="border-b border-line/60">
                  <td className="py-1 pr-4">{xLabel(p.x)}</td>
                  <td className="py-1 text-right text-ink">{format(p.y)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

// 상승·보합·하락: 한국 시장 관례의 빨강·회색·파랑(발산형, 중립 중간값). 블록 안 숫자 + 범례 이름 + 기호.
const BREADTH = [
  { key: "up", name: "상승 ▲", color: "#c62828" },
  { key: "flat", name: "보합 ―", color: "#8a867c" },
  { key: "down", name: "하락 ▼", color: "#1565c0" },
] as const;

/** 상승·보합·하락 종목 수를 한 막대(전체=종목 수)로 보여준다. */
export function BreadthBar({ up, flat, down }: { up: number; flat: number; down: number }) {
  const [ref, width] = useWidth<HTMLDivElement>();
  const vals = { up, flat, down };
  const total = up + flat + down || 1;
  const parts = BREADTH.filter((p) => vals[p.key] > 0);
  const gaps = (parts.length - 1) * 2;
  const label = BREADTH.map((p) => `${p.name.slice(0, 2)} ${vals[p.key]}개(${Math.round((vals[p.key] / total) * 100)}%)`).join(", ");
  return (
    <div>
      <div ref={ref} className="flex h-7 w-full min-w-0 gap-[2px]" role="img" aria-label={`종목 등락 분포: ${label}`}>
        {parts.map((p) => {
            const w = ((width - gaps) * vals[p.key]) / total;
            const text = `${vals[p.key].toLocaleString("ko-KR")}`;
            const fits = width > 0 && w >= text.length * 8 + 16;
            return (
              <div
                key={p.key}
                className="flex h-7 shrink-0 items-center overflow-hidden rounded px-2 text-xs font-semibold text-white"
                // 너비는 비율(%)로 지정해 부모 폭 측정값이 다시 부모를 넓히는 순환을 막는다. 측정값은 숫자 표시 여부에만 쓴다.
                style={{ width: `calc((100% - ${gaps}px) * ${vals[p.key] / total})`, background: p.color }}
                title={`${p.name.slice(0, 2)} ${vals[p.key]}개 (${Math.round((vals[p.key] / total) * 100)}%)`}
              >
                {fits ? text : ""}
              </div>
            );
          })}
      </div>
      <ul className="mt-2 flex flex-wrap gap-4 text-xs text-muted">
        {BREADTH.map((p) => {
          const w = width > 0 ? ((width - gaps) * vals[p.key]) / total : 0;
          const shown = w >= `${vals[p.key]}`.length * 8 + 16;
          return (
            <li key={p.key} className="flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: p.color }} />
              {p.name}
              {!shown && <span className="text-ink">{vals[p.key].toLocaleString("ko-KR")}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
