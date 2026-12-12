"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { LineChart } from "@/components/charts";
import { type Component, ScoreBars } from "@/components/leader-charts";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { type Blocked, num, publicApi } from "@/lib/public";

type PeriodDetail = {
  score: number | null; coverage_pct: number; rank_all: number | null; rank_market: number | null; rank_size: number | null;
  size_bucket: string; labels: string[]; applied_weights: Record<string, number>; components: Record<string, Component>;
  ranked: number | null; benchmark: { return_pct: number | null; source: string } | null;
};
type Detail =
  | Blocked
  | {
      blocked: false; code: string; name: string; market: string; available: true; trade_date: string; main_period: number;
      periods: Record<string, PeriodDetail>; history: { date: string; rank: number | null; score: number | null }[];
      events: { trade_date: string; period: number; event_type: string; label: string; rank?: number | null; ref_rank?: number | null }[];
      component_labels: Record<string, string>; labels: Record<string, string>;
    };

const SIZE = { large: "대형주", mid: "중형주", small: "소형주" } as Record<string, string>;

function Facts({ c }: { c: Record<string, Component> }) {
  const r = c.rel_return as Component & { stock_return_pct?: number; benchmark_return_pct?: number; relative_pp?: number };
  const t = c.trading_value as Component & { avg_display?: string; vs_prev_period_ratio?: number | null };
  const p = c.persistence as Component & { up_day_ratio_pct?: number; trend_r2?: number | null };
  const f = c.flows as Component & { net_buy_to_cap_pct?: number };
  const s = c.sector as Component & { sector_name?: string; sector_relative_pp?: number };
  return (
    <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-3" style={{ fontVariantNumeric: "tabular-nums" }}>
      <div><dt className="text-xs text-muted">기간 수익률</dt><dd><Change value={r?.stock_return_pct} /></dd></div>
      <div><dt className="text-xs text-muted">시장 수익률</dt><dd><Change value={r?.benchmark_return_pct} /></dd></div>
      <div><dt className="text-xs text-muted">시장 대비</dt><dd><Change value={r?.relative_pp} unit="%p" /></dd></div>
      <div><dt className="text-xs text-muted">평균 거래대금</dt><dd>{t?.avg_display ?? "—"}</dd></div>
      <div><dt className="text-xs text-muted">직전 기간 대비 거래대금</dt><dd>{t?.vs_prev_period_ratio != null ? `${num(t.vs_prev_period_ratio)}배` : "—"}</dd></div>
      <div><dt className="text-xs text-muted">상승한 날 비율</dt><dd>{p?.available ? `${num(p.up_day_ratio_pct, 0)}%` : "—"}</dd></div>
      <div><dt className="text-xs text-muted">외국인+기관 순매수/시가총액</dt><dd>{f?.available ? <Change value={f.net_buy_to_cap_pct} digits={3} /> : "—"}</dd></div>
      <div><dt className="text-xs text-muted">업종</dt><dd>{s?.available ? <>{s.sector_name ?? "—"} <span className="text-xs"><Change value={s.sector_relative_pp} unit="%p" /></span></> : "—"}</dd></div>
    </dl>
  );
}

export function LeaderStockView() {
  const { code } = useParams<{ code: string }>();
  const [d, setD] = useState<Detail | null>(null);
  const [period, setPeriod] = useState<string>("");
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    publicApi<Detail>(`/api/public/leaders/${code}`).then(setD).catch((e) => setError(e.message));
  }, [code]);
  const ok = d && !d.blocked ? d : null;
  const sel = ok ? period || String(ok.main_period in ok.periods ? ok.main_period : Object.keys(ok.periods)[0]) : "";
  const p = ok ? ok.periods[sel] : null;
  const hist = ok ? ok.history.filter((h) => h.rank != null).map((h) => ({ x: h.date, y: h.rank as number })) : [];

  return (
    <PublicShell active="/leaders">
      <p className="text-sm"><Link href="/leaders" className="text-muted hover:text-ink">← 시장 주도주</Link></p>
      {error && <div className="mt-4"><Empty>{error}</Empty></div>}
      {d?.blocked && <div className="mt-4"><BlockedNote message={d.message} datasets={d.datasets} /></div>}
      {ok && (
        <div className="mt-3 space-y-10">
          <header>
            <h1 className="font-serif text-3xl font-semibold">{ok.name} <span className="text-base font-normal text-muted">{ok.code} · {ok.market === "KOSPI" ? "코스피" : "코스닥"}</span></h1>
            <p className="mt-1 text-sm text-muted">{ok.trade_date} 기준 주도주 점수의 세부 구성입니다. 투자 추천이 아닙니다. <Link href={`/stocks/${ok.code}`} className="underline hover:text-ink">기업 이야기 →</Link></p>
          </header>

          <section>
            <div className="mb-4 flex flex-wrap gap-2 text-sm" role="group" aria-label="기간">
              {Object.keys(ok.periods).map((k) => (
                <button key={k} onClick={() => setPeriod(k)} aria-pressed={k === sel}
                  className={`rounded-full border px-3 py-1 ${k === sel ? "border-ink bg-ink text-white" : "border-line text-muted hover:text-ink"}`}>{k}일</button>
              ))}
            </div>
            {p && (
              <div className="grid gap-8 md:grid-cols-[14rem_1fr] [&>*]:min-w-0">
                <div>
                  <p className="text-xs text-muted">주도주 점수</p>
                  <p className="font-serif text-5xl font-semibold" style={{ fontVariantNumeric: "tabular-nums" }}>{num(p.score, 1)}</p>
                  <p className="mt-2 text-sm">전체 {p.rank_all ? <b>{p.rank_all}위</b> : "순위 제외"}{p.ranked ? <span className="text-muted"> / {p.ranked.toLocaleString("ko-KR")}</span> : null}</p>
                  <p className="text-sm text-muted">{ok.market === "KOSPI" ? "코스피" : "코스닥"} {p.rank_market ?? "—"}위 · {SIZE[p.size_bucket]} {p.rank_size ?? "—"}위</p>
                  <p className="mt-2 text-xs text-muted">지표 확보 {num(p.coverage_pct, 0)}%</p>
                  {p.labels.length > 0 && <p className="mt-2 flex flex-wrap gap-1">{p.labels.map((l) => <span key={l} className="rounded border border-line px-1.5 text-[11px] text-muted">{ok.labels[l] ?? l}</span>)}</p>}
                </div>
                <div>
                  <h2 className="mb-3 text-sm font-semibold">왜 이 순위인가 — 지표별 백분위와 적용 가중치</h2>
                  <ScoreBars components={p.components} labels={ok.component_labels} weights={p.applied_weights} />
                  <p className="mt-2 text-xs text-muted">막대: 전체 종목 중 백분위(100에 가까울수록 상위). 오른쪽 %: 확보된 지표만으로 다시 나눈 적용 가중치.</p>
                  <div className="mt-6"><Facts c={p.components} /></div>
                </div>
              </div>
            )}
          </section>

          <section>
            <H2 aside={`${ok.main_period}일 기준, 위로 갈수록 높은 순위`}>순위 이력</H2>
            <LineChart title="전체 순위" points={hist} invert format={(v) => `${Math.round(v)}위`} xLabel={(x) => x.slice(5)} />
          </section>

          <section>
            <H2>주도주 변화 기록</H2>
            {ok.events.length === 0 ? <Empty>기록된 변화가 없습니다.</Empty> : (
              <ul className="divide-y divide-line/60 text-sm">
                {ok.events.map((e, i) => (
                  <li key={i} className="flex gap-3 py-1.5"><span className="w-24 text-xs text-muted">{e.trade_date}</span><span className="w-12 text-xs text-muted">{e.period}일</span><span>{e.label}</span>
                    <span className="text-xs text-muted">{e.ref_rank ? `${e.ref_rank}위 → ` : ""}{e.rank ? `${e.rank}위` : "순위 밖"}</span></li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </PublicShell>
  );
}
