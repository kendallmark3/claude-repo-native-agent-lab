#!/usr/bin/env python3
"""Claude Repo-Native Agent Lab — command-line entry point.

Commands
  scan   Deterministic, offline readiness scan. No Claude call. Writes output/evidence.json
         and output/report.md.
  test   Run the local pytest suite. No credentials needed.
  agent  Launch a real Claude Agent SDK session in this repository. Claude uses the project
         skills to run the scan, validate the evidence and propose prioritized fixes.
         Read-only: tool calls are filtered by tools/guard.py (a deterministic PreToolUse hook).

Exit codes: 0 success · 2 bad target/scan error · 3 missing prerequisite · 4 agent session failed.
An offline scan is never substituted for an agent run.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))

from tools import guard  # noqa: E402
from tools.readiness import ScanError, build_evidence, write_outputs  # noqa: E402
from tools.redact import redact, redact_obj  # noqa: E402

DEFAULT_TARGET = "samples/demo_project"
DEFAULT_OUTPUT = REPO_ROOT / "output"
EXIT_OK, EXIT_SCAN_ERROR, EXIT_PREREQ, EXIT_AGENT_FAILED = 0, 2, 3, 4


def _say(msg: str = "", *, err: bool = False) -> None:
    """Every console line passes through redaction."""
    print(redact(msg), file=sys.stderr if err else sys.stdout)


def _display(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix() or "."
    except ValueError:
        return path.resolve().as_posix()


def _resolve_target(raw: str) -> Path:
    p = Path(raw)
    if p.is_absolute():
        return p
    if (Path.cwd() / p).exists():
        return (Path.cwd() / p).resolve()
    return (REPO_ROOT / p).resolve()


# ----------------------------------------------------------------------------- scan


def cmd_scan(args: argparse.Namespace) -> int:
    target = _resolve_target(args.target)
    output_dir = Path(args.output_dir).resolve() if args.output_dir else DEFAULT_OUTPUT
    try:
        evidence = build_evidence(target, _display(target))
    except ScanError as exc:
        _say(f"scan error: {exc}", err=True)
        return EXIT_SCAN_ERROR
    ev_path, md_path = write_outputs(evidence, output_dir, _display(output_dir / "evidence.json"))
    s = evidence["summary"]
    _say(f"Readiness scan (deterministic, no AI): {evidence['target']}")
    for c in evidence["checks"]:
        _say(f"  [{c['status'].upper():4}] {c['id']}")
    _say(f"Summary: {s['pass']} pass, {s['warn']} warn, {s['fail']} fail")
    _say(f"Evidence: {_display(ev_path)}")
    _say(f"Report:   {_display(md_path)}")
    return EXIT_OK  # a completed scan exits 0 even when checks fail


# ----------------------------------------------------------------------------- test


def cmd_test(args: argparse.Namespace) -> int:
    if importlib.util.find_spec("pytest") is None:
        _say("pytest is not installed. Fix: python -m pip install -e '.[dev]'", err=True)
        return EXIT_PREREQ
    cmd = [sys.executable, "-m", "pytest", "-q", "tests"] + list(args.pytest_args or [])
    return subprocess.call(cmd, cwd=REPO_ROOT)


# ----------------------------------------------------------------------------- agent


def check_agent_prerequisites() -> tuple[list[str], list[str]]:
    """Return (blocking problems, informational notes). Never prints secret values."""
    problems: list[str] = []
    notes: list[str] = []
    if sys.version_info < (3, 11):
        problems.append(f"Python 3.11+ required (found {sys.version.split()[0]}).")
    if importlib.util.find_spec("claude_agent_sdk") is None:
        problems.append(
            "Claude Agent SDK for Python is not installed. Fix: python -m pip install -e '.[dev]' "
            "(installs claude-agent-sdk)."
        )
        return problems, notes
    import claude_agent_sdk

    sdk_dir = Path(claude_agent_sdk.__file__).parent
    bundled = any((sdk_dir / "_bundled").glob("claude*")) if (sdk_dir / "_bundled").exists() else False
    system_cli = shutil.which("claude")
    if bundled:
        notes.append("Claude Code runtime: bundled with claude-agent-sdk")
    elif system_cli:
        notes.append(f"Claude Code runtime: {system_cli}")
    else:
        problems.append(
            "No Claude Code runtime found. Fix: npm install -g @anthropic-ai/claude-code "
            "(or reinstall claude-agent-sdk, which bundles it)."
        )
    sources = [
        name for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN",
                          "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")
        if os.environ.get(name)
    ]
    if (Path.home() / ".claude" / ".credentials.json").exists():
        sources.append("~/.claude/.credentials.json (claude login)")
    if os.environ.get("ANTHROPIC_BASE_URL"):
        sources.append("ANTHROPIC_BASE_URL (managed gateway)")
    if sources:
        notes.append("Credential source detected: " + ", ".join(sources) + " (values not read)")
    else:
        notes.append(
            "No credential env var or credentials file detected; a `claude login` stored in the OS "
            "keychain may still work. If the session fails to authenticate, run `claude login` or "
            "export ANTHROPIC_API_KEY in your shell (never paste it into chat or commit it)."
        )
    return problems, notes


AGENT_PROMPT = """\
You are the single primary agent for the Repository Readiness Report demo in this repository.
Scan target: {target}

Do exactly this, in order:
1. Invoke the `implementation` skill and follow it. It runs the deterministic scan with
   `{py} agent.py scan --target {target}` and has you read output/evidence.json and output/report.md.
2. Invoke the `validation` skill and follow it to verify the evidence and the report agree,
   and that no secrets appear unmasked.
3. Reply with these sections, concise:
   ## Assessment — 2-3 sentences, grounded in evidence.json.
   ## Prioritized fixes — numbered; each cites the check id and file(s) from the evidence.
   ## Validation — PASS or FAIL for the validation skill, with the reason.
   ## Evidence used — files and commands you relied on.
Mark clearly which statements are deterministic scan facts and which are your interpretation.
This run is read-only: do not try to edit files, use the network, or start subagents.
"""


async def _run_agent_session(target_display: str, args: argparse.Namespace) -> dict[str, Any]:
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeAgentOptions,
        ClaudeSDKClient,
        HookMatcher,
        ResultMessage,
        SystemMessage,
        TextBlock,
        ToolUseBlock,
    )

    trace: dict[str, Any] = {
        "target": target_display,
        "init": {},
        "tool_calls": [],
        "denied": [],
        "skills_invoked": [],
        "text": [],
        "result": None,
    }

    async def pre_tool_use(input_data: dict[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
        name = input_data.get("tool_name", "")
        tool_input = input_data.get("tool_input", {}) or {}
        allowed, reason = guard.evaluate(name, tool_input, REPO_ROOT)
        if not allowed:
            trace["denied"].append({"tool": name, "input": redact_obj(tool_input), "reason": reason})
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow" if allowed else "deny",
                "permissionDecisionReason": reason,
            }
        }

    py = "python" if shutil.which("python") else "python3"
    options = ClaudeAgentOptions(
        cwd=str(REPO_ROOT),
        system_prompt={"type": "preset", "preset": "claude_code"},
        setting_sources=["project"],  # loads CLAUDE.md, .claude/settings.json, .claude/skills
        skills=sorted(guard.ALLOWED_SKILLS),
        tools=["Read", "Glob", "Grep", "Bash", "Skill"],
        disallowed_tools=["Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Agent", "Task"],
        permission_mode="default",
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool_use])]},
        max_turns=args.max_turns,
        max_budget_usd=args.max_budget_usd,
        model=args.model,
    )

    async with ClaudeSDKClient(options=options) as client:
        await client.query(AGENT_PROMPT.format(target=target_display, py=py))
        async for msg in client.receive_response():
            if isinstance(msg, SystemMessage) and msg.subtype == "init":
                data = msg.data or {}
                trace["init"] = {
                    "model": data.get("model"),
                    "cwd": data.get("cwd"),
                    "tools": data.get("tools"),
                    "skills": data.get("skills"),
                    "permission_mode": data.get("permissionMode"),
                    "claude_code_version": data.get("claude_code_version"),
                    "api_key_source": data.get("apiKeySource"),
                }
            elif isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, ToolUseBlock):
                        entry = {"tool": block.name, "input": redact_obj(block.input)}
                        trace["tool_calls"].append(entry)
                        if block.name == "Skill":
                            trace["skills_invoked"].append(
                                block.input.get("skill") or block.input.get("command") or str(block.input)
                            )
                        _say(f"  → {block.name} {json.dumps(entry['input'])[:140]}")
                    elif isinstance(block, TextBlock) and block.text.strip():
                        trace["text"].append(block.text)
            elif isinstance(msg, ResultMessage):
                trace["result"] = {
                    "subtype": msg.subtype,
                    "is_error": msg.is_error,
                    "num_turns": msg.num_turns,
                    "duration_ms": msg.duration_ms,
                    "total_cost_usd": msg.total_cost_usd,
                    "session_id": msg.session_id,
                    "final_text": msg.result,
                }
    return trace


def _auth_hint(text: str) -> str | None:
    lowered = text.lower()
    if any(k in lowered for k in ("invalid api key", "401", "authentication", "not logged in", "/login", "oauth")):
        return ("The Claude runtime started but could not authenticate (apiKeySource is in "
                "output/agent-run.json). On your machine run `claude login`, or export ANTHROPIC_API_KEY "
                "in your shell (never paste it into chat or commit it), then retry `python agent.py agent`.")
    return None


def cmd_agent(args: argparse.Namespace) -> int:
    problems, notes = check_agent_prerequisites()
    for n in notes:
        _say(f"prereq: {n}")
    if problems:
        _say("Agent mode blocked — no Claude session was started and no offline result is substituted.", err=True)
        for p in problems:
            _say(f"  missing: {p}", err=True)
        _say("Offline alternative (deterministic, not an AI agent): python agent.py scan --target "
             + args.target, err=True)
        return EXIT_PREREQ

    target = _resolve_target(args.target)
    if not target.is_dir():
        _say(f"scan error: target is not a directory: {args.target}", err=True)
        return EXIT_SCAN_ERROR
    if not guard._inside(REPO_ROOT, str(target)):
        _say("Agent mode only scans targets inside this repository (read-only demo boundary).", err=True)
        return EXIT_SCAN_ERROR
    target_display = _display(target)

    _say(f"Starting Claude Agent SDK session (max_turns={args.max_turns}, "
         f"max_budget_usd={args.max_budget_usd}) on {target_display}")
    started = time.time()
    try:
        trace = asyncio.run(_run_agent_session(target_display, args))
    except Exception as exc:  # SDK raises CLINotFoundError, ProcessError, CLIConnectionError, ...
        detail = redact(f"{type(exc).__name__}: {exc}")
        _say("Agent session failed — no offline result is substituted.", err=True)
        _say(f"  error: {detail[:600]}", err=True)
        _say(f"  fix: {_auth_hint(detail) or 'Check `claude --version`, your login, and network access to the model API.'}",
             err=True)
        return EXIT_AGENT_FAILED

    result = trace.get("result") or {}
    evidence_path = DEFAULT_OUTPUT / "evidence.json"
    fresh = evidence_path.exists() and evidence_path.stat().st_mtime >= started
    trace["verification"] = {
        "evidence_regenerated_during_session": fresh,
        "scan_commands_run": [c["input"].get("command") for c in trace["tool_calls"] if c["tool"] == "Bash"],
    }

    DEFAULT_OUTPUT.mkdir(exist_ok=True)
    (DEFAULT_OUTPUT / "agent-run.json").write_text(
        json.dumps(redact_obj(trace), indent=2) + "\n", encoding="utf-8")
    final_text = redact(result.get("final_text") or (trace["text"][-1] if trace["text"] else ""))
    failed = not result or bool(result.get("is_error"))
    summary_md = "\n".join([
        "# Claude Agent Assessment (AI interpretation)",
        "",
        f"Target: `{target_display}` · model: `{trace['init'].get('model')}` · "
        f"turns: {result.get('num_turns')} · cost: ${result.get('total_cost_usd') or 0:.4f}",
        f"Skills invoked: {', '.join(map(str, trace['skills_invoked'])) or 'none'} · "
        f"evidence regenerated in session: {fresh}",
        "",
        "> Deterministic facts come from `output/evidence.json`. Everything below is Claude's interpretation.",
        "",
        final_text,
        "",
    ])
    summary_path = DEFAULT_OUTPUT / "agent-summary.md"
    if failed:
        summary_path.unlink(missing_ok=True)  # never leave an assessment for a run that failed
    else:
        summary_path.write_text(summary_md, encoding="utf-8")

    _say("")
    _say(f"Skills discovered: {trace['init'].get('skills')}")
    _say(f"Skills invoked:    {trace['skills_invoked']}")
    _say(f"Tool calls: {len(trace['tool_calls'])} · denied by guard: {len(trace['denied'])}")
    _say(f"Evidence regenerated during session: {fresh}")
    _say(f"Result: {result.get('subtype')} (is_error={result.get('is_error')}) · turns {result.get('num_turns')} · "
         f"cost ${result.get('total_cost_usd') or 0:.4f}")

    if failed:
        _say("Wrote output/agent-run.json (session trace). No assessment was written.")
        hint = _auth_hint(final_text) or "See output/agent-run.json for the session trace."
        _say(f"Agent session failed: {final_text[:300] or result.get('subtype')}", err=True)
        _say(f"  fix: {hint}", err=True)
        _say("  No offline result is substituted for the agent run.", err=True)
        return EXIT_AGENT_FAILED
    _say("Wrote output/agent-summary.md and output/agent-run.json")
    _say("")
    _say(final_text)
    return EXIT_OK


# ----------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent.py", description="Claude Repo-Native Agent Lab")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="deterministic offline readiness scan (no AI)")
    scan.add_argument("--target", default=DEFAULT_TARGET)
    scan.add_argument("--output-dir", default=None, help="defaults to ./output")
    scan.set_defaults(func=cmd_scan)

    test = sub.add_parser("test", help="run the local pytest suite")
    test.add_argument("pytest_args", nargs="*")
    test.set_defaults(func=cmd_test)

    agent = sub.add_parser("agent", help="real Claude Agent SDK session (needs Claude credentials)")
    agent.add_argument("--target", default=DEFAULT_TARGET)
    agent.add_argument("--max-turns", type=int, default=20)
    agent.add_argument("--max-budget-usd", type=float, default=1.00)
    agent.add_argument("--model", default=None, help="model alias or id; defaults to the runtime default")
    agent.set_defaults(func=cmd_agent)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
