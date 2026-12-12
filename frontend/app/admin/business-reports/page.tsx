"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Coverage = {
  universe: number; companies_with_report: number; by_status: Record<string, number>; total_reports: number;
  section_counts: Record<string, number>; section_labels: Record<string, string>; parser_version: string;
  outdated: number; last_fetched_at: string | null;
};
type Item = {
  id: number; company: string; code: string | null; market: string | null; report_name: string; period_end: string | null;
  rcept_no: string; rcept_date: string; status: string; sections_found: string[]; error: string | null; parser_version: string | null;
};
type ListResp = { coverage: Coverage; total: number; items: Item[] };
type Detail = {
  id: number; company: string; code: string | null; corp_code: string; induty_code: string | null; report_name: string;
  rcept_no: string; rcept_date: string; status: string; parser_version: string | null; error: string | null;
  source_url: string; meta: { main_file?: string; encoding?: string; files?: string[] };
  sections: { key: string; label: string; titles: string[]; text: string; char_count: number; truncated: boolean }[];
  missing: { key: string; label: string }[];
};

const STATUS: Record<string, { tone: "ok" | "warn" | "error" | "muted"; label: string }> = {
  parsed: { tone: "ok", label: "추출 완료" },
  partial: { tone: "warn", label: "일부 추출" },
  failed: { tone: "error", label: "추출 실패" },
  fetched: { tone: "muted", label: "원본만" },
};
const PAGE = 50;

function StatusBadge({ s }: { s: string }) {
  const v = STATUS[s] ?? { tone: "muted" as const, label: s };
  return <Badge tone={v.tone}>{v.label}</Badge>;
}

export default function BusinessReportsAdmin() {
  const [data, setData] = useState<ListResp | null>(null);
  const [q, setQ] = useState("");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [offset, setOffset] = useState(0);
  const [detail, setDetail] = useState<Detail | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    const p = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
    if (query) p.set("q", query);
    if (status) p.set("status", status);
    api<ListResp>(`/api/admin/business-reports?${p}`).then(setData).catch((e) => setError(e.message));
  }, [query, status, offset]);
  useEffect(load, [load]);

  function show(id: number) {
    setError(null);
    api<Detail>(`/api/admin/business-reports/${id}`)
      .then((d) => { setDetail(d); setOpen(d.sections.find((s) => s.key === "overview")?.key ?? d.sections[0]?.key ?? null); })
      .catch((e) => setError(e.message));
  }

  async function enqueue(job_type: string, params: object, msg: string) {
    setError(null);
    setNotice(null);
    try {
      const r = await api<{ created: boolean }>("/api/admin/jobs", { method: "POST", body: JSON.stringify({ job_type, params }) });
      setNotice(r.created ? msg : "동일한 작업이 이미 대기 중입니다");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const cov = data?.coverage;
  const sec = detail?.sections.find((s) => s.key === open);

  return (
    <>
      <PageHeader
        title="사업보고서"
        desc="OpenDART 사업보고서 원본을 받아 사업의 개요·주요 제품·매출·원재료·계약·연구개발·위험·계열회사·출자 항목을 제목 규칙으로 추출합니다. AI 요약이 아닌 원문 발췌이며, 테마 분류의 입력으로 쓰입니다."
      />
      <ErrorNote error={error} />
      {notice && <p className="my-4 rounded border border-ok/30 bg-ok/5 px-3 py-2 text-sm text-ok">{notice}</p>}

      <Section title="수집 현황" aside={cov ? `파서 ${cov.parser_version} · 마지막 수집 ${fmtDate(cov.last_fetched_at)}` : undefined}>
        {cov && (
          <div className="grid gap-4 sm:grid-cols-4">
            <Stat label="대상 기업(상장 보통주·DART 연결)" value={cov.universe.toLocaleString()} />
            <Stat label="보고서 보유 기업" value={cov.companies_with_report.toLocaleString()}
              sub={cov.universe ? `${Math.round((cov.companies_with_report / cov.universe) * 100)}%` : undefined} />
            <Stat label="추출 완료 / 일부 / 실패" value={`${cov.by_status.parsed ?? 0} / ${cov.by_status.partial ?? 0} / ${cov.by_status.failed ?? 0}`} sub="기업별 최신 보고서 기준" />
            <Stat label="이전 파서로 추출" value={cov.outdated.toLocaleString()} sub="다시 추출로 갱신" />
          </div>
        )}
        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="primary" onClick={() => enqueue("dart.business_reports", { limit: 100 }, "100개 기업 수집 작업을 등록했습니다(최근 보고서가 있는 기업은 건너뜀).")}>
            100개 기업 수집
          </Button>
          <Button onClick={() => enqueue("dart.business_reports", {}, "전체 대상 수집 작업을 등록했습니다. 기업당 3회 호출합니다.")}>전체 수집</Button>
          <Button onClick={() => enqueue("dart.business_reports_reparse", {}, "보관 원본으로 다시 추출하는 작업을 등록했습니다(API 호출 없음).")}>다시 추출</Button>
        </div>
        <p className="mt-2 text-xs text-muted">작업은 Worker 가 실행 중이어야 처리됩니다. 일 호출 한도에 닿으면 멈추고, 다음 실행에서 남은 기업부터 이어집니다.</p>
        {cov && Object.keys(cov.section_counts).length > 0 && (
          <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
            {Object.entries(cov.section_labels).map(([k, label]) => (
              <span key={k} className="whitespace-nowrap">{label} <b className="text-ink tabular-nums">{cov.section_counts[k] ?? 0}</b></span>
            ))}
          </div>
        )}
      </Section>

      <Section title="보고서" aside={data ? `${data.total.toLocaleString()}건` : undefined}>
        <form className="mb-3 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); setOffset(0); setQuery(q.trim()); }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="기업명 또는 종목코드" className="w-56 rounded border border-line px-2 py-1 text-sm" />
          <select value={status} onChange={(e) => { setOffset(0); setStatus(e.target.value); }} className="rounded border border-line px-2 py-1 text-sm" aria-label="상태">
            <option value="">전체 상태</option>
            {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.label}</option>)}
          </select>
          <Button type="submit">검색</Button>
        </form>
        {data && data.items.length === 0 ? (
          <p className="text-sm text-muted">수집된 사업보고서가 없습니다. 「dart.corp_code_sync」로 기업을 연결한 뒤 수집하세요.</p>
        ) : (
          <Table head={["기업", "보고서", "접수일", "상태", "추출 항목", ""]}>
            {data?.items.map((r) => (
              <tr key={r.id} className={`border-b border-line/60 ${detail?.id === r.id ? "bg-accent/5" : ""}`}>
                <td className="whitespace-nowrap py-2 pr-3">{r.company} <span className="text-xs text-muted tabular-nums">{r.code}</span></td>
                <td className="pr-3">{r.report_name}</td>
                <td className="whitespace-nowrap pr-3 tabular-nums">{r.rcept_date}</td>
                <td className="whitespace-nowrap pr-3"><StatusBadge s={r.status} /></td>
                <td className="pr-3 tabular-nums">{r.sections_found.length}{r.error && <span className="ml-2 text-xs text-up">{r.error}</span>}</td>
                <td><Button variant="ghost" onClick={() => show(r.id)}>보기</Button></td>
              </tr>
            ))}
          </Table>
        )}
        {data && data.total > PAGE && (
          <div className="mt-3 flex items-center gap-2 text-sm">
            <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>이전</Button>
            <span className="tabular-nums text-muted">{offset + 1}–{Math.min(offset + PAGE, data.total)} / {data.total}</span>
            <Button disabled={offset + PAGE >= data.total} onClick={() => setOffset(offset + PAGE)}>다음</Button>
          </div>
        )}
      </Section>

      {detail && (
        <Section title={`${detail.company} · ${detail.report_name}`} aside={<a href={detail.source_url} target="_blank" rel="noreferrer" className="text-sm text-accent underline">DART 원문 열기</a>}>
          <p className="mb-3 text-xs text-muted">
            접수 {detail.rcept_date} · 접수번호 {detail.rcept_no} · 업종코드 {detail.induty_code ?? "—"} · 파서 {detail.parser_version ?? "—"}
            {detail.meta.encoding && ` · ${detail.meta.encoding}`}
          </p>
          {detail.error && <ErrorNote error={detail.error} />}
          <div className="flex flex-wrap gap-1.5" role="tablist">
            {detail.sections.map((s) => (
              <button key={s.key} role="tab" aria-selected={open === s.key} onClick={() => setOpen(s.key)}
                className={`rounded border px-2 py-1 text-xs ${open === s.key ? "border-ink bg-ink text-white" : "border-line bg-white hover:border-ink"}`}>
                {s.label} <span className="tabular-nums opacity-70">{s.char_count.toLocaleString()}자</span>
              </button>
            ))}
            {detail.missing.map((m) => (
              <span key={m.key} className="rounded border border-dashed border-line px-2 py-1 text-xs text-muted" title="원문에서 해당 제목을 찾지 못함">{m.label} 없음</span>
            ))}
          </div>
          {sec && (
            <div className="mt-3 rounded border border-line bg-white p-4">
              <p className="mb-2 text-xs text-muted">원문 제목: {sec.titles.join(" · ")}{sec.truncated && " · 길이 제한으로 일부만 저장"}</p>
              <pre className="max-h-[32rem] overflow-auto whitespace-pre-wrap break-words font-sans text-sm leading-relaxed">{sec.text}</pre>
            </div>
          )}
        </Section>
      )}
    </>
  );
}

function Stat({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="border-l-2 border-line pl-3">
      <p className="text-xs text-muted">{label}</p>
      <p className="mt-1 text-xl font-semibold tabular-nums">{value}</p>
      {sub && <p className="text-xs text-muted">{sub}</p>}
    </div>
  );
}
