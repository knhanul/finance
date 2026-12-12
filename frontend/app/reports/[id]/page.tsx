"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { fmtKrw, num, publicApi } from "@/lib/public";

type Sections = {
  market?: { items: { market: string; name: string; days: number; ret_cw: number | null; ret_eq_last: number | null; up_ratio_avg: number | null; trading_value_avg: number; states: string[] }[]; note: string };
  leaders?: { trade_date: string; period: number; top: { rank: number; code: string; name: string; score: number | null }[]; events: { trade_date: string; label: string; code: string | null; name: string | null; event_type: string }[] };
  themes?: { trade_date: string; top: { rank: number; slug: string; name: string; score: number | null; lifecycle_label: string | null }[]; lifecycle_changes: { trade_date: string; slug: string; name: string; from: string | null; to: string | null }[] };
  hidden?: { new: { code: string; name: string; trade_date: string; types: string[] }[]; count: number };
  stories?: { items: { id: number; title: string; summary: string | null }[] };
};
type Report = {
  id: number; kind: "daily" | "weekly"; kind_label: string; title: string; period_start: string; period_end: string;
  sections: Sections; hidden_sections: Record<string, string[]>; section_labels: Record<string, string>; updated_at: string | null;
};

export default function ReportPage() {
  const { id } = useParams<{ id: string }>();
  const [r, setR] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { publicApi<Report>(`/api/public/reports/${encodeURIComponent(id)}`).then(setR).catch((e) => setError(e.message)); }, [id]);
  const s = r?.sections ?? {};
  const weekly = r?.kind === "weekly";
  const hiddenNote = (k: string) => r?.hidden_sections[k] ? <BlockedNote message="데이터 이용 권한(공개 웹사이트 제공)을 확인하기 전이라 공개하지 않습니다." datasets={r.hidden_sections[k]} /> : null;

  return (
    <PublicShell active="/reports">
      <p className="text-sm"><Link href="/reports" className="text-muted hover:text-ink">← 금융 리포트</Link></p>
      {error && <div className="mt-4"><Empty>{error}</Empty></div>}
      {r && (
        <div className="space-y-10">
          <header className="mt-2">
            <p className="text-xs tracking-[0.2em] text-muted">{r.kind_label} 리포트 · {r.period_start === r.period_end ? r.period_end : `${r.period_start} ~ ${r.period_end}`}</p>
            <h1 className="mt-1 font-serif text-3xl font-semibold">{r.title}</h1>
            <p className="mt-2 text-xs text-muted">그때 저장된 계산 결과만 모았습니다. 투자 권유가 아닙니다.</p>
          </header>

          <section>
            <H2>{weekly ? "한 주의 시장" : "오늘의 시장"}</H2>
            {s.market ? (
              <>
                <div className="grid gap-4 sm:grid-cols-2">
                  {s.market.items.map((m) => (
                    <div key={m.market} className="rounded border border-line p-4">
                      <p className="text-sm text-muted">{m.name}{weekly && ` · ${m.days}거래일`}</p>
                      <p className="mt-1 text-2xl" style={{ fontVariantNumeric: "tabular-nums" }}><Change value={m.ret_cw} /></p>
                      <p className="mt-1 text-xs text-muted">상승 종목 비율 {m.up_ratio_avg != null ? `${num(m.up_ratio_avg, 1)}%` : "—"}{weekly ? "(평균)" : ""} · 거래대금 {fmtKrw(m.trading_value_avg)}{weekly ? "(일평균)" : ""}</p>
                      {m.states.length > 0 && <p className="mt-2 text-xs">{m.states.join(" · ")}</p>}
                    </div>
                  ))}
                </div>
                <p className="mt-2 text-xs text-muted">{s.market.note}</p>
              </>
            ) : hiddenNote("market") ?? <Empty>시장 기록이 없습니다.</Empty>}
          </section>

          <section>
            <H2 aside={s.leaders ? `${s.leaders.trade_date} · ${s.leaders.period}일 기준` : undefined}>주도주</H2>
            {s.leaders ? (
              <div className="grid gap-6 md:grid-cols-2">
                <ol className="space-y-1 text-sm">
                  {s.leaders.top.map((x) => <li key={x.code}><span className="inline-block w-6 text-muted">{x.rank}</span><Link href={`/stocks/${x.code}`} className="hover:underline">{x.name}</Link></li>)}
                </ol>
                <div>
                  <p className="mb-1 text-xs text-muted">{weekly ? "이번 주" : "오늘"} 주도주 변화</p>
                  {s.leaders.events.length === 0 ? <p className="text-sm text-muted">변화 없음</p> : (
                    <ul className="space-y-1 text-sm">{s.leaders.events.map((e, i) => <li key={i}><span className="text-xs text-muted">{e.trade_date.slice(5)}</span> {e.label}{e.name && <> · {e.code ? <Link href={`/stocks/${e.code}`} className="hover:underline">{e.name}</Link> : e.name}</>}</li>)}</ul>
                  )}
                </div>
              </div>
            ) : hiddenNote("leaders") ?? <Empty>주도주 계산 결과가 없습니다.</Empty>}
          </section>

          <section>
            <H2 aside={s.themes ? `${s.themes.trade_date} 기준` : undefined}>테마</H2>
            {s.themes ? (
              <div className="grid gap-6 md:grid-cols-2">
                <ol className="space-y-1 text-sm">
                  {s.themes.top.map((t) => <li key={t.slug}><span className="inline-block w-6 text-muted">{t.rank}</span><Link href={`/themes/${t.slug}`} className="hover:underline">{t.name}</Link> <span className="text-xs text-muted">{num(t.score, 1)}{t.lifecycle_label ? ` · ${t.lifecycle_label}` : ""}</span></li>)}
                </ol>
                <div>
                  <p className="mb-1 text-xs text-muted">생애주기 변화</p>
                  {s.themes.lifecycle_changes.length === 0 ? <p className="text-sm text-muted">변화 없음</p> : (
                    <ul className="space-y-1 text-sm">{s.themes.lifecycle_changes.map((c, i) => <li key={i}><span className="text-xs text-muted">{c.trade_date.slice(5)}</span> <Link href={`/themes/${c.slug}`} className="hover:underline">{c.name}</Link> {c.from ?? "처음"} → {c.to ?? "—"}</li>)}</ul>
                  )}
                </div>
              </div>
            ) : hiddenNote("themes") ?? <Empty>테마 온도 결과가 없습니다.</Empty>}
          </section>

          <section>
            <H2>숨은 상승주 새로 발견</H2>
            {s.hidden ? (s.hidden.count === 0 ? <p className="text-sm text-muted">새로 발견된 종목이 없습니다.</p> : (
              <ul className="space-y-1 text-sm">
                {s.hidden.new.map((h) => <li key={h.code}><Link href={`/stocks/${h.code}`} className="hover:underline">{h.name}</Link> <span className="text-xs text-muted">{h.types.join(", ")} · {h.trade_date.slice(5)}</span></li>)}
                {s.hidden.count > s.hidden.new.length && <li className="text-xs text-muted">외 {s.hidden.count - s.hidden.new.length}종목 — <Link href="/hidden" className="underline">숨은 상승주</Link></li>}
              </ul>
            )) : hiddenNote("hidden") ?? <Empty>탐색 결과가 없습니다.</Empty>}
          </section>

          {s.stories && (
            <section>
              <H2>{weekly ? "이번 주" : "오늘"} 게시된 이야기</H2>
              <ul className="space-y-3">
                {s.stories.items.map((x) => <li key={x.id}><Link href={`/stories/${x.id}`} className="font-semibold hover:underline">{x.title}</Link>{x.summary && <p className="text-sm text-ink/80">{x.summary}</p>}</li>)}
              </ul>
            </section>
          )}
        </div>
      )}
    </PublicShell>
  );
}
