"use client";

import { useCallback, useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Section, Status, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import type { Job, JobType, ScheduleEntry } from "@/lib/types";

type ErrRow = { id: number; job_id: number | null; provider_code: string | null; error_type: string; message: string; occurred_at: string };

export default function JobsPage() {
  const [types, setTypes] = useState<JobType[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({});
  const [filter, setFilter] = useState("");
  const [errors, setErrors] = useState<ErrRow[]>([]);
  const [schedule, setSchedule] = useState<ScheduleEntry[]>([]);
  const [scheduleText, setScheduleText] = useState("");
  const [jobType, setJobType] = useState("");
  const [params, setParams] = useState("{}");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    const q = filter ? `?status=${filter}` : "";
    api<{ counts: Record<string, number>; items: Job[] }>(`/api/admin/jobs${q}`)
      .then((r) => {
        setJobs(r.items);
        setCounts(r.counts);
      })
      .catch((e) => setError(e.message));
    api<ErrRow[]>("/api/admin/collection-errors?limit=30").then(setErrors).catch(() => {});
  }, [filter]);

  useEffect(() => {
    api<JobType[]>("/api/admin/job-types").then((t) => {
      setTypes(t);
      setJobType(t.find((x) => !x.blocked)?.job_type ?? "");
    });
    api<ScheduleEntry[]>("/api/admin/schedule").then((s) => {
      setSchedule(s);
      // blocked 는 화면 표시용 값이라 편집·저장 대상에서 뺀다
      setScheduleText(JSON.stringify(s.map(({ blocked: _b, ...e }) => e), null, 2));
    });
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [load]);

  async function run<T>(fn: () => Promise<T>, ok?: string) {
    setError(null);
    setNotice(null);
    try {
      await fn();
      if (ok) setNotice(ok);
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  function enqueue() {
    let p: unknown;
    try {
      p = JSON.parse(params || "{}");
    } catch {
      setError("params 는 JSON 형식이어야 합니다");
      return;
    }
    run(async () => {
      const r = await api<{ created: boolean }>("/api/admin/jobs", {
        method: "POST",
        body: JSON.stringify({ job_type: jobType, params: p }),
      });
      if (!r.created) throw new Error("동일한 작업이 이미 대기 중입니다");
    }, "작업을 등록했습니다. Worker 가 실행 중이어야 처리됩니다.");
  }

  function saveSchedule() {
    let s: unknown;
    try {
      s = JSON.parse(scheduleText);
    } catch {
      setError("스케줄은 JSON 배열이어야 합니다");
      return;
    }
    run(async () => {
      const r = await api<ScheduleEntry[]>("/api/admin/schedule", { method: "PUT", body: JSON.stringify(s) });
      setSchedule(r);
    }, "스케줄을 저장했습니다.");
  }

  const help = types.find((t) => t.job_type === jobType);

  return (
    <>
      <PageHeader title="수집 작업" desc="데이터 수집 작업의 등록, 진행 현황, 실패 작업 재실행과 자동 수집 일정을 관리합니다." />
      <ErrorNote error={error} />
      {notice && <p className="my-4 rounded border border-ok/30 bg-ok/5 px-3 py-2 text-sm text-ok">{notice}</p>}

      {types.some((t) => t.blocked) && (
        <p className="my-4 rounded border border-warn/30 bg-warn/5 px-3 py-2 text-sm text-warn">
          데이터 수집은 외부 시스템이 DB 에 직접 넣도록 설정돼 있습니다(<code className="break-all">COLLECTION_SOURCE=external</code>).
          서버는 KIS·공공데이터·DART·ECOS 수집 작업을 등록·실행하지 않고, 대기열에 남은 수집 작업은 실행하지 않고 취소합니다.
          분석·점검·리포트 작업은 그대로 동작합니다.
        </p>
      )}

      <Section title="새 작업 등록">
        <div className="flex flex-col gap-3 border-y border-line bg-white px-4 py-4 md:flex-row md:items-start">
          <select className="rounded border border-line px-2 py-1.5 text-sm" value={jobType} onChange={(e) => setJobType(e.target.value)}>
            {types.map((t) => (
              <option key={t.job_type} value={t.job_type} disabled={!!t.blocked}>
                {t.blocked ? "[외부 수집] " : ""}{t.description} ({t.job_type})
              </option>
            ))}
          </select>
          <div className="flex-1">
            <input
              className="w-full rounded border border-line px-2 py-1.5 font-mono text-xs"
              value={params}
              onChange={(e) => setParams(e.target.value)}
            />
            {help && <p className="mt-1 text-xs text-muted">params 예: {help.params_help}</p>}
          </div>
          <Button variant="primary" onClick={enqueue} disabled={!jobType}>등록</Button>
        </div>
      </Section>

      <Section
        title="작업 목록"
        aside={
          <div className="flex flex-wrap gap-1 text-xs">
            {["", "queued", "running", "succeeded", "failed", "cancelled"].map((s) => (
              <button key={s} onClick={() => setFilter(s)} className={`rounded px-2 py-1 ${filter === s ? "bg-ink text-white" : "text-muted"}`}>
                {s ? `${s} ${counts[s] ?? 0}` : "전체"}
              </button>
            ))}
          </div>
        }
      >
        <Table head={["#", "작업", "상태", "시도", "등록", "완료", "결과/오류", ""]}>
          {jobs.map((j) => (
            <tr key={j.id} className="align-top">
              <td className="tabular-nums text-muted">{j.id}</td>
              <td>
                <div className="font-medium">{j.job_type}</div>
                <code className="text-xs text-muted">{JSON.stringify(j.params)}</code>
              </td>
              <td><Status value={j.status} /></td>
              <td className="tabular-nums">{j.attempts}/{j.max_attempts}</td>
              <td className="whitespace-nowrap text-xs">{fmtDate(j.created_at)}<div className="text-muted">{j.created_by}</div></td>
              <td className="whitespace-nowrap text-xs">{fmtDate(j.finished_at)}</td>
              <td className="max-w-md text-xs">
                {j.error ? <span className="text-up">{j.error}</span> : <code className="break-all text-muted">{j.result ? JSON.stringify(j.result) : ""}</code>}
              </td>
              <td className="whitespace-nowrap">
                {["failed", "cancelled", "succeeded"].includes(j.status) && (
                  <Button variant="ghost" onClick={() => run(() => api(`/api/admin/jobs/${j.id}/retry`, { method: "POST" }))}>재실행</Button>
                )}
                {j.status === "queued" && (
                  <Button variant="ghost" onClick={() => run(() => api(`/api/admin/jobs/${j.id}/cancel`, { method: "POST" }))}>취소</Button>
                )}
              </td>
            </tr>
          ))}
        </Table>
        {jobs.length === 0 && <p className="py-6 text-center text-sm text-muted">작업이 없습니다.</p>}
      </Section>

      <Section title="최근 수집 오류">
        <Table head={["시각", "작업", "제공처", "유형", "메시지"]}>
          {errors.map((e) => (
            <tr key={e.id} className="align-top">
              <td className="whitespace-nowrap text-xs">{fmtDate(e.occurred_at)}</td>
              <td className="tabular-nums">{e.job_id ?? "—"}</td>
              <td>{e.provider_code ?? "—"}</td>
              <td className="text-xs">{e.error_type}</td>
              <td className="text-xs text-up">{e.message}</td>
            </tr>
          ))}
        </Table>
      </Section>

      <Section title="자동 수집 일정 (KST)">
        <p className="mb-3 text-sm text-muted">
          n8n 이 <code className="break-all">/api/scheduler/jobs</code> 로 실행 시각을 정하는 작업은 여기서 「중지」로 두어 두 번 등록되지 않게 합니다.
          같은 <code>dedupe_key</code> 의 작업이 대기·실행 중이면 새로 등록되지 않습니다(끝난 뒤 같은 키로 다시 보내면 새 작업이 됩니다).
        </p>
        <Table head={["ID", "시각", "요일", "작업", "사용"]}>
          {schedule.map((s) => (
            <tr key={s.id}>
              <td>{s.id}</td>
              <td className="tabular-nums">{s.time}</td>
              <td>{s.days === "weekdays" ? "평일" : s.days === "saturday" ? "토요일" : "매일"}</td>
              <td>{s.job_type}</td>
              <td>{s.blocked ? <Status value="external" /> : s.enabled ? "사용" : "중지"}</td>
            </tr>
          ))}
        </Table>
        <details className="mt-3">
          <summary className="cursor-pointer text-sm text-muted">일정 편집(JSON)</summary>
          <textarea
            className="mt-2 h-64 w-full rounded border border-line bg-white p-2 font-mono text-xs"
            value={scheduleText}
            onChange={(e) => setScheduleText(e.target.value)}
          />
          <Button onClick={saveSchedule}>일정 저장</Button>
        </details>
      </Section>
    </>
  );
}
