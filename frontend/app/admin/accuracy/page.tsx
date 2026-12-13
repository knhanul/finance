"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Check = {
  key: string; label: string; status: "ok" | "warning" | "error" | "skipped"; count: number; checked: number | null;
  samples: Record<string, unknown>[]; note: string | null;
};
type Run = { id: number; as_of: string; days: number; status: string; checks: Check[]; duration_ms: number; created_at: string | null };
type Overview = {
  latest: Run | null;
  history: { id: number; as_of: string; status: string; duration_ms: number; counts: Record<string, number>; created_at: string | null }[];
  checks: { key: string; label: string }[];
};

const STATUS: Record<string, { label: string; tone: "ok" | "warn" | "error" | "muted" }> = {
  ok: { label: "정상", tone: "ok" },
  warning: { label: "확인 필요", tone: "warn" },
  error: { label: "오류", tone: "error" },
  skipped: { label: "자료 없음", tone: "muted" },
};

function StatusBadge({ s }: { s: string }) {
  const v = STATUS[s] ?? { label: s, tone: "muted" as const };
  return <Badge tone={v.tone}>{v.label}</Badge>;
}

function fmtVal(v: unknown): string {
  if (v === null || v === undefined) return "—";
  if (typeof v === "object") return JSON.stringify(v);
  return String(v);
}

export default function AccuracyAdmin() {
  const [d, setD] = useState<Overview | null>(null);
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [days, setDays] = useState(30);
  const [open, setOpen] = useState<string | null>(null);
  const load = useCallback(() => {
    api<Overview>("/api/admin/accuracy").then((o) => { setD(o); setRun(o.latest); }).catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  async function runNow() {
    setBusy(true); setError(null);
    try {
      const r = await api<Run>("/api/admin/accuracy/run", { method: "POST", body: JSON.stringify({ days }) });
      setRun(r); load();
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  async function show(id: number) {
    setError(null);
    try { setRun(await api<Run>(`/api/admin/accuracy/${id}`)); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  return (
    <>
      <PageHeader
        title="데이터 정확성"
        desc="저장된 시세·지수·재무와 그것으로 만든 분석 결과가 서로 맞는지 규칙으로 확인합니다. 점검은 값을 고치지 않고 기록만 합니다. 평일 15:30 자동 실행."
        actions={
          <div className="flex items-center gap-2 text-sm">
            <label className="flex items-center gap-1">최근
              <input type="number" min={1} max={400} value={days} onChange={(e) => setDays(Number(e.target.value))}
                className="w-16 rounded border border-line bg-white px-2 py-1" />일</label>
            <Button variant="primary" onClick={runNow} disabled={busy}>{busy ? "점검 중…" : "지금 점검"}</Button>
          </div>
        }
      />
      <ErrorNote error={error} />
      {d && !run && <p className="text-sm text-muted">아직 점검 기록이 없습니다. 「지금 점검」을 눌러 보세요.</p>}
      {run && (
        <Section title={`점검 결과 · 기준일 ${run.as_of} (최근 ${run.days}일)`}
          aside={<span className="text-xs text-muted"><StatusBadge s={run.status} /> {run.duration_ms.toLocaleString()}ms</span>}>
          <ul className="divide-y divide-line border-y border-line bg-white">
            {run.checks.map((c) => (
              <li key={c.key} className="px-3 py-2.5">
                <button type="button" className="flex w-full flex-wrap items-center gap-x-3 gap-y-1 text-left text-sm"
                  onClick={() => setOpen(open === c.key ? null : c.key)} aria-expanded={open === c.key}>
                  <StatusBadge s={c.status} />
                  <span className="font-medium">{c.label}</span>
                  <span className="text-muted">{c.count > 0 ? `${c.count.toLocaleString()}건` : ""}{c.checked != null ? ` · 대상 ${c.checked.toLocaleString()}` : ""}</span>
                  {c.samples.length > 0 && <span className="ml-auto text-xs text-accent">{open === c.key ? "접기" : "예시 보기"}</span>}
                </button>
                {c.note && <p className="mt-1 text-xs text-muted">{c.note}</p>}
                {open === c.key && c.samples.length > 0 && (
                  <div className="mt-2">
                    <Table head={Object.keys(c.samples[0])}>
                      {c.samples.map((row, i) => (
                        <tr key={i} className="border-b border-line last:border-0">
                          {Object.keys(c.samples[0]).map((k) => (
                            <td key={k} className="whitespace-nowrap px-3 py-1.5 tabular-nums">{fmtVal(row[k])}</td>
                          ))}
                        </tr>
                      ))}
                    </Table>
                  </div>
                )}
              </li>
            ))}
          </ul>
        </Section>
      )}
      {d && d.history.length > 0 && (
        <Section title="최근 점검 기록">
          <Table head={["기준일", "결과", "문제 항목", "소요", "실행 시각", ""]}>
            {d.history.map((h) => {
              const bad = Object.entries(h.counts).filter(([, n]) => n > 0);
              const labels = Object.fromEntries(d.checks.map((c) => [c.key, c.label]));
              return (
                <tr key={h.id} className="border-b border-line last:border-0">
                  <td className="px-3 py-2 tabular-nums">{h.as_of}</td>
                  <td className="px-3 py-2"><StatusBadge s={h.status} /></td>
                  <td className="px-3 py-2 text-xs">{bad.length ? bad.map(([k, n]) => `${labels[k] ?? k} ${n}`).join(", ") : "—"}</td>
                  <td className="px-3 py-2 tabular-nums">{h.duration_ms.toLocaleString()}ms</td>
                  <td className="whitespace-nowrap px-3 py-2 text-xs text-muted">{h.created_at ? fmtDate(h.created_at) : ""}</td>
                  <td className="px-3 py-2"><Button variant="ghost" onClick={() => show(h.id)}>보기</Button></td>
                </tr>
              );
            })}
          </Table>
        </Section>
      )}
    </>
  );
}
