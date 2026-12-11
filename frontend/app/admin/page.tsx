"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ErrorNote, PageHeader, Section, Status, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import type { Provider } from "@/lib/types";

type Summary = {
  by_market: { market: string | null; status: string; count: number }[];
  dart_linked: number;
  prices: { provider: string; from: string; to: string; rows: number }[];
};

export default function Overview() {
  const [providers, setProviders] = useState<Provider[] | null>(null);
  const [jobs, setJobs] = useState<Record<string, number>>({});
  const [summary, setSummary] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    Promise.all([
      api<Provider[]>("/api/admin/providers"),
      api<{ counts: Record<string, number> }>("/api/admin/jobs?limit=1"),
      api<Summary>("/api/admin/stocks/summary"),
    ])
      .then(([p, j, s]) => {
        setProviders(p);
        setJobs(j.counts);
        setSummary(s);
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, []);

  const listed = summary?.by_market.filter((m) => m.status === "listed").reduce((a, m) => a + m.count, 0) ?? 0;

  return (
    <>
      <PageHeader
        title="운영 개요"
        desc="데이터 제공처 연결 상태, 수집 작업, 종목 마스터 구축 현황을 한눈에 확인합니다."
      />
      <ErrorNote error={error} />

      <Section title="데이터 제공처" aside={<Link className="text-sm text-accent" href="/admin/providers">자세히 →</Link>}>
        <Table head={["제공처", "인증키", "연결 상태", "오늘 호출", "마지막 성공", "마지막 오류"]}>
          {providers?.map((p) => (
            <tr key={p.code}>
              <td className="font-medium">{p.name}</td>
              <td>{p.configured ? <Status value="ok" /> : <Status value="not_configured" />}</td>
              <td><Status value={p.auth_status} /></td>
              <td className="tabular-nums">{p.usage_today.toLocaleString()}{p.errors_today ? ` (오류 ${p.errors_today})` : ""}</td>
              <td>{fmtDate(p.last_success_at)}</td>
              <td className="max-w-xs truncate text-muted" title={p.last_error ?? ""}>{fmtDate(p.last_error_at)}</td>
            </tr>
          ))}
        </Table>
      </Section>

      <div className="grid gap-10 lg:grid-cols-2">
        <Section title="수집 작업" aside={<Link className="text-sm text-accent" href="/admin/jobs">관리 →</Link>}>
          <dl className="grid grid-cols-5 border-y border-line bg-white text-center">
            {["queued", "running", "succeeded", "failed", "cancelled"].map((k) => (
              <div key={k} className="py-4">
                <dt className="text-xs text-muted"><Status value={k} /></dt>
                <dd className="mt-1 text-xl tabular-nums">{(jobs[k] ?? 0).toLocaleString()}</dd>
              </div>
            ))}
          </dl>
        </Section>

        <Section title="종목 마스터" aside={<Link className="text-sm text-accent" href="/admin/stocks">조회 →</Link>}>
          <div className="border-y border-line bg-white px-4 py-4 text-sm leading-7">
            {summary && listed === 0 ? (
              <p className="text-muted">
                아직 수집된 종목이 없습니다. 인증키 설정 후 &lsquo;KRX 상장종목정보&rsquo; 작업을 실행하세요.
              </p>
            ) : (
              <>
                <p>
                  상장 종목 <b className="tabular-nums">{listed.toLocaleString()}</b>개 · DART 기업코드 연결{" "}
                  <b className="tabular-nums">{summary?.dart_linked.toLocaleString() ?? "—"}</b>개
                </p>
                {summary?.by_market.map((m) => (
                  <p key={`${m.market}-${m.status}`} className="text-muted">
                    {m.market ?? "시장 미상"} · {m.status} · {m.count.toLocaleString()}
                  </p>
                ))}
                {summary?.prices.map((p) => (
                  <p key={p.provider} className="text-muted">
                    시세({p.provider}) {p.from} ~ {p.to} · {p.rows.toLocaleString()}행
                  </p>
                ))}
              </>
            )}
          </div>
        </Section>
      </div>
    </>
  );
}
