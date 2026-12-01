"""Redaction is an enforced tool step; these tests pin its behaviour."""

import pytest

from tools.redact import MASK, contains_secret, redact, redact_obj

FAKE_SK = "sk-demo-FAKE1234567890abcdefXYZ"
FAKE_GH = "ghp_FAKEFAKEFAKEFAKEFAKE1234"
FAKE_BEARER = "eyFAKEheader.payloadFAKE.sigFAKE"


@pytest.mark.parametrize(
    "raw, secret",
    [
        (f'API_KEY = "{FAKE_SK}"', FAKE_SK),
        ('api_key: "abc123def456"', "abc123def456"),
        ('"password": "hunter2-fake"', "hunter2-fake"),
        ("client_secret='s3cr3t-fake'", "s3cr3t-fake"),
        ("DB_PASSWORD=plaintext-fake", "plaintext-fake"),
        ("export GITHUB_TOKEN=tok-fake-value", "tok-fake-value"),
        (f"Authorization: Bearer {FAKE_BEARER}", FAKE_BEARER),
        (f"curl -H 'Authorization: bearer {FAKE_BEARER}'", FAKE_BEARER),
        (f"leaked {FAKE_SK} in a log line", FAKE_SK),
        (f"token {FAKE_GH}", FAKE_GH),
        ("aws AKIAABCDEFGHIJKLMNOP here", "AKIAABCDEFGHIJKLMNOP"),
    ],
)
def test_secrets_are_masked(raw, secret):
    out = redact(raw)
    assert secret not in out
    assert MASK in out
    assert contains_secret(raw)


@pytest.mark.parametrize(
    "harmless",
    [
        "Set your API key in the .env file before running.",
        "token_count = len(tokens)",
        "password_field = form.get('password')",
        "def check_password(user, candidate):",
        "README.md exists",
        "No tests directory or test files found",
        "API_KEY=",
        "",
        "Bearer tokens are documented in docs/auth.md",
    ],
)
def test_harmless_strings_unchanged(harmless):
    assert redact(harmless) == harmless
    assert not contains_secret(harmless)


def test_redaction_is_idempotent():
    once = redact(f'API_KEY = "{FAKE_SK}" and Authorization: Bearer {FAKE_BEARER}')
    assert redact(once) == once


def test_names_are_kept_for_context():
    assert redact('API_KEY = "abc12345"') == f'API_KEY = "{MASK}"'
    assert redact("DB_PASSWORD=abc12345") == f"DB_PASSWORD={MASK}"


def test_redact_obj_walks_nested_structures():
    data = {"a": [f"x {FAKE_SK}", {"b": "password='pw-fake-1'"}], "n": 3, "ok": "plain"}
    out = redact_obj(data)
    assert FAKE_SK not in str(out) and "pw-fake-1" not in str(out)
    assert out["n"] == 3 and out["ok"] == "plain"
