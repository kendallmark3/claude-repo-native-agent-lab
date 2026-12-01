"""Deterministic secret redaction for report strings and snippets.

Redaction is an enforced code step: every string that reaches evidence.json,
report.md, or the console passes through :func:`redact` (or :func:`redact_obj`).
It is never left to an agent skill or prompt.

Rules (applied in order, all idempotent):

1. ``Authorization: Bearer <token>`` / ``Bearer <token>`` -> ``Bearer [REDACTED]``
2. Well-known token shapes (``sk-...``, ``ghp_...``, ``AKIA...``, ``xox?-...``)
3. Quoted assignments whose name looks sensitive:
   ``API_KEY = "abc123"`` / ``"password": "abc"`` -> value masked
4. Env-file style unquoted assignments with a sensitive name:
   ``DB_PASSWORD=abc123`` -> ``DB_PASSWORD=[REDACTED]``

Ordinary prose ("set your API key in .env"), unquoted code expressions
(``token_count = len(x)``), and empty values are left unchanged.
"""

from __future__ import annotations

import re
from typing import Any

MASK = "[REDACTED]"

# Names that indicate a credential. Matched case-insensitively as part of an identifier.
_SENSITIVE_NAME = (
    r"[A-Za-z0-9_.-]*"
    r"(?:api[_-]?key|apikey|secret|token|passwd|password|pwd|access[_-]?key|private[_-]?key|auth[_-]?key|credential)"
    r"[A-Za-z0-9_.-]*"
)

_BEARER = re.compile(r"(?i)\b(bearer)\s+(?!\[REDACTED\])[A-Za-z0-9\-._~+/]{8,}=*")

_TOKEN_SHAPES = [
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{16,}"),  # OpenAI / Anthropic style
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),  # GitHub tokens
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),  # AWS access key id
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),  # Slack tokens
]

# NAME = "value"  |  "NAME": 'value'  |  NAME: "value"
_QUOTED_ASSIGN = re.compile(
    r"(?i)(?P<name>[\"']?" + _SENSITIVE_NAME + r"[\"']?\s*(?:=|:)\s*)"
    r"(?P<q>[\"'])(?P<value>[^\"'\n]{1,})(?P=q)"
)

# Env-file style: optional `export`, NAME=value with no spaces around '='.
_ENV_ASSIGN = re.compile(
    r"(?im)^(?P<name>\s*(?:export\s+)?" + _SENSITIVE_NAME + r"=)(?P<value>[^\s\"'#][^\s#]*)"
)


def _mask_quoted(m: re.Match[str]) -> str:
    if m.group("value") == MASK:
        return m.group(0)
    return f"{m.group('name')}{m.group('q')}{MASK}{m.group('q')}"


def _mask_env(m: re.Match[str]) -> str:
    if m.group("value") == MASK:
        return m.group(0)
    return f"{m.group('name')}{MASK}"


def redact(text: str) -> str:
    """Return ``text`` with probable secrets masked. Pure and idempotent."""
    if not text:
        return text
    out = _BEARER.sub(lambda m: f"{m.group(1)} {MASK}", text)
    for pattern in _TOKEN_SHAPES:
        out = pattern.sub(MASK, out)
    out = _QUOTED_ASSIGN.sub(_mask_quoted, out)
    out = _ENV_ASSIGN.sub(_mask_env, out)
    return out


def contains_secret(text: str) -> bool:
    """True when :func:`redact` would change ``text``."""
    return redact(text) != text


def redact_obj(obj: Any) -> Any:
    """Recursively redact every string inside dicts/lists/tuples."""
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: redact_obj(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [redact_obj(v) for v in obj]
    return obj
