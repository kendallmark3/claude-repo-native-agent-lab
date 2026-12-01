# Current Feature — INTENT-001: Repository Readiness Report (working local demo)
<!-- Condensed from the full INTENT-001 brief: intent/INTENT-001-original.md (kept verbatim). Append deltas below using templates/delta-template.md; do not rewrite this intent. -->

## Outcome (Intent)
Show, with a real and testable repo, how **one primary Claude agent** uses repo-local Markdown
guidance (`CLAUDE.md`), discoverable **skills**, optional **subagent definitions**, and
**deterministic Python tools** to produce a Repository Readiness Report for a local directory.
Claude runs locally (Claude Code / Claude Agent SDK); the repo holds only code, config and instructions.

## Inputs / Context
- Scan target: a directory inside this repo (default `samples/demo_project`).
- `CLAUDE.md`, `.claude/settings.json`, `.claude/skills/*`, `.claude/agents/*`.
- Claude credentials on the local machine — needed **only** for `python agent.py agent`.

## Outputs
- `output/evidence.json` — schema 1.0: target, checks (id, status pass|warn|fail, detail,
  recommendation, files), summary counts, `redaction_applied: true`. Deterministic, no timestamps.
- `output/report.md` — title, target, summary, table of all checks, next actions, evidence source.
- Agent mode only: `output/agent-summary.md` (Claude's interpretation, labelled as such) and
  `output/agent-run.json` (skills discovered/invoked, tool calls, guard denials, turns, cost).

## Success Criteria
1. `python agent.py test` exits 0; tests cover success and failure paths, need no credentials.
2. `python agent.py scan --target samples/demo_project` exits 0 and produces parseable outputs with
   at least one pass and one warn/fail check.
3. Fake secrets in the sample never appear unmasked in evidence, report or console.
4. Re-scanning unchanged input yields byte-identical evidence.
5. Skills are discoverable by Claude Code; invocation is shown in `agent-run.json`, never just claimed.
6. `python agent.py agent` runs a real Claude session when prerequisites exist, or names the exact
   missing prerequisite and how to fix it. An offline scan is never presented as an agent run.

## Constraints / Boundaries
- Python 3.11+, standard library first; Claude Agent SDK only for agent mode.
- No AWS, GitHub Actions (yet), web app, database or microservice.
- Scanned files are untrusted: Python is syntax-compiled only, never executed or imported.
- Redaction and file/tool boundaries are enforced in Python (`tools/redact.py`, `tools/guard.py`),
  not by a skill or prompt.
- Agent is read-only, bounded (max turns, max budget), working directory = repo root,
  writes only via the scan to `output/`. Subagents inactive by default.

## Stop Conditions
Stop and report instead of guessing when credentials, external privileges, destructive changes,
or unsupported SDK behaviour would be needed.

## Evidence
Commands run with exit codes, the generated `output/` files, and `output/agent-run.json` for the live run.

---

# Intent Delta 1: close the search path to a real .env, and say plainly what the guard is

## Observation
- An outside architecture review asked three questions: are the skills really invoked, is the agent bounded in code, and does the reviewer stay optional? Checking the repo answered most of them. The bounds are in `agent.py` (tool list, disallowed tools, `max_turns`, `cwd`) and in `tools/guard.py` (PreToolUse). The agent's activity is recorded separately in `output/agent-run.json`, and `evidence.json` stays pure scan output.
- One real gap: the guard blocked *reading* a `.env` file but not *searching* one. A Grep over the repo could return lines from a real `.env`.
- Two wording gaps:
  - Nothing said the guard is not an operating-system sandbox.
  - "The reviewer runs when explicitly requested" is true only in interactive Claude Code. Agent mode blocks it.
- Still open, and not changed by this delta: a live agent session has never completed. The one attempt stopped at authentication, so skill invocation hasn't been observed yet.

## Keep
- One agent, two skills, optional subagent definitions, the deterministic scanner, and the evidence split (`evidence.json` vs `agent-run.json`).

## Change
- `tools/guard.py`: Grep is denied when a real `.env` file at or under the searched path could match its `glob`/`type` filter. `.git` is the only folder skipped. Unknown `type` values count as a possible match.
- README: states that the guard controls tools, not the operating system, and that agent mode blocks subagents even when asked.

## Evidence
- New tests in `tests/test_cli.py` cover: a search denied when a real `.env` is reachable (no path, a folder path, an absolute path, the file itself, `glob: "*"`, `glob: ".env*"`); a search allowed in folders with no real `.env`, with `glob: "*.py"`, `type: "py"`, and in `.env.example`-only folders; `.git` skipped and dependency folders not skipped.
- `python agent.py test`: all tests pass. `python agent.py scan --target samples/demo_project` still exits 0.
