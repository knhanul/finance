"use client";

import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Empty, PublicShell } from "@/components/public";
import Link from "next/link";
import { LIVE_NOTE, StoryBasis } from "@/components/story-basis";
import { fmtAsOf, publicApi, type StoryFull } from "@/lib/public";

const CERTAINTY: Record<string, string> = { low: "확실성 낮음", medium: "확실성 보통", high: "확실성 높음" };

export function StoryView() {
  const { id } = useParams<{ id: string }>();
  const [s, setS] = useState<StoryFull | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    publicApi<StoryFull>(`/api/public/stories/${id}`).then(setS).catch((e) => setError(e.message));
  }, [id]);
  const b = s?.body ?? {};
  return (
    <PublicShell active="/stories">
      {error && <Empty>{error}</Empty>}
      {s && (
        <article className="mx-auto max-w-3xl">
          <p className="flex items-center gap-2 text-xs tracking-widest text-muted">{s.label} <StoryBasis story={s} /></p>
          <h1 className="mt-2 font-serif text-3xl font-semibold leading-tight sm:text-4xl">{s.title}</h1>
          {s.subtitle && <p className="mt-2 text-lg text-muted">{s.subtitle}</p>}
          <p className="mt-3 text-xs text-muted">데이터 기준 {fmtAsOf(s.data_as_of)} · AI 작성, 자동 검증·관리자 확인 후 게시</p>
          {s.replaced_by ? (
            <p className="mt-3 rounded border border-accent bg-white px-3 py-2 text-sm">
              더 새로운 이야기가 있습니다({s.replaced_by.basis_label ?? "최신"}):{" "}
              <Link href={`/stories/${s.replaced_by.id}`} className="border-b border-ink">{s.replaced_by.title} →</Link>
            </p>
          ) : s.state && LIVE_NOTE[s.state] && (
            <p className="mt-3 rounded border border-line bg-white px-3 py-2 text-xs text-muted">{LIVE_NOTE[s.state]}</p>
          )}
          {s.summary && <p className="mt-6 border-l-2 border-ink pl-4 text-[17px] leading-8">{s.summary}</p>}
          <div className="mt-8 space-y-4 text-[16px] leading-8">
            {(s.story ?? "").split(/\n\s*\n/).map((p, i) => <p key={i}>{p}</p>)}
          </div>

          {(b.confirmed_facts?.length ?? 0) > 0 && (
            <section className="mt-10">
              <h2 className="mb-2 text-sm font-semibold">확인된 사실</h2>
              <ul className="list-disc space-y-1 pl-5 text-sm leading-6">{b.confirmed_facts!.map((f, i) => <li key={i}>{f.text}</li>)}</ul>
            </section>
          )}
          {(b.interpretations?.length ?? 0) > 0 && (
            <section className="mt-6">
              <h2 className="mb-2 text-sm font-semibold">해석 <span className="font-normal text-muted">(AI 의 해석이며 사실과 구분됩니다)</span></h2>
              <ul className="list-disc space-y-1 pl-5 text-sm leading-6">{b.interpretations!.map((f, i) => <li key={i}>{f.text}</li>)}</ul>
            </section>
          )}
          {(b.possible_causes?.length ?? 0) > 0 && (
            <section className="mt-6">
              <h2 className="mb-2 text-sm font-semibold">가능한 원인 <span className="font-normal text-muted">(출처 확인 필요)</span></h2>
              <ul className="space-y-2 text-sm leading-6">
                {b.possible_causes!.map((c, i) => (
                  <li key={i}>
                    {c.text} <span className="text-xs text-muted">· {CERTAINTY[c.certainty] ?? c.certainty}</span>
                    <ul className="mt-0.5 text-xs text-muted">
                      {c.evidence.map((e, j) => (
                        <li key={j}><a href={e.url} target="_blank" rel="noopener noreferrer nofollow" className="underline">{e.title ?? e.url}</a>{e.published_at ? ` (${e.published_at})` : ""}</li>
                      ))}
                    </ul>
                  </li>
                ))}
              </ul>
            </section>
          )}
          {(b.uncertainties?.length ?? 0) > 0 && (
            <section className="mt-6">
              <h2 className="mb-2 text-sm font-semibold">아직 확인되지 않은 것</h2>
              <ul className="list-disc space-y-1 pl-5 text-sm leading-6">{b.uncertainties!.map((x, i) => <li key={i}>{x}</li>)}</ul>
            </section>
          )}
          {(b.watch_points?.length ?? 0) > 0 && (
            <section className="mt-6">
              <h2 className="mb-2 text-sm font-semibold">앞으로 볼 것</h2>
              <ul className="list-disc space-y-1 pl-5 text-sm leading-6">{b.watch_points!.map((x, i) => <li key={i}>{x}</li>)}</ul>
            </section>
          )}
          {s.caution && s.caution.length > 0 && (
            <section className="mt-10 rounded border border-warn/40 bg-warn/5 p-3 text-xs leading-5 text-warn">
              <h2 className="mb-1 font-semibold">주의</h2>
              <ul className="list-disc pl-5">{s.caution.map((x, i) => <li key={i}>{x}</li>)}</ul>
              <p className="mt-1 text-muted">AI가 쓴 이야기를 자동 검증한 결과입니다. 해당 부분은 원자료로 한 번 더 확인해 주세요.</p>
            </section>
          )}
          <section className="mt-10 border-t border-line pt-4 text-xs text-muted">
            <h2 className="mb-1 font-semibold">데이터 출처</h2>
            <ul className="space-y-0.5">
              {s.sources.map((x, i) => (
                <li key={i}>
                  {x.url ? <a href={x.url} target="_blank" rel="noopener noreferrer nofollow" className="underline">{x.title ?? x.url}</a> : x.title}
                  {x.ref && x.type === "provider" ? ` · ${x.ref}` : ""}
                  {x.verified ? " · 시스템 확인" : " · 외부 출처(미확인)"}
                </li>
              ))}
            </ul>
          </section>
        </article>
      )}
    </PublicShell>
  );
}
