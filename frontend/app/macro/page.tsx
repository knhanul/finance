"use client";

import { useEffect, useState } from "react";
import { LineChart } from "@/components/charts";
import { BlockedNote, Empty, PublicShell } from "@/components/public";
import { type Blocked, fmtPeriod, num, publicApi } from "@/lib/public";

type Item = { key: string; name: string; category: string; cycle: string; unit: string | null; points: { period: string; value: string }[] };
type Resp = Blocked | { blocked: false; items: Item[]; source: string };

const CATEGORY: Record<string, string> = { rate: "금리", fx: "환율", price: "물가", money: "통화", sentiment: "경제심리", growth: "성장" };

export default function MacroPage() {
  const [data, setData] = useState<Resp | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    publicApi<Resp>("/api/public/macro?points=120").then(setData).catch((e) => setError(e.message));
  }, []);
  const groups = data && !data.blocked
    ? Object.entries(data.items.reduce<Record<string, Item[]>>((acc, it) => ((acc[it.category] ??= []).push(it), acc), {}))
    : [];
  return (
    <PublicShell active="/macro">
      <h1 className="font-serif text-3xl font-semibold">경제 이야기</h1>
      <p className="mt-2 text-sm text-muted">
        한국은행 ECOS 통계입니다. 월간 지표는 발표까지 시차가 있어 최신 기준월이 한두 달 전일 수 있습니다.
        지표와 주가가 함께 움직여도 그것만으로 원인이라고 볼 수는 없습니다.
      </p>
      <div className="mt-8 space-y-10">
        {error && <Empty>{error}</Empty>}
        {data?.blocked && <BlockedNote message={data.message} datasets={data.datasets} />}
        {data && !data.blocked && data.items.length === 0 && <Empty>검증·수집된 경제지표가 아직 없습니다.</Empty>}
        {groups.map(([cat, items]) => (
          <section key={cat}>
            <h2 className="mb-3 border-b border-line pb-2 font-serif text-xl font-semibold">{CATEGORY[cat] ?? cat}</h2>
            <div className="grid gap-8 md:grid-cols-2 [&>*]:min-w-0">
              {items.map((it) => {
                const last = it.points[it.points.length - 1];
                return (
                  <div key={it.key}>
                    <h3 className="text-sm font-semibold">{it.name}</h3>
                    <p className="text-xs text-muted">최근 {fmtPeriod(last.period)} · {num(Number(last.value))} {it.unit ?? ""}</p>
                    <LineChart title={it.name} points={it.points.map((p) => ({ x: p.period, y: Number(p.value) }))}
                      format={(v) => num(v)} xLabel={fmtPeriod} />
                  </div>
                );
              })}
            </div>
          </section>
        ))}
      </div>
    </PublicShell>
  );
}
