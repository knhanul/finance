"""운영 CLI.

  python -m app.cli gen-secret               SECRET_KEY 생성
  python -m app.cli gen-encryption-key       CREDENTIAL_ENCRYPTION_KEY 생성(화면 입력 키 암호화)
  python -m app.cli seed                     기준 데이터(제공처·권한·지표 카탈로그) 등록
  python -m app.cli test-providers [code…]   실제 API 연결 테스트
  python -m app.cli enqueue <job_type> [json] 작업 등록
  python -m app.cli run-job <job_type> [json] 대기열을 거치지 않고 즉시 실행(디버그)
  python -m app.cli worker [--once]          Worker
  python -m app.cli scheduler                스케줄러
  python -m app.cli security-check [--scan DIR] [--env-file .env]  운영 보안 설정·키 노출 점검
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys

from app.core.config import get_settings
from app.core.security import configure_logging


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="nuni")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen-secret")
    sub.add_parser("gen-encryption-key")
    sub.add_parser("seed")
    tp = sub.add_parser("test-providers")
    tp.add_argument("codes", nargs="*")
    eq = sub.add_parser("enqueue")
    eq.add_argument("job_type")
    eq.add_argument("params", nargs="?", default="{}")
    eq.add_argument("--priority", type=int, default=100)
    rj = sub.add_parser("run-job")
    rj.add_argument("job_type")
    rj.add_argument("params", nargs="?", default="{}")
    wk = sub.add_parser("worker")
    wk.add_argument("--once", action="store_true")
    sub.add_parser("scheduler")
    sc = sub.add_parser("security-check")
    sc.add_argument("--scan", help="키 형식 문자열을 찾을 디렉터리(예: 저장소 루트)")
    sc.add_argument("--env-file", default=".env")
    args = ap.parse_args(argv)

    if args.cmd == "gen-secret":
        print(secrets.token_urlsafe(48))
        return 0
    if args.cmd == "gen-encryption-key":
        from cryptography.fernet import Fernet

        print(Fernet.generate_key().decode())
        return 0

    settings = get_settings()
    configure_logging(settings.log_level, settings.secret_values())
    if args.cmd == "security-check":
        from pathlib import Path

        from app.core.security_check import check_settings, scan_files

        found = check_settings(settings, Path(args.env_file))
        if args.scan:
            found += scan_files(Path(args.scan).resolve())
        mark = {"ok": "  ok ", "warn": " WARN", "fail": " FAIL"}
        for f in found:
            print(f"{mark[f.level]}  {f.key:28s} {f.message}")
        fails = sum(f.level == "fail" for f in found)
        print(f"결과: 실패 {fails} · 경고 {sum(f.level == 'warn' for f in found)} · 환경 {settings.app_env}")
        return 1 if fails else 0
    from app.db.session import _factory

    sf = _factory()

    if args.cmd == "seed":
        from app.services.seed import seed_reference_data

        with sf() as s:
            print(seed_reference_data(s))
        return 0
    if args.cmd == "test-providers":
        from app.services.provider_runtime import PROVIDER_CLASSES, build_provider

        for code in args.codes or list(PROVIDER_CLASSES):
            r = build_provider(code, settings, sf, archive=False).test_connection()
            print(json.dumps(r.to_dict(), ensure_ascii=False, default=str))
        return 0
    if args.cmd == "enqueue":
        from app.jobs import queue
        from app.jobs.handlers import REGISTRY, collection_blocked

        spec = REGISTRY[args.job_type]
        if reason := collection_blocked(settings, args.job_type):
            print(reason, file=sys.stderr)
            return 2
        with sf() as s:
            job, created = queue.enqueue(s, args.job_type, json.loads(args.params), priority=args.priority,
                                         provider_code=spec.provider, created_by="cli")
            print({"job_id": job.id if job else None, "created": created})
        return 0
    if args.cmd == "run-job":
        from app.jobs.handlers import REGISTRY, JobContext, collection_blocked

        if reason := collection_blocked(settings, args.job_type):
            print(reason, file=sys.stderr)
            return 2
        with sf() as s:
            res = REGISTRY[args.job_type].run(JobContext(s, settings, sf), json.loads(args.params))
            print(json.dumps(res, ensure_ascii=False, default=str, indent=2))
        return 0
    if args.cmd == "worker":
        from app.jobs.worker import worker_loop

        worker_loop(sf, settings, once=args.once)
        return 0
    if args.cmd == "scheduler":
        from app.jobs.worker import scheduler_loop

        scheduler_loop(sf)
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
