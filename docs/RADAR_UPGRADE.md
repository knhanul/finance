# 투자 레이더 1차 통합판

기존 1.0.0-rc.1 전체 소스를 유지한 확장판입니다. 기존 DB를 삭제하지 않습니다. 자동 주문 기능은 없습니다.

## 배포
1. 기존 서버의 `.env`, DB, NAS 백업을 유지하고 먼저 별도 테스트 환경에서 검증합니다. 운영 소스를 교체하기 전에 백업합니다.
2. 기존 `.env`에 `RADAR_CODES=005930,000660` (예시 종목코드, 추천 아님), `RADAR_INTERVAL_SECONDS=60`, `RADAR_COST_BPS=25`를 추가합니다. 비어 있으면 수집하지 않습니다. 최대 100개이며 API 한도에 맞게 적은 수부터 운영합니다.
3. 관리자 → 데이터 이용 권한에서 KIS domestic_quotes의 personal_use, processing, long_term_storage를 실제 약관에 따라 allowed로 설정해야 수집합니다. public_web 허용이 없으면 화면이 차단됩니다. 외부 AI 전달은 ai_transfer 권한을 별도로 확인합니다. 권한을 임의로 허용하지 마세요.
4. 기존 운영 경로에서 `docker compose up -d --build` 실행. migrate가 0016을 적용하고 seed가 새 AI 프롬프트를 추가합니다. `docker compose logs -f radar`로 상태 확인. `docker compose ps`로 서비스 상태 확인.
5. 종목 마스터와 KRX 휴장일 달력(kis.holidays)이 준비되어 있어야 합니다. 달력에 개장 확인이 없으면 수집하지 않습니다. 기존 스케줄러를 유지합니다.
6. 홈페이지 `/`는 레이더, `/past`는 기존 홈페이지입니다. 장중 16개 연속 완료 분봉과 최소 탐지점수가 확보되어야 신호가 표시됩니다. 최근 10분 신호만 표시하며 과거 집계는 30일입니다.
7. 관리자 → AI 작업에서 '장중 신호 전망 해설(radar-outlook)'과 대상 날짜를 선택합니다. 기존 OpenClaw worker가 작업을 수행합니다. JOB_TYPES 제한을 사용한다면 radar-outlook 추가. AI_COMMAND는 설치된 OpenClaw에서 매 요청 독립 세션을 사용하도록 운영자가 설정해야 합니다(기존 명령을 임의 변경하지 않았습니다). 전망은 자동 발행하지 않으며 관리자 검토 후 게시합니다.

## 수집 및 검증
- KIS 당일 분봉 REST: https://github.com/koreainvestment/open-trading-api/tree/main/examples_llm/domestic_stock/inquire_time_itemchartprice
- API 응답의 현재 분봉 제외, KRX 정규장 시간 기준, 종목별 시각 중복 방지. 결측 분봉은 추정하지 않습니다. 첫 완료 분봉 저장 후 수정하지 않습니다. 공식 응답 분봉 시각 의미와 정정 정책은 실제 API로 검증해야 합니다.
- 점수: 최근 5분 거래량 대비 직전 10분 평균, 가격 모멘텀, 직전 고점, 종가 가중 VWAP 근사. 동시간대 5일 이상 자료가 있으면 상대 거래량 반영. 점수는 상승 확률이 아닙니다.
- 신호는 실제 발견 시각으로 저장. 다음 분봉 시가 진입, 5/30분 뒤 종가 청산 가정. 비용 기본 25bp(설계 가정, 실제 비용 아님). 거래 정지·장외·결측은 제외하며 실제 체결 보장 또는 포트폴리오 수익률이 아닙니다. 데이터 부족 시 표본 없음 표시.
- 테마는 확인된 직접/간접 연결 종목의 동시 탐지 건수. 시장 전체 자금 흐름이 아닙니다.
- 기존 숨은 상승주, 테마 생애주기, 기업 관계, 유사시장, 텔레그램은 유지했습니다.

## 미완료 / 다음 단계
WebSocket 체결/호가, 전 종목 자동 유니버스 및 거래대금 랭킹, 장중 투자자 수급, NXT/특별 개장일, 장중 테마 순환 모델, 뉴스/공시 자동 이벤트 예측, 1~5일 스윙의 별도 검증, 과거 분봉 일괄 백테스트, ML 확률 보정, 레이더 전용 텔레그램 알림은 이번 판에 포함되지 않습니다. 별도 관리자 점수 가중치 UI도 미구현입니다. 기존 기능과 신규 기능의 실제 연결은 운영 환경에서 확인이 필요합니다.
API는 기존 provider의 호출 한도 설정을 사용하지만 다른 worker와의 초당 한도를 공유하지 않으므로 동시 수집량을 보수적으로 설정해야 합니다. 실제 API 키·PostgreSQL 서버·Next.js 의존성 설치 환경에서 통합 테스트 전 운영 투입을 권장하지 않습니다.

## 테스트
`cd backend && PYTHONPATH=. pytest -q tests/test_radar_math.py tests/test_v10_security.py -k 'radar or public_routes_are_in_license_review'`
