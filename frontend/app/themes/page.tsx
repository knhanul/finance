"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AsOfNote } from "@/components/session";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { RelationGraph, TempBar } from "@/components/theme-charts";
import { fmtAsOf, num, publicApi, type ThemeBrief, type ThemesResp } from "@/lib/public";

function Delta({ v }: { v: number | null }) {
  // 온도 변화는 가격 등락이 아니므로 빨강/파랑 대신 기호와 숫자로만 표시한다.
  if (v == null) return <span className="text-muted">—</span>;
  return v > 0 ? <span>▲{num(v, 1)}</span> : v < 0 ? <span className="text-muted">▼{num(-v, 1)}</span> : <span className="text-muted">―</span>;
}

function LifeTag({ t }: { t: ThemeBrief }) {
  if (!t.lifecycle_label) return null;
  return <span className="ml-1 rounded border border-line px-1.5 py-px text-[11px] text-muted">{t.lifecycle_label}</span>;
}

function MiniList({ items, empty }: { items: ThemeBrief[]; empty: string }) {
  if (items.length === 0) return <p className="text-sm text-muted">{empty}</p>;
  return (
    <ul className="text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
      {items.slice(0, 6).map((t) => (
        <li key={t.id} className="flex items-baseline justify-between gap-2 border-b border-line/60 py-1.5">
          <Link href={`/themes/${t.slug}`} className="min-w-0 truncate hover:underline">{t.name}</Link>
          <span className="shrink-0 text-xs"><span className="text-muted">온도 {num(t.score, 1)}</span> <Delta v={t.delta} /></span>
        </li>
      ))}
    </ul>
  );
}

export default function ThemesPage() {
  const [data, setData] = useState<ThemesResp | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { publicApi<ThemesResp>("/api/public/themes").then(setData).catch((e) => setError(e.message)); }, []);
  const ok = data && !data.blocked && data.available ? data : null;

  return (
    <PublicShell active="/themes">
      <h1 className="font-serif text-3xl font-semibold">테마의 온도</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
        같은 사업으로 묶인 종목들이 시장보다 얼마나 강했는지, 거래대금이 얼마나 늘었는지, 몇 종목이 함께 올랐는지를 테마끼리 비교한 값(0~100)입니다.
        시장의 관심이 어느 테마로 모이는지 보여줄 뿐 <b className="text-ink">매수·매도 추천이 아닙니다.</b>
      </p>

      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {!data && !error && <p className="mt-6 text-sm text-muted">불러오는 중…</p>}
      {data?.blocked && <div className="mt-6"><BlockedNote message={data.message} datasets={data.datasets} /></div>}
      {data && !data.blocked && !data.available && <div className="mt-6"><Empty>아직 계산된 테마 온도가 없습니다.</Empty></div>}

      {ok && (
        <div className="mt-8 space-y-12">
          {ok.stories.length > 0 && (
            <section>
              <H2>AI 테마 해설</H2>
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
            <H2 aside={`${ok.trade_date} 기준 · ${ok.total_scored}개 테마`}>오늘의 인기 테마</H2>
            <AsOfNote date={ok.trade_date} />
            <div className="overflow-x-auto">
              <table className="w-full text-sm md:min-w-[600px]" style={{ fontVariantNumeric: "tabular-nums" }}>
                <thead>
                  <tr className="border-b border-line text-left text-xs text-muted">
                    <th className="py-2 pr-2 font-medium">순위</th>
                    <th className="py-2 pr-2 font-medium">테마</th>
                    <th className="py-2 pr-2 font-medium">온도</th>
                    <th className="hidden py-2 pr-2 text-right font-medium md:table-cell">5회 전 대비</th>
                    <th className="py-2 pr-2 text-right font-medium">시장 대비</th>
                    <th className="hidden py-2 text-right font-medium md:table-cell">함께 오른 종목</th>
                  </tr>
                </thead>
                <tbody>
                  {ok.hot.map((t) => (
                    <tr key={t.id} className="border-b border-line/60">
                      <td className="py-2 pr-2 font-semibold">{t.rank}</td>
                      <td className="py-2 pr-2"><Link href={`/themes/${t.slug}`} className="hover:underline">{t.name}</Link><LifeTag t={t} /></td>
                      <td className="py-2 pr-2"><TempBar score={t.score} label={t.name} /></td>
                      <td className="hidden py-2 pr-2 text-right text-xs md:table-cell"><Delta v={t.delta} /></td>
                      <td className="whitespace-nowrap py-2 pr-2 text-right"><Change value={t.return_pct} unit="%p" /></td>
                      <td className="hidden py-2 text-right text-xs text-muted md:table-cell">{t.up_ratio == null ? "—" : `${Math.round(t.up_ratio * 100)}%`} · {t.member_count}종목</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-2 text-xs leading-5 text-muted">
              5회 전 대비: 다섯 번 전 계산과 비교한 온도 변화. 시장 대비: 구성 종목 5거래일 수익률 평균에서 시장 수익률을 뺀 값(%p).
              뉴스·웹 관심도는 아직 수집하지 않아 계산에서 빼고 나머지 지표로 다시 나눴습니다.
            </p>
          </section>

          <section className="grid gap-10 md:grid-cols-3 [&>*]:min-w-0">
            <div><H2>관심이 커지는 테마</H2><MiniList items={ok.rising} empty="온도가 10 이상 오른 테마가 없습니다." /></div>
            <div><H2>관심이 식는 테마</H2><MiniList items={ok.declining} empty="온도가 10 이상 내린 테마가 없습니다." /></div>
            <div><H2>새로 등장한 테마</H2><MiniList items={ok.new} empty="최근 새로 등록된 테마가 없습니다." /></div>
          </section>

          {ok.lifecycle_changes.length > 0 && (
            <section>
              <H2 aside={ok.trade_date}>테마 흐름 변화</H2>
              <ul className="divide-y divide-line/60 text-sm">
                {ok.lifecycle_changes.map((c) => (
                  <li key={c.slug} className="flex flex-wrap items-baseline gap-x-3 py-1.5">
                    <Link href={`/themes/${c.slug}`} className="w-40 shrink-0 font-medium hover:underline">{c.name}</Link>
                    <span className="text-muted">{c.from_label ?? "—"} → <b className="text-ink">{c.to_label ?? "특이 없음"}</b></span>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section>
            <H2 aside="온도 상위 20개 중 관계가 있는 테마">연관 테마 관계도</H2>
            <RelationGraph nodes={ok.graph.nodes} edges={ok.graph.edges} />
          </section>

          {ok.historical.length > 0 && (
            <section>
              <H2>지나간 테마</H2>
              <p className="text-sm text-muted">{ok.historical.map((t, i) => <span key={t.id}>{i > 0 && " · "}<Link href={`/themes/${t.slug}`} className="hover:underline">{t.name}</Link></span>)}</p>
            </section>
          )}

          <section>
            <H2>온도는 이렇게 계산합니다</H2>
            <ul className="grid gap-1 text-sm sm:grid-cols-2">
              {Object.entries(ok.labels.components).map(([k, v]) => (
                <li key={k} className="flex justify-between border-b border-line/60 py-1"><span>{v}</span><span className="text-xs text-muted">{ok.labels.unavailable[k] ? "미수집(제외)" : "반영"}</span></li>
              ))}
            </ul>
            <p className="mt-2 text-xs leading-5 text-muted">
              각 지표를 테마끼리 비교한 백분위(0~100)로 바꿔 가중 평균합니다. 구성 종목이 3개 미만인 테마는 계산하지 않습니다.
              테마 구성은 사업보고서 등 근거를 확인해 관리자가 정리하며, 과거 성과로 검증된 투자 전략이 아닙니다.
            </p>
          </section>
        </div>
      )}
    </PublicShell>
  );
}
