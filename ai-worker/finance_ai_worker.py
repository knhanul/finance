#!/usr/bin/env python3
"""금융 AI Worker (MacBook 에서 실행, Python 3.10+ 표준 라이브러리만 사용).

금융 서버의 AI 작업 대기열을 조회(Pull)하고, 설정한 명령(AI_COMMAND)으로 OpenClaw 를 호출해
결과를 서버에 제출한다. 기존 OpenClaw·텔레그램 설정은 건드리지 않으며 별도 프로세스로 동작한다.

  - AI_COMMAND 는 표준입력으로 프롬프트를 받아 표준출력으로 AI 응답을 내는 명령이어야 한다.
    설치된 OpenClaw 의 공식 CLI/API 사용법을 확인해 직접 지정한다(이 스크립트는 OpenClaw 명령을 추측하지 않는다).
  - 명령이 실패하면 실패를 보고할 뿐 대체 응답을 만들지 않는다.
  - 서버 연결은 WireGuard 내부 주소 또는 HTTPS 를 사용한다.

사용:
  python3 finance_ai_worker.py --env finance-ai-worker.env --check   # 연결·인증만 확인
  python3 finance_ai_worker.py --env finance-ai-worker.env --once    # 작업 하나만 처리
  python3 finance_ai_worker.py --env finance-ai-worker.env           # 계속 실행(systemd 권장)
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("finance-ai-worker")


@dataclass
class Config:
    api_base: str
    token: str
    worker_id: str
    ai_command: list[str]
    ai_provider: str = "openclaw"
    ai_model: str | None = None
    job_types: list[str] = field(default_factory=list)
    poll_seconds: float = 30.0
    command_timeout: float = 600.0
    heartbeat_seconds: float = 120.0
    quota_patterns: list[str] = field(default_factory=lambda: [r"rate.?limit", r"quota", r"usage limit",
                                                               r"한도", r"too many requests"])
    verify_tls: bool = True

    @classmethod
    def from_env(cls, env: dict[str, str]) -> Config:
        missing = [k for k in ("FINANCE_API_BASE", "FINANCE_WORKER_TOKEN", "AI_COMMAND") if not env.get(k)]
        if missing:
            raise SystemExit(f"설정 누락: {', '.join(missing)}")
        cfg = cls(
            api_base=env["FINANCE_API_BASE"].rstrip("/"),
            token=env["FINANCE_WORKER_TOKEN"],
            worker_id=env.get("WORKER_ID") or f"macbook-{os.uname().nodename}",
            ai_command=shlex.split(env["AI_COMMAND"]),
            ai_provider=env.get("AI_PROVIDER", "openclaw"),
            ai_model=env.get("AI_MODEL") or None,
            job_types=[t for t in env.get("JOB_TYPES", "").split(",") if t],
            poll_seconds=float(env.get("POLL_SECONDS", 30)),
            command_timeout=float(env.get("AI_COMMAND_TIMEOUT", 600)),
            heartbeat_seconds=float(env.get("HEARTBEAT_SECONDS", 120)),
            verify_tls=env.get("VERIFY_TLS", "true").lower() != "false",
        )
        if env.get("QUOTA_PATTERNS"):
            cfg.quota_patterns = [p for p in env["QUOTA_PATTERNS"].split("|") if p]
        return cfg


def load_env_file(path: str | None) -> dict[str, str]:
    env = dict(os.environ)
    if not path:
        return env
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            env[k.strip()] = v
    return env


class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status = status


class Client:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._ctx = None
        if not cfg.verify_tls:
            import ssl

            self._ctx = ssl._create_unverified_context()  # noqa: S323 — 내부망 자체서명 인증서용(명시적 설정 시에만)

    def request(self, method: str, path: str, body: dict[str, Any] | None = None,
                query: dict[str, str] | None = None) -> dict[str, Any]:
        url = self.cfg.api_base + path + (f"?{urllib.parse.urlencode(query)}" if query else "")
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self.cfg.token}", "X-Worker-Id": self.cfg.worker_id,
            "Content-Type": "application/json", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60, context=self._ctx) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise ApiError(e.code, e.read().decode("utf-8", "replace")) from e

    def ping(self) -> dict[str, Any]:
        return self.request("GET", "/api/ai-worker/ping")

    def next_job(self) -> dict[str, Any]:
        q = {"types": ",".join(self.cfg.job_types)} if self.cfg.job_types else None
        return self.request("GET", "/api/ai-worker/jobs/next", query=q)

    def heartbeat(self, job_id: int) -> None:
        self.request("POST", f"/api/ai-worker/jobs/{job_id}/heartbeat")

    def result(self, job_id: int, raw_text: str, latency_ms: int) -> dict[str, Any]:
        return self.request("POST", f"/api/ai-worker/jobs/{job_id}/result", {
            "raw_text": raw_text, "model": self.cfg.ai_model, "ai_provider": self.cfg.ai_provider,
            "latency_ms": latency_ms})

    def fail(self, job_id: int, error: str, error_type: str = "error") -> dict[str, Any]:
        return self.request("POST", f"/api/ai-worker/jobs/{job_id}/fail", {"error": error[:4000],
                                                                            "error_type": error_type})


@dataclass
class CommandResult:
    ok: bool
    stdout: str
    error: str = ""
    error_type: str = "error"
    latency_ms: int = 0


def run_ai_command(cfg: Config, prompt: str) -> CommandResult:
    started = time.monotonic()
    try:
        p = subprocess.run(cfg.ai_command, input=prompt, capture_output=True, text=True,
                           timeout=cfg.command_timeout, check=False)
    except subprocess.TimeoutExpired:
        return CommandResult(False, "", f"AI 명령 시간 초과({cfg.command_timeout:.0f}s)",
                             latency_ms=int((time.monotonic() - started) * 1000))
    except FileNotFoundError as e:
        return CommandResult(False, "", f"AI 명령을 찾을 수 없음: {e}", "fatal")
    ms = int((time.monotonic() - started) * 1000)
    combined = f"{p.stdout}\n{p.stderr}"
    if p.returncode != 0 or not p.stdout.strip():
        etype = "quota" if any(re.search(pat, combined, re.I) for pat in cfg.quota_patterns) else "error"
        return CommandResult(False, p.stdout, f"AI 명령 실패(code={p.returncode}): {p.stderr.strip()[-1000:]}",
                             etype, ms)
    return CommandResult(True, p.stdout, latency_ms=ms)


def process_one(cfg: Config, client: Client) -> str:
    """작업 하나 처리. 반환: 처리 결과 요약(no_job/paused 등 포함)."""
    nxt = client.next_job()
    job = nxt.get("job")
    if not job:
        return str(nxt.get("reason") or "no_job")
    job_id = job["id"]
    log.info("작업 #%s %s (시도 %s, 기준 %s)", job_id, job["job_type"], job["attempt"], job["data_as_of"])
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(cfg.heartbeat_seconds):
            try:
                client.heartbeat(job_id)
            except Exception as e:  # noqa: BLE001
                log.warning("heartbeat 실패 #%s: %s", job_id, e)

    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        res = run_ai_command(cfg, nxt["prompt"]["text"])
    finally:
        stop.set()
        t.join(timeout=1)
    if not res.ok:
        log.warning("작업 #%s 실패(%s): %s", job_id, res.error_type, res.error)
        client.fail(job_id, res.error, res.error_type)
        return f"failed:{res.error_type}"
    out = client.result(job_id, res.stdout, res.latency_ms)
    v = out.get("validation", {})
    log.info("작업 #%s 제출 → %s, 검증 %s (오류 %d건)", job_id, out.get("job_status"),
             "통과" if v.get("passed") else "보류", len(v.get("errors", [])))
    return f"submitted:{out.get('job_status')}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="금융 AI Worker (OpenClaw 연동, Pull 방식)")
    ap.add_argument("--env", help="설정 파일 경로(KEY=VALUE)")
    ap.add_argument("--check", action="store_true", help="서버 연결·인증만 확인")
    ap.add_argument("--once", action="store_true", help="작업 하나만 처리하고 종료")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = Config.from_env(load_env_file(args.env))
    client = Client(cfg)
    if args.check:
        info = client.ping()
        print(json.dumps(info, ensure_ascii=False))
        if cfg.ai_provider not in info.get("allowed_ai_providers", []):
            print(f"경고: AI_PROVIDER={cfg.ai_provider!r} 는 서버 허용 목록에 없습니다(결과가 거부됨)", file=sys.stderr)
            return 2
        return 0
    if args.once:
        print(process_one(cfg, client))
        return 0
    log.info("Worker 시작 id=%s server=%s", cfg.worker_id, cfg.api_base)
    while True:
        try:
            outcome = process_one(cfg, client)
        except (ApiError, urllib.error.URLError, OSError) as e:
            log.warning("서버 통신 오류: %s", e)
            outcome = "error"
        if not outcome.startswith("submitted") and not outcome.startswith("failed"):
            time.sleep(cfg.poll_seconds)


if __name__ == "__main__":
    sys.exit(main())
