"""금융 지식 그래프(v0.6 ④): 종목·테마·업종·기업 관계를 한 화면에서 잇는다.

- 노드: stock(상장 종목) · theme(활성 테마) · sector(KIS 지수업종중분류)
- 간선: 종목–테마(관리자 확정 연결), 테마–테마(유사·연관), 상위–하위 테마, 종목–업종, 종목–종목(승인된 기업 관계)
- 모두 관리자가 확정했거나 종목 마스터에 있는 구조 정보다. 숫자(시세·점수)는 싣지 않는다.
- 사업보고서 근거 문장은 dart/document 공개 권한이 있을 때만 API 계층에서 붙인다.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.db.models import (
    CompanyRelationship,
    SectorCode,
    Stock,
    Theme,
    ThemeRelationship,
    ThemeScore,
    ThemeStock,
)
from app.services import relations as rel_svc
from app.services import themes as theme_svc

MAX_NODES = 60
THEME_MEMBERS = 24
SECTOR_MEMBERS = 16
EDGE_LABELS = {"member": "테마 구성", "parent": "상위·하위 테마", "theme_rel": "테마 간 관계", "sector": "업종",
               "company": "기업 관계"}
NODE_LABELS = {"stock": "종목", "theme": "테마", "sector": "업종"}


class GraphError(ValueError):
    pass


def _sector_of(st: Stock) -> str | None:
    flags = st.flags or {}
    return flags.get("지수업종중분류") or flags.get("지수업종대분류")


class _Builder:
    def __init__(self, session: Session):
        self.s = session
        self.nodes: dict[str, dict[str, Any]] = {}
        self.edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.truncated = False
        self.sector_names = dict(session.execute(select(SectorCode.code, SectorCode.name)).all())

    # ── 노드 ─────────────────────────────────────────────
    def add_node(self, key: str, **attrs: Any) -> bool:
        if key in self.nodes:
            return True
        if len(self.nodes) >= MAX_NODES:
            self.truncated = True
            return False
        self.nodes[key] = {"id": key, **attrs}
        return True

    def stock_node(self, st: Stock) -> str:
        key = f"stock:{st.short_code}"
        self.add_node(key, type="stock", label=st.name, code=st.short_code, market=st.market)
        return key

    def theme_node(self, t: Theme) -> str:
        key = f"theme:{t.slug}"
        self.add_node(key, type="theme", label=t.name, slug=t.slug, level=t.level)
        return key

    def sector_node(self, code: str) -> str:
        key = f"sector:{code}"
        self.add_node(key, type="sector", label=self.sector_names.get(code) or f"업종 {code}", code=code)
        return key

    def add_edge(self, a: str, b: str, etype: str, **attrs: Any) -> None:
        if a not in self.nodes or b not in self.nodes or a == b:
            return
        k = (min(a, b), max(a, b), etype + str(attrs.get("relation_type") or ""))
        self.edges.setdefault(k, {"source": a, "target": b, "type": etype, **attrs})

    # ── 이웃 ─────────────────────────────────────────────
    def expand(self, key: str) -> list[str]:
        kind, ident = key.split(":", 1)
        return {"stock": self._stock_nb, "theme": self._theme_nb, "sector": self._sector_nb}[kind](key, ident)

    def _stock(self, code: str) -> Stock | None:
        return self.s.scalar(select(Stock).where(Stock.short_code == code)
                             .order_by(Stock.status != "listed", Stock.id.desc()).limit(1))

    def _stock_nb(self, key: str, code: str) -> list[str]:
        st = self._stock(code)
        if st is None:
            return []
        out: list[str] = []
        for t, ts in self.s.execute(select(Theme, ThemeStock).join(ThemeStock, ThemeStock.theme_id == Theme.id)
                                    .where(ThemeStock.stock_id == st.id, ThemeStock.status == "active",
                                           Theme.status == "active")
                                    .order_by(ThemeStock.relevance_score.desc().nulls_last())):
            k = self.theme_node(t)
            self.add_edge(key, k, "member", relation_type=ts.relation_type,
                          label=theme_svc.RELATION_TYPES.get(ts.relation_type, ts.relation_type))
            out.append(k)
        if st.company_id:
            for r in self.s.scalars(select(CompanyRelationship).where(
                    CompanyRelationship.status == "active",
                    or_(CompanyRelationship.from_company_id == st.company_id,
                        CompanyRelationship.to_company_id == st.company_id))):
                other_id = r.to_company_id if r.from_company_id == st.company_id else r.from_company_id
                other = self.s.scalar(select(Stock).where(Stock.company_id == other_id, Stock.status == "listed")
                                      .order_by(Stock.security_type != "stock", Stock.id).limit(1))
                if other is None:
                    continue  # 비상장 기업은 그래프에 싣지 않는다(종목 화면 관계 목록에는 나옴)
                k = self.stock_node(other)
                frm = key if r.from_company_id == st.company_id else k
                to = k if frm == key else key
                self.add_edge(frm, to, "company", relation_type=r.relation_type, relation_id=r.id,
                              label=rel_svc.REL_TYPES.get(r.relation_type, r.relation_type),
                              evidence=[dict(e) for e in r.evidence])
                out.append(k)
        sec = _sector_of(st)
        if sec:
            k = self.sector_node(sec)
            self.add_edge(key, k, "sector", label="업종")
            out.append(k)
        return out

    def _theme_nb(self, key: str, slug: str) -> list[str]:
        t = self.s.scalar(select(Theme).where(Theme.slug == slug, Theme.status == "active"))
        if t is None:
            return []
        out: list[str] = []
        if t.parent_id:
            p = self.s.get(Theme, t.parent_id)
            if p is not None and p.status == "active":
                k = self.theme_node(p)
                self.add_edge(k, key, "parent", label="하위 테마")
                out.append(k)
        for c in self.s.scalars(select(Theme).where(Theme.parent_id == t.id, Theme.status == "active")
                                .order_by(Theme.name)):
            k = self.theme_node(c)
            self.add_edge(key, k, "parent", label="하위 테마")
            out.append(k)
        for r in self.s.scalars(select(ThemeRelationship).where(
                or_(ThemeRelationship.theme_a_id == t.id, ThemeRelationship.theme_b_id == t.id))):
            o = self.s.get(Theme, r.theme_b_id if r.theme_a_id == t.id else r.theme_a_id)
            if o is None or o.status != "active":
                continue
            k = self.theme_node(o)
            self.add_edge(key, k, "theme_rel", relation_type=r.relation_type,
                          label=theme_svc.THEME_RELATIONS.get(r.relation_type, r.relation_type))
            out.append(k)
        for st, ts in self.s.execute(select(Stock, ThemeStock).join(ThemeStock, ThemeStock.stock_id == Stock.id)
                                     .where(ThemeStock.theme_id == t.id, ThemeStock.status == "active",
                                            Stock.status == "listed")
                                     .order_by(ThemeStock.relevance_score.desc().nulls_last(), Stock.name)
                                     .limit(THEME_MEMBERS)):
            k = self.stock_node(st)
            self.add_edge(k, key, "member", relation_type=ts.relation_type,
                          label=theme_svc.RELATION_TYPES.get(ts.relation_type, ts.relation_type))
            out.append(k)
        return out

    def _sector_nb(self, key: str, code: str) -> list[str]:
        # 업종 구성 종목은 많으므로, 테마나 기업 관계로 이미 다른 정보와 이어진 종목을 먼저 싣는다
        linked = select(ThemeStock.stock_id).where(ThemeStock.status == "active")
        rows = self.s.scalars(select(Stock).where(Stock.status == "listed", Stock.security_type == "stock",
                                                  Stock.flags["지수업종중분류"].astext == code)
                              .order_by(Stock.id.notin_(linked), Stock.name).limit(SECTOR_MEMBERS))
        out = []
        for st in rows:
            k = self.stock_node(st)
            self.add_edge(k, key, "sector", label="업종")
            out.append(k)
        return out


def _close_company_edges(b: _Builder) -> None:
    """이미 실린 종목끼리의 승인된 기업 관계 간선을 보탠다(같은 테마의 두 종목이 서로 관계인 경우 등)."""
    codes = [n["code"] for n in b.nodes.values() if n["type"] == "stock"]
    if len(codes) < 2:
        return
    by_company = {cid: code for code, cid in b.s.execute(
        select(Stock.short_code, Stock.company_id).where(Stock.short_code.in_(codes), Stock.status == "listed",
                                                         Stock.company_id.is_not(None)))}
    if len(by_company) < 2:
        return
    for r in b.s.scalars(select(CompanyRelationship).where(
            CompanyRelationship.status == "active", CompanyRelationship.from_company_id.in_(by_company),
            CompanyRelationship.to_company_id.in_(by_company))):
        b.add_edge(f"stock:{by_company[r.from_company_id]}", f"stock:{by_company[r.to_company_id]}", "company",
                   relation_type=r.relation_type, relation_id=r.id,
                   label=rel_svc.REL_TYPES.get(r.relation_type, r.relation_type),
                   evidence=[dict(e) for e in r.evidence])


def default_center(session: Session) -> str | None:
    d = session.scalar(select(func.max(ThemeScore.trade_date)))
    if d is not None:
        slug = session.scalar(select(Theme.slug).join(ThemeScore, ThemeScore.theme_id == Theme.id)
                              .where(ThemeScore.trade_date == d, Theme.status == "active",
                                     ThemeScore.score.is_not(None))
                              .order_by(ThemeScore.score.desc()).limit(1))
        if slug:
            return f"theme:{slug}"
    slug = session.scalar(select(Theme.slug).where(Theme.status == "active").order_by(Theme.level, Theme.id).limit(1))
    return f"theme:{slug}" if slug else None


def neighborhood(session: Session, center: str | None, depth: int = 1) -> dict[str, Any]:
    if depth not in (1, 2):
        raise GraphError("depth 는 1 또는 2")
    center = center or default_center(session)
    if center is None:
        return {"center": None, "nodes": [], "edges": [], "truncated": False, "available": False}
    kind, _, ident = center.partition(":")
    if kind not in NODE_LABELS or not ident or len(ident) > 80:
        raise GraphError("center 는 stock:종목코드, theme:슬러그, sector:업종코드 형식")
    b = _Builder(session)
    # 중심 노드부터 만든다(없으면 404)
    if kind == "stock":
        st = b._stock(ident)
        if st is None:
            raise LookupError("종목이 없습니다")
        center = b.stock_node(st)
    elif kind == "theme":
        t = session.scalar(select(Theme).where(Theme.slug == ident, Theme.status == "active"))
        if t is None:
            raise LookupError("테마가 없습니다")
        center = b.theme_node(t)
    else:
        if not session.scalar(select(func.count()).select_from(Stock)
                              .where(Stock.flags["지수업종중분류"].astext == ident)):
            raise LookupError("업종이 없습니다")
        center = b.sector_node(ident)
    b.nodes[center]["depth"] = 0
    queue: deque[tuple[str, int]] = deque([(center, 0)])
    seen = {center}
    while queue:
        key, dist = queue.popleft()
        if dist >= depth:
            continue
        # 2단계에서는 업종을 펼치지 않는다(업종은 너무 넓어 그래프가 흐려진다)
        if dist > 0 and key.startswith("sector:"):
            continue
        for nb in b.expand(key):
            if nb in b.nodes and nb not in seen:
                seen.add(nb)
                b.nodes[nb].setdefault("depth", dist + 1)
                queue.append((nb, dist + 1))
    _close_company_edges(b)
    nodes = list(b.nodes.values())
    for n in nodes:
        n.setdefault("depth", depth)
    counts = {t: sum(1 for n in nodes if n["type"] == t) for t in NODE_LABELS}
    return {"center": center, "depth": depth, "nodes": nodes, "edges": list(b.edges.values()),
            "truncated": b.truncated, "available": True, "counts": counts,
            "labels": {"nodes": NODE_LABELS, "edges": EDGE_LABELS, "company": rel_svc.REL_TYPES,
                       "member": theme_svc.RELATION_TYPES, "theme_rel": theme_svc.THEME_RELATIONS},
            "max_nodes": MAX_NODES,
            "note": "관리자가 확정한 테마 연결·기업 관계와 종목 마스터의 업종 정보만 잇습니다. "
                    "연결은 사업상 관계를 뜻하며 주가가 함께 움직인다는 뜻이 아닙니다."}
