"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api } from "@/lib/api";

type Ev = { source_type: string; excerpt: string; rcept_no?: string; report_name?: string; section_key?: string; report_id?: number };
type Side = { company_id: number; name: string | null; code: string | null };
type Rel = { id: number; from: Side; to: Side; relation_type: string; label: string; status: string; origin: string; evidence: Ev[]; note: string | null; created_at: string | null; reviewed_by: string | null };
type Resp = { items: Rel[]; counts: Record<string, number>; types: Record<string, string> };

const STATUS: Record<string, { label: string; tone: "warn" | "ok" | "muted" | "error" }> = {
  suggested: { label: "검토 대기", tone: "warn" }, active: { label: "승인", tone: "ok" },
  rejected: { label: "거절", tone: "muted" }, removed: { label: "삭제", tone: "error" },
};
const SECTION: Record<string, string> = { affiliates: "계열회사", investments: "타법인 출자" };
const input = "rounded border border-line px-2 py-1 text-sm";

function side(s: Side) {
  return s.code ? <Link href={`/stocks/${s.code}`} className="hover:underline">{s.name} <span className="text-xs text-muted">{s.code}</span></Link>
    : <span>{s.name} <span className="text-xs text-muted">비상장</span></span>;
}

export default function RelationsAdmin() {
  const [status, setStatus] = useState("suggested");
  const [code, setCode] = useState("");
  const [data, setData] = useState<Resp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [form, setForm] = useState({ from_code: "", to_code: "", relation_type: "supplier", note: "", excerpt: "", report_id: "", section_key: "" });

  const load = useCallback(() => {
    const q = new URLSearchParams({ status });
    if (code.trim()) q.set("code", code.trim());
    api<Resp>(`/api/admin/relations?${q}`).then(setData).catch((e) => setError(e.message));
  }, [status, code]);
  useEffect(load, [load]);

  async function run(fn: () => Promise<unknown>, msg: (r: unknown) => string) {
    setError(null); setNotice(null);
    try { const r = await fn(); setNotice(msg(r)); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  const post = (path: string, body: unknown = {}) => api(path, { method: "POST", body: JSON.stringify(body) });
  const act = (id: number, action: string) => run(() => post(`/api/admin/relations/${id}`, { action }), () => `#${id} 처리했습니다`);

  return (
    <>
      <PageHeader title="기업 관계" desc="사업보고서 「계열회사」·「타법인 출자」 항목에서 다른 상장 기업 이름이 나온 문장을 근거로 관계를 제안합니다. 승인한 관계만 기업 화면과 지식 그래프에 공개됩니다. 승인할 때 근거 문장을 원문에서 다시 확인합니다."
        actions={<Button onClick={() => run(() => post("/api/admin/relations-suggest"), (r) => { const x = r as { reports: number; sections: number; suggested: number }; return `보고서 ${x.reports}개 · 항목 ${x.sections}개 검사 · 새 제안 ${x.suggested}건`; })}>지금 제안 만들기</Button>} />
      <ErrorNote error={error} />
      {notice && <p className="my-4 rounded border border-ok/30 bg-ok/5 px-3 py-2 text-sm text-ok">{notice}</p>}

      <div className="mb-4 flex flex-wrap items-center gap-2 text-sm">
        {Object.entries(STATUS).map(([k, v]) => (
          <button key={k} onClick={() => setStatus(k)} aria-pressed={status === k}
            className={`rounded border px-3 py-1 ${status === k ? "border-ink bg-ink text-white" : "border-line bg-white hover:border-ink"}`}>
            {v.label} {data?.counts[k] ?? 0}
          </button>
        ))}
        <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="종목코드로 거르기" className={`${input} w-36`} aria-label="종목코드로 거르기" />
      </div>

      <Section title={`${STATUS[status]?.label ?? status} 관계`}>
        <Table head={["관계", "기업", "", "상대 기업", "근거", "상태", ""]}>
          {(data?.items ?? []).map((r) => (
            <tr key={r.id} className="align-top">
              <td className="whitespace-nowrap">{r.label}<div className="text-xs text-muted">{r.origin === "rule" ? "규칙 제안" : "관리자 추가"}</div></td>
              <td className="whitespace-nowrap">{side(r.from)}</td>
              <td className="text-muted">→</td>
              <td className="whitespace-nowrap">{side(r.to)}</td>
              <td className="max-w-md text-xs leading-5">
                {r.evidence.map((ev, i) => (
                  <div key={i}>
                    {ev.source_type === "business_report" ? (
                      <><span className="text-muted">{ev.report_name} · {SECTION[ev.section_key ?? ""] ?? ev.section_key}{ev.report_id ? ` · 보고서 ID ${ev.report_id}` : ""}</span><br />“{ev.excerpt}”</>
                    ) : <>관리자 메모: {ev.excerpt}</>}
                  </div>
                ))}
              </td>
              <td><Badge tone={STATUS[r.status]?.tone}>{STATUS[r.status]?.label ?? r.status}</Badge></td>
              <td className="whitespace-nowrap">
                {r.status === "suggested" && <><Button variant="primary" onClick={() => act(r.id, "approve")}>승인</Button> <Button onClick={() => act(r.id, "reject")}>거절</Button></>}
                {r.status === "active" && <Button onClick={() => act(r.id, "remove")}>삭제</Button>}
                {(r.status === "rejected" || r.status === "removed") && <Button onClick={() => act(r.id, "restore")}>승인으로 되돌리기</Button>}
              </td>
            </tr>
          ))}
          {data && data.items.length === 0 && <tr><td colSpan={7} className="text-muted">없습니다.</td></tr>}
        </Table>
      </Section>

      <Section title="직접 추가">
        <p className="mb-3 max-w-3xl text-sm text-muted">공급사·고객사·경쟁사처럼 규칙으로 찾지 못하는 관계는 직접 추가합니다. 사업보고서 문장을 근거로 하면 원문과 대조하고(보고서 ID·항목 필요), 그 밖에는 확인한 출처를 메모로 남겨야 합니다. 추가한 관계는 바로 공개됩니다.</p>
        <form className="grid max-w-3xl gap-2 sm:grid-cols-2" onSubmit={(e) => {
          e.preventDefault();
          const body = { from_code: form.from_code.trim(), to_code: form.to_code.trim(), relation_type: form.relation_type,
            note: form.note.trim() || null, excerpt: form.excerpt.trim() || null,
            report_id: form.report_id ? Number(form.report_id) : null, section_key: form.section_key.trim() || null };
          run(() => post("/api/admin/relations", body), () => "관계를 추가했습니다");
        }}>
          <input className={input} placeholder="기업 종목코드" value={form.from_code} onChange={(e) => setForm({ ...form, from_code: e.target.value })} required />
          <input className={input} placeholder="상대 기업 종목코드" value={form.to_code} onChange={(e) => setForm({ ...form, to_code: e.target.value })} required />
          <select className={input} value={form.relation_type} onChange={(e) => setForm({ ...form, relation_type: e.target.value })} aria-label="관계 종류">
            {Object.entries(data?.types ?? {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <input className={input} placeholder="관리자 메모(확인한 출처)" value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} />
          <textarea className={`${input} sm:col-span-2`} rows={2} placeholder="사업보고서 근거 문장(원문 그대로, 선택)" value={form.excerpt} onChange={(e) => setForm({ ...form, excerpt: e.target.value })} />
          <input className={input} placeholder="보고서 ID(근거 문장이 있을 때)" value={form.report_id} onChange={(e) => setForm({ ...form, report_id: e.target.value })} inputMode="numeric" />
          <input className={input} placeholder="항목 키(예: affiliates, business)" value={form.section_key} onChange={(e) => setForm({ ...form, section_key: e.target.value })} />
          <div className="sm:col-span-2"><Button variant="primary" type="submit">추가</Button></div>
        </form>
      </Section>
    </>
  );
}
