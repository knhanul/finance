"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api } from "@/lib/api";

type StockRow = {
  id: number;
  short_code: string;
  isin: string;
  name: string;
  market: string | null;
  security_type: string;
  status: string;
  is_suspended: boolean | null;
  is_administrative: boolean | null;
  listing_date: string | null;
  dart_corp_code: string | null;
  source_seen: Record<string, string>;
};
type PriceRow = {
  trade_date: string;
  provider_code: string;
  adjusted: boolean;
  open: string | null;
  high: string | null;
  low: string | null;
  close: string | null;
  change: string | null;
  volume: number | null;
  trading_value: string | null;
  quality_status: string;
};

const num = (v: string | number | null) => (v == null ? "—" : Number(v).toLocaleString("ko-KR"));

function Change({ v }: { v: string | null }) {
  if (v == null) return <>—</>;
  const n = Number(v);
  if (n > 0) return <span className="text-up">▲ {n.toLocaleString()}</span>;
  if (n < 0) return <span className="text-down">▼ {Math.abs(n).toLocaleString()}</span>;
  return <span className="text-muted">— 0</span>;
}

export default function StocksPage() {
  const [q, setQ] = useState("");
  const [market, setMarket] = useState("");
  const [data, setData] = useState<{ total: number; items: StockRow[] }>({ total: 0, items: [] });
  const [selected, setSelected] = useState<StockRow | null>(null);
  const [prices, setPrices] = useState<PriceRow[]>([]);
  const [error, setError] = useState<string | null>(null);

  const search = useCallback(() => {
    const p = new URLSearchParams({ limit: "100" });
    if (q) p.set("q", q);
    if (market) p.set("market", market);
    api<{ total: number; items: StockRow[] }>(`/api/admin/stocks?${p}`).then(setData).catch((e) => setError(e.message));
  }, [q, market]);

  useEffect(() => {
    search();
  }, [market]);

  function open(s: StockRow) {
    setSelected(s);
    api<{ items: PriceRow[] }>(`/api/admin/stocks/${s.short_code}/prices`)
      .then((r) => setPrices(r.items))
      .catch((e) => setError(e.message));
  }

  return (
    <>
      <PageHeader title="종목 마스터" desc="공공데이터 KRX 상장종목정보, KIS 종목 마스터, OpenDART 고유번호를 결합한 종목 목록입니다." />
      <ErrorNote error={error} />
      <form
        className="mb-4 flex flex-wrap gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          search();
        }}
      >
        <input className="rounded border border-line bg-white px-3 py-1.5 text-sm" placeholder="종목명 · 코드 · ISIN" value={q} onChange={(e) => setQ(e.target.value)} />
        <select className="rounded border border-line bg-white px-2 py-1.5 text-sm" value={market} onChange={(e) => setMarket(e.target.value)}>
          <option value="">전체 시장</option>
          <option value="KOSPI">KOSPI</option>
          <option value="KOSDAQ">KOSDAQ</option>
          <option value="KONEX">KONEX</option>
        </select>
        <Button type="submit">검색</Button>
        <span className="self-center text-sm text-muted">{data.total.toLocaleString()}건</span>
      </form>

      <div className="grid grid-cols-1 gap-8 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] [&>*]:min-w-0">
        <Section title="종목">
          <Table head={["코드", "종목명", "시장", "구분", "상태", "DART"]}>
            {data.items.map((s) => (
              <tr key={s.id} onClick={() => open(s)} className={`cursor-pointer hover:bg-paper ${selected?.id === s.id ? "bg-paper" : ""}`}>
                <td className="font-mono text-xs">{s.short_code}</td>
                <td>
                  {s.name}
                  {s.is_suspended && <Badge tone="warn">거래정지</Badge>}
                  {s.is_administrative && <Badge tone="error">관리</Badge>}
                </td>
                <td className="text-xs">{s.market}</td>
                <td className="text-xs">{s.security_type}</td>
                <td className="text-xs">{s.status}</td>
                <td className="font-mono text-xs text-muted">{s.dart_corp_code ?? "—"}</td>
              </tr>
            ))}
          </Table>
          {data.items.length === 0 && <p className="py-6 text-center text-sm text-muted">수집된 종목이 없습니다.</p>}
        </Section>

        <Section title={selected ? `${selected.name} (${selected.short_code}) 일별 시세 · 최근 90일` : "일별 시세"}>
          {selected ? (
            <>
              <p className="mb-2 text-xs text-muted">
                ISIN {selected.isin} · 상장일 {selected.listing_date ?? "—"} · 출처 {Object.entries(selected.source_seen).map(([k, v]) => `${k}(${v})`).join(", ")}
              </p>
              <Table head={["일자", "출처", "시가", "고가", "저가", "종가", "전일대비", "거래량", "검증"]}>
                {prices.map((p) => (
                  <tr key={`${p.trade_date}-${p.provider_code}-${p.adjusted}`}>
                    <td className="whitespace-nowrap tabular-nums">{p.trade_date}</td>
                    <td className="text-xs">{p.provider_code}{p.adjusted ? "·수정" : ""}</td>
                    <td className="text-right tabular-nums">{num(p.open)}</td>
                    <td className="text-right tabular-nums">{num(p.high)}</td>
                    <td className="text-right tabular-nums">{num(p.low)}</td>
                    <td className="text-right font-medium tabular-nums">{num(p.close)}</td>
                    <td className="text-right tabular-nums"><Change v={p.change} /></td>
                    <td className="text-right tabular-nums">{num(p.volume)}</td>
                    <td className="text-xs">{p.quality_status}</td>
                  </tr>
                ))}
              </Table>
              {prices.length === 0 && <p className="py-6 text-center text-sm text-muted">수집된 시세가 없습니다.</p>}
            </>
          ) : (
            <p className="text-sm text-muted">왼쪽 목록에서 종목을 선택하세요.</p>
          )}
        </Section>
      </div>
    </>
  );
}
