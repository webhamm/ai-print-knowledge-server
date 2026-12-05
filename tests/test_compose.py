"""The deployment files are a contract: ports, mounts and limits come from spec section 5."""
import plistlib
import re
from pathlib import Path

import yaml

from printinbox.config import Settings

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
# Read by the host scripts (run-ipp.sh), not by the Python settings.
HOST_ONLY = {"PRINTINBOX_FORMATS", "PRINTINBOX_MDNS", "TZ"}


def _compose() -> dict:
    return yaml.safe_load((ROOT / "compose.yaml").read_text())


def _env_example_keys() -> set[str]:
    keys = set()
    for line in (ROOT / ".env.example").read_text().splitlines():
        match = re.match(r"^#?\s?([A-Z][A-Z0-9_]+)=", line)
        if match:
            keys.add(match.group(1))
    return keys


def test_compose_contract():
    services = _compose()["services"]
    api, worker = services["api"], services["worker"]
    assert sorted(api["ports"]) == ["0.0.0.0:8630:8630", "127.0.0.1:8632:8632"]
    assert "ports" not in worker
    for service in (api, worker):
        assert "printinbox-db:/var/lib/printinbox" in service["volumes"]
        assert service["environment"]["PRINTINBOX_DB"] == "/var/lib/printinbox/index.sqlite"
        assert not service["environment"]["PRINTINBOX_DB"].startswith("/data")
        assert any(v.endswith(":/data") for v in service["volumes"])
    ipp = services["ipp"]
    assert ipp["profiles"] == ["linux-host"]
    assert ipp["network_mode"] == "host"
    assert "ports" not in ipp
    assert any("/run/avahi-daemon/socket" in v for v in ipp["volumes"])
    assert any("/run/dbus/system_bus_socket" in v for v in ipp["volumes"])


def test_data_folder_name_is_not_shadowed_inside_the_services():
    # PRINTINBOX_DATA means the host folder in .env. podman-compose substitutes a
    # service's own environment into its volume lines, so setting it to /data in
    # a service would mount the wrong folder. The images fix the inner value.
    services = _compose()["services"]
    for name in ("api", "worker", "ipp"):
        assert "PRINTINBOX_DATA" not in services[name]["environment"], name
        assert "${PRINTINBOX_DATA:-~/PrintInbox}:/data" in services[name]["volumes"], name
    assert "PRINTINBOX_DATA=/data" in (ROOT / "Containerfile").read_text()
    assert "PRINTINBOX_DATA=/data" in (FRONTEND / "Containerfile").read_text()


def test_services_have_no_profile_except_ipp():
    services = _compose()["services"]
    assert "profiles" not in services["api"] and "profiles" not in services["worker"]


def test_compose_commands_and_limits():
    services = _compose()["services"]
    assert services["worker"]["command"] == ["printinbox", "worker"]
    assert services["api"]["command"] == ["printinbox", "serve"]
    assert services["worker"]["mem_limit"] == "6g"
    assert float(services["worker"]["cpus"]) == 4
    assert services["api"]["mem_limit"] == "1g"
    assert services["api"]["image"] == services["worker"]["image"] == "localhost/printinbox:local"


def test_only_the_worker_mounts_the_model_cache():
    services = _compose()["services"]
    assert "printinbox-models:/models" in services["worker"]["volumes"]
    assert not any("/models" in v for v in services["api"]["volumes"])


def test_named_volumes_keep_plain_names():
    # scripts/test.sh and a hand-run `podman run` share these volumes, so the
    # compose project name must not be prefixed onto them.
    volumes = _compose()["volumes"]
    assert volumes["printinbox-db"]["name"] == "printinbox-db"
    assert volumes["printinbox-models"]["name"] == "printinbox-models"


def test_every_compose_variable_is_documented():
    wanted = set(re.findall(r"\$\{([A-Z][A-Z0-9_]+)", (ROOT / "compose.yaml").read_text()))
    assert wanted, "compose.yaml should take its settings from the environment"
    assert wanted - {"HOME"} <= _env_example_keys()


def test_env_example_names_only_real_settings():
    known = {field.validation_alias for field in Settings.model_fields.values()} | HOST_ONLY
    keys = _env_example_keys()
    assert keys <= known, f"unknown settings in .env.example: {sorted(keys - known)}"
    assert "PRINTINBOX_DB" not in keys, "the index location is fixed by the compose file"
    for must in ("PRINTINBOX_DATA", "PORTAL_BASE_URL", "VLM_BASE_URL", "VLM_MODEL", "EMBED_MODEL",
                 "ALLOW_REMOTE_INFERENCE", "OCR_LANGS", "PORTAL_PASSWORD", "PORTAL_ADMIN_PASSWORD"):
        assert must in keys


def _plist(name: str) -> dict:
    text = (FRONTEND / f"{name}.plist.template").read_text()
    for key, value in {"@INSTALL_DIR@": "/Users/owner/.print-inbox", "@DATA@": "/Users/owner/PrintInbox",
                       "@PATH@": "/opt/homebrew/bin:/usr/bin:/bin"}.items():
        text = text.replace(key, value)
    assert "@" not in text, "a placeholder the installer does not fill"
    return plistlib.loads(text.encode())


def test_ipp_agent_template():
    agent = _plist("local.print-inbox-ipp")
    assert agent["Label"] == "local.print-inbox-ipp"
    assert agent["ProgramArguments"] == ["/bin/sh", "/Users/owner/.print-inbox/run-ipp.sh"]
    assert agent["RunAtLoad"] is True and agent["KeepAlive"] is True
    assert agent["EnvironmentVariables"]["PRINTINBOX_DATA"] == "/Users/owner/PrintInbox"
    assert agent["StandardErrorPath"].startswith("/Users/owner/PrintInbox/logs/")


def test_stack_agent_template():
    agent = _plist("local.print-inbox-stack")
    assert agent["Label"] == "local.print-inbox-stack"
    assert agent["ProgramArguments"] == ["/bin/sh", "/Users/owner/.print-inbox/start-stack.sh"]
    assert agent["RunAtLoad"] is True
    assert not agent.get("KeepAlive", False), "it starts the containers once; podman restarts them"
    assert "/opt/homebrew/bin" in agent["EnvironmentVariables"]["PATH"]


def test_time_zone_reaches_the_containers():
    # The nightly backup runs at 03:30 local time; a container's clock is UTC unless told otherwise.
    for name in ("api", "worker"):
        assert _compose()["services"][name]["environment"]["TZ"] == "${TZ:-UTC}", name
    assert "TZ" in _env_example_keys()
