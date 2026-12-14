"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { RankHeatmap } from "@/components/leader-charts";
import { AsOfNote } from "@/components/session";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { type LeaderItem, type LeadersResp, fmtAsOf, num, publicApi } from "@/lib/public";

const PERIOD_LABEL: Record<number, string> = { 1: "1일", 5: "5일(단기)", 20: "20일(중기)", 60: "60일(장기)", 120: "120일(장기)" };
const SIZE_LABEL: Record<string, string> = { large: "대형주", mid: "중형주", small: "소형주" };
const LABEL_SHOW = ["new_leader", "strengthening", "weakening", "candidate", "short_term", "mid_term", "long_term"];

function RankChange({ v }: { v: number | null | undefined }) {
  // 순위 변화는 가격 등락이 아니므로 빨강/파랑을 쓰지 않고 기호와 숫자로만 표시한다.
  if (v == null) return <span className="text-muted">새로</span>;
  if (v > 0) return <span>▲{v}</span>;
  if (v < 0) return <span className="text-muted">▼{Math.abs(v)}</span>;
  return <span className="text-muted">―</span>;
}

function Labels({ labels, map }: { labels: string[]; map: Record<string, string> }) {
  const shown = labels.filter((l) => LABEL_SHOW.includes(l));
  if (shown.length === 0) return null;
  return (
    <span className="ml-1 inline-flex flex-wrap gap-1 align-middle">
      {shown.map((l) => (
        <span key={l} className={`rounded px-1.5 py-px text-[11px] ${l === "new_leader" ? "bg-ink text-white" : "border border-line text-muted"}`}>
          {map[l]?.replace(/\(.*\)/, "") ?? l}
        </span>
      ))}
    </span>
  );
}

function LeaderTable({ items, labels, rankKey }: { items: LeaderItem[]; labels: Record<string, string>; rankKey: "rank_all" | "rank_market" | "rank_size" }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm md:min-w-[640px]" style={{ fontVariantNumeric: "tabular-nums" }}>
        <thead>
          <tr className="border-b border-line text-left text-xs text-muted">
            <th className="py-2 pr-2 font-medium">순위</th>
            <th className="py-2 pr-2 font-medium">변화</th>
            <th className="py-2 pr-2 font-medium">종목</th>
            <th className="py-2 pr-2 text-right font-medium">점수</th>
            <th className="py-2 pr-2 text-right font-medium">시장 대비</th>
            <th className="hidden py-2 pr-2 text-right font-medium md:table-cell">평균 거래대금</th>
            <th className="hidden py-2 text-right font-medium md:table-cell">지표 확보</th>
          </tr>
        </thead>
        <tbody>
          {items.map((it) => (
            <tr key={it.code} className="border-b border-line/60 align-top">
              <td className="py-2 pr-2 font-semibold">{it[rankKey]}</td>
              <td className="py-2 pr-2 text-xs"><RankChange v={it.rank_change} /></td>
              <td className="py-2 pr-2">
                <Link href={`/leaders/${it.code}`} className="hover:underline">{it.name}</Link>
                <span className="ml-1 text-xs text-muted">{it.market === "KOSPI" ? "코스피" : "코스닥"} · {SIZE_LABEL[it.size_bucket]}{it.sector_name ? ` · ${it.sector_name}` : ""}</span>
                <Labels labels={it.labels} map={labels} />
              </td>
              <td className="py-2 pr-2 text-right font-semibold">{num(it.score, 1)}</td>
              <td className="whitespace-nowrap py-2 pr-2 text-right"><Change value={it.relative_pp} unit="%p" /></td>
              <td className="hidden py-2 pr-2 text-right text-xs text-muted md:table-cell">{it.trading_value_avg_display}</td>
              <td className="hidden py-2 text-right text-xs text-muted md:table-cell">{num(it.coverage_pct, 0)}%</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function LeadersPage() {
  const [period, setPeriod] = useState(20);
  const [market, setMarket] = useState("");
  const [size, setSize] = useState("");
  const [data, setData] = useState<LeadersResp | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const q = new URLSearchParams({ period: String(period) });
    if (market) q.set("market", market);
    if (size) q.set("size", size);
    publicApi<LeadersResp>(`/api/public/leaders?${q}`).then((d) => { setData(d); setError(null); }).catch((e) => setError(e.message));
  }, [period, market, size]);

  const ok = data && !data.blocked && data.available ? data : null;
  const rankKey = size ? "rank_size" : market ? "rank_market" : "rank_all";

  return (
    <PublicShell active="/leaders">
      <h1 className="font-serif text-3xl font-semibold">시장 주도주</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
        하루 상승률이 아니라 기간 수익률(시장 대비), 거래대금과 그 증가, 외국인·기관 수급, 상승의 꾸준함, 업종 동반 강세를
        함께 보고 계산한 점수입니다. 시장의 관심이 어디에 모여 있는지 보여줄 뿐 <b className="text-ink">매수·매도 추천이 아닙니다.</b>
      </p>

      <div className="mt-6 flex flex-wrap items-center gap-2 text-sm" role="group" aria-label="조건">
        {(ok?.periods ?? [1, 5, 20, 60, 120]).map((p) => (
          <button key={p} onClick={() => setPeriod(p)}
            className={`rounded-full border px-3 py-1 ${p === period ? "border-ink bg-ink text-white" : "border-line text-muted hover:text-ink"}`}
            aria-pressed={p === period}>{PERIOD_LABEL[p] ?? `${p}일`}</button>
        ))}
        <select className="ml-auto rounded border border-line bg-white px-2 py-1" value={market} onChange={(e) => setMarket(e.target.value)} aria-label="시장">
          <option value="">전체 시장</option><option value="KOSPI">코스피</option><option value="KOSDAQ">코스닥</option>
        </select>
        <select className="rounded border border-line bg-white px-2 py-1" value={size} onChange={(e) => setSize(e.target.value)} aria-label="규모">
          <option value="">전체 규모</option><option value="large">대형주</option><option value="mid">중형주</option><option value="small">소형주</option>
        </select>
      </div>

      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {data?.blocked && <div className="mt-6"><BlockedNote message={data.message} datasets={data.datasets} /></div>}
      {data && !data.blocked && !data.available && <div className="mt-6"><Empty>아직 계산된 주도주 순위가 없습니다.</Empty></div>}

      {ok && (
        <div className="mt-8 space-y-12">
          {ok.stories.length > 0 && (
            <section>
              <H2>AI 주도주 해설</H2>
              <ul className="space-y-4">
                {ok.stories.map((s) => (
                  <li key={s.id}>
                    <Link href={`/stories/${s.id}`} className="font-serif text-xl font-semibold hover:underline">{s.title}</Link>
                    {s.summary && <p className="mt-1 text-sm leading-6">{s.summary}</p>}
                    <p className="mt-1 text-xs text-muted">데이터 기준 {fmtAsOf(s.data_as_of)}</p>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section>
            <H2 aside={`${ok.trade_date} 기준 · ${ok.ranked.toLocaleString("ko-KR")}종목 중`}>
              {PERIOD_LABEL[ok.period] ?? `${ok.period}일`} 주도주 순위
            </H2>
            <AsOfNote date={ok.trade_date} />
            {ok.items.length === 0 ? <Empty>조건에 맞는 종목이 없습니다.</Empty> : (
              <LeaderTable items={ok.items.slice(0, 30)} labels={ok.labels} rankKey={rankKey} />
            )}
            <p className="mt-2 text-xs leading-5 text-muted">
              변화: {ok.ref_date ? `${ok.ref_date} 계산 대비 전체 순위 변화(▲ 상승)` : "비교할 과거 계산 없음"}.
              시장 대비: 같은 기간 {ok.benchmarks ? Object.entries(ok.benchmarks).map(([m, b]) => `${m === "KOSPI" ? "코스피" : "코스닥"} ${b.source === "index" ? "지수" : "종목 중앙값"} ${num(b.return_pct)}%`).join(", ") : "시장 수익률"} 대비 초과 수익률(%p).
              지표 확보: 뉴스·관심도처럼 아직 확보하지 못한 지표는 점수를 만들지 않고 제외한 뒤 나머지 가중치로 다시 나눈 비율입니다.
            </p>
          </section>

          <section>
            <H2 aside={ok.rotation.available ? `${ok.rotation.from} → ${ok.rotation.to}` : undefined}>주도권 변화</H2>
            {!ok.rotation.available ? <Empty>{ok.rotation.note ?? "비교할 과거 계산이 없습니다."}</Empty> : (
              <>
                <p className="text-sm">
                  상위 {ok.rotation.top_n}위 안에서 <b>{ok.rotation.entered?.length ?? 0}종목이 새로 들어오고</b> {ok.rotation.exited?.length ?? 0}종목이 빠졌습니다
                  (교체율 {num(ok.rotation.turnover_pct, 0)}%).
                </p>
                <div className="mt-4 grid gap-6 sm:grid-cols-2 [&>*]:min-w-0">
                  <div>
                    <h3 className="mb-1 text-xs font-medium text-muted">새로 들어온 종목</h3>
                    <ul className="text-sm">{(ok.rotation.entered ?? []).map((x) => <li key={x.code} className="border-b border-line/60 py-1"><Link href={`/leaders/${x.code}`} className="hover:underline">{x.name}</Link> <span className="text-xs text-muted">현재 {x.rank}위</span></li>)}
                      {(ok.rotation.entered ?? []).length === 0 && <li className="text-muted">없음</li>}</ul>
                  </div>
                  <div>
                    <h3 className="mb-1 text-xs font-medium text-muted">빠진 종목</h3>
                    <ul className="text-sm">{(ok.rotation.exited ?? []).map((x) => <li key={x.code} className="border-b border-line/60 py-1"><Link href={`/leaders/${x.code}`} className="hover:underline">{x.name}</Link> <span className="text-xs text-muted">당시 {x.rank}위</span></li>)}
                      {(ok.rotation.exited ?? []).length === 0 && <li className="text-muted">없음</li>}</ul>
                  </div>
                </div>
              </>
            )}
            <h3 className="mb-2 mt-8 text-sm font-semibold">현재 상위 10종목의 순위 변화</h3>
            <RankHeatmap dates={ok.history.dates} series={ok.history.series} linkBase="/leaders" />
          </section>

          {ok.sectors.length > 0 && (
            <section>
              <H2 aside="업종별 최상위 3종목">업종별 주도주</H2>
              <div className="grid gap-x-8 gap-y-4 sm:grid-cols-2 [&>*]:min-w-0">
                {ok.sectors.slice(0, 8).map((g) => (
                  <div key={g.sector}>
                    <h3 className="text-sm font-semibold">{g.sector}</h3>
                    <p className="text-sm text-muted">{g.leaders.map((l) => `${l.name}(${l.rank_all}위)`).join(" · ")}</p>
                  </div>
                ))}
              </div>
            </section>
          )}

          <section>
            <H2 aside="최근 20회 계산">주도주 교체 이력</H2>
            {ok.events.length === 0 ? <Empty>기록된 변화가 없습니다(과거 계산이 쌓이면 판단합니다).</Empty> : (
              <ul className="divide-y divide-line/60 text-sm">
                {ok.events.slice(0, 30).map((e, i) => (
                  <li key={i} className="flex flex-wrap items-baseline gap-x-3 py-1.5">
                    <span className="w-24 shrink-0 text-xs text-muted">{e.trade_date}</span>
                    <span className="w-24 shrink-0 font-medium">{e.label}</span>
                    {e.code ? (
                      <span><Link href={`/leaders/${e.code}`} className="hover:underline">{e.name}</Link>
                        <span className="ml-1 text-xs text-muted">{e.ref_rank ? `${e.ref_rank}위 → ` : ""}{e.rank ? `${e.rank}위` : "순위 밖"}</span></span>
                    ) : (
                      <span className="text-muted">신규 {e.new_codes?.length ?? 0} · 이탈 {e.exited_codes?.length ?? 0}</span>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section>
            <H2 aside={`알고리즘 ${ok.version}`}>점수는 이렇게 계산합니다</H2>
            <ul className="grid gap-1 text-sm sm:grid-cols-2">
              {Object.keys(ok.component_labels).map((k) => [k, ok.weights[k] ?? 0] as const).map(([k, w]) => (
                <li key={k} className="flex justify-between border-b border-line/60 py-1"><span>{ok.component_labels[k]}</span><span className="text-muted">{w}%</span></li>
              ))}
            </ul>
            <p className="mt-2 text-xs leading-5 text-muted">
              각 지표를 전체 종목 안에서 백분위(0~100)로 바꾼 뒤 가중 평균합니다. 기간 평균 거래대금이 너무 작은 종목은 제외하고,
              확보하지 못한 지표에는 임의 점수를 주지 않습니다. 기간 수익률은 일별 등락률을 이어 곱해 액면분할의 영향을 받지 않게 했습니다.
              과거 성과로 검증된 투자 전략이 아닙니다.
            </p>
          </section>
        </div>
      )}
    </PublicShell>
  );
}
