"""원본 데이터 보관.

1) 모든 원본 응답은 먼저 서버 로컬 스풀(DATA_ROOT)에 gzip 으로 불변 저장하고 storage_objects 에 기록한다.
2) NAS 동기화 작업(nas.sync)이 sync_status='pending' 객체를 WebDAV 로 업로드한다.
   NAS 가 끊겨 있으면 pending 으로 남아 다음 실행 때 재전송된다.
3) 파일 경로: raw/{provider}/{dataset}/{YYYY}/{MM}/{DD}/{HHMMSS}_{sha8}.{ext}.gz
   (날짜는 기준일 as_of, 없으면 수집일 KST)
"""

from __future__ import annotations

import gzip
import hashlib
import logging
import os
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.timeutil import now_kst, now_utc
from app.db.models import StorageObject
from app.providers.base import RawPayload

log = logging.getLogger(__name__)

_EXT = {"application/json": "json", "application/zip": "zip", "application/xml": "xml", "text/xml": "xml"}


def raw_relative_path(provider: str, payload: RawPayload, sha256: str) -> str:
    now = now_kst()
    d: date = payload.as_of or now.date()
    ext = _EXT.get(payload.content_type, "bin")
    return (f"raw/{provider}/{payload.dataset}/{d:%Y}/{d:%m}/{d:%d}/"
            f"{now:%Y%m%dT%H%M%S%f}_{sha256[:8]}.{ext}.gz")


class LocalRawArchive:
    """로컬 스풀 + storage_objects 기록. RawArchive 프로토콜 구현."""

    def __init__(self, settings: Settings, session_factory: sessionmaker[Session] | None):
        self.root = Path(settings.data_root)
        self.session_factory = session_factory
        self.nas_enabled = bool(settings.nas_webdav_url)

    def save(self, provider_code: str, payload: RawPayload) -> int | None:
        sha = hashlib.sha256(payload.content).hexdigest()
        rel = raw_relative_path(provider_code, payload, sha)
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        compressed = gzip.compress(payload.content, mtime=0)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(compressed)
        os.replace(tmp, path)  # 원자적 쓰기
        os.chmod(path, 0o444)  # 원본 불변
        if self.session_factory is None:
            return None
        with self.session_factory() as s:
            obj = StorageObject(
                provider_code=provider_code,
                dataset=payload.dataset,
                relative_path=rel,
                sha256=sha,
                size_bytes=len(payload.content),
                stored_bytes=len(compressed),
                content_type=payload.content_type,
                compression="gzip",
                as_of=payload.as_of,
                request_meta=payload.request_meta,
                sync_status="pending" if self.nas_enabled else "disabled",
            )
            s.add(obj)
            s.commit()
            return obj.id

    def read(self, relative_path: str) -> bytes:
        return gzip.decompress((self.root / relative_path).read_bytes())


class NegotiatedAuth(httpx.Auth):
    """서버의 401 WWW-Authenticate 챌린지에 맞춰 Basic 또는 Digest 인증을 선택한다.

    ipTIME NAS WebDAV 는 Digest 인증만 허용하고, 일반 WebDAV 서버는 Basic 을 쓴다.
    첫 요청은 인증 없이 보내고, 401 응답의 챌린지가 Digest 이면 Digest, 그 외(Basic)이면
    Basic 으로 재시도한다. 이후 요청은 확인된 방식을 바로 사용한다.
    """

    def __init__(self, username: str, password: str):
        self._basic = httpx.BasicAuth(username, password)
        self._digest = httpx.DigestAuth(username, password)
        self.scheme: str | None = None

    @staticmethod
    def _challenge_scheme(response: httpx.Response) -> str | None:
        if response.status_code != 401:
            return None
        challenges = [h.strip().lower() for h in response.headers.get_list("www-authenticate")]
        if any(c.startswith("digest") for c in challenges):
            return "digest"
        if any(c.startswith("basic") for c in challenges):
            return "basic"
        return "basic" if not challenges else None

    def auth_flow(self, request: httpx.Request):
        if self.scheme == "digest":
            yield from self._digest.auth_flow(request)
            return
        if self.scheme == "basic":
            yield from self._basic.auth_flow(request)
            return

        response = yield request
        scheme = self._challenge_scheme(response)
        if scheme is None:
            return
        self.scheme = scheme
        if scheme == "digest":
            flow = self._digest.auth_flow(request)
            next(flow)  # 이미 보낸 무인증 요청
            try:
                authed = flow.send(response)
            except StopIteration:
                return
            follow = yield authed
            # 챌린지가 갱신(stale nonce 등)되면 Digest 흐름을 이어간다
            try:
                again = flow.send(follow)
            except StopIteration:
                return
            yield again
            return
        flow = self._basic.auth_flow(request)
        yield next(flow)


class WebDavClient:
    """NAS WebDAV 최소 클라이언트(PUT/MKCOL/HEAD/PROPFIND). Basic·Digest 인증 지원."""

    def __init__(self, settings: Settings, client: httpx.Client | None = None):
        if not settings.nas_webdav_url:
            raise ValueError("NAS_WEBDAV_URL 미설정")
        self.base = settings.nas_webdav_url.rstrip("/") + "/" + settings.nas_base_path.strip("/")
        self.auth: NegotiatedAuth | None = None
        if settings.nas_webdav_username and settings.nas_webdav_password:
            self.auth = NegotiatedAuth(settings.nas_webdav_username,
                                       settings.nas_webdav_password.get_secret_value())
        self.client = client or httpx.Client(auth=self.auth, timeout=60, verify=settings.nas_verify_tls)
        self._known_dirs: set[str] = set()

    def url(self, rel: str) -> str:
        return f"{self.base}/{rel.lstrip('/')}"

    def ping(self) -> dict[str, Any]:
        r = self.client.request("PROPFIND", self.base + "/", headers={"Depth": "0"})
        return {"ok": r.status_code in (200, 207), "status": r.status_code}

    def ensure_dirs(self, rel_dir: str) -> None:
        parts = [p for p in rel_dir.strip("/").split("/") if p]
        cur = ""
        # 기본 경로 자체도 보장
        for seg in [""] + parts:
            cur = f"{cur}/{seg}" if seg else cur
            if cur in self._known_dirs:
                continue
            r = self.client.request("MKCOL", self.base + cur + "/")
            # 201 생성, 405 이미 존재
            if r.status_code not in (201, 405, 301, 200):
                raise RuntimeError(f"MKCOL 실패 {cur}: HTTP {r.status_code}")
            self._known_dirs.add(cur)

    def put(self, rel: str, data: bytes) -> None:
        self.ensure_dirs(rel.rsplit("/", 1)[0])
        r = self.client.put(self.url(rel), content=data)
        if r.status_code not in (200, 201, 204):
            raise RuntimeError(f"PUT 실패 {rel}: HTTP {r.status_code}")

    def put_stream(self, rel: str, stream: Any, length: int) -> None:
        """큰 파일(DB 백업)을 메모리에 올리지 않고 전송한다."""
        # 스트리밍 본문은 401 재시도 때 다시 읽을 수 없으므로, 본문 없는 요청으로 인증 방식을 먼저 확인한다.
        if self.auth is not None and self.auth.scheme is None and self.client.auth is self.auth:
            self.ping()
        self.ensure_dirs(rel.rsplit("/", 1)[0])

        def chunks():
            while block := stream.read(1 << 20):
                yield block

        start = stream.tell() if stream.seekable() else None
        try:
            r = self.client.put(self.url(rel), content=chunks(), headers={"Content-Length": str(length)})
        except httpx.StreamConsumed:
            # Digest nonce 가 만료돼(stale) 서버가 401 을 주면 이미 보낸 본문을 다시 보낼 수 없다.
            # 그 401 로 새 nonce 를 받았으므로, 파일을 처음으로 되감아 한 번만 다시 보낸다.
            if start is None:
                raise
            stream.seek(start)
            r = self.client.put(self.url(rel), content=chunks(), headers={"Content-Length": str(length)})
        if r.status_code not in (200, 201, 204):
            raise RuntimeError(f"PUT 실패 {rel}: HTTP {r.status_code}")

    def size(self, rel: str) -> int | None:
        r = self.client.head(self.url(rel))
        if r.status_code != 200:
            return None
        v = r.headers.get("content-length")
        return int(v) if v else None


def sync_pending_to_nas(session: Session, settings: Settings, *, limit: int = 500,
                        client: WebDavClient | None = None) -> dict[str, int]:
    """pending/failed 원본 파일을 NAS 로 업로드하고 크기를 대조해 synced 로 표시한다."""
    if not settings.nas_webdav_url:
        return {"skipped": 1, "synced": 0, "failed": 0}
    dav = client or WebDavClient(settings)
    root = Path(settings.data_root)
    objs = session.scalars(
        select(StorageObject)
        .where(StorageObject.sync_status.in_(("pending", "failed")), StorageObject.sync_attempts < 10)
        .order_by(StorageObject.id)
        .limit(limit)
    ).all()
    synced = failed = 0
    for o in objs:
        o.sync_attempts += 1
        try:
            data = (root / o.relative_path).read_bytes()
            if hashlib.sha256(gzip.decompress(data)).hexdigest() != o.sha256:
                raise RuntimeError("로컬 파일 해시 불일치")
            dav.put(o.relative_path, data)
            remote = dav.size(o.relative_path)
            if remote is not None and remote != len(data):
                raise RuntimeError(f"원격 크기 불일치 {remote} != {len(data)}")
            o.sync_status, o.synced_at, o.sync_error = "synced", now_utc(), None
            synced += 1
        except Exception as e:  # noqa: BLE001 - 개별 파일 실패는 기록 후 계속
            o.sync_status, o.sync_error = "failed", str(e)[:500]
            failed += 1
            log.warning("NAS 동기화 실패 %s: %s", o.relative_path, e)
        session.commit()
    return {"synced": synced, "failed": failed, "candidates": len(objs)}
