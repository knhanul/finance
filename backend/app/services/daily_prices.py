"""일별 시세 수집·교차 검증·누락 탐색."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import DataQualityLog, MarketCalendar, Stock, StockPriceDaily
from app.providers.kis import KisProvider
from app.providers.public_data import PublicDataProvider
from app.services.stock_master import ensure_from_price_rows

log = logging.getLogger(__name__)

PRICE_COLUMNS = ("open", "high", "low", "close", "change", "change_rate", "volume", "trading_value",
                 "market_cap", "listed_shares")
_INT_COLUMNS = {"volume", "trading_value", "market_cap", "listed_shares"}


def _dec(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v).replace(",", ""))
    except InvalidOperation:
        return None


def _int(v: Any) -> int | None:
    d = _dec(v)
    return int(d) if d is not None else None


def _row_values(row: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for c in PRICE_COLUMNS:
        if c in row:
            out[c] = _int(row[c]) if c in _INT_COLUMNS else _dec(row[c])
    return out


def upsert_prices(session: Session, rows: list[dict[str, Any]], *, provider_code: str, adjusted: bool,
                  stock_id_for: dict[str, int]) -> dict[str, int]:
    """rows: trade_date + 가격 필드 + (isin|short_code). 기존 값과 다르면 갱신한다."""
    written = skipped = 0
    batch: list[dict[str, Any]] = []
    for r in rows:
        sid = stock_id_for.get(r.get("isin") or "") or stock_id_for.get(r.get("short_code") or "")
        if sid is None:
            skipped += 1
            continue
        values = _row_values(r)
        batch.append({"stock_id": sid, "trade_date": r["trade_date"], "provider_code": provider_code,
                      "adjusted": adjusted, "extra": r.get("extra") or {}, **values})
    for i in range(0, len(batch), 1000):
        chunk = batch[i:i + 1000]
        stmt = insert(StockPriceDaily).values(chunk)
        update_cols = {c: getattr(stmt.excluded, c) for c in PRICE_COLUMNS if c in chunk[0]}
        update_cols["extra"] = stmt.excluded.extra
        update_cols["collected_at"] = func.now()
        update_cols["quality_status"] = "unchecked"
        stmt = stmt.on_conflict_do_update(
            index_elements=["stock_id", "trade_date", "provider_code", "adjusted"], set_=update_cols)
        session.execute(stmt)
        written += len(chunk)
    session.commit()
    return {"written": written, "skipped_unknown_stock": skipped}


def _stock_index(session: Session) -> dict[str, int]:
    idx: dict[str, int] = {}
    for s in session.scalars(select(Stock)):
        idx[s.isin] = s.id
        if s.status == "listed" or s.short_code not in idx:
            idx[s.short_code] = s.id
    return idx


def collect_public_data_prices(session: Session, provider: PublicDataProvider, bas_dt: date) -> dict[str, Any]:
    """기준일 전체 종목 시세(원주가). 데이터가 있으면 해당일을 개장일로 기록한다."""
    rows = provider.stock_prices(bas_dt)
    master = ensure_from_price_rows(session, rows)
    res = upsert_prices(session, rows, provider_code="public_data", adjusted=False,
                        stock_id_for=_stock_index(session))
    if rows:
        _mark_calendar(session, bas_dt, True, "public_data")
    return {"date": bas_dt.isoformat(), "rows": len(rows), "new_unconfirmed_stocks": master["created"], **res}


def collect_kis_prices(session: Session, provider: KisProvider, short_code: str, start: date, end: date,
                       *, adjusted: bool = True) -> dict[str, Any]:
    stock = session.scalar(select(Stock).where(Stock.short_code == short_code, Stock.status == "listed"))
    if stock is None:
        stock = session.scalar(select(Stock).where(Stock.short_code == short_code))
    if stock is None:
        raise ValueError(f"종목 마스터에 없는 종목코드: {short_code}")
    rows = provider.get_daily_prices(short_code, start, end, adjusted=adjusted)
    for r in rows:
        r["short_code"] = short_code
        r["isin"] = stock.isin
        # KIS 전일대비 부호: 4 하한, 5 하락 → 음수로 정규화
        if r.get("change") and r.get("change_sign") in ("4", "5") and not str(r["change"]).startswith("-"):
            r["change"] = "-" + str(r["change"])
    res = upsert_prices(session, rows, provider_code="kis", adjusted=adjusted, stock_id_for={stock.isin: stock.id})
    return {"short_code": short_code, "rows": len(rows), **res}


def _mark_calendar(session: Session, d: date, is_open: bool, source: str) -> None:
    stmt = insert(MarketCalendar).values(trade_date=d, market="KRX", is_open=is_open, source=source)
    stmt = stmt.on_conflict_do_nothing(index_elements=["trade_date", "market"])
    session.execute(stmt)
    session.commit()


def cross_validate(session: Session, trade_date: date, *, tolerance: Decimal = Decimal("0")) -> dict[str, int]:
    """같은 날 KIS(원주가)와 공공데이터 값을 비교. 불일치는 data_quality_logs 에 기록한다.

    공공데이터를 우선값(확정 종가)으로 보고, 불일치 시 KIS 행에 mismatch 를 표시한다.
    """
    a = StockPriceDaily.__table__.alias("a")
    b = StockPriceDaily.__table__.alias("b")
    q = select(a.c.stock_id, a.c.close, a.c.volume, b.c.close, b.c.volume).select_from(
        a.join(b, and_(a.c.stock_id == b.c.stock_id, a.c.trade_date == b.c.trade_date))
    ).where(
        a.c.trade_date == trade_date, a.c.provider_code == "public_data", a.c.adjusted.is_(False),
        b.c.provider_code == "kis", b.c.adjusted.is_(False),
    )
    compared = mismatched = 0
    for sid, pclose, pvol, kclose, kvol in session.execute(q):
        compared += 1
        diffs = {}
        if pclose is not None and kclose is not None and abs(pclose - kclose) > tolerance:
            diffs["close"] = {"public_data": str(pclose), "kis": str(kclose)}
        if pvol is not None and kvol is not None and pvol != kvol:
            diffs["volume"] = {"public_data": pvol, "kis": kvol}
        status = "mismatch" if diffs else "verified"
        session.execute(
            StockPriceDaily.__table__.update()
            .where(StockPriceDaily.stock_id == sid, StockPriceDaily.trade_date == trade_date,
                   StockPriceDaily.adjusted.is_(False))
            .values(quality_status=status)
        )
        if diffs:
            mismatched += 1
            session.add(DataQualityLog(
                check_type="cross_provider_mismatch", severity="warning", target_table="stock_prices_daily",
                target_key=str(sid), target_date=trade_date, details=diffs,
                resolution="우선순위 규칙: public_data(확정 종가) 값을 기준으로 사용. KIS 값은 보존.",
            ))
    session.commit()
    return {"compared": compared, "mismatched": mismatched}


def find_missing_prices(session: Session, start: date, end: date, *, provider_code: str = "public_data",
                        limit: int = 5000) -> list[dict[str, Any]]:
    """개장일(market_calendar.is_open) × 당시 상장 종목 중 시세가 없는 조합.

    상장일 이전·상장폐지 이후는 제외한다. 개장일 정보가 없는 날은 판단하지 않는다.
    """
    open_days = [d for (d,) in session.execute(
        select(MarketCalendar.trade_date).where(MarketCalendar.trade_date.between(start, end),
                                                MarketCalendar.is_open.is_(True)))]
    if not open_days:
        return []
    missing: list[dict[str, Any]] = []
    stocks = session.scalars(select(Stock).where(Stock.security_type.in_(("stock", "preferred", "unknown",
                                                                          "etf", "reit", "spac")))).all()
    have = {(sid, d) for sid, d in session.execute(
        select(StockPriceDaily.stock_id, StockPriceDaily.trade_date).where(
            StockPriceDaily.trade_date.between(start, end), StockPriceDaily.provider_code == provider_code))}
    for d in sorted(open_days):
        for s in stocks:
            if s.listing_date and d < s.listing_date:
                continue
            if s.delisting_date and d > s.delisting_date:
                continue
            if s.status != "listed" and not s.delisting_date:
                continue
            if (s.id, d) not in have:
                missing.append({"stock_id": s.id, "short_code": s.short_code, "trade_date": d.isoformat()})
                if len(missing) >= limit:
                    return missing
    return missing


def business_days(start: date, end: date) -> list[date]:
    d, out = start, []
    while d <= end:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def stored_price_dates(session: Session, start: date, end: date) -> list[date]:
    """공공데이터 시세가 저장된 거래일(오름차순)."""
    return list(session.scalars(
        select(StockPriceDaily.trade_date).where(StockPriceDaily.provider_code == "public_data",
                                                 StockPriceDaily.adjusted.is_(False),
                                                 StockPriceDaily.trade_date.between(start, end))
        .group_by(StockPriceDaily.trade_date).order_by(StockPriceDaily.trade_date)))
