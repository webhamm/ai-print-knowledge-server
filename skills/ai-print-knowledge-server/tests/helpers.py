"""Shared by the skill tests: the harness table and a way to run the installer in a sandbox home."""
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
SKILL = REPO / "skills" / "ai-print-knowledge-server" / "SKILL.md"
INSTALL = REPO / "scripts" / "install-skill.sh"
K = "ai-print-knowledge-server"
CASES = {  # harness: (dir that must exist, installed path, expected snippet)
    "hermes": (".hermes", f".hermes/skills/productivity/{K}/SKILL.md",
               f"mcp_servers:\n  {K}:\n    url: http://127.0.0.1:8632/mcp\n    enabled: true\n"),
    "claude-code": (".claude", f".claude/skills/{K}/SKILL.md",
                    f"claude mcp add --transport http --scope user {K} http://127.0.0.1:8632/mcp"),
    "codex": (".codex", f".agents/skills/{K}/SKILL.md",
              f'[mcp_servers.{K}]\nurl = "http://127.0.0.1:8632/mcp"\n'),
    "openclaw": (".openclaw", f".openclaw/skills/{K}/SKILL.md",
                 f"openclaw mcp add {K} --url http://127.0.0.1:8632/mcp --transport streamable-http"),
}


def run_install(home: Path, harness: str | None, cwd: Path | None = None,
                url: str | None = None) -> subprocess.CompletedProcess:
    """Run the installer with a minimal environment so the real home is never touched."""
    env = {"HOME": str(home), "PATH": os.environ["PATH"]}
    if url:
        env["APKS_MCP_URL"] = url
    args = ["sh", str(INSTALL)] + ([harness] if harness else [])
    return subprocess.run(args, env=env, cwd=cwd or home, capture_output=True, text=True)
