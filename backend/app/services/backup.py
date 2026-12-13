"""DB 백업 상태 조회와 NAS 사본 전송.

백업 자체는 docker compose 의 backup 서비스(scripts/backup/pg_backup.sh)가 만든다.
이 모듈은 그 결과(latest.json, restore_check.json, *.dump)를 읽기만 하고,
NAS 가 설정돼 있으면 덤프와 .sha256 을 finance/backups/postgres/YYYY/MM/ 로 복사한다.
업로드한 파일은 system_settings['backup.nas_uploaded'] 에 기록해 중복 전송을 막는다.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import SystemSetting
from app.storage.archive import WebDavClient

log = logging.getLogger(__name__)

UPLOADED_KEY = "backup.nas_uploaded"
STALE_HOURS = 36  # 매일 백업이므로 36시간 넘게 새 백업이 없으면 경고


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def list_dumps(root: Path) -> list[dict[str, Any]]:
    base = root / "postgres"
    if not base.is_dir():
        return []
    out = []
    for f in sorted(base.glob("*/*/*.dump"), reverse=True):
        st = f.stat()
        out.append({"file": f.relative_to(root).as_posix(), "size_bytes": st.st_size,
                    "modified_at": datetime.fromtimestamp(st.st_mtime, UTC).isoformat(),
                    "has_sha256": f.with_name(f.name + ".sha256").exists()})
    return out


def _uploaded(session: Session) -> dict[str, str]:
    row = session.get(SystemSetting, UPLOADED_KEY)
    return dict(row.value or {}) if row else {}


def status(session: Session, settings: Settings, *, now: datetime | None = None) -> dict[str, Any]:
    root = Path(settings.backup_dir)
    now = now or datetime.now(UTC)
    latest = _read_json(root / "postgres" / "latest.json")
    restore = _read_json(root / "postgres" / "restore_check.json")
    dumps = list_dumps(root)
    uploaded = _uploaded(session)
    issues: list[str] = []
    if not root.is_dir():
        issues.append("백업 디렉터리가 없습니다(backup 서비스·볼륨 확인).")
    elif not dumps:
        issues.append("백업 파일이 없습니다.")
    if latest and latest.get("status") != "ok":
        issues.append(f"최근 백업 실패: {latest.get('error')}")
    if dumps:
        age_h = (now - datetime.fromisoformat(dumps[0]["modified_at"])).total_seconds() / 3600
        if age_h > STALE_HOURS:
            issues.append(f"최근 백업이 {age_h:.0f}시간 전입니다.")
    if restore is None:
        issues.append("복구 테스트 기록이 없습니다.")
    elif restore.get("status") == "failed":
        issues.append("최근 복구 테스트 실패")
    if settings.nas_webdav_url and dumps and dumps[0]["file"] not in uploaded:
        issues.append("최신 백업이 아직 NAS 로 복사되지 않았습니다.")
    for d in dumps:
        d["nas_uploaded_at"] = uploaded.get(d["file"])
    return {
        "backup_dir": str(root),
        "status": "ok" if not issues else ("error" if any("실패" in i for i in issues) else "warning"),
        "issues": issues,
        "latest": latest,
        "restore_check": restore,
        "dumps": dumps[:60],
        "count": len(dumps),
        "total_bytes": sum(d["size_bytes"] for d in dumps),
        "nas_configured": bool(settings.nas_webdav_url),
    }


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def upload_to_nas(session: Session, settings: Settings, *, client: WebDavClient | None = None,
                  limit: int = 10) -> dict[str, Any]:
    """아직 올리지 않은 덤프를 NAS 로 복사한다. sha256 사이드카와 대조한 뒤 올리고, 원격 크기를 확인한다."""
    if not settings.nas_webdav_url:
        return {"skipped": "nas_not_configured", "uploaded": 0}
    root = Path(settings.backup_dir)
    uploaded = _uploaded(session)
    todo = [d for d in reversed(list_dumps(root)) if d["file"] not in uploaded][-limit:]
    dav = client or WebDavClient(settings)
    done, failed = [], []
    for d in todo:
        path = root / d["file"]
        rel = "backups/" + d["file"]
        try:
            side = path.with_name(path.name + ".sha256")
            if side.exists() and side.read_text().split()[0] != _sha256(path):
                raise RuntimeError("sha256 불일치(로컬 덤프 손상)")
            with path.open("rb") as f:
                dav.put_stream(rel, f, path.stat().st_size)
            remote = dav.size(rel)
            if remote is not None and remote != path.stat().st_size:
                raise RuntimeError(f"원격 크기 불일치 {remote} != {path.stat().st_size}")
            if side.exists():
                dav.put(rel + ".sha256", side.read_bytes())
            uploaded[d["file"]] = datetime.now(UTC).isoformat()
            done.append(d["file"])
        except Exception as e:  # noqa: BLE001 - 파일별 실패는 기록하고 다음 실행 때 다시 시도
            failed.append({"file": d["file"], "error": str(e)[:200]})
            log.warning("백업 NAS 전송 실패 %s: %s", d["file"], e)
    # 로컬에서 정리된 파일 기록은 오래 쌓이지 않게 현재 목록 기준으로 줄인다
    present = {d["file"] for d in list_dumps(root)}
    uploaded = {k: v for k, v in uploaded.items() if k in present}
    row = session.get(SystemSetting, UPLOADED_KEY)
    if row is None:
        session.add(SystemSetting(key=UPLOADED_KEY, value=uploaded, description="NAS 로 복사한 DB 백업 파일"))
    else:
        row.value = uploaded
    session.commit()
    return {"uploaded": len(done), "files": done, "failed": failed, "pending": len(todo) - len(done)}
