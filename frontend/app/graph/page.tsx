"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useState } from "react";
import { useWidth } from "@/components/charts";
import { BlockedNote, Empty, H2, PublicShell } from "@/components/public";
import { type Blocked, publicApi } from "@/lib/public";

type GNode = { id: string; type: "stock" | "theme" | "sector"; label: string; depth: number; code?: string; slug?: string; market?: string; level?: number };
type Evidence = { source_type: string; excerpt: string | null; excerpt_hidden?: boolean; rcept_no?: string; report_name?: string; section_key?: string };
type GEdge = { source: string; target: string; type: string; label: string; relation_type?: string; evidence?: Evidence[] };
type Resp =
  | Blocked
  | { blocked: false; available: false }
  | {
      blocked: false; available: true; center: string; depth: number; nodes: GNode[]; edges: GEdge[]; truncated: boolean;
      max_nodes: number; counts: Record<string, number>; note: string;
      labels: { nodes: Record<string, string>; edges: Record<string, string> };
    };

// 노드 종류는 모양+색+범례로(색만으로 구분하지 않음)
const NODE_STYLE: Record<string, { fill: string; name: string }> = {
  theme: { fill: "#6a4ce2", name: "테마" },
  stock: { fill: "#1f4e79", name: "종목" },
  sector: { fill: "#6b6a65", name: "업종" },
};
const EDGE_STYLE: Record<string, { stroke: string; width: number; dash?: string; name: string }> = {
  member: { stroke: "#b9b5aa", width: 1.2, name: "테마 구성 종목" },
  parent: { stroke: "#6b6a65", width: 2, name: "상위·하위 테마" },
  theme_rel: { stroke: "#a996ec", width: 1.5, dash: "5 4", name: "유사·연관 테마" },
  sector: { stroke: "#b9b5aa", width: 1.2, dash: "2 3", name: "같은 업종" },
  company: { stroke: "#3f2a99", width: 2.4, name: "기업 관계(승인됨)" },
};
const ORDER: Record<string, number> = { theme: 0, stock: 1, sector: 2 };

function Shape({ type, x, y, r, center, dim }: { type: string; x: number; y: number; r: number; center: boolean; dim: boolean }) {
  const fill = NODE_STYLE[type]?.fill ?? "#6b6a65";
  const common = { fill, stroke: center ? "#1c1c1a" : "#fbfaf7", strokeWidth: center ? 2.5 : 2, opacity: dim ? 0.25 : 1 };
  if (type === "theme") return <polygon points={`${x},${y - r * 1.2} ${x + r * 1.2},${y} ${x},${y + r * 1.2} ${x - r * 1.2},${y}`} {...common} />;
  if (type === "sector") return <rect x={x - r} y={y - r} width={r * 2} height={r * 2} rx={2} {...common} />;
  return <circle cx={x} cy={y} r={r} {...common} />;
}

function layout(nodes: GNode[], edges: GEdge[], center: string, w: number, h: number) {
  const cx = w / 2, cy = h / 2, m = Math.min(w, h);
  const maxDepth = Math.max(0, ...nodes.map((n) => n.depth));
  const r1 = maxDepth >= 2 ? m * 0.24 : m * 0.36;
  const r2 = m * 0.42;
  const pos = new Map<string, { x: number; y: number; a: number }>();
  pos.set(center, { x: cx, y: cy, a: 0 });
  const ring1 = nodes.filter((n) => n.depth === 1).sort((a, b) => ORDER[a.type] - ORDER[b.type] || a.label.localeCompare(b.label));
  ring1.forEach((n, i) => {
    const a = (i / Math.max(ring1.length, 1)) * Math.PI * 2 - Math.PI / 2;
    pos.set(n.id, { x: cx + r1 * Math.cos(a), y: cy + r1 * Math.sin(a), a });
  });
  // 2단계 노드: 이어진 1단계 노드 방향의 평균 각도 근처에, 순서를 지키며 고르게 편다
  const nb = new Map<string, string[]>();
  edges.forEach((e) => {
    nb.set(e.source, [...(nb.get(e.source) ?? []), e.target]);
    nb.set(e.target, [...(nb.get(e.target) ?? []), e.source]);
  });
  const ring2 = nodes.filter((n) => n.depth >= 2).map((n) => {
    const as = (nb.get(n.id) ?? []).map((k) => pos.get(k)).filter((p): p is { x: number; y: number; a: number } => !!p && p.x !== cx);
    const a = as.length ? Math.atan2(as.reduce((s, p) => s + Math.sin(p.a), 0), as.reduce((s, p) => s + Math.cos(p.a), 0)) : 0;
    return { n, a };
  }).sort((p, q) => p.a - q.a);
  const step = (Math.PI * 2) / Math.max(ring2.length, 1);
  const off = ring2.length ? ring2.reduce((s, p, i) => s + (p.a - i * step), 0) / ring2.length : 0;
  ring2.forEach((p, i) => {
    const a = off + i * step;
    pos.set(p.n.id, { x: cx + r2 * Math.cos(a), y: cy + r2 * Math.sin(a), a });
  });
  return pos;
}

function short(s: string, n: number) {
  return s.length > n ? `${s.slice(0, n - 1)}…` : s;
}

function Graph({ data, onPick }: { data: Extract<Resp, { available: true }>; onPick: (id: string) => void }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<string | null>(null);
  const h = w < 640 ? Math.round(w * 1.15) : 620;
  const pos = useMemo(() => (w ? layout(data.nodes, data.edges, data.center, w, h) : null), [data, w, h]);
  const linked = useMemo(() => {
    if (!hover) return null;
    const s = new Set([hover]);
    data.edges.forEach((e) => { if (e.source === hover) s.add(e.target); if (e.target === hover) s.add(e.source); });
    return s;
  }, [hover, data.edges]);
  const byId = useMemo(() => new Map(data.nodes.map((n) => [n.id, n])), [data.nodes]);
  const narrow = w < 640;
  const hn = hover ? byId.get(hover) : null;
  const hp = hover && pos ? pos.get(hover) : null;
  const deg = hover ? data.edges.filter((e) => e.source === hover || e.target === hover).length : 0;

  return (
    <div ref={ref} className="relative w-full">
      {pos && (
        <svg width={w} height={h} role="img" aria-label="지식 그래프(아래 표에 같은 내용)" onMouseLeave={() => setHover(null)}>
          {data.edges.map((e, i) => {
            const a = pos.get(e.source), b = pos.get(e.target);
            if (!a || !b) return null;
            const st = EDGE_STYLE[e.type] ?? EDGE_STYLE.member;
            const on = !linked || (linked.has(e.source) && linked.has(e.target) && (e.source === hover || e.target === hover));
            return <line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke={st.stroke} strokeWidth={on && hover ? st.width + 0.8 : st.width}
              strokeDasharray={st.dash} opacity={on ? 1 : 0.12} strokeLinecap="round" />;
          })}
          {data.nodes.map((n) => {
            const p = pos.get(n.id);
            if (!p) return null;
            const isC = n.id === data.center;
            const r = isC ? 11 : n.depth === 1 ? 7 : 5;
            const dim = !!linked && !linked.has(n.id);
            const showLabel = isC || n.depth === 1 || !narrow || (linked?.has(n.id) ?? false);
            const text = short(n.label, narrow ? 7 : 12);
            const fs = isC ? 13 : 11;
            const tw = text.length * fs * 0.95; // 한글 기준 대략 폭(가장자리에서 잘리지 않게)
            let anchor: "start" | "middle" | "end" = "middle";
            let lx = p.x, ly = p.y + r + (isC ? 16 : 13);
            if (isC || narrow) {
              lx = Math.min(Math.max(p.x, tw / 2 + 2), w - tw / 2 - 2);
            } else {
              let right = Math.cos(p.a) >= -0.01;
              if (right && p.x + r + 5 + tw > w) right = false;
              else if (!right && p.x - r - 5 - tw < 0) right = true;
              anchor = right ? "start" : "end";
              lx = p.x + (right ? r + 5 : -(r + 5));
              ly = p.y + 4;
            }
            return (
              <g key={n.id} className="cursor-pointer" onMouseEnter={() => setHover(n.id)} onFocus={() => setHover(n.id)}
                onClick={() => onPick(n.id)} tabIndex={0} role="button" aria-label={`${n.label}(${NODE_STYLE[n.type]?.name}) 중심으로 보기`}
                onKeyDown={(ev) => { if (ev.key === "Enter") onPick(n.id); }}>
                <circle cx={p.x} cy={p.y} r={Math.max(r + 8, 14)} fill="transparent" />
                <Shape type={n.type} x={p.x} y={p.y} r={r} center={isC} dim={dim} />
                {showLabel && (
                  <text x={lx} y={ly} textAnchor={anchor} fontSize={fs}
                    fontWeight={isC ? 600 : 400} fill="#1c1c1a" opacity={dim ? 0.3 : 1}
                    style={{ paintOrder: "stroke", stroke: "#fbfaf7", strokeWidth: 3 }}>
                    {text}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      )}
      {hn && hp && (
        <div className="pointer-events-none absolute z-10 rounded border border-line bg-paper px-3 py-2 text-xs shadow-sm"
          style={{ left: Math.min(Math.max(hp.x + 12, 0), w - 180), top: Math.max(hp.y - 56, 0), width: 170 }}>
          <p className="font-semibold">{hn.label}</p>
          <p className="text-muted">{NODE_STYLE[hn.type]?.name}{hn.code ? ` · ${hn.code}` : ""}{hn.market ? ` · ${hn.market}` : ""}</p>
          <p className="text-muted">연결 {deg}개 · 누르면 중심으로</p>
        </div>
      )}
    </div>
  );
}

function Legend() {
  return (
    <div className="flex flex-wrap gap-x-5 gap-y-2 text-xs text-muted">
      {Object.entries(NODE_STYLE).map(([k, v]) => (
        <span key={k} className="flex items-center gap-1.5">
          <svg width="16" height="16" aria-hidden><Shape type={k} x={8} y={8} r={5} center={false} dim={false} /></svg>{v.name}
        </span>
      ))}
      {Object.entries(EDGE_STYLE).map(([k, v]) => (
        <span key={k} className="flex items-center gap-1.5">
          <svg width="26" height="10" aria-hidden><line x1="1" y1="5" x2="25" y2="5" stroke={v.stroke} strokeWidth={v.width + 0.4} strokeDasharray={v.dash} strokeLinecap="round" /></svg>{v.name}
        </span>
      ))}
    </div>
  );
}

function nodeLink(n: GNode | undefined) {
  if (!n) return "—";
  if (n.type === "stock" && n.code) return <Link href={`/stocks/${n.code}`} className="hover:underline">{n.label}</Link>;
  if (n.type === "theme" && n.slug) return <Link href={`/themes/${n.slug}`} className="hover:underline">{n.label}</Link>;
  return n.label;
}

export default function GraphPage() {
  const [center, setCenter] = useState<string | null>(null);
  const [depth, setDepth] = useState(1);
  const [ready, setReady] = useState(false);
  const [data, setData] = useState<Resp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [code, setCode] = useState("");

  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    setCenter(q.get("center"));
    setDepth(q.get("depth") === "2" ? 2 : 1);
    setReady(true);
  }, []);
  const load = useCallback(() => {
    setError(null);
    const q = new URLSearchParams({ depth: String(depth) });
    if (center) q.set("center", center);
    publicApi<Resp>(`/api/public/graph?${q}`).then(setData).catch((e) => setError(e.message));
  }, [center, depth]);
  useEffect(() => { if (ready) load(); }, [ready, load]);
  const pick = useCallback((id: string) => {
    setCenter(id);
    const q = new URLSearchParams({ center: id, depth: String(depth) });
    window.history.replaceState(null, "", `/graph?${q}`);
  }, [depth]);

  const ok = data && !data.blocked && data.available ? data : null;
  const byId = useMemo(() => new Map((ok?.nodes ?? []).map((n) => [n.id, n])), [ok]);
  const centerNode = ok ? byId.get(ok.center) : undefined;
  const edges = useMemo(() => (ok ? [...ok.edges].sort((a, b) => (a.type === "company" ? -1 : 0) - (b.type === "company" ? -1 : 0)) : []), [ok]);

  return (
    <PublicShell active="/archive">
      <p className="text-sm"><Link href="/archive" className="text-muted hover:text-ink">← 금융 아카이브</Link></p>
      <h1 className="mt-2 font-serif text-3xl font-semibold">금융 지식 그래프</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
        종목·테마·업종과 기업 간 관계를 한 장에 잇습니다. 노드를 누르면 그 노드를 중심으로 다시 그립니다.
        연결은 사업상 관계(테마 구성·계열회사·출자 등)를 뜻하며, 주가가 함께 움직인다는 뜻이 아닙니다.
      </p>

      <div className="mt-6 flex flex-wrap items-end gap-3 text-sm">
        <div className="flex rounded border border-line" role="group" aria-label="연결 단계">
          {[1, 2].map((d) => (
            <button key={d} onClick={() => { setDepth(d); if (center) window.history.replaceState(null, "", `/graph?center=${encodeURIComponent(center)}&depth=${d}`); }}
              className={`px-3 py-1.5 ${depth === d ? "bg-ink text-paper" : "hover:bg-line/40"}`} aria-pressed={depth === d}>
              {d}단계
            </button>
          ))}
        </div>
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); const c = code.trim(); if (/^[0-9A-Z]{6}$/i.test(c)) pick(`stock:${c.toUpperCase()}`); }}>
          <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="종목코드 6자리" inputMode="numeric"
            className="w-32 rounded border border-line bg-paper px-2 py-1.5" aria-label="종목코드로 중심 바꾸기" />
          <button className="rounded border border-line px-3 py-1.5 hover:border-ink">보기</button>
        </form>
        {center && <button onClick={() => { setCenter(null); window.history.replaceState(null, "", "/graph"); }} className="text-muted hover:text-ink">기본(관심 1위 테마)으로</button>}
      </div>

      {error && <p className="mt-6 text-sm text-warn">불러오지 못했습니다: {error}</p>}
      {data?.blocked && <div className="mt-6"><BlockedNote message={data.message} datasets={data.datasets} /></div>}
      {data && !data.blocked && !data.available && <div className="mt-6"><Empty>아직 테마나 기업 관계가 등록되지 않았습니다.</Empty></div>}

      {ok && (
        <>
          <section className="mt-6">
            <H2 aside={<span className="text-xs text-muted">노드 {ok.nodes.length}개 · 연결 {ok.edges.length}개{ok.truncated ? ` · 최대 ${ok.max_nodes}개까지만 표시` : ""}</span>}>
              {centerNode?.label ?? ok.center} <span className="text-base font-normal text-muted">({centerNode ? NODE_STYLE[centerNode.type]?.name : ""} 중심 · {ok.depth}단계)</span>
            </H2>
            {centerNode?.type === "stock" && centerNode.code && (
              <p className="-mt-2 mb-3 text-sm"><Link href={`/stocks/${centerNode.code}`} className="text-accent hover:underline">기업 이야기 보기 →</Link></p>
            )}
            <Legend />
            <div className="mt-3 rounded border border-line">
              <Graph data={ok} onPick={pick} />
            </div>
            <p className="mt-2 text-xs leading-5 text-muted">{ok.note}</p>
          </section>

          <section className="mt-10">
            <H2>연결 목록</H2>
            <p className="-mt-2 mb-3 text-xs text-muted">그래프와 같은 내용입니다. 기업 관계는 사업보고서 원문 문장이나 관리자 확인 메모를 근거로 승인한 것만 싣습니다.</p>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[560px] text-sm">
                <thead className="text-left text-xs text-muted">
                  <tr className="border-b border-line"><th className="py-2 pr-3">종류</th><th className="pr-3">한쪽</th><th className="pr-3">관계</th><th className="pr-3">다른 쪽</th><th>근거</th></tr>
                </thead>
                <tbody>
                  {edges.map((e, i) => (
                    <tr key={i} className="border-b border-line/60 align-top">
                      <td className="py-2 pr-3 text-xs text-muted">{EDGE_STYLE[e.type]?.name ?? e.type}</td>
                      <td className="py-2 pr-3">{nodeLink(byId.get(e.source))}</td>
                      <td className="py-2 pr-3">{e.label}</td>
                      <td className="py-2 pr-3">{nodeLink(byId.get(e.target))}</td>
                      <td className="py-2 text-xs leading-5 text-muted">
                        {(e.evidence ?? []).map((ev, j) => (
                          <div key={j}>
                            {ev.source_type === "business_report" ? (
                              <>
                                {ev.excerpt ? `“${ev.excerpt}” ` : ev.excerpt_hidden ? "원문 문장은 데이터 이용 권한 확인 후 공개 · " : ""}
                                {ev.rcept_no && <a href={`https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${ev.rcept_no}`} target="_blank" rel="noreferrer" className="text-accent hover:underline">{ev.report_name ?? "사업보고서"}</a>}
                              </>
                            ) : (
                              <>관리자 확인: {ev.excerpt}</>
                            )}
                          </div>
                        ))}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </PublicShell>
  );
}
