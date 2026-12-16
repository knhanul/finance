# 운영 매뉴얼

> 대상: 단일 서버(Docker Compose) + NAS(WebDAV) + MacBook AI Worker 구성의 운영자.
> 이 문서의 명령은 서버의 저장소 루트에서 실행한다. **기존 OpenClaw·텔레그램 봇·NAS·다른 웹서비스 설정은 이 매뉴얼로 바꾸지 않는다.**
> 인증키·비밀번호는 채팅·이슈·로그에 붙여 넣지 않는다.

## 1. 구성 한눈에

| 서비스 | 역할 | 비고 |
|---|---|---|
| `db` | PostgreSQL 16 | 데이터는 서버 로컬 SSD(`pgdata` 볼륨). NAS 에 두지 않는다 |
| `migrate` | `alembic upgrade head` + 기준 데이터 | 기동 때마다 1회 실행 후 종료 |
| `api` | FastAPI(127.0.0.1:8000) | `/api/health` — DB 장애 시 503 |
| `worker` | 수집·분석 작업 실행 | 2시간 넘게 running 인 작업은 자동 재대기 |
| `scheduler` | 정해진 시각에 작업 등록 | 늦게 깨어나도 그날 몫을 1회만 등록 |
| `backup` | 매일 `pg_dump`, 매주 복원 테스트 | `backups` 볼륨, 2장 참조 |
| `web` | Next.js(127.0.0.1:3000) | 외부 공개는 Caddy/Nginx(HTTPS) 뒤에서만 |
| MacBook `ai-worker` | AI 작업을 가져가 OpenClaw 로 실행 | [ai-worker/README.md](../ai-worker/README.md) |

## 2. 매일 확인 (5분)

관리자 화면 기준.

1. **대시보드·작업** — 실패(`failed`) 작업이 있는지 확인한다. 일시 오류는 「재시도」, 같은 오류가 반복되면 4장.
2. **데이터 정확성**(평일 15:30 자동) — 상태가 `error` 면 해당 점검 항목의 예시 행을 확인한다. 시세 OHLC·휴장일 오류는 공개 화면 숫자에 직접 영향이 있으므로 먼저 처리한다.
3. **저장소 → DB 백업·복구 테스트** — 상태 `정상` 인지, 최근 백업이 36시간 이내인지, NAS 복사가 「복사됨」인지 확인한다.
4. **AI** — 대기열이 쌓여 있으면 MacBook Worker 가 켜져 있는지 확인한다(`--check`). 검증 보류(`held`) 이야기는 내용을 확인한 뒤 발행·반려한다.
5. **공개 권한 검토** — 새로 `blocked` 가 된 기능이 없는지 확인한다(라이선스 변경 직후에는 반드시).
6. **운영 상태**(`/admin/ops`) — 레이더·실시간·전망·성적표·장중 요약 워커가 ‘응답 없음’·‘오류’가 아닌지, ‘건너뜀’이면 이유(권한·달력·관찰 종목 0개 등)를 보고 「조치」 열대로 처리한다. ‘꺼짐’은 `.env` 설정이 꺼진 것이며 정상일 수 있다. ‘기록 없음’은 해당 컨테이너가 없거나 이전 버전이다. 전망 워커는 06~09시·18시 이후에만 스냅샷을 만든다(그 밖의 시간 ‘대기’는 정상).

## 3. 작업 일정 (KST, 기본값)

관리자 「작업 → 일정」에서 시각·켜기/끄기를 바꿀 수 있다.
**현재 운영: 아래 외부 API 수집 작업과 시장 종합·주도주·AI 3건은 n8n 이 `/api/scheduler/jobs` 로 실행 시각을 정한다.** 해당 내장 일정 16개는 「중지」 상태이고, 실제 수집은 서버 worker 가 한다. 워크플로 목록은 [DATA_COLLECTION_POLICY.md](DATA_COLLECTION_POLICY.md) 1-1 에 있다. n8n 이 멈추면 해당 내장 일정을 다시 켜거나 수동으로 등록한다. 새 버전에 추가된 기본 일정은 기존 설정에 자동으로 더해진다.

| 시각 | 요일 | 작업 | 내용 |
|---|---|---|---|
| 02:00 | 매일 | `nas.sync` | 원본 파일 NAS 동기화 |
| 02:30 | 매일 | (backup 서비스) | `pg_dump` + sha256 + 목록 검증, 일요일은 이어서 복원 테스트 |
| 03:00 | 매일 | `backup.nas_upload` | DB 백업 덤프 NAS 복사 |
| 03:20 | 매일 | `themes.ai_classify` | AI 테마 분류 작업 만들기(검토 대기) |
| 06:00 | 매일 | `dart.corp_code_sync` | DART 고유번호 연결 |
| 07:00–07:35 | 평일 | `kis.holidays`·`kis.master_sync`·`kis.sector_sync` | 휴장일·종목·업종 마스터 |
| 13:30·13:45 | 평일 | `public_data.listed_sync`·`public_data.daily_prices` | 종목 마스터·전 종목 일별 시세(공공데이터, 전 영업일 기준) |
| 14:05·14:10 | 평일 | `kis.market_flows`·`kis.investor_flows` | 투자자 수급 |
| 14:30–15:05 | 평일 | 시장 종합 → 주도주 → 테마 → 숨은 상승주 → 스냅샷 | 분석 계산 |
| 14:40–14:55 | 평일 | `ai.enqueue` | AI 해설 작업 생성(권한 확인 후) |
| 15:15·15:20 | 평일 | `alerts.generate`·`reports.build` | 알림·일간 리포트 |
| 15:30 | 평일 | `quality.accuracy` | 데이터 정확성 점검(읽기 전용) |
| 15:40 | 평일 | `telegram.briefing` | 일간 브리핑(금융 전용 봇) |
| 15:50 | 평일 | `kis.index_daily` | 주요 지수 일봉 |
| 21:00 | 평일 | `dart.financials` | 재무 주요계정 |
| 23:30 | 매일 | `quality.missing_scan` | 누락 시세 탐색 |
| 08:10·08:20·09:10 | 토 | 주간 리포트·AI 주간 이야기·주간 브리핑 | |

### 3-0. 장중·장 마감 이야기 권장 일정 (n8n 이 `/api/scheduler/jobs` 로 등록)

홈 맨 위 「오늘의 금융 이야기」는 하루 동안 이렇게 바뀐다: **장중 이야기**(10:00·12:00·14:00, 토스 1분봉) → **장 마감 이야기**(15:45, 잠정) → 다음 영업일 **확정 이야기**(기존 `daily-story`, 공공데이터 확정 시세). 화면에는 「11:02 기준 장중」, 「장 마감 잠정」, 「확정」이 항상 함께 표시되고, 같은 날짜에 더 나중 이야기가 나오면 홈이 그것으로 바뀐다(이전 이야기 화면에는 「더 새로운 이야기가 있습니다」 링크). 추가 AI 호출은 하루 최대 4회.

| 시각 | 요일 | 작업 | params |
|---|---|---|---|
| 09:55·11:55·13:55 | 평일 | `kis.index_daily` | `{"codes": ["0001","1001"]}`(최근 14일, 오늘 포함) — 오늘 지수 값. 없으면 이야기에 지수를 쓰지 않음 |
| 10:00·12:00·14:00 | 평일 | `ai.enqueue` | `{"job_type": "intraday-story", "slot": "10:00"}` (12:00·14:00 도 같은 방식) |
| 15:42 | 평일 | `kis.index_daily` | `{"codes": ["0001","1001"]}` |
| 15:45 | 평일 | `ai.enqueue` | `{"job_type": "close-story"}` |

- 장중에 KIS 업종기간별시세가 오늘 행(진행 중 값)을 주는지는 아직 운영에서 확인하지 않았다. 처음 며칠은 `market_index_daily` 에 오늘 행과 `collected_at` 이 바뀌는지 확인한다. 오늘 행이 없으면 이야기는 지수 없이 종목 집계로만 쓰인다.
- n8n `dedupe_key` 예: `intraday-story:2026-12-15T10:00`, `close-story:2026-12-15`. 서버도 같은 슬롯·날짜 작업은 하나만 만든다.
- 작업이 만들어지는 조건: 오늘 날짜의 장중 스냅샷이 10분 이내에 계산됐을 것(intraday 워커), 장중 이야기는 09:00~15:30, 장 마감 이야기는 15:41 이후 계산된 스냅샷(정규장 마감 가격 확정 대기). 아니면 `ai.enqueue` 가 이유와 함께 실패한다(휴장일 포함).
- 데이터 이용 권한: 토스 1분봉(`toss/minute_bars`)의 **외부 AI 전달**이 허용돼야 작업이 만들어지고, **공개 웹사이트 제공**이 허용돼야 게시된다(관리자 「데이터 이용 권한」).
- AI 설정(관리자 「AI」): 「장중·장 마감 이야기 만들기」(`intraday_stories`, 기본 켬)를 끄면 작업을 만들지 않는다. 「장중·장 마감 이야기 검증 통과 시 바로 발행」(`intraday_auto_publish`, 기본 켬)은 일반 자동 발행 설정과 따로 동작한다. 끄면 관리자가 「콘텐츠 발행」에서 직접 게시한다.
- 만든 지 90분이 지나도록 AI 가 받지 않은 장중 이야기 작업은 「만료」로 실패 처리한다(다음 슬롯이 대신함). 하루 AI 호출 한도(`daily_limit`, 기본 20)에 4건이 더해지는 것을 고려한다.
- 한계: 등락률은 전 거래일 분봉이 있는 종목만, 거래대금은 분봉 거래량 × 현재가 추정(NXT 포함), 시가총액 가중 등락률은 상장주식수 × 전 거래일 종가 추정. 이 내용은 AI 요청의 `limitations` 와 프롬프트에 들어 있다.
- 홈 「시장 기상도」·「현재 시장 주도주」도 같은 스냅샷으로 장중 현재가 버전을 보여 준다(요청할 때 계산, 새 정기 작업 없음). 카드의 지수는 스냅샷과 15분 안에 수집된 KIS 값만 쓰므로, 위 일정만 있으면 대부분 시간에 「지수 장중 값 없음 · 시가총액 가중 등락(추정)」으로 보인다. 실제 지수를 계속 보이려면 선택으로 n8n 에 평일 09:10~15:20 10분마다 `kis.index_daily` `{"codes":["0001","1001"]}`(`dedupe_key` 예: `kis_index:2026-12-15T10:10`)를 넣는다. KIS 호출은 회당 2건이다.
- 홈 「오늘의 인기 테마」도 같은 스냅샷으로 장중 순위를 낸다(`/api/public/live/themes`, 새 정기 작업 없음). 확정 테마 온도(`themes.scores`, 매일 07:00)와 오늘 사이에 빠진 거래일이 하루 넘게 생기면 확정 순위를 보여 준다.
- 장 마감 뒤·다음 날 장 시작 전에도 그 거래일의 마지막 스냅샷(마감 잠정)을 보여 주고, 그 날 확정 분석이 들어오면 확정으로 바뀐다. 직전 거래일 스냅샷은 intraday 워커가 거래일이 바뀔 때 `intraday_snapshots` id=2 에 옮겨 두므로 배포 뒤 **첫 거래일 전환(다음 평일 08:00) 이후**부터 아침에 전날 마감 잠정이 보인다.
- 「환율과 금리」는 지표마다 최신 ECOS 수집값을 쓴다. 지금 `ecos.collect` 는 평일 08:00 한 번이라 원/달러·국고채 금리는 보통 전 영업일 값이다. 선택으로 n8n 에 평일 17:30 `ecos.collect` 3건(`usd_krw`, `ktb_3y`, `ktb_10y`, `start`·`end` 는 오늘 `YYYYMMDD`, `dedupe_key` 예: `ecos:usd_krw:2026-12-16:pm`)을 더하면, ECOS 가 그 날 값을 올린 경우 저녁부터 당일 값이 보인다(ECOS 당일 공개 시각은 운영에서 확인 필요). 기준금리(`base_rate`)는 추가 수집 불필요.
- 새 프롬프트(`intraday-story`, `close-story`)는 배포 때 `python -m app.cli seed`(docker compose 의 api 시작 명령에 포함)로 추가된다. 마이그레이션·새 env 없음.

### 3-1. 테마·기업관계 권장 일정 (n8n 이 `/api/scheduler/jobs` 로 등록)

테마는 **네이버 증권 테마**, 기업관계(공급사·고객사)는 **DART 단일판매·공급계약체결 공시**가 기본 출처다. 사업보고서 문장 규칙 분류는 틀린 연결이 많아 정기 일정에서 뺐다(코드·이미 승인된 데이터는 그대로).

| 시각 | 요일 | 작업 | 내용 |
|---|---|---|---|
| 07:00 | 매일 | `themes.naver_sync` | 네이버 테마 목록·테마별 종목을 받아 **바뀐 것만** 반영(승인 없이 active). 끝나면 이어서 ↓ |
| 07:00 직후 | 매일 | `themes.scores` | 테마 온도·생애주기 다시 계산(`themes.naver_sync` 가 성공한 뒤 등록) |
| 18:30 | 평일 | `relations.contract_sync` | 최근 `RELATIONS_CONTRACT_DEFAULT_DAYS`(기본 3)일 공급계약 공시 → 관계 제안(기본 승인 대기) |
| — | 수동 | `dart.business_reports` · `themes.rule_classify` · `relations.suggest` | 정기 일정 없음. 필요할 때(예: 연 1회 사업보고서 시즌 뒤) 보조용으로만 실행 |

- n8n 등록 예: `{"job_type": "themes.naver_sync", "params": {}, "dedupe_key": "naver_sync:2026-12-15"}`. `themes.scores` 는 n8n 에서 naver_sync 작업이 `succeeded` 된 것을 확인한 뒤 등록하거나, 07:20 처럼 충분히 뒤에 둔다.
- 내장 스케줄러의 `theme_rule_classify`(03:10)·`relation_suggest`(03:30)는 마이그레이션 0021 에서 「중지」로 바뀐다. 관리자 「작업 → 일정」에서 다시 켤 수 있다.
- **처음 한 번은 미리보기로 확인한다:** 관리자 「작업 → 새 작업」에서 `themes.naver_sync` 를 `{"dry_run": true, "limit": 5}` 로 실행하면 DB 를 바꾸지 않고 받은 테마 수·종목 수·추가/해제 예정 수만 결과에 남긴다. 테마가 0건이거나 `unknown_codes` 가 대부분이면 페이지 구조가 바뀐 것이니 반영하지 않는다(`limit` 은 미리보기에서만 쓸 수 있고, 받은 테마만 비교하므로 첫 동기화 뒤에도 급감 안전장치에 걸리지 않는다). 결과의 `source` 로 어느 출처에서 받았는지 확인한다.
- **출처와 대체 경로:** 새 증권 사이트의 공개 JSON(`m.stock.naver.com/api/stocks/theme`)을 먼저 쓰고, 실패하면 기존 페이지(`finance.naver.com/sise/theme.naver`)로 넘어간다(`NAVER_THEME_SOURCES`). 작업 결과와 「운영 상태」 상세의 `source` 가 실제로 쓴 출처이고, 앞 출처가 실패했으면 그 이유가 `source_errors` 에 남는다. 리다이렉트는 네이버 도메인 안에서만 따라가며, 다른 도메인으로 가면 `REDIRECT_OFFSITE` 오류와 함께 이동할 주소(Location)를 남긴다.
- **출처가 둘 다 실패할 때 서버에서 확인하는 법**(응답을 파일로 받아 개발 쪽에 전달하면 파서를 맞출 수 있다):

  ```bash
  UA='nuni-finance/1.0 (personal, non-commercial; theme sync once a day)'
  curl -sS -A "$UA" -o theme_list.json -w '%{http_code} %{content_type} %{redirect_url}\n' \
    'https://m.stock.naver.com/api/stocks/theme?page=1&pageSize=100'
  sleep 2
  curl -sS -A "$UA" -o theme_536.json -w '%{http_code} %{content_type} %{redirect_url}\n' \
    'https://m.stock.naver.com/api/stocks/theme/536?page=1&pageSize=100'
  sleep 2
  curl -sS -A "$UA" -o legacy_list.html -D legacy_list.headers \
    'https://finance.naver.com/sise/theme.naver?page=1'
  ```

- **급감 안전장치:** 받은 테마 수나 종목 연결 수가 직전보다 `NAVER_THEME_MAX_DROP_RATIO`(기본 0.3 = 30%) 이상 줄거나, 직전 테마 중 그 비율 이상의 번호가 이번 목록에 없으면(번호 체계 변경 의심) 아무것도 덮어쓰지 않고 작업을 실패 처리한다(재시도 안 함). 관리자 「운영 상태」의 「네이버 테마 동기화」가 **주의**로 바뀌고 이유가 남는다. 네이버 페이지에서 실제로 테마가 줄었는지 확인한 뒤, 정말 줄었다면 `.env` 의 비율을 잠시 올려 한 번 실행하고 되돌린다.
- **출처 구분:** 네이버 테마는 slug `naver-<네이버 테마 번호>`, `themes.origin='naver'`, 연결은 `theme_stocks.origin='naver'`(관계 유형 direct). 해제는 삭제가 아니라 `status='removed'`, 목록에서 빠진 테마는 `historical`. 이력은 `theme_membership_history.actor='naver_sync'`. 관리자·규칙 출처 테마와 연결은 건드리지 않으며, 네이버 테마 안의 연결을 관리자가 직접 고치면(origin 이 admin 이 되면) 그 연결도 그대로 둔다. 관리자 테마와 이름이 같은 네이버 테마는 이름 뒤에 「(네이버)」가 붙는다.
- **공급계약 관계:** 공시 회사(판매·공급) → 계약상대방(구매) 방향으로 `relation_type='customer'`, `origin='contract'`. 근거(evidence)에 접수번호·계약금액·매출액 대비·기간·계약일·DART 원문 링크를 남긴다. 상대방이 가려졌거나(공시유보·비공개·'A사') 비상장·동명 기업이면 관계 없이 `supply_contract_disclosures` 에만 기록한다(status 로 구분). 같은 두 회사의 관계가 rule·admin 출처로 이미 있으면 손대지 않는다. `RELATIONS_CONTRACT_AUTO_ACTIVE=true` 면 승인 없이 바로 active.

수동 실행: 관리자 「작업 → 새 작업」 또는

```bash
docker compose exec worker python -m app.cli enqueue analysis.leaders '{"date":"2026-12-11"}'
```

## 4. 장애 대응

| 증상 | 확인 | 조치 |
|---|---|---|
| 공개 화면 전체 오류 | `curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8000/api/health` | 503 이면 DB: `docker compose ps db`, `docker compose logs --tail 100 db`. 디스크 여유(`df -h`) 확인 후 `docker compose restart db` |
| 작업이 진행되지 않음 | 관리자 「작업」에 `running` 이 오래 남음 | worker 재시작(`docker compose restart worker`). 2시간 지난 running 작업은 자동으로 다시 대기열로 간다 |
| n8n 일정 작업이 안 생김 | n8n 실행 기록, `data_collection_jobs.created_by='scheduler:n8n'` | 401: 양쪽 `SCHEDULER_API_TOKEN` 확인, 503: 서버 토큰 미설정, 409: `COLLECTION_SOURCE=external` 인지 확인. 급하면 관리자 화면에서 수동 등록 |
| 정해진 작업이 안 생김 | `docker compose logs --tail 50 scheduler` | scheduler 재시작. 같은 날 안에 재시작하면 놓친 작업을 한 번만 등록한다(**지난 날짜는 소급하지 않음** — 필요한 날짜를 수동 실행) |
| 제공처 인증 실패 | 관리자 「제공처」 상태 `auth_failed` | 키 만료·오타 확인 후 5장 절차로 교체, 「연결 테스트」 |
| 호출 한도 초과 | 관리자 「사용량」 | 해당 작업 일정을 늦추거나 `limit` 을 줄인다. 다음 날 자동 재시도 |
| AI 작업이 쌓임 | 관리자 「AI」 대기 수·Worker 마지막 접속 | MacBook 절전·네트워크 확인, `python finance_ai_worker.py --check`. 응답 없는 작업은 lease 만료 후 재대기, 재시도 한도(기본 3회)를 넘으면 실패 처리 |
| AI 결과 검증 보류 | 「AI 이야기」 `held` | 숫자·근거 불일치 사유 확인. 데이터가 맞지 않으면 반려하고 원인 데이터부터 고친다 |
| NAS 끊김 | 「저장소」 연결 확인 | 원본·백업은 로컬에 남고 다음 실행 때 재전송된다. 로컬 디스크 여유만 감시 |
| 디스크 부족 | `df -h`, 「저장소」 | `BACKUP_KEEP_DAYS` 축소, NAS 복사 확인 후 오래된 원본 스풀 정리(NAS `synced` 인 것만) |
| 정확성 점검 `error` | 「데이터 정확성」 예시 행 | 원천 데이터 오류면 해당 날짜 시세 재수집 → 분석 작업 재실행 → 점검 재실행 |

장애가 길어질 때 공개 화면은 저장된 마지막 결과를 보여 준다. **추정치나 샘플 값으로 빈 화면을 채우지 않는다.**

## 5. 인증키·비밀값 교체

| 값 | 위치 | 교체 절차 |
|---|---|---|
| KIS·공공데이터·DART·ECOS 키 | 관리자 「제공처 → 키 입력」(암호화 저장) 또는 `.env` | 화면 입력 → 「연결 테스트」. 화면에는 앞 4자리만 보인다. 변경 이력은 「키 변경 기록」 |
| `CREDENTIAL_ENCRYPTION_KEY` | `.env` | 바꾸면 기존에 화면으로 저장한 키를 읽을 수 없다. **교체 = 새 키로 바꾼 뒤 모든 제공처 키를 다시 입력.** 오프라인 암호화 보관 필수(DB 백업만으로는 복원 불가) |
| `SECRET_KEY` | `.env` | 바꾸면 모든 로그인 세션이 끊긴다. `python -m app.cli gen-secret` → api 재시작 |
| `SCHEDULER_API_TOKEN` | 서버 `.env` + n8n 자격증명 「누니금융 스케줄 토큰」 | `openssl rand -hex 32` → 양쪽 같은 값, api 재시작 |
| `FINANCE_WORKER_TOKEN` | 서버 `.env` + MacBook `finance-ai-worker.env` | 양쪽을 같은 값으로 바꾸고 api·ai-worker 재시작 |
| `FINANCE_TELEGRAM_BOT_TOKEN` | `.env` | BotFather 에서 **금융 전용 봇** 토큰만 재발급(기존 봇 건드리지 않음) → api·worker 재시작 → 「봇 확인」 |
| `POSTGRES_PASSWORD` | `.env` + DB | `ALTER ROLE` 로 바꾼 뒤 `.env` 반영, 전 서비스 재시작 |
| NAS 계정 | `.env` `NAS_WEBDAV_*` | 금융 전용 계정만 사용. 변경 후 「저장소 → 연결 확인」 |

교체 후 반드시 보안 점검을 실행한다.

```bash
docker compose exec api python -m app.cli security-check
```

`.env` 파일 권한은 600, 저장소에 커밋하지 않는다(컨테이너 안에는 `.env` 파일이 없으므로 파일 권한 항목은 서버에서 `cd backend && python -m app.cli security-check --env-file ../.env` 로 확인).

## 6. 백업·복구

자세한 기록과 정책: [BACKUP_RECOVERY.md](BACKUP_RECOVERY.md).

- 지금 백업: `docker compose exec backup /scripts/pg_backup.sh`
- 지금 복구 테스트(운영 DB 는 건드리지 않음, 임시 DB `<db>_restore_check` 에 복원 후 삭제):

```bash
docker compose exec backup bash -c '/scripts/restore_test.sh "$(ls -1t /backups/postgres/*/*/*.dump | head -1)" --strict'
```

- 실제 복구(운영 DB 덮어쓰기)는 BACKUP_RECOVERY.md 3장 절차대로, **먼저 현재 DB 를 한 번 더 백업**한 뒤 진행한다.

## 6-1. 과거 이력 구축 (최초 1회, 과거 시세 수집이 끝난 뒤)

관리자 「과거 이력 구축」(`/admin/history`). 외부 API·AI 는 호출하지 않는다. 자세한 규칙: [DATA_COLLECTION_POLICY.md](DATA_COLLECTION_POLICY.md) 4장.

1. **과거 시세 수집이 끝날 때까지 기다린다**(진행 중인 백필과 같은 날짜를 동시에 쓰지 않도록).
2. v1.0 이하 버전으로 수집한 기간이 있으면 「상장폐지 종목 보강(원본 재처리)」을 먼저 실행한다. 끝나면 ‘미확인 종목’ 수가 늘고, 작업 결과의 `skipped_unknown_stock` 이 0 에 가까워야 한다. `hash_mismatch`·`bad_files` 가 있으면 해당 날짜를 `public_data.daily_prices` 로 다시 수집한다.
3. 「새 일괄 계산」: 시작일은 시세 첫날(기본값), 끝은 비워 두면 최신 시세일. 네 단계 모두 + 스냅샷 재계산. 하루 약 수 초 → 5년(약 1,230거래일)은 수 시간.
4. 진행률·단계별 소요·오류를 확인한다. 실행 중인데 ‘작업 없음’이면 워커가 중단된 것이므로 워커를 살리고 「재개」.
5. 끝나면 「계산된 기간」의 단계별 일수가 시세일 수와 비슷한지 본다(시장 스냅샷은 전체 기간을 다시 계산하므로 시세일 수와 같다). 이후 「데이터 정확성」을 한 번 실행한다.

CLI 로도 가능: `docker compose exec api python -m app.cli enqueue history.backfill '{"start":"2021-12-13"}'`

## 7. 배포(업데이트) 체크리스트

1. 변경 내용·마이그레이션 확인(`docs/CHANGELOG.md`, `backend/alembic/versions`)
2. 배포 직전 백업: `docker compose exec backup /scripts/pg_backup.sh`
3. `git pull` → `docker compose up -d --build` (migrate 가 스키마 적용)
4. `curl -s http://127.0.0.1:8000/api/health` → `{"status":"ok"}`
5. 보안 점검: `docker compose exec api python -m app.cli security-check`
6. 관리자 「데이터 정확성」 수동 실행 → `ok`/`warning` 확인
7. 공개 화면(홈·시장·주도주·테마·리포트)을 PC·휴대폰에서 열어 본다
8. 문제가 있으면 이전 커밋으로 되돌리고, 마이그레이션이 있었으면 2번 백업으로 복구

## 8. 보안 점검

```bash
docker compose exec api python -m app.cli security-check
```

- 운영(`APP_ENV=production`)에서 `fail` 이 하나라도 있으면 종료 코드 1. 배포 전에 0 이 되게 한다.
- 저장소 키 노출 검사(값은 출력하지 않음): 개발 PC 에서 `cd backend && .venv/bin/python -m app.cli security-check --scan ..`
- 정기(월 1회): `pip-audit`, `npm audit --omit=dev`, 관리자 「키 변경 기록」 검토.
- 상세 정책: [SECURITY_POLICY.md](SECURITY_POLICY.md).

## 9. 데이터 공개 권한

- 관리자 「공개 권한 검토」에서 화면·기능별로 필요한 데이터셋과 권한(`public_web`·`ai_transfer`·`third_party` 등)의 충족 여부를 본다.
- 권한을 `allowed` 로 바꿀 때는 **약관 URL·확인일·확인자**를 함께 기록한다(기록이 없으면 검토 화면에 경고).
- 권한을 확인하지 않은 데이터는 공개 화면·AI·텔레그램에 나가지 않는다. 상세: [DATA_LICENSE_POLICY.md](DATA_LICENSE_POLICY.md).

## 10. 하지 않는 것

주문·자동매매 기능 추가, 매수·매도 권유 문구, 샘플 데이터를 실제처럼 공개, 확인되지 않은 API 구현, 기존 OpenClaw·텔레그램·NAS·다른 서비스 설정 변경.
