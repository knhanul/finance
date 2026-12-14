"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { AsOfNote } from "@/components/session";
import { BlockedNote, Empty, H2, PublicShell } from "@/components/public";
import { type Cond, fmtAsOf, fmtMetric, type HiddenItem, type HiddenResp, num, publicApi } from "@/lib/public";

const COLS = ["ret_60", "excess_60", "up_ratio_60", "trend_r2_60", "mdd_60", "avg_tv_20"];
const SORTS = ["score", "ret_60", "excess_60", "trend_r2_60", "up_ratio_60", "mdd_60", "vol_60", "high_pct_240", "avg_tv_20"];
const HORIZON_LABEL: Record<string, string> = { "5": "1주(5일)", "20": "1개월(20일)", "60": "3개월(60일)", "120": "6개월(120일)" };

type Row = { metric: string; min: string; max: string };

function toRows(c: Record<string, Cond> | undefined): Row[] {
  return Object.entries(c ?? {}).filter(([, v]) => v.eq === undefined)
    .map(([metric, v]) => ({ metric, min: v.min != null ? String(v.min) : "", max: v.max != null ? String(v.max) : "" }));
}

function toConditions(rows: Row[]): Record<string, Cond> {
  const out: Record<string, Cond> = {};
  for (const r of rows) {
    const c: Cond = {};
    if (r.min.trim() !== "" && !Number.isNaN(Number(r.min))) c.min = Number(r.min);
    if (r.max.trim() !== "" && !Number.isNaN(Number(r.max))) c.max = Number(r.max);
    if (r.metric && (c.min != null || c.max != null)) out[r.metric] = c;
  }
  return out;
}

async function postSearch(body: unknown): Promise<HiddenResp> {
  const res = await fetch("/api/public/hidden/search", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await res.json();
  if (!res.ok) throw new Error(typeof j.detail === "string" ? j.detail : "검색 조건을 확인해 주세요");
  return j as HiddenResp;
}

export default function HiddenPage() {
  const [type, setType] = useState<string>("steady");
  const [sort, setSort] = useState("score");
  const [data, setData] = useState<HiddenResp | null>(null);
  const [rows, setRows] = useState<Row[] | null>(null); // null = 유형별 보기, 배열 = 사용자 조건 검색
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    setError(null);
    const q = new URLSearchParams({ sort });
    if (type) q.set("type", type);
    publicApi<HiddenResp>(`/api/public/hidden?${q}`).then(setData).catch((e) => setError(e.message));
  }, [type, sort]);
  useEffect(() => { if (rows === null) load(); }, [load, rows]);

  const ok = data && !data.blocked && data.available ? data : null;
  const labels = data && !data.blocked ? data.labels : null;
  const search = async () => {
    if (!rows) return;
    setBusy(true);
    setError(null);
    try {
      setData(await postSearch({ type: type || null, conditions: toConditions(rows), sort, limit: 100 }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const bt = ok && type ? ok.backtests[type] : undefined;
  const metricKeys = labels ? Object.keys(labels.metrics).filter((k) => labels.metrics[k].fmt !== "bool") : [];

  return (
    <PublicShell active="/hidden">
      <h1 className="font-serif text-3xl font-semibold">숨은 상승주</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
        화제가 되지 않았어도 꾸준히 오르거나, 거래가 조용한 가운데 추세를 이어가거나, 외국인·기관 매수와 실적 개선이 쌓이는 종목을
        정해진 조건으로 찾습니다. 조건 충족은 과거 통계일 뿐 앞으로의 상승을 뜻하지 않으며 투자 추천이 아닙니다.
      </p>

      {data?.blocked && <div className="mt-6"><BlockedNote message={data.message} datasets={data.datasets} /></div>}
      {data && !data.blocked && !data.available && <div className="mt-6"><Empty>아직 탐색 결과가 없습니다.</Empty></div>}

      {labels && (
        <div className="mt-6 flex flex-wrap gap-2 text-sm" role="tablist" aria-label="유형">
          {[["", "전체"], ...Object.entries(labels.types)].map(([k, v]) => (
            <button key={k} role="tab" aria-selected={k === type} onClick={() => { setType(k); }}
              className={`rounded-full border px-3 py-1 ${k === type ? "border-ink bg-ink text-white" : "border-line text-muted hover:text-ink"}`}>
              {v}{ok && k && ok.counts[k] != null ? <span className="ml-1 text-xs opacity-80">{ok.counts[k]}</span> : null}
            </button>
          ))}
          {Object.entries(labels.unavailable_types).map(([k, v]) => (
            <span key={k} className="rounded-full border border-dashed border-line px-3 py-1 text-muted" title={v}>{v.split(" — ")[0]} (준비 중)</span>
          ))}
        </div>
      )}

      {ok && (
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
            <H2 aside={`${ok.trade_date} 탐색 · 대상 ${ok.universe?.toLocaleString("ko-KR") ?? "—"}종목`}>
              {rows ? "내 조건으로 찾기" : type ? labels?.types[type] : "전체 종목"}
            </H2>
            <AsOfNote date={ok.trade_date} />
            <div className="mb-4 flex flex-wrap items-center gap-3 text-sm">
              <label className="flex items-center gap-2"><span className="text-xs text-muted">정렬</span>
                <select value={sort} onChange={(e) => setSort(e.target.value)} className="rounded border border-line bg-white px-2 py-1">
                  {SORTS.map((s) => <option key={s} value={s}>{s === "score" ? "탐색 점수" : labels?.metrics[s]?.label ?? s}</option>)}
                </select>
              </label>
              {rows === null ? (
                <button className="rounded border border-line px-3 py-1 hover:border-ink"
                  onClick={() => setRows(toRows(type ? ok.default_conditions[type] : { ret_60: { min: 10 }, mdd_60: { max: 15 } }))}>
                  조건 직접 정하기
                </button>
              ) : (
                <button className="rounded border border-line px-3 py-1 hover:border-ink" onClick={() => setRows(null)}>유형별 보기로 돌아가기</button>
              )}
              {!rows && type && ok.new[type] ? <span className="text-xs text-muted">직전 탐색 이후 새로 발견 {ok.new[type]}종목</span> : null}
            </div>

            {rows && (
              <div className="mb-6 rounded border border-line p-4">
                <p className="mb-3 text-xs text-muted">저장된 지표로만 찾습니다. 조건은 서버에 저장되지 않습니다. {type ? `‘${labels?.types[type]}’ 유형 안에서 찾습니다.` : ""}</p>
                <ul className="space-y-2">
                  {rows.map((r, i) => (
                    <li key={i} className="flex flex-wrap items-center gap-2 text-sm">
                      <select aria-label="지표" value={r.metric} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, metric: e.target.value } : x))}
                        className="min-w-0 max-w-full rounded border border-line bg-white px-2 py-1">
                        {metricKeys.map((k) => <option key={k} value={k}>{labels?.metrics[k].label}</option>)}
                      </select>
                      <input aria-label="최소" inputMode="decimal" placeholder="최소" value={r.min} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, min: e.target.value } : x))}
                        className="w-24 rounded border border-line bg-white px-2 py-1" />
                      <span className="text-muted">~</span>
                      <input aria-label="최대" inputMode="decimal" placeholder="최대" value={r.max} onChange={(e) => setRows(rows.map((x, j) => j === i ? { ...x, max: e.target.value } : x))}
                        className="w-24 rounded border border-line bg-white px-2 py-1" />
                      <span className="text-xs text-muted">{labels?.metrics[r.metric]?.fmt === "ratio" ? "(0~1)" : labels?.metrics[r.metric]?.unit === "원" ? "(원)" : labels?.metrics[r.metric]?.unit}</span>
                      <button aria-label="조건 삭제" className="text-xs text-muted hover:text-ink" onClick={() => setRows(rows.filter((_, j) => j !== i))}>삭제</button>
                    </li>
                  ))}
                </ul>
                <div className="mt-3 flex gap-2 text-sm">
                  <button className="rounded border border-line px-3 py-1 hover:border-ink" disabled={rows.length >= 20}
                    onClick={() => setRows([...rows, { metric: "ret_60", min: "", max: "" }])}>조건 추가</button>
                  <button className="rounded bg-ink px-3 py-1 text-white disabled:opacity-50" disabled={busy} onClick={search}>{busy ? "찾는 중…" : "찾기"}</button>
                </div>
              </div>
            )}

            {error && <div className="mb-4"><Empty>{error}</Empty></div>}
            <p className="mb-2 text-xs text-muted">{ok.total.toLocaleString("ko-KR")}종목{ok.total > ok.items.length ? ` 중 ${ok.items.length}종목 표시` : ""}</p>
            {ok.items.length === 0 ? <Empty>조건을 충족한 종목이 없습니다.</Empty> : <ResultTable items={ok.items} type={type} labels={labels!} />}
          </section>

          {type && !rows && (
            <section>
              <H2 aside="과거 탐색 결과가 이후 어떻게 움직였는지">이 조건의 과거 성과(백테스트)</H2>
              {bt ? (
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[34rem] text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                    <thead><tr className="border-b border-line text-left text-xs text-muted">
                      <th className="py-1 pr-3 font-normal">보유 기간</th><th className="py-1 pr-3 text-right font-normal">표본</th>
                      <th className="py-1 pr-3 text-right font-normal">평균</th><th className="py-1 pr-3 text-right font-normal">중앙값</th>
                      <th className="py-1 pr-3 text-right font-normal">시장 대비 평균</th><th className="py-1 pr-3 text-right font-normal">시장보다 나은 비율</th>
                      <th className="py-1 text-right font-normal">최악</th></tr></thead>
                    <tbody>
                      {Object.entries(bt.horizons).map(([h, v]) => (
                        <tr key={h} className="border-b border-line/60">
                          <td className="py-1 pr-3">{HORIZON_LABEL[h] ?? `${h}일`}</td>
                          <td className="py-1 pr-3 text-right">{v.n.toLocaleString("ko-KR")}</td>
                          <td className="py-1 pr-3 text-right">{v.avg != null ? `${num(v.avg, 1)}%` : "—"}</td>
                          <td className="py-1 pr-3 text-right">{v.median != null ? `${num(v.median, 1)}%` : "—"}</td>
                          <td className="py-1 pr-3 text-right">{v.avg_excess != null ? `${num(v.avg_excess, 1)}%p` : "—"}</td>
                          <td className="py-1 pr-3 text-right">{v.hit_rate != null ? `${num(v.hit_rate, 0)}%` : "—"}</td>
                          <td className="py-1 text-right">{v.worst != null ? `${num(v.worst, 1)}%` : "—"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <p className="mt-2 text-xs leading-5 text-muted">
                    {bt.start} ~ {bt.end} 탐색 결과 기준. 거래비용·세금을 빼지 않았고, 상장폐지 등으로 시세가 끊긴 종목은 마지막 가격까지만 반영했습니다.
                    과거 성과가 앞으로의 결과를 보장하지 않습니다.
                  </p>
                </div>
              ) : <Empty>이 유형의 공개된 백테스트 결과가 아직 없습니다.</Empty>}
            </section>
          )}

          <section>
            <H2>탐색 점수는 이렇게 계산합니다</H2>
            <ul className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-2">
              {Object.entries(labels?.weights ?? {}).map(([k, v]) => <li key={k} className="text-muted">· {v}</li>)}
            </ul>
            <p className="mt-2 text-xs leading-5 text-muted">각 지표를 전체 종목 중 백분위로 바꿔 가중 평균한 0~100 값입니다. 자료가 없는 지표(뉴스·관심도 등)는 빼고 나머지로 다시 나눕니다(지표 확보율). 관리종목·거래정지 종목은 제외합니다.</p>
          </section>
        </div>
      )}
      {!ok && error && <div className="mt-6"><Empty>{error}</Empty></div>}
    </PublicShell>
  );
}

function ResultTable({ items, type, labels }: { items: HiddenItem[]; type: string; labels: NonNullable<Extract<HiddenResp, { labels: unknown }>["labels"]> }) {
  return (
    <ul className="divide-y divide-line/60">
      {items.map((it) => {
        const reasons = it.matched ?? (type ? it.reasons[type] : Object.values(it.reasons).flat().slice(0, 3)) ?? [];
        return (
          <li key={it.code} className="py-3">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <p className="min-w-0">
                <Link href={`/stocks/${it.code}`} className="font-semibold hover:underline">{it.name}</Link>
                <span className="ml-2 text-xs text-muted">{it.code} · {it.market === "KOSPI" ? "코스피" : it.market === "KOSDAQ" ? "코스닥" : it.market}</span>
                {it.new_types.length > 0 && (!type || it.new_types.includes(type)) && <span className="ml-2 rounded border border-ink px-1.5 text-[11px]">새로 발견</span>}
              </p>
              <p className="text-xs text-muted" style={{ fontVariantNumeric: "tabular-nums" }}>탐색 점수 <b className="text-ink">{num(it.score, 1)}</b> · 지표 확보 {num(it.coverage_pct, 0)}%</p>
            </div>
            <dl className="mt-1 grid grid-cols-3 gap-x-4 gap-y-1 text-sm sm:grid-cols-6" style={{ fontVariantNumeric: "tabular-nums" }}>
              {COLS.map((k) => (
                <div key={k} className="min-w-0"><dt className="truncate text-[11px] text-muted">{labels.metrics[k]?.label}</dt><dd>{fmtMetric(it.metrics[k], labels.metrics[k])}</dd></div>
              ))}
            </dl>
            {reasons.length > 0 && <p className="mt-1 text-xs leading-5 text-muted">{reasons.join(" · ")}</p>}
            {!type && it.types.length > 0 && <p className="mt-1 text-xs">{it.types.map((t) => labels.types[t] ?? t).join(", ")}</p>}
          </li>
        );
      })}
    </ul>
  );
}
