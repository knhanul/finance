"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Status } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";
import type { Credential, Provider, TestResult } from "@/lib/types";

const SETUP_HINT: Record<string, string> = {
  kis: "발급: KIS Developers(apiportal.koreainvestment.com) → App Key / App Secret",
  public_data: "발급: data.go.kr 에서 「금융위원회_주식시세정보」「금융위원회_KRX상장종목정보」 활용신청 → 마이페이지의 일반 인증키(Decoding)",
  dart: "발급: opendart.fss.or.kr → 인증키 신청",
  ecos: "발급: ecos.bok.or.kr/api → 인증키 신청",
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
        desc="인증키는 이 화면에서 입력하거나 서버 .env 에 설정합니다. 입력한 키는 암호화되어 저장되고 다시 표시되지 않습니다(앞 4자리만 표시). 저장 후 「연결 테스트」로 확인하세요."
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
                <CredentialEditor provider={p} onSaved={load} onError={setError} />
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

const SOURCE_LABEL = { env: ".env", db: "화면 입력" } as const;

function CredentialEditor({
  provider,
  onSaved,
  onError,
}: {
  provider: Provider;
  onSaved: () => void;
  onError: (m: string | null) => void;
}) {
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const dirty = Object.values(draft).some((v) => v.trim());

  async function save() {
    const values = Object.fromEntries(Object.entries(draft).filter(([, v]) => v.trim()).map(([k, v]) => [k, v.trim()]));
    setBusy(true);
    onError(null);
    try {
      await api(`/api/admin/providers/${provider.code}/credentials`, { method: "PUT", body: JSON.stringify({ values }) });
      setDraft({});
      onSaved();
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function remove(c: Credential) {
    if (!window.confirm(`${provider.name}의 ${c.label} 저장값을 삭제할까요?`)) return;
    try {
      await api(`/api/admin/providers/${provider.code}/credentials/${c.name}`, { method: "DELETE" });
      onSaved();
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div>
      <h3 className="mb-2 text-xs text-muted">인증정보</h3>
      {!provider.credential_store_ready && (
        <p className="mb-2 text-xs leading-5 text-warn">
          화면 입력을 쓰려면 서버 .env 에 CREDENTIAL_ENCRYPTION_KEY 가 필요합니다
          (<code>python -m app.cli gen-encryption-key</code>). 지금은 .env 로만 설정할 수 있습니다.
        </p>
      )}
      <ul className="space-y-3">
        {provider.credentials.map((c) => (
          <li key={c.name}>
            <div className="flex flex-wrap items-center gap-2 text-sm">
              <span className="font-medium">{c.label}</span>
              <code className="text-xs text-muted">{c.env}</code>
              {c.configured ? (
                <>
                  <code className="text-xs">{c.masked}</code>
                  {c.source && <Badge tone={c.source === "env" ? "info" : "ok"}>{SOURCE_LABEL[c.source]}</Badge>}
                </>
              ) : c.secret ? (
                <Status value="not_configured" />
              ) : (
                <span className="text-xs text-muted">기본값 {c.masked}</span>
              )}
              {c.db_unreadable && <Badge tone="error">저장값 복호화 실패 — 다시 입력</Badge>}
              {c.db_stored && (
                <button className="text-xs text-up hover:underline" onClick={() => remove(c)}>
                  저장값 삭제
                </button>
              )}
            </div>
            {c.source === "env" && c.db_stored && (
              <p className="text-xs text-muted">.env 값이 우선 적용 중입니다(화면 저장값은 사용되지 않음).</p>
            )}
            {provider.credential_store_ready && c.source !== "env" && (
              c.choices ? (
                <select
                  aria-label={`${provider.name} ${c.label}`}
                  className="mt-1 rounded border border-line bg-white px-2 py-1 text-sm"
                  value={draft[c.name] ?? ""}
                  onChange={(e) => setDraft((d) => ({ ...d, [c.name]: e.target.value }))}
                >
                  <option value="">변경 안 함</option>
                  {c.choices.map((v) => (
                    <option key={v} value={v}>{v === "real" ? "실전(real)" : v === "demo" ? "모의(demo)" : v}</option>
                  ))}
                </select>
              ) : (
                <input
                  type="password"
                  aria-label={`${provider.name} ${c.label}`}
                  autoComplete="off"
                  spellCheck={false}
                  className="mt-1 w-full max-w-md rounded border border-line bg-white px-2 py-1 font-mono text-xs"
                  placeholder={c.configured ? "새 값으로 교체하려면 입력" : "키 입력"}
                  value={draft[c.name] ?? ""}
                  onChange={(e) => setDraft((d) => ({ ...d, [c.name]: e.target.value }))}
                />
              )
            )}
            {c.updated_at && (
              <p className="text-xs text-muted">마지막 변경 {fmtDate(c.updated_at)} · {c.updated_by}</p>
            )}
          </li>
        ))}
      </ul>
      {provider.credential_store_ready && (
        <Button variant="primary" className="mt-3" disabled={!dirty || busy} onClick={save}>
          {busy ? "저장 중…" : "암호화 저장"}
        </Button>
      )}
      {!provider.configured && <p className="mt-2 text-xs leading-5 text-warn">{SETUP_HINT[provider.code]}</p>}
    </div>
  );
}
