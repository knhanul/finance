import logging

import pytest

from app.core.security import (
    SecretRedactingFilter,
    hash_password,
    issue_token,
    mask_mapping,
    mask_text,
    mask_value,
    verify_password,
    verify_token,
)
from app.providers.base import TokenBucket, backoff_delay

pytestmark = pytest.mark.mock


def test_mask_text_query_and_known_secret():
    s = "GET https://x/api?crtfc_key=ABCDEF123456&serviceKey=zzz&corp_code=001 ECOSKEY1234567890"
    out = mask_text(s, ["ECOSKEY1234567890"])
    assert "ABCDEF123456" not in out and "zzz" not in out and "ECOSKEY1234567890" not in out
    assert "corp_code=001" in out


def test_mask_mapping_and_value():
    assert mask_mapping({"appkey": "secret", "a": [{"appsecret": "x"}], "b": 1}) == {
        "appkey": "***", "a": [{"appsecret": "***"}], "b": 1}
    assert mask_value("abcdefghijkl") == "abcd********"
    assert mask_value("abc") == "***"


def test_log_filter_redacts(caplog):
    logger = logging.getLogger("t")
    logger.addFilter(SecretRedactingFilter(["SUPERSECRETVALUE"]))
    with caplog.at_level(logging.INFO):
        logger.info("token=%s", "SUPERSECRETVALUE")
    assert "SUPERSECRETVALUE" not in caplog.text


def test_password_and_token_roundtrip():
    h = hash_password("correct horse battery")
    assert verify_password("correct horse battery", h)
    assert not verify_password("wrong", h)
    t = issue_token("admin", "k" * 32, 60)
    assert verify_token(t, "k" * 32) == "admin"
    assert verify_token(t, "other-key" * 4) is None
    assert verify_token(issue_token("admin", "k" * 32, -1), "k" * 32) is None
    assert verify_token("garbage", "k" * 32) is None


def test_token_bucket_waits():
    clock = [0.0]
    slept = []

    def sleep(s):
        slept.append(s)
        clock[0] += s

    b = TokenBucket(2, burst=2, clock=lambda: clock[0], sleep=sleep)
    b.acquire()
    b.acquire()
    assert slept == []
    b.acquire()
    assert pytest.approx(sum(slept), rel=1e-3) == 0.5


def test_backoff_bounds():
    for attempt in range(1, 8):
        d = backoff_delay(attempt, 1.0, 10.0)
        assert 0 <= d <= 10.0
