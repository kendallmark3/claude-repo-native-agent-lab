"""Deterministic tool-use policy for the Claude agent run.

``agent.py`` registers :func:`evaluate` as a PreToolUse hook, so every tool call
Claude attempts is checked here in plain Python before it runs. A prompt or a
skill can ask for good behaviour; this module enforces it:

* Read / Glob / Grep: only paths inside the repository; never a real ``.env`` file.
* Bash: only ``python agent.py scan --target <path-inside-repo>`` or
  ``python agent.py test`` (``python3`` or the current interpreter path also accepted).
  No pipes, redirects, ``;``, ``&&`` or other shell syntax can match.
* Skill: only the project skills ``implementation`` and ``validation``.
* Anything else (Write, Edit, WebFetch, WebSearch, Agent, MCP tools, ...): denied.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

ALLOWED_SKILLS = frozenset({"implementation", "validation"})
READ_ONLY_TOOLS = frozenset({"Read", "Glob", "Grep"})


def _python_alternatives() -> str:
    names = {"python", "python3", sys.executable}
    return "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))


_BASH = re.compile(
    r"^(?:" + _python_alternatives() + r") agent\.py "
    r"(?:scan --target (?P<target>[A-Za-z0-9_./-]+)|test)$"
)


def _inside(repo_root: Path, raw: str) -> bool:
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = repo_root / candidate
    try:
        candidate.resolve().relative_to(repo_root.resolve())
        return True
    except ValueError:
        return False


def _is_real_env_file(raw: str) -> bool:
    name = Path(raw).name
    if name.endswith((".example", ".sample", ".template")):
        return False
    return name == ".env" or name.startswith(".env.")


def evaluate(tool_name: str, tool_input: dict[str, Any], repo_root: Path) -> tuple[bool, str]:
    """Return (allowed, reason). Pure function: no I/O beyond path resolution."""
    if tool_name in READ_ONLY_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("path")
        if path is None:
            return True, f"{tool_name} defaults to the repository working directory"
        if not _inside(repo_root, str(path)):
            return False, f"{tool_name} outside the repository is not allowed"
        if _is_real_env_file(str(path)):
            return False, "Reading .env files is not allowed (may hold real secrets)"
        return True, f"{tool_name} inside repository"

    if tool_name == "Bash":
        command = str(tool_input.get("command", "")).strip()
        match = _BASH.match(command)
        if not match:
            return False, (
                "Only `python agent.py scan --target <path>` and `python agent.py test` "
                "may run in this demo"
            )
        target = match.group("target")
        if target and not _inside(repo_root, target):
            return False, "Scan target must be inside the repository"
        return True, "Approved deterministic command"

    if tool_name == "Skill":
        skill = str(tool_input.get("skill") or tool_input.get("command") or tool_input.get("name") or "")
        skill = skill.lstrip("/").split(":")[-1].strip()
        if skill in ALLOWED_SKILLS:
            return True, f"Project skill '{skill}'"
        return False, f"Skill '{skill}' is not enabled for this demo"

    return False, f"Tool '{tool_name}' is not permitted in the read-only demo"
