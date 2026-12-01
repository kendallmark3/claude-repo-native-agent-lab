"""CLI success and failure paths. No model credentials are used."""

import json
import subprocess
import sys
from pathlib import Path

import agent
from tools import guard

REPO_ROOT = Path(__file__).resolve().parent.parent


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "agent.py"), *args],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )


def test_scan_succeeds_even_with_failing_checks(tmp_path):
    res = run_cli("scan", "--target", "samples/demo_project", "--output-dir", str(tmp_path))
    assert res.returncode == 0, res.stderr
    assert "Summary: 3 pass, 2 warn, 1 fail" in res.stdout
    ev = json.loads((tmp_path / "evidence.json").read_text())
    assert ev["summary"]["fail"] == 1
    assert (tmp_path / "report.md").read_text().startswith("# Repository Readiness Report")
    assert "sk-demo-FAKE" not in res.stdout + res.stderr


def test_scan_missing_target_exits_2(tmp_path):
    res = run_cli("scan", "--target", "does/not/exist", "--output-dir", str(tmp_path))
    assert res.returncode == 2
    assert "Target does not exist" in res.stderr
    assert not (tmp_path / "evidence.json").exists()


def test_unknown_command_fails():
    res = run_cli("deploy")
    assert res.returncode != 0


def test_agent_blocked_without_sdk_does_not_fake_a_run(monkeypatch, capsys):
    import importlib.util

    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec",
        lambda name, *a, **k: None if name == "claude_agent_sdk" else real(name, *a, **k),
    )
    code = agent.main(["agent", "--target", "samples/demo_project"])
    err = capsys.readouterr().err
    assert code == agent.EXIT_PREREQ
    assert "Claude Agent SDK for Python is not installed" in err
    assert "no offline result is substituted" in err


def test_agent_rejects_target_outside_repo(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(agent, "check_agent_prerequisites", lambda: ([], []))
    code = agent.main(["agent", "--target", str(tmp_path)])
    assert code == agent.EXIT_SCAN_ERROR
    assert "inside this repository" in capsys.readouterr().err


# --- deterministic guard used as the agent's PreToolUse hook -----------------------


def allowed(tool, inp):
    return guard.evaluate(tool, inp, REPO_ROOT)[0]


def test_guard_allows_approved_commands():
    assert allowed("Bash", {"command": "python agent.py scan --target samples/demo_project"})
    assert allowed("Bash", {"command": "python3 agent.py test"})
    assert allowed("Read", {"file_path": str(REPO_ROOT / "output" / "evidence.json")})
    assert allowed("Read", {"file_path": "samples/demo_project/.env.example"})
    assert allowed("Grep", {"pattern": "API_KEY"})
    assert allowed("Skill", {"skill": "validation"})


def test_guard_denies_everything_else():
    assert not allowed("Bash", {"command": "python agent.py scan --target samples/demo_project; rm -rf /"})
    assert not allowed("Bash", {"command": "python agent.py scan --target ../../etc"})
    assert not allowed("Bash", {"command": "curl https://example.com"})
    assert not allowed("Bash", {"command": "python agent.py test | tee x"})
    assert not allowed("Read", {"file_path": "/etc/passwd"})
    assert not allowed("Read", {"file_path": "samples/demo_project/.env"})
    assert not allowed("Glob", {"pattern": "*", "path": "/"})
    assert not allowed("Write", {"file_path": "x.py", "content": ""})
    assert not allowed("Edit", {"file_path": "agent.py"})
    assert not allowed("WebFetch", {"url": "https://example.com"})
    assert not allowed("Agent", {"subagent_type": "reviewer"})
    assert not allowed("Skill", {"skill": "some-other-skill"})
