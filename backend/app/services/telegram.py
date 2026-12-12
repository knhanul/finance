"""텔레그램 금융 브리핑(v0.7 ③) — 금융 전용 봇(Telegram Bot API).

- 기존에 운영 중인 텔레그램 서비스와 섞지 않는다: 전용 봇 토큰(FINANCE_TELEGRAM_BOT_TOKEN)만 쓰고,
  웹훅을 설정하지 않으며, 회원이 「연결 확인」을 누를 때만 getUpdates 로 새 메시지를 읽는다.
- 연결: 사이트에서 1회용 코드(15분, 해시만 저장)를 받고 봇에 `/start 코드` 를 보내면 chat_id 를 저장한다.
  `/stop` 을 보내거나 사이트에서 해제하면 끊는다. 개인 대화(private)만 받는다.
- 발송 내용은 섹션마다 근거 데이터셋의 public_web·third_party(외부 서비스 전달) 권한이 모두 확인된 것만 싣는다.
- 봇 토큰은 URL 에 들어가므로 오류 메시지·로그에서 지운다(httpx 로그는 WARNING 이상만).
"""

from __future__ import annotations

import hashlib
import logging
import re
import secrets
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.ai.licenses import blocked
from app.core.config import Settings
from app.db.models import FinanceReport, SystemSetting, TelegramDelivery, User, UserNotification
from app.services import personal
from app.services import reports as report_svc

log = logging.getLogger(__name__)

CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_LEN = 8
CODE_TTL = timedelta(minutes=15)
OFFSET_KEY = "telegram_update_offset"
SCOPES = ("public_web", "third_party")
MAX_TEXT = 3900
FOOTER = "정보 제공 목적이며 투자 권유가 아닙니다. 그만 받으려면 /stop"
MSG_STOPPED = "누니 금융 브리핑 연결을 해제했습니다. 다시 받으려면 사이트에서 새 코드를 받아 주세요."
MSG_LINKED = "누니 금융 브리핑이 연결되었습니다. 사이트 「알림·텔레그램 설정」에서 받을 브리핑을 고르세요."
MSG_BAD_CODE = "연결 코드가 맞지 않거나 만료되었습니다. 사이트에서 새 코드를 받아 주세요."


class TelegramError(RuntimeError):
    pass


def configured(settings: Settings) -> bool:
    return bool(settings.finance_telegram_bot_token and settings.finance_telegram_bot_token.get_secret_value())


class TelegramClient:
    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        if not configured(settings):
            raise TelegramError("FINANCE_TELEGRAM_BOT_TOKEN 이 설정되지 않았습니다(금융 전용 봇)")
        assert settings.finance_telegram_bot_token is not None
        self._token = settings.finance_telegram_bot_token.get_secret_value()
        self._base = f"{settings.telegram_api_base.rstrip('/')}/bot{self._token}"
        self._http = client or httpx.Client(timeout=settings.http_timeout_seconds)

    def _mask(self, s: str) -> str:
        return s.replace(self._token, "***")

    def call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        try:
            r = self._http.post(f"{self._base}/{method}", json=payload or {})
        except httpx.HTTPError as e:
            raise TelegramError(self._mask(f"{method} 요청 실패: {e}")) from None
        try:
            body = r.json()
        except ValueError:
            raise TelegramError(f"{method} 응답 형식 오류(HTTP {r.status_code})") from None
        if not body.get("ok"):
            raise TelegramError(self._mask(f"{method} 실패({body.get('error_code')}): {body.get('description')}"))
        return body.get("result")

    def get_me(self) -> dict[str, Any]:
        return self.call("getMe")

    def get_updates(self, offset: int | None) -> list[dict[str, Any]]:
        p: dict[str, Any] = {"timeout": 0, "allowed_updates": ["message"]}
        if offset:
            p["offset"] = offset
        return self.call("getUpdates", p) or []

    def send_message(self, chat_id: str, text: str) -> dict[str, Any]:
        return self.call("sendMessage", {"chat_id": chat_id, "text": text[:4096],
                                         "link_preview_options": {"is_disabled": True}})


def _hash(code: str) -> str:
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


# ── 연결 ─────────────────────────────────────────────────────
def start_link(session: Session, settings: Settings, u: User) -> dict[str, Any]:
    if not configured(settings):
        raise TelegramError("텔레그램 브리핑이 아직 준비되지 않았습니다(관리자 설정 필요)")
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
    u.telegram_code_hash = _hash(code)
    u.telegram_code_expires_at = datetime.now(UTC) + CODE_TTL
    session.commit()
    name = settings.finance_telegram_bot_username.lstrip("@")
    return {"code": code, "expires_in_minutes": int(CODE_TTL.total_seconds() // 60), "bot_username": name or None,
            "deep_link": f"https://t.me/{name}?start={code}" if name else None}


def unlink(session: Session, u: User) -> None:
    u.telegram_chat_id = None
    u.telegram_linked_at = None
    u.telegram_code_hash = None
    u.telegram_code_expires_at = None
    s = personal.settings_of(u)
    s["telegram"] = {k: False for k in s["telegram"]}
    u.settings = s


_CODE_RE = re.compile(rf"^(?:/start\s+)?([{CODE_ALPHABET}]{{{CODE_LEN}}})$", re.I)


def poll_updates(session: Session, settings: Settings, client: TelegramClient | None = None) -> dict[str, Any]:
    """새 메시지를 읽어 연결 코드·/stop 을 처리한다. 다른 메시지는 무시(내용을 저장하지 않음)."""
    tg = client or TelegramClient(settings)
    row = session.get(SystemSetting, OFFSET_KEY)
    offset = int(row.value) if row and row.value else None
    updates = tg.get_updates(offset)
    linked, stopped = [], 0
    now = datetime.now(UTC)
    for up in updates:
        offset = max(offset or 0, int(up.get("update_id", 0)) + 1)
        msg = up.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private" or "id" not in chat:
            continue
        chat_id = str(chat["id"])
        text = (msg.get("text") or "").strip()
        if text.lower() == "/stop":
            for u in session.scalars(select(User).where(User.telegram_chat_id == chat_id)):
                unlink(session, u)
                stopped += 1
            _safe_send(tg, chat_id, MSG_STOPPED)
            continue
        m = _CODE_RE.match(text)
        if not m:
            continue
        u = session.scalar(select(User).where(User.telegram_code_hash == _hash(m.group(1))))
        if u is None or not u.telegram_code_expires_at or u.telegram_code_expires_at < now:
            _safe_send(tg, chat_id, MSG_BAD_CODE)
            continue
        u.telegram_chat_id = chat_id
        u.telegram_linked_at = now
        u.telegram_code_hash = None
        u.telegram_code_expires_at = None
        linked.append(u.id)
        _safe_send(tg, chat_id, MSG_LINKED)
    if offset is not None:
        if row is None:
            session.add(SystemSetting(key=OFFSET_KEY, value=offset, description="텔레그램 getUpdates 다음 offset"))
        else:
            row.value = offset
    session.commit()
    return {"updates": len(updates), "linked_user_ids": linked, "stopped": stopped}


def _safe_send(tg: TelegramClient, chat_id: str, text: str) -> bool:
    try:
        tg.send_message(chat_id, text)
        return True
    except TelegramError as e:
        log.warning("telegram send failed: %s", e)
        return False


# ── 브리핑 ───────────────────────────────────────────────────
def _ok(session: Session, cache: dict[tuple[str, ...], bool], datasets: list[str]) -> bool:
    key = tuple(sorted(datasets))
    if key not in cache:
        cache[key] = all(not blocked(session, list(key), sc) for sc in SCOPES) if key else True
    return cache[key]


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v:+.2f}%"


def _market_line(m: dict[str, Any]) -> str:
    up = m.get("up_ratio_avg")
    return f"{m['name']} {_pct(m['ret_cw'])}" + (f" · 상승 종목 {up:.0f}%" if up is not None else "")


def compose(session: Session, settings: Settings, rep: FinanceReport | None, alerts: list[UserNotification],
            cache: dict[tuple[str, ...], bool], *, kind: str) -> str | None:
    lines: list[str] = []
    omitted = False
    if rep is not None:
        lines.append(f"[누니 금융] {rep.title}")
        sec = rep.sections or {}
        for key in ("market", "leaders", "themes", "hidden", "stories"):
            s = sec.get(key)
            if not s:
                continue
            if not _ok(session, cache, list(s.get("datasets") or [])):
                omitted = True
                continue
            if key == "market":
                lines.append(" / ".join(_market_line(m) for m in s["items"]))
            elif key == "leaders" and s.get("top"):
                lines.append("주도주: " + ", ".join(f"{x['rank']} {x['name']}" for x in s["top"][:5]))
            elif key == "themes" and s.get("top"):
                lines.append("테마 온도: " + ", ".join(x["name"] for x in s["top"][:3]))
            elif key == "hidden" and s.get("count"):
                lines.append(f"숨은 상승주 새로 발견: {s['count']}종목")
            elif key == "stories" and s.get("items"):
                lines.append("이야기: " + s["items"][0]["title"])
        if omitted:
            lines.append("(일부 항목은 데이터 이용 권한 확인 전이라 뺐습니다)")
    if alerts:
        lines.append("")
        lines.append("내 관심 종목·테마 알림")
        for n in alerts[:10]:
            if _ok(session, cache, list(n.datasets or [])):
                lines.append(f"- {n.title}")
            else:
                lines.append(f"- {n.ref}: {personal.ALERT_LABELS.get(n.kind, n.kind)} (사이트에서 확인)")
        if len(alerts) > 10:
            lines.append(f"- 외 {len(alerts) - 10}건")
    if not lines:
        return None
    origin = settings.public_origin.rstrip("/")
    lines.append("")
    lines.append(f"자세히: {origin}/reports/{rep.id}" if rep else f"자세히: {origin}/me")
    lines.append(FOOTER)
    text = "\n".join(lines)
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + "…"


def send_briefings(session: Session, settings: Settings, kind: str, d: date,
                   client: TelegramClient | None = None) -> dict[str, Any]:
    if kind not in report_svc.KINDS:
        raise ValueError("kind 는 daily 또는 weekly")
    if not configured(settings):
        return {"kind": kind, "sent": 0, "skipped": "not_configured"}
    tg = client or TelegramClient(settings)
    _, end = report_svc.period_for(session, kind, d)
    rep = session.scalar(select(FinanceReport).where(FinanceReport.kind == kind, FinanceReport.period_end == end))
    period = end.isoformat()
    cache: dict[tuple[str, ...], bool] = {}
    sent = failed = skipped = 0
    for u in session.scalars(select(User).where(User.telegram_chat_id.is_not(None))):
        opt = personal.settings_of(u)["telegram"]
        want_report = bool(opt.get(kind))
        alerts: list[UserNotification] = []
        if kind == "daily" and opt.get("alerts"):
            alerts = list(session.scalars(select(UserNotification).where(
                UserNotification.user_id == u.id, UserNotification.trade_date == end,
                UserNotification.telegram_sent_at.is_(None)).order_by(UserNotification.id)))
        if not want_report and not alerts:
            continue
        exists = session.scalar(select(TelegramDelivery.id).where(TelegramDelivery.user_id == u.id,
                                                                  TelegramDelivery.kind == kind,
                                                                  TelegramDelivery.period == period))
        if exists:
            skipped += 1
            continue
        text = compose(session, settings, rep if want_report else None, alerts, cache, kind=kind)
        if text is None:
            continue
        status, err = "sent", None
        try:
            tg.send_message(u.telegram_chat_id or "", text)
            now = datetime.now(UTC)
            for n in alerts:
                n.telegram_sent_at = now
            sent += 1
        except TelegramError as e:
            status, err = "failed", str(e)[:500]
            failed += 1
            if "403" in str(e) or "blocked" in str(e).lower():
                unlink(session, u)  # 회원이 봇을 차단함
        session.execute(insert(TelegramDelivery).values(user_id=u.id, kind=kind, period=period, status=status,
                                                        error=err).on_conflict_do_nothing())
        session.commit()
    return {"kind": kind, "period": period, "report_id": rep.id if rep else None, "sent": sent, "failed": failed,
            "already_sent": skipped}


def send_test(session: Session, settings: Settings, u: User, client: TelegramClient | None = None) -> None:
    if not u.telegram_chat_id:
        raise TelegramError("텔레그램이 연결되지 않았습니다")
    tg = client or TelegramClient(settings)
    tg.send_message(u.telegram_chat_id, "누니 금융 브리핑 시험 메시지입니다. 연결이 정상입니다.\n" + FOOTER)
