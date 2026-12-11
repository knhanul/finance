"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Status } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import type { Provider, TestResult } from "@/lib/types";

const SETUP_HINT: Record<string, string> = {
  kis: "KIS Developers(apiportal.koreainvestment.com)에서 App Key/Secret 발급 → KIS_APP_KEY, KIS_APP_SECRET, KIS_ENVIRONMENT(real|demo)",
  public_data: "data.go.kr에서 금융위원회_주식시세정보, KRX상장종목정보 활용신청 → 일반 인증키(Decoding)를 PUBLIC_DATA_SERVICE_KEY 에 설정",
  dart: "opendart.fss.or.kr 인증키 신청 → DART_API_KEY",
  ecos: "ecos.bok.or.kr/api 인증키 신청 → ECOS_API_KEY",
};

export default function ProvidersPage() {
  const [items, setItems] = useState<Provider[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [testing, setTesting] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, TestResult>>({});

  const load = useCallback(() => {
    api<Provider[]>("/api/admin/providers").then(setItems).catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  async function test(code: string) {
    setTesting(code);
    setError(null);
    try {
      const r = await api<TestResult>(`/api/admin/providers/${code}/test`, { method: "POST" });
      setResults((m) => ({ ...m, [code]: r }));
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setTesting(null);
    }
  }

  async function patch(code: string, body: Partial<Provider>) {
    try {
      await api(`/api/admin/providers/${code}`, { method: "PATCH", body: JSON.stringify(body) });
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <>
      <PageHeader
        title="데이터 제공처"
        desc="인증키는 서버의 .env 파일에서만 설정하며 이 화면에는 앞 4자리만 표시됩니다. 연결 테스트는 실제 API를 호출합니다."
      />
      <ErrorNote error={error} />
      <div className="space-y-8">
        {items.map((p) => {
          const r = results[p.code] ?? p.last_test_result;
          return (
            <article key={p.code} className="border-y border-line bg-white px-5 py-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="text-lg font-semibold">
                    {p.name} <span className="ml-1 text-sm font-normal text-muted">{p.code}</span>
                  </h2>
                  <a href={p.official_docs} target="_blank" rel="noreferrer" className="text-xs text-accent">
                    {p.official_docs}
                  </a>
                </div>
                <div className="flex items-center gap-2">
                  <Status value={p.auth_status} />
                  <label className="flex items-center gap-1 text-sm">
                    <input type="checkbox" checked={p.enabled} onChange={(e) => patch(p.code, { enabled: e.target.checked })} />
                    수집 사용
                  </label>
                  <Button variant="primary" disabled={testing !== null} onClick={() => test(p.code)}>
                    {testing === p.code ? "테스트 중…" : "연결 테스트"}
                  </Button>
                </div>
              </div>

              <div className="mt-4 grid gap-6 text-sm md:grid-cols-2">
                <div>
                  <h3 className="mb-1 text-xs text-muted">인증정보 (.env)</h3>
                  <ul className="space-y-1">
                    {p.credentials.map((c) => (
                      <li key={c.env} className="flex items-center gap-2">
                        <code className="text-xs">{c.env}</code>
                        {c.configured ? <code className="text-xs text-muted">{c.masked}</code> : <Status value="not_configured" />}
                      </li>
                    ))}
                    {p.environment && (
                      <li className="text-xs text-muted">KIS_ENVIRONMENT = {p.environment === "real" ? "실전(real)" : "모의(demo)"}</li>
                    )}
                  </ul>
                  {!p.configured && <p className="mt-2 text-xs leading-5 text-warn">{SETUP_HINT[p.code]}</p>}
                </div>
                <div>
                  <h3 className="mb-1 text-xs text-muted">호출 제한 · 사용량</h3>
                  <p>
                    오늘 {p.usage_today.toLocaleString()}회 {p.errors_today ? `(오류 ${p.errors_today})` : ""}
                  </p>
                  <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                    <span>초당</span>
                    <input
                      className="w-20 rounded border border-line px-2 py-1"
                      defaultValue={p.rate_limit_per_sec ?? ""}
                      placeholder="기본값"
                      onBlur={(e) => e.target.value && patch(p.code, { rate_limit_per_sec: Number(e.target.value) })}
                    />
                    <span>일일 한도</span>
                    <input
                      className="w-24 rounded border border-line px-2 py-1"
                      defaultValue={p.daily_limit ?? ""}
                      placeholder="기본값"
                      onBlur={(e) => e.target.value && patch(p.code, { daily_limit: Number(e.target.value) })}
                    />
                  </div>
                  <p className="mt-2 text-xs text-muted">
                    마지막 성공 {fmtDate(p.last_success_at)} · 마지막 오류 {fmtDate(p.last_error_at)}
                  </p>
                  {p.last_error && <p className="mt-1 line-clamp-2 text-xs text-up">{p.last_error}</p>}
                </div>
              </div>

              {r && (
                <div className={`mt-4 rounded border px-3 py-2 text-sm ${r.ok ? "border-ok/30 bg-ok/5" : "border-up/30 bg-up/5"}`}>
                  <b>{r.ok ? "연결 성공" : "연결 실패"}</b> · {r.message}
                  {r.latency_ms != null && <span className="text-muted"> · {r.latency_ms}ms</span>}
                  {r.checked_endpoint && <div className="text-xs text-muted">{r.checked_endpoint}</div>}
                  {r.sample && <pre className="mt-1 overflow-x-auto text-xs">{JSON.stringify(r.sample)}</pre>}
                  {p.last_test_at && <div className="text-xs text-muted">테스트 시각 {fmtDate(p.last_test_at)}</div>}
                </div>
              )}

              <details className="mt-4 text-sm">
                <summary className="cursor-pointer text-muted">지원 기능 ({p.capabilities.filter((c) => c.implemented).length}/{p.capabilities.length} 구현)</summary>
                <ul className="mt-2 space-y-1">
                  {p.capabilities.map((c) => (
                    <li key={c.key} className="flex flex-wrap items-center gap-2">
                      <Badge tone={c.implemented ? "ok" : "muted"}>{c.implemented ? "구현" : "예정"}</Badge>
                      <span>{c.name}</span>
                      <code className="text-xs text-muted">{c.endpoint}</code>
                      {c.notes && <span className="text-xs text-muted">— {c.notes}</span>}
                    </li>
                  ))}
                </ul>
              </details>
            </article>
          );
        })}
      </div>
    </>
  );
}
