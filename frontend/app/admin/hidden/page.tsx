"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api } from "@/lib/api";

type Version = { id: number; version: string; params: Record<string, unknown>; active: boolean; note: string | null; created_at: string | null };
type Item = { code: string; name: string; score: number | null; coverage_pct: number; types: string[]; new_types: string[]; reasons: Record<string, string[]>; metrics: Record<string, number | boolean | null> };
type Resp = {
  results: { trade_date: string; total: number; universe: number | null; counts: Record<string, number>; new: Record<string, number>; items: Item[] } | null;
  versions: Version[]; labels: { types: Record<string, string>; unavailable_types: Record<string, string> }; defaults: Record<string, unknown>; latest_price_date: string | null;
};

export default function HiddenAdmin() {
  const [data, setData] = useState<Resp | null>(null);
  const [type, setType] = useState("steady");
  const [draft, setDraft] = useState("");
  const [note, setNote] = useState("");
  const [date, setDate] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Resp>(`/api/admin/hidden?type=${type}`).then((r) => {
      setData(r);
      setDraft((d) => d || JSON.stringify(r.versions.find((v) => v.active)?.params ?? r.defaults, null, 2));
    }).catch((e) => setError(e.message));
  }, [type]);
  useEffect(load, [load]);

  async function run(fn: () => Promise<string>) {
    setError(null); setNotice(null);
    try { setNotice(await fn()); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  const res = data?.results;
  const active = data?.versions.find((v) => v.active);

  return (
    <div>
      <PageHeader title="숨은 상승주" desc="기간 수익률·추세 안정성·낙폭·거래대금·수급·실적 조건으로 유형별 종목을 찾습니다. 초기 조건은 검증된 전략이 아니며 백테스트로 평가합니다." />
      <ErrorNote error={error} />
      {notice && <p className="my-3 text-sm text-ok">{notice}</p>}

      <Section title="지금 탐색" aside={data?.latest_price_date ? `최신 시세일 ${data.latest_price_date}` : "시세 없음"}>
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <label className="flex flex-col text-xs text-muted">기준일(비우면 최신 시세일)
            <input type="date" className="rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={date} onChange={(e) => setDate(e.target.value)} /></label>
          <Button variant="primary" onClick={() => run(async () => {
            const r = await api<{ trade_date: string; version: string; universe: number; counts: Record<string, number>; new: Record<string, number>; ai?: { created: boolean; reason?: string; ai_job_id?: number } }>(
              "/api/admin/hidden/compute", { method: "POST", body: JSON.stringify({ trade_date: date || null }) });
            const c = Object.entries(r.counts).map(([k, n]) => `${data?.labels.types[k] ?? k} ${n}${r.new[k] ? `(신규 ${r.new[k]})` : ""}`).join(", ");
            return `${r.trade_date} 탐색 완료(${r.version}): ${r.universe}종목 중 ${c || "해당 없음"}${r.ai ? (r.ai.created ? ` · AI 해설 작업 #${r.ai.ai_job_id}` : ` · AI 작업 미생성: ${r.ai.reason}`) : ""}`;
          })}>탐색</Button>
          <span className="text-xs text-muted">신규 발견 판단에는 직전 탐색이 필요합니다. 과거 기간은 「수집 작업」에서 analysis.hidden 에 {`{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}`} 로 일괄 실행하세요(백테스트의 발견 목록이 됩니다).</span>
        </div>
      </Section>

      <Section title="결과" aside={res ? `${res.trade_date} · ${res.universe ?? "—"}종목 대상` : undefined}>
        <div className="mb-3 flex flex-wrap gap-2">
          {data && Object.entries(data.labels.types).map(([k, label]) => (
            <Button key={k} variant={k === type ? "primary" : "default"} onClick={() => setType(k)}>{label} {res?.counts[k] ?? 0}{res?.new[k] ? ` (신규 ${res.new[k]})` : ""}</Button>
          ))}
        </div>
        {data && Object.values(data.labels.unavailable_types).map((t) => <p key={t} className="mb-2 text-xs text-muted">미지원: {t}</p>)}
        {!res ? <p className="text-sm text-muted">탐색 결과가 없습니다.</p> : res.items.length === 0 ? <p className="text-sm text-muted">조건에 맞는 종목이 없습니다.</p> : (
          <Table head={["종목", "종합 점수", "확보", "발견 사유"]}>
            {res.items.map((it) => (
              <tr key={it.code}>
                <td className="whitespace-nowrap"><Link href={`/stocks/${it.code}`} className="underline" target="_blank">{it.name}</Link> <span className="text-xs text-muted">{it.code}</span>
                  {it.new_types.includes(type) && <> <Badge tone="ok">신규</Badge></>}</td>
                <td>{it.score ?? "—"}</td>
                <td>{it.coverage_pct}%</td>
                <td className="text-xs">{(it.reasons[type] ?? []).join(" · ")}</td>
              </tr>
            ))}
          </Table>
        )}
      </Section>

      {active && (
        <Section title="조건·가중치" aside={<>현재 활성 <b>{active.version}</b></>}>
          <p className="mb-2 text-xs text-muted">유형별 조건은 {"{지표: {\"min\"|\"max\"|\"eq\", \"allow_null\"}}"} 형식입니다. 지표가 없는 종목은 조건 불충족으로 봅니다. 저장하면 새 버전이 되고 과거 결과는 당시 조건으로 남습니다.</p>
          <textarea className="h-80 w-full rounded border border-line bg-white p-2 font-mono text-xs" value={draft} onChange={(e) => setDraft(e.target.value)} aria-label="조건 JSON" />
          <div className="mt-2 flex flex-wrap items-center gap-2">
            <input className="min-w-[16rem] flex-1 rounded border border-line bg-white px-2 py-1 text-sm" placeholder="변경 사유(기록됨)" value={note} onChange={(e) => setNote(e.target.value)} />
            <Button variant="primary" onClick={() => run(async () => {
              let params: unknown;
              try { params = JSON.parse(draft); } catch { throw new Error("JSON 형식이 올바르지 않습니다"); }
              const v = await api<{ version: string }>("/api/admin/hidden/versions", { method: "POST", body: JSON.stringify({ params, note: note || null, activate: true }) });
              setNote("");
              return `${v.version} 저장·활성화. 다음 탐색부터 적용됩니다.`;
            })}>새 버전으로 저장·활성화</Button>
            <Button variant="ghost" onClick={() => setDraft(JSON.stringify(active.params, null, 2))}>되돌리기</Button>
            <Button variant="ghost" onClick={() => data && setDraft(JSON.stringify(data.defaults, null, 2))}>초기값</Button>
          </div>
          <p className="mt-2 text-xs text-muted">버전: {data?.versions.map((v) => `${v.version}${v.active ? "(활성)" : ""}${v.note ? ` ${v.note}` : ""}`).join(" · ")}</p>
        </Section>
      )}
    </div>
  );
}
