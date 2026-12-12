"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { type Blocked, fmtAsOf, num, publicApi, type StoryCard } from "@/lib/public";

type FeatureDef = { label: string; unit: string; weight: number };
type Match = { trade_date: string; distance: number; features: Record<string, number>; z_gap: Record<string, number>; forward: Record<string, number | null> };
type Resp =
  | Blocked
  | { blocked: false; available: false; reason?: string; feature_defs: Record<string, FeatureDef>; stories: StoryCard[] }
  | {
      blocked: false; available: true; market: string; trade_date: string; features_used: string[]; query: Record<string, number>;
      candidates: number; matches: Match[]; summary: Record<string, { n: number; avg: number | null; median: number | null; up: number; min: number | null; max: number | null }>;
      notes: string[]; feature_defs: Record<string, FeatureDef>; stories: StoryCard[];
    };

const H: Record<string, string> = { "5": "1주 뒤", "20": "1개월 뒤", "60": "3개월 뒤", "120": "6개월 뒤" };
// 차이 크기(|z|) → 보라 단계(연할수록 비슷). 색만으로 읽지 않도록 숫자도 함께 쓴다.
const RAMP = ["#efebfc", "#d4cbf6", "#a996ec", "#6a4ce2", "#3f2a99"];
function gapColor(z: number): { bg: string; fg: string } {
  const a = Math.abs(z);
  const i = a < 0.25 ? 0 : a < 0.5 ? 1 : a < 1 ? 2 : a < 2 ? 3 : 4;
  return { bg: RAMP[i], fg: i >= 3 ? "#ffffff" : "#1c1c1a" };
}

function fmtF(v: number | undefined, d: FeatureDef | undefined): string {
  if (v == null) return "—";
  if (d?.unit === "배") return `${num(v, 2)}배`;
  return `${num(v, 1)}${d?.unit ?? ""}`;
}

export default function SimilarPage() {
  const [market, setMarket] = useState("KOSPI");
  const [date, setDate] = useState("");
  const [feats, setFeats] = useState<string[] | null>(null);
  const [data, setData] = useState<Resp | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    setError(null);
    const q = new URLSearchParams({ market, k: "5" });
    if (date) q.set("date", date);
    if (feats && feats.length) q.set("features", feats.join(","));
    publicApi<Resp>(`/api/public/similar?${q}`).then(setData).catch((e) => setError(e.message));
  }, [market, date, feats]);
  useEffect(() => { load(); }, [load]);
  const defs = data && !data.blocked ? data.feature_defs : null;
  const ok = data && !data.blocked && data.available ? data : null;
  const all = defs ? Object.keys(defs) : [];
  const sel = feats ?? all;

  return (
    <PublicShell active="/archive">
      <p className="text-sm"><Link href="/archive" className="text-muted hover:text-ink">← 금융 아카이브</Link></p>
      <h1 className="mt-2 font-serif text-3xl font-semibold">과거 유사 시장</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
        최근 수익률·상승 종목 비율·변동성·거래대금·고점 대비 하락폭이 기준일과 가장 비슷했던 과거 날짜를 찾고, 그 뒤 시장이 어떻게 움직였는지 보여줍니다.
        비슷했던 과거의 흐름은 참고 자료일 뿐 앞으로를 예측하지 않습니다.
      </p>

      <div className="mt-5 flex flex-wrap items-center gap-3 text-sm">
        <div className="flex gap-2" role="tablist" aria-label="시장">
          {["KOSPI", "KOSDAQ"].map((m) => (
            <button key={m} role="tab" aria-selected={m === market} onClick={() => setMarket(m)}
              className={`rounded-full border px-3 py-1 ${m === market ? "border-ink bg-ink text-white" : "border-line text-muted hover:text-ink"}`}>{m === "KOSPI" ? "코스피" : "코스닥"}</button>
          ))}
        </div>
        <label className="flex items-center gap-2"><span className="text-xs text-muted">기준일</span>
          <input type="date" value={date} onChange={(e) => setDate(e.target.value)} className="rounded border border-line bg-white px-2 py-1" />
        </label>
        {date && <button className="text-xs text-muted underline" onClick={() => setDate("")}>최신일로</button>}
      </div>
      {defs && (
        <fieldset className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs">
          <legend className="mb-1 text-muted">비교할 특징</legend>
          {all.map((k) => (
            <label key={k} className="flex items-center gap-1">
              <input type="checkbox" checked={sel.includes(k)}
                onChange={(e) => setFeats(e.target.checked ? [...sel, k] : sel.filter((x) => x !== k))} />
              {defs[k].label}
            </label>
          ))}
        </fieldset>
      )}

      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {data?.blocked && <div className="mt-6"><BlockedNote message={data.message} datasets={data.datasets} /></div>}
      {data && !data.blocked && !data.available && <div className="mt-6"><Empty>{data.reason ?? "결과가 없습니다."}</Empty></div>}

      {ok && defs && (
        <div className="mt-8 space-y-12">
          {ok.stories.length > 0 && (
            <section>
              <H2>AI 해설</H2>
              <ul className="space-y-4">
                {ok.stories.map((s) => (
                  <li key={s.id}>
                    <Link href={`/stories/${s.id}`} className="font-serif text-xl font-semibold hover:underline">{s.title}</Link>
                    {s.summary && <p className="mt-1 text-sm leading-6">{s.summary}</p>}
                    <p className="mt-1 text-xs text-muted">데이터 기준 {fmtAsOf(s.data_as_of)}</p>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section>
            <H2 aside={`비교한 과거 ${ok.candidates.toLocaleString("ko-KR")}거래일`}>{ok.trade_date}와 비슷했던 날</H2>
            {ok.matches.length === 0 ? <Empty>비교할 과거 이력이 부족합니다.</Empty> : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[46rem] text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                  <thead>
                    <tr className="border-b border-line text-left text-[11px] text-muted">
                      <th className="py-1 pr-2 font-normal">날짜</th>
                      <th className="py-1 pr-2 text-right font-normal">거리</th>
                      {ok.features_used.map((f) => <th key={f} className="px-1 py-1 text-right font-normal">{defs[f].label}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    <tr className="border-b border-line font-semibold">
                      <td className="py-1.5 pr-2">기준일 {ok.trade_date}</td><td className="py-1.5 pr-2 text-right">—</td>
                      {ok.features_used.map((f) => <td key={f} className="px-1 py-1.5 text-right">{fmtF(ok.query[f], defs[f])}</td>)}
                    </tr>
                    {ok.matches.map((m) => (
                      <tr key={m.trade_date} className="border-b border-line/60">
                        <td className="py-1 pr-2"><Link href={`/timemachine?date=${m.trade_date}`} className="underline decoration-line hover:decoration-ink">{m.trade_date}</Link></td>
                        <td className="py-1 pr-2 text-right">{num(m.distance, 2)}</td>
                        {ok.features_used.map((f) => {
                          const c = gapColor(m.z_gap[f]);
                          return (
                            <td key={f} className="px-1 py-1 text-right">
                              <span className="inline-block rounded px-1.5" style={{ background: c.bg, color: c.fg }} title={`기준일과 차이 ${num(m.z_gap[f], 2)} 표준편차`}>{fmtF(m.features[f], defs[f])}</span>
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px] text-muted">
              <span>기준일과의 차이(표준편차):</span>
              {["0.25 미만", "0.5 미만", "1 미만", "2 미만", "2 이상"].map((l, i) => (
                <span key={l} className="flex items-center gap-1"><span className="inline-block h-3 w-3 rounded-sm" style={{ background: RAMP[i] }} />{l}</span>
              ))}
              <span>· 날짜를 누르면 그날의 타임머신으로 이동합니다.</span>
            </div>
          </section>

          {ok.matches.length > 0 && (
            <section>
              <H2>비슷했던 날, 그 뒤</H2>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[36rem] text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                  <thead>
                    <tr className="border-b border-line text-left text-xs text-muted">
                      <th className="py-1 pr-2 font-normal">날짜</th>
                      {Object.keys(H).map((h) => <th key={h} className="py-1 pr-2 text-right font-normal">{H[h]}</th>)}
                    </tr>
                  </thead>
                  <tbody>
                    {ok.matches.map((m) => (
                      <tr key={m.trade_date} className="border-b border-line/60">
                        <td className="py-1 pr-2">{m.trade_date}</td>
                        {Object.keys(H).map((h) => <td key={h} className="py-1 pr-2 text-right">{m.forward[h] == null ? <span className="text-xs text-muted">아직</span> : <Change value={m.forward[h]} digits={1} />}</td>)}
                      </tr>
                    ))}
                    <tr className="border-t border-ink text-xs">
                      <td className="py-1.5 pr-2 font-semibold">요약</td>
                      {Object.keys(H).map((h) => {
                        const s = ok.summary[h];
                        return <td key={h} className="py-1.5 pr-2 text-right">{s && s.n ? <>중앙값 <Change value={s.median} digits={1} /><br /><span className="text-muted">{s.n}번 중 {s.up}번 상승</span></> : "—"}</td>;
                      })}
                    </tr>
                  </tbody>
                </table>
              </div>
              <p className="mt-2 text-xs text-muted">수익률은 시장 종목의 시가총액 가중 수익률(지수 대용)입니다.</p>
            </section>
          )}

          <section>
            <H2>읽을 때 주의할 점</H2>
            <ul className="list-disc space-y-1 pl-5 text-sm text-muted">{ok.notes.map((n) => <li key={n}>{n}</li>)}</ul>
          </section>
        </div>
      )}
    </PublicShell>
  );
}
