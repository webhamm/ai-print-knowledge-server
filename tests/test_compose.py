"""The deployment files are a contract: ports, mounts and limits come from spec section 5."""
import plistlib
import re
from pathlib import Path

import yaml

from pydantic import AliasChoices
from ai_print_knowledge_server.config import Settings

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
# Read by the host scripts (run-ipp.sh), not by the Python settings.
HOST_ONLY = {"APKS_FORMATS", "APKS_MDNS", "TZ"}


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
        assert "ai-print-knowledge-server-db:/var/lib/ai-print-knowledge-server" in service["volumes"]
        assert service["environment"]["APKS_DB"] == "/var/lib/ai-print-knowledge-server/index.sqlite"
        assert not service["environment"]["APKS_DB"].startswith("/data")
        assert any(v.endswith(":/data") for v in service["volumes"])
    ipp = services["ipp"]
    assert ipp["profiles"] == ["linux-host"]
    assert ipp["network_mode"] == "host"
    assert "ports" not in ipp
    assert any("/run/avahi-daemon/socket" in v for v in ipp["volumes"])
    assert any("/run/dbus/system_bus_socket" in v for v in ipp["volumes"])


def test_data_folder_name_is_not_shadowed_inside_the_services():
    # APKS_DATA means the host folder in .env. podman-compose substitutes a
    # service's own environment into its volume lines, so setting it to /data in
    # a service would mount the wrong folder. The images fix the inner value.
    services = _compose()["services"]
    for name in ("api", "worker", "ipp"):
        assert "APKS_DATA" not in services[name]["environment"], name
        assert "${APKS_DATA:-~/AIPrintKnowledge}:/data" in services[name]["volumes"], name
    assert "APKS_DATA=/data" in (ROOT / "Containerfile").read_text()
    assert "APKS_DATA=/data" in (FRONTEND / "Containerfile").read_text()


def test_services_have_no_profile_except_ipp():
    services = _compose()["services"]
    assert "profiles" not in services["api"] and "profiles" not in services["worker"]


def test_compose_commands_and_limits():
    services = _compose()["services"]
    assert services["worker"]["command"] == ["ai-print-knowledge-server", "worker"]
    assert services["api"]["command"] == ["ai-print-knowledge-server", "serve"]
    assert services["worker"]["mem_limit"] == "6g"
    assert float(services["worker"]["cpus"]) == 4
    assert services["api"]["mem_limit"] == "1g"
    assert services["api"]["image"] == services["worker"]["image"] == "localhost/ai-print-knowledge-server:local"


def test_only_the_worker_mounts_the_model_cache():
    services = _compose()["services"]
    assert "ai-print-knowledge-server-models:/models" in services["worker"]["volumes"]
    assert not any("/models" in v for v in services["api"]["volumes"])


def test_named_volumes_keep_plain_names():
    # scripts/test.sh and a hand-run `podman run` share these volumes, so the
    # compose project name must not be prefixed onto them.
    volumes = _compose()["volumes"]
    assert volumes["ai-print-knowledge-server-db"]["name"] == "ai-print-knowledge-server-db"
    assert volumes["ai-print-knowledge-server-models"]["name"] == "ai-print-knowledge-server-models"


def test_every_compose_variable_is_documented():
    wanted = set(re.findall(r"\$\{([A-Z][A-Z0-9_]+)", (ROOT / "compose.yaml").read_text()))
    assert wanted, "compose.yaml should take its settings from the environment"
    assert wanted - {"HOME"} <= _env_example_keys()


def test_env_example_names_only_real_settings():
    known = set()
    for field in Settings.model_fields.values():
        alias = field.validation_alias
        if alias is None:
            continue
        if isinstance(alias, AliasChoices):
            known.update(alias.choices)
        else:
            known.add(alias)
    known |= HOST_ONLY
    keys = _env_example_keys()
    assert keys <= known, f"unknown settings in .env.example: {sorted(keys - known)}"
    assert "APKS_DB" not in keys, "the index location is fixed by the compose file"
    for must in ("APKS_DATA", "PORTAL_BASE_URL", "VLM_BASE_URL", "VLM_MODEL", "EMBED_MODEL",
                 "ALLOW_REMOTE_INFERENCE", "OCR_LANGS", "PORTAL_PASSWORD", "PORTAL_ADMIN_PASSWORD"):
        assert must in keys


def _plist(name: str) -> dict:
    text = (FRONTEND / f"{name}.plist.template").read_text()
    for key, value in {"@INSTALL_DIR@": "/Users/owner/.ai-print-knowledge-server", "@DATA@": "/Users/owner/AIPrintKnowledge",
                       "@PATH@": "/opt/homebrew/bin:/usr/bin:/bin"}.items():
        text = text.replace(key, value)
    assert "@" not in text, "a placeholder the installer does not fill"
    return plistlib.loads(text.encode())


def test_ipp_agent_template():
    agent = _plist("local.ai-print-knowledge-server-ipp")
    assert agent["Label"] == "local.ai-print-knowledge-server-ipp"
    assert agent["ProgramArguments"] == ["/bin/sh", "/Users/owner/.ai-print-knowledge-server/run-ipp.sh"]
    assert agent["RunAtLoad"] is True and agent["KeepAlive"] is True
    assert agent["EnvironmentVariables"]["APKS_DATA"] == "/Users/owner/AIPrintKnowledge"
    assert agent["StandardErrorPath"].startswith("/Users/owner/AIPrintKnowledge/logs/")


def test_stack_agent_template():
    agent = _plist("local.ai-print-knowledge-server-stack")
    assert agent["Label"] == "local.ai-print-knowledge-server-stack"
    assert agent["ProgramArguments"] == ["/bin/sh", "/Users/owner/.ai-print-knowledge-server/start-stack.sh"]
    assert agent["RunAtLoad"] is True
    assert not agent.get("KeepAlive", False), "it starts the containers once; podman restarts them"
    assert "/opt/homebrew/bin" in agent["EnvironmentVariables"]["PATH"]


def test_time_zone_reaches_the_containers():
    # The nightly backup runs at 03:30 local time; a container's clock is UTC unless told otherwise.
    for name in ("api", "worker"):
        assert _compose()["services"][name]["environment"]["TZ"] == "${TZ:-UTC}", name
    assert "TZ" in _env_example_keys()


def test_compose_defaults_are_never_nested():
    # podman-compose before 1.6 ends a default at the first "}", so
    # ${A:-${B:-x}} breaks the file there. The old PRINTINBOX_* names are
    # handed over by start-stack.sh and the Python settings instead.
    text = (ROOT / "compose.yaml").read_text()
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert not re.search(r"\$\{[^}]*\$\{", code)
    assert "PRINTINBOX_" not in code


def test_no_model_address_is_built_in():
    assert _compose()["services"]["worker"]["environment"]["VLM_BASE_URL"] == "${VLM_BASE_URL:-}"


def test_the_linux_printer_gets_its_settings():
    env = _compose()["services"]["ipp"]["environment"]
    for key in ("APKS_PORT", "APKS_NAME", "APKS_FORMATS", "APKS_MDNS", "TZ"):
        assert env[key].startswith("${" + key + ":-"), key
