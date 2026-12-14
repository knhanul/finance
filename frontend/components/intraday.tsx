"use client";

import { useEffect, useState } from "react";
import { LineChart } from "@/components/charts";
import { BlockedNote, Change, Empty, H2 } from "@/components/public";
import Link from "next/link";
import { type Blocked, num, publicApi } from "@/lib/public";

// 장중 분봉(토스증권 Open API 1분봉, NAS 읽기 전용). 값이 없으면 안내만 보여준다.
type Unavailable = { blocked: false; available: false; note?: string };

export type IntradayItem = {
  code: string; name: string; sectors: string[]; last: number | null; last_at: string | null;
  regular_price: number | null; open: number | null; prev_close: number | null;
  change_rate: number | null; change_from_open: number | null; volume: number; high: number | null; low: number | null;
};
type SummaryResp = Blocked | Unavailable | {
  blocked: false; available: true; source: string; trade_date: string; as_of: string; universe_count: number; stocks: number;
  note: string; top_gainers: IntradayItem[]; top_losers: IntradayItem[]; top_volume: IntradayItem[];
  breadth: { up: number; down: number; flat: number };
  computed_at?: string; age_seconds?: number; stale?: boolean; rank_ready?: number;
};
type Bar = { ts: number; time: string; open: number; high: number; low: number; close: number; volume: number };
type BarsResp = Blocked | (Unavailable & { code?: string }) | {
  blocked: false; available: true; code: string; name: string | null; source: string; trade_date: string; interval: number;
  summary: { last: number | null; last_at: string | null; regular_price: number | null; open: number | null; prev_close: number | null;
    change_rate: number | null; change_from_open: number | null; high: number | null; low: number | null; volume: number };
  bars: Bar[]; total_bars: number; note: string;
};

const hm = (iso: string | null | undefined) => (iso ? iso.slice(11, 16) : "—");
const won = (v: number | null | undefined) => (v == null ? "—" : `${v.toLocaleString("ko-KR", { maximumFractionDigits: 2 })}원`);
const vol = (v: number | null | undefined) => (v == null ? "—" : v >= 10000 ? `${num(v / 10000, 0)}만주` : `${v.toLocaleString("ko-KR")}주`);

function Rows({ title, rows, metric }: { title: string; rows: IntradayItem[]; metric: "change" | "volume" }) {
  return (
    <div className="min-w-0">
      <h4 className="mb-1 text-xs font-medium text-muted">{title}</h4>
      <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
        <tbody>
          {rows.map((r) => (
            <tr key={r.code} className="border-b border-line/60">
              <td className="py-1.5"><Link href={`/stocks/${r.code}`} className="hover:underline">{r.name}</Link> <span className="text-xs text-muted">{r.code}</span></td>
              <td className="py-1.5 text-right"><Change value={r.change_rate} /></td>
              <td className="py-1.5 text-right text-xs text-muted">{metric === "volume" ? vol(r.volume) : won(r.regular_price ?? r.last)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function IntradayMarketSection({ title = "장중 시장·수급 변화 (토스 분봉)", limit = 5, className = "mt-12" }: { title?: string; limit?: number; className?: string }) {
  const [d, setD] = useState<SummaryResp | null>(null);
  const [err, setErr] = useState(false);
  useEffect(() => {
    // 장중에는 스냅샷이 계속 갱신되므로 1분마다 다시 읽는다(장외에는 마지막 스냅샷이 그대로 남는다).
    let alive = true;
    const load = () => publicApi<SummaryResp>(`/api/public/intraday/summary?limit=${limit}`)
      .then((x) => { if (alive) { setD(x); setErr(false); } }).catch(() => { if (alive) setErr(true); });
    void load();
    const t = setInterval(load, 60_000);
    return () => { alive = false; clearInterval(t); };
  }, [limit]);
  return (
    <section className={className}>
      <H2 aside={d && !d.blocked && d.available ? `${d.trade_date} ${hm(d.as_of)} 기준 · ${d.computed_at ? `${hm(d.computed_at)} 집계${d.stale ? " (갱신 지연)" : ""} · ` : ""}토스증권 1분봉` : "토스증권 1분봉"}>{title}</H2>
      {err ? <Empty>장중 분봉을 불러오지 못했습니다.</Empty> : !d ? <Empty>불러오는 중…</Empty> : d.blocked ? (
        <BlockedNote message={d.message} datasets={d.datasets} />
      ) : !d.available ? <Empty>{d.note ?? "장중 분봉 데이터가 없습니다."}</Empty> : (
        <>
          <p className="mb-4 text-sm">
            수집 종목 {d.stocks}종목 중 상승 <span className="text-up">{d.breadth.up}</span> · 하락 <span className="text-down">{d.breadth.down}</span> · 보합 {d.breadth.flat}
            {d.rank_ready != null && d.rank_ready < d.stocks && <span className="text-xs text-muted"> (등락률은 전 거래일 분봉이 수집된 {d.rank_ready}종목 기준, 나머지는 수집 진행 중)</span>}
          </p>
          <div className="grid gap-8 md:grid-cols-3 [&>*]:min-w-0">
            <Rows title="상승률 상위" rows={d.top_gainers} metric="change" />
            <Rows title="하락률 상위" rows={d.top_losers} metric="change" />
            <Rows title="거래량 상위" rows={d.top_volume} metric="volume" />
          </div>
          <p className="mt-2 text-xs text-muted">{d.note} 등락 순위는 원인 설명 없이 사실만 보여줍니다.</p>
        </>
      )}
    </section>
  );
}

export function IntradayStockSection({ code }: { code: string }) {
  const [interval, setIntervalMin] = useState(5);
  const [d, setD] = useState<BarsResp | null>(null);
  const [err, setErr] = useState(false);
  useEffect(() => {
    setErr(false);
    publicApi<BarsResp>(`/api/public/intraday/bars/${encodeURIComponent(code)}?interval=${interval}&limit=120`).then(setD).catch(() => setErr(true));
  }, [code, interval]);
  if (d && !d.blocked && !d.available && !err) return null; // 분봉 수집 대상이 아닌 종목은 섹션을 숨긴다
  return (
    <section>
      <H2 aside={d && !d.blocked && d.available ? `${d.trade_date} ${hm(d.summary.last_at)} 기준` : undefined}>장중 분봉 (토스)</H2>
      {err ? <Empty>장중 분봉을 불러오지 못했습니다.</Empty> : !d ? <Empty>불러오는 중…</Empty> : d.blocked ? (
        <BlockedNote message={d.message} datasets={d.datasets} />
      ) : !d.available ? null : (
        <>
          <div className="mb-3 flex gap-2 text-sm">
            {[1, 5, 15].map((m) => (
              <button key={m} type="button" onClick={() => setIntervalMin(m)}
                className={`rounded border px-2 py-0.5 ${interval === m ? "border-ink bg-ink text-white" : "border-line text-muted hover:text-ink"}`}>{m}분</button>
            ))}
          </div>
          <dl className="mb-4 grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4" style={{ fontVariantNumeric: "tabular-nums" }}>
            <div><dt className="text-xs text-muted">정규장 가격</dt><dd>{won(d.summary.regular_price ?? d.summary.last)} <span className="text-xs"><Change value={d.summary.change_rate} /></span></dd></div>
            <div><dt className="text-xs text-muted">최신가 (NXT 포함)</dt><dd>{won(d.summary.last)} <span className="text-xs text-muted">{hm(d.summary.last_at)}</span></dd></div>
            <div><dt className="text-xs text-muted">시가 대비</dt><dd><Change value={d.summary.change_from_open} /></dd></div>
            <div><dt className="text-xs text-muted">누적 거래량</dt><dd>{vol(d.summary.volume)}</dd></div>
          </dl>
          {d.bars.length > 1 && (
            <LineChart title={`${d.interval}분봉 종가(원)`} points={d.bars.map((b) => ({ x: b.time, y: b.close }))}
              format={(v) => won(v)} xLabel={(x) => hm(x)} />
          )}
          <details className="mt-2 text-sm">
            <summary className="cursor-pointer text-xs text-muted">최근 분봉 표 ({Math.min(d.bars.length, 20)}개)</summary>
            <table className="mt-2 w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
              <thead><tr className="text-xs text-muted"><th className="text-left">시각</th><th className="text-right">시가</th><th className="text-right">고가</th><th className="text-right">저가</th><th className="text-right">종가</th><th className="text-right">거래량</th></tr></thead>
              <tbody>
                {[...d.bars].reverse().slice(0, 20).map((b) => (
                  <tr key={b.ts} className="border-b border-line/60">
                    <td className="py-1">{hm(b.time)}</td><td className="py-1 text-right">{num(b.open, 0)}</td><td className="py-1 text-right">{num(b.high, 0)}</td>
                    <td className="py-1 text-right">{num(b.low, 0)}</td><td className="py-1 text-right">{num(b.close, 0)}</td><td className="py-1 text-right">{b.volume.toLocaleString("ko-KR")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </details>
          <p className="mt-1 text-xs text-muted">{d.note} 출처: {d.source}</p>
        </>
      )}
    </section>
  );
}
