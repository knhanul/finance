"""개인 기능 API(v0.7): 로그인한 회원 본인의 관심 목록·대시보드·알림·설정. 다른 회원의 정보는 다루지 않는다."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_user
from app.db.models import User, UserNotification
from app.services import personal

router = APIRouter(prefix="/api/me", tags=["me"])


def _user(db: Session, who: dict) -> User:
    u = personal.ensure_user(db, who["sub"], who.get("nickname"), who.get("email"))
    db.commit()
    return u


class ItemIn(BaseModel):
    item_type: str = Field(pattern="^(stock|theme)$")
    ref: str = Field(min_length=1, max_length=80)
    note: str | None = Field(None, max_length=200)


class SettingsIn(BaseModel):
    price_move_pct: float | None = None
    alerts: dict[str, bool] | None = None
    telegram: dict[str, bool] | None = None


class ReadIn(BaseModel):
    ids: list[int] | None = Field(None, max_length=500)  # 없으면 전부 읽음


@router.get("")
def me_dashboard(db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    return personal.dashboard(db, _user(db, who))


@router.get("/summary")
def me_summary(db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    """머리글용: 읽지 않은 알림 수."""
    u = _user(db, who)
    return {"unread": personal.unread_count(db, u)}


@router.get("/watch")
def watch_state(item_type: str = Query(pattern="^(stock|theme)$"), ref: str = Query(max_length=80),
                db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    return {"watching": personal.is_watching(db, _user(db, who), item_type, ref)}


@router.post("/watchlist")
def watch_add(body: ItemIn, db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    u = _user(db, who)
    try:
        it = personal.add_item(db, u, body.item_type, body.ref, body.note)
    except personal.PersonalError as e:
        db.rollback()
        raise HTTPException(400, str(e)) from None
    except LookupError as e:
        db.rollback()
        raise HTTPException(404, str(e)) from None
    db.commit()
    return {"item_type": it.item_type, "ref": it.ref, "watching": True}


@router.delete("/watchlist/{item_type}/{ref}")
def watch_remove(item_type: str, ref: str, db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    if item_type not in personal.ITEM_TYPES:
        raise HTTPException(400, "item_type 은 stock 또는 theme")
    ok = personal.remove_item(db, _user(db, who), item_type, ref)
    db.commit()
    return {"removed": ok, "watching": False}


@router.get("/settings")
def get_settings_(db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    u = _user(db, who)
    return {"settings": personal.settings_of(u), "labels": personal.ALERT_LABELS}


@router.patch("/settings")
def patch_settings(body: SettingsIn, db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    u = _user(db, who)
    try:
        s = personal.update_settings(u, body.model_dump(exclude_none=True))
    except personal.PersonalError as e:
        db.rollback()
        raise HTTPException(400, str(e)) from None
    db.commit()
    return {"settings": s}


@router.get("/notifications")
def notifications(limit: int = Query(50, ge=1, le=200), before_id: int | None = None,
                  db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    u = _user(db, who)
    q = select(UserNotification).where(UserNotification.user_id == u.id)
    if before_id:
        q = q.where(UserNotification.id < before_id)
    rows = list(db.scalars(q.order_by(UserNotification.id.desc()).limit(limit)))
    return {"items": [personal.notification_dict(db, n) for n in rows], "unread": personal.unread_count(db, u)}


@router.post("/notifications/read")
def mark_read(body: ReadIn, db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict[str, Any]:
    from datetime import UTC, datetime

    u = _user(db, who)
    q = update(UserNotification).where(UserNotification.user_id == u.id, UserNotification.read_at.is_(None))
    if body.ids:
        q = q.where(UserNotification.id.in_(body.ids))
    n = db.execute(q.values(read_at=datetime.now(UTC))).rowcount
    db.commit()
    return {"marked": n, "unread": personal.unread_count(db, u)}


@router.delete("")
def delete_me(db: Session = Depends(get_db), who: dict = Depends(require_user)) -> dict:
    """개인 데이터 삭제(관심 목록·알림·설정·텔레그램 연결). 누니 ID 계정 자체는 지우지 않는다."""
    u = db.scalar(select(User).where(User.nuni_sub == who["sub"]))
    if u is not None:
        db.delete(u)
        db.commit()
    return {"deleted": u is not None}
