# NAS 및 저장소 정책

## 1. 저장소 역할

| 저장소 | 위치 | 담는 것 | 금지 |
|---|---|---|---|
| PostgreSQL | 서버 로컬 SSD(Docker 볼륨 `pgdata`) | 운영 데이터, 분석 결과, 메타데이터 | WebDAV/NAS 에 데이터 파일 배치 |
| 로컬 스풀 | 서버 `/data` (볼륨 `rawdata`) | 원본 응답(gzip), NAS 전송 전 임시 보관 | — |
| NAS (ipTIME, WebDAV) | WireGuard 내부망 | 원본 장기 보관, Parquet 과거 데이터, 백업 | 유일한 백업으로 사용 |

## 2. 경로 규칙 (구현됨)

```text
finance/raw/{provider}/{dataset}/{YYYY}/{MM}/{DD}/{YYYYMMDDTHHMMSSffffff}_{sha256 앞 8자}.{json|zip|xml}.gz
```

- 날짜는 **데이터 기준일**(`as_of`), 없으면 수집일(KST)
- 같은 경로가 로컬 스풀과 NAS 에 동일하게 쓰인다(`NAS_BASE_PATH` 아래)
- 요구사항 8.4의 나머지 디렉터리(`historical/`, `disclosures/`, `analysis/`, `ai/`, `backups/`, `exports/`)는 해당 기능 단계에서 사용

## 3. 무결성·불변성 (구현됨)

- 원본 바이트의 SHA-256 을 `storage_objects.sha256` 에 기록
- 로컬 파일은 원자적 쓰기(임시파일 → rename) 후 읽기 전용(0444)
- NAS 업로드 전 로컬 해시 재확인, 업로드 후 `HEAD` 로 크기 대조 → `synced`
- 원본 요청 메타데이터는 비밀 파라미터를 제거한 뒤 저장

## 4. NAS 장애 시 (구현됨)

- NAS 미설정: `sync_status='disabled'`, 로컬에만 보관
- NAS 연결 실패: `failed` + `sync_error`, 다음 `nas.sync` 에서 재시도(최대 10회, 이후 관리자 확인)
- 수집은 NAS 상태와 무관하게 계속된다

## 5. 보존·정리 (결정 필요)

- 로컬 스풀의 `synced` 파일 정리 정책(예: 30일 후 삭제)은 NAS 백업 체계 확정 후 적용 — 현재는 **삭제하지 않음**
- 대용량 과거 데이터는 v0.5 백테스트 단계에서 `historical/daily/year=YYYY/*.parquet` (DuckDB 조회)로 내보낸다

## 6. 사용자 설정

```env
NAS_WEBDAV_URL=https://<NAS 내부 IP 또는 WireGuard 주소>:<포트>/<WebDAV 공유경로>
NAS_WEBDAV_USERNAME=
NAS_WEBDAV_PASSWORD=
NAS_BASE_PATH=finance
NAS_VERIFY_TLS=true   # NAS 가 자체서명 인증서면 false 대신 CA 를 신뢰시키는 방법을 우선 검토
```

관리자 화면 「저장소 → 연결 확인」으로 `PROPFIND` 응답과 협상된 인증 방식을 확인한다.

### 인증 방식 (Basic·Digest 자동 선택)

- 설정 항목은 따로 없다. 첫 요청은 인증 없이 보내고, NAS 의 `401` 응답(`WWW-Authenticate`)이 Digest 면 Digest, Basic 이면 Basic 으로 다시 보낸다. 이후 요청은 확인된 방식을 처음부터 쓴다(`NegotiatedAuth`).
- **ipTIME NAS WebDAV 는 Digest 만 허용한다.** 별도 설정 없이 Digest 로 동작한다.
- 큰 파일(DB 백업)은 메모리에 올리지 않고 스트리밍으로 보낸다. 스트리밍 본문은 401 재시도 때 다시 보낼 수 없으므로,
  1. 인증 방식이 정해지기 전에는 본문 없는 `PROPFIND` 로 먼저 확인한다.
  2. 업로드 중 Digest nonce 가 만료돼(`stale=true`) 401 을 받으면, 새 nonce 로 파일을 처음부터 **한 번만** 다시 보낸다.
- 비밀번호는 로그·화면·오류 메시지에 나오지 않는다. 인증 헤더도 httpx 로그 수준(WARNING)에서는 기록되지 않는다.
- 검증: `tests/test_webdav_auth.py`(Mock). 실제 ipTIME NAS 연결은 운영 환경에서 「연결 확인」으로 확인한다.
