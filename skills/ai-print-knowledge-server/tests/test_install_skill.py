"""scripts/install-skill.sh: copies the skill for one harness, prints the config to add, edits nothing."""
import os
import subprocess
import zipfile
from pathlib import Path

import pytest

from helpers import CASES, INSTALL, K, SKILL, run_install

CONFIGS = {".hermes/config.yaml": "model: local\n", ".claude.json": "{}\n",
           ".codex/config.toml": "model = \"x\"\n", ".openclaw/openclaw.json": "{}\n"}
ALL = [*CASES, "claude-desktop"]


@pytest.mark.parametrize("harness", CASES)
def test_install_copies_the_skill_and_prints_the_config(tmp_path, harness):
    needs, path, snippet = CASES[harness]
    (tmp_path / needs).mkdir()
    done = run_install(tmp_path, harness)
    assert done.returncode == 0, done.stderr
    installed = tmp_path / path
    assert installed.read_bytes() == SKILL.read_bytes()
    assert installed.is_file() and not installed.is_symlink()
    assert [p.name for p in installed.parent.iterdir()] == ["SKILL.md"]
    assert snippet in done.stdout


@pytest.mark.parametrize("harness", CASES)
def test_install_never_edits_harness_config(tmp_path, harness):
    (tmp_path / ".claude").mkdir()
    for rel, text in CONFIGS.items():
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    assert run_install(tmp_path, harness).returncode == 0
    for rel, text in CONFIGS.items():
        assert (tmp_path / rel).read_text() == text, rel


@pytest.mark.parametrize("harness", CASES)
def test_install_twice_is_the_same_as_once(tmp_path, harness):
    needs, path, _ = CASES[harness]
    (tmp_path / needs).mkdir()
    assert run_install(tmp_path, harness).returncode == 0
    target = tmp_path / path
    target.write_text("an older copy")
    assert run_install(tmp_path, harness).returncode == 0
    assert target.read_bytes() == SKILL.read_bytes()


@pytest.mark.parametrize("harness", CASES)
def test_install_without_the_harness_changes_nothing(tmp_path, harness):
    needs = CASES[harness][0]
    done = run_install(tmp_path, harness)
    assert done.returncode == 1
    assert needs in done.stderr
    assert list(tmp_path.iterdir()) == []


def test_claude_desktop_writes_a_zip_and_prints_the_bridge(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    done = run_install(tmp_path, "claude-desktop", cwd=out)
    assert done.returncode == 0, done.stderr
    with zipfile.ZipFile(out / f"{K}-skill.zip") as z:
        assert z.namelist() == [f"{K}/SKILL.md"]
        assert z.read(f"{K}/SKILL.md") == SKILL.read_bytes()
    assert '"args": ["-y", "mcp-remote", "http://127.0.0.1:8632/mcp"]' in done.stdout
    assert "Settings" in done.stdout and "Skills" in done.stdout


def test_custom_mcp_url_reaches_every_snippet(tmp_path):
    url = "http://127.0.0.1:18632/mcp"
    for harness in ALL:
        home = tmp_path / harness
        home.mkdir()
        for needs, _, _ in CASES.values():
            (home / needs).mkdir()
        done = run_install(home, harness, url=url)
        assert done.returncode == 0, done.stderr
        assert url in done.stdout, harness
        assert "127.0.0.1:8632" not in done.stdout, harness


def test_unknown_or_missing_harness_shows_usage(tmp_path):
    for harness in (None, "cursor"):
        done = run_install(tmp_path, harness)
        assert done.returncode == 2
        for name in ALL:
            assert name in done.stderr
        assert list(tmp_path.iterdir()) == []


def test_help_prints_the_header(tmp_path):
    assert INSTALL.exists()
    done = run_install(tmp_path, "-h")
    assert done.returncode == 0
    assert "APKS_MCP_URL" in done.stdout and "claude-desktop" in done.stdout


def test_claude_desktop_without_zip_says_so_and_creates_nothing(tmp_path):
    home, out, tools = tmp_path / "home", tmp_path / "out", tmp_path / "tools"
    for d in (home, out, tools):
        d.mkdir()
    for name in ("sh", "cp", "mkdir", "mktemp", "rm", "mv", "dirname", "cat", "sed"):
        real = next(p for d in os.environ["PATH"].split(":") if (p := Path(d) / name).exists())
        (tools / name).symlink_to(real)
    done = subprocess.run(["sh", str(INSTALL), "claude-desktop"], cwd=out, capture_output=True,
                          text=True, env={"HOME": str(home), "PATH": str(tools)})
    assert done.returncode == 1
    assert "zip" in done.stderr
    assert list(out.iterdir()) == []
