"""v1.8 검증에 걸린 이야기를 보류하지 않고 게시, 공개 화면 본문 아래 「주의」 표시.

기본(hold_failed_stories=false): 지어낸 수치·출처 표시 오류 같은 항목은 게시 대기(draft)로 두고, 자동 발행
설정이 켜져 있으면 그대로 게시한다. 투자 권유 표현·지시문 흔적·전망은 설정과 관계없이 보류한다.
"""

from __future__ import annotations

import json

from app.ai.jobs import caution_lines, should_hold
from tests.test_v02 import _good_response, _set_license, client, mdb  # noqa: F401 (fixtures)


def _submit(client, mutate) -> dict:  # noqa: F811
    job = client.post("/api/admin/ai/jobs", json={"job_type": "market-summary"}, headers=client.admin).json()
    nxt = client.get("/api/ai-worker/jobs/next", headers=client.worker).json()
    body = _good_response(nxt["job"]["request"])
    mutate(body)
    return client.post(f"/api/ai-worker/jobs/{job['id']}/result", headers=client.worker,
                       json={"raw_text": json.dumps(body, ensure_ascii=False), "ai_provider": "openclaw"}).json()


def test_should_hold_rules():
    bad_num = {"passed": False, "errors": [{"code": "number_not_in_request"}]}
    assert not should_hold("market-summary", bad_num, {"hold_failed_stories": False})
    assert should_hold("market-summary", bad_num, {"hold_failed_stories": True})
    assert should_hold("outlook-pre", bad_num, {"hold_failed_stories": False})
    assert should_hold("daily-story", {"passed": False, "errors": [{"code": "forbidden_expression"}]}, {})
    assert should_hold("daily-story", {"passed": False, "errors": [{"code": "prompt_injection_trace"}]}, {})
    assert not should_hold("daily-story", {"passed": True, "errors": []}, {"hold_failed_stories": True})


def test_caution_lines_plain_words():
    v = {"passed": False, "errors": [
        {"code": "number_not_in_request", "detail": {"numbers": ["9.99"]}},
        {"code": "number_not_in_request", "detail": {"numbers": ["9.99", "3.1"]}},
        {"code": "cause_without_evidence"}, {"code": "something_new"}]}
    lines = caution_lines(v)
    assert lines[0].endswith("(9.99, 3.1)") and len(lines) == 3
    assert caution_lines({"passed": True, "errors": []}) == []


def test_failed_story_auto_published_with_caution(client, mdb):  # noqa: F811
    _set_license(mdb, "ai_transfer", "allowed")
    _set_license(mdb, "public_web", "allowed")
    client.put("/api/admin/ai/settings", json={"auto_publish": True}, headers=client.admin)
    res = _submit(client, lambda b: b.update(summary="코스피가 9.99% 폭등했습니다."))
    assert res["validation"]["passed"] is False
    sid = res["story_id"]
    assert client.get(f"/api/admin/stories/{sid}", headers=client.admin).json()["status"] == "published"
    pub = client.get(f"/api/public/stories/{sid}").json()
    assert pub["has_caution"] is True
    assert pub["caution"] and "9.99" in pub["caution"][0]


def test_failed_story_draft_publishes_without_reason(client, mdb):  # noqa: F811
    _set_license(mdb, "ai_transfer", "allowed")
    _set_license(mdb, "public_web", "allowed")
    res = _submit(client, lambda b: b.update(summary="코스피가 9.99% 폭등했습니다."))
    sid = res["story_id"]
    assert client.get(f"/api/admin/stories/{sid}", headers=client.admin).json()["status"] == "draft"
    r = client.post(f"/api/admin/stories/{sid}/publish", json={}, headers=client.admin)
    assert r.status_code == 200, r.text


def test_forbidden_expression_still_held(client, mdb):  # noqa: F811
    _set_license(mdb, "ai_transfer", "allowed")
    _set_license(mdb, "public_web", "allowed")
    client.put("/api/admin/ai/settings", json={"auto_publish": True}, headers=client.admin)
    res = _submit(client, lambda b: b.update(summary="지금 매수하세요."))
    sid = res["story_id"]
    d = client.get(f"/api/admin/stories/{sid}", headers=client.admin).json()
    assert d["status"] == "held"
    assert client.post(f"/api/admin/stories/{sid}/publish", json={}, headers=client.admin).status_code == 409


def test_passed_story_has_no_caution(client, mdb):  # noqa: F811
    _set_license(mdb, "ai_transfer", "allowed")
    _set_license(mdb, "public_web", "allowed")
    client.put("/api/admin/ai/settings", json={"auto_publish": True}, headers=client.admin)
    res = _submit(client, lambda b: None)
    pub = client.get(f"/api/public/stories/{res['story_id']}").json()
    assert pub["has_caution"] is False and pub["caution"] == []
