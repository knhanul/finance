"""전체 상장종목 마스터 구축과 기업코드(OpenDART 고유번호) 연결.

소스별 역할
- 공공데이터포털 KRX상장종목정보: ISIN·단축코드·시장·종목명·법인등록번호(crno)의 기준
- KIS 종목 마스터 파일: 증권그룹(주권/ETF/리츠…), 거래정지·관리종목·상장일 등 상태 플래그 보강
- OpenDART corpCode: 종목코드 ↔ DART 고유번호 연결 → companies / company_identifiers

변경은 덮어쓰지 않고 stock_code_history 에 이전 값을 남긴다.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc
from app.db.models import Company, CompanyIdentifier, Stock, StockCodeHistory
from app.providers.dart import DartProvider
from app.providers.kis import KisProvider, master_to_stock_attrs
from app.providers.public_data import PublicDataProvider

log = logging.getLogger(__name__)

TRACKED_FIELDS = ("short_code", "name", "market", "status", "security_type", "is_suspended", "is_administrative")


def _set_tracked(session: Session, stock: Stock, field: str, value: Any, *, source: str,
                 effective: date | None) -> bool:
    old = getattr(stock, field)
    if value is None or old == value:
        return False
    if stock.id is not None and old is not None:
        session.add(StockCodeHistory(stock_id=stock.id, field=field, old_value=str(old), new_value=str(value),
                                     effective_date=effective, source=source))
    setattr(stock, field, value)
    return True


def upsert_stock(session: Session, rec: dict[str, Any], *, source: str, effective: date | None,
                 stocks_by_isin: dict[str, Stock]) -> tuple[Stock, bool]:
    isin = rec["isin"]
    stock = stocks_by_isin.get(isin)
    created = False
    if stock is None:
        stock = Stock(isin=isin, short_code=rec["short_code"], name=rec["name"], market=rec.get("market"),
                      source_seen={})
        session.add(stock)
        session.flush()
        stocks_by_isin[isin] = stock
        created = True
    for f in TRACKED_FIELDS:
        if f in rec:
            _set_tracked(session, stock, f, rec[f], source=source, effective=effective)
    for f in ("crno", "listing_date", "par_value", "kis_group_code", "market_warning_code", "listed_shares"):
        if rec.get(f) is not None:
            setattr(stock, f, rec[f])
    if rec.get("flags"):
        stock.flags = {**(stock.flags or {}), **rec["flags"]}
    seen = dict(stock.source_seen or {})
    seen[source] = (effective or date.today()).isoformat()
    stock.source_seen = seen
    stock.last_seen_at = now_utc()
    return stock, created


def sync_from_public_data(session: Session, provider: PublicDataProvider, bas_dt: date) -> dict[str, int]:
    """KRX 상장종목정보로 마스터 갱신. 목록에서 사라진 종목은 'delisted 후보'로 표시만 한다(자동 삭제 없음)."""
    items = provider.listed_items(bas_dt)
    if not items:
        return {"items": 0, "created": 0, "updated": 0, "missing": 0}
    stocks_by_isin = {s.isin: s for s in session.scalars(select(Stock))}
    created = updated = 0
    seen: set[str] = set()
    for it in items:
        if not it["isin"] or not it["short_code"]:
            continue
        seen.add(it["isin"])
        rec = {"isin": it["isin"], "short_code": it["short_code"], "name": it["name"],
               "market": it["market"], "crno": it["crno"], "status": "listed"}
        _, is_new = upsert_stock(session, rec, source="public_data", effective=bas_dt,
                                 stocks_by_isin=stocks_by_isin)
        created += is_new
        updated += not is_new
    missing = 0
    for isin, st in stocks_by_isin.items():
        if isin not in seen and st.status == "listed" and "public_data" in (st.source_seen or {}):
            flags = dict(st.flags or {})
            if flags.get("missing_from_public_data") != bas_dt.isoformat():
                flags["missing_from_public_data"] = bas_dt.isoformat()
                st.flags = flags
                missing += 1
    session.commit()
    return {"items": len(items), "created": created, "updated": updated, "missing": missing}


def sync_from_kis_master(session: Session, provider: KisProvider, markets: tuple[str, ...] = ("KOSPI", "KOSDAQ")
                         ) -> dict[str, int]:
    stocks_by_isin = {s.isin: s for s in session.scalars(select(Stock))}
    stats = {"items": 0, "created": 0, "updated": 0}
    today = date.today()
    for m in markets:
        for rec in provider.download_master(m):
            if not rec["isin"] or len(rec["isin"]) != 12:
                continue
            attrs = master_to_stock_attrs(rec)
            payload = {"isin": rec["isin"], "short_code": rec["short_code"], "name": rec["name"],
                       "market": m, **attrs}
            _, is_new = upsert_stock(session, payload, source="kis_master", effective=today,
                                     stocks_by_isin=stocks_by_isin)
            stats["items"] += 1
            stats["created" if is_new else "updated"] += 1
    session.commit()
    return stats


def link_dart_corp_codes(session: Session, provider: DartProvider) -> dict[str, int]:
    """DART 고유번호 목록 중 종목코드가 있는 기업을 stocks.short_code 와 연결."""
    corp_list = provider.corp_codes()
    listed = [c for c in corp_list if c["stock_code"]]
    stocks_by_code: dict[str, list[Stock]] = {}
    for s in session.scalars(select(Stock).where(Stock.status == "listed")):
        stocks_by_code.setdefault(s.short_code, []).append(s)
    companies = {c.dart_corp_code: c for c in session.scalars(select(Company)) if c.dart_corp_code}
    linked = created = unmatched = 0
    for c in listed:
        comp = companies.get(c["corp_code"])
        if comp is None:
            comp = Company(name=c["corp_name"], name_eng=c["corp_eng_name"], dart_corp_code=c["corp_code"],
                           dart_modified_date=c["modify_date"])
            session.add(comp)
            session.flush()
            companies[c["corp_code"]] = comp
            created += 1
        else:
            comp.name = c["corp_name"]
            comp.dart_modified_date = c["modify_date"]
        _ensure_identifier(session, comp.id, "dart_corp_code", c["corp_code"], "dart")
        _ensure_identifier(session, comp.id, "stock_code", c["stock_code"], "dart")
        targets = stocks_by_code.get(c["stock_code"], [])
        if not targets:
            unmatched += 1
        for st in targets:
            if st.company_id != comp.id:
                st.company_id = comp.id
                linked += 1
            if st.crno and not comp.crno:
                comp.crno = st.crno
                _ensure_identifier(session, comp.id, "crno", st.crno, "public_data")
    session.commit()
    return {"corp_total": len(corp_list), "listed_corps": len(listed), "companies_created": created,
            "stocks_linked": linked, "unmatched_stock_codes": unmatched}


def _ensure_identifier(session: Session, company_id: int, id_type: str, value: str, source: str) -> None:
    row = session.scalar(select(CompanyIdentifier).where(
        CompanyIdentifier.company_id == company_id, CompanyIdentifier.id_type == id_type,
        CompanyIdentifier.value == value))
    if row is None:
        session.add(CompanyIdentifier(company_id=company_id, id_type=id_type, value=value, source=source))
    else:
        row.last_seen_at = now_utc()
