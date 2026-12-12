"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Empty, PublicShell } from "@/components/public";
import { publicApi } from "@/lib/public";

type Item = { id: number; kind: "daily" | "weekly"; title: string; period_start: string; period_end: string };

export default function ReportsPage() {
  const [kind, setKind] = useState<"" | "daily" | "weekly">("");
  const [items, setItems] = useState<Item[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    publicApi<{ items: Item[] }>(`/api/public/reports?limit=60${kind ? `&kind=${kind}` : ""}`).then((r) => setItems(r.items)).catch((e) => setError(e.message));
  }, [kind]);
  return (
    <PublicShell active="/reports">
      <h1 className="font-serif text-3xl font-semibold">금융 리포트</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">평일 장 마감 뒤 하루를, 토요일 아침 한 주를 정리합니다. 그때 저장된 계산 결과만 모으며, 새로 계산하거나 예측하지 않습니다.</p>
      <div className="mt-6 flex gap-1 text-sm" role="group" aria-label="리포트 종류">
        {([["", "전체"], ["daily", "일간"], ["weekly", "주간"]] as const).map(([k, l]) => (
          <button key={k} onClick={() => setKind(k)} aria-pressed={kind === k}
            className={`rounded border px-3 py-1 ${kind === k ? "border-ink bg-ink text-paper" : "border-line hover:border-ink"}`}>{l}</button>
        ))}
      </div>
      {error && <p className="mt-6 text-sm text-warn">{error}</p>}
      {items && items.length === 0 && <div className="mt-6"><Empty>아직 만들어진 리포트가 없습니다.</Empty></div>}
      {items && items.length > 0 && (
        <ul className="mt-6 divide-y divide-line">
          {items.map((r) => (
            <li key={r.id} className="py-3">
              <span className={`mr-2 rounded px-1.5 py-0.5 text-xs ${r.kind === "weekly" ? "bg-ink text-paper" : "bg-line/60"}`}>{r.kind === "weekly" ? "주간" : "일간"}</span>
              <Link href={`/reports/${r.id}`} className="hover:underline">{r.title}</Link>
            </li>
          ))}
        </ul>
      )}
    </PublicShell>
  );
}
