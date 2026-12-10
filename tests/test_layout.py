import pytest

from ai_print_knowledge_server import layout
from ai_print_knowledge_server.config import Settings

JOB = "20261205T153326Z-9f2c41aa"


def settings(tmp_path):
    return Settings(data_dir=tmp_path / "data", db_path=tmp_path / "db" / "index.sqlite")


def test_job_dir_from_id(tmp_path):
    s = settings(tmp_path)
    assert layout.job_dir(s, JOB) == s.data_dir / "jobs" / "2026" / "12" / JOB


def test_job_dir_rejects_non_ids(tmp_path):
    with pytest.raises(ValueError):
        layout.job_dir(settings(tmp_path), "../../etc")


def test_top_level_dirs(tmp_path):
    s = settings(tmp_path)
    assert layout.inbox_dir(s) == s.data_dir / "inbox"
    assert layout.exports_dir(s) == s.data_dir / "exports"
    assert layout.failed_dir(s) == s.data_dir / "failed"
    assert layout.logs_dir(s) == s.data_dir / "logs"


def test_asset_id_roundtrip():
    asset = layout.asset_id(JOB, "figure", 3)
    assert asset.endswith("-f0003")
    assert layout.parse_asset_id(asset) == (JOB, "figure", 3)


@pytest.mark.parametrize("kind", ["page", "thumb", "figure", "table", "original", "pdf"])
def test_every_kind_roundtrips(kind):
    assert layout.parse_asset_id(layout.asset_id(JOB, kind, 12)) == (JOB, kind, 12)


@pytest.mark.parametrize("bad", ["../etc/passwd", "", JOB, JOB + "-x0001", JOB + "-f1", "f0001"])
def test_bad_asset_id_raises(bad):
    with pytest.raises(ValueError):
        layout.parse_asset_id(bad)


def test_unknown_kind_raises():
    with pytest.raises(ValueError):
        layout.asset_id(JOB, "movie", 1)
