"use client";

import { useEffect, useState } from "react";
import { LineChart } from "@/components/charts";
import { IntradayMarketSection } from "@/components/intraday";
import { MarketCard } from "@/components/market-blocks";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { AsOfNote, useMarketSession } from "@/components/session";
import Link from "next/link";
import { type Blocked, INVESTOR_LABELS, type MarketMetrics, type MarketPublic, type StockBrief, num, publicApi } from "@/lib/public";

type MarketResp = { trade_date: string | null; dates: string[]; markets: Record<string, MarketPublic> };
type IndicesResp = Blocked | { blocked: false; latest: string | null; series: Record<string, { name: string | null; points: { date: string; close: string; change_rate: string | null }[] }> };

const INDEX_ORDER = ["0001", "1001", "2001"];

function FlowLine({ flows }: { flows: MarketMetrics["investor_flows"] }) {
  if (!flows.available) return <p className="text-sm text-muted">{flows.note ?? "데이터 없음"}</p>;
  if (!flows.unit) return <p className="text-sm text-muted">{flows.note}</p>;
  return (
    <div className="text-sm">
      <ul className="space-y-0.5" style={{ fontVariantNumeric: "tabular-nums" }}>
        {(["foreign", "institution", "individual"] as const).map((k) => {
          const a = flows.today[k];
          const v = a.net_value;
          return (
            <li key={k} className="flex justify-between gap-3">
              <span>{INVESTOR_LABELS[k]}</span>
              <span className={v == null ? "text-muted" : v >= 0 ? "text-up" : "text-down"}>
                {v == null ? "—" : `${v >= 0 ? "▲ 순매수" : "▼ 순매도"} ${(a.net_value_display ?? "").replace("-", "")}`}
              </span>
            </li>
          );
        })}
      </ul>
      <p className="mt-1 text-xs text-muted">
        {flows.unit_source === "inferred" && "금액 단위는 종목별 자료로 자동 판정했습니다. "}
        <Link href="/flows" className="border-b border-ink text-ink">돈의 흐름 자세히 →</Link>
      </p>
    </div>
  );
}

function MoversTable({ title, rows }: { title: string; rows: StockBrief[] }) {
  return (
    <div>
      <h4 className="mb-1 text-xs font-medium text-muted">{title}</h4>
      <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
        <tbody>
          {rows.map((r) => (
            <tr key={r.code} className="border-b border-line/60">
              <td className="py-1.5">{r.name} <span className="text-xs text-muted">{r.code}</span></td>
              <td className="py-1.5 text-right"><Change value={r.change_rate} /></td>
              <td className="py-1.5 text-right text-xs text-muted">{r.trading_value_display}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function MarketPage() {
  const [date, setDate] = useState<string>("");
  const [data, setData] = useState<MarketResp | null>(null);
  const [indices, setIndices] = useState<IndicesResp | null>(null);
  const [days, setDays] = useState(180);
  const [error, setError] = useState<string | null>(null);
  const session = useMarketSession();

  useEffect(() => {
    publicApi<MarketResp>(`/api/public/market${date ? `?trade_date=${date}` : ""}`).then(setData).catch((e) => setError(e.message));
  }, [date]);
  useEffect(() => {
    publicApi<IndicesResp>(`/api/public/indices?days=${days}`).then(setIndices).catch(() => setIndices(null));
  }, [days]);

  return (
    <PublicShell active="/market">
      <h1 className="font-serif text-3xl font-semibold">시장의 흐름</h1>
      <p className="mt-2 text-sm text-muted">지수의 움직임과 시장 안쪽(오른 종목·내린 종목, 대형주·중소형주)을 나눠서 봅니다.</p>

      <div className="mt-6 flex flex-wrap items-center gap-3 text-sm">
        {session && (
          <span className="rounded border border-line bg-white px-2 py-1">
            {session.phase_label} · <strong>{session.current_trade_date}</strong> 기준
          </span>
        )}
        <label className="flex items-center gap-2">
          지수 기간
          <select className="rounded border border-line bg-white px-2 py-1" value={days} onChange={(e) => setDays(Number(e.target.value))}>
            <option value={30}>1개월</option>
            <option value={90}>3개월</option>
            <option value={180}>6개월</option>
            <option value={365}>1년</option>
          </select>
        </label>
      </div>

      {error && <div className="mt-6"><Empty>{error}</Empty></div>}

      <section className="mt-8">
        <H2 aside="한국투자증권 Open API 업종기간별시세">주요 지수</H2>
        {!indices ? <Empty>지수 데이터를 불러오지 못했습니다.</Empty> : indices.blocked ? (
          <BlockedNote message={indices.message} datasets={indices.datasets} />
        ) : Object.keys(indices.series).length === 0 ? (
          <Empty>수집된 지수 데이터가 없습니다.</Empty>
        ) : (
          <div className="grid gap-8 md:grid-cols-3 [&>*]:min-w-0">
            {INDEX_ORDER.filter((c) => indices.series[c]).map((c) => {
              const s = indices.series[c];
              const lastPt = s.points[s.points.length - 1];
              return (
                <div key={c}>
                  <h3 className="text-sm font-semibold">{s.name ?? c}</h3>
                  <p className="text-xs text-muted">{lastPt.date} · <Change value={lastPt.change_rate != null ? Number(lastPt.change_rate) : null} /></p>
                  <LineChart title={s.name ?? c} points={s.points.map((p) => ({ x: p.date, y: Number(p.close) }))}
                    format={(v) => num(v)} xLabel={(x) => x.slice(2).replaceAll("-", ".")} />
                </div>
              );
            })}
          </div>
        )}
      </section>

      <IntradayMarketSection />

      {data && (
        <div className="mt-12 flex flex-wrap items-center justify-between gap-3 border-b-2 border-ink pb-2">
          <h2 className="font-serif text-2xl font-semibold">확정 종가 분석</h2>
          <label className="flex items-center gap-2 text-sm">
            종가 기준일
            <select className="rounded border border-line bg-white px-2 py-1" value={date || data.trade_date || ""} onChange={(e) => setDate(e.target.value)}>
              {data.dates.map((d) => <option key={d} value={d}>{d}</option>)}
            </select>
            {date && <button type="button" className="text-xs text-muted underline" onClick={() => setDate("")}>최신으로</button>}
          </label>
        </div>
      )}
      {data && !date && <div className="mt-3"><AsOfNote date={data.trade_date} /></div>}

      {data && Object.entries(data.markets).map(([k, v]) => (
        <section key={k} className="mt-8">
          <H2 aside={`${data.trade_date} 종가 기준`}>{k === "KOSPI" ? "코스피" : "코스닥"} 안쪽 들여다보기</H2>
          <MarketCard market={k} data={v} />
          {!v.blocked && (
            <div className="mt-6 grid gap-8 md:grid-cols-2 [&>*]:min-w-0">
              <div>
                <h4 className="mb-1 text-xs font-medium text-muted">대형주 vs 중소형주</h4>
                <p className="text-sm">대형주 <Change value={v.metrics.size.large_cap_change} /> · 중소형주 평균 <Change value={v.metrics.size.small_mid_avg_change} /></p>
                <p className="mt-1 text-xs text-muted">{v.metrics.size.definition}</p>
                <h4 className="mb-1 mt-5 text-xs font-medium text-muted">지수를 움직인 종목 ({v.metrics.index_contributors.unit})</h4>
                <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                  <tbody>
                    {[...v.metrics.index_contributors.top_positive.slice(0, 3), ...v.metrics.index_contributors.top_negative.slice(0, 3)].map((c) => (
                      <tr key={c.code} className="border-b border-line/60">
                        <td className="py-1.5">{c.name}</td>
                        <td className="py-1.5 text-right"><Change value={c.change_rate} /></td>
                        <td className="py-1.5 text-right"><Change value={c.contribution_pp} unit="%p" digits={3} /></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <h4 className="mb-1 mt-5 text-xs font-medium text-muted">52주 신고가·신저가</h4>
                <p className="text-sm">
                  {v.metrics.highs_lows.new_high_52w == null ? <span className="text-muted">{v.metrics.highs_lows.note}</span> : (
                    <>신고가 {v.metrics.highs_lows.new_high_52w}종목 · 신저가 {v.metrics.highs_lows.new_low_52w}종목 <span className="text-xs text-muted">({v.metrics.highs_lows.eligible}종목 중)</span></>
                  )}
                </p>
                <h4 className="mb-1 mt-5 text-xs font-medium text-muted">투자자별 매매</h4>
                <FlowLine flows={v.metrics.investor_flows} />
              </div>
              <div className="space-y-5">
                <MoversTable title="거래대금 상위" rows={v.metrics.movers.top_trading_value.slice(0, 5)} />
                <MoversTable title="상승률 상위" rows={v.metrics.movers.top_gainers.slice(0, 5)} />
                <MoversTable title="하락률 상위" rows={v.metrics.movers.top_losers.slice(0, 5)} />
                <p className="text-xs text-muted">{v.metrics.movers.filter}. 등락 순위는 원인 설명 없이 사실만 보여줍니다.</p>
              </div>
            </div>
          )}
          {!v.blocked && v.metrics.sectors.items && v.metrics.sectors.items.length > 0 && (
            <div className="mt-6">
              <h4 className="mb-1 text-xs font-medium text-muted">업종별 등락(시가총액 가중)과 거래대금 비중</h4>
              <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                <tbody>
                  {v.metrics.sectors.items.slice(0, 10).map((s) => (
                    <tr key={s.sector_code} className="border-b border-line/60">
                      <td className="py-1.5">{s.name ?? s.sector_code} <span className="text-xs text-muted">{s.stocks}종목</span></td>
                      <td className="py-1.5 text-right"><Change value={s.cap_weighted_change} /></td>
                      <td className="py-1.5 text-right text-xs text-muted">{num(s.trading_value_share_pct, 1)}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="mt-1 text-xs text-muted">{v.metrics.sectors.note}</p>
            </div>
          )}
        </section>
      ))}
    </PublicShell>
  );
}
