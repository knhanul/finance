"""v0.5 ① 재무 수집·지표(요구사항 6.6).

수집: OpenDART 다중회사 주요계정(fnlttMultiAcnt, 100개사/호출) + 선택적으로 전체 재무제표(현금흐름).
- 연결(CFS)·별도(OFS)를 구분해 저장하고, 지표는 연결이 있으면 연결, 없으면 별도를 쓴다(사용한 구분을 함께 표시).
- 손익은 누적(YTD) 값만으로 분기 단독 값을 만든다: Q1=1분기 누적, Q2=반기 누적−Q1 누적, Q3=3분기 누적−반기 누적,
  Q4=연간−3분기 누적. 분기 값과 누적 값을 섞지 않는다. 앞 분기 누적이 없으면 그 분기 단독 값은 비워 둔다.
- 금액은 원 단위 정수로 표준화한다(통화가 KRW 가 아니면 지표 계산에서 제외).
- 시점 기준: 접수일(rcept_no 앞 8자리) ≤ 기준일인 보고서만 쓴다. 정정 보고서는 새 행으로 남겨
  정정 이전 날짜에는 정정 전 수치를 쓴다(처음 수집이 정정 이후라면 정정본 접수일부터만 쓰인다).

⚠ OpenDART 응답 구조(thstrm_amount·thstrm_add_amount 의미, 계정명)는 공식 개발가이드 기준이며
   이 개발 환경에서는 실제 응답을 확인하지 못했다.
"""

from __future__ import annotations

import calendar
import logging
import re
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import Company, FinancialStatement, Stock
from app.providers.base import AuthError, NotConfiguredError, QuotaExceededError
from app.services.market import _r, fmt_krw

log = logging.getLogger(__name__)

DS_FINANCIALS = "dart/financial_statements"
REPORTS = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
REPORT_LABELS = {"11013": "1분기보고서", "11012": "반기보고서", "11014": "3분기보고서", "11011": "사업보고서"}
FLOW_KEYS = ("revenue", "operating_income", "pretax_income", "net_income", "ocf", "capex", "dividends_paid")
STOCK_KEYS = ("current_assets", "noncurrent_assets", "total_assets", "current_liabilities", "noncurrent_liabilities",
              "total_liabilities", "capital", "retained_earnings", "total_equity")
ACCOUNT_LABELS = {
    "revenue": "매출액", "operating_income": "영업이익", "pretax_income": "법인세차감전순이익",
    "net_income": "당기순이익",
    "current_assets": "유동자산", "noncurrent_assets": "비유동자산", "total_assets": "자산총계",
    "current_liabilities": "유동부채", "noncurrent_liabilities": "비유동부채", "total_liabilities": "부채총계",
    "capital": "자본금", "retained_earnings": "이익잉여금", "total_equity": "자본총계",
    "ocf": "영업활동현금흐름", "capex": "유형자산 취득", "dividends_paid": "배당금 지급",
}


def _norm(name: str) -> str:
    return re.sub(r"[\s·ㆍ\[\]]", "", name or "")


_NAMES: dict[str, str] = {}
for key, names in {
    "revenue": ["매출액", "수익(매출액)", "영업수익", "매출", "매출액(수익)"],
    "operating_income": ["영업이익", "영업이익(손실)", "영업손익"],
    "pretax_income": ["법인세차감전순이익", "법인세비용차감전순이익", "법인세차감전순이익(손실)",
                      "법인세비용차감전순이익(손실)"],
    "net_income": ["당기순이익", "당기순이익(손실)", "분기순이익", "분기순이익(손실)", "반기순이익",
                   "반기순이익(손실)"],
    "current_assets": ["유동자산"], "noncurrent_assets": ["비유동자산"], "total_assets": ["자산총계"],
    "current_liabilities": ["유동부채"], "noncurrent_liabilities": ["비유동부채"], "total_liabilities": ["부채총계"],
    "capital": ["자본금"], "retained_earnings": ["이익잉여금", "이익잉여금(결손금)"], "total_equity": ["자본총계"],
}.items():
    for n in names:
        _NAMES[_norm(n)] = key
_CF_IDS = {
    "ifrs-full_CashFlowsFromUsedInOperatingActivities": "ocf",
    "ifrs-full_PurchaseOfPropertyPlantAndEquipment": "capex",
    "ifrs-full_DividendsPaidClassifiedAsFinancingActivities": "dividends_paid",
    "ifrs-full_DividendsPaid": "dividends_paid",
}
_CF_NAMES = {_norm("영업활동현금흐름"): "ocf", _norm("영업활동으로인한현금흐름"): "ocf",
             _norm("유형자산의취득"): "capex", _norm("배당금의지급"): "dividends_paid",
             _norm("배당금지급"): "dividends_paid"}


def parse_amount(v: Any) -> int | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if s in ("", "-"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    try:
        n = int(float(s))
    except ValueError:
        return None
    return -n if neg else n


def rcept_date(rcept_no: str) -> date | None:
    try:
        return date(int(rcept_no[:4]), int(rcept_no[4:6]), int(rcept_no[6:8]))
    except (ValueError, TypeError):
        return None


def period_end(year: int, quarter: int, acc_month: str | None) -> date | None:
    if acc_month not in (None, "", "12"):
        return None  # 12월 결산이 아닌 기업은 분기 말일을 추정하지 않는다
    m = quarter * 3
    return date(year, m, calendar.monthrange(year, m)[1])


def accounts_from_rows(rows: list[dict[str, Any]], quarter: int) -> dict[str, dict[str, Any]]:
    """주요계정 행 → 표준키. 누적값: thstrm_add_amount, 없으면 사업보고서·1분기·재무상태표는 당기값."""
    out: dict[str, dict[str, Any]] = {}
    for r in sorted(rows, key=lambda x: int(x.get("ord") or 0)):
        key = _NAMES.get(_norm(r.get("account_nm", "")))
        if key is None or key in out:
            continue
        amount = parse_amount(r.get("thstrm_amount"))
        add = parse_amount(r.get("thstrm_add_amount"))
        sj = r.get("sj_div")
        cum = add if add is not None else (amount if quarter in (1, 4) or sj == "BS" or key in STOCK_KEYS else None)
        out[key] = {"name": r.get("account_nm"), "amount": amount, "cum": cum,
                    "prev": parse_amount(r.get("frmtrm_amount")), "sj": sj}
    return out


def cashflow_from_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """전체 재무제표 현금흐름표 행 → 누적(YTD) 값(현금흐름표 당기 금액은 누적으로 공시된다)."""
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r.get("sj_div") != "CF":
            continue
        key = _CF_IDS.get(r.get("account_id", "")) or _CF_NAMES.get(_norm(r.get("account_nm", "")))
        if key is None or key in out:
            continue
        amt = parse_amount(r.get("thstrm_amount"))
        out[key] = {"name": r.get("account_nm"), "amount": amt, "cum": amt,
                    "prev": parse_amount(r.get("frmtrm_amount")), "sj": "CF"}
    return out


# ── 수집 ───────────────────────────────────────────────────────
def _targets(session: Session, codes: list[str] | None, limit: int | None) -> list[tuple[Company, str]]:
    q = (select(Company, Stock.short_code).join(Stock, Stock.company_id == Company.id)
         .where(Company.dart_corp_code.is_not(None), Stock.status == "listed", Stock.security_type == "stock")
         .order_by(Stock.short_code))
    if codes:
        q = q.where(Stock.short_code.in_(codes))
    seen, out = set(), []
    for comp, code in session.execute(q):
        if comp.id not in seen:
            seen.add(comp.id)
            out.append((comp, code))
    return out[:limit] if limit else out


def _store(session: Session, comp: Company, year: int, reprt_code: str, fs_div: str, rcept_no: str,
           accounts: dict[str, Any], currency: str | None, source: str) -> bool:
    exists = session.scalar(select(FinancialStatement.id).where(
        FinancialStatement.company_id == comp.id, FinancialStatement.bsns_year == year,
        FinancialStatement.reprt_code == reprt_code, FinancialStatement.fs_div == fs_div,
        FinancialStatement.rcept_no == rcept_no))
    if exists:
        return False
    rd = rcept_date(rcept_no)
    if rd is None or not accounts:
        return False
    q = REPORTS[reprt_code]
    session.add(FinancialStatement(company_id=comp.id, corp_code=comp.dart_corp_code, bsns_year=year,
                                   reprt_code=reprt_code, quarter=q, fs_div=fs_div, rcept_no=rcept_no, rcept_date=rd,
                                   period_end=period_end(year, q, comp.acc_month), currency=currency,
                                   accounts=accounts, source=source))
    return True


def collect_financials(session: Session, provider, *, years: list[int], reprt_codes: list[str] | None = None,
                       codes: list[str] | None = None, limit: int | None = None,
                       with_cashflow: bool = False) -> dict[str, Any]:
    reprt_codes = reprt_codes or list(REPORTS)
    if any(rc not in REPORTS for rc in reprt_codes):
        raise ValueError(f"reprt_code 는 {', '.join(REPORTS)}")
    targets = _targets(session, codes, limit)
    by_corp = {c.dart_corp_code: c for c, _ in targets}
    stats = {"companies": len(targets), "calls": 0, "stored": 0, "unchanged": 0, "no_data": 0, "cashflow": 0}
    corps = list(by_corp)
    try:
        for year in years:
            for rc in reprt_codes:
                for i in range(0, len(corps), 100):
                    batch = corps[i:i + 100]
                    rows = provider.multi_accounts(batch, year, rc)
                    stats["calls"] += 1
                    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
                    for r in rows:
                        groups[(r.get("corp_code", ""), r.get("fs_div") or "CFS", r.get("rcept_no", ""))].append(r)
                    got = {k[0] for k in groups}
                    stats["no_data"] += sum(1 for c in batch if c not in got)
                    for (corp, fs_div, rno), grp in groups.items():
                        comp = by_corp.get(corp)
                        if comp is None or fs_div not in ("CFS", "OFS"):
                            continue
                        acc = accounts_from_rows(grp, REPORTS[rc])
                        if _store(session, comp, year, rc, fs_div, rno, acc, grp[0].get("currency"), "multi_acnt"):
                            stats["stored"] += 1
                        else:
                            stats["unchanged"] += 1
                    session.commit()
                    if with_cashflow:
                        stats["cashflow"] += _collect_cashflow(session, provider, [by_corp[c] for c in got
                                                                                    if c in by_corp], year, rc)
                        stats["calls"] += len(got)
    except QuotaExceededError as e:
        session.commit()
        stats["stopped"] = f"호출 한도 초과: {e}"
    except (AuthError, NotConfiguredError) as e:
        session.rollback()
        stats["stopped"] = f"인증 오류: {e}"
    log.info("financials collected: %s", {k: v for k, v in stats.items() if k != "stopped"})
    return stats


def _collect_cashflow(session: Session, provider, comps: list[Company], year: int, rc: str) -> int:
    n = 0
    for comp in comps:
        for fs_div in ("CFS", "OFS"):
            st = session.scalar(select(FinancialStatement).where(
                FinancialStatement.company_id == comp.id, FinancialStatement.bsns_year == year,
                FinancialStatement.reprt_code == rc, FinancialStatement.fs_div == fs_div)
                .order_by(FinancialStatement.rcept_date.desc()).limit(1))
            if st is None or "ocf" in st.accounts:
                continue
            cf = cashflow_from_rows(provider.full_statements(comp.dart_corp_code, year, rc, fs_div))
            if cf:
                st.accounts = {**st.accounts, **cf}
                n += 1
            break  # 연결이 있으면 연결만
    session.commit()
    return n


# ── 시점 기준 조회 ─────────────────────────────────────────────
def statements_as_of(session: Session, company_ids: list[int] | None, as_of: date | None
                     ) -> dict[int, dict[str, dict[tuple[int, int], FinancialStatement]]]:
    """{company_id: {fs_div: {(year, quarter): 그 시점에 공개돼 있던 최신 보고서}}}"""
    q = select(FinancialStatement)
    if company_ids is not None:
        q = q.where(FinancialStatement.company_id.in_(company_ids))
    if as_of is not None:
        q = q.where(FinancialStatement.rcept_date <= as_of)
    out: dict[int, dict[str, dict[tuple[int, int], FinancialStatement]]] = defaultdict(lambda: defaultdict(dict))
    for st in session.scalars(q.order_by(FinancialStatement.rcept_date, FinancialStatement.id)):
        out[st.company_id][st.fs_div][(st.bsns_year, st.quarter)] = st  # 접수일 순 → 마지막(최신 정정)이 남는다
    return out


def quarterly_series(stmts: dict[tuple[int, int], FinancialStatement]) -> list[dict[str, Any]]:
    """분기별 표준 값: 손익·현금흐름은 누적 차이로 만든 분기 단독(q_*)과 누적(cum_*), 재무상태는 분기말 값."""
    out = []
    for (y, q) in sorted(stmts):
        st = stmts[(y, q)]
        if (st.currency or "KRW") != "KRW":
            continue
        row: dict[str, Any] = {"year": y, "quarter": q, "label": f"{y} {q}Q" if q < 4 else f"{y} 4Q",
                               "rcept_no": st.rcept_no, "rcept_date": st.rcept_date.isoformat(),
                               "period_end": st.period_end.isoformat() if st.period_end else None}
        prev = stmts.get((y, q - 1)) if q > 1 else None
        for k in FLOW_KEYS:
            cum = (st.accounts.get(k) or {}).get("cum")
            row[f"cum_{k}"] = cum
            if q == 1:
                row[f"q_{k}"] = cum
            else:
                pc = (prev.accounts.get(k) or {}).get("cum") if prev else None
                row[f"q_{k}"] = cum - pc if cum is not None and pc is not None else None
        for k in STOCK_KEYS:
            row[k] = (st.accounts.get(k) or {}).get("amount")
        out.append(row)
    return out


def pick_fs(by_fs: dict[str, dict[tuple[int, int], FinancialStatement]]) -> str | None:
    """연결이 있으면 연결(가장 최근 보고서 기준), 없으면 별도."""
    if not by_fs:
        return None
    latest = {fs: max(v) for fs, v in by_fs.items() if v}
    if "CFS" in latest and latest["CFS"] >= latest.get("OFS", (0, 0)):
        return "CFS"
    return "OFS" if "OFS" in latest else None


def _idx(y: int, q: int) -> int:
    return y * 4 + q


def _sum_q(series: dict[int, dict[str, Any]], end: int, key: str) -> int | None:
    vals = [series.get(i, {}).get(f"q_{key}") for i in range(end - 3, end + 1)]
    return sum(vals) if all(v is not None for v in vals) else None  # type: ignore[arg-type]


def _growth(now: float | None, before: float | None) -> float | None:
    if now is None or before is None or before <= 0:
        return None  # 적자 기준 성장률은 의미가 없어 계산하지 않는다(흑자 전환은 따로 표시)
    return (now - before) / before * 100


def compute_metrics(rows: list[dict[str, Any]], *, market_cap: int | None = None) -> dict[str, Any] | None:
    """분기 시계열 → 최근 분기 기준 지표. 계산 불가 지표는 None(임의 값 없음)."""
    if not rows:
        return None
    s = {_idx(r["year"], r["quarter"]): r for r in rows}
    last = max(s)
    cur, yago = s[last], s.get(last - 4)
    m: dict[str, Any] = {"period": cur["label"], "rcept_date": cur["rcept_date"]}
    for k in ("revenue", "operating_income", "net_income", "ocf"):
        m[f"q_{k}"] = cur.get(f"q_{k}")
        m[f"ttm_{k}"] = _sum_q(s, last, k)
        m[f"q_{k}_yoy"] = _r(_growth(cur.get(f"q_{k}"), yago.get(f"q_{k}") if yago else None), 1)
        m[f"ttm_{k}_growth"] = _r(_growth(m[f"ttm_{k}"], _sum_q(s, last - 4, k)), 1)
    capex = _sum_q(s, last, "capex")
    m["ttm_fcf"] = m["ttm_ocf"] - abs(capex) if m["ttm_ocf"] is not None and capex is not None else None
    eq, eq_ago = cur.get("total_equity"), yago.get("total_equity") if yago else None
    avg_eq = (eq + eq_ago) / 2 if eq is not None and eq_ago is not None else eq
    ta, ta_ago = cur.get("total_assets"), yago.get("total_assets") if yago else None
    avg_ta = (ta + ta_ago) / 2 if ta is not None and ta_ago is not None else ta
    ni, op, rev = m["ttm_net_income"], m["ttm_operating_income"], m["ttm_revenue"]
    m["op_margin"] = _r(op / rev * 100, 1) if op is not None and rev else None
    m["net_margin"] = _r(ni / rev * 100, 1) if ni is not None and rev else None
    m["roe"] = _r(ni / avg_eq * 100, 1) if ni is not None and avg_eq and avg_eq > 0 else None
    m["roa"] = _r(ni / avg_ta * 100, 1) if ni is not None and avg_ta else None
    tl = cur.get("total_liabilities")
    m["debt_ratio"] = _r(tl / eq * 100, 1) if tl is not None and eq and eq > 0 else None
    ca, cl = cur.get("current_assets"), cur.get("current_liabilities")
    m["current_ratio"] = _r(ca / cl * 100, 1) if ca is not None and cl else None
    m["total_equity"] = eq
    if market_cap:
        m["market_cap"] = market_cap
        m["per"] = _r(market_cap / ni, 1) if ni and ni > 0 else None  # 지배주주 순이익 구분 전: 전체 순이익 기준
        m["pbr"] = _r(market_cap / eq, 2) if eq and eq > 0 else None
    # 흑자 전환·적자 전환(최근 분기 영업이익, 전년 동기 대비)
    qop, qop_ago = cur.get("q_operating_income"), yago.get("q_operating_income") if yago else None
    m["op_turnaround"] = qop is not None and qop_ago is not None and qop > 0 >= qop_ago
    m["op_to_loss"] = qop is not None and qop_ago is not None and qop <= 0 < qop_ago
    m["signals"] = risk_signals(s, last, m, cur)
    m["improving"] = earnings_improving(m)
    return m


def earnings_improving(m: dict[str, Any]) -> bool:
    """실적 개선: 최근 분기 영업이익 흑자이면서 (전년 동기 대비 증가 또는 흑자 전환) + 최근 4분기 합 증가(있으면)."""
    q = m.get("q_operating_income")
    if q is None or q <= 0:
        return False
    up = m.get("op_turnaround") or (m.get("q_operating_income_yoy") or 0) > 0
    ttm = m.get("ttm_operating_income_growth")
    return bool(up and (ttm is None or ttm > 0))


def risk_signals(s: dict[int, dict[str, Any]], last: int, m: dict[str, Any], cur: dict[str, Any]) -> list[str]:
    out = []
    if m.get("debt_ratio") is not None and m["debt_ratio"] > 200:
        out.append("부채비율 200% 초과")
    eq, cap = cur.get("total_equity"), cur.get("capital")
    if eq is not None and eq <= 0:
        out.append("완전 자본잠식")
    elif eq is not None and cap and eq < cap:
        out.append("부분 자본잠식")
    qs = [s.get(i, {}).get("q_operating_income") for i in range(last - 3, last + 1)]
    if all(v is not None and v < 0 for v in qs):
        out.append("4개 분기 연속 영업손실")
    if m.get("q_revenue_yoy") is not None and m["q_revenue_yoy"] <= -30:
        out.append("분기 매출 30% 이상 감소")
    if m.get("ttm_ocf") is not None and m["ttm_ocf"] < 0:
        out.append("최근 4분기 영업현금흐름 마이너스")
    if m.get("current_ratio") is not None and m["current_ratio"] < 100:
        out.append("유동비율 100% 미만")
    return out


def metrics_for(session: Session, company_ids: list[int], as_of: date | None,
                caps: dict[int, int] | None = None) -> dict[int, dict[str, Any]]:
    """기업별 시점 기준 지표. caps: company_id → 시가총액."""
    out = {}
    for cid, by_fs in statements_as_of(session, company_ids, as_of).items():
        fs = pick_fs(by_fs)
        if fs is None:
            continue
        m = compute_metrics(quarterly_series(by_fs[fs]), market_cap=(caps or {}).get(cid))
        if m:
            m["fs_div"] = fs
            out[cid] = m
    return out


# ── 화면용 ─────────────────────────────────────────────────────
def company_financials(session: Session, company_id: int, *, market_cap: int | None = None,
                       as_of: date | None = None) -> dict[str, Any] | None:
    by = statements_as_of(session, [company_id], as_of).get(company_id)
    if not by:
        return None
    fs = pick_fs(by)
    assert fs is not None
    rows = quarterly_series(by[fs])
    annual = [{"year": r["year"], **{k: r.get(f"cum_{k}") for k in FLOW_KEYS},
               **{k: r.get(k) for k in STOCK_KEYS}, "rcept_date": r["rcept_date"]}
              for r in rows if r["quarter"] == 4]
    return {"fs_div": fs, "fs_label": "연결" if fs == "CFS" else "별도", "other_fs": [x for x in by if x != fs],
            "quarters": rows[-12:], "annual": annual[-5:], "metrics": compute_metrics(rows, market_cap=market_cap),
            "labels": ACCOUNT_LABELS}


def coverage(session: Session) -> dict[str, Any]:
    rows = session.execute(select(FinancialStatement.bsns_year, FinancialStatement.reprt_code,
                                  func.count(func.distinct(FinancialStatement.company_id)))
                           .group_by(FinancialStatement.bsns_year, FinancialStatement.reprt_code)
                           .order_by(FinancialStatement.bsns_year.desc(), FinancialStatement.reprt_code)).all()
    total = session.scalar(select(func.count(func.distinct(Company.id))).join(Stock, Stock.company_id == Company.id)
                           .where(Company.dart_corp_code.is_not(None), Stock.status == "listed")) or 0
    latest = session.scalar(select(func.max(FinancialStatement.rcept_date)))
    return {"listed_with_corp_code": total, "latest_rcept_date": latest.isoformat() if latest else None,
            "periods": [{"year": y, "reprt_code": rc, "label": REPORT_LABELS[rc], "companies": n} for y, rc, n in rows],
            "revisions": session.scalar(select(func.count()).select_from(FinancialStatement)) or 0}


def fmt(v: int | None) -> str | None:
    return fmt_krw(v)
