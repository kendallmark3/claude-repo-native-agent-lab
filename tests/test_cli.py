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


# --- Delta 1: a real .env can't be reached through a search -------------------------


def _repo_with_env(tmp_path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "main.py").write_text("print('hi')\n")
    (tmp_path / "app" / ".env").write_text("API_KEY=real-value\n")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "notes.md").write_text("API_KEY goes in .env\n")
    (tmp_path / "samples").mkdir()
    (tmp_path / "samples" / ".env.example").write_text("API_KEY=placeholder\n")
    return tmp_path


def test_grep_cannot_search_a_folder_holding_a_real_env(tmp_path):
    root = _repo_with_env(tmp_path)
    ok, reason = guard.evaluate("Grep", {"pattern": "API_KEY"}, root)
    assert not ok and ".env" in reason and "app/.env" in reason
    assert not guard.evaluate("Grep", {"pattern": "API_KEY", "path": "app"}, root)[0]
    assert not guard.evaluate("Grep", {"pattern": "API_KEY", "path": str(root / "app")}, root)[0]
    assert not guard.evaluate("Grep", {"pattern": "API_KEY", "path": "app/.env"}, root)[0]
    # A glob that could still match the .env file is no protection.
    assert not guard.evaluate("Grep", {"pattern": "API_KEY", "glob": "*"}, root)[0]
    assert not guard.evaluate("Grep", {"pattern": "API_KEY", "glob": ".env*"}, root)[0]


def test_grep_still_works_where_no_real_env_can_be_read(tmp_path):
    root = _repo_with_env(tmp_path)
    assert guard.evaluate("Grep", {"pattern": "API_KEY", "path": "docs"}, root)[0]
    assert guard.evaluate("Grep", {"pattern": "API_KEY", "path": "samples"}, root)[0]  # .env.example only
    assert guard.evaluate("Grep", {"pattern": "API_KEY", "glob": "*.py"}, root)[0]
    assert guard.evaluate("Grep", {"pattern": "API_KEY", "type": "py"}, root)[0]
    assert not guard.evaluate("Grep", {"pattern": "API_KEY", "type": "some-unknown-type"}, root)[0]
    # Listing file names is fine: Glob never returns contents.
    assert guard.evaluate("Glob", {"pattern": "**/*"}, root)[0]


def test_only_the_git_folder_is_skipped(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / ".env").write_text("x\n")  # the search tool never looks inside .git
    assert guard.evaluate("Grep", {"pattern": "x"}, tmp_path)[0]
    (tmp_path / "node_modules" / "pkg").mkdir(parents=True)
    (tmp_path / "node_modules" / "pkg" / ".env").write_text("x\n")  # no loophole for dependency folders
    assert not guard.evaluate("Grep", {"pattern": "x"}, tmp_path)[0]
