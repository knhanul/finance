"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { fetchMarketSession, kstDate, type MarketSession } from "@/lib/public";

export function useMarketSession(): MarketSession | null {
  const [s, setS] = useState<MarketSession | null>(null);
  useEffect(() => {
    let alive = true;
    fetchMarketSession().then((x) => { if (alive) setS(x); }).catch(() => { /* 세션 정보 없이도 화면은 그대로 */ });
    return () => { alive = false; };
  }, []);
  return s;
}

/** 이 날짜가 현재 거래일보다 앞서면 true(전 거래일 이전 데이터). */
export function isBehind(date: string | null | undefined, s: MarketSession | null): boolean {
  const d = kstDate(date);
  return !!(d && s && d < s.current_trade_date);
}

/**
 * 확정(일봉) 데이터가 현재 거래일보다 늦을 때 붙이는 안내.
 * 공공데이터 일봉은 다음 영업일 오후에 들어오므로, 장중·장 마감 직후에는 전 거래일 확정 기준일 수밖에 없다.
 */
export function AsOfNote({ date }: { date: string | null | undefined }) {
  const s = useMarketSession();
  if (!s || !isBehind(date, s)) return null;
  const d = kstDate(date);
  const day = s.current_trade_date === s.today ? "오늘" : "최근 거래일";
  return (
    <p className="mb-3 rounded border border-line bg-white px-3 py-2 text-xs leading-5 text-muted">
      <span className="font-semibold text-ink">{d} 기준</span>입니다. {day}({s.current_trade_date}) 확정 데이터는 다음 영업일 오후에 반영됩니다.
      {" "}{day} {s.phase === "open" ? "장중 " : ""}흐름은 <Link href="/" className="border-b border-ink text-ink">투자 레이더</Link>와{" "}
      <Link href="/market" className="border-b border-ink text-ink">시장의 흐름</Link>의 장중 분봉에서 볼 수 있습니다.
    </p>
  );
}
