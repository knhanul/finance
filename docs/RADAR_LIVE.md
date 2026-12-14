# 투자 레이더 3차 — 실시간 관찰 (KRX)

2차 전체 소스에 추가. 기존 REST 분봉/성과 평가, OpenClaw, 기존 화면 유지. 주문 기능 없음.

## 배포
기존 .env 및 DB/NAS 백업을 유지하고 새 소스로 교체. `.env.example`의 신규 변수만 기존 .env에 추가한다. Docker compose up -d --build; migrate 서비스가 0017까지 성공했는지 확인하고 `docker compose logs -f radar-live` 확인. 모든 신규 수집/전송은 기본 꺼짐.

- RADAR_WS_ENABLED=true: KIS WebSocket 체결(H0STCNT0)/호가(H0STASP0) 구독. KRX 정규장 및 달력 확인, 5초마다 최신 스냅샷 저장, 5분 세션을 정상 종료하면 1초 뒤 재연결(접속 실패·오류일 때만 60초 대기), 접속키는 `RADAR_WS_APPROVAL_TTL_HOURS`(기본 12시간) 동안 재사용. 연속 원본 틱 보존이 아니며 중간 수신 공백이 존재한다. 실제 계정의 구독 한도와 약관 확인 필요.
- RADAR_WS_MAX_CODES=10: 최대 20종목(2개 TR/종목). 기존 수동 종목 우선, 실시간 순위 후보, 기존 관찰군 순서.
- RADAR_LIVE_DISCOVERY=true: 실전 계정에 한해 첫 페이지 거래금액 순위에서 후보 선정. 전체 종목 실시간 감시는 아님. 기존 REST 관찰군과 별도.
- RADAR_LIVE_ESTIMATES=true: 실전 계정, 최대 5개 종목의 장중 외국인/기관 추정 집계 output2를 별도 최신 스냅샷으로 보관. 확정 순매수 아님. 화면 표시는 `RADAR_LIVE_ESTIMATES_PUBLIC=true`와 kis/investor_flows 공개 웹 허용이 모두 있을 때만(10분 이내 값, ‘장중 추정(확정 아님)’ 표기). 필드명(frgn_fake_ntby_qty·orgn_fake_ntby_qty·sum_fake_ntby_qty)은 KIS 문서 기준이며 실 응답 미확인 — 확인 전에는 켜지 않는다. 예측 반영 없음.
- RADAR_LIVE_TELEGRAM=true: 기존 금융 전용 봇, 회원의 텔레그램 alerts 동의 및 관심 종목 교집합에 한해 관찰 알림. 회원별 15분 구간 1회 발송 시도. 실패 자동 재전송 없음. 전송 전 claim 저장으로 재시작 중복 방지, 실패/중단 시 누락 가능.

## 권한 및 보안
기존 kis/domestic_quotes 개인 이용, 가공, 장기 보관 모두 allowed일 때만 수집. 공개 웹 및 Telegram 전송 각각 명시적 allowed 필요 (Telegram은 웹 공개도 요구). 추정 집계는 kis/investor_flows 개인 이용·가공·장기 보관 권한도 필요. 실제 계약에 각 실시간/순위/추정 데이터가 포함되는지 운영자 확인 필수. 공식 예제의 ws:// 접속을 사용하므로 전송 구간 암호화가 보장되지 않음; 승인키 노출 위험을 검토하고 허용 환경에서만 활성화. 로그에는 인증값이나 전문 기록 안 함. 계좌/주문 TR 미사용.

## 분석
체결강도 >=120, 호가 잔량 불균형 >=0.2, 스프레드 <=0.5%를 동시에 만족하면 매수 압력 관찰 표시. 검증되지 않은 초기 기준, 상승 확률/실제 순매수 아님. 30초 이상 지난 데이터 또는 체결/호가 시차 10초 초과는 미표시. 정규장 외 미표시. 기존 분봉 데이터/성과 기록과 별도; 실시간 신호 자체의 백테스트는 미구현. 화면 10초 간격 갱신.

## 검증 및 한계
Python compileall, import, 기존 7개+신규 4개 알고리즘 테스트 통과. 실 API, DB 마이그레이션 실행, Next.js 빌드, 실 Telegram 전송은 미검증. 구독 거부는 로그 기록; 계정별 실제 유량 확인 필요. 원본 틱 이력, 연속 무중단 수집, 전체 시장 감시, 추정 수급 정규화, 신규 신호 성과 검증은 후속 작업.

공식 참고:
- https://github.com/koreainvestment/open-trading-api/blob/main/examples_user/domestic_stock/domestic_stock_functions_ws.py
- https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/volume_rank/volume_rank.py
- https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/domestic_stock/investor_trend_estimate/investor_trend_estimate.py
