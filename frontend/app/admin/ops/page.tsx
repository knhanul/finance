"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Check = { id: string; label: string; status: "ok" | "warning" | "error" | "off"; message: string; fix: string | null };
type Worker = {
  worker: string;
  label: string;
  interval_s: number;
  state: string;
  reason?: string | null;
  detail?: Record<string, unknown>;
  last_run?: string;
  last_ok?: string;
  last_error?: string;
  last_error_at?: string;
  stale: boolean;
};
type Flag = { key: string; label: string; value: boolean | number | string; default: boolean };
type Ops = { as_of: string; flags: Flag[]; workers: Worker[]; checks: Check[]; note: string };

const CHECK_LABEL = { ok: "정상", warning: "주의", error: "문제", off: "꺼짐" } as const;
const CHECK_TONE = { ok: "ok", warning: "warn", error: "error", off: "muted" } as const;
const WORKER_LABEL: Record<string, [string, "ok" | "warn" | "error" | "muted" | "info"]> = {
  ok: ["정상", "ok"],
  idle: ["대기(할 일 없음)", "info"],
  skipped: ["건너뜀", "warn"],
  off: ["꺼짐(설정)", "muted"],
  error: ["오류", "error"],
  stale: ["응답 없음", "error"],
  no_record: ["기록 없음", "muted"],
};

function detailText(d?: Record<string, unknown>) {
  if (!d) return "";
  return Object.entries(d)
    .filter(([, v]) => v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${k}: ${String(v)}`)
    .join(" · ");
}

export default function OpsPage() {
  const [o, setO] = useState<Ops | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api<Ops>("/api/admin/ops").then(setO).catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    load();
    const t = setInterval(load, 30000);
    return () => clearInterval(t);
  }, [load]);

  const problems = o?.checks.filter((c) => c.status === "error" || c.status === "warning").length ?? 0;

  return (
    <>
      <PageHeader
        title="운영 상태"
        desc="레이더·실시간·전망·성적표·장중 요약 워커가 실제로 돌고 있는지, 꺼져 있는지(설정), 조건이 안 맞아 건너뛰는지(이유)를 구분해 보여줍니다. 읽기 전용입니다."
        actions={<Button onClick={load}>새로고침</Button>}
      />
      <ErrorNote error={error} />
      {o && (
        <>
          <Section title={`점검 결과 · 확인 필요 ${problems}건`} aside={<span className="text-xs text-muted">{fmtDate(o.as_of)}</span>}>
            <ul className="space-y-2 md:hidden">
              {o.checks.map((c) => (
                <li key={c.id} className="rounded-lg border border-line p-3">
                  <div className="flex items-center justify-between gap-2"><span className="font-medium">{c.label}</span><Badge tone={CHECK_TONE[c.status]}>{CHECK_LABEL[c.status]}</Badge></div>
                  <p className="mt-1 text-sm">{c.message}</p>
                  {c.fix && <p className="mt-1 text-xs text-muted">조치: {c.fix}</p>}
                </li>
              ))}
            </ul>
            <div className="hidden md:block"><Table head={["항목", "상태", "내용", "조치"]}>
              {o.checks.map((c) => (
                <tr key={c.id}>
                  <td className="whitespace-nowrap">{c.label}</td>
                  <td><Badge tone={CHECK_TONE[c.status]}>{CHECK_LABEL[c.status]}</Badge></td>
                  <td className="min-w-[16rem]">{c.message}</td>
                  <td className="min-w-[12rem] text-xs text-muted">{c.fix ?? "—"}</td>
                </tr>
              ))}
            </Table></div>
          </Section>

          <Section title="워커 상태">
            <ul className="space-y-2 md:hidden">
              {o.workers.map((w) => {
                const [label, tone] = WORKER_LABEL[w.state] ?? [w.state, "muted"];
                return (
                  <li key={w.worker} className="rounded-lg border border-line p-3">
                    <div className="flex items-center justify-between gap-2"><span><span className="font-mono text-xs">{w.worker}</span> <span className="text-xs text-muted">{w.label}</span></span><Badge tone={tone}>{label}</Badge></div>
                    {w.reason && <p className="mt-1 text-sm">{w.reason}</p>}
                    {w.detail && detailText(w.detail) && <p className="text-xs text-muted">{detailText(w.detail)}</p>}
                    {w.stale && w.last_run && <p className="text-xs text-up">마지막 기록이 오래됨 — 컨테이너가 멈췄거나 재시작 중일 수 있습니다.</p>}
                    <p className="mt-1 text-xs text-muted">마지막 실행 {fmtDate(w.last_run)}</p>
                    {w.last_error && <p className="text-xs">최근 오류: {w.last_error} <span className="text-muted">{fmtDate(w.last_error_at)}</span></p>}
                  </li>
                );
              })}
            </ul>
            <div className="hidden md:block"><Table head={["워커", "상태", "이유·내용", "마지막 실행", "최근 오류"]}>
              {o.workers.map((w) => {
                const [label, tone] = WORKER_LABEL[w.state] ?? [w.state, "muted"];
                return (
                  <tr key={w.worker}>
                    <td className="min-w-[10rem]"><span className="font-mono text-xs">{w.worker}</span><br /><span className="text-xs text-muted">{w.label}</span></td>
                    <td><Badge tone={tone}>{label}</Badge></td>
                    <td className="min-w-[14rem] text-sm">
                      {w.reason ?? ""}
                      {w.detail && detailText(w.detail) && <div className="text-xs text-muted">{detailText(w.detail)}</div>}
                      {w.stale && w.last_run && <div className="text-xs text-up">마지막 기록이 오래됨 — 컨테이너가 멈췄거나 재시작 중일 수 있습니다.</div>}
                    </td>
                    <td className="whitespace-nowrap text-xs">{fmtDate(w.last_run)}</td>
                    <td className="min-w-[12rem] text-xs">{w.last_error ? <>{w.last_error}<br /><span className="text-muted">{fmtDate(w.last_error_at)}</span></> : "—"}</td>
                  </tr>
                );
              })}
            </Table></div>
            <p className="mt-2 text-xs text-muted">이 기록은 워커가 이번 버전으로 다시 시작된 뒤부터 쌓입니다. ‘기록 없음’이면 해당 컨테이너가 없거나 아직 이전 버전입니다.</p>
          </Section>

          <Section title="기능 설정 (.env)">
            <ul className="divide-y divide-line md:hidden">
              {o.flags.map((f) => (
                <li key={f.key} className="py-2">
                  <div className="flex items-center justify-between gap-2"><span className="font-mono text-xs break-all">{f.key}</span><FlagValue f={f} /></div>
                  <p className="text-xs text-muted">{f.label}</p>
                </li>
              ))}
            </ul>
            <div className="hidden md:block"><Table head={["설정", "값", "설명"]}>
              {o.flags.map((f) => (
                <tr key={f.key}>
                  <td className="font-mono text-xs">{f.key}</td>
                  <td><FlagValue f={f} /></td>
                  <td className="text-sm">{f.label}</td>
                </tr>
              ))}
            </Table></div>
            <p className="mt-2 text-xs text-muted">{o.note} 설정은 서버 .env 에서 바꾸고 해당 서비스를 재시작해야 반영됩니다.</p>
          </Section>
        </>
      )}
    </>
  );
}

function FlagValue({ f }: { f: Flag }) {
  return (
    <span className="whitespace-nowrap">
      {typeof f.value === "boolean" ? <Badge tone={f.value ? "ok" : "muted"}>{f.value ? "켜짐" : "꺼짐"}</Badge> : f.key === "RADAR_CODES" ? `${f.value}종목` : String(f.value)}
      {f.default && <span className="ml-1 text-xs text-muted">(기본값)</span>}
    </span>
  );
}
