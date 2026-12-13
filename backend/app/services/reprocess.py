"""보관된 원본 응답 재처리.

과거 시세 수집 때 마스터에 없던 종목(주로 상장폐지)의 행은 버려졌다(skipped_unknown_stock).
원본 응답은 storage_objects 에 남아 있으므로 외부 API 를 다시 부르지 않고 재처리해 복구한다.

- 파일 해시(sha256)를 확인하고, 다르거나 없으면 건너뛰고 개수만 기록한다.
- 마스터에 없는 종목은 stock_master.ensure_from_price_rows 로 '미확인(unconfirmed)' 등록 후 저장한다.
- 같은 (종목, 날짜, 제공처) 행은 upsert 이므로 여러 번 돌려도 결과가 같다.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections import defaultdict
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import StorageObject
from app.providers import public_data as pd
from app.services import daily_prices
from app.services.stock_master import ensure_from_price_rows
from app.storage.archive import LocalRawArchive

log = logging.getLogger(__name__)

DATASET = "stock_price_info"


def _files_by_date(session: Session, start: date, end: date) -> dict[date, list[StorageObject]]:
    q = (select(StorageObject)
         .where(StorageObject.provider_code == "public_data", StorageObject.dataset == DATASET,
                StorageObject.as_of.between(start, end))
         .order_by(StorageObject.as_of, StorageObject.collected_at, StorageObject.id))
    out: dict[date, list[StorageObject]] = defaultdict(list)
    for obj in session.scalars(q):
        out[obj.as_of].append(obj)
    return out


def reprocess_public_prices(session: Session, settings: Settings, start: date, end: date, *,
                            max_days: int | None = None) -> dict[str, Any]:
    """start~end(as_of 기준) 공공데이터 시세 원본을 다시 읽어 저장한다.

    max_days 를 넘으면 멈추고 next_start(다음 처리할 날짜)를 돌려준다(이어 실행용).
    """
    archive = LocalRawArchive(settings, None)
    by_date = _files_by_date(session, start, end)
    dates = sorted(by_date)
    next_start: str | None = None
    if max_days is not None and len(dates) > max_days:
        next_start = dates[max_days].isoformat()
        dates = dates[:max_days]
    stats = {"days": 0, "files": 0, "rows": 0, "written": 0, "skipped_unknown_stock": 0, "created_stocks": 0,
             "missing_files": 0, "hash_mismatch": 0, "bad_files": 0}
    index = daily_prices._stock_index(session)
    for d in dates:
        rows: list[dict[str, Any]] = []
        market_wide = False
        for obj in by_date[d]:
            stats["files"] += 1
            try:
                raw = archive.read(obj.relative_path)
            except FileNotFoundError:
                stats["missing_files"] += 1
                continue
            except (OSError, EOFError) as e:  # 손상된 gzip 등
                stats["bad_files"] += 1
                log.warning("원본 읽기 실패: storage_object=%s (%s)", obj.id, type(e).__name__)
                continue
            if hashlib.sha256(raw).hexdigest() != obj.sha256:
                stats["hash_mismatch"] += 1
                log.warning("원본 해시 불일치: storage_object=%s", obj.id)
                continue
            try:
                data = json.loads(raw)
                code, _ = pd.result_code(data)
                if code not in pd.OK_CODES:
                    raise ValueError(f"resultCode={code}")
                items, _ = pd.json_items(data)
                parsed = [pd.normalize_price_item(x) for x in items]
            except (ValueError, KeyError, TypeError) as e:
                stats["bad_files"] += 1
                log.warning("원본 해석 실패: storage_object=%s (%s)", obj.id, type(e).__name__)
                continue
            rows.extend(parsed)
            meta = obj.request_meta or {}
            if meta.get("basDt") and not meta.get("likeSrtnCd") and parsed:
                market_wide = True
        if not rows:
            continue
        res = ensure_from_price_rows(session, rows)
        stats["created_stocks"] += res["created"]
        if res["created"]:
            index = daily_prices._stock_index(session)
        up = daily_prices.upsert_prices(session, rows, provider_code="public_data", adjusted=False,
                                        stock_id_for=index)
        if market_wide:
            daily_prices._mark_calendar(session, d, True, "public_data")
        stats["days"] += 1
        stats["rows"] += len(rows)
        stats["written"] += up["written"]
        stats["skipped_unknown_stock"] += up["skipped_unknown_stock"]
    return {"start": start.isoformat(), "end": end.isoformat(),
            "first": dates[0].isoformat() if dates else None, "last": dates[-1].isoformat() if dates else None,
            "next_start": next_start, **stats}
