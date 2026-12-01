"""Deterministic tool-use policy for the Claude agent run.

``agent.py`` registers :func:`evaluate` as a PreToolUse hook, so every tool call
Claude attempts is checked here in plain Python before it runs. A prompt or a
skill can ask for good behaviour; this module enforces it:

* Read / Glob / Grep: only paths inside the repository; never a real ``.env`` file.
  Grep returns file contents, so it is also denied when a real ``.env`` sits under the
  searched path and its ``glob``/``type`` filter could still match it (Delta 1).
* Bash: only ``python agent.py scan --target <path-inside-repo>`` or
  ``python agent.py test`` (``python3`` or the current interpreter path also accepted).
  No pipes, redirects, ``;``, ``&&`` or other shell syntax can match.
* Skill: only the project skills ``implementation`` and ``validation``.
* Anything else (Write, Edit, WebFetch, WebSearch, Agent, MCP tools, ...): denied.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
from pathlib import Path
from typing import Any

ALLOWED_SKILLS = frozenset({"implementation", "validation"})
# Grep `type` values known to be plain extension lists that can't match a .env file.
SAFE_GREP_TYPES = frozenset({
    "py", "js", "ts", "jsx", "tsx", "md", "json", "yaml", "toml", "html", "css",
    "sh", "txt", "java", "go", "rust", "c", "cpp", "rb", "sql", "xml",
})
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


def _real_env_files(root: Path) -> list[Path]:
    """Real .env files at or under ``root`` (a file or a folder). ``.git`` is skipped: the search
    tool never looks inside it. Everything else, dependency folders included, is checked."""
    if root.is_file():
        return [root] if _is_real_env_file(str(root)) else []
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        found += [Path(dirpath) / f for f in filenames if _is_real_env_file(f)]
    return sorted(found)


def _grep_could_match(env_file: Path, tool_input: dict[str, Any]) -> bool:
    """False only when the Grep filter clearly excludes the file. Unknown filters count as a match."""
    glob = tool_input.get("glob")
    if glob:
        patterns = [p.strip() for p in re.split(r"[,{}]", str(glob)) if p.strip()]
        return any(fnmatch.fnmatch(env_file.name, p) or fnmatch.fnmatch(str(env_file), p) for p in patterns)
    file_type = tool_input.get("type")
    if file_type:
        return str(file_type) not in SAFE_GREP_TYPES  # unknown types count as a possible match
    return True


def evaluate(tool_name: str, tool_input: dict[str, Any], repo_root: Path) -> tuple[bool, str]:
    """Return (allowed, reason). No side effects; reads only path metadata (and, for Grep,
    lists folders to find real .env files)."""
    if tool_name in READ_ONLY_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("path")
        if path is not None and not _inside(repo_root, str(path)):
            return False, f"{tool_name} outside the repository is not allowed"
        if path is not None and _is_real_env_file(str(path)):
            return False, "Reading .env files is not allowed (may hold real secrets)"
        if tool_name == "Grep":
            root = Path(str(path)) if path is not None else repo_root
            if not root.is_absolute():
                root = repo_root / root
            exposed = [f for f in _real_env_files(root) if _grep_could_match(f, tool_input)]
            if exposed:
                shown = ", ".join(str(f.relative_to(repo_root)) for f in exposed[:3])
                return False, (f"Grep here could return the contents of a real .env file ({shown}); "
                               "search a narrower path, or filter with glob or type")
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
