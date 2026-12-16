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
  /** 오늘의 금융 이야기 묶음만: intraday(장중 잠정) · close(장 마감 잠정) · confirmed(확정) */
  state?: "intraday" | "close" | "confirmed" | null;
  /** 화면 표시용 기준·상태. 예: "11:00 기준 장중", "장 마감 잠정", "확정" */
  basis_label?: string | null;
  /** 자동 검증에 걸린 채 게시된 이야기(본문 아래 「주의」 표시) */
  has_caution?: boolean;
};

export type StoryFull = StoryCard & {
  /** 같은 날짜에 더 나중 기준(또는 확정) 이야기가 공개됐으면 그 이야기 */
  replaced_by?: { id: number; title: string; story_type: string; basis_label: string | null } | null;
  /** 자동 검증에서 확인되지 않은 부분(독자용 문장). 없으면 빈 목록 */
  caution?: string[];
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
    /** 장중 현재가 버전: 분봉 추정 거래대금, 지금까지 20일 평균의 몇 %인지 */
    estimated?: boolean; so_far_vs_avg_20d_pct?: number | null;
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
  investor_flows: MarketFlows | { available: false; note?: string; hidden?: boolean };
};

export type FlowAmount = { net_value: number | null; net_value_display: string | null; net_value_raw: number | null; net_qty?: number | null };
export type MarketFlows = {
  available: true;
  trade_date: string;
  today: Record<"foreign" | "institution" | "individual", FlowAmount>;
  cumulative_5d: Record<"foreign" | "institution" | "individual", FlowAmount> | null;
  cumulative_20d: Record<"foreign" | "institution" | "individual", FlowAmount> | null;
  series?: ({ trade_date: string } & Record<string, number | null | string>)[];
  unit: string | null;
  unit_label: string | null;
  unit_source?: string | null;
  note: string | null;
  caution?: string;
};

export const INVESTOR_LABELS: Record<string, string> = { foreign: "외국인", institution: "기관", individual: "개인" };

export type LeaderItem = {
  code: string; name: string; market: string; size_bucket: string; score: number | null; coverage_pct: number;
  rank_all: number | null; rank_market: number | null; rank_size: number | null; labels: string[];
  relative_pp: number | null; stock_return_pct: number | null; trading_value_avg_display: string | null;
  sector_name: string | null; ref_rank?: number | null; rank_change?: number | null;
};
export type LeaderEvent = {
  trade_date: string; period: number; event_type: string; label: string; code?: string; name?: string;
  rank?: number | null; ref_rank?: number | null; new_codes?: string[]; exited_codes?: string[];
};
export type Rotation = {
  available: boolean; from?: string; to?: string; top_n?: number; turnover_pct?: number | null; note?: string;
  entered?: { code: string; name: string; rank: number | null }[];
  exited?: { code: string; name: string; rank: number | null }[];
  stayed?: { code: string; name: string; rank: number | null }[];
};
export type LeadersResp =
  | Blocked
  | { blocked: false; available: false; period: number }
  | {
      blocked: false; available: true; trade_date: string; period: number; periods: number[]; items: LeaderItem[];
      ref_date: string | null; universe: number; ranked: number; datasets: string[];
      weights: Record<string, number>; top_n: number; version: string;
      benchmarks: Record<string, { return_pct: number | null; source: string; note?: string }> | null;
      rotation: Rotation; history: { period: number; dates: string[]; series: { code: string; name: string; points: { date: string; rank: number | null; score: number | null }[] }[] };
      sectors: { sector: string; leaders: LeaderItem[]; best_rank: number }[];
      events: LeaderEvent[]; labels: Record<string, string>; component_labels: Record<string, string>;
      stories: StoryCard[];
    };

export type FlowStock = {
  code: string; name: string; market: string; foreign_est: number; institution_est: number; individual_est: number;
  foreign_institution_est: number; foreign_institution_display: string | null; to_market_cap_pct: number | null; to_trading_value_pct: number | null;
};
export type FlowTable =
  | { available: false; note: string }
  | {
      available: true; period_days: number; window: string[]; stocks: number; top_buy: FlowStock[]; top_sell: FlowStock[];
      sectors: { top_buy: { sector_code: string; name: string | null; stocks: number; foreign_institution_est: number; foreign_institution_display: string | null }[]; top_sell: { sector_code: string; name: string | null; stocks: number; foreign_institution_est: number; foreign_institution_display: string | null }[] };
      method: string; coverage_note: string;
    };
export type FlowsResp =
  | Blocked
  | { blocked: false; available: false }
  | {
      blocked: false; available: true; trade_date: string; stock_base_date: string;
      unit: { unit: string | null; source: string | null; label: string | null };
      markets: Record<string, MarketFlows>; stocks_5d: FlowTable; stocks_20d: FlowTable; note: string;
    };

/** 원 → '1조 2,345억원' (백엔드 fmt_krw 와 같은 규칙) */
export function fmtKrw(won: number | null | undefined): string {
  if (won == null) return "—";
  const eok = Math.round(won / 100_000_000);
  const jo = Math.floor(Math.abs(eok) / 10_000);
  const rest = Math.abs(eok) % 10_000;
  const sign = eok < 0 ? "-" : "";
  if (jo && rest) return `${sign}${jo}조 ${rest.toLocaleString("ko-KR")}억원`;
  if (jo) return `${sign}${jo}조원`;
  return `${sign}${rest.toLocaleString("ko-KR")}억원`;
}

export type MarketPublic =
  | Blocked
  | {
      blocked: false; metrics: MarketMetrics; states: { code: string; label: string }[]; index_hidden: boolean; computed_at: string;
      live?: LiveBasis & { notes: string[] };
    };

/** 장중·장 마감 잠정 기준(토스 1분봉 스냅샷). label: "11:02 기준 장중"(· 갱신 지연) | "장 마감 집계 중" | "장 마감 잠정" | "15:20 마지막 집계" */
export type LiveBasis = { state: "intraday" | "close"; label: string; as_of: string | null };

export type LiveLeadersResp =
  | Blocked
  | { blocked: false; available: false; period: number }
  | {
      blocked: false; available: true; live: LiveBasis; trade_date: string; confirmed_date: string; period: number;
      gap_dates: string[]; top_n: number; notes: string[];
      items: { code: string; name: string; market: string; rank_all: number; score: number | null; relative_pp: number | null;
        stock_return_pct: number | null; labels: string[]; confirmed_rank: number | null }[];
    };

export type LiveThemesResp =
  | Blocked
  | { blocked: false; available: false }
  | {
      blocked: false; available: true; live: LiveBasis; trade_date: string; confirmed_date: string; period: number;
      gap_dates: string[]; notes: string[];
      hot: { id: number; slug: string; name: string; rank: number; score: number | null; confirmed_rank: number | null;
        lifecycle: string | null; lifecycle_label: string | null; return_pct: number | null; up_ratio: number | null; member_count: number }[];
    };

export type MacroItem = { name: string; period: string; value: number; unit: string | null; prev_period?: string | null; prev_value?: number | null; change?: number | null };

export type Home = {
  trade_date: string | null;
  /** 시장 기상도를 장중 현재가로 계산했을 때만 있음(없으면 확정 데이터) */
  market_live: (LiveBasis & { trade_date: string; confirmed_date: string | null; notes: string[] }) | null;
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

// ── 테마(v0.4) ──
export type ThemeBrief = {
  id: number; slug: string; name: string; level: number; status: string; lifecycle: string | null; lifecycle_label: string | null;
  score: number | null; rank: number | null; coverage: number | null; delta: number | null; return_pct: number | null;
  up_ratio: number | null; member_count: number | null;
};
export type ThemeLabels = { components: Record<string, string>; lifecycle: Record<string, string>; unavailable: Record<string, string> };
export type ThemesResp =
  | Blocked
  | { blocked: false; available: false }
  | {
      blocked: false; available: true; trade_date: string; hot: ThemeBrief[]; rising: ThemeBrief[]; declining: ThemeBrief[];
      new: ThemeBrief[]; historical: ThemeBrief[]; total_scored: number; datasets: string[];
      lifecycle_changes: { slug: string; name: string; from: string | null; to: string | null; from_label: string | null; to_label: string | null; score: number | null }[];
      graph: { nodes: { id: number; slug: string; name: string; score: number | null }[]; edges: { a: number; b: number; type: string; shared: number }[] };
      labels: ThemeLabels; stories: StoryCard[];
    };
export type ThemeMember = {
  code: string; name: string; market: string | null; relation_type: string; relevance_score: number | null; rationale: string | null;
  return_pct: number | null; rel_pct: number | null; trading_value: number | null;
  evidence: { source_type: string; excerpt: string; url: string | null; source_date: string | null; section: string | null }[];
};
export type ThemeDetail = {
  blocked: false; scores_hidden: boolean; evidence_hidden: boolean; hidden_datasets?: string[];
  theme: { id: number; slug: string; name: string; level: number; status: string; description: string | null; keywords: string[];
    parent: { slug: string; name: string } | null; children: { slug: string; name: string }[] };
  score: null | { trade_date: string; score: number | null; rank: number | null; coverage: number; components: Record<string, number>;
    applied_weights: Record<string, number>; lifecycle: string | null; lifecycle_label: string | null; datasets: string[];
    metrics: { return_pct?: number | null; rel_return_pct?: number | null; tv_ratio?: number | null; up_ratio?: number | null;
      trading_value_text?: string | null; members_total?: number; members_priced?: number; members_with_flows?: number;
      missing?: Record<string, string>; benchmark?: string } };
  history: { trade_date: string; score: number | null; rank: number | null }[];
  members: ThemeMember[]; related: { slug: string; name: string; type: string }[];
  lifecycle_history: { trade_date: string; from: string | null; to: string | null; to_label: string | null; score: number | null }[];
  labels: ThemeLabels; stories: StoryCard[];
};
export const RELATION_LABELS: Record<string, string> = {
  direct: "직접 사업", indirect: "간접 사업", new_business: "신규 사업 추진", market_expectation: "시장 기대", unverified: "검증 전",
};

// ── 숨은 상승주·기업 상세(v0.5) ──
export type MetricDef = { label: string; unit: string; fmt?: string };
export type HiddenLabels = {
  types: Record<string, string>; metrics: Record<string, MetricDef>; unavailable_types: Record<string, string>;
  weights: Record<string, string>; flow_metrics: string[]; fin_metrics: string[];
};
export type Cond = { min?: number; max?: number; eq?: boolean; allow_null?: boolean };
export type HiddenItem = {
  code: string; name: string; market: string | null; score: number | null; coverage_pct: number; types: string[]; new_types: string[];
  reasons: Record<string, string[]>; metrics: Record<string, number | boolean | null>; matched?: string[];
};
export type BacktestBrief = {
  id: number; start: string; end: string; created_at: string | null; datasets: string[];
  horizons: Record<string, { n: number; avg: number | null; median: number | null; avg_excess: number | null; hit_rate: number | null; win_rate: number | null; worst: number | null; pending: number; ended_early: number }>;
};
export type HiddenResp =
  | Blocked
  | { blocked: false; available: false; labels: HiddenLabels }
  | {
      blocked: false; available: true; trade_date: string; type: string | null; total: number; items: HiddenItem[];
      universe: number | null; counts: Record<string, number>; new: Record<string, number>; labels: HiddenLabels;
      default_conditions: Record<string, Record<string, Cond>>; backtests: Record<string, BacktestBrief>; stories: StoryCard[];
    };

export type FinQuarter = { year: number; quarter: number; label: string; rcept_date: string } & Record<string, number | string | null>;
export type CompanyDetail = {
  blocked: false;
  stock: { code: string; name: string; market: string | null; security_type: string; security_label: string | null; status: string;
    listing_date: string | null; is_suspended: boolean | null; is_administrative: boolean | null };
  company: null | { name: string; name_eng: string | null; ceo_name: string | null; est_date: string | null; acc_month: string | null; homepage: string | null; induty_code: string | null };
  price: null | { trade_date: string; close: number | null; change_rate: number | null; market_cap: number | null; market_cap_display: string | null;
    avg_tv_20_display: string | null; high: number | null; low: number | null; series: { date: string; close: number | null }[]; note: string };
  financials: null | { fs_label: string; other_fs: string[]; quarters: FinQuarter[]; annual: (Record<string, number | string | null> & { year: number })[];
    metrics: Record<string, number | string | boolean | string[] | null> | null; labels: Record<string, string>; datasets: string[] };
  leader: null | { trade_date: string; period: number; score: number | null; rank_all: number | null; ranked: number | null; label_names: string[] };
  hidden: null | { trade_date: string; score: number | null; coverage_pct: number | null; types: string[]; reasons: Record<string, string[]>;
    metrics: Record<string, number | boolean | null>; history: { trade_date: string; types: string[]; score: number | null }[] };
  themes: { slug: string; name: string; relation_type: string; relevance_score: number | null }[];
  relations?: {
    id: number; relation_type: string; label: string; direction: "out" | "in";
    other: { company_id: number; name: string | null; code: string | null };
    evidence: { source_type: string; excerpt: string | null; excerpt_hidden?: boolean; rcept_no?: string; report_name?: string }[];
  }[];
  report: null | { rcept_no: string; report_name: string; rcept_date: string; url: string; sections: { key: string; label: string; excerpt: string; truncated: boolean }[] };
  hidden_sections: Record<string, string[]>;
  labels: { hidden_types: Record<string, string>; hidden_metrics: Record<string, MetricDef>; leader: Record<string, string> };
};

/** 지표 값 표시(단위·형식 규칙은 백엔드 hidden.METRICS 와 같다). */
export function fmtMetric(v: number | boolean | null | undefined, def: MetricDef | undefined): string {
  if (v == null) return "—";
  if (typeof v === "boolean" || def?.fmt === "bool") return v ? "예" : "아니오";
  const unit = def?.unit ?? "";
  if (def?.fmt === "krw") return fmtKrw(v);
  if (def?.fmt === "ratio") return `${num(v * 100, 0)}%`;
  if (unit === "%" || unit === "%p") return `${num(v, Math.abs(v) < 1 ? 2 : 1)}${unit}`;
  if (unit === "위" || unit === "회") return `${v}${unit}`;
  if (unit === "배") return `${num(v, 2)}배`;
  return num(v, 2);
}

// ── 현재 거래 세션(공개 화면 기본 기준일) ──
export type MarketSession = {
  now: string; today: string; phase: "pre" | "open" | "closed" | "holiday"; phase_label: string; is_open_day: boolean;
  current_trade_date: string; confirmed_date: string | null; confirmed_is_current: boolean;
};

let sessionCache: { at: number; p: Promise<MarketSession> } | null = null;
/** 현재 세션 정보. 한 화면에서 여러 번 불러도 1분 안에는 한 번만 요청한다. */
export function fetchMarketSession(): Promise<MarketSession> {
  const now = Date.now();
  if (!sessionCache || now - sessionCache.at > 60_000) {
    const p = publicApi<MarketSession>("/api/public/session");
    p.catch(() => { sessionCache = null; });
    sessionCache = { at: now, p };
  }
  return sessionCache.p;
}

/** 'YYYY-MM-DD' 또는 ISO 시각에서 KST 날짜(YYYY-MM-DD)를 뽑는다. */
export function kstDate(v: string | null | undefined): string | null {
  if (!v) return null;
  if (/^\d{4}-\d{2}-\d{2}$/.test(v)) return v;
  const d = new Date(v);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleDateString("sv-SE", { timeZone: "Asia/Seoul" });
}
