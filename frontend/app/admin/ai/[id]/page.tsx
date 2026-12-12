"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { ErrorNote, PageHeader, Section, Status } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Issue = { code: string; message: string; detail?: unknown };
type Detail = {
  id: number; label: string; status: string; data_as_of: string | null; attempts: number; max_attempts: number; error: string | null;
  license_scope: string[]; request: unknown; prompt: { text: string; versions: { common: number | null; task: number | null } };
  logs: { event: string; detail: Record<string, unknown>; at: string }[];
  responses: { id: number; raw_text: string; validation: { passed: boolean; stage: string; errors: Issue[]; warnings: Issue[] }; model: string | null; ai_provider: string | null; worker: string | null; latency_ms: number | null; received_at: string }[];
  stories: { id: number; title: string; status: string }[];
};

export default function AiJobDetail() {
  const { id } = useParams<{ id: string }>();
  const [d, setD] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Detail>(`/api/admin/ai/jobs/${id}`).then(setD).catch((e) => setError(e.message));
  }, [id]);
  return (
    <div>
      <PageHeader title={`AI 작업 #${id}`} desc={d ? `${d.label} · 기준 ${d.data_as_of ?? "—"}` : undefined}
        actions={<Link href="/admin/ai" className="text-sm underline">← 목록</Link>} />
      <ErrorNote error={error} />
      {d && (
        <>
          <p className="mb-6 flex flex-wrap items-center gap-3 text-sm">
            <Status value={d.status} /> 시도 {d.attempts}/{d.max_attempts} · 전달 데이터셋 {d.license_scope.join(", ") || "—"}
            {d.error && <span className="text-up">{d.error}</span>}
            {d.stories.map((s) => <Link key={s.id} href={`/admin/stories/${s.id}`} className="underline">콘텐츠 #{s.id} ({s.title})</Link>)}
          </p>
          <Section title={`AI 응답 (${d.responses.length})`}>
            {d.responses.length === 0 && <p className="text-sm text-muted">아직 응답이 없습니다.</p>}
            {d.responses.map((r) => (
              <div key={r.id} className="mb-4 rounded border border-line bg-white p-4">
                <p className="text-xs text-muted">
                  #{r.id} · {fmtDate(r.received_at)} · {r.ai_provider}/{r.model ?? "—"} · {r.worker} · {r.latency_ms ?? "—"}ms ·{" "}
                  검증 {r.validation.passed ? <span className="text-ok">통과</span> : <span className="text-up">보류({r.validation.stage})</span>}
                </p>
                {r.validation.errors.length > 0 && (
                  <ul className="mt-2 list-disc pl-5 text-xs text-up">
                    {r.validation.errors.map((e, i) => <li key={i}>[{e.code}] {e.message} {e.detail ? JSON.stringify(e.detail) : ""}</li>)}
                  </ul>
                )}
                {r.validation.warnings.length > 0 && (
                  <ul className="mt-1 list-disc pl-5 text-xs text-warn">
                    {r.validation.warnings.map((e, i) => <li key={i}>[{e.code}] {e.message}</li>)}
                  </ul>
                )}
                <details className="mt-2"><summary className="cursor-pointer text-xs text-muted">응답 원문</summary>
                  <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap bg-paper p-2 text-xs">{r.raw_text}</pre>
                </details>
              </div>
            ))}
          </Section>
          <Section title="요청 데이터 (AI 에 전달된 JSON)">
            <pre className="max-h-96 overflow-auto bg-white p-3 text-xs">{JSON.stringify(d.request, null, 2)}</pre>
          </Section>
          <Section title={`프롬프트 (공통 v${d.prompt.versions.common} · 작업 v${d.prompt.versions.task})`}>
            <details><summary className="cursor-pointer text-xs text-muted">전체 프롬프트 보기</summary>
              <pre className="mt-1 max-h-96 overflow-auto whitespace-pre-wrap bg-white p-3 text-xs">{d.prompt.text}</pre>
            </details>
          </Section>
          <Section title="처리 이력">
            <ul className="text-xs">
              {d.logs.map((l, i) => <li key={i} className="border-b border-line/60 py-1">{fmtDate(l.at)} · <b>{l.event}</b> {JSON.stringify(l.detail)}</li>)}
            </ul>
          </Section>
        </>
      )}
    </div>
  );
}
