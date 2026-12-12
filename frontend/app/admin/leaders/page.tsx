"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Params = {
  weights: Record<string, number>; periods: number[]; top_n: number; min_coverage_pct: number;
  min_avg_trading_value: number; main_period: number; ai_on_events: boolean; [k: string]: unknown;
};
type Version = { id: number; version: string; params: Params; active: boolean; note: string | null; created_by: string | null; created_at: string };
type Overview = {
  active_version: Version; versions: Version[]; runs: { trade_date: string; periods: number; computed_at: string }[];
  component_labels: Record<string, string>; labels: Record<string, string>; defaults: Params; latest_price_date: string | null;
};
type Item = { code: string; name: string; market: string; rank_all: number | null; score: number | null; coverage_pct: number; labels: string[]; relative_pp: number | null; rank_change?: number | null };
type List = { trade_date: string; period: number; items: Item[]; universe: number; ranked: number; datasets: string[]; meta: { available?: Record<string, number>; benchmarks?: Record<string, { source: string; return_pct: number | null }> } };
type Flows = {
  trade_date: string | null;
  status: { market_rows: number; stock_rows: number; stock_latest: string | null; stock_count_latest: number; market_latest: string | null };
  unit: { unit: string | null; source: string | null };
  inference: { unit: string | null; samples: number; median_ratio?: number; note: string };
  unit_labels: Record<string, string>;
};

export default function LeadersAdmin() {
  const [ov, setOv] = useState<Overview | null>(null);
  const [list, setList] = useState<List | null>(null);
  const [flows, setFlows] = useState<Flows | null>(null);
  const [period, setPeriod] = useState(20);
  const [date, setDate] = useState("");
  const [draft, setDraft] = useState<Params | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Overview>("/api/admin/leaders/overview").then((o) => { setOv(o); setDraft((d) => d ?? structuredClone(o.active_version.params)); }).catch((e) => setError(e.message));
    api<Flows>("/api/admin/flows").then(setFlows).catch(() => setFlows(null));
  }, []);
  useEffect(load, [load]);
  useEffect(() => {
    api<List>(`/api/admin/leaders?period=${period}&limit=30`).then(setList).catch(() => setList(null));
  }, [period, ov]);

  async function run(fn: () => Promise<string>) {
    setError(null);
    setNotice(null);
    try {
      setNotice(await fn());
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const wsum = draft ? Object.values(draft.weights).reduce((a, b) => a + Number(b || 0), 0) : 0;

  return (
    <div>
      <PageHeader title="주도주·수급" desc="주도주 점수 계산, 가중치 버전 관리, 투자자 매매동향 수집 상태. 점수는 투자 추천이 아니며 확보되지 않은 지표는 제외 후 재정규화합니다." />
      <ErrorNote error={error} />
      {notice && <p className="my-3 text-sm text-ok">{notice}</p>}

      <Section title="지금 계산" aside={ov?.latest_price_date ? `최신 시세일 ${ov.latest_price_date}` : "시세 없음"}>
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <label className="flex flex-col text-xs text-muted">기준일(비우면 최신 시세일)
            <input type="date" className="rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={date} onChange={(e) => setDate(e.target.value)} />
          </label>
          <Button variant="primary" onClick={() => run(async () => {
            const r = await api<{ trade_date: string; version: string; periods: Record<string, { ranked?: number; events?: Record<string, number>; skipped?: string }>; ai?: { created: boolean; reason?: string; ai_job_id?: number } }>(
              "/api/admin/leaders/compute", { method: "POST", body: JSON.stringify({ trade_date: date || null }) });
            const ev = Object.entries(r.periods).map(([p, v]) => v.skipped ? `${p}일 건너뜀(${v.skipped})`
              : `${p}일 ${v.ranked}종목${Object.keys(v.events ?? {}).length ? ` (${Object.entries(v.events ?? {}).map(([k, n]) => `${ov?.labels[k] ?? k} ${n}`).join(", ")})` : ""}`).join(" · ");
            const ai = r.ai ? (r.ai.created ? ` · AI 해설 작업 #${r.ai.ai_job_id}` : ` · AI 작업 미생성: ${r.ai.reason}`) : "";
            return `${r.trade_date} 계산 완료(${r.version}): ${ev}${ai}`;
          })}>계산</Button>
          <span className="text-xs text-muted">과거 기간 일괄 계산은 「수집 작업」에서 analysis.leaders 에 {`{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}`} 로 등록하세요(순위 이력·신규 주도주 판단에 필요).</span>
        </div>
      </Section>

      {draft && ov && (
        <Section title="가중치·기준" aside={<>현재 활성 <b>{ov.active_version.version}</b></>}>
          <div className="grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-3">
            {Object.keys(ov.component_labels).map((k) => (
              <label key={k} className="flex items-center justify-between gap-2 text-sm">
                <span>{ov.component_labels[k]}</span>
                <input type="number" min={0} max={100} className="w-20 rounded border border-line bg-white px-2 py-1 text-right"
                  value={draft.weights[k]} onChange={(e) => setDraft({ ...draft, weights: { ...draft.weights, [k]: Number(e.target.value) } })} />
              </label>
            ))}
          </div>
          <p className="mt-1 text-xs text-muted">합계 {wsum} (합이 100 이 아니어도 비율로 적용됩니다). 뉴스·관심도는 데이터가 확보되기 전까지 계산에서 제외됩니다.</p>
          <div className="mt-4 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2 lg:grid-cols-4">
            <label className="flex items-center justify-between gap-2">주도주 순위 기준(상위 N)
              <input type="number" min={1} className="w-20 rounded border border-line bg-white px-2 py-1 text-right" value={draft.top_n} onChange={(e) => setDraft({ ...draft, top_n: Number(e.target.value) })} /></label>
            <label className="flex items-center justify-between gap-2">최소 지표 확보율(%)
              <input type="number" min={0} max={100} className="w-20 rounded border border-line bg-white px-2 py-1 text-right" value={draft.min_coverage_pct} onChange={(e) => setDraft({ ...draft, min_coverage_pct: Number(e.target.value) })} /></label>
            <label className="flex items-center justify-between gap-2">최소 평균 거래대금(억원)
              <input type="number" min={0} className="w-20 rounded border border-line bg-white px-2 py-1 text-right" value={draft.min_avg_trading_value / 1e8} onChange={(e) => setDraft({ ...draft, min_avg_trading_value: Number(e.target.value) * 1e8 })} /></label>
            <label className="flex items-center justify-between gap-2">사건 발생 시 AI 해설 작업
              <input type="checkbox" checked={draft.ai_on_events} onChange={(e) => setDraft({ ...draft, ai_on_events: e.target.checked })} /></label>
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <input className="min-w-[16rem] flex-1 rounded border border-line bg-white px-2 py-1 text-sm" placeholder="변경 사유(기록됨)" value={note} onChange={(e) => setNote(e.target.value)} />
            <Button variant="primary" onClick={() => run(async () => {
              const v = await api<Version>("/api/admin/leaders/versions", { method: "POST", body: JSON.stringify({ params: draft, note: note || null, activate: true }) });
              setNote("");
              return `${v.version} 저장·활성화. 다음 계산부터 적용됩니다(과거 결과는 그대로 보존).`;
            })}>새 버전으로 저장·활성화</Button>
            <Button variant="ghost" onClick={() => setDraft(structuredClone(ov.active_version.params))}>되돌리기</Button>
            <Button variant="ghost" onClick={() => setDraft(structuredClone(ov.defaults))}>초기값</Button>
          </div>
          <div className="mt-6">
            <Table head={["버전", "가중치", "메모", "작성", "상태", ""]}>
              {ov.versions.map((v) => (
                <tr key={v.id}>
                  <td className="whitespace-nowrap font-medium">{v.version}</td>
                  <td className="text-xs">{Object.keys(ov.component_labels).map((k) => `${ov.component_labels[k].slice(0, 6)} ${v.params.weights[k] ?? 0}`).join(" · ")}</td>
                  <td className="text-xs">{v.note ?? "—"}</td>
                  <td className="whitespace-nowrap text-xs">{v.created_by} · {fmtDate(v.created_at)}</td>
                  <td>{v.active ? <Badge tone="ok">활성</Badge> : <Badge>보관</Badge>}</td>
                  <td>{!v.active && <Button variant="ghost" onClick={() => run(async () => { await api(`/api/admin/leaders/versions/${v.id}/activate`, { method: "POST" }); setDraft(structuredClone(v.params)); return `${v.version} 활성화`; })}>활성화</Button>}</td>
                </tr>
              ))}
            </Table>
          </div>
        </Section>
      )}

      <Section title="계산 결과" aside={
        <select className="rounded border border-line bg-white px-2 py-1 text-sm" value={period} onChange={(e) => setPeriod(Number(e.target.value))}>
          {(ov?.active_version.params.periods ?? [1, 5, 20, 60, 120]).map((p) => <option key={p} value={p}>{p}일</option>)}
        </select>}>
        {!list ? <p className="text-sm text-muted">계산 결과가 없습니다.</p> : (
          <>
            <p className="mb-2 text-xs text-muted">
              {list.trade_date} · 순위 {list.ranked}/{list.universe}종목 · 데이터셋 {list.datasets.join(", ")} ·
              확보: 수급 {list.meta.available?.flows ?? 0}, 업종 {list.meta.available?.sector ?? 0} 종목 ·
              벤치마크 {Object.entries(list.meta.benchmarks ?? {}).map(([m, b]) => `${m} ${b.source === "index" ? "지수" : "중앙값"} ${b.return_pct}%`).join(", ")}
            </p>
            <Table head={["순위", "변화", "종목", "점수", "시장 대비", "확보", "라벨"]}>
              {list.items.map((it) => (
                <tr key={it.code}>
                  <td>{it.rank_all}</td>
                  <td className="text-xs">{it.rank_change == null ? "—" : it.rank_change > 0 ? `▲${it.rank_change}` : it.rank_change < 0 ? `▼${-it.rank_change}` : "―"}</td>
                  <td><Link href={`/leaders/${it.code}`} className="underline" target="_blank">{it.name}</Link> <span className="text-xs text-muted">{it.code}</span></td>
                  <td>{it.score}</td>
                  <td>{it.relative_pp}%p</td>
                  <td>{it.coverage_pct}%</td>
                  <td className="text-xs">{it.labels.map((l) => ov?.labels[l] ?? l).join(", ")}</td>
                </tr>
              ))}
            </Table>
          </>
        )}
        {ov && ov.runs.length > 0 && <p className="mt-2 text-xs text-muted">계산 이력: {ov.runs.slice(0, 10).map((r) => r.trade_date).join(", ")}{ov.runs.length > 10 ? " …" : ""}</p>}
      </Section>

      {flows && (
        <Section title="투자자 매매동향" aside="kis.market_flows · kis.investor_flows">
          <ul className="grid gap-1 text-sm sm:grid-cols-2">
            <li>시장별: {flows.status.market_rows}행 · 최신 {flows.status.market_latest ?? "—"}</li>
            <li>종목별: {flows.status.stock_rows.toLocaleString("ko-KR")}행 · 최신 {flows.status.stock_latest ?? "—"} ({flows.status.stock_count_latest}종목)</li>
          </ul>
          <div className="mt-4 rounded border border-line bg-white p-3 text-sm">
            <p className="font-medium">순매수 대금 단위</p>
            <p className="mt-1 text-xs text-muted">
              제공처 문서에 단위가 명시되어 있지 않아, 종목별 &lsquo;순매수 수량×종가&rsquo;와 원값을 비교해 판정합니다.
              자동 판정: <b>{flows.inference.unit ? flows.unit_labels[flows.inference.unit] : "판정 불가"}</b>
              {flows.inference.median_ratio != null && ` (비율 중앙값 ${flows.inference.median_ratio}, 표본 ${flows.inference.samples}건)`} — {flows.inference.note}
            </p>
            <p className="mt-1 text-xs">현재 적용: <b>{flows.unit.unit ? flows.unit_labels[flows.unit.unit] : "미확인(금액 표시 안 함)"}</b> {flows.unit.source === "admin" ? "· 관리자 확인" : flows.unit.source === "inferred" ? "· 자동 판정" : ""}</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {Object.entries(flows.unit_labels).map(([k, label]) => (
                <Button key={k} variant={flows.unit.source === "admin" && flows.unit.unit === k ? "primary" : "ghost"} onClick={() => run(async () => {
                  await api("/api/admin/flows/unit", { method: "PUT", body: JSON.stringify({ unit: k }) });
                  return `단위를 ${label}(으)로 확정했습니다.`;
                })}>{label}로 확정</Button>
              ))}
              <Button variant="ghost" onClick={() => run(async () => { await api("/api/admin/flows/unit", { method: "PUT", body: JSON.stringify({ unit: null }) }); return "자동 판정으로 되돌렸습니다."; })}>자동 판정 사용</Button>
            </div>
          </div>
        </Section>
      )}
    </div>
  );
}
