"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Status, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type AiSettings = {
  paused: boolean; pause_reason: string | null; daily_limit: number; hourly_limit: number; lease_seconds: number;
  auto_publish: boolean; intraday_stories: boolean; intraday_auto_publish: boolean; hold_failed_stories: boolean; allowed_ai_providers: string[]; model_note: string;
};
type Overview = {
  settings: AiSettings;
  usage: { last_hour: number; last_24h: number };
  counts: Record<string, number>;
  worker_token_configured: boolean;
  last_worker_activity: { event: string; at: string } | null;
  job_types: { job_type: string; label: string }[];
  licenses: { ai_transfer: Record<string, string>; public_web: Record<string, string> };
};
type AiJobRow = {
  id: number; job_type: string; label: string; status: string; data_as_of: string | null; attempts: number; max_attempts: number;
  lease_owner: string | null; created_by: string | null; created_at: string; finished_at: string | null; error: string | null;
};
type PromptRow = { id: number; job_type: string; version: number; active: boolean; note: string | null; created_by: string | null; created_at: string; content: string };

export default function AiPage() {
  const [ov, setOv] = useState<Overview | null>(null);
  const [jobs, setJobs] = useState<AiJobRow[]>([]);
  const [filter, setFilter] = useState("");
  const [prompts, setPrompts] = useState<PromptRow[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [form, setForm] = useState({ job_type: "daily-story", trade_date: "", force: false });
  const [limits, setLimits] = useState({ daily_limit: 0, hourly_limit: 0, providers: "" });
  const [editing, setEditing] = useState<{ job_type: string; content: string; note: string } | null>(null);

  const load = useCallback(() => {
    api<Overview>("/api/admin/ai/overview").then((o) => {
      setOv(o);
      setLimits({ daily_limit: o.settings.daily_limit, hourly_limit: o.settings.hourly_limit, providers: o.settings.allowed_ai_providers.join(",") });
    }).catch((e) => setError(e.message));
    api<AiJobRow[]>(`/api/admin/ai/jobs${filter ? `?status=${filter}` : ""}`).then(setJobs).catch((e) => setError(e.message));
    api<PromptRow[]>("/api/admin/ai/prompts").then(setPrompts).catch(() => {});
  }, [filter]);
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
  const putSettings = (body: Partial<AiSettings>, ok: string) =>
    run(() => api("/api/admin/ai/settings", { method: "PUT", body: JSON.stringify(body) }), ok);

  const activePrompts = prompts.filter((p) => p.active);
  return (
    <div>
      <PageHeader
        title="AI 작업"
        desc="MacBook 의 AI Worker 가 이 대기열을 가져가 OpenClaw 로 처리합니다(Pull 방식). 결과는 자동 검증 후 「콘텐츠 발행」에서 확인합니다."
      />
      <ErrorNote error={error} />
      {notice && <p className="my-3 text-sm text-ok">{notice}</p>}

      {ov && (
        <Section title="상태">
          <div className="grid gap-4 text-sm md:grid-cols-3">
            <div className="rounded border border-line bg-white p-4">
              <p className="text-xs text-muted">Worker 연결</p>
              <p className="mt-1">{ov.worker_token_configured ? <Badge tone="ok">토큰 설정됨</Badge> : <Badge tone="warn">FINANCE_WORKER_TOKEN 미설정</Badge>}</p>
              <p className="mt-2 text-xs text-muted">최근 활동: {ov.last_worker_activity ? `${ov.last_worker_activity.event} · ${fmtDate(ov.last_worker_activity.at)}` : "없음"}</p>
            </div>
            <div className="rounded border border-line bg-white p-4">
              <p className="text-xs text-muted">호출 한도 (최근 1시간 / 24시간)</p>
              <p className="mt-1 text-lg">{ov.usage.last_hour} / {ov.settings.hourly_limit} · {ov.usage.last_24h} / {ov.settings.daily_limit}</p>
              <p className="mt-2">
                {ov.settings.paused ? (
                  <>
                    <Badge tone="error">일시중단</Badge> <span className="text-xs text-muted">{ov.settings.pause_reason}</span>
                    <Button className="ml-2" onClick={() => putSettings({ paused: false }, "AI 작업을 재개했습니다")}>재개</Button>
                  </>
                ) : (
                  <Button onClick={() => putSettings({ paused: true }, "AI 작업을 일시중단했습니다")}>일시중단</Button>
                )}
              </p>
            </div>
            <div className="rounded border border-line bg-white p-4">
              <p className="text-xs text-muted">작업 현황</p>
              <p className="mt-1 flex flex-wrap gap-1">
                {Object.entries(ov.counts).map(([k, v]) => <span key={k}><Status value={k} /> {v}</span>)}
                {Object.keys(ov.counts).length === 0 && <span className="text-muted">작업 없음</span>}
              </p>
            </div>
          </div>
          <div className="mt-4 overflow-x-auto">
            <table className="text-xs">
              <thead className="text-left text-muted"><tr><th className="pr-4">데이터셋</th><th className="pr-4">외부 AI 전달</th><th>공개 웹</th></tr></thead>
              <tbody>
                {Object.keys(ov.licenses.ai_transfer).map((ds) => (
                  <tr key={ds}><td className="py-1 pr-4">{ds}</td><td className="pr-4"><Status value={ov.licenses.ai_transfer[ds]} /></td><td><Status value={ov.licenses.public_web[ds]} /></td></tr>
                ))}
              </tbody>
            </table>
            <p className="mt-1 text-xs text-muted">미확인 데이터셋은 AI 요청에서 빠지고(필수 데이터셋이면 작업 생성 불가), 공개 화면에 표시되지 않습니다. 변경: <Link className="underline" href="/admin/licenses">데이터 이용 권한</Link></p>
          </div>
        </Section>
      )}

      {ov && (
        <Section title="설정">
          <div className="flex flex-wrap items-end gap-3 text-sm">
            <label className="flex flex-col text-xs text-muted">일일 한도
              <input type="number" min={0} className="w-24 rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={limits.daily_limit}
                onChange={(e) => setLimits({ ...limits, daily_limit: Number(e.target.value) })} />
            </label>
            <label className="flex flex-col text-xs text-muted">시간당 한도
              <input type="number" min={0} className="w-24 rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={limits.hourly_limit}
                onChange={(e) => setLimits({ ...limits, hourly_limit: Number(e.target.value) })} />
            </label>
            <label className="flex flex-col text-xs text-muted">허용 AI 제공처(쉼표)
              <input className="w-48 rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={limits.providers}
                onChange={(e) => setLimits({ ...limits, providers: e.target.value })} />
            </label>
            <Button onClick={() => putSettings({ daily_limit: limits.daily_limit, hourly_limit: limits.hourly_limit,
              allowed_ai_providers: limits.providers.split(",").map((s) => s.trim()).filter(Boolean) }, "설정을 저장했습니다")}>저장</Button>
            <label className="ml-4 flex items-center gap-2">
              <input type="checkbox" checked={ov.settings.auto_publish} onChange={(e) => putSettings({ auto_publish: e.target.checked }, "자동 발행 설정을 바꿨습니다")} />
              자동 발행(공개 권한 확인된 경우만, 보류 콘텐츠 제외)
            </label>
            <label className="ml-4 flex items-center gap-2">
              <input type="checkbox" checked={ov.settings.intraday_stories} onChange={(e) => putSettings({ intraday_stories: e.target.checked }, "장중·장 마감 이야기 설정을 바꿨습니다")} />
              장중·장 마감 이야기 만들기(하루 최대 4회 추가 AI 호출)
            </label>
            <label className="ml-4 flex items-center gap-2">
              <input type="checkbox" checked={ov.settings.intraday_auto_publish} onChange={(e) => putSettings({ intraday_auto_publish: e.target.checked }, "장중 이야기 자동 발행 설정을 바꿨습니다")} />
              장중·장 마감 이야기 바로 발행(보류 콘텐츠 제외)
            </label>
            <label className="ml-4 flex items-center gap-2">
              <input type="checkbox" checked={!!ov.settings.hold_failed_stories} onChange={(e) => putSettings({ hold_failed_stories: e.target.checked }, "검증 실패 보류 설정을 바꿨습니다")} />
              검증에 걸린 이야기 보류(끄면 게시하고 본문 아래 「주의」 표시, 투자 권유·지시문 흔적·전망은 늘 보류)
            </label>
          </div>
          <p className="mt-2 text-xs text-muted">{ov.settings.model_note} · 허용 목록에 없는 제공처(예: 승인되지 않은 유료 API)의 결과는 거부됩니다.</p>
        </Section>
      )}

      <Section title="수동 해설 생성">
        <div className="flex flex-wrap items-end gap-3 text-sm">
          <label className="flex flex-col text-xs text-muted">유형
            <select className="rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={form.job_type} onChange={(e) => setForm({ ...form, job_type: e.target.value })}>
              {ov?.job_types.map((t) => <option key={t.job_type} value={t.job_type}>{t.label} ({t.job_type})</option>)}
            </select>
          </label>
          <label className="flex flex-col text-xs text-muted">기준일(비우면 최신 시세일)
            <input type="date" className="rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={form.trade_date} onChange={(e) => setForm({ ...form, trade_date: e.target.value })} />
          </label>
          <label className="flex items-center gap-2"><input type="checkbox" checked={form.force} onChange={(e) => setForm({ ...form, force: e.target.checked })} />완료된 작업이 있어도 다시 생성</label>
          <Button variant="primary" onClick={() => run(() => api("/api/admin/ai/jobs", { method: "POST", body: JSON.stringify({ job_type: form.job_type, trade_date: form.trade_date || null, force: form.force }) }), "AI 작업을 대기열에 넣었습니다")}>대기열에 추가</Button>
        </div>
      </Section>

      <Section title="작업 대기열" aside={
        <select className="rounded border border-line bg-white px-2 py-1 text-sm" value={filter} onChange={(e) => setFilter(e.target.value)}>
          <option value="">전체</option>
          {["queued", "leased", "completed", "failed", "cancelled"].map((s) => <option key={s} value={s}>{s}</option>)}
        </select>
      }>
        <Table head={["#", "유형", "상태", "기준", "시도", "Worker", "생성", "오류", ""]}>
          {jobs.map((j) => (
            <tr key={j.id}>
              <td><Link className="underline" href={`/admin/ai/${j.id}`}>{j.id}</Link></td>
              <td>{j.label}</td>
              <td><Status value={j.status} /></td>
              <td className="whitespace-nowrap text-xs">{j.data_as_of?.slice(0, 10)}</td>
              <td>{j.attempts}/{j.max_attempts}</td>
              <td className="text-xs">{j.lease_owner ?? "—"}</td>
              <td className="whitespace-nowrap text-xs">{fmtDate(j.created_at)}<br /><span className="text-muted">{j.created_by}</span></td>
              <td className="max-w-xs truncate text-xs text-up" title={j.error ?? ""}>{j.error}</td>
              <td className="whitespace-nowrap">
                {["queued", "leased"].includes(j.status) && <Button variant="ghost" onClick={() => run(() => api(`/api/admin/ai/jobs/${j.id}/cancel`, { method: "POST" }), "취소했습니다")}>취소</Button>}
                {["failed", "cancelled"].includes(j.status) && <Button variant="ghost" onClick={() => run(() => api(`/api/admin/ai/jobs/${j.id}/retry`, { method: "POST" }), "다시 대기열에 넣었습니다")}>재실행</Button>}
              </td>
            </tr>
          ))}
          {jobs.length === 0 && <tr><td colSpan={9} className="text-center text-muted">작업이 없습니다</td></tr>}
        </Table>
      </Section>

      <Section title="프롬프트 (활성 버전)">
        <Table head={["유형", "버전", "메모", "작성", ""]}>
          {activePrompts.map((p) => (
            <tr key={p.id}>
              <td>{p.job_type}</td>
              <td>v{p.version} <span className="text-xs text-muted">(전체 {prompts.filter((x) => x.job_type === p.job_type).length}개)</span></td>
              <td className="text-xs">{p.note}</td>
              <td className="text-xs">{p.created_by} · {fmtDate(p.created_at)}</td>
              <td><Button variant="ghost" onClick={() => setEditing({ job_type: p.job_type, content: p.content, note: "" })}>편집</Button></td>
            </tr>
          ))}
        </Table>
        {editing && (
          <div className="mt-4 rounded border border-line bg-white p-4">
            <p className="mb-2 text-sm font-semibold">{editing.job_type} 새 버전 작성 <span className="text-xs font-normal text-muted">저장하면 새 버전이 활성화되고 이전 버전은 보존됩니다</span></p>
            <textarea className="h-80 w-full rounded border border-line p-2 font-mono text-xs" value={editing.content} onChange={(e) => setEditing({ ...editing, content: e.target.value })} />
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <input className="flex-1 rounded border border-line px-2 py-1 text-sm" placeholder="변경 메모" value={editing.note} onChange={(e) => setEditing({ ...editing, note: e.target.value })} />
              <Button variant="primary" onClick={() => run(async () => {
                await api("/api/admin/ai/prompts", { method: "POST", body: JSON.stringify(editing) });
                setEditing(null);
              }, "새 프롬프트 버전을 저장했습니다")}>새 버전 저장</Button>
              <Button onClick={() => setEditing(null)}>닫기</Button>
            </div>
            <div className="mt-3 text-xs text-muted">
              이전 버전:{" "}
              {prompts.filter((x) => x.job_type === editing.job_type && !x.active).map((x) => (
                <Button key={x.id} variant="ghost" onClick={() => run(() => api(`/api/admin/ai/prompts/${x.id}/activate`, { method: "POST" }), `v${x.version} 을 활성화했습니다`)}>v{x.version} 활성화</Button>
              ))}
            </div>
          </div>
        )}
      </Section>
    </div>
  );
}
