"""v1.0 ④ 장애 복구·백업 검증.

- 작업 큐: 작업자가 죽어 running 으로 남은 작업, 응답 없는 AI Worker 의 lease 만료
- 스케줄러: 재시작 뒤 같은 날 늦게 깨어나도 한 번만 실행(중복 없음)
- /api/health: DB 장애 시 503
- 백업: pg_backup.sh 로 실제 덤프 → restore_test.sh --strict 로 임시 DB 복원·대조(pg_dump 가 있을 때만)
- NAS 복사: WebDAV 는 MockTransport(실제 NAS 연동 검증 아님)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.ai import jobs as ai_jobs
from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.timeutil import KST
from app.db.models import AiJob, DataCollectionJob, SystemSetting
from app.jobs import queue
from app.jobs.worker import STATE_KEY, scheduler_tick
from app.services import backup
from app.storage.archive import WebDavClient
from tests.conftest import TEST_DB, make_settings, session_cookie

SCRIPTS = Path(__file__).parents[2] / "scripts" / "backup"


def _app(settings, sf):
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    return app


# ── 작업 큐 복구 ──────────────────────────────────────────────
@pytest.mark.db
def test_stale_running_job_is_requeued_and_runs_once(sf):
    with sf() as s:
        job, created = queue.enqueue(s, "nas.sync", {}, dedupe_key="t:stale")
        assert created
        claimed = queue.claim(s, "worker-dead")
        assert claimed.id == job.id and claimed.status == "running"
        # 작업자가 죽어 3시간째 running
        s.execute(update(DataCollectionJob).where(DataCollectionJob.id == job.id)
                  .values(locked_at=datetime.now(UTC) - timedelta(hours=3)))
        s.commit()
        # 막 시작한 다른 작업은 건드리지 않는다
        fresh, _ = queue.enqueue(s, "nas.sync", {}, dedupe_key="t:fresh")
        queue.claim(s, "worker-alive")
        assert queue.requeue_stale(s) == 1
        s.refresh(job)
        assert job.status == "queued" and job.locked_by is None and job.error == "stale lock requeued"
        assert s.get(DataCollectionJob, fresh.id).status == "running"
        # 다시 등록해도 같은 작업이 하나만 있다(중복 실행 방지)
        again, created = queue.enqueue(s, "nas.sync", {}, dedupe_key="t:stale")
        assert not created and again.id == job.id
        assert queue.claim(s, "worker-new").id == job.id


@pytest.mark.db
def test_ai_lease_expiry_requeues_then_fails_after_max_attempts(sf):
    with sf() as s:
        job = AiJob(job_type="market_summary", dedupe_key="t:lease", status="leased", request_json={},
                    schema_version="1", attempts=1, max_attempts=2, lease_owner="mac-1",
                    lease_expires_at=datetime.now(UTC) - timedelta(minutes=1), created_by="test")
        alive = AiJob(job_type="market_summary", dedupe_key="t:alive", status="leased", request_json={},
                      schema_version="1", attempts=1, lease_owner="mac-2",
                      lease_expires_at=datetime.now(UTC) + timedelta(minutes=10), created_by="test")
        s.add_all([job, alive])
        s.commit()
        assert ai_jobs.requeue_expired(s) == 1
        s.refresh(job)
        assert job.status == "queued" and job.lease_owner is None
        assert s.get(AiJob, alive.id).status == "leased"
        # 두 번째도 응답이 없으면 재시도 한도 초과로 실패 처리(무한 반복 없음)
        job.status, job.attempts, job.lease_owner = "leased", 2, "mac-1"
        job.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
        s.commit()
        assert ai_jobs.requeue_expired(s) == 1
        s.refresh(job)
        assert job.status == "failed" and "재시도 한도" in job.error


@pytest.mark.db
def test_scheduler_catches_up_same_day_once_and_survives_state_loss(sf):
    tue_1600 = datetime(2026, 12, 8, 16, 0, tzinfo=KST)  # 화요일
    fired = scheduler_tick(sf, tue_1600, make_settings())
    assert "data_accuracy" in fired and "market_snapshots" in fired  # 늦게 깨어나도 그날 몫은 실행
    assert "weekly_report" not in fired and "dart_financials" not in fired  # 토요일·21:00 작업은 아직
    with sf() as s:
        n_jobs = len(s.scalars(select(DataCollectionJob)).all())
    assert n_jobs == len(fired)
    # 같은 날 다시 깨어나도 다시 등록하지 않는다
    assert scheduler_tick(sf, tue_1600 + timedelta(minutes=5), make_settings()) == []
    # 상태 기록이 사라져도(복원·초기화) 같은 날 작업은 dedupe_key 로 중복 등록되지 않는다
    with sf() as s:
        s.delete(s.get(SystemSetting, STATE_KEY))
        s.commit()
    scheduler_tick(sf, tue_1600 + timedelta(minutes=10), make_settings())
    with sf() as s:
        assert len(s.scalars(select(DataCollectionJob)).all()) == n_jobs
    # 다음 날은 다시 실행
    assert "data_accuracy" in scheduler_tick(sf, tue_1600 + timedelta(days=1), make_settings())


# ── 헬스체크 ──────────────────────────────────────────────────
@pytest.mark.db
def test_health_ok_and_503_when_db_down(sf, tmp_path):
    settings = make_settings(tmp_path)
    assert TestClient(_app(settings, sf)).get("/api/health").json()["status"] == "ok"
    dead = sessionmaker(bind=create_engine("postgresql+psycopg://nobody:x@127.0.0.1:1/none",
                                           connect_args={"connect_timeout": 2}))
    r = TestClient(_app(settings, dead)).get("/api/health")
    assert r.status_code == 503
    body = r.json()
    assert body["status"] == "degraded" and "nobody" not in r.text and "127.0.0.1" not in r.text


# ── 백업 상태·NAS 복사 ───────────────────────────────────────
def _fake_dump(root: Path, name: str, content: bytes, *, sha: bool = True) -> Path:
    import hashlib

    d = root / "postgres" / "2026" / "12"
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.write_bytes(content)
    if sha:
        (d / (name + ".sha256")).write_text(f"{hashlib.sha256(content).hexdigest()}  {name}\n")
    return f


@pytest.mark.db
@pytest.mark.mock
def test_backup_status_and_nas_upload(sf, tmp_path):
    root = tmp_path / "backups"
    settings = make_settings(tmp_path, backup_dir=root)
    with sf() as s:
        st = backup.status(s, settings)
        assert st["status"] == "warning" and st["count"] == 0

    _fake_dump(root, "nuni_20261212_023000.dump", b"A" * 3000)
    newest = _fake_dump(root, "nuni_20261213_023000.dump", b"B" * 5000)
    (root / "postgres" / "latest.json").write_text(json.dumps({"status": "ok", "file": "x", "size_bytes": 5000}))
    (root / "postgres" / "restore_check.json").write_text(json.dumps({"status": "ok", "tables": 60}))
    with sf() as s:
        st = backup.status(s, settings)
    assert st["status"] == "ok", st["issues"]
    assert st["count"] == 2 and st["dumps"][0]["file"].endswith("20261213_023000.dump")

    # NAS(WebDAV) — Mock
    store: dict[str, bytes] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "MKCOL":
            return httpx.Response(201)
        if req.method == "PUT":
            store[req.url.path] = req.read()
            return httpx.Response(201)
        if req.method == "HEAD":
            body = store.get(req.url.path)
            return httpx.Response(200 if body is not None else 404,
                                  headers={"content-length": str(len(body or b""))})
        return httpx.Response(405)

    nas = make_settings(tmp_path, backup_dir=root, nas_webdav_url="https://nas.test/dav",
                        nas_webdav_username="u", nas_webdav_password=SecretStr("p"))
    dav = WebDavClient(nas, client=httpx.Client(transport=httpx.MockTransport(handler)))
    with sf() as s:
        assert "NAS" in " ".join(backup.status(s, nas)["issues"])
        r = backup.upload_to_nas(s, nas, client=dav)
        assert r["uploaded"] == 2 and not r["failed"]
        assert store["/dav/finance/backups/postgres/2026/12/nuni_20261213_023000.dump"] == b"B" * 5000
        assert "/dav/finance/backups/postgres/2026/12/nuni_20261213_023000.dump.sha256" in store
        # 이미 올린 파일은 다시 올리지 않는다
        assert backup.upload_to_nas(s, nas, client=dav)["uploaded"] == 0
        st = backup.status(s, nas)
        assert st["status"] == "ok" and all(d["nas_uploaded_at"] for d in st["dumps"])

        # 손상된 덤프(sha256 불일치)는 올리지 않고 실패로 남긴다
        bad = _fake_dump(root, "nuni_20261214_023000.dump", b"C" * 100)
        bad.write_bytes(b"corrupted")
        r = backup.upload_to_nas(s, nas, client=dav)
        assert r["uploaded"] == 0 and "sha256" in r["failed"][0]["error"]
    assert newest.exists()

    # 관리자 화면 API
    c = TestClient(_app(settings, sf))
    assert c.get("/api/admin/backups").status_code == 401
    body = c.get("/api/admin/backups", headers=session_cookie(settings)).json()
    assert body["count"] == 3 and body["restore_check"]["status"] == "ok"


@pytest.mark.db
def test_backup_status_flags_failures_and_stale(sf, tmp_path):
    root = tmp_path / "b"
    settings = make_settings(tmp_path, backup_dir=root)
    f = _fake_dump(root, "nuni_old.dump", b"x")
    old = (datetime.now(UTC) - timedelta(days=3)).timestamp()
    os.utime(f, (old, old))
    (root / "postgres" / "latest.json").write_text(json.dumps({"status": "failed", "error": "pg_dump 실패"}))
    (root / "postgres" / "restore_check.json").write_text(json.dumps({"status": "failed"}))
    with sf() as s:
        st = backup.status(s, settings)
    assert st["status"] == "error"
    text = " ".join(st["issues"])
    assert "최근 백업 실패" in text and "시간 전" in text and "복구 테스트 실패" in text


# ── 실제 pg_dump / 복원 테스트 ───────────────────────────────
def _pg_bin() -> str | None:
    for d in [*os.environ.get("PATH", "").split(os.pathsep), "/usr/lib/postgresql/16/bin"]:
        if d and shutil.which("pg_dump", path=d) and shutil.which("pg_restore", path=d):
            return d
    return None


@pytest.mark.db
def test_backup_and_restore_scripts_against_test_db(sf, tmp_path):
    pg = _pg_bin()
    if pg is None:
        pytest.skip("pg_dump/pg_restore 없음")
    url = make_url(TEST_DB)
    with sf() as s:  # 복원 대조용 데이터 몇 줄
        queue.enqueue(s, "nas.sync", {}, dedupe_key="t:backup")
    env = {**os.environ, "PATH": f"{pg}{os.pathsep}{os.environ.get('PATH', '')}",
           "PGHOST": url.host or "127.0.0.1", "PGPORT": str(url.port or 5432), "PGUSER": url.username or "",
           "PGPASSWORD": url.password or "", "PGDATABASE": url.database or "", "BACKUP_DIR": str(tmp_path)}
    r = subprocess.run(["bash", str(SCRIPTS / "pg_backup.sh")], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    pw = url.password or ""
    if len(pw) >= 6 and pw not in (url.database or "") and pw not in (url.username or ""):
        assert pw not in r.stdout + r.stderr  # 비밀번호를 출력하지 않는다
    assert "PGPASSWORD" not in r.stdout + r.stderr
    latest = json.loads((tmp_path / "postgres" / "latest.json").read_text())
    assert latest["status"] == "ok" and latest["toc_entries"] > 50
    dump = tmp_path / latest["file"]
    assert dump.exists() and dump.with_name(dump.name + ".sha256").exists()

    r = subprocess.run(["bash", str(SCRIPTS / "restore_test.sh"), str(dump), "--strict"], env=env,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
    rc = json.loads((tmp_path / "postgres" / "restore_check.json").read_text())
    assert rc["status"] == "ok" and rc["tables"] >= 60 and rc["rows"] > 0
    assert rc["alembic_live"] == rc["alembic_restored"] and not rc["count_diffs"] and not rc["missing_tables"]

    settings = make_settings(tmp_path, backup_dir=tmp_path)
    with sf() as s:
        st = backup.status(s, settings)
    assert st["status"] == "ok", st["issues"]

    # 손상된 덤프는 복원 테스트에서 실패해야 한다
    dump.write_bytes(dump.read_bytes()[:2000])
    r = subprocess.run(["bash", str(SCRIPTS / "restore_test.sh"), str(dump)], env=env,
                       capture_output=True, text=True, timeout=120)
    assert r.returncode != 0 and "sha256" in r.stdout + r.stderr
    # 임시 복원 DB 는 남지 않는다
    with create_engine(TEST_DB).connect() as c:
        left = c.execute(text("select count(*) from pg_database where datname like '%restore_check%'")).scalar()
    assert left == 0
