"use client";

import { useCallback, useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api } from "@/lib/api";

type Stat = { n: number; avg?: number; median?: number; avg_excess?: number | null; hit_rate?: number | null; win_rate?: number; worst?: number; best?: number; ended_early?: number; pending?: number; first_half?: Stat; second_half?: Stat };
type Brief = { id: number; kind: string; kind_label: string; params: Record<string, unknown> & { start: string; end: string; horizons: number[]; type?: string }; summary: { signals: number; evaluated: number; signal_dates: number; backfilled_dates: number; horizons: Record<string, Stat> }; versions: string[]; notes: string[]; created_at: string | null };
type Detail = Brief & { horizon: number; items: { date: string; code: string; name: string; label: string; h: Record<string, { ret: number; excess: number | null; days: number; ended_early?: boolean }> }[]; series: { date: string; avg_excess: number; n: number }[] };
type ListResp = { items: Brief[]; kinds: Record<string, string>; hidden_types: Record<string, string> };

const f = (v: number | null | undefined, u = "%") => (v == null ? "—" : `${v > 0 ? "+" : ""}${v}${u}`);
const sel = "rounded border border-line bg-white px-2 py-1 text-sm";

export default function BacktestsAdmin() {
  const [list, setList] = useState<ListResp | null>(null);
  const [form, setForm] = useState({ kind: "hidden", type: "steady", start: "", end: "", top_n: "", new_only: false });
  const [detail, setDetail] = useState<Detail | null>(null);
  const [order, setOrder] = useState<"worst" | "best">("worst");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => { api<ListResp>("/api/admin/backtests").then(setList).catch((e) => setError(e.message)); }, []);
  useEffect(load, [load]);
  const open = useCallback((id: number, h?: number, o = order) => {
    api<Detail>(`/api/admin/backtests/${id}?order=${o}${h ? `&horizon=${h}` : ""}`).then(setDetail).catch((e) => setError(e.message));
  }, [order]);

  async function runIt() {
    setError(null); setBusy(true);
    try {
      const body: Record<string, unknown> = { kind: form.kind, start: form.start, end: form.end || form.start };
      if (form.kind === "hidden") { body.type = form.type; body.new_only = form.new_only; }
      if (form.top_n) body.top_n = Number(form.top_n);
      const r = await api<Brief>("/api/admin/backtests", { method: "POST", body: JSON.stringify(body) });
      load(); open(r.id);
    } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  return (
    <div>
      <PageHeader title="백테스트" desc="발견 당시 저장된 목록(숨은 상승주·주도주 상위·테마 온도 상위의 당시 구성 종목)의 이후 5·20·60·120거래일 성과. 시세가 끊긴 종목도 포함하고 실패 사례를 함께 기록합니다." />
      <ErrorNote error={error} />
      <Section title="실행">
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <select className={sel} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value })} aria-label="대상">
            {list && Object.entries(list.kinds).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          {form.kind === "hidden" ? (
            <>
              <select className={sel} value={form.type} onChange={(e) => setForm({ ...form, type: e.target.value })} aria-label="유형">
                {list && Object.entries(list.hidden_types).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
              </select>
              <label className="flex items-center gap-1"><input type="checkbox" checked={form.new_only} onChange={(e) => setForm({ ...form, new_only: e.target.checked })} />신규 발견만</label>
            </>
          ) : (
            <input className={`${sel} w-24`} placeholder={form.kind === "leaders" ? "상위 20" : "상위 5"} value={form.top_n} onChange={(e) => setForm({ ...form, top_n: e.target.value })} aria-label="상위 N" />
          )}
          <label className="flex flex-col text-xs text-muted">시작<input type="date" className={sel} value={form.start} onChange={(e) => setForm({ ...form, start: e.target.value })} /></label>
          <label className="flex flex-col text-xs text-muted">끝<input type="date" className={sel} value={form.end} onChange={(e) => setForm({ ...form, end: e.target.value })} /></label>
          <Button variant="primary" disabled={busy || !form.start} onClick={runIt}>{busy ? "계산 중…" : "실행"}</Button>
        </div>
        <p className="mt-2 text-xs text-muted">해당 기간의 탐색·계산 결과가 저장돼 있어야 합니다(없으면 신호 0건). 긴 기간은 「수집 작업」의 analysis.backtest 로 실행하세요.</p>
      </Section>

      <Section title="결과 목록">
        {!list || list.items.length === 0 ? <p className="text-sm text-muted">백테스트 결과가 없습니다.</p> : (
          <Table head={["#", "대상", "기간", "신호", "20일 평균", "20일 시장 대비", "20일 시장 초과 비율", ""]}>
            {list.items.map((b) => {
              const h = b.summary.horizons["20"] ?? Object.values(b.summary.horizons)[0];
              return (
                <tr key={b.id}>
                  <td>{b.id}</td>
                  <td>{b.kind_label}{b.params.type ? ` · ${list.hidden_types[b.params.type]}` : ""}{b.params.top_n ? ` · 상위 ${String(b.params.top_n)}` : ""}</td>
                  <td className="whitespace-nowrap text-xs">{b.params.start} ~ {b.params.end}</td>
                  <td>{b.summary.evaluated}/{b.summary.signals}</td>
                  <td>{f(h?.avg)}</td><td>{f(h?.avg_excess, "%p")}</td><td>{h?.hit_rate == null ? "—" : `${h.hit_rate}%`}</td>
                  <td><Button variant="ghost" onClick={() => open(b.id)}>보기</Button></td>
                </tr>
              );
            })}
          </Table>
        )}
      </Section>

      {detail && (
        <Section title={`#${detail.id} ${detail.kind_label}`} aside={`버전 ${detail.versions.join(", ") || "—"}`}>
          <Table head={["기간", "평가", "대기", "평균", "중앙값", "시장 대비", "시장 초과 비율", "최악", "시세 끊김", "앞 절반 / 뒤 절반 시장 대비"]}>
            {Object.entries(detail.summary.horizons).map(([h, s]) => (
              <tr key={h}>
                <td><button className="underline" onClick={() => open(detail.id, Number(h))}>{h}일</button></td>
                <td>{s.n}</td><td>{s.pending}</td><td>{f(s.avg)}</td><td>{f(s.median)}</td><td>{f(s.avg_excess, "%p")}</td>
                <td>{s.hit_rate == null ? "—" : `${s.hit_rate}%`}</td><td>{f(s.worst)}</td><td>{s.ended_early ?? 0}</td>
                <td className="text-xs">{f(s.first_half?.avg_excess, "%p")} ({s.first_half?.n ?? 0}) / {f(s.second_half?.avg_excess, "%p")} ({s.second_half?.n ?? 0})</td>
              </tr>
            ))}
          </Table>
          <ul className="mt-3 list-disc pl-5 text-xs text-muted">{detail.notes.map((n) => <li key={n}>{n}</li>)}</ul>
          <div className="mt-4 flex items-center gap-2 text-sm">
            <b>{detail.horizon}일 사례</b>
            {(["worst", "best"] as const).map((o) => <Button key={o} variant={order === o ? "primary" : "default"} onClick={() => { setOrder(o); open(detail.id, detail.horizon, o); }}>{o === "worst" ? "실패 사례부터" : "성공 사례부터"}</Button>)}
          </div>
          <Table head={["신호일", "종목", "신호", "수익률", "시장 대비", "경과"]}>
            {detail.items.map((i, k) => {
              const v = i.h[String(detail.horizon)];
              return (
                <tr key={k}><td className="text-xs">{i.date}</td><td>{i.name} <span className="text-xs text-muted">{i.code}</span></td><td className="text-xs">{i.label}</td>
                  <td>{f(v.ret)}</td><td>{f(v.excess, "%p")}</td><td className="text-xs">{v.days}일{v.ended_early ? " · 시세 끊김" : ""}</td></tr>
              );
            })}
          </Table>
        </Section>
      )}
    </div>
  );
}
