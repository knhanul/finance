"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { LineChart } from "@/components/charts";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { WatchButton } from "@/components/watch-button";
import { TempBar } from "@/components/theme-charts";
import { fmtAsOf, fmtKrw, num, publicApi, RELATION_LABELS, type ThemeDetail } from "@/lib/public";

const LEVEL = { 1: "대분류", 2: "중분류", 3: "세부 테마" } as Record<number, string>;
const EV_LABEL: Record<string, string> = { business_report: "사업보고서", disclosure: "공시", news: "뉴스", admin_note: "관리자 메모" };

export function ThemeView() {
  const { slug } = useParams<{ slug: string }>();
  const [d, setD] = useState<ThemeDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { publicApi<ThemeDetail>(`/api/public/themes/${slug}`).then(setD).catch((e) => setError(e.message)); }, [slug]);
  const s = d?.score;
  const hist = d ? d.history.filter((h) => h.score != null).map((h) => ({ x: h.trade_date, y: h.score as number })) : [];

  return (
    <PublicShell active="/themes">
      <p className="text-sm"><Link href="/themes" className="text-muted hover:text-ink">← 테마의 온도</Link></p>
      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {!d && !error && <p className="mt-6 text-sm text-muted">불러오는 중…</p>}
      {d && (
        <div className="mt-4 space-y-12">
          <section>
            <p className="text-xs text-muted">
              {LEVEL[d.theme.level]}
              {d.theme.parent && <> · <Link href={`/themes/${d.theme.parent.slug}`} className="hover:underline">{d.theme.parent.name}</Link></>}
              {d.theme.status === "historical" && " · 지나간 테마"}
            </p>
            <h1 className="mt-1 font-serif text-3xl font-semibold">{d.theme.name}</h1>
            <div className="mt-2"><WatchButton itemType="theme" refId={d.theme.slug} /></div>
            {d.theme.description && <p className="mt-2 max-w-3xl text-[15px] leading-7">{d.theme.description}</p>}
            {d.theme.children.length > 0 && (
              <p className="mt-2 text-sm text-muted">세부 테마: {d.theme.children.map((c, i) => <span key={c.slug}>{i > 0 && " · "}<Link href={`/themes/${c.slug}`} className="hover:underline">{c.name}</Link></span>)}</p>
            )}
          </section>

          <section>
            <H2 aside={s ? `${s.trade_date} 기준` : undefined}>테마 온도</H2>
            {d.scores_hidden ? <BlockedNote message="데이터 이용 권한(공개 웹사이트 제공)을 확인하기 전이라 온도와 수익률을 공개하지 않습니다." datasets={d.hidden_datasets} />
              : !s ? <Empty>아직 계산된 온도가 없습니다(구성 종목 3개 이상부터 계산).</Empty> : (
              <>
                <div className="flex flex-wrap items-center gap-x-8 gap-y-3">
                  <div><p className="text-xs text-muted">온도</p><TempBar score={s.score} label={d.theme.name} /></div>
                  <div><p className="text-xs text-muted">순위</p><p className="font-semibold">{s.rank ?? "—"}위</p></div>
                  <div><p className="text-xs text-muted">흐름</p><p className="font-semibold">{s.lifecycle_label ?? "특이 없음"}</p></div>
                </div>
                <dl className="mt-5 grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4" style={{ fontVariantNumeric: "tabular-nums" }}>
                  <div><dt className="text-xs text-muted">5일 평균 수익률</dt><dd><Change value={s.metrics.return_pct} /></dd></div>
                  <div><dt className="text-xs text-muted">시장 대비</dt><dd><Change value={s.metrics.rel_return_pct} unit="%p" /></dd></div>
                  <div><dt className="text-xs text-muted">거래대금(평소 대비)</dt><dd>{s.metrics.tv_ratio != null ? `${num(s.metrics.tv_ratio)}배` : "—"}</dd></div>
                  <div><dt className="text-xs text-muted">함께 오른 종목</dt><dd>{s.metrics.up_ratio != null ? `${Math.round(s.metrics.up_ratio * 100)}%` : "—"} <span className="text-xs text-muted">({s.metrics.members_priced}종목)</span></dd></div>
                </dl>
                <p className="mt-3 text-xs leading-5 text-muted">
                  반영 지표: {Object.entries(s.applied_weights).map(([k, w]) => `${d.labels.components[k] ?? k} ${num(w, 0)}%`).join(" · ")} (지표 확보 {num(s.coverage, 0)}%).
                  {s.metrics.missing && Object.keys(s.metrics.missing).length > 0 && ` 제외: ${Object.keys(s.metrics.missing).map((k) => d.labels.components[k] ?? k).join(", ")}.`}
                </p>
                <h3 className="mb-1 mt-6 text-sm font-semibold">온도 변화</h3>
                <LineChart title={`${d.theme.name} 테마 온도`} points={hist} format={(v) => num(v, 1)} />
              </>
            )}
          </section>

          {d.stories.length > 0 && (
            <section>
              <H2>AI 테마 해설</H2>
              <ul className="space-y-3">
                {d.stories.map((st) => (
                  <li key={st.id}>
                    <Link href={`/stories/${st.id}`} className="font-serif text-lg font-semibold hover:underline">{st.title}</Link>
                    <p className="text-xs text-muted">데이터 기준 {fmtAsOf(st.data_as_of)}</p>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section>
            <H2 aside={`${d.members.length}종목`}>구성 종목</H2>
            {d.members.length === 0 ? <Empty>연결된 종목이 없습니다.</Empty> : (
              <ul className="divide-y divide-line/60">
                {d.members.map((m) => (
                  <li key={m.code} className="py-3">
                    <div className="flex flex-wrap items-baseline justify-between gap-2 text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                      <span>
                        <Link href={`/stocks/${m.code}`} className="font-medium hover:underline">{m.name}</Link>
                        <span className="ml-1 text-xs text-muted">{m.code} · {RELATION_LABELS[m.relation_type] ?? m.relation_type}{m.relevance_score != null ? ` · 관련성 ${m.relevance_score}` : ""}</span>
                      </span>
                      <span className="text-xs">
                        {m.return_pct != null && <>5일 <Change value={m.return_pct} /> · 시장 대비 <Change value={m.rel_pct} unit="%p" /></>}
                        {m.trading_value != null && <span className="ml-2 text-muted">거래대금 {fmtKrw(m.trading_value)}</span>}
                      </span>
                    </div>
                    {m.rationale && <p className="mt-1 text-sm text-muted">{m.rationale}</p>}
                    {m.evidence.map((e, i) => (
                      <blockquote key={i} className="mt-1 border-l-2 border-line pl-3 text-sm leading-6">
                        {e.excerpt}
                        <span className="ml-1 text-xs text-muted">— {EV_LABEL[e.source_type] ?? e.source_type}{e.source_date ? ` (${e.source_date})` : ""}
                          {e.url && <> · <a href={e.url} target="_blank" rel="noreferrer" className="underline">원문</a></>}</span>
                      </blockquote>
                    ))}
                  </li>
                ))}
              </ul>
            )}
            {d.evidence_hidden && <p className="mt-2 text-xs text-muted">연결 근거(사업보고서 발췌)는 원문 공개 권한을 확인한 뒤 표시합니다.</p>}
          </section>

          {(d.related.length > 0 || d.lifecycle_history.length > 0) && (
            <section className="grid gap-10 md:grid-cols-2 [&>*]:min-w-0">
              <div>
                <H2>연관 테마</H2>
                {d.related.length === 0 ? <p className="text-sm text-muted">지정된 연관 테마가 없습니다.</p> : (
                  <ul className="text-sm">{d.related.map((r) => <li key={r.slug} className="border-b border-line/60 py-1"><Link href={`/themes/${r.slug}`} className="hover:underline">{r.name}</Link> <span className="text-xs text-muted">{r.type === "similar" ? "유사" : "연관"}</span></li>)}</ul>
                )}
              </div>
              <div>
                <H2>흐름 변화 이력</H2>
                {d.lifecycle_history.length === 0 ? <p className="text-sm text-muted">기록이 없습니다.</p> : (
                  <ul className="text-sm">{d.lifecycle_history.map((h) => <li key={h.trade_date} className="flex justify-between border-b border-line/60 py-1"><span className="text-xs text-muted">{h.trade_date}</span><span>{h.to_label ?? "특이 없음"}</span></li>)}</ul>
                )}
              </div>
            </section>
          )}
        </div>
      )}
    </PublicShell>
  );
}
