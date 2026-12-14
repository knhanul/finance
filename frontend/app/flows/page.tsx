"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { NetBars } from "@/components/leader-charts";
import { AsOfNote } from "@/components/session";
import { BlockedNote, Empty, H2, PublicShell } from "@/components/public";
import { type FlowTable, type FlowsResp, INVESTOR_LABELS, type MarketFlows, fmtKrw, num, publicApi } from "@/lib/public";

const INV = ["foreign", "institution", "individual"] as const;

function Signed({ won, display }: { won: number | null | undefined; display?: string | null }) {
  if (won == null) return <span className="text-muted">—</span>;
  const text = (display ?? fmtKrw(won)).replace("-", "");
  return won >= 0 ? <span className="text-up">▲ {text}</span> : <span className="text-down">▼ {text}</span>;
}

function MarketBlock({ name, m }: { name: string; m: MarketFlows }) {
  return (
    <div className="min-w-0">
      <h3 className="font-serif text-lg font-semibold">{name}</h3>
      {!m.unit ? (
        <p className="mt-2 text-sm text-muted">{m.note}</p>
      ) : (
        <>
          <table className="mt-2 w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>
            <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1 font-medium">투자자</th><th className="py-1 text-right font-medium">당일</th><th className="py-1 text-right font-medium">5일 누적</th><th className="py-1 text-right font-medium">20일 누적</th></tr></thead>
            <tbody>
              {INV.map((k) => (
                <tr key={k} className="border-b border-line/60">
                  <td className="py-1.5">{INVESTOR_LABELS[k]}</td>
                  <td className="py-1.5 text-right"><Signed won={m.today[k].net_value} display={m.today[k].net_value_display} /></td>
                  <td className="py-1.5 text-right">{m.cumulative_5d ? <Signed won={m.cumulative_5d[k].net_value} display={m.cumulative_5d[k].net_value_display} /> : "—"}</td>
                  <td className="py-1.5 text-right">{m.cumulative_20d ? <Signed won={m.cumulative_20d[k].net_value} display={m.cumulative_20d[k].net_value_display} /> : <span className="text-xs text-muted">20일 미만</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {m.series && m.series.length > 1 && (
            <div className="mt-4 grid gap-4 sm:grid-cols-3 [&>*]:min-w-0">
              {INV.map((k) => (
                <NetBars key={k} title={`${INVESTOR_LABELS[k]} 일별 순매수`} format={(v) => fmtKrw(v)}
                  points={m.series!.filter((p) => p[k] != null).map((p) => ({ x: p.trade_date, y: Number(p[k]) }))} />
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}

function StockFlows({ t, title }: { t: FlowTable; title: string }) {
  if (!t.available) return <Empty>{t.note}</Empty>;
  const row = (x: (typeof t.top_buy)[number]) => (
    <tr key={x.code} className="border-b border-line/60">
      <td className="py-1.5">{x.name} <span className="text-xs text-muted">{x.code}</span></td>
      <td className="py-1.5 text-right"><Signed won={x.foreign_institution_est} display={x.foreign_institution_display} /></td>
      <td className="py-1.5 text-right text-xs text-muted">{x.to_market_cap_pct != null ? `${num(x.to_market_cap_pct, 3)}%` : "—"}</td>
      <td className="py-1.5 text-right text-xs text-muted">{x.to_trading_value_pct != null ? `${num(x.to_trading_value_pct, 1)}%` : "—"}</td>
    </tr>
  );
  const head = <thead><tr className="border-b border-line text-left text-xs text-muted"><th className="py-1 font-medium">종목</th><th className="py-1 text-right font-medium">외국인+기관</th><th className="py-1 text-right font-medium">시총 대비</th><th className="py-1 text-right font-medium">거래대금 대비</th></tr></thead>;
  return (
    <div>
      <H2 aside={`${t.window[0]} ~ ${t.window[t.window.length - 1]}`}>{title}</H2>
      <div className="grid gap-8 md:grid-cols-2 [&>*]:min-w-0">
        <div>
          <h3 className="mb-1 text-xs font-medium text-muted">순매수 상위</h3>
          <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>{head}<tbody>{t.top_buy.slice(0, 10).map(row)}</tbody></table>
        </div>
        <div>
          <h3 className="mb-1 text-xs font-medium text-muted">순매도 상위</h3>
          {t.top_sell.length === 0 ? <p className="text-sm text-muted">—</p> : (
            <table className="w-full text-sm" style={{ fontVariantNumeric: "tabular-nums" }}>{head}<tbody>{t.top_sell.slice(0, 10).map(row)}</tbody></table>
          )}
        </div>
      </div>
      {(t.sectors.top_buy.length > 0) && (
        <p className="mt-4 text-sm">
          <span className="text-xs text-muted">업종(외국인+기관 순매수 합): </span>
          {t.sectors.top_buy.map((s) => `${s.name ?? s.sector_code} ${s.foreign_institution_display}`).join(" · ")}
          {t.sectors.top_sell.length > 0 && <> / 순매도 {t.sectors.top_sell.map((s) => `${s.name ?? s.sector_code} ${(s.foreign_institution_display ?? "").replace("-", "")}`).join(" · ")}</>}
        </p>
      )}
      <p className="mt-2 text-xs leading-5 text-muted">{t.method}. {t.coverage_note}.</p>
    </div>
  );
}

export default function FlowsPage() {
  const [d, setD] = useState<FlowsResp | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    publicApi<FlowsResp>("/api/public/flows").then(setD).catch((e) => setError(e.message));
  }, []);
  const ok = d && !d.blocked && d.available ? d : null;
  return (
    <PublicShell active="/flows">
      <h1 className="font-serif text-3xl font-semibold">돈의 흐름</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">
        외국인·기관·개인이 사고판 결과(순매수)를 봅니다. 거래대금이 늘었다는 것은 사고판 양이 함께 늘었다는 뜻이고,
        순매수는 특정 투자자 집단의 거래 결과일 뿐입니다. 어느 쪽도 확인된 &lsquo;자금 이동&rsquo;으로 단정하지 않습니다.
      </p>
      {error && <div className="mt-6"><Empty>{error}</Empty></div>}
      {d?.blocked && <div className="mt-6"><BlockedNote message={d.message} datasets={d.datasets} /></div>}
      {d && !d.blocked && !d.available && <div className="mt-6"><Empty>아직 수집된 투자자 매매동향이 없습니다.</Empty></div>}
      {ok && (
        <div className="mt-8 space-y-12">
          <section>
            <H2 aside={`${ok.trade_date} 기준 · 한국투자증권 Open API`}>시장별 투자자 매매</H2>
            <AsOfNote date={ok.trade_date} />
            {Object.keys(ok.markets).length === 0 ? <Empty>해당일 시장별 매매동향이 없습니다.</Empty> : (
              <div className="grid gap-10 md:grid-cols-2 [&>*]:min-w-0">
                {Object.entries(ok.markets).map(([k, m]) => <MarketBlock key={k} name={k === "KOSPI" ? "코스피" : "코스닥"} m={m} />)}
              </div>
            )}
            {ok.unit.unit && (
              <p className="mt-3 text-xs text-muted">
                금액 단위: 제공처 원값 단위({ok.unit.label}) — {ok.unit.source === "admin" ? "관리자 확인" : "종목별 수량×종가와 비교해 자동 판정"}.
              </p>
            )}
          </section>
          <section><StockFlows t={ok.stocks_5d} title="최근 5거래일 종목별 수급" /></section>
          <section><StockFlows t={ok.stocks_20d} title="최근 20거래일 종목별 수급" /></section>
          <p className="text-sm"><Link href="/leaders" className="border-b border-ink">수급을 포함한 주도주 순위 보기 →</Link></p>
        </div>
      )}
    </PublicShell>
  );
}
