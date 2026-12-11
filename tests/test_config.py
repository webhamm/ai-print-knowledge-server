import pytest
from pathlib import Path

from ai_print_knowledge_server.config import RemoteInferenceBlocked, Settings, assert_private_url, get_settings


def test_defaults_match_the_spec(monkeypatch):
    for name in ("APKS_DATA", "APKS_DB", "VLM_BASE_URL", "VLM_MODEL", "EMBED_BASE_URL",
                 "EMBED_MODEL", "ALLOW_REMOTE_INFERENCE", "PORTAL_PASSWORD", "PORTAL_ADMIN_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    s = Settings()
    assert str(s.data_dir) == "/data"
    assert str(s.db_path) == "/var/lib/ai-print-knowledge-server/index.sqlite"
    assert s.vlm_base_url == "", "where the models run differs on every network"
    assert s.vlm_model == "qwen/qwen3.8-27b"
    assert s.embed_model == "text-embedding-nomic-embed-text-v1.5"
    assert s.embed_dim == 768
    assert s.allow_remote_inference is False
    assert s.ocr_langs == "eng"
    assert s.max_job_bytes == 500 * 2**20
    assert s.max_pages == 1000
    assert s.portal_password == "" and s.portal_admin_password == ""


def test_embed_url_defaults_to_vision_url():
    s = Settings(vlm_base_url="http://10.0.0.9:1234/v1")
    assert s.effective_embed_base_url == "http://10.0.0.9:1234/v1"
    assert Settings(embed_base_url="http://10.0.0.7/v1").effective_embed_base_url == "http://10.0.0.7/v1"


def test_environment_names(monkeypatch, tmp_path):
    monkeypatch.setenv("APKS_DATA", str(tmp_path))
    monkeypatch.setenv("VLM_MODEL", "some/vision-model")
    monkeypatch.setenv("ALLOW_REMOTE_INFERENCE", "1")
    monkeypatch.setenv("PORTAL_BASE_URL", "http://mac.local:8630/")
    s = get_settings()
    assert s.data_dir == tmp_path
    assert s.vlm_model == "some/vision-model"
    assert s.allow_remote_inference is True
    assert s.portal_base_url == "http://mac.local:8630"  # no trailing slash, URLs are joined with "/"


@pytest.mark.parametrize(
    "url",
    [
        "http://192.168.1.71:11434/v1",
        "http://10.0.0.2/v1",
        "http://172.16.5.5:8000/v1",
        "http://127.0.0.1:1234/v1",
        "http://localhost:11434/v1",
        "http://host.containers.internal:11434/v1",
        "http://[::1]:11434/v1",
    ],
)
def test_private_urls_allowed(url):
    assert_private_url(url, Settings())


@pytest.mark.parametrize("url", ["https://api.example.com/v1", "http://8.8.8.8/v1", "not a url", ""])
def test_public_url_blocked(url):
    with pytest.raises(RemoteInferenceBlocked):
        assert_private_url(url, Settings())


def test_public_url_allowed_with_flag():
    assert_private_url("https://api.example.com/v1", Settings(allow_remote_inference=True))


def test_old_setting_names_still_work(monkeypatch):
    monkeypatch.delenv("APKS_DATA", raising=False)
    monkeypatch.setenv("PRINTINBOX_DATA", "/old")
    assert Settings().data_dir == Path("/old")
    monkeypatch.setenv("APKS_DATA", "/new")
    assert Settings().data_dir == Path("/new")


def test_new_defaults(monkeypatch):
    for key in ("APKS_NAME", "PRINTINBOX_NAME"):
        monkeypatch.delenv(key, raising=False)
    assert Settings().printer_name == "AI Knowledge"


def test_assistant_name(monkeypatch):
    monkeypatch.delenv("ASSISTANT_NAME", raising=False)
    assert Settings().assistant_name == "the assistant"
    monkeypatch.setenv("ASSISTANT_NAME", "Hermes")
    assert Settings().assistant_name == "Hermes"


def test_no_model_address_says_what_to_set(monkeypatch):
    monkeypatch.delenv("VLM_BASE_URL", raising=False)
    s = Settings()
    with pytest.raises(RemoteInferenceBlocked, match="VLM_BASE_URL"):
        assert_private_url(s.effective_embed_base_url, s)


def test_no_model_address_is_reported_even_when_remote_models_are_allowed():
    with pytest.raises(RemoteInferenceBlocked, match="VLM_BASE_URL"):
        assert_private_url("", Settings(allow_remote_inference=True))
