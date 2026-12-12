"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { LineChart, useWidth } from "@/components/charts";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { type Blocked, fmtKrw, num, publicApi } from "@/lib/public";

type Rel = { key: string; name: string; unit: string | null; months: number; corr_same: number | null; corr_lead1: number | null;
  series: { month: string; macro_change: number; market_ret: number }[] };
type Resp =
  | Blocked
  | { blocked: false; available: false; macro_relations?: unknown }
  | {
      blocked: false; available: true; market: string; first: string; last: string; note: string;
      yearly: { year: number; days: number; partial: boolean; ret_cw: number | null; ret_eq: number | null; mdd: number | null; up_ratio_avg: number | null; tv_avg: number | null }[];
      monthly: { month: string; days: number; ret_cw: number | null }[];
      level: { date: string; level: number | null }[];
      macro_relations: { available: boolean; hidden?: boolean; datasets?: string[]; items?: Rel[]; note?: string; min_months?: number };
    };

/** 월 수익률 칸: 상승 빨강·하락 파랑(한국 시장 관례), 크기는 진하기. 숫자를 함께 쓴다. */
function cell(v: number | null): React.CSSProperties {
  if (v == null) return { background: "transparent" };
  const a = Math.min(Math.abs(v) / 8, 1);
  const up = [198, 40, 40], dn = [21, 101, 192];
  const c = v >= 0 ? up : dn;
  return { background: `rgba(${c[0]},${c[1]},${c[2]},${0.08 + a * 0.6})`, color: a > 0.6 ? "#fff" : "#1c1c1a" };
}

function Scatter({ rel }: { rel: Rel }) {
  const [ref, w] = useWidth<HTMLDivElement>();
  const [hover, setHover] = useState<number | null>(null);
  const W = Math.max(w, 260), H = 220, m = { l: 44, r: 12, t: 10, b: 30 };
  const xs = rel.series.map((p) => p.macro_change), ys = rel.series.map((p) => p.market_ret);
  if (xs.length < 2) return <p className="text-sm text-muted">점이 부족합니다.</p>;
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys, 0), y1 = Math.max(...ys, 0);
  const sx = (v: number) => m.l + ((v - x0) / (x1 - x0 || 1)) * (W - m.l - m.r);
  const sy = (v: number) => m.t + (1 - (v - y0) / (y1 - y0 || 1)) * (H - m.t - m.b);
  const h = hover != null ? rel.series[hover] : null;
  return (
    <figure className="min-w-0">
      <div ref={ref} className="relative w-full">
        {w > 0 && (
          <svg width={W} height={H} role="img" aria-label={`${rel.name} 월간 변화와 시장 월수익률 산점도, ${rel.series.length}개월`}>
            <line x1={m.l} x2={W - m.r} y1={sy(0)} y2={sy(0)} stroke="#e4e1d8" />
            <text x={4} y={sy(y1) + 4} fontSize={10} fill="#6b6a65">{num(y1, 1)}%</text>
            <text x={4} y={sy(y0)} fontSize={10} fill="#6b6a65">{num(y0, 1)}%</text>
            <text x={m.l} y={H - 8} fontSize={10} fill="#6b6a65">{num(x0, 2)}</text>
            <text x={W - m.r} y={H - 8} fontSize={10} fill="#6b6a65" textAnchor="end">{num(x1, 2)} ({rel.unit ?? ""} 변화)</text>
            {rel.series.map((p, i) => (
              <g key={p.month}>
                <circle cx={sx(p.macro_change)} cy={sy(p.market_ret)} r={hover === i ? 6 : 4.5} fill="#6a4ce2" stroke="#fbfaf7" strokeWidth={2} opacity={hover == null || hover === i ? 0.9 : 0.4} />
                <circle cx={sx(p.macro_change)} cy={sy(p.market_ret)} r={10} fill="transparent" onPointerEnter={() => setHover(i)} onPointerLeave={() => setHover(null)} />
              </g>
            ))}
          </svg>
        )}
        {h && (
          <div className="pointer-events-none absolute top-0 right-0 rounded border border-line bg-white px-2 py-1 text-xs shadow-sm" role="status">
            <div className="font-semibold">{h.month}</div>
            <div>{rel.name} 변화 {num(h.macro_change, 3)}</div>
            <div>시장 월수익률 {num(h.market_ret, 2)}%</div>
          </div>
        )}
      </div>
      <figcaption className="mt-1 text-[11px] text-muted">가로: {rel.name} 월간 변화 · 세로: 시장 월수익률(%)</figcaption>
    </figure>
  );
}

export default function LongTermPage() {
  const [market, setMarket] = useState("KOSPI");
  const [data, setData] = useState<Resp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  useEffect(() => {
    setError(null);
    publicApi<Resp>(`/api/public/longterm?market=${market}`).then(setData).catch((e) => setError(e.message));
  }, [market]);
  const ok = data && !data.blocked && data.available ? data : null;
  const years = ok ? [...new Set(ok.monthly.map((m) => m.month.slice(0, 4)))] : [];
  const byMonth = ok ? Object.fromEntries(ok.monthly.map((m) => [m.month, m])) : {};
  const rels = ok?.macro_relations.items ?? [];
  const cur = rels.find((r) => r.key === sel) ?? rels.find((r) => r.series.length > 1);
  const lvl = ok ? ok.level.filter((p) => p.level != null).map((p) => ({ x: p.date, y: p.level as number })) : [];

  return (
    <PublicShell active="/archive">
      <p className="text-sm"><Link href="/archive" className="text-muted hover:text-ink">← 금융 아카이브</Link></p>
      <h1 className="mt-2 font-serif text-3xl font-semibold">장기 데이터 분석</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">해마다·달마다 시장이 얼마나 움직였는지, 경제 지표와 얼마나 함께 움직였는지 봅니다. 함께 움직였다는 것이 원인이라는 뜻은 아닙니다.</p>
      <div className="mt-5 flex gap-2 text-sm" role="tablist" aria-label="시장">
        {["KOSPI", "KOSDAQ"].map((m) => (
          <button key={m} role="tab" aria-selected={m === market} onClick={() => setMarket(m)}
            className={`rounded-full border px-3 py-1 ${m === market ? "border-ink bg-ink text-white" : "border-line text-muted hover:text-ink"}`}>{m === "KOSPI" ? "코스피" : "코스닥"}</button>
        ))}
      </div>

      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {data?.blocked && <div className="mt-6"><BlockedNote message={data.message} datasets={data.datasets} /></div>}
      {data && !data.blocked && !data.available && <div className="mt-6"><Empty>아직 저장된 시장 스냅샷이 없습니다.</Empty></div>}

      {ok && (
        <div className="mt-8 space-y-12">
          <section>
            <H2 aside={`${ok.first} ~ ${ok.last}`}>시장 수준(시가총액 가중, 첫날 = 100)</H2>
            <LineChart title="시장 수준" points={lvl} height={200} format={(v) => num(v, 1)} xLabel={(x) => x.slice(2, 7)} />
            <p className="mt-1 text-xs text-muted">{ok.note}</p>
          </section>

          <section>
            <H2>해마다</H2>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[38rem] text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                <thead><tr className="border-b border-line text-left text-xs text-muted">
                  <th className="py-1 pr-2 font-normal">연도</th><th className="py-1 pr-2 text-right font-normal">시총 가중</th>
                  <th className="py-1 pr-2 text-right font-normal">보통 종목(중앙값)</th><th className="py-1 pr-2 text-right font-normal">최대 낙폭</th>
                  <th className="py-1 pr-2 text-right font-normal">평균 상승 비율</th><th className="py-1 text-right font-normal">하루 평균 거래대금</th></tr></thead>
                <tbody>
                  {ok.yearly.map((y) => (
                    <tr key={y.year} className="border-b border-line/60">
                      <td className="py-1 pr-2">{y.year}{y.partial && <span className="ml-1 text-[11px] text-muted">({y.days}일)</span>}</td>
                      <td className="py-1 pr-2 text-right"><Change value={y.ret_cw} digits={1} /></td>
                      <td className="py-1 pr-2 text-right"><Change value={y.ret_eq} digits={1} /></td>
                      <td className="py-1 pr-2 text-right">{y.mdd != null ? `${num(y.mdd, 1)}%` : "—"}</td>
                      <td className="py-1 pr-2 text-right">{y.up_ratio_avg != null ? `${num(y.up_ratio_avg, 1)}%` : "—"}</td>
                      <td className="py-1 text-right">{fmtKrw(y.tv_avg)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-1 text-xs text-muted">자료가 1년에 못 미치는 해는 일수를 함께 적었습니다.</p>
          </section>

          <section>
            <H2>달마다(시총 가중 수익률)</H2>
            <div className="overflow-x-auto">
              <table className="border-separate text-xs" style={{ borderSpacing: "2px", fontVariantNumeric: "tabular-nums" }}>
                <thead><tr><th className="w-12 font-normal text-muted" />{Array.from({ length: 12 }, (_, i) => <th key={i} className="min-w-[3.2rem] font-normal text-muted">{i + 1}월</th>)}</tr></thead>
                <tbody>
                  {years.map((y) => (
                    <tr key={y}>
                      <td className="pr-1 text-muted">{y}</td>
                      {Array.from({ length: 12 }, (_, i) => {
                        const m = byMonth[`${y}-${String(i + 1).padStart(2, "0")}`];
                        return <td key={i} className="rounded py-1 text-center" style={cell(m?.ret_cw ?? null)}
                          title={m ? `${m.month}: ${num(m.ret_cw, 2)}% (${m.days}일)` : undefined}>{m?.ret_cw != null ? num(m.ret_cw, 1) : ""}</td>;
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-1 text-[11px] text-muted">빨강은 상승, 파랑은 하락이며 진할수록 크게 움직였습니다(±8% 이상이면 가장 진함).</p>
          </section>

          <section>
            <H2>경제 지표와 함께 움직인 정도</H2>
            {ok.macro_relations.hidden ? <BlockedNote message="경제 지표 공개 권한을 확인하기 전이라 공개하지 않습니다." datasets={ok.macro_relations.datasets} />
              : rels.length === 0 ? <Empty>비교할 경제 지표(월·일 주기, 검증 완료)가 없습니다.</Empty> : (
              <div className="grid gap-8 md:grid-cols-[1fr_1fr] [&>*]:min-w-0">
                <div className="overflow-x-auto">
                  <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                    <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1 font-normal">지표</th><th className="py-1 text-right font-normal">같은 달</th><th className="py-1 text-right font-normal">지표가 한 달 앞</th><th className="py-1 text-right font-normal">개월</th></tr></thead>
                    <tbody>
                      {rels.map((r) => (
                        <tr key={r.key} className={`cursor-pointer border-b border-line/60 ${cur?.key === r.key ? "bg-line/30" : ""}`} onClick={() => setSel(r.key)}>
                          <td className="py-1">{r.name}</td>
                          <td className="py-1 text-right">{r.corr_same != null ? num(r.corr_same, 2) : "—"}</td>
                          <td className="py-1 text-right">{r.corr_lead1 != null ? num(r.corr_lead1, 2) : "—"}</td>
                          <td className="py-1 text-right text-xs text-muted">{r.months}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="mt-2 text-xs leading-5 text-muted">{ok.macro_relations.note} 1에 가까우면 같은 방향, -1에 가까우면 반대 방향으로 움직였습니다.</p>
                </div>
                {cur && <Scatter rel={cur} />}
              </div>
            )}
          </section>
        </div>
      )}
    </PublicShell>
  );
}
