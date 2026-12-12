// 공개 화면 전용 API(로그인 불필요). 관리자 토큰을 보내지 않는다.
export async function publicApi<T>(path: string): Promise<T> {
  const res = await fetch(path, { cache: "no-store" });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const b = await res.json();
      if (typeof b.detail === "string") msg = b.detail;
    } catch {
      /* 본문 없음 */
    }
    throw new Error(msg);
  }
  return (await res.json()) as T;
}

export type Blocked = { blocked: true; datasets: string[]; message: string };

export type StoryCard = {
  id: number;
  story_type: string;
  label: string;
  title: string;
  subtitle: string | null;
  summary: string | null;
  data_as_of: string | null;
  confidence: string | null;
  published_at: string | null;
};

export type StoryFull = StoryCard & {
  story: string | null;
  body: {
    confirmed_facts?: { text: string; source_ids: string[] }[];
    interpretations?: { text: string; based_on?: string[] }[];
    possible_causes?: { text: string; certainty: string; evidence: { url: string; title?: string; published_at?: string }[] }[];
    uncertainties?: string[];
    watch_points?: string[];
    related_stocks?: { code: string; name?: string }[];
  };
  sources: { type: string; ref: string | null; url: string | null; title: string | null; published_at: string | null; verified: boolean }[];
};

export type IndexMetrics = {
  index_code: string;
  name: string | null;
  close: number | null;
  change: number | null;
  change_rate: number | null;
  intraday_range_pct: number | null;
  volatility_20d_annualized_pct: number | null;
};

export type StockBrief = { code: string; name: string; close: number | null; change_rate: number | null; trading_value: number; trading_value_display: string | null };

export type MarketMetrics = {
  trade_date: string;
  market: string;
  index: IndexMetrics | null;
  breadth: {
    stocks: number; up: number; down: number; flat: number; up_ratio_pct: number | null; down_ratio_pct: number | null;
    limit_up: number; limit_down: number; median_change_rate: number | null; equal_weighted_change: number | null; cap_weighted_change: number | null;
  };
  trading_value: {
    total: number; total_display: string | null; prev_day_display: string | null; vs_prev_day_pct: number | null;
    avg_20d_display: string | null; vs_avg_20d_ratio: number | null; avg_days_used: number;
  };
  size: { large_cap_change: number | null; small_mid_avg_change: number | null; spread_pp: number | null; definition: string };
  index_contributors: {
    top_positive: { code: string; name: string; change_rate: number | null; contribution_pp: number }[];
    top_negative: { code: string; name: string; change_rate: number | null; contribution_pp: number }[];
    unit: string;
  };
  movers: { top_gainers: StockBrief[]; top_losers: StockBrief[]; top_trading_value: StockBrief[]; filter: string };
  highs_lows: { new_high_52w: number | null; new_low_52w: number | null; eligible: number; note: string };
  sectors: { items: { sector_code: string; name: string | null; stocks: number; cap_weighted_change: number; trading_value_share_pct: number }[] | null; note: string };
  investor_flows: { available: boolean; note: string };
};

export type MarketPublic =
  | Blocked
  | { blocked: false; metrics: MarketMetrics; states: { code: string; label: string }[]; index_hidden: boolean; computed_at: string };

export type MacroItem = { name: string; period: string; value: number; unit: string | null; prev_period?: string | null; prev_value?: number | null; change?: number | null };

export type Home = {
  trade_date: string | null;
  daily_story: StoryCard | null;
  stories: StoryCard[];
  markets: Record<string, MarketPublic>;
  macro: Blocked | { blocked: false; items: Record<string, MacroItem> };
};

export function isBlocked(x: unknown): x is Blocked {
  return !!x && typeof x === "object" && (x as Blocked).blocked === true;
}

export function num(v: number | string | null | undefined, digits = 2): string {
  if (v == null || v === "") return "—";
  const n = typeof v === "string" ? Number(v) : v;
  if (Number.isNaN(n)) return String(v);
  return n.toLocaleString("ko-KR", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function fmtAsOf(v: string | null | undefined): string {
  if (!v) return "—";
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return v;
  return d.toLocaleString("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "long", timeStyle: "short", hour12: false });
}

export function fmtPeriod(p: string): string {
  if (/^\d{8}$/.test(p)) return `${p.slice(0, 4)}.${p.slice(4, 6)}.${p.slice(6)}`;
  if (/^\d{6}$/.test(p)) return `${p.slice(0, 4)}.${p.slice(4)}`;
  return p;
}
