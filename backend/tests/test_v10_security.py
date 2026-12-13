"""v1.0 ③ 보안 검증·데이터 공개 권한 검토 테스트(가짜 데이터, 외부 호출 없음)."""

from __future__ import annotations

import re
from datetime import UTC, datetime

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import update

from app.api.deps import get_session_factory
from app.core.config import get_settings
from app.core.security_check import check_settings, scan_files
from app.db.models import DataLicense
from app.jobs.handlers import REGISTRY, JobContext
from app.services import license_review
from tests.conftest import USER_SUB, make_settings, session_cookie
from tests.test_v05_hidden import HDAYS, seed_hidden

PREFIXES = ("/api/admin", "/api/me", "/api/ai-worker", "/api/scheduler", "/api/public", "/api/auth", "/api/health")
# 권한이 없을 때 공개 응답에 숫자로 나오면 안 되는 시세·점수 파생 키
SENSITIVE_KEYS = {"close", "change_rate", "score", "ret_cw", "ret_eq", "market_cap", "trading_value",
                  "relative_pp", "return_pct", "ret_5", "ret_20", "ret_60", "level", "up_ratio"}
# 시세와 무관한 같은 이름의 키(지식 그래프 노드의 테마 계층 단계 등)
NOT_SENSITIVE = (re.compile(r"^\.nodes\[\d+\]\.level$"),)


def _app(settings, sf):
    from app.api.main import create_app

    app = create_app()
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_session_factory] = lambda: sf
    return app


def _fill(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", path)


def _routes(app) -> list[tuple[str, str]]:
    """OpenAPI 스키마 기준 전체 경로(FastAPI 내부 라우트 구조와 무관). 숨긴 경로는 별도로 더한다."""
    out = [(m.upper(), path) for path, ops in app.openapi()["paths"].items() for m in ops
           if m.upper() not in ("HEAD", "OPTIONS")]
    hidden = [(m, r.path) for r in app.routes if isinstance(r, APIRoute) and not r.include_in_schema
              for m in sorted(r.methods) if m not in ("HEAD", "OPTIONS")]
    return sorted(set(out + hidden))


@pytest.mark.db
def test_every_route_is_guarded(sf, tmp_path):
    settings = make_settings(tmp_path, finance_worker_token=SecretStr("w" * 32))
    app = _app(settings, sf)
    c = TestClient(app)
    routes = _routes(app)
    assert len(routes) > 100
    stray = [p for _, p in routes if not p.startswith(PREFIXES)]
    assert not stray, f"분류되지 않은 경로: {stray}"
    user = session_cookie(settings, USER_SUB)
    evil = {**session_cookie(settings), "Origin": "https://evil.example"}
    checked = {"admin": 0, "me": 0, "worker": 0}
    for method, path in routes:
        url = _fill(path)
        if path.startswith("/api/admin"):
            assert c.request(method, url).status_code == 401, (method, path)
            assert c.request(method, url, headers=user).status_code == 403, (method, path)
            if method != "GET":
                assert c.request(method, url, headers=evil).status_code == 403, ("origin", method, path)
            checked["admin"] += 1
        elif path.startswith("/api/me"):
            assert c.request(method, url).status_code == 401, (method, path)
            if method != "GET":
                r = c.request(method, url, headers={**session_cookie(settings, USER_SUB), "Origin": "https://evil.example"})
                assert r.status_code == 403, ("origin", method, path)
            checked["me"] += 1
        elif path.startswith("/api/ai-worker"):
            assert c.request(method, url).status_code == 401, (method, path)
            assert c.request(method, url, headers={"Authorization": "Bearer wrong", "X-Worker-Id": "x"}
                             ).status_code == 401, (method, path)
            checked["worker"] += 1
        elif path.startswith("/api/scheduler"):
            # 토큰 미설정이면 503(비활성), 설정됐으면 토큰 없음·오류 모두 401
            assert c.request(method, url).status_code in (401, 503), (method, path)
            assert c.request(method, url, headers={"X-Scheduler-Token": "wrong"}).status_code in (401, 503), (method, path)
            checked["scheduler"] = checked.get("scheduler", 0) + 1
    assert checked["admin"] > 80 and checked["me"] >= 10 and checked["worker"] >= 3 and checked.get("scheduler", 0) >= 1


def test_public_routes_are_in_license_review():
    from app.api.main import create_app

    public = {p.removeprefix("/api/public") for _, p in _routes(create_app()) if p.startswith("/api/public")}
    missing = public - license_review.ROUTES
    assert not missing, f"공개 권한 검토 목록(license_review.FEATURES)에 없는 공개 API: {missing}"
    assert not license_review.ROUTES - public, "검토 목록에만 있고 실제로 없는 경로"


def _walk(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            here = f"{path}.{k}"
            if k in SENSITIVE_KEYS and isinstance(v, int | float) and not isinstance(v, bool) \
                    and not any(x.match(here) for x in NOT_SENSITIVE):
                yield here
            yield from _walk(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj[:50]):
            yield from _walk(v, f"{path}[{i}]")


@pytest.mark.db
def test_no_numbers_leak_without_public_web(sf, tmp_path):
    """권한이 모두 '미확인'이면 어떤 공개 응답에도 시세·점수 숫자가 없어야 한다."""
    settings = make_settings(tmp_path)
    seed_hidden(sf)
    d = HDAYS[-1].isoformat()
    with sf() as s:
        ctx = JobContext(session=s, settings=settings, session_factory=sf)
        for jt, p in [("analysis.market_summary", {"trade_date": d}), ("analysis.leaders", {"trade_date": d}),
                      ("themes.scores", {"trade_date": d}), ("analysis.hidden", {"trade_date": d}),
                      ("archive.snapshots", {}), ("reports.build", {"kind": "daily", "trade_date": d})]:
            REGISTRY[jt].run(ctx, p)
        s.execute(update(DataLicense).values(public_web="unverified"))
        s.commit()
    c = TestClient(_app(settings, sf))
    paths = ["/home", "/stories", "/market", "/indices", "/macro", "/leaders", "/flows", "/themes", "/hidden",
             "/stocks/800001", f"/timemachine?date={d}", "/similar", "/history/leaders", "/history/themes",
             "/longterm", "/graph", "/reports", "/reports/1"]
    leaks = {}
    for p in paths:
        r = c.get("/api/public" + p)
        assert r.status_code in (200, 404), (p, r.status_code)
        found = list(_walk(r.json()))
        if found:
            leaks[p] = found[:5]
    r = c.post("/api/public/hidden/search", json={"conditions": {}})
    assert r.status_code in (200, 400, 422) and not list(_walk(r.json()))
    assert not leaks, leaks


@pytest.mark.db
def test_security_headers(sf, tmp_path):
    settings = make_settings(tmp_path)
    c = TestClient(_app(settings, sf))
    r = c.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "no-store" not in r.headers.get("cache-control", "")
    assert c.get("/api/me").headers["cache-control"] == "no-store"
    assert c.get("/api/admin/jobs").headers["cache-control"] == "no-store"
    assert c.get("/api/auth/me").headers["cache-control"] == "no-store"


def test_security_check_settings(tmp_path):
    good = make_settings(tmp_path, app_env="production", secret_key=SecretStr("k" * 48), cookie_secure=True,
                         public_origin="https://finance.example.kr", cors_origins="https://finance.example.kr",
                         database_url="postgresql+psycopg://nuni:Str0ng-Passw0rd-xyz@db:5432/nuni",
                         finance_worker_token=SecretStr("t" * 32),
                         credential_encryption_key=SecretStr("x" * 44))
    env = tmp_path / ".env"
    env.write_text("SECRET_KEY=\n")
    env.chmod(0o600)
    res = {f.key: f.level for f in check_settings(good, env)}
    assert "fail" not in res.values(), res
    bad = make_settings(tmp_path, app_env="production", secret_key=SecretStr("short"), cookie_secure=False,
                        public_origin="http://finance.example.kr", cors_origins="*",
                        database_url="postgresql+psycopg://nuni:CHANGE_ME@db:5432/nuni",
                        finance_worker_token=SecretStr("abc"), log_level="DEBUG",
                        finance_telegram_bot_token=SecretStr("1"), finance_telegram_bot_username="")
    env.chmod(0o644)
    res = {f.key: f.level for f in check_settings(bad, env)}
    for k in ("secret_key", "cookie_secure", "public_origin", "cors_origins", "db_password", "worker_token"):
        assert res[k] == "fail", (k, res)
    assert res["env_file_mode"] == "warn" and res["log_level"] == "warn" and res["telegram"] == "warn"
    dev = {f.key: f.level for f in check_settings(make_settings(tmp_path, secret_key=None))}
    assert dev["secret_key"] == "warn"  # 개발 환경은 경고만


def test_secret_scan(tmp_path):
    (tmp_path / "ok.env.example").write_text("SECRET_KEY=\nDART_API_KEY=\nKIS_APP_KEY=your-app-key-here-0000\n")
    (tmp_path / "node_modules").mkdir()
    token = "123456789:AA" + "b" * 33
    (tmp_path / "node_modules" / "x.js").write_text(token)  # 제외 디렉터리
    assert [f.level for f in scan_files(tmp_path)] == ["ok"]
    (tmp_path / "config.py").write_text(f'BOT = "{token}"\nDART_API_KEY = "0123456789abcdef0123456789abcdef01234567"\n')
    hits = scan_files(tmp_path)
    assert {f.key for f in hits} == {"secret:telegram_bot_token", "secret:assigned_secret"}
    assert all(token not in f.message and "0123456789abcdef" not in f.message for f in hits)  # 값은 출력 안 함


@pytest.mark.db
def test_license_review(sf, tmp_path):
    with sf() as s:
        r = license_review.review(s)
    st = {f["key"]: f["status"] for f in r["features"]}
    assert st["leaders"] == "blocked" and st["graph"] == "partial" and st["telegram"] == "blocked"
    assert not r["unregistered_datasets"]
    assert all(not d["issues"] for d in r["datasets"])  # 아무것도 허용 안 됨 → 지적 없음
    with sf() as s:
        s.execute(update(DataLicense).where(DataLicense.provider_code == "public_data",
                                            DataLicense.dataset == "stock_price_info")
                  .values(public_web="allowed", third_party="conditional", terms_url=None, notes=""))
        s.commit()
        r = license_review.review(s)
    st = {f["key"]: f for f in r["features"]}
    assert st["similar"]["status"] == "open" and st["leaders"]["status"] == "partial"
    assert st["telegram"]["status"] == "partial" and st["indices"]["status"] == "blocked"
    prices = next(d for d in r["datasets"] if d["dataset"] == "public_data/stock_price_info")
    joined = " ".join(prices["issues"])
    assert "확인일" in joined and "약관 주소" in joined and "조건" in joined and "재배포" in joined
    with sf() as s:
        s.execute(update(DataLicense).where(DataLicense.provider_code == "public_data",
                                            DataLicense.dataset == "stock_price_info")
                  .values(verified_at=datetime.now(UTC), verified_by="관리자", terms_url="https://www.data.go.kr/",
                          notes="출처 표시 조건", redistribution="allowed"))
        s.commit()
        prices = next(d for d in license_review.review(s)["datasets"]
                      if d["dataset"] == "public_data/stock_price_info")
    assert prices["issues"] == []
    c = TestClient(_app(make_settings(tmp_path), sf))
    assert c.get("/api/admin/license-review").status_code == 401
    ok = c.get("/api/admin/license-review", headers=session_cookie(make_settings(tmp_path))).json()
    assert ok["counts"]["open"] >= 1 and "public_web" in ok["scopes"]
