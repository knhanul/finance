# 금융 AI Worker (MacBook)

금융 서버의 AI 작업 대기열을 **MacBook 이 가져가서(Pull)** OpenClaw 로 처리하고 결과를 돌려주는 프로그램입니다.
설계: [docs/AI_INTEGRATION.md](../docs/AI_INTEGRATION.md)

- 기존 OpenClaw·텔레그램 설정을 변경하지 않습니다. 별도 사용자 서비스로 실행합니다.
- 연결 방향은 항상 MacBook → 서버입니다. OpenClaw Gateway 를 인터넷에 노출하지 않습니다.
- Python 3.10+ 표준 라이브러리만 사용합니다(설치할 패키지 없음).

## 설치

1. 서버 `.env` 에 `FINANCE_WORKER_TOKEN` 을 넣고 api 를 재기동합니다.

   ```bash
   docker compose run --rm --no-deps api python -m app.cli gen-secret
   ```

2. MacBook 에 이 폴더를 `~/finance-ai-worker` 로 복사하고 설정 파일을 만듭니다.

   ```bash
   cp finance-ai-worker.env.example finance-ai-worker.env
   ```

3. `AI_COMMAND` 를 지정합니다. **표준입력으로 프롬프트를 받아 표준출력으로 응답을 출력하는 명령**이면 됩니다.
   설치된 OpenClaw 버전의 공식 CLI 또는 HTTP API 사용법을 확인해, 금융 전용 세션/에이전트(`finance`)를 쓰는
   작은 래퍼 스크립트를 만드는 방식을 권장합니다. (이 저장소는 OpenClaw 명령을 추측해 넣지 않았습니다 — 미확인)

4. 연결 확인 → 작업 하나 처리 → 서비스 등록

   ```bash
   python3 finance_ai_worker.py --env finance-ai-worker.env --check
   ```

   ```bash
   python3 finance_ai_worker.py --env finance-ai-worker.env --once
   ```

   ```bash
   mkdir -p ~/.config/systemd/user && cp finance-ai-worker.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now finance-ai-worker
   ```

## 동작

| 상황 | Worker 동작 | 서버 처리 |
|---|---|---|
| 작업 없음·일시중단·한도 초과 | `POLL_SECONDS` 대기 | — |
| 처리 중 | `HEARTBEAT_SECONDS` 마다 lease 연장 | lease 만료 시 재대기열 |
| 명령 성공 | 응답 원문 제출 | 스키마·수치·출처·금지표현 검증 → 통과 draft / 실패 held |
| 명령 실패 | 실패 보고(대체 응답 생성 안 함) | 5분×시도 후 재시도, 한도 초과 시 failed |
| 출력에 한도 문구 | `quota` 로 보고 | AI 작업 전체 일시중단(관리자가 해제) |
| AI_PROVIDER 가 허용 목록 밖 | 제출 | 결과 거부(승인 안 된 유료 API 자동 전환 방지) |
