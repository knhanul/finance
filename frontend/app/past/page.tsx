"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { IntradayMarketSection } from "@/components/intraday";
import { MarketCard } from "@/components/market-blocks";
import { AsOfNote, isBehind, useMarketSession } from "@/components/session";
import { LIVE_NOTE, StoryBasis } from "@/components/story-basis";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { TempBar } from "@/components/theme-charts";
import { fmtAsOf, fmtPeriod, type Home, kstDate, type LeadersResp, type LiveLeadersResp, type LiveThemesResp, num, publicApi, type ThemesResp } from "@/lib/public";

export default function HomePage() {
  const [data, setData] = useState<Home | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [leaders, setLeaders] = useState<LeadersResp | null>(null);
  const [themes, setThemes] = useState<ThemesResp | null>(null);
  const [liveLeaders, setLiveLeaders] = useState<LiveLeadersResp | null>(null);
  const [liveThemes, setLiveThemes] = useState<LiveThemesResp | null>(null);
  useEffect(() => {
    publicApi<Home>("/api/public/home").then(setData).catch((e) => setError(e.message));
    publicApi<LeadersResp>("/api/public/leaders?period=20").then(setLeaders).catch(() => setLeaders(null));
    publicApi<ThemesResp>("/api/public/themes").then(setThemes).catch(() => setThemes(null));
    // 장중·장 마감 직후에는 오늘 현재가로 다시 계산한 순위(없으면 확정 순위)
    publicApi<LiveLeadersResp>("/api/public/live/leaders?period=20").then(setLiveLeaders).catch(() => setLiveLeaders(null));
    publicApi<LiveThemesResp>("/api/public/live/themes").then(setLiveThemes).catch(() => setLiveThemes(null));
  }, []);
  const session = useMarketSession();
  const lead = leaders && !leaders.blocked && leaders.available ? leaders : null;
  const liveLead = liveLeaders && !liveLeaders.blocked && liveLeaders.available ? liveLeaders : null;
  // 확정 일봉이 현재 거래일보다 늦으면(장중·장 마감 직후) 오늘 장중 분봉 집계를 먼저 보여준다.
  const showToday = !!session && !session.confirmed_is_current;
  const todayTitle = session?.phase === "open" ? "오늘 장중 시장 (토스 분봉)" : session?.current_trade_date === session?.today ? "오늘 장 마감 시장 (토스 분봉)" : "최근 거래일 시장 (토스 분봉)";
  const hot = themes && !themes.blocked && themes.available ? themes : null;
  const liveHot = liveThemes && !liveThemes.blocked && liveThemes.available && liveThemes.hot.length > 0 ? liveThemes : null;

  return (
    <PublicShell active="/past">
      {error && <Empty>데이터를 불러오지 못했습니다: {error}</Empty>}
      {!data && !error && <p className="text-sm text-muted">불러오는 중…</p>}
      {data && (
        <div className="space-y-12">
          <section aria-labelledby="today-story">
            <p className="flex items-center gap-2 text-xs tracking-widest text-muted">
              오늘의 금융 이야기 {data.daily_story && <StoryBasis story={data.daily_story} />}
            </p>
            {data.daily_story ? (
              <article className="mt-2">
                <h1 id="today-story" className="font-serif text-3xl font-semibold leading-tight sm:text-4xl">
                  <Link href={`/stories/${data.daily_story.id}`} className="hover:underline">{data.daily_story.title}</Link>
                </h1>
                {data.daily_story.subtitle && <p className="mt-2 text-lg text-muted">{data.daily_story.subtitle}</p>}
                {data.daily_story.state && LIVE_NOTE[data.daily_story.state] ? (
                  <p className="mt-3 inline-block rounded border border-line bg-white px-2 py-1 text-xs text-muted">
                    {LIVE_NOTE[data.daily_story.state]}
                  </p>
                ) : isBehind(data.daily_story.data_as_of, session) && (
                  <p className="mt-3 inline-block rounded border border-line bg-white px-2 py-1 text-xs text-muted">
                    {kstDate(data.daily_story.data_as_of)} 시장으로 쓴 이야기입니다. 이야기는 확정 시세가 들어온 뒤 작성·검토를 거쳐 게시됩니다.
                  </p>
                )}
                {data.daily_story.summary && <p className="mt-5 max-w-3xl text-[17px] leading-8">{data.daily_story.summary}</p>}
                <p className="mt-4 text-xs text-muted">
                  데이터 기준 {fmtAsOf(data.daily_story.data_as_of)} ·{" "}
                  <Link href={`/stories/${data.daily_story.id}`} className="border-b border-ink text-ink">이야기 전체 읽기 →</Link>
                  {data.daily_story.has_caution && <span className="ml-2 text-warn">· 자동 검증 주의 있음(본문 아래)</span>}
                </p>
              </article>
            ) : (
              <div className="mt-2">
                <h1 id="today-story" className="font-serif text-3xl font-semibold">아직 게시된 이야기가 없습니다</h1>
                <p className="mt-3 text-sm text-muted">
                  이야기는 수집·계산된 데이터로 AI 가 작성하고, 자동 검증과 관리자 확인을 거친 뒤 게시됩니다.
                </p>
              </div>
            )}
          </section>

          {showToday && <IntradayMarketSection title={todayTitle} limit={3} className="" />}

          <section>
            <H2 aside={data.market_live ? `${data.market_live.trade_date} ${data.market_live.label}` : data.trade_date ? `${data.trade_date} 종가 기준` : undefined}>시장 기상도</H2>
            {data.market_live ? (
              <p className="mb-3 text-xs leading-5 text-muted">
                토스 1분봉 현재가로 계산한 잠정 수치입니다(거래대금은 NXT 포함 추정). 확정 시세가 들어오면 확정 기준으로 바뀝니다
                {data.market_live.confirmed_date ? ` · 최근 확정 ${data.market_live.confirmed_date}` : ""}.
              </p>
            ) : (
              <AsOfNote date={data.trade_date} />
            )}
            {Object.keys(data.markets).length === 0 ? (
              <Empty>아직 계산된 시장 분석이 없습니다.</Empty>
            ) : (
              <div className="grid gap-8 md:grid-cols-2 [&>*]:min-w-0">
                {Object.entries(data.markets).map(([k, v]) => (
                  <MarketCard key={k} market={k} data={v} />
                ))}
              </div>
            )}
            <p className="mt-4 text-right text-sm">
              <Link href="/market" className="border-b border-ink">시장의 흐름 자세히 →</Link>
            </p>
          </section>

          <section>
            <H2 aside={liveLead ? `${liveLead.trade_date} ${liveLead.live.label} · 20거래일 기준` : lead ? `${lead.trade_date} · 20거래일 기준` : undefined}>현재 시장 주도주</H2>
            {liveLead ? (
              <>
                <ol className="grid gap-x-8 sm:grid-cols-2 [&>*]:min-w-0" style={{ fontVariantNumeric: "tabular-nums" }}>
                  {liveLead.items.slice(0, 6).map((it) => (
                    <li key={it.code} className="flex items-baseline gap-3 border-b border-line/60 py-2 text-sm">
                      <span className="w-5 font-semibold">{it.rank_all}</span>
                      <Link href={`/leaders/${it.code}`} className="min-w-0 flex-1 truncate hover:underline">{it.name}
                        <span className="ml-1 text-[11px] text-muted">
                          {it.confirmed_rank ? `확정 ${it.confirmed_rank}위` : "확정 순위 밖"}
                        </span></Link>
                      <span className="text-xs text-muted">시장 대비</span> <Change value={it.relative_pp} unit="%p" />
                    </li>
                  ))}
                </ol>
                <p className="mt-2 text-xs leading-5 text-muted">
                  직전 20거래일 확정 시세에 오늘 현재가를 이어 붙여 계산한 잠정 순위입니다. 「확정 N위」는 {liveLead.confirmed_date} 확정 순위입니다.
                </p>
                <p className="mt-3 text-right text-sm"><Link href="/leaders" className="border-b border-ink">확정 주도주 순위와 변화 →</Link></p>
              </>
            ) : leaders?.blocked ? <BlockedNote message={leaders.message} datasets={leaders.datasets} /> : !lead ? (
              <Empty>아직 계산된 주도주 순위가 없습니다.</Empty>
            ) : (
              <>
                <ol className="grid gap-x-8 sm:grid-cols-2 [&>*]:min-w-0" style={{ fontVariantNumeric: "tabular-nums" }}>
                  {lead.items.slice(0, 6).map((it) => (
                    <li key={it.code} className="flex items-baseline gap-3 border-b border-line/60 py-2 text-sm">
                      <span className="w-5 font-semibold">{it.rank_all}</span>
                      <Link href={`/leaders/${it.code}`} className="min-w-0 flex-1 truncate hover:underline">{it.name}
                        {it.labels.includes("new_leader") && <span className="ml-1 rounded bg-ink px-1 text-[11px] text-white">신규</span>}</Link>
                      <span className="text-xs text-muted">시장 대비</span> <Change value={it.relative_pp} unit="%p" />
                    </li>
                  ))}
                </ol>
                <p className="mt-3 text-right text-sm"><Link href="/leaders" className="border-b border-ink">주도주 순위와 변화 →</Link></p>
              </>
            )}
          </section>

          <section>
            <H2 aside={liveHot ? `${liveHot.trade_date} ${liveHot.live.label} · ${liveHot.period}거래일 기준` : hot ? `${hot.trade_date} · 5거래일 기준` : undefined}>오늘의 인기 테마</H2>
            {liveHot ? (
              <>
                <ol className="grid gap-x-8 sm:grid-cols-2 [&>*]:min-w-0">
                  {liveHot.hot.slice(0, 6).map((t) => (
                    <li key={t.id} className="flex items-center gap-3 border-b border-line/60 py-2 text-sm">
                      <span className="w-5 font-semibold">{t.rank}</span>
                      <Link href={`/themes/${t.slug}`} className="min-w-0 flex-1 truncate hover:underline">{t.name}
                        <span className="ml-1 text-[11px] text-muted">{t.confirmed_rank ? `확정 ${t.confirmed_rank}위` : "확정 순위 밖"}</span></Link>
                      <TempBar score={t.score} label={t.name} />
                    </li>
                  ))}
                </ol>
                <p className="mt-2 text-xs leading-5 text-muted">
                  직전 확정 시세에 오늘 현재가를 이어 붙여 다시 계산한 잠정 순위입니다. 「확정 N위」는 {liveHot.confirmed_date} 확정 순위입니다.
                  {liveHot.live.state === "intraday" && " 장중에는 오늘 거래대금이 아직 덜 쌓여 거래대금 증가 점수가 낮게 잡힐 수 있습니다."}
                </p>
                <p className="mt-3 text-right text-sm"><Link href="/themes" className="border-b border-ink">확정 테마 온도와 흐름 →</Link></p>
              </>
            ) : themes?.blocked ? <BlockedNote message={themes.message} datasets={themes.datasets} /> : !hot ? (
              <Empty>아직 계산된 테마 온도가 없습니다.</Empty>
            ) : (
              <>
                <ol className="grid gap-x-8 sm:grid-cols-2 [&>*]:min-w-0">
                  {hot.hot.slice(0, 6).map((t) => (
                    <li key={t.id} className="flex items-center gap-3 border-b border-line/60 py-2 text-sm">
                      <span className="w-5 font-semibold">{t.rank}</span>
                      <Link href={`/themes/${t.slug}`} className="min-w-0 flex-1 truncate hover:underline">{t.name}
                        {t.lifecycle_label && <span className="ml-1 text-[11px] text-muted">{t.lifecycle_label}</span>}</Link>
                      <TempBar score={t.score} label={t.name} />
                    </li>
                  ))}
                </ol>
                <p className="mt-3 text-right text-sm"><Link href="/themes" className="border-b border-ink">테마 온도와 흐름 →</Link></p>
              </>
            )}
          </section>

          <section>
            <H2 aside="지표마다 최신 수집일 기준">환율과 금리</H2>
            {data.macro.blocked ? (
              <BlockedNote message={data.macro.message} datasets={data.macro.datasets} />
            ) : Object.keys(data.macro.items).length === 0 ? (
              <Empty>검증·수집된 경제지표가 아직 없습니다.</Empty>
            ) : (
              <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                <thead className="text-left text-xs text-muted">
                  <tr className="border-b border-line">
                    <th className="py-2 font-medium">지표</th>
                    <th className="py-2 pl-3 text-right font-medium">값</th>
                    <th className="py-2 pl-3 text-right font-medium">직전 대비</th>
                    <th className="py-2 pl-3 text-right font-medium">기준</th>
                  </tr>
                </thead>
                <tbody>
                  {Object.entries(data.macro.items).map(([k, v]) => (
                    <tr key={k} className="border-b border-line/60">
                      <td className="py-2">{v.name}</td>
                      <td className="whitespace-nowrap py-2 pl-3 text-right">{num(v.value)} <span className="text-xs text-muted">{v.unit ?? ""}</span></td>
                      <td className="whitespace-nowrap py-2 pl-3 text-right"><Change value={v.change ?? null} unit="" /></td>
                      <td className="whitespace-nowrap py-2 pl-3 text-right text-xs text-muted">{fmtPeriod(v.period)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            {!data.macro.blocked && Object.keys(data.macro.items).length > 0 && (
              <p className="mt-2 text-xs leading-5 text-muted">
                한국은행 경제통계(ECOS)에서 수집된 가장 최근 값입니다. 환율·국고채 금리는 장중 실시간 값이 아니며, 기준금리는 금융통화위원회 결정 때만 바뀝니다.
              </p>
            )}
          </section>

          {data.stories.length > 0 && (
            <section>
              <H2>최근 이야기</H2>
              <ul className="divide-y divide-line">
                {data.stories.map((s) => (
                  <li key={s.id} className="py-3">
                    <p className="text-xs text-muted">{s.label} · {fmtAsOf(s.data_as_of)}</p>
                    <Link href={`/stories/${s.id}`} className="font-serif text-lg font-semibold hover:underline">{s.title}</Link>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </div>
      )}
    </PublicShell>
  );
}
