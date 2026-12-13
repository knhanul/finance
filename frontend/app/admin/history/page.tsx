"use client";

import { useCallback, useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Section, Status, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Span = { first: string | null; last: string | null; days: number };
type Run = {
  id: string;
  status: string;
  start: string;
  end: string;
  steps: string[];
  snapshots: boolean;
  chunk_days: number;
  cursor: string | null;
  done: number;
  total: number;
  errors: { date: string | null; step: string; error: string }[];
  error_count: number;
  step_seconds: Record<string, number>;
  started_at: string;
  finished_at: string | null;
  updated_at: string;
};
type HistoryStatus = {
  run: Run | null;
  active_job: { id: number; status: string } | null;
  coverage: { prices: Span; steps: (Span & { step: string; label: string })[] };
  raw_prices: Span;
  unconfirmed_stocks: number;
  reprocess_job: { id: number; status: string } | null;
  steps: { step: string; label: string }[];
};

const input = "rounded border border-line px-2 py-1.5 text-sm";

function Meter({ value, total }: { value: number; total: number }) {
  const pct = total > 0 ? Math.min(100, (value / total) * 100) : 0;
  return (
    <div className="flex items-center gap-3">
      <div className="h-2 w-48 max-w-full overflow-hidden rounded-full bg-line" role="progressbar" aria-valuenow={value} aria-valuemax={total}>
        <div className="h-full rounded-full bg-ink" style={{ width: `${pct}%` }} />
      </div>
      <span className="text-sm tabular-nums">
        {value.toLocaleString()} / {total.toLocaleString()}일 ({pct.toFixed(1)}%)
      </span>
    </div>
  );
}

export default function HistoryPage() {
  const [s, setS] = useState<HistoryStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [steps, setSteps] = useState<string[]>([]);
  const [chunk, setChunk] = useState(20);
  const [snap, setSnap] = useState(true);
  const [rpStart, setRpStart] = useState("");
  const [rpEnd, setRpEnd] = useState("");

  const load = useCallback(() => {
    api<HistoryStatus>("/api/admin/history")
      .then((r) => {
        setS(r);
        setSteps((cur) => (cur.length ? cur : r.steps.map((x) => x.step)));
        setStart((cur) => cur || r.coverage.prices.first || "");
        setRpStart((cur) => cur || r.raw_prices.first || "");
      })
      .catch((e) => setError(e.message));
  }, []);
  useEffect(() => {
    load();
  }, [load]);
  const running = s?.run?.status === "running";
  useEffect(() => {
    if (!running) return;
    const t = setInterval(load, 10000);
    return () => clearInterval(t);
  }, [running, load]);

  async function call(path: string, body: unknown, ok: string) {
    setError(null);
    setMsg(null);
    try {
      await api(path, { method: "POST", body: JSON.stringify(body) });
      setMsg(ok);
      load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const run = s?.run;
  const label = (k: string) => s?.steps.find((x) => x.step === k)?.label ?? (k === "snapshots" ? "시장 스냅샷" : k);
  const priceDays = s?.coverage.prices.days ?? 0;

  return (
    <>
      <PageHeader
        title="과거 이력 구축"
        desc="저장된 과거 시세로 시장 종합·주도주·테마 온도·숨은 상승주를 오래된 날부터 하루씩 계산하고, 끝나면 시장 스냅샷을 다시 만듭니다. 외부 API 와 AI 는 호출하지 않습니다."
      />
      <ErrorNote error={error} />
      {msg && <p className="mb-4 text-sm text-ok">{msg}</p>}
      {s && (
        <>
          <Section title="계산된 기간">
            <Table head={["항목", "첫 날", "마지막 날", "일수", "시세일 대비"]}>
              <tr>
                <td>공공데이터 시세(기준)</td>
                <td>{s.coverage.prices.first ?? "—"}</td>
                <td>{s.coverage.prices.last ?? "—"}</td>
                <td className="tabular-nums">{priceDays.toLocaleString()}</td>
                <td>—</td>
              </tr>
              {s.coverage.steps.map((c) => (
                <tr key={c.step}>
                  <td>{c.label}</td>
                  <td>{c.first ?? "—"}</td>
                  <td>{c.last ?? "—"}</td>
                  <td className="tabular-nums">{c.days.toLocaleString()}</td>
                  <td className="tabular-nums">{priceDays ? `${Math.round((c.days / priceDays) * 100)}%` : "—"}</td>
                </tr>
              ))}
            </Table>
            <p className="mt-2 text-xs text-muted">
              시장 스냅샷은 매번 전체 기간을 다시 계산합니다. 유사 시장 검색용 특징값은 이력이 60거래일 이상 쌓인 날부터 만들어집니다.
            </p>
          </Section>

          <Section title="일괄 계산 진행" aside={run && <Status value={run.status} />}>
            {run ? (
              <div className="space-y-3 text-sm">
                <Meter value={run.done} total={run.total} />
                <dl className="grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-2">
                  <div><dt className="inline text-muted">기간 </dt><dd className="inline">{run.start} ~ {run.end}</dd></div>
                  <div><dt className="inline text-muted">마지막 계산일 </dt><dd className="inline">{run.cursor ?? "—"}</dd></div>
                  <div><dt className="inline text-muted">단계 </dt><dd className="inline">{run.steps.map(label).join(" → ")}{run.snapshots ? " → 시장 스냅샷" : ""}</dd></div>
                  <div><dt className="inline text-muted">묶음 </dt><dd className="inline">{run.chunk_days}일씩</dd></div>
                  <div><dt className="inline text-muted">시작 </dt><dd className="inline">{fmtDate(run.started_at)}</dd></div>
                  <div><dt className="inline text-muted">{run.finished_at ? "종료 " : "갱신 "}</dt><dd className="inline">{fmtDate(run.finished_at ?? run.updated_at)}</dd></div>
                  <div>
                    <dt className="inline text-muted">작업 </dt>
                    <dd className="inline">{s.active_job ? <>#{s.active_job.id} <Status value={s.active_job.status} /></> : "없음"}</dd>
                  </div>
                  <div><dt className="inline text-muted">단계별 소요 </dt><dd className="inline">{[...run.steps, ...(run.snapshots ? ["snapshots"] : [])].map((k) => `${label(k)} ${Math.round(run.step_seconds[k] ?? 0)}초`).join(" · ")}</dd></div>
                </dl>
                {run.status === "running" && !s.active_job && (
                  <p className="text-warn">실행 중인데 대기·실행 작업이 없습니다(워커 중단 등). 「재개」를 누르면 마지막 계산일 다음 날부터 이어집니다.</p>
                )}
                <div className="flex flex-wrap gap-2">
                  {run.status === "running" && <Button onClick={() => call("/api/admin/history/backfill/action", { action: "pause" }, "일시정지했습니다. 진행 중인 날짜까지 계산하고 멈춥니다.")}>일시정지</Button>}
                  {["paused", "running", "failed"].includes(run.status) && (
                    <Button onClick={() => call("/api/admin/history/backfill/action", { action: "resume" }, "재개했습니다.")}>재개</Button>
                  )}
                  {["paused", "running", "failed"].includes(run.status) && (
                    <Button onClick={() => confirm("일괄 계산을 취소할까요? 이미 계산된 날짜는 그대로 남습니다.") && call("/api/admin/history/backfill/action", { action: "cancel" }, "취소했습니다.")}>취소</Button>
                  )}
                  <Button variant="ghost" onClick={load}>새로고침</Button>
                </div>
                {run.error_count > 0 && (
                  <details>
                    <summary className="cursor-pointer text-up">오류 {run.error_count.toLocaleString()}건 (그날·그 단계만 건너뛰고 계속 진행)</summary>
                    <Table head={["날짜", "단계", "내용"]}>
                      {run.errors.map((e, i) => (
                        <tr key={i}><td>{e.date ?? "—"}</td><td>{label(e.step)}</td><td className="break-all text-xs">{e.error}</td></tr>
                      ))}
                    </Table>
                  </details>
                )}
              </div>
            ) : (
              <p className="text-sm text-muted">아직 실행한 적이 없습니다.</p>
            )}
          </Section>

          <Section title="새 일괄 계산">
            <div className="space-y-3 text-sm">
              <div className="flex flex-wrap items-center gap-2">
                <label className="flex items-center gap-1">시작 <input type="date" className={input} value={start} onChange={(e) => setStart(e.target.value)} /></label>
                <label className="flex items-center gap-1">끝 <input type="date" className={input} value={end} onChange={(e) => setEnd(e.target.value)} placeholder="최신 시세일" /></label>
                <label className="flex items-center gap-1">묶음 <input type="number" min={1} max={250} className={`${input} w-20`} value={chunk} onChange={(e) => setChunk(Number(e.target.value) || 20)} />일</label>
              </div>
              <div className="flex flex-wrap gap-3">
                {s.steps.map((x) => (
                  <label key={x.step} className="flex items-center gap-1">
                    <input type="checkbox" checked={steps.includes(x.step)} onChange={(e) => setSteps(e.target.checked ? [...steps, x.step] : steps.filter((y) => y !== x.step))} />
                    {x.label}
                  </label>
                ))}
                <label className="flex items-center gap-1">
                  <input type="checkbox" checked={snap} onChange={(e) => setSnap(e.target.checked)} />
                  마지막에 시장 스냅샷 재계산
                </label>
              </div>
              <Button
                variant="primary"
                disabled={!start || steps.length === 0 || running || run?.status === "paused"}
                onClick={() => call("/api/admin/history/backfill", { start, end: end || null, steps, chunk_days: chunk, snapshots: snap }, "일괄 계산을 등록했습니다. 워커가 묶음 단위로 처리합니다.")}
              >
                일괄 계산 시작
              </Button>
              <ul className="list-disc space-y-1 pl-5 text-xs text-muted">
                <li>&lsquo;신규 진입·발견&rsquo; 사건은 직전 계산과 비교해 만들어지므로 끝 날짜는 최신 시세일까지 두는 것을 권장합니다(중간에 끊으면 다음 날 사건이 실제와 달라질 수 있음).</li>
                <li>테마 구성 종목·종목 플래그는 현재 상태를 쓰므로 과거 날짜 결과에 사후 정보가 일부 섞일 수 있습니다. 시세·점수는 그날까지의 데이터만 씁니다.</li>
                <li>같은 날짜를 다시 계산하면 그날 결과를 지우고 새로 만듭니다. AI 해설은 만들지 않습니다.</li>
                <li>일상 작업보다 낮은 우선순위로 실행되며, 하루 약 수 초가 걸립니다(5년 ≈ 수 시간).</li>
              </ul>
            </div>
          </Section>

          <Section title="상장폐지 종목 보강(원본 재처리)">
            <div className="space-y-3 text-sm">
              <p className="text-muted">
                예전 수집에서는 종목 마스터에 없는 종목(주로 상장폐지)의 시세가 버려졌습니다. 보관된 공공데이터 원본 응답을 다시 읽어
                그 종목을 <Status value="unconfirmed" /> 로 등록하고 시세를 채웁니다(외부 API 호출 없음, 해시 확인).
                생존 편향을 줄이려면 일괄 계산보다 먼저 실행하세요.
              </p>
              <Table head={["항목", "값"]}>
                <tr><td>보관된 시세 원본</td><td>{s.raw_prices.days ? `${s.raw_prices.first} ~ ${s.raw_prices.last} (${s.raw_prices.days.toLocaleString()}일)` : "없음"}</td></tr>
                <tr><td>미확인 종목</td><td className="tabular-nums">{s.unconfirmed_stocks.toLocaleString()}개</td></tr>
                <tr><td>재처리 작업</td><td>{s.reprocess_job ? <>#{s.reprocess_job.id} <Status value={s.reprocess_job.status} /></> : "없음"}</td></tr>
              </Table>
              <div className="flex flex-wrap items-center gap-2">
                <label className="flex items-center gap-1">시작 <input type="date" className={input} value={rpStart} onChange={(e) => setRpStart(e.target.value)} /></label>
                <label className="flex items-center gap-1">끝 <input type="date" className={input} value={rpEnd} onChange={(e) => setRpEnd(e.target.value)} /></label>
                <Button
                  disabled={!rpStart || !!s.reprocess_job}
                  onClick={() => call("/api/admin/history/reprocess", { start: rpStart, end: rpEnd || null }, "재처리 작업을 등록했습니다(120일씩 이어서 실행).")}
                >
                  재처리 시작
                </Button>
              </div>
            </div>
          </Section>
        </>
      )}
    </>
  );
}
