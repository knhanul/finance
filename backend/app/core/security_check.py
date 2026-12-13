"""v1.0 보안 점검(`python -m app.cli security-check`).

운영 설정이 안전한 값인지, 소스·문서에 실제 키처럼 보이는 문자열이 없는지 확인한다.
값 자체는 출력하지 않는다(길이·형식만 말한다). 점검 결과에 'fail' 이 있으면 종료 코드 1.
"""

from __future__ import annotations

import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from app.core.config import Settings

WEAK_DB_PASSWORDS = {"change_me", "changeme", "nuni", "postgres", "password", "secret", "1234", "admin"}


@dataclass
class Finding:
    key: str
    level: str  # ok | warn | fail
    message: str


def _secret_len(v) -> int:  # type: ignore[no-untyped-def]
    return len(v.get_secret_value()) if v is not None else 0


def check_settings(s: Settings, env_file: Path | None = None) -> list[Finding]:
    prod = s.app_env == "production"
    out: list[Finding] = []

    def add(key: str, ok: bool, msg_bad: str, msg_ok: str, *, severe: bool = True) -> None:
        out.append(Finding(key, "ok" if ok else ("fail" if severe else "warn"), msg_ok if ok else msg_bad))

    n = _secret_len(s.secret_key)
    state = "없습니다" if n == 0 else f"{n}자로 짧습니다"
    add("secret_key", n >= 32, f"SECRET_KEY 가 {state} (gen-secret 로 48바이트 이상)", f"SECRET_KEY {n}자", severe=prod)
    add("cookie_secure", s.cookie_secure or not prod, "운영인데 COOKIE_SECURE=false (HTTPS 에서만 쿠키 전송해야 함)",
        "세션 쿠키 Secure" if s.cookie_secure else "개발 환경: COOKIE_SECURE=false")
    origin = urlsplit(s.public_origin)
    add("public_origin", origin.scheme == "https" or not prod, "운영인데 PUBLIC_ORIGIN 이 https 가 아닙니다",
        f"PUBLIC_ORIGIN {origin.scheme}://{origin.hostname}")
    cors = [o.strip() for o in s.cors_origins.split(",") if o.strip()]
    add("cors_origins", "*" not in cors and (not prod or all(o.startswith("https://") for o in cors)),
        "CORS_ORIGINS 에 * 또는 http 출처가 있습니다", f"CORS 허용 출처 {len(cors)}개", severe=prod)
    add("admin", bool(s.admin_emails.strip() or s.admin_nuni_subs.strip()),
        "관리자(ADMIN_EMAILS·ADMIN_NUNI_SUBS)가 지정되지 않아 관리자 화면을 쓸 수 없습니다", "관리자 지정됨",
        severe=False)
    wt = _secret_len(s.finance_worker_token)
    add("worker_token", wt == 0 or wt >= 24, f"FINANCE_WORKER_TOKEN 이 {wt}자로 짧습니다(24자 이상)",
        "AI Worker 토큰 " + ("미설정(AI 작업 비활성)" if wt == 0 else f"{wt}자"), severe=prod)
    st = _secret_len(s.scheduler_api_token)
    add("scheduler_token", st == 0 or st >= 32, f"SCHEDULER_API_TOKEN 이 {st}자로 짧습니다(32자 이상)",
        "스케줄러(n8n) 토큰 " + ("미설정(스케줄러 API 비활성)" if st == 0 else f"{st}자"), severe=prod)
    add("credential_encryption_key", s.credential_encryption_key is not None,
        "CREDENTIAL_ENCRYPTION_KEY 미설정: 관리자 화면에서 API 키 입력 불가(.env 키만 사용)",
        "화면 입력 키 암호화 키 설정됨", severe=False)
    pw = (urlsplit(s.database_url).password or "").lower()
    add("db_password", pw not in WEAK_DB_PASSWORDS and len(pw) >= 12,
        "DB 비밀번호가 기본값이거나 12자 미만입니다", "DB 비밀번호 형식 양호", severe=prod)
    add("nas_tls", s.nas_verify_tls, "NAS_VERIFY_TLS=false: NAS 인증서를 확인하지 않습니다", "NAS TLS 인증서 확인",
        severe=False)
    tg = s.finance_telegram_bot_token is not None
    add("telegram", not tg or bool(s.finance_telegram_bot_username), "텔레그램 토큰은 있으나 봇 이름이 없습니다",
        "텔레그램 금융 봇 " + ("설정됨" if tg else "미설정(브리핑 비활성)"), severe=False)
    add("log_level", not (prod and s.log_level.upper() == "DEBUG"),
        "운영에서 LOG_LEVEL=DEBUG 는 요청 내용이 많이 남습니다", f"LOG_LEVEL {s.log_level}", severe=False)
    if env_file and env_file.exists():
        mode = stat.S_IMODE(env_file.stat().st_mode)
        add("env_file_mode", not mode & 0o077,
            f"{env_file.name} 권한 {oct(mode)}: 다른 사용자가 읽을 수 있습니다(chmod 600)",
            f"{env_file.name} 권한 {oct(mode)}", severe=False)
    return out


# 실제 키 형식(값은 출력하지 않음). 테스트용 가짜 값(TEST…, fake, smoke 등)은 건너뛴다.
SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("telegram_bot_token", re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b")),
    ("assigned_secret", re.compile(
        r"(?i)\b(?:KIS_APP_(?:KEY|SECRET)|DART_API_KEY|ECOS_API_KEY|PUBLIC_DATA_SERVICE_KEY|SECRET_KEY|"
        r"FINANCE_WORKER_TOKEN|FINANCE_TELEGRAM_BOT_TOKEN|NAS_WEBDAV_PASSWORD|POSTGRES_PASSWORD|"
        r"CREDENTIAL_ENCRYPTION_KEY|NUNI_ID_CLIENT_SECRET)[ \t]*=[ \t]*['\"]?([A-Za-z0-9+/=_%.-]{16,})")),
]
PLACEHOLDER = re.compile(r"(?i)change_?me|example|placeholder|test|fake|smoke|dummy|xxxx|your[_-]")
SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", ".next", "var", "dist", "build"}
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".md", ".yml", ".yaml", ".json", ".toml", ".sh", ".env", ".example",
                 ".txt", ".cfg", ".ini", ""}


def scan_files(root: Path, max_bytes: int = 2_000_000) -> list[Finding]:
    hits: list[Finding] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            p = Path(dirpath) / name
            if name == ".env" or (p.suffix not in TEXT_SUFFIXES and not name.startswith(".env")):
                continue  # 실제 .env 는 저장소에 없어야 하며, 있으면 권한 점검에서 다룬다
            try:
                if p.stat().st_size > max_bytes:
                    continue
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for kind, pat in SECRET_PATTERNS:
                for m in pat.finditer(text):
                    val = m.group(m.lastindex or 0)
                    if PLACEHOLDER.search(val):
                        continue
                    line = text.count("\n", 0, m.start()) + 1
                    hits.append(Finding(f"secret:{kind}", "fail",
                                        f"{p.relative_to(root)}:{line} 실제 키로 보이는 값({len(val)}자)"))
    return hits or [Finding("secret_scan", "ok", f"{root} 에서 키 형식 문자열 없음")]
