"""서버 마스킹과 수집기 마스킹 규칙이 어긋나지 않는지 검사한다 (1209-SV02 결정 4)."""

from __future__ import annotations

import pytest

from agentcenter.redaction import redact_secrets

collector = pytest.importorskip("connector.collector_common")

CORPUS = [
    "plain text 한글 그대로",
    "api key sk-abcdef1234567890ABCD here",
    "password=hunter2hunter2 and token: abcdef123456",
    "Authorization: Bearer abcdefghijklmnop1234",
    "postgres://user:pa55word@db.example.com:5432/app",
    "ghp_abcdefghijklmnopqrstuvwxyz0123456789 AKIAABCDEFGHIJKLMNOP",
    "eyJhbGciOiJIUzI1.eyJzdWIiOiIxMjM0.SflKxwRJSMeKKF2QT4fw",
    "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END PRIVATE KEY-----",
    "input_tokens=5 token_count: 12 줄바꿈\n유지",
    "",
]


@pytest.mark.parametrize("text", CORPUS)
def test_server_matches_collector_redaction(text):
    assert redact_secrets(text) == collector._redact_secrets(text)


def test_preserves_whitespace_unlike_clip():
    assert redact_secrets("a\n\n  b") == "a\n\n  b"
