"""작업 유형별 실행 함수. 관리자 화면/스케줄러는 여기 등록된 job_type 만 생성할 수 있다."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.timeutil import today_kst
from app.services import daily_prices, economic, market, stock_master
from app.services.provider_runtime import build_provider
from app.storage.archive import sync_pending_to_nas


@dataclass
class JobContext:
    session: Session
    settings: Settings
    session_factory: sessionmaker[Session]
    job_id: int | None = None

    def provider(self, code: str):
        return build_provider(code, self.settings, self.session_factory, job_id=self.job_id)


@dataclass(frozen=True)
class JobSpec:
    job_type: str
    provider: str | None
    description: str
    run: Callable[[JobContext, dict[str, Any]], dict[str, Any]]
    params_help: str = ""


def _date(p: dict[str, Any], key: str, default: date | None = None) -> date:
    v = p.get(key)
    if v:
        return date.fromisoformat(str(v))
    if default is None:
        raise ValueError(f"params.{key} 필요 (YYYY-MM-DD)")
    return default


def _prev_business_day(d: date) -> date:
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def run_public_listed(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    bas = _date(p, "bas_dt", _prev_business_day(today_kst()))
    return stock_master.sync_from_public_data(ctx.session, ctx.provider("public_data"), bas)


def run_kis_master(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    markets = tuple(p.get("markets") or ("KOSPI", "KOSDAQ"))
    return stock_master.sync_from_kis_master(ctx.session, ctx.provider("kis"), markets)


def run_dart_corp(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return stock_master.link_dart_corp_codes(ctx.session, ctx.provider("dart"))


def run_public_prices(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    """bas_dt 하루 또는 start~end 범위(평일만) 전체 종목 시세."""
    prov = ctx.provider("public_data")
    if p.get("start"):
        start, end = _date(p, "start"), _date(p, "end", today_kst())
        results = [daily_prices.collect_public_data_prices(ctx.session, prov, d)
                   for d in daily_prices.business_days(start, end)]
        return {"days": len(results), "rows": sum(r["rows"] for r in results),
                "empty_days": [r["date"] for r in results if r["rows"] == 0]}
    bas = _date(p, "bas_dt", _prev_business_day(today_kst()))
    return daily_prices.collect_public_data_prices(ctx.session, prov, bas)


def run_kis_prices(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    codes = p.get("codes") or ([p["code"]] if p.get("code") else [])
    if not codes:
        raise ValueError("params.codes 또는 params.code 필요")
    end = _date(p, "end", today_kst())
    start = _date(p, "start", end - timedelta(days=365))
    adjusted = bool(p.get("adjusted", False))
    out = [daily_prices.collect_kis_prices(ctx.session, ctx.provider("kis"), c, start, end, adjusted=adjusted)
           for c in codes]
    return {"stocks": len(out), "rows": sum(r["rows"] for r in out)}


def run_cross_validate(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return daily_prices.cross_validate(ctx.session, _date(p, "trade_date", _prev_business_day(today_kst())))


def run_missing_scan(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    end = _date(p, "end", today_kst())
    start = _date(p, "start", end - timedelta(days=30))
    missing = daily_prices.find_missing_prices(ctx.session, start, end)
    return {"missing_count": len(missing), "sample": missing[:50]}


def run_ecos_verify(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return {"results": economic.verify_catalog(ctx.session, ctx.provider("ecos"))}


def run_ecos_collect(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return economic.collect_indicator(ctx.session, ctx.provider("ecos"), p["key"], str(p["start"]), str(p["end"]))


def run_nas_sync(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return sync_pending_to_nas(ctx.session, ctx.settings, limit=int(p.get("limit", 500)))


def run_kis_index(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    end = _date(p, "end", today_kst())
    start = _date(p, "start", end - timedelta(days=14))
    codes = p.get("codes") or ["0001", "1001", "2001"]
    prov = ctx.provider("kis")
    out = [market.collect_kis_index(ctx.session, prov, c, start, end) for c in codes]
    return {"indices": out}


def run_kis_holidays(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return market.collect_kis_holidays(ctx.session, ctx.provider("kis"), _date(p, "base_date", today_kst()))


def run_kis_sectors(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return market.sync_sector_codes(ctx.session, ctx.provider("kis"))


def run_market_summary(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    d = _date(p, "trade_date", None) if p.get("trade_date") else market.latest_price_date(ctx.session)
    if d is None:
        raise LookupError("저장된 공공데이터 시세가 없습니다")
    return market.compute_market_summary(ctx.session, d)


def run_ai_enqueue(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.ai import jobs as ai_jobs  # 순환 import 방지

    job_type = p.get("job_type") or "daily-story"
    d = _date(p, "trade_date", None) if p.get("trade_date") else market.latest_price_date(ctx.session)
    if d is None:
        raise LookupError("저장된 공공데이터 시세가 없습니다")
    job = ai_jobs.create_ai_job(ctx.session, job_type, d, created_by="scheduler", force=bool(p.get("force")))
    return {"ai_job_id": job.id, "job_type": job_type, "trade_date": d.isoformat(), "status": job.status}


REGISTRY: dict[str, JobSpec] = {s.job_type: s for s in [
    JobSpec("public_data.listed_sync", "public_data", "KRX 상장종목정보로 종목 마스터 갱신", run_public_listed,
            '{"bas_dt": "YYYY-MM-DD"} (생략 시 직전 평일)'),
    JobSpec("kis.master_sync", "kis", "KIS 종목 마스터 파일로 종목 상태 보강", run_kis_master,
            '{"markets": ["KOSPI","KOSDAQ"]}'),
    JobSpec("dart.corp_code_sync", "dart", "OpenDART 고유번호 ↔ 종목코드 연결", run_dart_corp, "{}"),
    JobSpec("public_data.daily_prices", "public_data", "전체 종목 일별 시세(공공데이터)", run_public_prices,
            '{"bas_dt": "YYYY-MM-DD"} 또는 {"start": "...", "end": "..."}'),
    JobSpec("kis.daily_prices", "kis", "종목별 일봉(KIS)", run_kis_prices,
            '{"codes": ["005930"], "start": "...", "end": "...", "adjusted": false}'),
    JobSpec("quality.cross_validate", None, "KIS·공공데이터 종가/거래량 교차 검증", run_cross_validate,
            '{"trade_date": "YYYY-MM-DD"}'),
    JobSpec("quality.missing_scan", None, "누락 시세 탐색", run_missing_scan, '{"start": "...", "end": "..."}'),
    JobSpec("ecos.verify_catalog", "ecos", "경제지표 코드 검증", run_ecos_verify, "{}"),
    JobSpec("ecos.collect", "ecos", "경제지표 수집", run_ecos_collect,
            '{"key": "base_rate", "start": "20240101", "end": "20241231"}'),
    JobSpec("kis.index_daily", "kis", "주요 지수 일봉(KIS, 코스피·코스닥·코스피200)", run_kis_index,
            '{"start": "...", "end": "...", "codes": ["0001","1001","2001"]} (생략 시 최근 14일)'),
    JobSpec("kis.holidays", "kis", "휴장일 달력 갱신(KIS, 실전 전용)", run_kis_holidays, '{"base_date": "YYYY-MM-DD"}'),
    JobSpec("kis.sector_sync", "kis", "업종코드 마스터(idxcode) 갱신", run_kis_sectors, "{}"),
    JobSpec("analysis.market_summary", None, "시장 종합 분석 계산", run_market_summary,
            '{"trade_date": "YYYY-MM-DD"} (생략 시 최신 시세일)'),
    JobSpec("ai.enqueue", None, "AI 해설 작업 생성(권한 확인 후)", run_ai_enqueue,
            '{"job_type": "daily-story|market-summary|macro-analysis", "trade_date": "...", "force": false}'),
    JobSpec("nas.sync", None, "원본 파일 NAS 동기화", run_nas_sync, '{"limit": 500}'),
]}
