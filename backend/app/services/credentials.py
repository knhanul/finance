"""관리자 화면에서 입력한 인증키의 암호화 저장소.

- 값은 Fernet(AES-128-CBC + HMAC-SHA256)으로 암호화해 provider_credentials 에 저장한다.
- 암호화 마스터키(CREDENTIAL_ENCRYPTION_KEY)는 .env 에만 둔다. DB 백업만으로는 키를 복원할 수 없다.
- 저장된 값은 API 로 다시 꺼내 보여주지 않는다(교체·삭제만 가능).
- 우선순위: .env 값 → DB 저장 값. .env 에 값이 있으면 DB 값은 사용하지 않는다.
- 변경 이력(credential_audit_logs)에는 값 자체를 남기지 않는다.
"""

from __future__ import annotations

from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from pydantic import SecretStr
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.security import mask_value, register_secrets
from app.db.models import CredentialAuditLog, ProviderAuthToken, ProviderCredential

# 제공처별 입력 항목. secret=False 인 항목은 비밀이 아니지만 같은 경로로 관리한다.
CREDENTIAL_FIELDS: dict[str, list[dict[str, Any]]] = {
    "kis": [
        {"name": "kis_app_key", "label": "App Key", "secret": True},
        {"name": "kis_app_secret", "label": "App Secret", "secret": True},
        {"name": "kis_environment", "label": "투자 환경", "secret": False, "choices": ["real", "demo"]},
    ],
    "public_data": [
        {"name": "public_data_service_key", "label": "일반 인증키(Decoding)", "secret": True},
    ],
    "dart": [{"name": "dart_api_key", "label": "인증키", "secret": True}],
    "ecos": [{"name": "ecos_api_key", "label": "인증키", "secret": True}],
    "naver": [],  # 네이버 증권 테마(공개 JSON·웹 페이지) — 인증키 없음
}
ALL_FIELDS = {f["name"]: (code, f) for code, fields in CREDENTIAL_FIELDS.items() for f in fields}


class CredentialStoreError(Exception):
    pass


def _fernet(settings: Settings) -> Fernet:
    if not settings.credential_encryption_key:
        raise CredentialStoreError(
            "CREDENTIAL_ENCRYPTION_KEY 가 설정되지 않아 화면 입력 키를 저장·사용할 수 없습니다 "
            "(python -m app.cli gen-encryption-key)")
    try:
        return Fernet(settings.credential_encryption_key.get_secret_value().encode())
    except (ValueError, TypeError):
        raise CredentialStoreError("CREDENTIAL_ENCRYPTION_KEY 형식이 올바르지 않습니다") from None


def _env_value(settings: Settings, name: str) -> str | None:
    v = getattr(settings, name, None)
    if v is None:
        return None
    s = v.get_secret_value() if isinstance(v, SecretStr) else str(v)
    return s or None


def _env_explicit(settings: Settings, name: str) -> bool:
    """기본값이 있는 비밀 아닌 항목(kis_environment)은 .env 에 명시된 경우만 .env 우선."""
    return name in settings.model_fields_set


def _load_decrypted(session: Session, settings: Settings) -> dict[str, str]:
    rows = session.scalars(select(ProviderCredential)).all()
    if not rows:
        return {}
    try:
        f = _fernet(settings)
    except CredentialStoreError:
        return {}
    out: dict[str, str] = {}
    for r in rows:
        try:
            out[r.name] = f.decrypt(r.ciphertext.encode()).decode()
        except InvalidToken:
            # 마스터키가 바뀌었거나 손상됨 — 해당 값은 사용하지 않는다
            continue
    return out


def effective_settings(settings: Settings, session: Session) -> Settings:
    """.env 설정에 DB 저장 키를 채운 설정 사본. .env 값이 항상 우선한다."""
    stored = _load_decrypted(session, settings)
    if not stored:
        return settings
    update: dict[str, Any] = {}
    for name, value in stored.items():
        if name not in ALL_FIELDS:
            continue
        _, field = ALL_FIELDS[name]
        if field["secret"]:
            if _env_value(settings, name) is None:
                update[name] = SecretStr(value)
        elif not _env_explicit(settings, name):
            update[name] = value
    if not update:
        return settings
    register_secrets(v.get_secret_value() for v in update.values() if isinstance(v, SecretStr))
    return settings.model_copy(update=update)


def credential_view(settings: Settings, session: Session, code: str) -> list[dict[str, Any]]:
    stored_rows = {r.name: r for r in session.scalars(
        select(ProviderCredential).where(ProviderCredential.provider_code == code))}
    stored = _load_decrypted(session, settings)
    out = []
    for f in CREDENTIAL_FIELDS[code]:
        name = f["name"]
        env_v = _env_value(settings, name) if (f["secret"] or _env_explicit(settings, name)) else None
        db_v = stored.get(name)
        row = stored_rows.get(name)
        if env_v:
            source, value = "env", env_v
        elif db_v:
            source, value = "db", db_v
        else:
            source, value = None, None
        item = {
            "name": name,
            "env": name.upper(),
            "label": f["label"],
            "secret": f["secret"],
            "choices": f.get("choices"),
            "configured": bool(value),
            "source": source,
            "masked": (mask_value(value) if f["secret"] else value) if value else None,
            "db_stored": row is not None,
            "db_unreadable": row is not None and db_v is None,
            "updated_at": row.updated_at if row else None,
            "updated_by": row.updated_by if row else None,
        }
        if not f["secret"] and not value:
            item["masked"] = getattr(settings, name, None)  # 기본값 표시
        out.append(item)
    return out


def set_credentials(session: Session, settings: Settings, code: str, values: dict[str, str], actor: str) -> None:
    if code not in CREDENTIAL_FIELDS:
        raise CredentialStoreError("알 수 없는 제공처")
    allowed = {f["name"]: f for f in CREDENTIAL_FIELDS[code]}
    f = _fernet(settings)
    for name, value in values.items():
        if name not in allowed:
            raise CredentialStoreError(f"허용되지 않은 항목: {name}")
        value = (value or "").strip()
        if not value:
            raise CredentialStoreError(f"{name}: 빈 값은 저장할 수 없습니다(삭제 기능을 사용)")
        if len(value) > 2000 or any(c in value for c in "\r\n\t "):
            raise CredentialStoreError(f"{name}: 공백·줄바꿈이 포함되었거나 너무 깁니다")
        choices = allowed[name].get("choices")
        if choices and value not in choices:
            raise CredentialStoreError(f"{name}: {choices} 중 하나여야 합니다")
        token = f.encrypt(value.encode()).decode()
        row = session.get(ProviderCredential, name)
        if row is None:
            session.add(ProviderCredential(name=name, provider_code=code, ciphertext=token, updated_by=actor))
        else:
            row.ciphertext, row.updated_by = token, actor
        session.add(CredentialAuditLog(provider_code=code, name=name, action="set", actor=actor))
        if allowed[name]["secret"]:
            register_secrets([value])
    _invalidate_tokens(session, code)
    session.commit()


def delete_credential(session: Session, code: str, name: str, actor: str) -> bool:
    if name not in {f["name"] for f in CREDENTIAL_FIELDS.get(code, [])}:
        raise CredentialStoreError("허용되지 않은 항목")
    res = session.execute(delete(ProviderCredential).where(ProviderCredential.name == name))
    if res.rowcount:
        session.add(CredentialAuditLog(provider_code=code, name=name, action="delete", actor=actor))
        _invalidate_tokens(session, code)
    session.commit()
    return bool(res.rowcount)


def _invalidate_tokens(session: Session, code: str) -> None:
    """키가 바뀌면 이전 키로 발급받은 접근 토큰(KIS)을 폐기한다."""
    session.execute(delete(ProviderAuthToken).where(ProviderAuthToken.provider_code == code))
