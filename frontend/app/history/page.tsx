"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { BlockedNote, Empty, H2, PublicShell } from "@/components/public";
import { type Blocked, publicApi } from "@/lib/public";

type Era<T> = { bucket: string; trade_date: string; top: T[] };
type LeaderTop = { code: string; name: string; rank: number; sector: string | null };
type ThemeTop = { slug: string; name: string; rank: number; score: number | null; lifecycle_label: string | null };
type Reign = { code?: string; slug?: string; name: string; buckets: number; best_rank: number; first: string; last: string };
type LeaderHist =
  | Blocked
  | { blocked: false; available: false }
  | { blocked: false; available: true; period: number; bucket: string; top: number; eras: Era<LeaderTop>[]; reigns: Reign[];
      sectors: { sector: string; counts: Record<string, number>; total: number }[];
      rotations: { trade_date: string; label: string; new_codes: string[]; exited_codes: string[] }[] };
type ThemeHist =
  | Blocked
  | { blocked: false; available: false }
  | { blocked: false; available: true; bucket: string; top: number; eras: Era<ThemeTop>[]; reigns: Reign[];
      lifecycle_changes: { trade_date: string; slug: string; name: string; from_label: string | null; to_label: string | null }[] };

const RAMP = ["#efebfc", "#d4cbf6", "#a996ec", "#6a4ce2", "#3f2a99"];
const shade = (v: number, max: number) => {
  if (!v) return { background: "transparent", color: "#6b6a65" };
  const i = Math.min(4, Math.floor((v / Math.max(max, 1)) * 4.999));
  return { background: RAMP[i], color: i >= 3 ? "#fff" : "#1c1c1a" };
};
const label = (b: string) => (b.includes("W") ? b.replace("-W", " ") + "주" : b.replace("-", "."));

/** 기간(열) × 순위(행) 표. 종목에 마우스를 올리면 같은 종목 칸을 모두 강조한다(색은 종목이 아니라 강조 여부만 뜻함). */
function EraGrid<T extends { rank: number; name: string }>({ eras, top, keyOf, hrefOf }: {
  eras: Era<T>[]; top: number; keyOf: (t: T) => string; hrefOf: (t: T) => string;
}) {
  const [hl, setHl] = useState<string | null>(null);
  return (
    <div className="overflow-x-auto" onPointerLeave={() => setHl(null)}>
      <table className="border-separate text-xs" style={{ borderSpacing: "2px" }}>
        <thead>
          <tr>
            <th className="w-8 font-normal text-muted">순위</th>
            {eras.map((e) => <th key={e.bucket} className="min-w-[6.5rem] px-1 text-left font-normal text-muted" title={`${e.trade_date} 기준`}>{label(e.bucket)}</th>)}
          </tr>
        </thead>
        <tbody>
          {Array.from({ length: top }, (_, r) => (
            <tr key={r}>
              <td className="text-center text-muted">{r + 1}</td>
              {eras.map((e) => {
                const it = e.top.find((x) => x.rank === r + 1);
                if (!it) return <td key={e.bucket} className="rounded bg-line/30 px-1.5 py-1" />;
                const on = hl === keyOf(it);
                return (
                  <td key={e.bucket} className={`max-w-[7rem] truncate rounded px-1.5 py-1 ${on ? "bg-[#3f2a99] text-white" : hl ? "bg-line/40 text-muted" : "bg-[#efebfc]"}`}
                    onPointerEnter={() => setHl(keyOf(it))} onFocus={() => setHl(keyOf(it))}>
                    <Link href={hrefOf(it)} className="hover:underline" title={it.name}>{it.name}</Link>
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-1 text-[11px] text-muted">이름에 마우스를 올리면 그 종목이 상위권에 있던 기간을 모두 강조합니다. 각 열은 그 기간 마지막 계산일 기준입니다.</p>
    </div>
  );
}

function Reigns({ items, unit, hrefOf }: { items: Reign[]; unit: string; hrefOf: (r: Reign) => string }) {
  const max = Math.max(...items.map((r) => r.buckets), 1);
  return (
    <ul className="space-y-1 text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
      {items.slice(0, 15).map((r) => (
        <li key={r.code ?? r.slug} className="grid grid-cols-[8rem_1fr_auto] items-center gap-2 sm:grid-cols-[10rem_1fr_auto]">
          <Link href={hrefOf(r)} className="truncate hover:underline">{r.name}</Link>
          <span className="h-3 rounded-r" style={{ width: `${(r.buckets / max) * 100}%`, background: "#6a4ce2", minWidth: 4 }}
            title={`${r.buckets}${unit} · 최고 ${r.best_rank}위 · ${label(r.first)}~${label(r.last)}`} />
          <span className="text-xs text-muted">{r.buckets}{unit} · 최고 {r.best_rank}위</span>
        </li>
      ))}
    </ul>
  );
}

export default function HistoryPage() {
  const [tab, setTab] = useState<"leaders" | "themes">("leaders");
  const [bucket, setBucket] = useState<"month" | "week">("month");
  const [lead, setLead] = useState<LeaderHist | null>(null);
  const [theme, setTheme] = useState<ThemeHist | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    setError(null);
    if (tab === "leaders") publicApi<LeaderHist>(`/api/public/history/leaders?bucket=${bucket}`).then(setLead).catch((e) => setError(e.message));
    else publicApi<ThemeHist>(`/api/public/history/themes?bucket=${bucket}`).then(setTheme).catch((e) => setError(e.message));
  }, [tab, bucket]);
  const data = tab === "leaders" ? lead : theme;
  const unit = bucket === "month" ? "개월" : "주";
  const l = lead && !lead.blocked && lead.available ? lead : null;
  const t = theme && !theme.blocked && theme.available ? theme : null;

  return (
    <PublicShell active="/archive">
      <p className="text-sm"><Link href="/archive" className="text-muted hover:text-ink">← 금융 아카이브</Link></p>
      <h1 className="mt-2 font-serif text-3xl font-semibold">주도주·테마 변화 역사</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">기간마다 저장된 주도주 순위와 테마 온도로, 시장의 관심이 어디에서 어디로 옮겨 갔는지 봅니다.</p>
      <div className="mt-5 flex flex-wrap gap-3 text-sm">
        <div className="flex gap-2" role="tablist" aria-label="대상">
          {([["leaders", "주도주"], ["themes", "테마"]] as const).map(([k, v]) => (
            <button key={k} role="tab" aria-selected={k === tab} onClick={() => setTab(k)}
              className={`rounded-full border px-3 py-1 ${k === tab ? "border-ink bg-ink text-white" : "border-line text-muted hover:text-ink"}`}>{v}</button>
          ))}
        </div>
        <div className="flex gap-2" role="group" aria-label="기간 단위">
          {([["month", "월별"], ["week", "주별"]] as const).map(([k, v]) => (
            <button key={k} aria-pressed={k === bucket} onClick={() => setBucket(k)}
              className={`rounded-full border px-3 py-1 ${k === bucket ? "border-ink" : "border-line text-muted hover:text-ink"}`}>{v}</button>
          ))}
        </div>
      </div>

      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {data?.blocked && <div className="mt-6"><BlockedNote message={data.message} datasets={data.datasets} /></div>}
      {data && !data.blocked && !data.available && <div className="mt-6"><Empty>아직 저장된 이력이 없습니다.</Empty></div>}

      {tab === "leaders" && l && (
        <div className="mt-8 space-y-12">
          <section>
            <H2 aside={`${l.period}일 기준 상위 ${l.top}`}>기간별 주도주</H2>
            <EraGrid eras={l.eras} top={l.top} keyOf={(x) => x.code} hrefOf={(x) => `/stocks/${x.code}`} />
          </section>
          <section>
            <H2 aside="상위권에 머문 기간">오래 머문 주도주</H2>
            <Reigns items={l.reigns} unit={unit} hrefOf={(r) => `/stocks/${r.code}`} />
          </section>
          {l.sectors.length > 0 && (
            <section>
              <H2 aside="기간별 상위 종목 수">업종의 흐름</H2>
              <div className="overflow-x-auto">
                <table className="border-separate text-xs" style={{ borderSpacing: "2px", fontVariantNumeric: "tabular-nums" }}>
                  <thead><tr><th className="min-w-[7rem] text-left font-normal text-muted">업종</th>{l.eras.map((e) => <th key={e.bucket} className="min-w-[3.5rem] font-normal text-muted">{label(e.bucket)}</th>)}</tr></thead>
                  <tbody>
                    {l.sectors.map((s) => (
                      <tr key={s.sector}>
                        <td className="truncate pr-2">{s.sector}</td>
                        {l.eras.map((e) => {
                          const v = s.counts[e.bucket] ?? 0;
                          return <td key={e.bucket} className="rounded py-1 text-center" style={shade(v, l.top)} title={`${s.sector} ${label(e.bucket)}: ${v}종목`}>{v || ""}</td>;
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="mt-1 text-[11px] text-muted">진할수록 그 기간 상위 {l.top}종목 중 해당 업종이 많았습니다.</p>
            </section>
          )}
          <section>
            <H2>주도권 교체 기록</H2>
            {l.rotations.length === 0 ? <Empty>기록된 주도권 교체가 없습니다.</Empty> : (
              <ul className="divide-y divide-line/60 text-sm">
                {l.rotations.map((r) => (
                  <li key={r.trade_date} className="py-1.5"><span className="mr-3 text-xs text-muted">{r.trade_date}</span>{r.label}
                    <span className="ml-2 text-xs text-muted">새로 {r.new_codes.length} · 이탈 {r.exited_codes.length}</span>
                    {" "}<Link href={`/timemachine?date=${r.trade_date}`} className="text-xs text-muted underline">그날 보기</Link></li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}

      {tab === "themes" && t && (
        <div className="mt-8 space-y-12">
          <section>
            <H2 aside={`온도 상위 ${t.top}`}>기간별 인기 테마</H2>
            <EraGrid eras={t.eras} top={t.top} keyOf={(x) => x.slug} hrefOf={(x) => `/themes/${x.slug}`} />
          </section>
          <section>
            <H2 aside="상위권에 머문 기간">오래 머문 테마</H2>
            <Reigns items={t.reigns} unit={unit} hrefOf={(r) => `/themes/${r.slug}`} />
          </section>
          <section>
            <H2>테마 흐름의 변화</H2>
            {t.lifecycle_changes.length === 0 ? <Empty>기록된 변화가 없습니다.</Empty> : (
              <ul className="divide-y divide-line/60 text-sm">
                {t.lifecycle_changes.map((c, i) => (
                  <li key={i} className="py-1.5"><span className="mr-3 text-xs text-muted">{c.trade_date}</span>
                    <Link href={`/themes/${c.slug}`} className="hover:underline">{c.name}</Link>
                    <span className="ml-2 text-xs text-muted">{c.from_label ?? "처음"} → {c.to_label}</span></li>
                ))}
              </ul>
            )}
          </section>
        </div>
      )}
    </PublicShell>
  );
}
