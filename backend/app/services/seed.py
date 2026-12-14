"""초기 기준 데이터: 제공처, 데이터 이용 권한(모두 미확인), 경제지표 카탈로그(검증 전)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import DataLicense, DataProvider, EconomicIndicatorCatalog
from app.services.provider_runtime import DEFAULT_PRIORITY, PROVIDER_CLASSES

LICENSE_DATASETS: list[tuple[str, str, str, str]] = [
    ("kis", "domestic_quotes", "국내주식 시세·지수·순위", "https://apiportal.koreainvestment.com/"),
    ("kis", "investor_flows", "국내주식 투자자별 매매동향(외국인·기관·개인)", "https://apiportal.koreainvestment.com/"),
    ("kis", "master_file", "종목 마스터 파일", "https://apiportal.koreainvestment.com/"),
    ("public_data", "stock_price_info", "금융위원회 주식시세정보", "https://www.data.go.kr/"),
    ("public_data", "krx_listed_info", "금융위원회 KRX상장종목정보", "https://www.data.go.kr/"),
    ("dart", "corp_code", "OpenDART 고유번호", "https://opendart.fss.or.kr/"),
    ("dart", "company", "OpenDART 기업개황", "https://opendart.fss.or.kr/"),
    ("dart", "disclosure_list", "OpenDART 공시검색", "https://opendart.fss.or.kr/"),
    ("dart", "document", "OpenDART 공시서류원본(사업보고서 추출 내용)", "https://opendart.fss.or.kr/"),
    ("dart", "financial_statements", "OpenDART 정기보고서 재무정보(주요계정·전체 재무제표)", "https://opendart.fss.or.kr/"),
    ("manual_news", "metadata", "관리자 입력 뉴스 링크·자체 요약(출처별 이용권 확인)", ""),
    ("ecos", "statistics", "한국은행 ECOS 통계", "https://ecos.bok.or.kr/api/"),
    ("naver", "theme_list", "네이버 증권 테마 목록·테마별 종목(공개 JSON·웹 페이지, 개인·지인용)",
     "https://stock.naver.com/market/stock/kr/theme"),
]

# 데이터셋별 처음 만들 때의 메모(권한 값은 다른 데이터셋처럼 모두 unverified 로 시작 → 관리자 화면에서 정한다).
LICENSE_NOTES: dict[tuple[str, str], str] = {
    ("naver", "theme_list"): "공식 제휴 API 아닌 공개 JSON·웹 페이지, 약관 원문 미확인. "
                             "개인·지인용 비공개 서비스 내부 이용 전제 — "
                             "웹 공개·상업 이용·재배포 대상 아님. 테마 이름·구성 종목은 테마 화면에 쓰고, "
                             "네이버 편입 사유 문구는 public_web 허용 전까지 숨김.",
}

# 수집 후보 경제지표. 코드는 StatisticItemList 로 반드시 검증 후 verified=True 로 바꾼다.
# (통계표 코드는 개발 당시 알려진 값이며, 이 세션에서 ECOS 접근이 차단되어 검증하지 못함)
ECOS_CANDIDATES: list[dict] = [
    {"key": "base_rate", "name": "한국은행 기준금리", "category": "rate", "stat_code": "722Y001",
     "item_code1": "0101000", "cycle": "D"},
    {"key": "ktb_3y", "name": "국고채(3년)", "category": "rate", "stat_code": "817Y002",
     "item_code1": "010200000", "cycle": "D"},
    {"key": "ktb_10y", "name": "국고채(10년)", "category": "rate", "stat_code": "817Y002",
     "item_code1": "010210000", "cycle": "D"},
    {"key": "corp_bond_aa_3y", "name": "회사채(3년, AA-)", "category": "rate", "stat_code": "817Y002",
     "item_code1": "010300000", "cycle": "D"},
    {"key": "cd_91d", "name": "CD(91일)", "category": "rate", "stat_code": "817Y002",
     "item_code1": "010502000", "cycle": "D"},
    {"key": "usd_krw", "name": "원/미국달러(매매기준율)", "category": "fx", "stat_code": "731Y001",
     "item_code1": "0000001", "cycle": "D"},
    {"key": "jpy100_krw", "name": "원/일본엔(100엔)", "category": "fx", "stat_code": "731Y001",
     "item_code1": "0000002", "cycle": "D"},
    {"key": "eur_krw", "name": "원/유로", "category": "fx", "stat_code": "731Y001",
     "item_code1": "0000003", "cycle": "D"},
    {"key": "cny_krw", "name": "원/위안", "category": "fx", "stat_code": "731Y001",
     "item_code1": "0000053", "cycle": "D"},
    {"key": "cpi", "name": "소비자물가지수(총지수)", "category": "price", "stat_code": "901Y009",
     "item_code1": "0", "cycle": "M"},
    {"key": "m2", "name": "M2(광의통화, 평잔, 원계열)", "category": "money", "stat_code": "101Y004",
     "item_code1": "BBHA00", "cycle": "M"},
    {"key": "ccsi", "name": "소비자심리지수", "category": "sentiment", "stat_code": "511Y002",
     "item_code1": "FME", "item_code2": "99988", "cycle": "M"},
]


# API 수집 제공처(PROVIDER_CLASSES)가 아닌, 외부 수집기가 적재한 데이터를 읽기만 하는 제공처.
# 관리자 '제공처' 화면에는 나오지 않고, 데이터 이용 권한 관리 대상으로만 쓴다.
EXTERNAL_PROVIDERS: list[tuple[str, str, str]] = [
    ("toss", "토스증권 Open API (nuni-trade 수집, NAS 읽기 전용)", "https://openapi.tossinvest.com/openapi-docs/overview.md"),
]
EXTERNAL_LICENSE_DATASETS: list[tuple[str, str, str, str]] = [
    ("toss", "minute_bars", "토스증권 1분봉 시세", "https://openapi.tossinvest.com/openapi-docs/overview.md"),
]


def ensure_external_datasets(session: Session) -> int:
    """외부 수집 데이터셋의 제공처·이용 권한 행을 없을 때만 추가한다(기존 설정은 덮어쓰지 않음). 추가한 권한 행 수."""
    for code, name, docs in EXTERNAL_PROVIDERS:
        if session.get(DataProvider, code) is None:
            session.add(DataProvider(code=code, name=name, priority=200, settings={"official_docs": docs,
                                                                                   "external": True}))
    session.flush()
    added = 0
    for provider, dataset, desc, url in EXTERNAL_LICENSE_DATASETS:
        exists = session.scalar(select(DataLicense).where(
            DataLicense.provider_code == provider, DataLicense.dataset == dataset))
        if exists is None:
            session.add(DataLicense(
                provider_code=provider, dataset=dataset, description=desc, terms_url=url,
                notes="이용약관 확인 전. 외부 공개·AI 전달 차단 상태.",
            ))
            added += 1
    session.commit()
    return added


def seed_reference_data(session: Session) -> dict[str, int]:
    added = {"providers": 0, "licenses": 0, "ecos_catalog": 0, "prompts": 0, "algorithms": 0, "themes": 0}
    for code, cls in PROVIDER_CLASSES.items():
        if session.get(DataProvider, code) is None:
            session.add(DataProvider(code=code, name=cls.name, priority=DEFAULT_PRIORITY.get(code, 100),
                                     settings={"official_docs": cls.official_docs}))
            added["providers"] += 1
    if session.get(DataProvider, "manual_news") is None:
        session.add(DataProvider(code="manual_news", name="관리자 뉴스 입력", priority=100, settings={}))
        added["providers"] += 1
    session.flush()
    for provider, dataset, desc, url in LICENSE_DATASETS:
        exists = session.scalar(select(DataLicense).where(
            DataLicense.provider_code == provider, DataLicense.dataset == dataset))
        if exists is None:
            notes = LICENSE_NOTES.get((provider, dataset), "이용약관 확인 전. 외부 공개·AI 전달 차단 상태.")
            session.add(DataLicense(provider_code=provider, dataset=dataset, description=desc, terms_url=url,
                                    notes=notes))
            added["licenses"] += 1
    session.flush()
    added["licenses"] += ensure_external_datasets(session)
    for c in ECOS_CANDIDATES:
        if session.scalar(select(EconomicIndicatorCatalog).where(EconomicIndicatorCatalog.key == c["key"])) is None:
            session.add(EconomicIndicatorCatalog(
                item_code2=c.get("item_code2", ""), verified=False,
                notes="코드 검증 필요(StatisticItemList)", **{k: v for k, v in c.items() if k != "item_code2"},
            ))
            added["ecos_catalog"] += 1
    session.commit()
    from app.ai.prompts import seed_prompts
    from app.ai.requests import BUILDERS

    added["prompts"] = seed_prompts(session, list(BUILDERS))
    from app.services.leaders import seed_algorithm

    added["algorithms"] = seed_algorithm(session)
    from app.services.themes import seed_themes

    added["themes"] = seed_themes(session)
    session.commit()
    return added
