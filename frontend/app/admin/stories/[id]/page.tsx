"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Section, Status } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Issue = { code: string; message: string; detail?: unknown };
type Story = {
  id: number; label: string; title: string; subtitle: string | null; summary: string | null; story: string | null; status: string;
  validation_passed: boolean; data_as_of: string | null; job_id: number | null; license_scope: string[];
  body: Record<string, unknown>; sources: { key: string; type: string; ref: string | null; url: string | null; title: string | null; verified: boolean }[];
  validation: { passed: boolean; errors: Issue[]; warnings: Issue[] } | null;
  public_web: Record<string, string>; publishable: boolean;
  events: { action: string; actor: string | null; detail: Record<string, unknown>; at: string }[];
};

export default function StoryAdmin() {
  const { id } = useParams<{ id: string }>();
  const [s, setS] = useState<Story | null>(null);
  const [edit, setEdit] = useState<{ title: string; subtitle: string; summary: string; story: string } | null>(null);
  const [reason, setReason] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [lastCheck, setLastCheck] = useState<{ passed: boolean; errors: Issue[] } | null>(null);

  const load = useCallback(() => {
    api<Story>(`/api/admin/stories/${id}`).then(setS).catch((e) => setError(e.message));
  }, [id]);
  useEffect(load, [load]);

  async function run(fn: () => Promise<unknown>, ok: string) {
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(ok);
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  if (!s) return <ErrorNote error={error} />;
  const issues = lastCheck ?? s.validation;
  return (
    <div>
      <PageHeader title={`콘텐츠 #${s.id}`} desc={`${s.label} · 데이터 기준 ${s.data_as_of ?? "—"}`}
        actions={<div className="flex gap-3 text-sm">{s.job_id && <Link className="underline" href={`/admin/ai/${s.job_id}`}>AI 작업 #{s.job_id}</Link>}<Link href="/admin/stories" className="underline">← 목록</Link></div>} />
      <ErrorNote error={error} />
      {notice && <p className="my-3 text-sm text-ok">{notice}</p>}

      <div className="mb-6 flex flex-wrap items-center gap-3 text-sm">
        <Status value={s.status} />
        검증 {s.validation_passed ? <span className="text-ok">통과</span> : <span className="text-up">실패</span>}
        <span className="text-xs text-muted">공개 권한: {Object.entries(s.public_web).map(([k, v]) => `${k}=${v}`).join(", ")}</span>
      </div>

      {issues && issues.errors.length > 0 && (
        <div className="mb-6 rounded border border-up/30 bg-up/5 p-3 text-xs text-up">
          <p className="mb-1 font-semibold">검증 실패 항목</p>
          <ul className="list-disc pl-5">{issues.errors.map((e, i) => <li key={i}>[{e.code}] {e.message} {e.detail ? JSON.stringify(e.detail) : ""}</li>)}</ul>
        </div>
      )}

      <Section title="발행">
        {!s.publishable && <p className="mb-2 text-sm text-warn">공개 웹사이트 제공 권한이 확인되지 않은 데이터셋이 있어 게시할 수 없습니다. 「데이터 이용 권한」에서 약관 확인 후 변경하세요.</p>}
        <div className="flex flex-wrap items-center gap-2">
          {["draft", "held", "unpublished"].includes(s.status) && (
            <>
              {!s.validation_passed && (
                <input className="w-80 rounded border border-line px-2 py-1 text-sm" placeholder="검증 실패 콘텐츠를 게시하는 사유(필수)" value={reason} onChange={(e) => setReason(e.target.value)} />
              )}
              <Button variant="primary" disabled={!s.publishable || (!s.validation_passed && !reason.trim())}
                onClick={() => run(() => api(`/api/admin/stories/${s.id}/publish`, { method: "POST", body: JSON.stringify({ override_reason: reason || null }) }), "게시했습니다")}>게시</Button>
            </>
          )}
          {s.status === "published" && <Button onClick={() => run(() => api(`/api/admin/stories/${s.id}/status`, { method: "POST", body: JSON.stringify({ status: "unpublished" }) }), "게시를 중단했습니다")}>게시 중단</Button>}
          {["draft", "held", "unpublished"].includes(s.status) && <Button onClick={() => run(() => api(`/api/admin/stories/${s.id}/status`, { method: "POST", body: JSON.stringify({ status: "rejected" }) }), "반려했습니다")}>반려</Button>}
          {["draft", "held"].includes(s.status) && (
            <Button onClick={() => run(async () => {
              const r = await api<{ validation: { passed: boolean; errors: Issue[] } | null }>(`/api/admin/stories/${s.id}/revalidate`, { method: "POST" });
              setLastCheck(r.validation);
            }, "현재 검증 규칙으로 다시 검증했습니다")}>재검증</Button>
          )}
          {!edit && s.status !== "rejected" && <Button variant="ghost" onClick={() => setEdit({ title: s.title, subtitle: s.subtitle ?? "", summary: s.summary ?? "", story: s.story ?? "" })}>본문 수정</Button>}
        </div>
      </Section>

      {edit ? (
        <Section title="수정 (저장 시 같은 요청 데이터로 다시 검증합니다)">
          <div className="space-y-2">
            <input className="w-full rounded border border-line px-2 py-1 font-serif text-lg" value={edit.title} onChange={(e) => setEdit({ ...edit, title: e.target.value })} />
            <input className="w-full rounded border border-line px-2 py-1 text-sm" placeholder="부제" value={edit.subtitle} onChange={(e) => setEdit({ ...edit, subtitle: e.target.value })} />
            <textarea className="h-24 w-full rounded border border-line p-2 text-sm" value={edit.summary} onChange={(e) => setEdit({ ...edit, summary: e.target.value })} />
            <textarea className="h-80 w-full rounded border border-line p-2 text-sm leading-6" value={edit.story} onChange={(e) => setEdit({ ...edit, story: e.target.value })} />
            <div className="flex gap-2">
              <Button variant="primary" onClick={() => run(async () => {
                const r = await api<{ validation: { passed: boolean; errors: Issue[] } | null }>(`/api/admin/stories/${s.id}`, {
                  method: "PATCH", body: JSON.stringify({ ...edit, subtitle: edit.subtitle || null }) });
                setLastCheck(r.validation);
                setEdit(null);
              }, "저장했습니다")}>저장·재검증</Button>
              <Button onClick={() => setEdit(null)}>취소</Button>
            </div>
          </div>
        </Section>
      ) : (
        <Section title="미리보기">
          <article className="rounded border border-line bg-white p-6">
            <h2 className="font-serif text-2xl font-semibold">{s.title}</h2>
            {s.subtitle && <p className="mt-1 text-muted">{s.subtitle}</p>}
            {s.summary && <p className="mt-4 border-l-2 border-ink pl-3 leading-7">{s.summary}</p>}
            <div className="mt-4 space-y-3 text-sm leading-7">{(s.story ?? "").split(/\n\s*\n/).map((p, i) => <p key={i}>{p}</p>)}</div>
            <details className="mt-4 text-xs"><summary className="cursor-pointer text-muted">구조화 항목(사실·해석·원인·미확인)</summary>
              <pre className="mt-1 whitespace-pre-wrap bg-paper p-2">{JSON.stringify(s.body, null, 2)}</pre>
            </details>
          </article>
        </Section>
      )}

      <Section title="출처">
        <ul className="text-xs">
          {s.sources.map((x, i) => (
            <li key={i} className="py-0.5">[{x.key}] {x.type} · {x.url ? <a className="underline" href={x.url} target="_blank" rel="noopener noreferrer nofollow">{x.title ?? x.url}</a> : x.title} {x.ref ? `· ${x.ref}` : ""} · {x.verified ? <span className="text-ok">시스템 확인</span> : <span className="text-warn">미확인</span>}</li>
          ))}
        </ul>
      </Section>

      <Section title="이력">
        <ul className="text-xs">
          {s.events.map((e, i) => <li key={i} className="border-b border-line/60 py-1">{fmtDate(e.at)} · <b>{e.action}</b> · {e.actor} {Object.keys(e.detail).length ? JSON.stringify(e.detail).slice(0, 300) : ""}</li>)}
        </ul>
      </Section>
    </div>
  );
}
