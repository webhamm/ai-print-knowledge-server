"""scripts/test.sh and the CI workflow must not touch the image the live stack runs."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LIVE = "ai-print-knowledge-server:local"
TEST = "ai-print-knowledge-server:test"


def test_test_sh_uses_its_own_image_tag():
    text = (ROOT / "scripts" / "test.sh").read_text()
    assert TEST in text and LIVE not in text


def test_the_workflow_uses_the_same_tag_as_test_sh():
    text = (ROOT / ".github" / "workflows" / "test.yml").read_text()
    assert TEST in text and LIVE not in text
    assert f"-t {TEST} -f Containerfile" in text
    assert f"-w /app {TEST}\n" in text


def test_every_workflow_job_has_a_timeout():
    text = (ROOT / ".github" / "workflows" / "test.yml").read_text()
    assert text.count("timeout-minutes:") == text.count("runs-on:") == 2
