"use client";

import { BreadthBar } from "@/components/charts";
import { BlockedNote, Change } from "@/components/public";
import type { MarketPublic } from "@/lib/public";
import { num } from "@/lib/public";

const MARKET_NAME: Record<string, string> = { KOSPI: "코스피", KOSDAQ: "코스닥" };

/** 시장 한 곳의 요약: 지수, 등락 분포, 거래대금, 상태 신호. */
export function MarketCard({ market, data }: { market: string; data: MarketPublic }) {
  if (data.blocked) return <BlockedNote message={`${MARKET_NAME[market] ?? market}: ${data.message}`} datasets={data.datasets} />;
  const m = data.metrics;
  const b = m.breadth;
  return (
    <div className="min-w-0">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-base font-semibold">{MARKET_NAME[market] ?? market}</h3>
        {m.index ? (
          <p className="text-sm">
            <span className="mr-2 text-2xl font-semibold">{num(m.index.close)}</span>
            <Change value={m.index.change_rate} />
          </p>
        ) : (
          <p className="text-xs text-muted">
            지수 {data.index_hidden ? "비공개(권한 확인 전)" : data.live ? "장중 값 없음" : "미수집"} · 시가총액 가중 등락{data.live ? "(추정)" : ""}{" "}
            <Change value={b.cap_weighted_change} />
          </p>
        )}
      </div>
      <div className="mt-3">
        <BreadthBar up={b.up} flat={b.flat} down={b.down} />
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-1 text-sm sm:grid-cols-3">
        <div>
          <dt className="text-xs text-muted">거래대금{m.trading_value.estimated ? "(추정)" : ""}</dt>
          <dd>{m.trading_value.total_display ?? "—"}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted">20일 평균 대비</dt>
          <dd>
            {m.trading_value.vs_avg_20d_ratio != null
              ? `${num(m.trading_value.vs_avg_20d_ratio)}배`
              : m.trading_value.so_far_vs_avg_20d_pct != null
                ? `지금까지 ${num(m.trading_value.so_far_vs_avg_20d_pct, 0)}%`
                : "—"}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">등락률 중앙값</dt>
          <dd><Change value={b.median_change_rate} /></dd>
        </div>
      </dl>
      {data.states.length > 0 && (
        <ul className="mt-3 space-y-1 text-sm">
          {data.states.map((s) => (
            <li key={s.code} className="flex gap-2">
              <span className="text-accent">•</span>
              {s.label}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
