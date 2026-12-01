"""Scanner behaviour, evidence schema, determinism and untrusted-input safety."""

import json
import os
from pathlib import Path

import pytest

from tools.readiness import (
    ScanError,
    build_evidence,
    collect_files,
    evidence_json,
    render_report,
    write_outputs,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SAMPLE = REPO_ROOT / "samples" / "demo_project"
FAKE_KEY = "sk-demo-FAKE0000000000000000notreal"


def statuses(evidence):
    return {c["id"]: c["status"] for c in evidence["checks"]}


def make_project(tmp_path, files):
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return tmp_path


def test_sample_has_expected_mix_of_results():
    ev = build_evidence(SAMPLE, "samples/demo_project")
    assert statuses(ev) == {
        "readme_present": "pass",
        "tests_present": "warn",
        "python_compiles": "fail",
        "no_env_file": "pass",
        "dependency_manifest": "pass",
        "hardcoded_secrets": "warn",
    }
    assert ev["summary"] == {"pass": 3, "warn": 2, "fail": 1}


def test_evidence_schema_shape():
    ev = build_evidence(SAMPLE, "samples/demo_project")
    assert ev["schema_version"] == "1.0"
    assert ev["target"] == "samples/demo_project"
    assert ev["redaction_applied"] is True
    assert set(ev["summary"]) == {"pass", "warn", "fail"}
    assert sum(ev["summary"].values()) == len(ev["checks"])
    for c in ev["checks"]:
        assert {"id", "status", "detail", "recommendation", "files"} <= set(c)
        assert c["status"] in ("pass", "warn", "fail")
        if c["status"] == "pass":
            assert c["recommendation"] == "None"
        else:
            assert c["recommendation"] != "None"
    json.loads(evidence_json(ev))  # parseable


def test_fake_secret_never_reaches_outputs(tmp_path):
    ev = build_evidence(SAMPLE, "samples/demo_project")
    ev_path, md_path = write_outputs(ev, tmp_path)
    for path in (ev_path, md_path):
        text = path.read_text()
        assert FAKE_KEY not in text
    assert "[REDACTED]" in ev_path.read_text()
    assert "[REDACTED]" in md_path.read_text()


def test_scan_is_deterministic(tmp_path):
    a = evidence_json(build_evidence(SAMPLE, "samples/demo_project"))
    b = evidence_json(build_evidence(SAMPLE, "samples/demo_project"))
    assert a == b
    assert render_report(json.loads(a)) == render_report(json.loads(b))


def test_report_lists_every_check_and_actions():
    ev = build_evidence(SAMPLE, "samples/demo_project")
    md = render_report(ev)
    assert md.startswith("# Repository Readiness Report")
    for c in ev["checks"]:
        assert f"`{c['id']}`" in md
    assert "## Recommended next actions" in md
    assert "## Evidence source" in md
    assert "FAIL `python_compiles`" in md


def test_healthy_project_all_pass(tmp_path):
    root = make_project(tmp_path, {
        "README.md": "# ok\n",
        "pyproject.toml": "[project]\nname='x'\n",
        "src/x.py": "import os\nKEY = os.environ.get('KEY', '')\n",
        "tests/test_x.py": "def test_ok():\n    assert True\n",
    })
    ev = build_evidence(root, "tmp")
    assert ev["summary"] == {"pass": 6, "warn": 0, "fail": 0}


def test_missing_readme_and_manifest(tmp_path):
    root = make_project(tmp_path, {"main.py": "print('hi')\n"})
    s = statuses(build_evidence(root, "tmp"))
    assert s["readme_present"] == "fail"
    assert s["dependency_manifest"] == "warn"


def test_env_file_fails_without_leaking_values(tmp_path):
    root = make_project(tmp_path, {
        "README.md": "x", ".env": "SECRET_TOKEN=realish-fake-value-123\nOTHER=1\n",
    })
    ev = build_evidence(root, "tmp")
    check = next(c for c in ev["checks"] if c["id"] == "no_env_file")
    assert check["status"] == "fail"
    assert "SECRET_TOKEN" in check["detail"]
    assert "realish-fake-value-123" not in evidence_json(ev)


def test_python_is_compiled_not_executed(tmp_path):
    sentinel = tmp_path / "EXECUTED"
    root = make_project(tmp_path / "proj", {
        "README.md": "x",
        "boom.py": f"open({str(sentinel)!r}, 'w').write('ran')\nraise SystemExit(1)\n",
    })
    ev = build_evidence(root, "proj")
    assert statuses(ev)["python_compiles"] == "pass"
    assert not sentinel.exists()


def test_ignored_dirs_are_skipped(tmp_path):
    root = make_project(tmp_path, {
        "README.md": "x",
        ".venv/lib/bad.py": "def (:\n",
        "node_modules/a/bad.py": "def (:\n",
        "output/bad.py": "def (:\n",
        "__pycache__/bad.py": "def (:\n",
        ".git/config": "x",
        "ok.py": "x = 1\n",
    })
    files, truncated = collect_files(root)
    assert files == ["README.md", "ok.py"]
    assert not truncated


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="symlinks unsupported")
def test_symlinks_outside_target_are_ignored(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.py").write_text("def (:\n")
    root = tmp_path / "proj"
    root.mkdir()
    (root / "README.md").write_text("x")
    try:
        os.symlink(outside / "secret.py", root / "link.py")
        os.symlink(outside, root / "linkdir")
    except OSError:
        pytest.skip("cannot create symlinks here")
    files, _ = collect_files(root)
    assert files == ["README.md"]


def test_bad_target_raises(tmp_path):
    with pytest.raises(ScanError):
        build_evidence(tmp_path / "nope", "nope")
    f = tmp_path / "file.txt"
    f.write_text("x")
    with pytest.raises(ScanError):
        build_evidence(f, "file.txt")
