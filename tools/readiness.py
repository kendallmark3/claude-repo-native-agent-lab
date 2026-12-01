"""Deterministic repository readiness scanner (standard library only).

Treats every scanned file as untrusted input:
  * Python sources are syntax-compiled with ``compile()`` and never executed or imported.
  * The walk stays under the selected target, skips VCS/venv/cache/output dirs,
    never follows symlinked directories, and ignores symlinked files that
    resolve outside the target.
  * File count and per-file size are bounded.
  * Every string written to evidence or the report passes through ``tools.redact``.

Output is deterministic: no timestamps, sorted file order, stable check order.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from tools.redact import redact, redact_obj

SCHEMA_VERSION = "1.0"
SCANNER_VERSION = "1.0.0"

IGNORED_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "env", ".env.d", "__pycache__",
    ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", "node_modules",
    "output", "build", "dist", ".idea", ".vscode",
}
MAX_FILES = 5000
MAX_FILE_BYTES = 1_000_000

README_NAMES = ("README.md", "README.rst", "README.txt", "README")
MANIFEST_NAMES = ("pyproject.toml", "requirements.txt")
EXAMPLE_SUFFIXES = (".example", ".sample", ".template")
TEXT_SUFFIXES = {
    ".py", ".txt", ".md", ".toml", ".cfg", ".ini", ".json", ".yaml", ".yml",
    ".sh", ".env", ".js", ".ts", ".rst",
}

STATUSES = ("pass", "warn", "fail")


class ScanError(Exception):
    """Raised when a scan cannot run (bad target). Message is safe to print."""


@dataclass
class Check:
    id: str
    status: str
    detail: str
    recommendation: str = "None"
    files: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        assert self.status in STATUSES, self.status
        return {
            "id": self.id,
            "status": self.status,
            "detail": self.detail,
            "recommendation": self.recommendation,
            "files": sorted(self.files),
        }


# --------------------------------------------------------------------------- walk


def _is_env_file(name: str) -> bool:
    if name.endswith(EXAMPLE_SUFFIXES):
        return False
    return name == ".env" or name.startswith(".env.")


def collect_files(target: Path) -> tuple[list[str], bool]:
    """Return (sorted relative POSIX paths of regular files, truncated?)."""
    root = target.resolve()
    found: list[str] = []
    truncated = False
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in IGNORED_DIRS
            and not d.endswith(".egg-info")
            and not (Path(dirpath) / d).is_symlink()
        )
        for name in sorted(filenames):
            full = Path(dirpath) / name
            if full.is_symlink():
                try:
                    full.resolve().relative_to(root)
                except (ValueError, OSError):
                    continue  # symlink escapes target: ignore
            if not full.is_file():
                continue
            found.append(full.relative_to(root).as_posix())
            if len(found) >= MAX_FILES:
                truncated = True
                return sorted(found), truncated
    return sorted(found), truncated


def _read_bytes(root: Path, rel: str) -> bytes | None:
    path = root / rel
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return path.read_bytes()
    except OSError:
        return None


# --------------------------------------------------------------------------- checks


def check_readme(files: list[str]) -> Check:
    present = [n for n in README_NAMES if n in files]
    if present:
        return Check("readme_present", "pass", f"{present[0]} exists", files=present[:1])
    return Check(
        "readme_present", "fail", "No README at the target root",
        "Add a README.md describing purpose, setup and how to run tests.",
    )


def check_tests(files: list[str]) -> Check:
    test_files = [
        f for f in files
        if Path(f).name.startswith("test_") and f.endswith(".py")
        or f.endswith("_test.py")
    ]
    has_dir = any(f.split("/", 1)[0] in ("tests", "test") for f in files if "/" in f)
    if test_files:
        return Check("tests_present", "pass", f"{len(test_files)} test file(s) found", files=test_files)
    if has_dir:
        return Check(
            "tests_present", "warn", "A tests directory exists but contains no test_*.py files",
            "Add at least one pytest file (tests/test_*.py) covering core behaviour.",
        )
    return Check(
        "tests_present", "warn", "No tests directory or test files found",
        "Create tests/ with at least one pytest test for the main module.",
    )


def check_python_compiles(root: Path, files: list[str]) -> Check:
    py_files = [f for f in files if f.endswith(".py")]
    if not py_files:
        return Check(
            "python_compiles", "warn", "No Python source files found",
            "Confirm the target is a Python project or point --target at its source root.",
        )
    errors: list[str] = []
    bad: list[str] = []
    skipped: list[str] = []
    for rel in py_files:
        data = _read_bytes(root, rel)
        if data is None:
            skipped.append(rel)
            continue
        try:
            # compile() parses and byte-compiles only; nothing is executed or imported.
            compile(data, rel, "exec", dont_inherit=True)
        except SyntaxError as exc:
            bad.append(rel)
            line = (exc.text or "").strip().replace("`", "'")
            snippet = f" `{line}`" if line else ""
            errors.append(f"{rel}:{exc.lineno}: {exc.msg}{snippet}")
        except ValueError as exc:  # e.g. null bytes
            bad.append(rel)
            errors.append(f"{rel}: {exc}")
    if bad:
        return Check(
            "python_compiles", "fail",
            f"{len(bad)} of {len(py_files)} Python file(s) failed to compile: " + "; ".join(errors),
            "Fix the syntax error(s) listed; re-run the scan to confirm.",
            files=bad,
        )
    detail = f"All {len(py_files) - len(skipped)} Python file(s) compile"
    if skipped:
        detail += f" ({len(skipped)} skipped: larger than {MAX_FILE_BYTES} bytes)"
    return Check("python_compiles", "pass", detail, files=py_files)


def check_env_file(root: Path, files: list[str]) -> Check:
    env_files = [f for f in files if _is_env_file(Path(f).name)]
    if not env_files:
        return Check("no_env_file", "pass", "No .env secrets file committed (example files are allowed)")
    names: list[str] = []
    for rel in env_files:
        data = _read_bytes(root, rel) or b""
        for raw in data.decode("utf-8", "replace").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                names.append(line.split("=", 1)[0].replace("export ", "").strip())
    var_note = f"; variable names: {', '.join(sorted(set(names)))}" if names else ""
    return Check(
        "no_env_file", "fail",
        f"Found env file(s) that may hold real secrets: {', '.join(env_files)}{var_note} (values never read into reports)",
        "Delete or git-ignore the .env file, rotate any real credentials it held, and keep only .env.example.",
        files=env_files,
    )


def check_manifest(files: list[str]) -> Check:
    present = [n for n in MANIFEST_NAMES if n in files]
    if present:
        return Check("dependency_manifest", "pass", f"Dependency manifest found: {', '.join(present)}", files=present)
    return Check(
        "dependency_manifest", "warn", "No pyproject.toml or requirements.txt at the target root",
        "Declare dependencies in pyproject.toml (preferred) or requirements.txt.",
    )


def check_hardcoded_secrets(root: Path, files: list[str]) -> Check:
    """Flag probable credentials in source/text files. Snippets are redacted."""
    hits: list[str] = []
    hit_files: list[str] = []
    for rel in files:
        name = Path(rel).name
        if name.endswith(EXAMPLE_SUFFIXES) or _is_env_file(name):
            continue  # example files hold placeholders; env files are handled by no_env_file
        if Path(rel).suffix not in TEXT_SUFFIXES:
            continue
        data = _read_bytes(root, rel)
        if data is None:
            continue
        for lineno, line in enumerate(data.decode("utf-8", "replace").splitlines(), start=1):
            masked = redact(line)
            if masked != line:
                hits.append(f"{rel}:{lineno}: `{masked.strip().replace('`', chr(39))}`")
                if rel not in hit_files:
                    hit_files.append(rel)
    if not hits:
        return Check("hardcoded_secrets", "pass", "No probable hardcoded credentials found")
    shown = hits[:10]
    more = f" (+{len(hits) - 10} more)" if len(hits) > 10 else ""
    return Check(
        "hardcoded_secrets", "warn",
        f"{len(hits)} probable credential assignment(s), values redacted: " + "; ".join(shown) + more,
        "Move credentials to environment variables or a secret manager; read them with os.environ at runtime.",
        files=hit_files,
    )


# --------------------------------------------------------------------------- evidence + report


def run_checks(target: Path) -> tuple[list[Check], bool]:
    root = target.resolve()
    files, truncated = collect_files(root)
    checks = [
        check_readme(files),
        check_tests(files),
        check_python_compiles(root, files),
        check_env_file(root, files),
        check_manifest(files),
        check_hardcoded_secrets(root, files),
    ]
    return checks, truncated


def build_evidence(target: Path, display_target: str) -> dict[str, Any]:
    if not target.exists():
        raise ScanError(f"Target does not exist: {display_target}")
    if not target.is_dir():
        raise ScanError(f"Target is not a directory: {display_target}")
    checks, truncated = run_checks(target)
    summary = {s: sum(1 for c in checks if c.status == s) for s in STATUSES}
    evidence: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "target": display_target,
        "scanner": {"name": "tools.readiness", "version": SCANNER_VERSION, "ai_involved": False},
        "checks": [c.as_dict() for c in checks],
        "summary": summary,
        "file_limit_reached": truncated,
        "redaction_applied": True,
    }
    return redact_obj(evidence)


def evidence_json(evidence: dict[str, Any]) -> str:
    return json.dumps(evidence, indent=2, ensure_ascii=False) + "\n"


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def render_report(evidence: dict[str, Any], evidence_path: str = "output/evidence.json") -> str:
    digest = hashlib.sha256(evidence_json(evidence).encode("utf-8")).hexdigest()
    s = evidence["summary"]
    lines = [
        "# Repository Readiness Report",
        "",
        f"**Target:** `{evidence['target']}`  ",
        f"**Summary:** {s['pass']} pass · {s['warn']} warn · {s['fail']} fail  ",
        "**Produced by:** deterministic scanner `tools/readiness.py` (no AI). "
        "Any Claude interpretation lives separately in `output/agent-summary.md`.",
        "",
        "## Checks",
        "",
        "| Check | Status | Detail | Recommendation |",
        "| --- | --- | --- | --- |",
    ]
    badge = {"pass": "PASS", "warn": "WARN", "fail": "FAIL"}
    for c in evidence["checks"]:
        lines.append(
            f"| `{c['id']}` | {badge[c['status']]} | {_cell(c['detail'])} | {_cell(c['recommendation'])} |"
        )
    lines += ["", "## Recommended next actions", ""]
    actions = [c for c in evidence["checks"] if c["status"] == "fail"] + [
        c for c in evidence["checks"] if c["status"] == "warn"
    ]
    if actions:
        for i, c in enumerate(actions, 1):
            lines.append(f"{i}. **{c['status'].upper()} `{c['id']}`** — {c['recommendation']}")
    else:
        lines.append("No action needed: every check passed.")
    lines += [
        "",
        "## Evidence source",
        "",
        f"- File: `{evidence_path}` (schema {evidence['schema_version']})",
        f"- SHA-256 of evidence: `{digest}`",
        f"- Redaction applied: {str(evidence['redaction_applied']).lower()}",
        "- Re-run: `python agent.py scan --target " + evidence["target"] + "`",
        "",
    ]
    return redact("\n".join(lines))


def write_outputs(
    evidence: dict[str, Any], output_dir: Path, evidence_display: str = "output/evidence.json"
) -> tuple[Path, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    ev_path = output_dir / "evidence.json"
    md_path = output_dir / "report.md"
    ev_path.write_text(evidence_json(evidence), encoding="utf-8")
    md_path.write_text(render_report(evidence, evidence_display), encoding="utf-8")
    return ev_path, md_path
