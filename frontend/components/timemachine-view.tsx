"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { LineChart } from "@/components/charts";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { fmtAsOf, fmtPeriod, num, publicApi, type StoryCard } from "@/lib/public";

type MarketThen = {
  breadth?: { stocks: number; up: number; down: number; flat: number; up_ratio_pct: number | null; median_change_rate: number | null; cap_weighted_change: number | null };
  trading_value_display?: string | null; vs_avg_20d_ratio?: number | null; states?: { code: string; label: string }[];
  snapshot?: { ret_cw: number | null; up_ratio: number | null; features: Record<string, number> };
  index?: { name: string | null; close: number; change_rate: number | null };
};
type TM =
  | { blocked: false; available: false; range?: { first: string | null; last: string | null }; message?: string }
  | {
      blocked: false; available: true; requested: string; trade_date: string; latest: string; range: { first: string | null; last: string | null };
      markets: Record<string, MarketThen>;
      leaders: null | { trade_date: string; period: number; items: { code: string; name: string; rank_all: number; score: number | null; relative_pp: number | null; sector_name: string | null }[] };
      themes: null | { trade_date: string; hot: { slug: string; name: string; score: number | null; rank: number | null; lifecycle_label: string | null }[] };
      hidden: null | { trade_date: string; counts: Record<string, number>; new: Record<string, number>; steady: { code: string; name: string; score: number | null }[]; labels: Record<string, string> };
      macro: null | { items: { key: string; name: string; period: string; value: number; unit: string | null; change: number | null }[]; note: string };
      disclosures: null | { items: { rcept_no: string; report_name: string; rcept_date: string; company: string; url: string }[]; note: string };
      stories: (StoryCard & { written: "at_the_time" | "later" })[];
      after: {
        markets: Record<string, { forward: Record<string, number | null>; to_latest: number | null; series: { date: string; level: number | null }[] }>;
        leaders?: { code: string; name: string; return_pct: number | null; rank_now: number | null }[]; leaders_note?: string;
        themes?: { slug: string; name: string; score_then: number | null; score_now: number | null; rank_now: number | null }[];
      };
      hidden_sections: Record<string, string[]>;
    };

const MK: Record<string, string> = { KOSPI: "코스피", KOSDAQ: "코스닥" };
const H: Record<string, string> = { "5": "1주 뒤", "20": "1개월 뒤", "60": "3개월 뒤", "120": "6개월 뒤" };

function initialDate(): string {
  if (typeof window === "undefined") return "";
  return new URLSearchParams(window.location.search).get("date") ?? "";
}

export function TimeMachineView() {
  const [date, setDate] = useState<string>("");
  const [data, setData] = useState<TM | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback((d: string) => {
    setError(null);
    publicApi<TM>(`/api/public/timemachine${d ? `?date=${d}` : ""}`).then((r) => {
      setData(r);
      if (r.available && !d) setDate(r.trade_date);
    }).catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    const d = initialDate();
    setDate(d);
    load(d);
  }, [load]);
  const go = (d: string) => {
    if (!d) return;
    setDate(d);
    window.history.replaceState(null, "", `/timemachine?date=${d}`);
    load(d);
  };
  const ok = data && data.available ? data : null;
  const hs = ok?.hidden_sections ?? {};
  const blockedNote = (keys: string[]) => {
    const ds = [...new Set(keys.flatMap((k) => hs[k] ?? []))];
    return ds.length ? <BlockedNote message="데이터 이용 권한(공개 웹사이트 제공)을 확인하기 전이라 공개하지 않습니다." datasets={ds} /> : null;
  };

  return (
    <PublicShell active="/archive">
      <p className="text-sm"><Link href="/archive" className="text-muted hover:text-ink">← 금융 아카이브</Link></p>
      <h1 className="mt-2 font-serif text-3xl font-semibold">금융 타임머신</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
        날짜를 고르면 그날 저장된 계산 결과로 당시 시장을 다시 보여줍니다. 아래쪽 「그 뒤에 일어난 일」은 이후 자료로 계산한 것이라 당시에는 알 수 없던 정보입니다.
      </p>
      <form className="mt-4 flex flex-wrap items-center gap-2 text-sm" onSubmit={(e) => { e.preventDefault(); go(date); }}>
        <label className="flex items-center gap-2"><span className="text-xs text-muted">날짜</span>
          <input type="date" value={date} min={ok?.range.first ?? undefined} max={ok?.range.last ?? undefined}
            onChange={(e) => setDate(e.target.value)} className="rounded border border-line bg-white px-2 py-1" />
        </label>
        <button className="rounded bg-ink px-3 py-1 text-white">이동</button>
        {ok?.range.first && <span className="text-xs text-muted">저장된 기간 {ok.range.first} ~ {ok.range.last}</span>}
      </form>

      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {data && !data.available && <div className="mt-6"><Empty>{data.message ?? "아직 저장된 시장 자료가 없습니다."}</Empty></div>}

      {ok && (
        <div className="mt-8 space-y-12">
          <header className="border-l-4 border-ink pl-4">
            <p className="text-xs tracking-[0.2em] text-muted">그날의 시장</p>
            <p className="font-serif text-2xl font-semibold">{ok.trade_date}</p>
            {ok.requested !== ok.trade_date && <p className="text-xs text-muted">{ok.requested}은 거래일이 아니거나 자료가 없어 직전 거래일을 보여줍니다.</p>}
          </header>

          <section>
            <H2>시장 상황</H2>
            {Object.keys(ok.markets).length === 0 ? (blockedNote(["market_KOSPI", "market_KOSDAQ"]) ?? <Empty>그날의 시장 자료가 없습니다.</Empty>) : (
              <div className="grid gap-6 md:grid-cols-2">
                {Object.entries(ok.markets).map(([m, v]) => (
                  <div key={m} className="rounded border border-line p-4">
                    <p className="text-sm font-semibold">{MK[m] ?? m}</p>
                    {v.index ? (
                      <p className="mt-1 font-serif text-2xl" style={{ fontVariantNumeric: "tabular-nums" }}>{num(v.index.close)} <span className="text-sm"><Change value={v.index.change_rate} /></span></p>
                    ) : (
                      <p className="mt-1 text-sm">종목 시가총액 가중 등락 <Change value={v.breadth?.cap_weighted_change ?? v.snapshot?.ret_cw} /></p>
                    )}
                    <dl className="mt-3 grid grid-cols-2 gap-x-4 gap-y-1 text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                      <div><dt className="text-xs text-muted">상승 / 하락</dt><dd>{v.breadth ? `${v.breadth.up.toLocaleString("ko-KR")} / ${v.breadth.down.toLocaleString("ko-KR")}` : v.snapshot?.up_ratio != null ? `상승 ${num(v.snapshot.up_ratio, 0)}%` : "—"}</dd></div>
                      <div><dt className="text-xs text-muted">거래대금</dt><dd>{v.trading_value_display ?? "—"}</dd></div>
                      <div><dt className="text-xs text-muted">직전 20일 수익률</dt><dd><Change value={v.snapshot?.features.ret_20} /></dd></div>
                      <div><dt className="text-xs text-muted">250일 고점 대비</dt><dd>{v.snapshot?.features.dd_250 != null ? `${num(v.snapshot.features.dd_250, 1)}%` : "—"}</dd></div>
                    </dl>
                    {v.states && v.states.length > 0 && <p className="mt-2 flex flex-wrap gap-1">{v.states.map((s) => <span key={s.code} className="rounded border border-line px-1.5 text-[11px] text-muted">{s.label}</span>)}</p>}
                  </div>
                ))}
              </div>
            )}
          </section>

          <div className="grid gap-10 md:grid-cols-2 [&>*]:min-w-0">
            <section>
              <H2 aside={ok.leaders ? `${ok.leaders.trade_date} · ${ok.leaders.period}일 기준` : undefined}>당시의 주도주</H2>
              {ok.leaders ? (
                <ol className="text-sm">
                  {ok.leaders.items.map((i) => (
                    <li key={i.code} className="flex items-baseline justify-between gap-2 border-b border-line/60 py-1">
                      <span className="min-w-0 truncate"><span className="mr-2 text-xs text-muted">{i.rank_all}</span><Link href={`/stocks/${i.code}`} className="hover:underline">{i.name}</Link></span>
                      <span className="shrink-0 text-xs text-muted">{i.sector_name ?? ""}</span>
                    </li>
                  ))}
                </ol>
              ) : blockedNote(["leaders"]) ?? <Empty>그날 저장된 주도주 계산이 없습니다.</Empty>}
            </section>
            <section>
              <H2 aside={ok.themes ? `${ok.themes.trade_date}` : undefined}>당시의 인기 테마</H2>
              {ok.themes ? (
                <ol className="text-sm">
                  {ok.themes.hot.map((t) => (
                    <li key={t.slug} className="flex items-baseline justify-between gap-2 border-b border-line/60 py-1">
                      <Link href={`/themes/${t.slug}`} className="min-w-0 truncate hover:underline">{t.name}</Link>
                      <span className="shrink-0 text-xs text-muted">온도 {num(t.score, 1)}{t.lifecycle_label ? ` · ${t.lifecycle_label}` : ""}</span>
                    </li>
                  ))}
                </ol>
              ) : blockedNote(["themes"]) ?? <Empty>그날 저장된 테마 온도가 없습니다.</Empty>}
              {ok.hidden && (
                <div className="mt-6">
                  <h3 className="text-sm font-semibold">숨은 상승주 탐색 ({ok.hidden.trade_date})</h3>
                  <p className="mt-1 text-sm text-muted">{Object.entries(ok.hidden.counts).map(([k, v]) => `${ok.hidden!.labels[k] ?? k} ${v}`).join(" · ") || "충족 종목 없음"}</p>
                </div>
              )}
            </section>
          </div>

          <div className="grid gap-10 md:grid-cols-2 [&>*]:min-w-0">
            <section>
              <H2>당시 알려진 경제 지표</H2>
              {ok.macro && ok.macro.items.length > 0 ? (
                <>
                  <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                    <tbody>
                      {ok.macro.items.map((m) => (
                        <tr key={m.key} className="border-b border-line/60">
                          <td className="py-1 pr-2">{m.name}</td>
                          <td className="py-1 pr-2 text-xs text-muted">{fmtPeriod(m.period)}</td>
                          <td className="py-1 text-right">{num(m.value)}{m.unit ? ` ${m.unit}` : ""}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="mt-2 text-xs leading-5 text-muted">{ok.macro.note}</p>
                </>
              ) : blockedNote(["macro"]) ?? <Empty>당시 기준으로 확인할 수 있는 지표가 없습니다.</Empty>}
            </section>
            <section>
              <H2>그 주의 공시</H2>
              {ok.disclosures && ok.disclosures.items.length > 0 ? (
                <ul className="text-sm">
                  {ok.disclosures.items.map((r) => (
                    <li key={r.rcept_no} className="border-b border-line/60 py-1"><span className="text-xs text-muted">{r.rcept_date}</span> {r.company} <a href={r.url} target="_blank" rel="noreferrer" className="text-muted underline">{r.report_name} ↗</a></li>
                  ))}
                </ul>
              ) : blockedNote(["disclosures"]) ?? <Empty>수집된 공시가 없습니다.</Empty>}
              <p className="mt-2 text-xs text-muted">공시 전체 목록은 아직 수집하지 않아 사업보고서만 보여줍니다.</p>
            </section>
          </div>

          <section>
            <H2>그날의 해설</H2>
            {ok.stories.length === 0 ? <Empty>그날을 기준으로 게시된 해설이 없습니다.</Empty> : (
              <ul className="space-y-4">
                {ok.stories.map((s) => (
                  <li key={s.id}>
                    <span className={`mr-2 rounded border px-1.5 text-[11px] ${s.written === "at_the_time" ? "border-ink" : "border-dashed border-line text-muted"}`}>
                      {s.written === "at_the_time" ? "당시 작성" : "이후 자료로 재구성"}
                    </span>
                    <Link href={`/stories/${s.id}`} className="font-serif text-lg font-semibold hover:underline">{s.title}</Link>
                    {s.summary && <p className="mt-1 text-sm leading-6">{s.summary}</p>}
                    <p className="mt-1 text-xs text-muted">데이터 기준 {fmtAsOf(s.data_as_of)} · 게시 {fmtAsOf(s.published_at)}</p>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="rounded border border-dashed border-line p-5">
            <H2 aside={`${ok.latest}까지의 자료로 계산`}>그 뒤에 일어난 일</H2>
            <p className="mb-4 text-xs text-muted">당시에는 알 수 없었던 정보입니다. 과거의 흐름이 앞으로 반복된다는 뜻은 아닙니다.</p>
            {Object.keys(ok.after.markets).length === 0 ? (blockedNote(["market_KOSPI", "market_KOSDAQ"]) ?? <Empty>이후 자료가 없습니다.</Empty>) : (
              <div className="grid gap-8 md:grid-cols-2 [&>*]:min-w-0">
                {Object.entries(ok.after.markets).map(([m, a]) => {
                  const base = a.series.find((p) => p.date === ok.trade_date)?.level ?? null;
                  const pts = base ? a.series.filter((p) => p.level != null).map((p) => ({ x: p.date, y: ((p.level as number) / base) * 100 })) : [];
                  return (
                    <div key={m}>
                      <p className="mb-2 text-sm font-semibold">{MK[m] ?? m} <span className="text-xs font-normal text-muted">시가총액 가중 종목 수익률(선택일 = 100)</span></p>
                      <LineChart title={`${MK[m] ?? m} 선택일 전후`} points={pts} height={160} format={(v) => num(v, 1)} xLabel={(x) => x.slice(2)} />
                      <dl className="mt-2 grid grid-cols-3 gap-2 text-sm sm:grid-cols-5" style={{ fontVariantNumeric: "tabular-nums" }}>
                        {Object.entries(a.forward).map(([h, v]) => <div key={h}><dt className="text-xs text-muted">{H[h] ?? `${h}일 뒤`}</dt><dd>{v == null ? <span className="text-xs text-muted">아직</span> : <Change value={v} digits={1} />}</dd></div>)}
                        <div><dt className="text-xs text-muted">지금까지</dt><dd><Change value={a.to_latest} digits={1} /></dd></div>
                      </dl>
                    </div>
                  );
                })}
              </div>
            )}
            {ok.after.leaders && (
              <div className="mt-8">
                <h3 className="mb-2 text-sm font-semibold">당시 주도주는 지금</h3>
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[24rem] text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                    <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1 font-normal">종목</th><th className="py-1 text-right font-normal">이후 수익률</th><th className="py-1 text-right font-normal">현재 순위</th></tr></thead>
                    <tbody>
                      {ok.after.leaders.map((l) => (
                        <tr key={l.code} className="border-b border-line/60">
                          <td className="py-1"><Link href={`/stocks/${l.code}`} className="hover:underline">{l.name}</Link></td>
                          <td className="py-1 text-right"><Change value={l.return_pct} digits={1} /></td>
                          <td className="py-1 text-right">{l.rank_now ? `${l.rank_now}위` : "순위 밖"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {ok.after.leaders_note && <p className="mt-1 text-xs text-muted">{ok.after.leaders_note}</p>}
              </div>
            )}
            {ok.after.themes && (
              <div className="mt-8">
                <h3 className="mb-2 text-sm font-semibold">당시 인기 테마는 지금</h3>
                <ul className="text-sm">
                  {ok.after.themes.map((t) => (
                    <li key={t.slug} className="flex justify-between border-b border-line/60 py-1"><Link href={`/themes/${t.slug}`} className="hover:underline">{t.name}</Link>
                      <span className="text-xs text-muted" style={{ fontVariantNumeric: "tabular-nums" }}>온도 {num(t.score_then, 1)} → {num(t.score_now, 1)}{t.rank_now ? ` (${t.rank_now}위)` : ""}</span></li>
                  ))}
                </ul>
              </div>
            )}
          </section>
        </div>
      )}
    </PublicShell>
  );
}
