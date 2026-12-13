"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { LineChart } from "@/components/charts";
import { NetBars } from "@/components/leader-charts";
import { IntradayStockSection } from "@/components/intraday";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { WatchButton } from "@/components/watch-button";
import { type CompanyDetail, fmtKrw, fmtMetric, num, publicApi, RELATION_LABELS } from "@/lib/public";

const SECTION_NAMES: Record<string, string> = {
  company: "기업 개황", price: "시세", financials: "재무", leader: "주도주 점수", hidden: "숨은 상승주 탐색", report: "사업보고서 발췌",
};
const MARKET: Record<string, string> = { KOSPI: "코스피", KOSDAQ: "코스닥", KONEX: "코넥스" };
const KEY_METRICS = ["ret_60", "excess_60", "up_ratio_60", "trend_r2_60", "mdd_60", "vol_60", "high_pct_240", "avg_tv_20", "flow_20_pct", "leader_rank_20"];

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-muted">{label}</dt>
      <dd className="truncate" style={{ fontVariantNumeric: "tabular-nums" }}>{children}</dd>
    </div>
  );
}

function pct(v: unknown, digits = 1): string {
  return typeof v === "number" ? `${num(v, digits)}%` : "—";
}

function Hidden({ note }: { note: string[] | undefined }) {
  if (!note) return null;
  return <BlockedNote message="데이터 이용 권한(공개 웹사이트 제공)을 확인하기 전이라 공개하지 않습니다." datasets={note} />;
}

export function StockView() {
  const { code } = useParams<{ code: string }>();
  const [d, setD] = useState<CompanyDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    publicApi<CompanyDetail>(`/api/public/stocks/${encodeURIComponent(code)}`).then(setD).catch((e) => setError(e.message));
  }, [code]);

  const f = d?.financials;
  const fm = f?.metrics ?? null;
  const opBars = (f?.quarters ?? []).filter((q) => typeof q.q_operating_income === "number")
    .map((q) => ({ x: q.label, y: q.q_operating_income as number }));
  const price = d?.price;
  const closes = (price?.series ?? []).filter((p) => p.close != null).map((p) => ({ x: p.date, y: p.close as number }));
  const hs = d?.hidden_sections ?? {};

  return (
    <PublicShell active="">
      {error && <Empty>{error}</Empty>}
      {d && (
        <div className="space-y-10">
          <header>
            <p className="text-xs tracking-[0.2em] text-muted">기업 이야기</p>
            <h1 className="mt-1 font-serif text-3xl font-semibold">
              {d.stock.name} <span className="text-base font-normal text-muted">{d.stock.code} · {MARKET[d.stock.market ?? ""] ?? d.stock.market ?? "시장 미상"}{d.stock.security_label ? ` · ${d.stock.security_label}` : ""}</span>
            </h1>
            <div className="mt-2"><WatchButton itemType="stock" refId={d.stock.code} /></div>
            <p className="mt-2 flex flex-wrap gap-1 text-xs">
              {d.stock.status !== "listed" && <span className="rounded border border-line px-1.5 text-muted">상장폐지</span>}
              {d.stock.is_administrative && <span className="rounded border border-line px-1.5 text-muted">관리종목</span>}
              {d.stock.is_suspended && <span className="rounded border border-line px-1.5 text-muted">거래정지</span>}
            </p>
            {d.company && (
              <dl className="mt-3 grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4">
                <Stat label="대표자">{d.company.ceo_name ?? "—"}</Stat>
                <Stat label="설립일">{d.company.est_date ?? "—"}</Stat>
                <Stat label="결산월">{d.company.acc_month ? `${Number(d.company.acc_month)}월` : "—"}</Stat>
                <Stat label="홈페이지">{d.company.homepage ?? "—"}</Stat>
              </dl>
            )}
            <p className="mt-3 text-xs text-muted">정보 제공 목적이며 투자 추천이 아닙니다. 값이 없는 항목은 자료를 확보하지 못한 것입니다.</p>
          </header>

          <section>
            <H2 aside={price ? `${price.trade_date} 종가 기준` : undefined}>주가 흐름</H2>
            {price ? (
              <>
                <dl className="mb-4 grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-4">
                  <Stat label="종가">{price.close != null ? `${price.close.toLocaleString("ko-KR")}원` : "—"} <span className="text-xs"><Change value={price.change_rate} /></span></Stat>
                  <Stat label="시가총액">{price.market_cap_display ?? "—"}</Stat>
                  <Stat label="20일 평균 거래대금">{price.avg_tv_20_display ?? "—"}</Stat>
                  <Stat label="기간 최고 / 최저">{price.high != null ? `${price.high.toLocaleString("ko-KR")} / ${price.low?.toLocaleString("ko-KR")}` : "—"}</Stat>
                </dl>
                <LineChart title="종가(원)" points={closes} format={(v) => `${v.toLocaleString("ko-KR", { maximumFractionDigits: 0 })}원`} xLabel={(x) => x.slice(2)} />
                <p className="mt-1 text-xs text-muted">{price.note}</p>
              </>
            ) : hs.price ? <Hidden note={hs.price} /> : <Empty>수집된 시세가 없습니다.</Empty>}
          </section>

          <IntradayStockSection code={d.stock.code} />

          <section>
            <H2 aside={d.hidden ? `${d.hidden.trade_date} 탐색` : undefined}>숨은 상승주 탐색</H2>
            {d.hidden ? (
              <div className="space-y-4">
                {d.hidden.types.length === 0 ? <p className="text-sm text-muted">최근 탐색에서 충족한 유형이 없습니다.</p> : (
                  <ul className="space-y-3">
                    {d.hidden.types.map((t) => (
                      <li key={t} className="rounded border border-line px-4 py-3">
                        <p className="font-semibold">{d.labels.hidden_types[t] ?? t}</p>
                        <ul className="mt-1 list-disc pl-5 text-sm text-muted">
                          {(d.hidden!.reasons[t] ?? []).map((r) => <li key={r}>{r}</li>)}
                        </ul>
                      </li>
                    ))}
                  </ul>
                )}
                <dl className="grid grid-cols-2 gap-x-6 gap-y-2 text-sm sm:grid-cols-5">
                  {KEY_METRICS.filter((k) => k in d.hidden!.metrics).map((k) => (
                    <Stat key={k} label={d.labels.hidden_metrics[k]?.label ?? k}>{fmtMetric(d.hidden!.metrics[k], d.labels.hidden_metrics[k])}</Stat>
                  ))}
                </dl>
                <p className="text-xs text-muted">탐색 점수 {num(d.hidden.score, 1)} · 지표 확보 {num(d.hidden.coverage_pct, 0)}%. 조건 충족은 과거 통계일 뿐 앞으로의 상승을 뜻하지 않습니다.</p>
                {d.hidden.history.length > 0 && (
                  <details className="text-sm">
                    <summary className="cursor-pointer text-xs text-muted">유형 충족 이력 ({d.hidden.history.length}회)</summary>
                    <ul className="mt-2 divide-y divide-line/60">
                      {d.hidden.history.map((h) => (
                        <li key={h.trade_date} className="flex gap-3 py-1"><span className="w-24 text-xs text-muted">{h.trade_date}</span>
                          <span>{h.types.map((t) => d.labels.hidden_types[t] ?? t).join(", ")}</span></li>
                      ))}
                    </ul>
                  </details>
                )}
              </div>
            ) : hs.hidden ? <Hidden note={hs.hidden} /> : <Empty>탐색 결과가 없습니다.</Empty>}
            <p className="mt-2 text-sm"><Link href="/hidden" className="text-muted underline hover:text-ink">숨은 상승주 전체 보기 →</Link></p>
          </section>

          <section>
            <H2 aside={f ? `${f.fs_label} 재무제표 · ${String(fm?.period ?? "")} 공시 기준` : undefined}>재무 이야기</H2>
            {f && fm ? (
              <div className="space-y-6">
                <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm sm:grid-cols-4">
                  <Stat label="최근 4분기 매출">{fmtKrw(fm.ttm_revenue as number | null)}</Stat>
                  <Stat label="최근 4분기 영업이익">{fmtKrw(fm.ttm_operating_income as number | null)}</Stat>
                  <Stat label="최근 4분기 순이익">{fmtKrw(fm.ttm_net_income as number | null)}</Stat>
                  <Stat label="영업이익률">{pct(fm.op_margin)}</Stat>
                  <Stat label="분기 매출 전년 동기 대비"><Change value={fm.q_revenue_yoy as number | null} digits={1} /></Stat>
                  <Stat label="분기 영업이익 전년 동기 대비"><Change value={fm.q_operating_income_yoy as number | null} digits={1} /></Stat>
                  <Stat label="ROE">{pct(fm.roe)}</Stat>
                  <Stat label="부채비율">{pct(fm.debt_ratio)}</Stat>
                  <Stat label="유동비율">{pct(fm.current_ratio)}</Stat>
                  <Stat label="영업현금흐름(4분기)">{fmtKrw(fm.ttm_ocf as number | null)}</Stat>
                  {"per" in fm && <Stat label="PER">{typeof fm.per === "number" ? `${num(fm.per, 1)}배` : "—(적자 등)"}</Stat>}
                  {"pbr" in fm && <Stat label="PBR">{typeof fm.pbr === "number" ? `${num(fm.pbr, 2)}배` : "—"}</Stat>}
                </dl>
                <div className="flex flex-wrap gap-2 text-xs">
                  {fm.improving === true && <span className="rounded border border-line px-2 py-0.5">실적 개선 조건 충족</span>}
                  {fm.op_turnaround === true && <span className="rounded border border-line px-2 py-0.5">영업이익 흑자 전환</span>}
                  {fm.op_to_loss === true && <span className="rounded border border-line px-2 py-0.5">영업이익 적자 전환</span>}
                  {((fm.signals as string[] | null) ?? []).map((s) => <span key={s} className="rounded border border-warn/50 px-2 py-0.5 text-warn">주의: {s}</span>)}
                </div>
                <NetBars title="분기 영업이익(분기 단독, 누적 공시값의 차이)" points={opBars} format={(v) => fmtKrw(v)}
                  posLabel="▲ 영업이익" negLabel="▼ 영업손실" xLabel={(x) => x} />
                <div className="overflow-x-auto">
                  <table className="w-full min-w-[32rem] text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
                    <thead><tr className="border-b border-line text-left text-xs text-muted">
                      <th className="py-1 pr-3 font-normal">분기</th><th className="py-1 pr-3 text-right font-normal">매출</th>
                      <th className="py-1 pr-3 text-right font-normal">영업이익</th><th className="py-1 pr-3 text-right font-normal">순이익</th>
                      <th className="py-1 text-right font-normal">공시일</th></tr></thead>
                    <tbody>
                      {[...f.quarters].reverse().map((q) => (
                        <tr key={q.label} className="border-b border-line/60">
                          <td className="py-1 pr-3">{q.label}</td>
                          <td className="py-1 pr-3 text-right">{fmtKrw(q.q_revenue as number | null)}</td>
                          <td className="py-1 pr-3 text-right">{fmtKrw(q.q_operating_income as number | null)}</td>
                          <td className="py-1 pr-3 text-right">{fmtKrw(q.q_net_income as number | null)}</td>
                          <td className="py-1 text-right text-xs text-muted">{q.rcept_date}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <p className="text-xs text-muted">출처: 금융감독원 OpenDART 정기보고서 재무정보. 4분기 값은 사업보고서 연간 값에서 3분기 누적을 뺀 값입니다. PER은 지배주주 순이익을 구분하기 전 전체 순이익 기준입니다.</p>
              </div>
            ) : hs.financials ? <Hidden note={hs.financials} /> : <Empty>수집된 재무 정보가 없습니다.</Empty>}
          </section>

          <section>
            <H2>시장 주도주 점수</H2>
            {d.leader ? (
              <p className="text-sm">
                {d.leader.trade_date} · {d.leader.period}일 기준 점수 <b>{num(d.leader.score, 1)}</b>,
                전체 {d.leader.rank_all ? `${d.leader.rank_all}위` : "순위 제외"}{d.leader.ranked ? ` / ${d.leader.ranked.toLocaleString("ko-KR")}` : ""}
                {d.leader.label_names.length > 0 && <span className="text-muted"> · {d.leader.label_names.join(", ")}</span>}
                {" "}<Link href={`/leaders/${d.stock.code}`} className="text-muted underline hover:text-ink">세부 구성 →</Link>
              </p>
            ) : hs.leader ? <Hidden note={hs.leader} /> : <Empty>주도주 계산 결과가 없습니다.</Empty>}
          </section>

          <section>
            <H2>속한 테마</H2>
            {d.themes.length === 0 ? <Empty>연결된 테마가 없습니다.</Empty> : (
              <ul className="flex flex-wrap gap-2 text-sm">
                {d.themes.map((t) => (
                  <li key={t.slug}><Link href={`/themes/${t.slug}`} className="inline-block rounded-full border border-line px-3 py-1 hover:border-ink">
                    {t.name} <span className="text-xs text-muted">{RELATION_LABELS[t.relation_type] ?? t.relation_type}</span></Link></li>
                ))}
              </ul>
            )}
          </section>

          <section>
            <H2 aside={<Link href={`/graph?center=stock:${d.stock.code}`} className="text-accent hover:underline">관계도에서 보기 →</Link>}>기업 관계</H2>
            {(d.relations ?? []).length === 0 ? <Empty>승인된 기업 관계가 없습니다.</Empty> : (
              <ul className="divide-y divide-line/60 text-sm">
                {(d.relations ?? []).map((r) => (
                  <li key={r.id} className="py-2">
                    <p>
                      <span className="mr-2 rounded bg-line/50 px-1.5 py-0.5 text-xs">{r.label}</span>
                      {r.direction === "out" ? "→ " : "← "}
                      {r.other.code ? <Link href={`/stocks/${r.other.code}`} className="hover:underline">{r.other.name}</Link> : r.other.name}
                      <span className="ml-1 text-xs text-muted">{r.direction === "out" ? "(이 회사 보고서·확인 기준)" : "(상대 회사 기준)"}</span>
                    </p>
                    {r.evidence.map((ev, j) => (
                      <p key={j} className="mt-1 text-xs leading-5 text-muted">
                        {ev.source_type === "business_report" ? (
                          <>{ev.excerpt ? `“${ev.excerpt}” ` : ev.excerpt_hidden ? "원문 문장은 데이터 이용 권한 확인 후 공개 · " : ""}
                            {ev.rcept_no && <a href={`https://dart.fss.or.kr/dsaf001/main.do?rcpNo=${ev.rcept_no}`} target="_blank" rel="noreferrer" className="underline hover:text-ink">{ev.report_name ?? "사업보고서"}</a>}</>
                        ) : <>관리자 확인: {ev.excerpt}</>}
                      </p>
                    ))}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section>
            <H2 aside={d.report ? `${d.report.report_name} · ${d.report.rcept_date} 공시` : undefined}>사업보고서로 본 회사</H2>
            {d.report ? (
              <div className="space-y-4">
                {d.report.sections.length === 0 && <Empty>추출된 항목이 없습니다.</Empty>}
                {d.report.sections.map((s) => (
                  <article key={s.key}>
                    <h3 className="text-sm font-semibold">{s.label}</h3>
                    <p className="mt-1 whitespace-pre-line text-sm leading-6 text-ink/90">{s.excerpt}{s.truncated ? " …" : ""}</p>
                  </article>
                ))}
                <p className="text-xs"><a href={d.report.url} target="_blank" rel="noreferrer" className="text-muted underline hover:text-ink">OpenDART에서 원문 보기 ↗</a></p>
              </div>
            ) : hs.report ? <Hidden note={hs.report} /> : <Empty>수집된 사업보고서가 없습니다.</Empty>}
          </section>

          {Object.keys(hs).length > 0 && (
            <p className="text-xs text-muted">공개 권한 확인 전이라 숨긴 항목: {Object.keys(hs).map((k) => SECTION_NAMES[k] ?? k).join(", ")}</p>
          )}
        </div>
      )}
    </PublicShell>
  );
}
