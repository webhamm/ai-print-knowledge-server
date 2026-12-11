"""Settings, read from the environment, and the guard that keeps document
content on the local network."""
from __future__ import annotations

import ipaddress
import socket
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Names a container uses for the machine it runs on.
_LOCAL_NAMES = {"localhost", "host.containers.internal", "host.docker.internal"}


class RemoteInferenceBlocked(RuntimeError):
    """The inference URL is not on a private address and remote use is not allowed."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", populate_by_name=True)

    data_dir: Path = Field(Path("/data"), validation_alias=AliasChoices("APKS_DATA", "PRINTINBOX_DATA"))
    db_path: Path = Field(Path("/var/lib/ai-print-knowledge-server/index.sqlite"), validation_alias=AliasChoices("APKS_DB", "PRINTINBOX_DB"))
    portal_base_url: str = Field("http://localhost:8630", validation_alias="PORTAL_BASE_URL")
    # Where the printer itself listens (the host's ippeveprinter); shown on the status page.
    ipp_port: int = Field(8631, validation_alias=AliasChoices("APKS_PORT", "PRINTINBOX_PORT"))
    printer_name: str = Field("AI Knowledge", validation_alias=AliasChoices("APKS_NAME", "PRINTINBOX_NAME"))
    # How changes and exports made through MCP are labelled in the portal.
    assistant_name: str = Field("the assistant", validation_alias="ASSISTANT_NAME")

    # No default: where the models run differs on every network. Until it is set,
    # prints are still read and found by keyword, without picture descriptions
    # or search by meaning.
    vlm_base_url: str = Field("", validation_alias="VLM_BASE_URL")
    vlm_model: str = Field("qwen/qwen3.8-27b", validation_alias="VLM_MODEL")
    vlm_api_key: str = Field("", validation_alias="VLM_API_KEY")
    embed_base_url: str = Field("", validation_alias="EMBED_BASE_URL")
    embed_model: str = Field("text-embedding-nomic-embed-text-v1.5", validation_alias="EMBED_MODEL")
    embed_dim: int = Field(768, validation_alias="EMBED_DIM")
    allow_remote_inference: bool = Field(False, validation_alias="ALLOW_REMOTE_INFERENCE")

    ocr_langs: str = Field("eng", validation_alias="OCR_LANGS")
    max_job_bytes: int = Field(500 * 2**20, validation_alias="MAX_JOB_BYTES")
    max_pages: int = Field(1000, validation_alias="MAX_PAGES")

    portal_password: str = Field("", validation_alias="PORTAL_PASSWORD")
    portal_admin_password: str = Field("", validation_alias="PORTAL_ADMIN_PASSWORD")

    @field_validator("portal_base_url", "vlm_base_url", "embed_base_url")
    @classmethod
    def _no_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @property
    def effective_embed_base_url(self) -> str:
        return self.embed_base_url or self.vlm_base_url


def get_settings() -> Settings:
    return Settings()


def _is_private(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    return ip.is_private or ip.is_loopback or ip.is_link_local


def assert_private_url(url: str, settings: Settings) -> None:
    """Raise unless `url` points at this machine or the local network.

    Printed documents are sent to this URL (page images, text), so the
    default is to refuse anything that could leave the LAN.
    """
    if not url:
        raise RemoteInferenceBlocked("no model endpoint is set: set VLM_BASE_URL in .env "
                                     "(and EMBED_BASE_URL, if the embedding model is served elsewhere)")
    if settings.allow_remote_inference:
        return
    host = urlsplit(url).hostname
    if not host:
        raise RemoteInferenceBlocked(f"not a usable inference URL: {url!r}")
    if host in _LOCAL_NAMES:
        return
    try:
        if _is_private(host):
            return
        raise RemoteInferenceBlocked(_message(url))
    except ValueError:
        pass  # a name, not an address: resolve it
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError as exc:
        raise RemoteInferenceBlocked(f"{_message(url)} (could not resolve {host}: {exc})") from exc
    if not addresses or not all(_is_private(a) for a in addresses):
        raise RemoteInferenceBlocked(_message(url))


def _message(url: str) -> str:
    return (
        f"{url} is not a private or loopback address. Printed documents are only sent "
        "to the local network; set ALLOW_REMOTE_INFERENCE=1 to allow this endpoint."
    )
