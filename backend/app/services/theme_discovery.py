"""v0.4 ③ 신규 테마 발견 — 시장 데이터 기반 동반 움직임 탐지 + 관리자 검토.

시장 기반 탐지(기준일 d)
1. 대상: 주도주와 같은 유니버스(보통주, 20일 평균 거래대금 ≥ 기준값).
2. 움직임 종목: 5일 시장 대비 수익률 상위 `mover_pct`% 이면서
   거래대금 비율(5일 평균 / 직전 20일 평균) ≥ `tv_ratio_min`.
3. 움직임 종목끼리 최근 20거래일 일별 등락률 상관계수 ≥ `corr_min` 이면 잇고, 연결된 묶음 중 3종목 이상을 후보로 본다.
4. 묶음의 절반 이상이 이미 같은 테마에 속하면 '기존 테마로 설명됨'으로 보고 후보를 만들지 않는다.
5. 최근 `dedupe_days`일 안의 후보와 구성이 60% 이상 겹치면 새로 만들지 않는다.

가격 상관만으로 테마를 확정하지 않는다: 후보는 검토 전 상태이며, 공통점 조사(theme-discovery AI 작업)와
관리자 승인을 거쳐야 테마가 된다.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.timeutil import now_utc
from app.db.models import (
    AiJob,
    BusinessReport,
    BusinessReportSection,
    Stock,
    Theme,
    ThemeCandidate,
    ThemeStock,
)
from app.services import leaders
from app.services import themes as th
from app.services.theme_classify import keyword_pattern

DEFAULTS = {"period": 5, "corr_days": 20, "mover_pct": 5.0, "tv_ratio_min": 1.5, "corr_min": 0.5,
            "min_size": 3, "max_size": 15, "explained_share": 0.5, "dedupe_days": 20, "dedupe_overlap": 0.6,
            "min_avg_trading_value": 500_000_000}
AI_JOB = "theme-discovery"


def _corr(a: list[float], b: list[float]) -> float | None:
    pairs = [(x, y) for x, y in zip(a, b, strict=False) if x is not None and y is not None]
    if len(pairs) < 10:
        return None
    xs, ys = zip(*pairs, strict=False)
    sx, sy = statistics.pstdev(xs), statistics.pstdev(ys)
    if sx == 0 or sy == 0:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    return sum((x - mx) * (y - my) for x, y in pairs) / (len(pairs) * sx * sy)


def find_movers(data: leaders._Data, p: dict[str, Any]) -> list[dict[str, Any]]:
    n, nd = p["period"], len(data.dates)
    if nd < n + p["corr_days"]:
        return []
    rows = []
    for sid in data.today:
        tv = data.tv[sid]
        base = [t for t in tv[nd - 20 - n:nd - n] if t is not None]
        recent = [t for t in tv[nd - n:] if t is not None]
        rates = [r for r in data.rate[sid][nd - n:] if r is not None]
        if len(rates) < n or len(base) < 15 or not recent:
            continue
        if statistics.fmean(base + recent) < p["min_avg_trading_value"]:
            continue
        ret = (math.prod(1 + r / 100 for r in rates) - 1) * 100
        rows.append({"sid": sid, "ret": ret, "tv_ratio": statistics.fmean(recent) / max(statistics.fmean(base), 1.0)})
    if len(rows) < 10:
        return []
    by_market: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        by_market[data.info[r["sid"]]["market"]].append(r["ret"])
    med = {m: statistics.median(v) for m, v in by_market.items()}
    for r in rows:
        r["rel"] = r["ret"] - med[data.info[r["sid"]]["market"]]
    pct = leaders.percentiles({r["sid"]: r["rel"] for r in rows})
    cut = 100 - p["mover_pct"]
    return [r for r in rows if pct[r["sid"]] >= cut and r["tv_ratio"] >= p["tv_ratio_min"]]


def cluster_movers(data: leaders._Data, movers: list[dict[str, Any]], p: dict[str, Any]
                   ) -> list[tuple[list[int], float]]:
    nd = len(data.dates)
    series = {m["sid"]: data.rate[m["sid"]][nd - p["corr_days"]:] for m in movers}
    ids = list(series)
    adj: dict[int, set[int]] = defaultdict(set)
    corrs: dict[tuple[int, int], float] = {}
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            c = _corr(series[a], series[b])  # type: ignore[arg-type]
            if c is not None and c >= p["corr_min"]:
                adj[a].add(b)
                adj[b].add(a)
                corrs[(min(a, b), max(a, b))] = c
    seen: set[int] = set()
    out = []
    for s in ids:
        if s in seen or s not in adj:
            continue
        comp, stack = set(), [s]
        while stack:
            x = stack.pop()
            if x in comp:
                continue
            comp.add(x)
            stack.extend(adj[x] - comp)
        seen |= comp
        if len(comp) < p["min_size"]:
            continue
        members = sorted(comp, key=lambda x: -len(adj[x]))[:p["max_size"]]
        cs = [corrs.get((a, b)) for a in members for b in members if a < b]
        cs = [c for c in cs if c is not None]
        out.append((members, round(statistics.fmean(cs), 3) if cs else 0.0))
    return out


def _report_texts(session: Session, stock_ids: list[int]) -> dict[int, str]:
    out = {}
    for st in session.scalars(select(Stock).where(Stock.id.in_(stock_ids))):
        if not st.company_id:
            continue
        rep = session.scalar(select(BusinessReport).where(BusinessReport.company_id == st.company_id)
                             .order_by(BusinessReport.rcept_date.desc()).limit(1))
        if rep is None:
            continue
        secs = session.scalars(select(BusinessReportSection.text).where(
            BusinessReportSection.report_id == rep.id,
            BusinessReportSection.section_key.in_(("overview", "products", "new_business")))).all()
        out[st.id] = "\n".join(secs)
    return out


def keyword_hints(session: Session, stock_ids: list[int]) -> list[dict[str, Any]]:
    """묶음 종목의 사업보고서에서 절반 이상 공통으로 나오는 기존 테마 키워드(공통점 힌트, 확정 아님)."""
    texts = _report_texts(session, stock_ids)
    if len(texts) < 2:
        return []
    cnt: Counter[tuple[str, str]] = Counter()
    for t in session.scalars(select(Theme).where(Theme.status.in_(("active", "candidate")))):
        for kw in t.keywords:
            pat = keyword_pattern(kw)
            n = sum(1 for txt in texts.values() if pat.search(txt))
            if n * 2 >= len(texts):
                cnt[(t.name, kw)] = n
    return [{"theme": k[0], "keyword": k[1], "stocks": v, "of": len(texts)} for k, v in cnt.most_common(10)]


def _jaccard(a: set[int], b: set[int]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def discover(session: Session, d: date, *, params: dict[str, Any] | None = None, trigger_ai: bool = True
             ) -> dict[str, Any]:
    p = {**DEFAULTS, **(params or {})}
    data = leaders._Data(session, d, p["period"] + p["corr_days"] + 20)
    movers = find_movers(data, p)
    out: dict[str, Any] = {"trade_date": d.isoformat(), "movers": len(movers), "clusters": 0, "created": [],
                           "explained": 0, "duplicate": 0}
    if not movers:
        out["note"] = "움직임 종목이 없거나 시세 이력이 부족합니다"
        return out
    mv = {m["sid"]: m for m in movers}
    clusters = cluster_movers(data, movers, p)
    out["clusters"] = len(clusters)
    links: dict[int, set[int]] = defaultdict(set)
    for tid, sid in session.execute(select(ThemeStock.theme_id, ThemeStock.stock_id).where(
            ThemeStock.status == "active", ThemeStock.stock_id.in_(list(mv)))):
        links[sid].add(tid)
    recent = session.scalars(select(ThemeCandidate).where(
        ThemeCandidate.source == "market", ThemeCandidate.status.in_(("pending", "approved")),
        ThemeCandidate.detected_date >= d - timedelta(days=p["dedupe_days"]))).all()
    for members, avg_corr in clusters:
        theme_hits = Counter(t for sid in members for t in links.get(sid, ()))
        if theme_hits and theme_hits.most_common(1)[0][1] / len(members) >= p["explained_share"]:
            out["explained"] += 1
            continue
        sset = {data.info[s]["code"] for s in members}
        if any(_jaccard(sset, {m["code"] for m in c.members}) >= p["dedupe_overlap"] for c in recent):
            out["duplicate"] += 1
            continue
        mem = [{"stock_id": s, "code": data.info[s]["code"], "name": data.info[s]["name"],
                "market": data.info[s]["market"], "sector": data.sector_names.get(data.info[s]["sector"]),
                "relative_pp": round(mv[s]["rel"], 2), "return_pct": round(mv[s]["ret"], 2),
                "tv_ratio": round(mv[s]["tv_ratio"], 2), "in_themes": len(links.get(s, ()))} for s in members]
        sectors = Counter(m["sector"] for m in mem if m["sector"])
        cand = ThemeCandidate(
            source="market", detected_date=d, members=mem, signature=",".join(sorted(sset))[:200],
            stats={"period": p["period"], "avg_corr": avg_corr, "corr_days": p["corr_days"],
                   "avg_relative_pp": round(statistics.fmean(m["relative_pp"] for m in mem), 2),
                   "avg_tv_ratio": round(statistics.fmean(m["tv_ratio"] for m in mem), 2),
                   "sectors": sectors.most_common(5), "hints": keyword_hints(session, members),
                   "params": {k: p[k] for k in ("mover_pct", "tv_ratio_min", "corr_min")}})
        session.add(cand)
        session.flush()
        recent = [*recent, cand]
        out["created"].append(cand.id)
    session.commit()
    if trigger_ai:
        out["ai"] = [enqueue_discovery_ai(session, session.get(ThemeCandidate, cid)) for cid in out["created"]]
    return out


def enqueue_discovery_ai(session: Session, cand: ThemeCandidate, *, by: str = "scheduler",
                         force: bool = False) -> dict[str, Any]:
    from app.ai import jobs as ai_jobs
    from app.ai.licenses import LicenseBlockedError

    try:
        job = ai_jobs.create_ai_job(session, AI_JOB, cand.detected_date, subject=f"cand-{cand.id}", created_by=by,
                                    force=force, priority=60)
    except (LicenseBlockedError, LookupError) as e:
        return {"candidate_id": cand.id, "ai_job_id": None, "reason": str(e)}
    cand.ai_job_id = job.id
    session.commit()
    return {"candidate_id": cand.id, "ai_job_id": job.id}


def apply_ai_discovery(session: Session, job: AiJob, cleaned: dict[str, Any]) -> dict[str, int]:
    cid = int(str(job.request_json["subject"]["candidate_id"]))
    cand = session.get(ThemeCandidate, cid)
    if cand is None:
        return {"updated": 0}
    cand.ai_result = cleaned
    cand.ai_job_id = job.id
    if cleaned.get("proposed_name") and cleaned.get("is_theme_likely") != "no" and not cand.name:
        cand.name = cleaned["proposed_name"][:100]
        cand.description = cleaned.get("proposed_description")
        cand.keywords = th._clean_list(cleaned.get("keywords"))
        if cleaned.get("parent_slug"):
            parent = session.scalar(select(Theme).where(Theme.slug == cleaned["parent_slug"]))
            cand.parent_theme_id = parent.id if parent else None
    return {"updated": 1}


# ── 검토 ──────────────────────────────────────────────────────
def approve_candidate(session: Session, cand: ThemeCandidate, *, name: str | None = None,
                      target_theme_id: int | None = None, level: int | None = None, parent_id: int | None = None,
                      keywords: list[str] | None = None, codes: list[str] | None = None,
                      relation_type: str = "unverified", note: str | None = None, by: str | None = None
                      ) -> Theme:
    """새 테마로 만들거나(target 없음) 기존 테마에 합친다. 고른 종목만 연결하며 관계는 기본 '관련성 미확인'."""
    if cand.status != "pending":
        raise th.ThemeError(f"이미 처리된 후보입니다({cand.status})")
    if target_theme_id:
        theme = session.get(Theme, target_theme_id)
        if theme is None:
            raise LookupError("대상 테마가 없습니다")
        if theme.status == "merged":
            raise th.ThemeError("병합된 테마에는 합칠 수 없습니다")
    else:
        if parent_id is None and level is None:
            parent_id = cand.parent_theme_id  # 후보에 제안된 상위 테마
        lvl = level or (min(3, (session.get(Theme, parent_id).level + 1)) if parent_id else 1)  # type: ignore[union-attr]
        theme = th.create_theme(session, name=name or cand.name or "", level=lvl, parent_id=parent_id,
                                description=cand.description,
                                keywords=keywords if keywords is not None else cand.keywords,
                                origin="discovery", by=by)
    chosen = set(codes) if codes is not None else {m["code"] for m in cand.members}
    for m in cand.members:
        if m["code"] not in chosen:
            continue
        st = session.scalar(select(Stock).where(Stock.short_code == m["code"]))
        if st is None:
            continue
        th.link_stock(session, theme, st, relation_type=relation_type, origin="discovery",
                      rationale="신규 테마 후보 승인(시장 동반 움직임)" if cand.source == "market"
                      else "신규 테마 후보 승인(사업보고서)", reason=f"후보 #{cand.id} 승인", by=by)
        for ev in cand.evidence:
            if ev.get("code") == m["code"] and ev.get("report_id"):
                try:
                    th.add_evidence(session, theme, st, source_type="business_report", excerpt=ev["quote"],
                                    report_id=ev["report_id"], section_key=ev["section_key"], by=by)
                except (th.ThemeError, LookupError, KeyError):
                    pass
    cand.status, cand.theme_id = "approved", theme.id
    cand.reviewed_by, cand.reviewed_at, cand.review_note = by, now_utc(), (note or "").strip() or None
    session.flush()
    return theme


def reject_candidate(session: Session, cand: ThemeCandidate, *, note: str | None = None, by: str | None = None
                     ) -> None:
    if cand.status != "pending":
        raise th.ThemeError(f"이미 처리된 후보입니다({cand.status})")
    cand.status, cand.reviewed_by, cand.reviewed_at = "rejected", by, now_utc()
    cand.review_note = (note or "").strip() or None


def list_candidates(session: Session, *, status: str = "pending", limit: int = 50) -> list[dict[str, Any]]:
    rows = session.scalars(select(ThemeCandidate).where(ThemeCandidate.status == status)
                           .order_by(ThemeCandidate.detected_date.desc(), ThemeCandidate.id.desc()).limit(limit))
    out = []
    for c in rows:
        parent = session.get(Theme, c.parent_theme_id) if c.parent_theme_id else None
        theme = session.get(Theme, c.theme_id) if c.theme_id else None
        out.append({"id": c.id, "source": c.source, "detected_date": c.detected_date,
                    "name": c.name, "display_name": c.name or f"동반 상승 그룹 #{c.id}", "description": c.description,
                    "parent": {"id": parent.id, "name": parent.name} if parent else None, "keywords": c.keywords,
                    "members": c.members, "stats": c.stats, "evidence": c.evidence, "ai_job_id": c.ai_job_id,
                    "ai_result": c.ai_result, "status": c.status, "review_note": c.review_note,
                    "theme": {"id": theme.id, "name": theme.name, "slug": theme.slug} if theme else None})
    return out
