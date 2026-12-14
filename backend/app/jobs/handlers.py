"""작업 유형별 실행 함수. 관리자 화면/스케줄러는 여기 등록된 job_type 만 생성할 수 있다."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.timeutil import today_kst
from app.db.models import Stock
from app.services import (
    backtest,
    backup,
    business_reports,
    daily_prices,
    economic,
    financials,
    flows,
    hidden,
    leaders,
    market,
    stock_master,
    theme_classify,
    theme_discovery,
    theme_scores,
)
from app.services.provider_runtime import build_provider
from app.storage.archive import LocalRawArchive, sync_pending_to_nas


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


COLLECTION_BLOCKED = ("데이터 수집은 외부 시스템이 DB 에 직접 넣도록 설정돼 있습니다(COLLECTION_SOURCE=external). "
                      "서버는 외부 API 수집 작업을 실행하지 않습니다.")


def is_collection(job_type: str) -> bool:
    """외부 API(KIS·공공데이터·DART·ECOS)를 호출하는 수집 작업인가."""
    spec = REGISTRY.get(job_type)
    return spec is not None and spec.provider is not None


def collection_blocked(settings: Settings, job_type: str) -> str | None:
    """서버에서 실행하면 안 되는 수집 작업이면 사유를, 아니면 None."""
    if settings.collection_source == "external" and is_collection(job_type):
        return COLLECTION_BLOCKED
    return None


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


def run_backup_nas_upload(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return backup.upload_to_nas(ctx.session, ctx.settings, limit=int(p.get("limit", 10)))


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


def _base_date(ctx: JobContext, p: dict[str, Any], key: str = "trade_date") -> date:
    if p.get(key):
        return _date(p, key)
    d = market.latest_price_date(ctx.session)
    if d is None:
        raise LookupError("저장된 공공데이터 시세가 없습니다")
    return d


def run_kis_market_flows(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return flows.collect_market_flows(ctx.session, ctx.provider("kis"), _date(p, "base_date", today_kst()))


def run_kis_stock_flows(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    end = _date(p, "end", today_kst())
    start = _date(p, "start", end - timedelta(days=10))
    codes = p.get("codes") or None
    size = int(p.get("universe_size", flows.DEFAULT_UNIVERSE))
    if not 1 <= size <= 3000:
        raise ValueError("universe_size 는 1~3000")
    if codes is None and market.latest_price_date(ctx.session) is None:
        raise LookupError("저장된 공공데이터 시세가 없습니다(수집 대상 선정에 필요)")
    ref = min(end, market.latest_price_date(ctx.session) or end)
    if codes is None:
        # 대상은 최신 시세일 기준 거래대금 상위로 고른다
        stocks = flows.flow_universe(ctx.session, ref, size)
        codes = [s.short_code for s in stocks]
    return flows.collect_stock_flows(ctx.session, ctx.provider("kis"), start, end, codes=codes)


def run_leaders(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    periods = [int(x) for x in p["periods"]] if p.get("periods") else None
    if p.get("start"):
        # 과거 기간 일괄 계산(순위 이력 구축) — 시세가 있는 거래일만
        start, end = _date(p, "start"), _date(p, "end", today_kst())
        days = daily_prices.stored_price_dates(ctx.session, start, end)
        out = [leaders.compute_leaders(ctx.session, d, periods=periods, trigger_ai=False) for d in days]
        return {"days": len(out), "first": days[0].isoformat() if days else None,
                "last": days[-1].isoformat() if days else None}
    return leaders.compute_leaders(ctx.session, _base_date(ctx, p), periods=periods)


def run_business_reports(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    limit = int(p["limit"]) if p.get("limit") is not None else None
    if limit is not None and not 1 <= limit <= 5000:
        raise ValueError("limit 는 1~5000")
    return business_reports.collect_business_reports(
        ctx.session, ctx.provider("dart"), codes=p.get("codes") or None, limit=limit,
        refresh=bool(p.get("refresh")), with_company=p.get("with_company", True) is not False)


def run_financials(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    this_year = today_kst().year
    years = [int(y) for y in p["years"]] if p.get("years") else [this_year - 1, this_year]
    if any(not 2015 <= y <= this_year for y in years):
        raise ValueError(f"years 는 2015~{this_year}")
    limit = int(p["limit"]) if p.get("limit") is not None else None
    return financials.collect_financials(ctx.session, ctx.provider("dart"), years=years,
                                         reprt_codes=p.get("reprt_codes") or None, codes=p.get("codes") or None,
                                         limit=limit, with_cashflow=bool(p.get("with_cashflow")))


def run_business_reparse(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    archive = LocalRawArchive(ctx.settings, ctx.session_factory)
    ids = [int(x) for x in p["ids"]] if p.get("ids") else None
    return business_reports.reparse_reports(ctx.session, archive.read, ids=ids,
                                            only_outdated=not bool(p.get("all")))


def run_theme_rule_classify(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    limit = int(p["limit"]) if p.get("limit") is not None else None
    return theme_classify.rule_classify(ctx.session, codes=p.get("codes") or None, limit=limit)


def run_theme_ai_classify(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return theme_classify.enqueue_ai_classification(ctx.session, limit=int(p.get("limit", 20)),
                                                    codes=p.get("codes") or None)


def run_theme_discover(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    return theme_discovery.discover(ctx.session, _base_date(ctx, p), trigger_ai=p.get("trigger_ai", True) is not False)


def run_theme_scores(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    if p.get("start"):
        start, end = _date(p, "start"), _date(p, "end", today_kst())
        days = daily_prices.stored_price_dates(ctx.session, start, end)
        out = [theme_scores.compute_theme_scores(ctx.session, d) for d in days]
        return {"days": len(out), "first": days[0].isoformat() if days else None,
                "last": days[-1].isoformat() if days else None}
    return theme_scores.compute_theme_scores(ctx.session, _base_date(ctx, p))


def run_hidden(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    if p.get("start"):
        start, end = _date(p, "start"), _date(p, "end", today_kst())
        days = daily_prices.stored_price_dates(ctx.session, start, end)
        out = [hidden.run_scan(ctx.session, d, trigger_ai=False) for d in days]
        return {"days": len(out), "first": days[0].isoformat() if days else None,
                "last": days[-1].isoformat() if days else None}
    return hidden.run_scan(ctx.session, _base_date(ctx, p), trigger_ai=p.get("trigger_ai", True) is not False)


def run_backtest(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    params = {**p, "start": _date(p, "start"), "end": _date(p, "end", today_kst())}
    r = backtest.run_backtest(ctx.session, p.get("kind") or "hidden", params, by="job")
    return {"backtest_id": r.id, "signals": r.summary.get("signals"), "evaluated": r.summary.get("evaluated")}


def run_snapshots(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import archive

    return archive.compute_snapshots(ctx.session)


def run_reprocess_prices(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    """보관 원본으로 공공데이터 시세 재처리(API 호출 없음). 많으면 max_days 씩 이어서 등록한다."""
    from app.jobs import queue
    from app.services import reprocess

    start, end = _date(p, "start"), _date(p, "end", today_kst())
    max_days = int(p.get("max_days") or 120)
    if not 1 <= max_days <= 1000:
        raise ValueError("max_days 는 1~1000")
    res = reprocess.reprocess_public_prices(ctx.session, ctx.settings, start, end, max_days=max_days)
    if res["next_start"]:
        queue.enqueue(ctx.session, "reprocess.public_prices",
                      {"start": res["next_start"], "end": end.isoformat(), "max_days": max_days},
                      priority=200, dedupe_key=f"reprocess.public_prices:{res['next_start']}:{end}",
                      created_by="reprocess")
    return res


def run_history_backfill(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import history_backfill as hb

    if p.get("run_id"):
        return hb.run_chunk(ctx.session, str(p["run_id"]))
    steps = p.get("steps") or None
    st = hb.start(ctx.session, start=_date(p, "start"), end=_date(p, "end", None) if p.get("end") else None,
                  steps=steps, chunk_days=int(p.get("chunk_days") or hb.DEFAULT_CHUNK),
                  snapshots=p.get("snapshots", True) is not False, by="job")
    return {"run_id": st["id"], "total": st["total"], "queued": True}


def run_relations_suggest(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import relations

    ids = None
    if p.get("codes"):
        ids = [i for i in ctx.session.scalars(select(Stock.company_id).where(Stock.short_code.in_(p["codes"]))) if i]
    return relations.suggest_from_reports(ctx.session, company_ids=ids)


def run_naver_themes(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import naver_themes

    limit = int(p["limit"]) if p.get("limit") is not None else None
    if limit is not None and not 1 <= limit <= 1000:
        raise ValueError("limit 는 1~1000")
    return naver_themes.sync(ctx.session, ctx.provider("naver"),
                             max_drop_ratio=ctx.settings.naver_theme_max_drop_ratio,
                             dry_run=bool(p.get("dry_run")), limit=limit)


def run_contract_relations(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.db.models import Company
    from app.services import supply_contracts

    days = int(p["days"]) if p.get("days") is not None else ctx.settings.relations_contract_default_days
    if not 1 <= days <= 90:
        raise ValueError("days 는 1~90")
    end = _date(p, "end", today_kst())
    begin = _date(p, "start", end - timedelta(days=days - 1))
    if (end - begin).days > 92:
        raise ValueError("한 번에 93일까지만 조회합니다")
    corp_codes = None
    if p.get("codes"):
        corp_codes = [c for c in ctx.session.scalars(
            select(Company.dart_corp_code).join(Stock, Stock.company_id == Company.id)
            .where(Stock.short_code.in_(p["codes"]))) if c]
        if not corp_codes:
            raise LookupError("codes 에 해당하는 DART 고유번호가 없습니다(dart.corp_code_sync 먼저)")
    limit = int(p["limit"]) if p.get("limit") is not None else None
    if limit is not None and not 1 <= limit <= 2000:
        raise ValueError("limit 는 1~2000")
    return supply_contracts.sync(ctx.session, ctx.provider("dart"), begin=begin, end=end,
                                 auto_active=ctx.settings.relations_contract_auto_active, corp_codes=corp_codes,
                                 limit=limit, refresh=bool(p.get("refresh")))


def run_alerts(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import alerts

    return alerts.generate_alerts(ctx.session, _base_date(ctx, p))


def run_accuracy(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import accuracy

    days = int(p.get("days", 30))
    run = accuracy.run_checks(ctx.session, _date(p, "date", today_kst()), days=days, only=p.get("only"))
    return {"run_id": run.id, "status": run.status,
            "counts": {c["key"]: c["count"] for c in run.checks if c["count"]}}


def run_reports(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import reports

    rep = reports.build_report(ctx.session, p.get("kind") or "daily", _base_date(ctx, p))
    return {"report_id": rep.id, "kind": rep.kind, "period_end": rep.period_end.isoformat(),
            "sections": sorted(rep.sections)}


def run_telegram(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.services import telegram

    return telegram.send_briefings(ctx.session, ctx.settings, p.get("kind") or "daily", _base_date(ctx, p))


def run_ai_enqueue(ctx: JobContext, p: dict[str, Any]) -> dict[str, Any]:
    from app.ai import jobs as ai_jobs  # 순환 import 방지

    job_type = p.get("job_type") or "daily-story"
    if job_type in ("intraday-story", "close-story"):
        # 장중·장 마감 이야기: 오늘 날짜, 최신 장중 스냅샷 기준. slot 생략 시 현재 시각의 정시
        from app.ai.live import enqueue_live_story

        job = enqueue_live_story(ctx.session, job_type, created_by="scheduler", slot=p.get("slot"),
                                 force=bool(p.get("force")))
        return {"ai_job_id": job.id, "job_type": job_type, "subject": job.dedupe_key, "status": job.status}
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
            '{"job_type": "daily-story|market-summary|macro-analysis|market-leaders|theme-analysis|hidden-growth|'
            'historical-analysis|weekly-story|intraday-story|close-story", '
            '"trade_date": "...", "force": false, "slot": "HH:MM(intraday-story, 생략 시 현재 정시)"}'),
    JobSpec("kis.market_flows", "kis", "시장별 투자자 매매동향(KIS, 코스피·코스닥)", run_kis_market_flows,
            '{"base_date": "YYYY-MM-DD"} (생략 시 오늘)'),
    JobSpec("kis.investor_flows", "kis", "종목별 투자자 매매동향(KIS, 거래대금 상위 종목)", run_kis_stock_flows,
            '{"start": "...", "end": "...", "universe_size": 300} 또는 {"codes": ["005930"]}'),
    JobSpec("analysis.leaders", None, "주도주 점수·순위·사건 계산", run_leaders,
            '{"trade_date": "YYYY-MM-DD", "periods": [5,20]} 또는 {"start": "...", "end": "..."}(이력 일괄 계산)'),
    JobSpec("dart.business_reports", "dart", "[수동·보조] 사업보고서 원본 수집·사업 내용 추출(기업개황 갱신 포함)",
            run_business_reports,
            '{"limit": 100} 또는 {"codes": ["005930"]}, "refresh": false, "with_company": true '
            '(최근 330일 안 보고서가 있으면 건너뜀)'),
    JobSpec("dart.financials", "dart", "재무 주요계정 수집(다중회사 100개사/호출, 연결·별도)", run_financials,
            '{"years": [2025, 2026], "reprt_codes": ["11011","11013","11012","11014"], "codes": ["005930"], '
            '"with_cashflow": false} (생략 시 작년·올해 전체 보고서)'),
    JobSpec("dart.business_reports_reparse", None, "보관 원본으로 사업보고서 다시 추출(API 호출 없음)",
            run_business_reparse, '{} (파서 버전이 다른 것만) 또는 {"all": true} 또는 {"ids": [1,2]}'),
    JobSpec("themes.rule_classify", None, "[수동·보조] 사업보고서 키워드로 테마 연결 제안 만들기(검토 대기)",
            run_theme_rule_classify,
            '{} 또는 {"codes": ["005930"]}, {"limit": 100}'),
    JobSpec("themes.ai_classify", None, "AI 테마 분류 작업 만들기(기업당 1회, 하루 limit 개)", run_theme_ai_classify,
            '{"limit": 20} 또는 {"codes": ["005930"]}'),
    JobSpec("themes.discover", None, "시장 동반 움직임으로 신규 테마 후보 찾기(+AI 공통점 조사)", run_theme_discover,
            '{"trade_date": "YYYY-MM-DD", "trigger_ai": true} (생략 시 최신 시세일)'),
    JobSpec("themes.scores", None, "테마 관심도(온도)·생애주기 계산", run_theme_scores,
            '{"trade_date": "YYYY-MM-DD"} 또는 {"start": "...", "end": "..."}(이력 일괄 계산)'),
    JobSpec("analysis.hidden", None, "숨은 상승주 탐색(유형별 조건·신규 발견)", run_hidden,
            '{"trade_date": "YYYY-MM-DD"} 또는 {"start": "...", "end": "..."}(이력 일괄, AI 작업 없음)'),
    JobSpec("analysis.backtest", None, "분석 알고리즘 백테스트(발견 당시 목록 → 이후 5·20·60·120일 성과)",
            run_backtest, '{"kind": "hidden|leaders|themes", "start": "...", "end": "...", "type": "steady", '
            '"top_n": 20, "horizons": [5,20,60,120]}'),
    JobSpec("archive.snapshots", None, "시장 스냅샷(유사 시장·타임머신·장기 분석용, 전체 이력 재계산)", run_snapshots,
            "{}"),
    JobSpec("reprocess.public_prices", None, "보관 원본으로 공공데이터 시세 재처리(상장폐지 종목 복구, API 호출 없음)",
            run_reprocess_prices, '{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD", "max_days": 120}'),
    JobSpec("history.backfill", None, "과거 분석 이력 일괄 계산(시장 종합·주도주·테마 온도·숨은 상승주 → 스냅샷)",
            run_history_backfill, '{"start": "YYYY-MM-DD", "end": "...", "steps": ["leaders"], "chunk_days": 20} '
            '(관리자 > 과거 이력 화면 권장)'),
    JobSpec("relations.suggest", None, "[수동·보조] 사업보고서 계열회사·타법인 출자 항목으로 기업 관계 제안(검토 대기)",
            run_relations_suggest, '{} 또는 {"codes": ["005930"]}'),
    JobSpec("themes.naver_sync", "naver", "네이버 증권 테마·테마별 종목 동기화(바뀐 것만 반영, 급감 시 중단)",
            run_naver_themes, '{} 또는 {"dry_run": true} 또는 {"dry_run": true, "limit": 5}(미리보기, DB 변경 없음)'),
    JobSpec("relations.contract_sync", "dart", "단일판매·공급계약체결 공시로 공급사·고객사 관계 만들기",
            run_contract_relations,
            '{} (최근 RELATIONS_CONTRACT_DEFAULT_DAYS 일) 또는 {"days": 7} 또는 {"start": "YYYY-MM-DD", "end": "..."}, '
            '{"codes": ["005930"]}, {"limit": 200}, {"refresh": true}'),
    JobSpec("alerts.generate", None, "관심 종목·테마 변화 알림 만들기(저장된 결과 기준, 공개 권한 확인)", run_alerts,
            '{"trade_date": "YYYY-MM-DD"} (생략 시 최신 시세일)'),
    JobSpec("quality.accuracy", None, "데이터 정확성 점검(시세·지수·재무·분석 결과 대조, 읽기 전용)", run_accuracy,
            '{"date": "YYYY-MM-DD", "days": 30, "only": ["price_ohlc", ...]} (생략 시 오늘·30일)'),
    JobSpec("reports.build", None, "일간·주간 금융 리포트 만들기(저장된 결과 모음)", run_reports,
            '{"kind": "daily|weekly", "trade_date": "YYYY-MM-DD"} (생략 시 최신 시세일)'),
    JobSpec("telegram.briefing", None, "텔레그램 금융 브리핑 발송(금융 전용 봇, 수신 동의 회원만)", run_telegram,
            '{"kind": "daily|weekly", "trade_date": "YYYY-MM-DD"}'),
    JobSpec("nas.sync", None, "원본 파일 NAS 동기화", run_nas_sync, '{"limit": 500}'),
    JobSpec("backup.nas_upload", None, "DB 백업 덤프 NAS 복사", run_backup_nas_upload, '{"limit": 10}'),
]}
