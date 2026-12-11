"use client";

import { useCallback, useEffect, useState } from "react";
import { ErrorNote, PageHeader, Status, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type License = {
  id: number;
  provider_code: string;
  dataset: string;
  description: string | null;
  terms_url: string | null;
  notes: string | null;
  verified_at: string | null;
  verified_by: string | null;
} & Record<(typeof FIELDS)[number][0], string>;

const FIELDS = [
  ["personal_use", "개인 이용"],
  ["long_term_storage", "장기 저장"],
  ["processing", "가공"],
  ["ai_transfer", "외부 AI 전달"],
  ["third_party", "제3자 제공"],
  ["public_web", "공개 웹 게시"],
  ["commercial", "상업적 이용"],
  ["redistribution", "재배포"],
] as const;
const VALUES = ["unverified", "allowed", "conditional", "denied"];

export default function LicensesPage() {
  const [rows, setRows] = useState<License[]>([]);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api<License[]>("/api/admin/licenses").then(setRows).catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  async function update(id: number, body: Record<string, string>) {
    try {
      await api(`/api/admin/licenses/${id}`, { method: "PATCH", body: JSON.stringify(body) });
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <>
      <PageHeader
        title="데이터 이용 권한"
        desc="각 제공처 이용약관을 직접 확인한 뒤 기록합니다. '미확인'·'불가' 데이터는 외부 공개와 외부 AI 전달이 기본적으로 차단됩니다."
      />
      <ErrorNote error={error} />
      <Table head={["데이터셋", ...FIELDS.map((f) => f[1]), "확인"]}>
        {rows.map((r) => (
          <tr key={r.id} className="align-top">
            <td>
              <div className="font-medium">{r.description}</div>
              <div className="text-xs text-muted">{r.provider_code} · {r.dataset}</div>
              {r.terms_url && <a className="text-xs text-accent" href={r.terms_url} target="_blank" rel="noreferrer">약관 확인</a>}
            </td>
            {FIELDS.map(([k]) => (
              <td key={k}>
                <select
                  aria-label={k}
                  className="rounded border border-line bg-white px-1 py-0.5 text-xs"
                  value={r[k]}
                  onChange={(e) => update(r.id, { [k]: e.target.value })}
                >
                  {VALUES.map((v) => <option key={v} value={v}>{v}</option>)}
                </select>
                <div className="mt-1"><Status value={r[k]} /></div>
              </td>
            ))}
            <td className="whitespace-nowrap text-xs text-muted">{fmtDate(r.verified_at)}<div>{r.verified_by}</div></td>
          </tr>
        ))}
      </Table>
    </>
  );
}
