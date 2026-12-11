"""ECOS 경제지표 수집(값 변경 시 이전 값을 revision 으로 보존)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc
from app.db.models import EconomicIndicatorCatalog, EconomicIndicatorRevision, EconomicIndicatorValue
from app.providers.ecos import EcosProvider, normalize_search_row


def verify_catalog(session: Session, provider: EcosProvider) -> list[dict[str, Any]]:
    """카탈로그의 통계표·항목코드가 StatisticItemList 에 실제로 존재하는지 확인."""
    results = []
    by_stat: dict[str, list[dict[str, Any]]] = {}
    for c in session.scalars(select(EconomicIndicatorCatalog)):
        if c.stat_code not in by_stat:
            by_stat[c.stat_code] = provider.item_list(c.stat_code)
        items = by_stat[c.stat_code]
        match = next((i for i in items if i.get("ITEM_CODE") == c.item_code1 and i.get("CYCLE") == c.cycle), None)
        if match:
            c.verified, c.verified_at = True, now_utc()
            c.unit = match.get("UNIT_NAME") or c.unit
            c.notes = f"검증됨: {match.get('ITEM_NAME')} ({match.get('START_TIME')}~{match.get('END_TIME')})"
        else:
            c.verified = False
            c.notes = "StatisticItemList 에서 항목/주기를 찾지 못함 — 코드 확인 필요"
        results.append({"key": c.key, "verified": c.verified, "notes": c.notes})
    session.commit()
    return results


def collect_indicator(session: Session, provider: EcosProvider, key: str, start: str, end: str,
                      *, allow_unverified: bool = False) -> dict[str, Any]:
    cat = session.scalar(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.key == key))
    if cat is None:
        raise ValueError(f"카탈로그에 없는 지표: {key}")
    if not cat.verified and not allow_unverified:
        raise ValueError(f"검증되지 않은 지표 코드: {key} (ecos.verify_catalog 먼저 실행)")
    rows = provider.search(cat.stat_code, cat.cycle, start, end, cat.item_code1, cat.item_code2 or "?")
    inserted = revised = 0
    for raw in rows:
        r = normalize_search_row(raw)
        try:
            val = Decimal(r["value"]) if r["value"] is not None else None
        except InvalidOperation:
            val = None
        existing = session.get(EconomicIndicatorValue, (cat.id, r["period"]))
        if existing is None:
            session.add(EconomicIndicatorValue(catalog_id=cat.id, period=r["period"], value=val, unit=r["unit"]))
            inserted += 1
        else:
            if existing.value != val:
                session.add(EconomicIndicatorRevision(catalog_id=cat.id, period=r["period"],
                                                      old_value=existing.value, new_value=val))
                existing.value = val
                revised += 1
            existing.collected_at = now_utc()
    session.commit()
    return {"key": key, "rows": len(rows), "inserted": inserted, "revised": revised}
