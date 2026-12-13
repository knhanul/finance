"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Badge, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api } from "@/lib/api";

type Miss = { dataset: string; scope: string };
type Feature = {
  key: string; label: string; area: string; scopes: string[]; routes: string[]; required: string[]; if_used: string[]; optional: string[];
  note: string; status: "open" | "partial" | "blocked"; missing_required: Miss[]; missing_if_used: Miss[]; missing_optional: Miss[];
};
type Dataset = {
  dataset: string; description: string | null; values: Record<string, string>; terms_url: string | null; notes: string | null;
  verified_at: string | null; verified_by: string | null; used_by: string[]; issues: string[];
};
type Review = { features: Feature[]; datasets: Dataset[]; counts: Record<string, number>; scopes: Record<string, string>; unregistered_datasets: string[]; rule: string };

const STATUS = {
  open: { label: "공개 중", tone: "ok" as const },
  partial: { label: "일부만", tone: "warn" as const },
  blocked: { label: "막힘", tone: "error" as const },
};
const VALUE_TONE: Record<string, "ok" | "warn" | "error" | "muted"> = { allowed: "ok", conditional: "warn", denied: "error", unverified: "muted" };
const VALUE_LABEL: Record<string, string> = { allowed: "허용", conditional: "조건부", denied: "불가", unverified: "미확인" };
const COLS: [string, string][] = [["public_web", "공개 웹"], ["ai_transfer", "AI 전달"], ["third_party", "제3자"], ["redistribution", "재배포"], ["commercial", "상업"], ["long_term_storage", "장기 보관"]];

function Missing({ items, label }: { items: Miss[]; label: string }) {
  if (items.length === 0) return null;
  return <p className="text-xs text-muted">{label}: {items.map((m) => `${m.dataset}(${m.scope})`).join(", ")}</p>;
}

export default function LicenseReviewPage() {
  const [r, setR] = useState<Review | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [area, setArea] = useState<string>("전체");
  useEffect(() => { api<Review>("/api/admin/license-review").then(setR).catch((e) => setError(e.message)); }, []);
  const areas = r ? ["전체", ...Array.from(new Set(r.features.map((f) => f.area)))] : [];
  const feats = r ? r.features.filter((f) => area === "전체" || f.area === area) : [];
  const issues = r ? r.datasets.filter((d) => d.issues.length > 0) : [];

  return (
    <>
      <PageHeader title="공개 권한 검토"
        desc="기능마다 필요한 데이터셋 권한과 지금 설정으로 열려 있는지 봅니다. 권한 값은 「데이터 이용 권한」에서 바꿉니다. 이 화면은 읽기 전용입니다."
        actions={<Link href="/admin/licenses" className="text-sm text-accent hover:underline">데이터 이용 권한 →</Link>} />
      <ErrorNote error={error} />
      {r && (
        <>
          <p className="mb-6 text-sm">
            <Badge tone="ok">공개 중 {r.counts.open}</Badge>{" "}<Badge tone="warn">일부만 {r.counts.partial}</Badge>{" "}<Badge tone="error">막힘 {r.counts.blocked}</Badge>
            <span className="ml-2 text-xs text-muted">{r.rule}</span>
          </p>
          {r.unregistered_datasets.length > 0 && <p className="mb-4 text-sm text-up">권한 표에 없는 데이터셋: {r.unregistered_datasets.join(", ")} (seed 다시 실행)</p>}

          <Section title={`확인이 필요한 점 (${issues.length})`}>
            {issues.length === 0 ? <p className="text-sm text-muted">지적 사항이 없습니다.</p> : (
              <ul className="space-y-2 text-sm">
                {issues.map((d) => (
                  <li key={d.dataset} className="border-l-2 border-warn pl-3">
                    <span className="font-medium">{d.dataset}</span>
                    <ul className="list-disc pl-5 text-xs text-muted">{d.issues.map((i) => <li key={i}>{i}</li>)}</ul>
                  </li>
                ))}
              </ul>
            )}
          </Section>

          <Section title="기능별 상태" aside={
            <div className="flex flex-wrap gap-1 text-xs" role="group" aria-label="영역">
              {areas.map((a) => (
                <button key={a} type="button" onClick={() => setArea(a)} aria-pressed={area === a}
                  className={`rounded-full border px-2.5 py-0.5 ${area === a ? "border-ink bg-ink text-white" : "border-line bg-white"}`}>{a}</button>
              ))}
            </div>
          }>
            <Table head={["기능", "상태", "필요 권한", "빠지는 것", "비고"]}>
              {feats.map((f) => (
                <tr key={f.key} className="border-b border-line align-top last:border-0">
                  <td className="px-3 py-2"><span className="font-medium">{f.label}</span><br /><span className="text-xs text-muted">{f.area}{f.routes.length ? ` · ${f.routes.join(" ")}` : ""}</span></td>
                  <td className="whitespace-nowrap px-3 py-2"><Badge tone={STATUS[f.status].tone}>{STATUS[f.status].label}</Badge></td>
                  <td className="px-3 py-2 text-xs">{f.scopes.map((s) => r.scopes[s] ?? s).join(" + ")}<br /><span className="text-muted">{[...f.required, ...f.if_used].join(", ") || "—"}</span></td>
                  <td className="min-w-[14rem] px-3 py-2">
                    <Missing items={f.missing_required} label="필수 미허용" />
                    <Missing items={f.missing_if_used} label="쓰였다면 필요" />
                    <Missing items={f.missing_optional} label="해당 섹션 숨김" />
                    {f.status === "open" && <span className="text-xs text-muted">—</span>}
                  </td>
                  <td className="max-w-xs px-3 py-2 text-xs text-muted">{f.note}</td>
                </tr>
              ))}
            </Table>
          </Section>

          <Section title="데이터셋별 권한">
            <Table head={["데이터셋", ...COLS.map(([, l]) => l), "확인", "쓰는 기능"]}>
              {r.datasets.map((d) => (
                <tr key={d.dataset} className="border-b border-line align-top last:border-0">
                  <td className="px-3 py-2"><span className="font-medium">{d.dataset}</span><br /><span className="text-xs text-muted">{d.description}</span></td>
                  {COLS.map(([k]) => <td key={k} className="px-3 py-2"><Badge tone={VALUE_TONE[d.values[k]] ?? "muted"}>{VALUE_LABEL[d.values[k]] ?? d.values[k]}</Badge></td>)}
                  <td className="whitespace-nowrap px-3 py-2 text-xs text-muted">{d.verified_at ? `${d.verified_at.slice(0, 10)} ${d.verified_by ?? ""}` : "기록 없음"}</td>
                  <td className="px-3 py-2 text-xs text-muted">{d.used_by.join(", ") || "—"}</td>
                </tr>
              ))}
            </Table>
          </Section>
        </>
      )}
    </>
  );
}
