# tests/test_names.py: walks the repo tree (no git in the container)
import re
from pathlib import Path

OLD = re.compile(r"printinbox|print-inbox|print_inbox|print inbox|PrintInbox", re.I)
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "docs"}
SKIP_FILES = {"uv.lock", "tests/test_names.py"}
# Kept on purpose: setting fallbacks, the stored format tag, and tests of both.
ALLOWED = {"src/ai_print_knowledge_server/config.py", "src/ai_print_knowledge_server/parse.py",
           "frontend/install-macos.sh", "frontend/run-ipp.sh", "frontend/uninstall-macos.sh",
           "frontend/start-stack.sh", "tests/test_compose.py", "tests/test_config.py", "tests/frontend/test_install.py", "tests/test_parse.py", "README.md"}

ROOT = Path(__file__).resolve().parents[1]


def _candidate_files():
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        rel = path.relative_to(ROOT).as_posix()
        if path.name in SKIP_FILES or rel in SKIP_FILES or rel in ALLOWED:
            continue
        yield path, rel


def test_the_old_name_is_gone_except_where_kept_on_purpose():
    offenders = []
    for path, rel in _candidate_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if OLD.search(text):
            offenders.append(rel)
    assert offenders == [], "old name still present in: " + ", ".join(sorted(offenders))
