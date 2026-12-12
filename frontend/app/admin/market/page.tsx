"use client";

import { useCallback, useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Row = {
  trade_date: string; market: string; states: string[]; state_labels: string[]; coverage: { priced: number; listed?: number };
  index: { close: number | null; change_rate: number | null } | null;
  breadth: { up: number; down: number; flat: number; cap_weighted_change: number | null };
  trading_value_display: string | null; algorithm_version: string; computed_at: string;
};

export default function MarketAdmin() {
  const [rows, setRows] = useState<Row[]>([]);
  const [date, setDate] = useState("");
  const [detail, setDetail] = useState<unknown>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const load = useCallback(() => {
    api<Row[]>("/api/admin/market/summaries?limit=60").then(setRows).catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  return (
    <div>
      <PageHeader title="시장 분석" desc="저장된 시세·지수·경제지표로 계산한 시장 종합 분석(알고리즘 ms-1). 이 값이 공개 화면과 AI 요청의 근거가 됩니다." />
      <ErrorNote error={error} />
      {notice && <p className="my-3 text-sm text-ok">{notice}</p>}
      <Section title="지금 계산">
        <div className="flex items-end gap-2 text-sm">
          <label className="flex flex-col text-xs text-muted">기준일(비우면 최신 시세일)
            <input type="date" className="rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={date} onChange={(e) => setDate(e.target.value)} />
          </label>
          <Button variant="primary" onClick={async () => {
            setError(null);
            try {
              const r = await api<{ trade_date: string; states: string[] }>("/api/admin/market/summaries", { method: "POST", body: JSON.stringify({ trade_date: date || null }) });
              setNotice(`${r.trade_date} 분석 완료 (상태 신호 ${r.states.length}개)`);
              load();
            } catch (e) {
              setError(e instanceof Error ? e.message : String(e));
            }
          }}>계산</Button>
        </div>
      </Section>
      <Section title="분석 결과">
        <Table head={["기준일", "시장", "지수", "상승/보합/하락", "가중 등락", "거래대금", "상태 신호", "커버리지", "계산"]}>
          {rows.map((r) => (
            <tr key={`${r.trade_date}-${r.market}`}>
              <td><button className="underline" onClick={() => api(`/api/admin/market/summaries/${r.trade_date}`).then(setDetail).catch((e) => setError(e.message))}>{r.trade_date}</button></td>
              <td>{r.market}</td>
              <td className="whitespace-nowrap">{r.index ? `${r.index.close} (${r.index.change_rate}%)` : <span className="text-muted">미수집</span>}</td>
              <td>{r.breadth.up}/{r.breadth.flat}/{r.breadth.down}</td>
              <td>{r.breadth.cap_weighted_change}%</td>
              <td className="whitespace-nowrap">{r.trading_value_display}</td>
              <td className="text-xs">{r.state_labels.join(" · ") || "—"}</td>
              <td className="text-xs">{r.coverage.priced}/{r.coverage.listed ?? "—"}</td>
              <td className="whitespace-nowrap text-xs">{fmtDate(r.computed_at)}</td>
            </tr>
          ))}
          {rows.length === 0 && <tr><td colSpan={9} className="text-center text-muted">분석 결과가 없습니다. 시세 수집 후 계산하세요.</td></tr>}
        </Table>
      </Section>
      {detail != null && (
        <Section title="상세(JSON)" aside={<Button variant="ghost" onClick={() => setDetail(null)}>닫기</Button>}>
          <pre className="max-h-[32rem] overflow-auto bg-white p-3 text-xs">{JSON.stringify(detail, null, 2)}</pre>
        </Section>
      )}
    </div>
  );
}
