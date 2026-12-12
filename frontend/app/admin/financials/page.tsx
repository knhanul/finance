"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api } from "@/lib/api";
import { fmtKrw } from "@/lib/public";

type Cov = { listed_with_corp_code: number; latest_rcept_date: string | null; revisions: number; periods: { year: number; reprt_code: string; label: string; companies: number }[] };
type Q = Record<string, number | string | null> & { label: string; rcept_date: string };
type Fin = { fs_label: string; other_fs: string[]; quarters: Q[]; annual: Record<string, number | null>[]; metrics: Record<string, unknown> | null; labels: Record<string, string> };
type Resp = { coverage: Cov; company: { code: string; name: string; financials: Fin | null } | null };

const pct = (v: unknown) => (v == null ? "—" : `${v}%`);

export default function FinancialsAdmin() {
  const [data, setData] = useState<Resp | null>(null);
  const [code, setCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const load = useCallback((c?: string) => {
    setError(null);
    api<Resp>(`/api/admin/financials${c ? `?code=${encodeURIComponent(c)}` : ""}`).then(setData).catch((e) => setError(e.message));
  }, []);
  useEffect(() => load(), [load]);
  const f = data?.company?.financials;
  const m = f?.metrics as Record<string, number | string | boolean | string[] | null> | null | undefined;

  return (
    <div>
      <PageHeader title="재무" desc="OpenDART 정기보고서 주요계정(연결·별도). 손익의 분기 값은 누적값 차이로 계산하며, 지표는 공시일 기준으로 그 시점에 공개된 보고서만 씁니다." />
      <ErrorNote error={error} />
      {data && (
        <Section title="수집 현황" aside={`최근 접수 ${data.coverage.latest_rcept_date ?? "—"} · 저장 ${data.coverage.revisions}건`}>
          <p className="mb-2 text-sm">DART 고유번호가 연결된 상장 기업 {data.coverage.listed_with_corp_code.toLocaleString("ko-KR")}곳</p>
          {data.coverage.periods.length === 0 ? <p className="text-sm text-muted">아직 수집된 재무가 없습니다. 「수집 작업」에서 dart.financials 를 실행하세요(매 평일 21:00 자동).</p> : (
            <Table head={["사업연도", "보고서", "기업 수"]}>
              {data.coverage.periods.slice(0, 12).map((p) => (
                <tr key={`${p.year}-${p.reprt_code}`}><td>{p.year}</td><td>{p.label}</td><td>{p.companies.toLocaleString("ko-KR")}</td></tr>
              ))}
            </Table>
          )}
        </Section>
      )}
      <Section title="기업 조회">
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); load(code); }}>
          <input className="rounded border border-line bg-white px-2 py-1 text-sm" placeholder="종목코드" value={code} onChange={(e) => setCode(e.target.value)} aria-label="종목코드" />
          <Button variant="primary" type="submit">조회</Button>
        </form>
        {data?.company && !f && <p className="mt-3 text-sm text-muted">{data.company.name}: 수집된 재무가 없습니다.</p>}
        {data?.company && f && m && (
          <div className="mt-4 space-y-4">
            <p className="text-sm"><b>{data.company.name}</b> · {f.fs_label} 재무 기준(최근 {String(m.period)}, 공시 {String(m.rcept_date)})
              {f.other_fs.length > 0 && <span className="text-muted"> · 별도 재무도 있음</span>}</p>
            <div className="grid gap-2 text-sm sm:grid-cols-4">
              <div>최근 4분기 매출 <b>{fmtKrw(m.ttm_revenue as number)}</b></div>
              <div>영업이익 <b>{fmtKrw(m.ttm_operating_income as number)}</b> ({pct(m.op_margin)})</div>
              <div>ROE {pct(m.roe)} · 부채비율 {pct(m.debt_ratio)}</div>
              <div>분기 영업이익 전년비 {pct(m.q_operating_income_yoy)} {m.improving ? <Badge tone="ok">실적 개선</Badge> : null}</div>
            </div>
            {(m.signals as string[]).length > 0 && <p className="text-sm text-warn">위험 신호: {(m.signals as string[]).join(", ")}</p>}
            <Table head={["분기", "매출", "영업이익", "순이익", "자본총계", "공시일"]}>
              {[...f.quarters].reverse().map((q) => (
                <tr key={q.label}><td>{q.label}</td><td>{fmtKrw(q.q_revenue as number)}</td><td>{fmtKrw(q.q_operating_income as number)}</td>
                  <td>{fmtKrw(q.q_net_income as number)}</td><td>{fmtKrw(q.total_equity as number)}</td><td className="text-xs">{q.rcept_date}</td></tr>
              ))}
            </Table>
          </div>
        )}
      </Section>
    </div>
  );
}
