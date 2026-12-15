"""v1.6 검증 규칙: '52주 신고가', '60일 수익률' 같은 기간 표현은 지어낸 수치로 보지 않는다.

요청 데이터에는 new_high_52w·ret_60 처럼 항목 이름(dict 키)에만 숫자가 있어서, 예전에는 본문의 52·60 이
'요청 데이터에 없는 수치'로 걸려 이야기가 보류됐다. 기간 단위가 붙은 경우에만 허용하고, 같은 숫자라도
값(52%, 60원, 1,200주)으로 쓰면 계속 거른다.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.ai.validate import key_numbers, numbers_in, unmatched_numbers, validate_response
from app.db.models import AiStory
from tests.test_v02 import _good_response, _set_license, client, mdb  # noqa: F401 (fixtures)

REQ = {
    "data_as_of": "2026-12-11T15:30:00+09:00",
    "metrics": {"highs_lows": {"new_high_52w": 12, "new_low_52w": 3},
                "leaders": [{"code": "005930", "ret_60": 18.4, "ret_5": 2.1}],
                "investor_flows": {"cumulative_20d": 1500}},
}


def _bad(text: str) -> list[str]:
    return unmatched_numbers(text, numbers_in(REQ), key_numbers(REQ))


def test_key_numbers_from_field_names():
    assert {Decimal(52), Decimal(60), Decimal(5), Decimal(20)} <= key_numbers(REQ)
    assert Decimal(52) not in numbers_in(REQ)  # 값으로는 여전히 없다


@pytest.mark.parametrize("text", [
    "52주 신고가를 쓴 종목은 12개였습니다.",
    "60일 수익률이 18.4%로 가장 높았습니다.",
    "최근 20거래일 누적으로 보면 흐름이 이어졌습니다.",
    "52 주 신저가 종목은 3개입니다.",
    "120일 이동평균선 위에 머물렀습니다.",  # 표준 기간
    "12개월 동안",  # 날짜 구성 숫자(12)
])
def test_period_expressions_allowed(text):
    assert _bad(text) == []


@pytest.mark.parametrize("text, bad", [
    ("상승률은 52%였습니다.", ["52"]),           # 키에만 있는 숫자를 값으로 쓰면 거른다
    ("주가가 60원 올랐습니다.", ["60"]),
    ("외국인이 1,200주를 샀습니다.", ["1,200"]),   # '주'가 주식 수일 때
    ("77일 연속 상승했습니다.", ["77"]),          # 요청에도 표준 기간에도 없는 기간
    ("52.5주 신고가", ["52.5"]),
    ("코스피가 9.99% 올랐습니다.", ["9.99"]),
])
def test_made_up_numbers_still_rejected(text, bad):
    assert _bad(text) == bad


def test_full_validation_passes_with_period_words():
    req = {**REQ, "schema_version": "1.0", "job_id": "7", "analysis_type": "daily-story",
           "sources": [{"id": "s1"}]}
    resp = {"schema_version": "1.0", "job_id": "7", "analysis_type": "daily-story",
            "data_as_of": req["data_as_of"], "title": "52주 신고가가 늘어난 하루",
            "summary": "52주 신고가 종목이 12개로 늘었고, 60일 수익률 1위는 18.4%였습니다.",
            "story": "최근 20일 동안 외국인 순매수가 이어졌습니다.",
            "confirmed_facts": [{"text": "52주 신고가 12개", "source_ids": ["s1"]}],
            "interpretations": [{"text": "강한 종목이 많아졌다고 볼 수 있습니다.", "based_on": ["fact:0"]}],
            "confidence": "medium"}
    _, v = validate_response(json.dumps(resp, ensure_ascii=False), req, known_stock_codes={"005930"})
    assert v["passed"], v["errors"]
    resp["story"] = "52주 신고가 종목의 평균 상승률은 52%였습니다."
    _, v = validate_response(json.dumps(resp, ensure_ascii=False), req, known_stock_codes={"005930"})
    assert not v["passed"] and v["errors"][0]["code"] == "number_not_in_request"
    assert v["errors"][0]["detail"]["numbers"] == ["52"]


def test_revalidate_held_story_after_rule_change(client, mdb):  # noqa: F811
    """예전 규칙으로 보류된 이야기를 재검증하면 게시 대기(draft)로 바뀐다. 자동 게시는 하지 않는다."""
    _set_license(mdb, "ai_transfer", "allowed")
    job = client.post("/api/admin/ai/jobs", json={"job_type": "market-summary"}, headers=client.admin).json()
    nxt = client.get("/api/ai-worker/jobs/next", headers=client.worker).json()
    body = _good_response(nxt["job"]["request"])
    body["watch_points"] = ["52주 신고가 종목 수와 60일 흐름을 함께 지켜볼 필요가 있습니다."]
    res = client.post(f"/api/ai-worker/jobs/{job['id']}/result", headers=client.worker,
                      json={"raw_text": json.dumps(body, ensure_ascii=False), "ai_provider": "openclaw"}).json()
    sid = res["story_id"]
    assert res["validation"]["passed"], res["validation"]
    # 예전 규칙으로 보류됐던 상태를 흉내 낸다
    with mdb() as s:
        st = s.get(AiStory, sid)
        st.status, st.validation_passed = "held", False
        s.commit()

    out = client.post(f"/api/admin/stories/{sid}/revalidate", headers=client.admin).json()
    assert out["validation"]["passed"] and out["status"] == "draft"
    d = client.get(f"/api/admin/stories/{sid}", headers=client.admin).json()
    assert d["events"][-1]["action"] == "revalidated" and d["events"][-1]["detail"]["from"] == "held"
    assert d["validation"]["passed"] and d["status"] == "draft"

    # 일괄 재검증: 「검증에 걸린 이야기 보류」를 켜 두면 진짜 지어낸 수치가 있는 보류 콘텐츠는 그대로 남는다
    client.put("/api/admin/ai/settings", json={"hold_failed_stories": True}, headers=client.admin)
    with mdb() as s:
        st = s.get(AiStory, sid)
        st.status, st.validation_passed, st.summary = "held", False, "코스피가 9.99% 폭등했습니다."
        s.commit()
    bulk = client.post("/api/admin/stories/revalidate-held", json={}, headers=client.admin).json()
    assert bulk["checked"] == 1 and bulk["now_draft"] == 0
    assert bulk["items"][0]["errors"] == ["number_not_in_request"]
    with mdb() as s:
        assert s.scalar(select(AiStory.status).where(AiStory.id == sid)) == "held"
