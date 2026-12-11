"""install-macos.sh / uninstall-macos.sh, run against scratch directories and a
fake launchctl, and run-ipp.sh reading the installed settings file."""
import os
import plistlib
import subprocess
from pathlib import Path

import pytest

FRONTEND = Path(__file__).resolve().parents[2] / "frontend"
INSTALL = FRONTEND / "install-macos.sh"
UNINSTALL = FRONTEND / "uninstall-macos.sh"
RUN = FRONTEND / "run-ipp.sh"
LABELS = ("local.ai-print-knowledge-server-ipp", "local.ai-print-knowledge-server-stack")


@pytest.fixture
def box(tmp_path):
    """Scratch install root, agents folder, data folder and a launchctl that only records."""
    calls = tmp_path / "launchctl-calls.txt"
    fake = tmp_path / "bin" / "launchctl"
    fake.parent.mkdir()
    # `print` asks "is it loaded?"; answering no keeps the installer from waiting.
    fake.write_text(f'#!/bin/sh\n[ "$1" = print ] && exit 1\necho "$@" >> "{calls}"\n')
    fake.chmod(0o755)
    podman_calls = tmp_path / "podman-calls.txt"
    podman = tmp_path / "bin" / "podman"
    podman.write_text(f'#!/bin/sh\necho "$@" >> "{podman_calls}"\n')
    podman.chmod(0o755)
    env = {
        "PATH": os.environ["PATH"], "HOME": str(tmp_path / "home"),
        "APKS_INSTALL_DIR": str(tmp_path / "install"),
        "APKS_AGENTS_DIR": str(tmp_path / "agents"),
        "APKS_DATA": str(tmp_path / "data"),
        "APKS_LAUNCHCTL": str(fake),
        "APKS_PODMAN": str(podman),
    }
    (tmp_path / "home").mkdir()

    def run(script, *args, answer=""):
        return subprocess.run(["/bin/sh", str(script), *args], env=env, input=answer,
                              capture_output=True, text=True, timeout=60)

    run.calls = lambda: calls.read_text().splitlines() if calls.exists() else []
    run.podman_calls = lambda: podman_calls.read_text().splitlines() if podman_calls.exists() else []
    run.env = env
    run.install, run.agents, run.data = tmp_path / "install", tmp_path / "agents", tmp_path / "data"
    return run


def test_dry_run_shows_the_plan_and_changes_nothing(box):
    result = box(INSTALL, "--dry-run")
    assert result.returncode == 0, result.stderr
    for label in LABELS:
        assert label in result.stdout
    assert "launchctl bootstrap" in result.stdout
    assert str(box.install) in result.stdout
    assert not box.install.exists() and not box.agents.exists() and box.calls() == []


def test_installer_reads_an_old_settings_file(box):
    # install dir .env holds only an old-name key: the dry-run plan still names that folder.
    # The environment must not already name a data folder, or it would win over the file.
    del box.env["APKS_DATA"]
    old_data = box.install.parent / "olddata"
    old_data.mkdir(parents=True, exist_ok=True)
    box.install.mkdir(exist_ok=True)
    (box.install / ".env").write_text(f"PRINTINBOX_DATA={old_data}\n")
    plan = box(INSTALL, "--dry-run")
    assert plan.returncode == 0, plan.stderr
    assert str(old_data) in plan.stdout


def test_installer_reads_an_old_name_from_the_shell(box):
    del box.env["APKS_DATA"]
    box.env["PRINTINBOX_DATA"] = str(box.install.parent / "shelldata")
    plan = box(INSTALL, "--dry-run")
    assert plan.returncode == 0, plan.stderr
    assert str(box.install.parent / "shelldata") in plan.stdout


def test_the_new_name_wins_over_the_old_one_in_the_shell(box):
    box.env["PRINTINBOX_DATA"] = str(box.install.parent / "shelldata")
    plan = box(INSTALL, "--dry-run")
    assert plan.returncode == 0, plan.stderr
    assert str(box.data) in plan.stdout and "shelldata" not in plan.stdout


def test_answering_no_changes_nothing(box):
    result = box(INSTALL, answer="n\n")
    assert result.returncode == 1
    assert "launchctl bootstrap" in result.stdout, "the plan is shown before the question"
    assert "Nothing was changed" in result.stdout
    assert not box.install.exists() and not box.agents.exists() and box.calls() == []


def test_no_answer_at_all_changes_nothing(box):
    result = box(INSTALL, answer="")
    assert result.returncode == 1
    assert not box.install.exists() and box.calls() == []


def test_yes_installs_files_and_loads_both_agents(box):
    result = box(INSTALL, answer="y\n")
    assert result.returncode == 0, result.stderr
    for name in ("run-ipp.sh", "ipp-hook.sh", "start-stack.sh", "compose.yaml", ".env"):
        assert (box.install / name).is_file(), name
    assert os.access(box.install / "ipp-hook.sh", os.X_OK)
    for label in LABELS:
        agent = plistlib.loads((box.agents / f"{label}.plist").read_bytes())
        assert agent["Label"] == label
        assert agent["ProgramArguments"][1].startswith(str(box.install))
    ipp = plistlib.loads((box.agents / "local.ai-print-knowledge-server-ipp.plist").read_bytes())
    assert ipp["EnvironmentVariables"]["APKS_DATA"] == str(box.data)
    boots = [c for c in box.calls() if c.startswith("bootstrap")]
    assert len(boots) == 2
    assert all(c.split()[1] == f"gui/{os.getuid()}" for c in boots)
    assert f"APKS_DATA={box.data}" in (box.install / ".env").read_text()


def test_yes_flag_skips_the_question(box):
    result = box(INSTALL, "--yes")
    assert result.returncode == 0, result.stderr
    assert len([c for c in box.calls() if c.startswith("bootstrap")]) == 2


def test_existing_settings_file_is_kept(box):
    box.install.mkdir()
    (box.install / ".env").write_text("APKS_NAME=Study Printer\nPORTAL_PASSWORD=keep-me\n")
    assert box(INSTALL, "--yes").returncode == 0
    text = (box.install / ".env").read_text()
    assert "PORTAL_PASSWORD=keep-me" in text and "Study Printer" in text


def test_a_new_install_gets_a_portal_address_other_devices_can_open(box):
    # "localhost" in a download link means the phone or laptop that opens it, not this computer.
    box.env["APKS_LOCAL_NAME"] = "study-mac"
    plan = box(INSTALL, "--dry-run")
    assert "http://study-mac.local:8630" in plan.stdout and not box.install.exists()
    assert box(INSTALL, "--yes").returncode == 0
    lines = (box.install / ".env").read_text().splitlines()
    assert "PORTAL_BASE_URL=http://study-mac.local:8630" in lines


def test_settings_without_a_portal_address_get_one(box):
    box.env["APKS_LOCAL_NAME"] = "study-mac"
    box.install.mkdir()
    (box.install / ".env").write_text("PORTAL_PASSWORD=keep-me\n# PORTAL_BASE_URL=http://localhost:8630\n")
    assert box(INSTALL, "--yes").returncode == 0
    lines = (box.install / ".env").read_text().splitlines()
    assert "PORTAL_PASSWORD=keep-me" in lines and "PORTAL_BASE_URL=http://study-mac.local:8630" in lines


def test_a_portal_address_already_chosen_is_kept(box):
    box.env["APKS_LOCAL_NAME"] = "study-mac"
    box.install.mkdir()
    (box.install / ".env").write_text("PORTAL_BASE_URL=http://10.0.0.5:8630\n")
    plan = box(INSTALL, "--dry-run")
    assert "http://10.0.0.5:8630" in plan.stdout and "study-mac" not in plan.stdout
    assert box(INSTALL, "--yes").returncode == 0
    text = (box.install / ".env").read_text()
    assert "PORTAL_BASE_URL=http://10.0.0.5:8630" in text and "study-mac" not in text


def test_a_computer_name_that_is_not_a_plain_name_is_not_written(box):
    box.env["APKS_LOCAL_NAME"] = "bad name; rm -rf"
    assert box(INSTALL, "--yes").returncode == 0
    assert "\nPORTAL_BASE_URL=" not in "\n" + (box.install / ".env").read_text()


def test_a_new_install_keeps_this_computers_time_zone(box):
    # Without it the containers run on UTC: Hermes would give every time some
    # hours off, and "today" would end in the early evening.
    box.env["APKS_TZ"] = "America/Chicago"
    plan = box(INSTALL, "--dry-run")
    assert "America/Chicago" in plan.stdout and not box.install.exists()
    assert box(INSTALL, "--yes").returncode == 0
    assert "TZ=America/Chicago" in (box.install / ".env").read_text().splitlines()


def test_settings_without_a_time_zone_get_one(box):
    box.env["APKS_TZ"] = "America/Chicago"
    box.install.mkdir()
    (box.install / ".env").write_text("PORTAL_PASSWORD=keep-me\n# TZ=UTC\n")
    assert box(INSTALL, "--yes").returncode == 0
    lines = (box.install / ".env").read_text().splitlines()
    assert "PORTAL_PASSWORD=keep-me" in lines and "TZ=America/Chicago" in lines


def test_a_time_zone_already_chosen_is_kept(box):
    box.env["APKS_TZ"] = "America/Chicago"
    box.install.mkdir()
    (box.install / ".env").write_text("TZ=Europe/Berlin\n")
    plan = box(INSTALL, "--dry-run")
    assert "Europe/Berlin" in plan.stdout and "America/Chicago" not in plan.stdout
    assert box(INSTALL, "--yes").returncode == 0
    text = (box.install / ".env").read_text()
    assert "TZ=Europe/Berlin" in text and "America/Chicago" not in text


@pytest.mark.parametrize("zone", ["bad zone; rm -rf", "../../etc/passwd", "$(id)"])
def test_a_time_zone_that_is_not_a_plain_zone_name_is_not_written(box, zone):
    box.env["APKS_TZ"] = zone
    assert box(INSTALL, "--yes").returncode == 0
    assert "\nTZ=" not in "\n" + (box.install / ".env").read_text()


def test_reinstall_unloads_before_loading(box):
    assert box(INSTALL, "--yes").returncode == 0
    first = len(box.calls())
    assert box(INSTALL, "--yes").returncode == 0
    second = box.calls()[first:]
    assert [c.split()[0] for c in second] == ["bootout", "bootstrap", "bootout", "bootstrap"]


def test_uninstall_unloads_and_removes_agents_but_keeps_documents(box):
    assert box(INSTALL, "--yes").returncode == 0
    (box.data / "library").mkdir(parents=True)
    (box.data / "library" / "keep.txt").write_text("a printed document")
    result = box(UNINSTALL, "--yes")
    assert result.returncode == 0, result.stderr
    for label in LABELS:
        assert not (box.agents / f"{label}.plist").exists()
        assert any(c == f"bootout gui/{os.getuid()}/{label}" for c in box.calls())
    assert (box.data / "library" / "keep.txt").exists()
    assert (box.install / ".env").exists(), "settings are kept so a reinstall remembers them"
    assert str(box.data) in result.stdout
    assert f"compose -f {box.install}/compose.yaml down" in box.podman_calls()


def test_installed_stack_script_starts_containers_without_building(box):
    assert box(INSTALL, "--yes").returncode == 0
    result = subprocess.run(["/bin/sh", str(box.install / "start-stack.sh")], env=box.env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert box.podman_calls()[-1] == f"compose -f {box.install}/compose.yaml up -d --no-build"


def test_paths_with_xml_characters_still_make_a_valid_plist(box, tmp_path):
    odd = tmp_path / "R&D <docs>"
    box.env["APKS_DATA"] = str(odd)
    assert box(INSTALL, "--yes").returncode == 0
    agent = plistlib.loads((box.agents / "local.ai-print-knowledge-server-ipp.plist").read_bytes())
    assert agent["EnvironmentVariables"]["APKS_DATA"] == str(odd)


def test_uninstall_asks_first(box):
    assert box(INSTALL, "--yes").returncode == 0
    before = len(box.calls())
    result = box(UNINSTALL, answer="n\n")
    assert result.returncode == 1
    assert len(box.calls()) == before
    assert (box.agents / "local.ai-print-knowledge-server-ipp.plist").exists()


def _fake_printer(tmp_path):
    """An `ippeveprinter` that writes its arguments, one per line, and exits."""
    out = tmp_path / "args.txt"
    fake = tmp_path / "fakebin" / "ippeveprinter"
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/sh\nfor a in "$@"; do echo "$a"; done > "{out}"\n')
    fake.chmod(0o755)
    return fake.parent, out


def _run_copy(tmp_path, settings: str, **extra):
    bindir, out = _fake_printer(tmp_path)
    here = tmp_path / "installed"
    here.mkdir()
    (here / "run-ipp.sh").write_bytes(RUN.read_bytes())
    (here / ".env").write_text(settings)
    env = {"PATH": f"{bindir}:{os.environ['PATH']}", "HOME": str(tmp_path), **extra}
    subprocess.run(["/bin/sh", str(here / "run-ipp.sh")], env=env, check=True, timeout=30)
    return out.read_text().splitlines()


def test_run_ipp_reads_the_settings_file_beside_it(tmp_path):
    # an old settings file (PRINTINBOX_ keys) is still read
    data = tmp_path / "docs"
    args = _run_copy(tmp_path, f'# comment\nPRINTINBOX_DATA={data}\nPRINTINBOX_PORT=9631\n'
                               'PRINTINBOX_NAME="Study Printer"\nPORTAL_PASSWORD=not-for-the-printer\n')
    assert args[args.index("-p") + 1] == "9631"
    assert args[-1] == "Study Printer"
    assert args[args.index("-d") + 1] == f"{data}/spool"
    assert (data / "inbox").is_dir()


def test_run_ipp_expands_home_in_the_data_path(tmp_path):
    args = _run_copy(tmp_path, "APKS_DATA=~/Prints\n")
    assert args[args.index("-d") + 1] == f"{tmp_path}/Prints/spool"


def test_environment_wins_over_the_settings_file(tmp_path):
    args = _run_copy(tmp_path, "APKS_PORT=9631\n", APKS_PORT="7001",
                     APKS_DATA=str(tmp_path / "d"))
    assert args[args.index("-p") + 1] == "7001"


def test_settings_file_cannot_run_commands(tmp_path):
    marker = tmp_path / "pwned"
    args = _run_copy(tmp_path, f"APKS_NAME=$(touch {marker})\nAPKS_DATA={tmp_path}/d\n")
    assert not marker.exists()
    assert args[-1] == f"$(touch {marker})"


def test_run_ipp_new_key_wins_when_the_old_key_comes_first(tmp_path):
    args = _run_copy(tmp_path, f"PRINTINBOX_NAME=Old Name\nAPKS_NAME=New Name\nAPKS_DATA={tmp_path}/d\n")
    assert args[-1] == "New Name"


def test_run_ipp_new_key_wins_when_the_old_key_comes_last(tmp_path):
    args = _run_copy(tmp_path, f"APKS_NAME=New Name\nPRINTINBOX_NAME=Old Name\nAPKS_DATA={tmp_path}/d\n")
    assert args[-1] == "New Name"


def test_run_ipp_environment_beats_an_old_key_in_the_file(tmp_path):
    args = _run_copy(tmp_path, f"PRINTINBOX_NAME=Old Name\nAPKS_DATA={tmp_path}/d\n", APKS_NAME="Env Name")
    assert args[-1] == "Env Name"


def _old_plist(box, name):
    box.agents.mkdir(exist_ok=True)
    (box.agents / name).write_text("<plist/>")


@pytest.mark.parametrize("args", [(), ("--yes",), ("--dry-run",)])
@pytest.mark.parametrize("name", ["local.print-inbox-ipp.plist", "local.print-inbox-stack.plist"])
def test_an_old_print_inbox_agent_stops_the_installer(box, args, name):
    _old_plist(box, name)
    result = box(INSTALL, *args, answer="y\n")
    assert result.returncode == 1
    assert "Upgrading from Print Inbox" in result.stderr and "README" in result.stderr
    assert not box.install.exists() and not box.data.exists() and box.calls() == []
    assert [p.name for p in box.agents.iterdir()] == [name], "nothing was written or removed"


def test_other_files_in_the_agents_folder_do_not_stop_the_installer(box):
    _old_plist(box, "local.something-else.plist")
    assert box(INSTALL, "--yes").returncode == 0


def test_uninstall_reads_the_old_environment_names(box):
    assert box(INSTALL, "--yes").returncode == 0
    for key in ("APKS_INSTALL_DIR", "APKS_AGENTS_DIR", "APKS_LAUNCHCTL", "APKS_PODMAN"):
        box.env["PRINTINBOX_" + key[5:]] = box.env.pop(key)
    result = box(UNINSTALL, "--yes")
    assert result.returncode == 0, result.stderr
    for label in LABELS:
        assert not (box.agents / f"{label}.plist").exists()
    assert f"compose -f {box.install}/compose.yaml down" in box.podman_calls()


def test_uninstall_finds_the_data_folder_in_an_old_settings_file(box, tmp_path):
    box.install.mkdir()
    (box.install / ".env").write_text(f"PRINTINBOX_DATA={tmp_path}/olddata\n")
    del box.env["APKS_DATA"]
    result = box(UNINSTALL, "--dry-run")
    assert result.returncode == 0 and f"{tmp_path}/olddata" in result.stdout


def test_launch_agents_can_find_podman_wherever_it_is_installed(box, tmp_path):
    # launchd does not use the shell's PATH: the folder podman was found in is written down.
    box.env["APKS_PODMAN"] = "podman"
    box.env["PATH"] = f"{tmp_path / 'bin'}:{box.env['PATH']}"
    assert box(INSTALL, "--yes").returncode == 0
    for label in LABELS:
        path = plistlib.loads((box.agents / f"{label}.plist").read_bytes())["EnvironmentVariables"]["PATH"].split(":")
        assert path[0] == str(tmp_path / "bin")
        assert "/opt/podman/bin" in path and "/opt/homebrew/bin" in path


def test_stack_script_says_so_when_podman_is_missing(box):
    assert box(INSTALL, "--yes").returncode == 0
    box.env["APKS_PODMAN"] = "no-such-podman"
    result = subprocess.run(["/bin/sh", str(box.install / "start-stack.sh")], env=box.env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 1 and "was not found" in result.stderr


def _stack_environment(box, settings: str, **extra) -> dict:
    """What compose sees when start-stack.sh runs beside this settings file."""
    assert box(INSTALL, "--yes").returncode == 0
    seen = box.install.parent / "compose-env.txt"
    podman = Path(box.env["APKS_PODMAN"])
    podman.write_text(f'#!/bin/sh\n[ "$1" = compose ] && env > "{seen}"\nexit 0\n')
    (box.install / ".env").write_text(settings)
    env = {k: v for k, v in box.env.items() if k != "APKS_DATA"} | extra
    result = subprocess.run(["/bin/sh", str(box.install / "start-stack.sh")], env=env,
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    return dict(line.split("=", 1) for line in seen.read_text().splitlines() if "=" in line)


def test_stack_script_hands_old_setting_names_to_compose(box):
    env = _stack_environment(box, 'PRINTINBOX_DATA=/old/docs\nPRINTINBOX_PORT=9631\nPRINTINBOX_NAME="Study Printer"\n')
    assert env["APKS_DATA"] == "/old/docs" and env["APKS_PORT"] == "9631" and env["APKS_NAME"] == "Study Printer"


def test_stack_script_leaves_new_setting_names_alone(box):
    env = _stack_environment(box, "PRINTINBOX_DATA=/old/docs\nAPKS_DATA=/new/docs\nPRINTINBOX_PORT=9631\n",
                             APKS_PORT="7001")
    assert "APKS_DATA" not in env, "compose reads it from the file"
    assert env["APKS_PORT"] == "7001"


def test_install_writes_old_setting_names_down_under_the_new_ones(box, tmp_path):
    # compose.yaml reads only the APKS_ names, whoever runs it.
    box.install.mkdir()
    (box.install / ".env").write_text(f'APKS_DATA=\nPRINTINBOX_DATA={tmp_path}/old docs\n'
                                      'PRINTINBOX_PORT=9631\nPRINTINBOX_NAME="Study Printer"\n')
    del box.env["APKS_DATA"]
    assert box(INSTALL, "--yes").returncode == 0
    lines = (box.install / ".env").read_text().splitlines()
    assert f"APKS_DATA={tmp_path}/old docs" in lines
    assert "APKS_PORT=9631" in lines and "APKS_NAME=Study Printer" in lines
    before = (box.install / ".env").read_text()
    assert box(INSTALL, "--yes").returncode == 0
    assert (box.install / ".env").read_text() == before, "a second run adds nothing"
