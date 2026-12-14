from app.ai.validate import DISCLAIMER, FORBIDDEN, with_disclaimer


def test_buy_phrase_not_forbidden():
    assert "사야 한다" not in FORBIDDEN
    assert "사야 합니다" in FORBIDDEN


def test_disclaimer_appended_once():
    s = with_disclaimer("지금은 사야 한다는 심리가 강했다.")
    assert s.endswith(DISCLAIMER)
    assert with_disclaimer(s) == s


def test_disclaimer_from_other_fields():
    assert with_disclaimer("본문", others='{"interpretations": ["사야 한다는 쏠림"]}').endswith(DISCLAIMER)


def test_no_disclaimer_without_phrase():
    assert with_disclaimer("평범한 본문") == "평범한 본문"
