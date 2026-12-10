"""The README and the harness guide stay true to the installer."""
from helpers import CASES, K, REPO, run_install

HARNESSES = ["hermes", "claude-code", "codex", "openclaw", "claude-desktop"]


def test_every_harness_has_its_install_command_in_the_guide():
    guide = (REPO / "docs" / "harnesses.md").read_text()
    for h in HARNESSES:
        assert f"scripts/install-skill.sh {h}" in guide, h


def test_guide_snippets_match_the_installer(tmp_path):
    guide = (REPO / "docs" / "harnesses.md").read_text()
    for harness, (needs, _installed, snippet) in CASES.items():
        home = tmp_path / harness
        (home / needs).mkdir(parents=True)
        out = run_install(home, harness)
        assert out.returncode == 0, out.stderr
        assert snippet in out.stdout, harness
        assert snippet in guide, harness
    desktop = tmp_path / "desktop"
    desktop.mkdir()
    out = run_install(desktop, "claude-desktop")
    assert out.returncode == 0, out.stderr
    line = f'"{K}": {{"command": "npx", "args": ["-y", "mcp-remote", "http://127.0.0.1:8632/mcp"]}}'
    assert line in out.stdout and line in guide


def test_guide_warns_about_remote_harnesses():
    guide = " ".join((REPO / "docs" / "harnesses.md").read_text().split())
    assert "ssh -N -R 127.0.0.1:18632:127.0.0.1:8632" in guide
    assert "APKS_MCP_URL=http://127.0.0.1:18632/mcp" in guide
    assert "every print" in guide and "PORTAL_BASE_URL" in guide and "never the Mac's hostname" in guide


def test_readme_links_the_guide():
    assert "docs/harnesses.md" in (REPO / "README.md").read_text()
