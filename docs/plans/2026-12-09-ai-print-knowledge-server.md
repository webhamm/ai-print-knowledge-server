# AI Print Knowledge Server: Standalone Repo Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move Print Inbox out of hermes-agent into its own repository, with its history. Rename it everywhere to **AI Print Knowledge Server** (`ai-print-knowledge-server`). Make it usable from any MCP-capable harness (Hermes, Claude Code, Claude Desktop, Codex, OpenClaw, generic MCP clients), with setup instructions for each. Then move the live Mac install over without losing data or changing the printer devices already use.

**Architecture:** `git filter-repo` extracts the `feat/print-inbox` branch's Print Inbox paths into a new repo, with `print-inbox/` lifted to the root. One ordered, mechanical rename then changes every name (package, CLI, MCP server, skill, image, volumes, compose project, launch agents, install dir, settings prefix). Old setting names stay readable, and identifiers stored in data files are left alone. The MCP endpoint (`http://127.0.0.1:8632/mcp`, streamable HTTP, stateless) is already harness-neutral. What ties it to Hermes is wording, a stored actor label (`"hermes"`), and a Hermes-only installer. Those become `ASSISTANT_NAME`, a neutral `"assistant"` label (with `"hermes"` still accepted), and one installer for every harness.

**Tech Stack:** Python 3.12, uv, FastAPI, the `mcp` SDK, pytest, POSIX sh, podman (local), GitHub Actions with docker (CI), `git filter-repo` (through `uvx`).

**Spec:** No separate design doc. The decisions are below. The earlier specs (`2026-12-05-print-inbox-design.md`, `2026-12-06-print-inbox-editing-design.md`) move into the new repo under `docs/specs/` and still govern behaviour. They keep the old name as historical records.

### Decisions (in place of a spec)

1. **Name:** `ai-print-knowledge-server` everywhere a slug is used. "AI Print Knowledge Server" in prose and titles. Python import package `ai_print_knowledge_server`. Settings prefix `APKS_` (replaces `PRINTINBOX_`; a full-length prefix would make every variable unwieldy).
2. **Location:** local repo `/Users/christopherhamm/Documents/GitHub/ai-print-knowledge-server`, default branch `main`. On GitHub: `webhamm/ai-print-knowledge-server`, **private**, created only after the user says yes (Task 6).
3. **History is kept:** all 33 branch commits that touch Print Inbox paths move over. hermes-agent's `feat/print-inbox` is **not merged**. Deleting that branch and its worktree is left to the user.
4. **Full rename, with migration (user's choice):** everything is renamed, including volumes, launch agents and the install dir. Old `PRINTINBOX_*` setting names still work: they are read when the `APKS_*` name is absent, by the program and by the frontend scripts. The live install's volumes are **copied** to new names, and the old ones are kept until the user deletes them.
5. **Kept on purpose:**
   - The live data folder stays `/Users/christopherhamm/PrintInbox`; it is already set explicitly in `.env`. The default for new installs becomes `~/AIPrintKnowledge`.
   - Ports 8630/8631/8632 don't change.
   - Identifiers stored in data files don't change: the `printinbox/docling-windows/1` format tag, and the `"hermes"` actor value.
6. **Printer name `AI Knowledge` (user's choice):** the name devices see, both the default for new installs and the live printer. It replaces `Hermes Print Inbox`. Each device that added the old printer has to add `AI Knowledge` once (Task 7, Step 9).
7. **One skill, many harnesses:** a single `skills/ai-print-knowledge-server/SKILL.md`, **copied** (never symlinked) into each harness. The MCP server's own `INSTRUCTIONS` covers clients without skills.
8. **Installers never edit harness config and never restart anything.** They copy the skill and print the exact block or command to run.
9. **Remote harnesses** (OpenClaw on the Vultr server) are documented, not wired up: the endpoint stays loopback-only and is reached through an SSH reverse tunnel.
10. The LAN model defaults (`VLM_BASE_URL`, `VLM_MODEL`) are out of scope.

## Global Constraints

- Python `>=3.12,<3.13`. Container tests run through `scripts/test.sh` (podman). Host-only tests run through `uv run --no-project --python 3.12 --with pytest`.
- MCP endpoint stays `http://127.0.0.1:8632/mcp`, published on loopback only. The Host allowlist in `mcp_server.http_app` (`127.0.0.1`, `localhost`, `[::1]`) does not change.
- Stored actor values `"portal"`, `"assistant"` and the legacy `"hermes"` all stay valid forever. Existing `edits.json` files, `exports` rows and parse files are never rewritten.
- Every `APKS_X` setting falls back to `PRINTINBOX_X`. The new name wins when both are set.
- Nothing under `~/PrintInbox`, and neither old volume (`printinbox-db`, `printinbox-models`), is ever deleted or moved by this plan.
- Installers: exit 0 = installed; exit 1 = harness not set up for this user, nothing changed; exit 2 = unknown or missing harness, usage on stderr. Never write a harness config file.
- Skill body stays under 6000 characters.
- User-facing text follows the project's style: short, plain sentences.
- No push, no GitHub repo, no stopping the live install, and no removing anything outside the new repo without the user's explicit yes in chat.
- After Task 1, work from the new repo, not from the hermes-agent worktree. A session may need the folder added with the directory-request tool.

## Review Focus

1. **Printer name after the move:** the live `.env` uses `PRINTINBOX_*` keys and only mentions the old name in a comment. The printer must come back advertised as "AI Knowledge", with nothing still advertising "Hermes Print Inbox", and the old queue on each device will stop working until that device adds the new printer. Task 7 rewrites the keys, drops the old name's comment, checks the status page and Bonjour, and gives the user the per-device step.
2. **Old launch agents at the next login:** `local.print-inbox-*.plist` left in `~/Library/LaunchAgents` would start the old stack next to the new one at the next login, and the two would fight over the ports. Task 7 moves those files aside and checks that none remain.
3. **Volume copy fidelity:** the index uses WAL. A copy taken while the worker is running can miss recent writes. Task 7 copies only after the old stack is down, then compares `integrity_check` and the job counts on both volumes.
4. **Legacy `"hermes"` records:** changes and exports made before the move must display (as `ASSISTANT_NAME`) and still undo. Task 3 tests this.
5. **Old setting names in someone's environment:** `PRINTINBOX_DATA` set in a shell or `.env` must still be honoured by `Settings` and `install-macos.sh`, and the new name must win when both are set. Task 2 tests this.

---

### Task 1: Extract the repo with its history

**Files:**
- Create (by extraction): `/Users/christopherhamm/Documents/GitHub/ai-print-knowledge-server/`
- Modify: `skills/print-inbox/tests/test_skill.py` (`SERVER`, `INSTALL` paths), `scripts/install-hermes.sh` (skill path)
- Rename: `scripts/test-frontend.sh` → `scripts/test-host.sh`, which also runs the skill tests

**Interfaces:**
- Produces: repo root = old `print-inbox/`. `scripts/test-host.sh [pytest args]` runs every host-only test. The names inside are still the old ones; Task 2 renames them.

- [ ] **Step 1: Commit this plan on hermes-agent's `feat/print-inbox`** so it travels with the history

```bash
git add docs/superpowers/plans/2026-12-09-ai-print-knowledge-server.md
git commit -m "docs(print-inbox): plan for the standalone ai-print-knowledge-server repo"
```

- [ ] **Step 2: Clone the branch and filter it**

```bash
git clone --single-branch --branch feat/print-inbox /Users/christopherhamm/Documents/GitHub/hermes-agent /Users/christopherhamm/Documents/GitHub/ai-print-knowledge-server
cd /Users/christopherhamm/Documents/GitHub/ai-print-knowledge-server
uvx git-filter-repo \
  --path print-inbox/ --path skills/print-inbox/ \
  --path docs/superpowers/specs/2026-12-05-print-inbox-design.md \
  --path docs/superpowers/specs/2026-12-06-print-inbox-editing-design.md \
  --path docs/superpowers/plans/2026-12-05-print-inbox.md \
  --path docs/superpowers/plans/2026-12-05-print-inbox-rulings.md \
  --path docs/superpowers/plans/2026-12-06-print-inbox-editing.md \
  --path docs/superpowers/plans/2026-12-09-ai-print-knowledge-server.md \
  --path-rename print-inbox/: \
  --path-rename docs/superpowers/:docs/
git branch -m feat/print-inbox main
```

Expected: `git remote -v` prints nothing. `git log --oneline | wc -l` prints 34. `ls` shows `src tests frontend scripts skills docs pyproject.toml Containerfile compose.yaml`.

- [ ] **Step 3: Run the skill tests to see them fail on the old paths**

Run: `uv run --no-project --python 3.12 --with pytest pytest skills/print-inbox/tests -q`
Expected: FAIL (can't find `print-inbox/src/...` or `print-inbox/scripts/install-hermes.sh`).

- [ ] **Step 4: Fix the paths.** In `test_skill.py`, set `SERVER = REPO / "src" / "printinbox" / "mcp_server.py"` and `INSTALL = REPO / "scripts" / "install-hermes.sh"`. In `install-hermes.sh`, set `skill="$here/../skills/print-inbox/SKILL.md"`. Rename `test-frontend.sh` to `test-host.sh`, with its last line running `pytest tests/frontend skills -q "$@"`, and update its header comment.

- [ ] **Step 5: Check nothing points outside the repo**

Run: `grep -rn "\.\./\.\./skills\|print-inbox/src\|print-inbox/scripts\|hermes-agent" --include=*.py --include=*.sh --include=*.yaml . | grep -v "^./docs/"` → Expected: no output.

- [ ] **Step 6: Run both suites** (no `--build`: the existing image has the same code, and rebuilding now would retag the live install's image)

Run: `scripts/test-host.sh` → all pass. Run: `scripts/test.sh` → `0 failed`.

- [ ] **Step 7: Commit:** `git add -A && git commit -m "chore: stand alone outside hermes-agent"`

---

### Task 2: Rename everything to ai-print-knowledge-server

**Files:**
- Rename: `src/printinbox/` → `src/ai_print_knowledge_server/`. `skills/print-inbox/` → `skills/ai-print-knowledge-server/`. `frontend/local.print-inbox-{ipp,stack}.plist.template` → `frontend/local.ai-print-knowledge-server-{ipp,stack}.plist.template`.
- Modify: every text file outside `docs/` and `uv.lock` (about 480 mentions in 87 files), through the ordered map below
- Modify by hand: `config.py` (fallback aliases), `frontend/install-macos.sh`, `run-ipp.sh`, `uninstall-macos.sh` (fallback reads), `tests/test_compose.py:95` (aliases are now `AliasChoices`), `parse.py:297` (format tag stays)
- Regenerate: `uv.lock` (`uv lock`)
- Create: `tests/test_names.py`
- Test: `tests/test_config.py`, `tests/frontend/test_install.py`

**Interfaces:**
- Produces:
  - Import package `ai_print_knowledge_server`. CLI `ai-print-knowledge-server` (same subcommands). MCP `serverInfo.name` is `"ai-print-knowledge-server"`. Skill name `ai-print-knowledge-server`.
  - Image `localhost/ai-print-knowledge-server:local`, plus `-ipp:local` for Linux. Compose project `ai-print-knowledge-server`. Volumes `ai-print-knowledge-server-db` and `ai-print-knowledge-server-models`. In-container DB path `/var/lib/ai-print-knowledge-server/index.sqlite`.
  - Launch agents `local.ai-print-knowledge-server-ipp` and `-stack`. Install dir `~/.ai-print-knowledge-server`.
  - Settings `APKS_*`, each falling back to `PRINTINBOX_*`. Default printer name `AI Knowledge`. Default data folder `~/AIPrintKnowledge`.

**Ordered rename map** (apply in this order, as plain substring replacement except row 5; skip `docs/`, `uv.lock` and `tests/test_names.py`; leave any line containing `docling-windows/1` untouched):

| # | old | new |
|---|---|---|
| 1 | `Hermes Print Inbox` | `AI Knowledge` |
| 2 | `Print Inbox` | `AI Print Knowledge Server` |
| 3 | `PrintInbox` | `AIPrintKnowledge` |
| 4 | `PRINTINBOX_` | `APKS_` |
| 5 | regex `\bprintinbox(?=\.[a-z_])`, `src/printinbox`, `from printinbox`, `import printinbox` | the same with `ai_print_knowledge_server` |
| 6 | `printinbox` | `ai-print-knowledge-server` |
| 7 | `print-inbox` | `ai-print-knowledge-server` |
| 8 | `print_inbox` | `ai_print_knowledge_server` |

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_names.py: walks the repo tree (no git in the container)
OLD = re.compile(r"printinbox|print-inbox|print_inbox|print inbox|PrintInbox", re.I)
SKIP_DIRS = {".git", ".venv", "__pycache__", ".pytest_cache", "docs"}
SKIP_FILES = {"uv.lock", "tests/test_names.py"}
# Kept on purpose: setting fallbacks, the stored format tag, and tests of both.
ALLOWED = {"src/ai_print_knowledge_server/config.py", "src/ai_print_knowledge_server/parse.py",
           "frontend/install-macos.sh", "frontend/run-ipp.sh", "frontend/uninstall-macos.sh",
           "tests/test_config.py", "tests/frontend/test_install.py", "tests/test_parse.py", "README.md"}

def test_the_old_name_is_gone_except_where_kept_on_purpose():
    # every readable text file under ROOT not in SKIP_*/ALLOWED: OLD.search(text) is None
    # assert offenders == []  (list the relative paths so a failure says where)

# tests/test_config.py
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

# tests/frontend/test_install.py
def test_installer_reads_an_old_settings_file(box):
    # install dir .env holds only "PRINTINBOX_DATA=<box.tmp>/olddata": the dry-run plan names that folder
```

If `parse.py`'s format tag has no test yet, add one to `tests/test_parse.py` asserting that the written windows file starts with `{"schema": "printinbox/docling-windows/1"`.

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/test_names.py tests/test_config.py -q` → Expected: FAIL (old names everywhere; no `APKS_` settings).

- [ ] **Step 3: Rename the paths, then apply the map** with `git mv` for the three renames. Then apply the map with a throwaway Python script outside the repo (in the scratchpad), which is not committed.

- [ ] **Step 4: Finish by hand**
  - **`config.py`:** every field uses `validation_alias=AliasChoices("APKS_X", "PRINTINBOX_X")`, new name first. The unprefixed settings (`PORTAL_*`, `VLM_*`, `EMBED_*`, …) don't change.
  - **Frontend scripts:** each `setting KEY file` lookup tries `APKS_KEY` and then `PRINTINBOX_KEY`. Each env default reads `${APKS_X:-${PRINTINBOX_X:-default}}`.
  - **`test_compose.py`:** build the known set from `field.validation_alias.choices`.
  - **`parse.py`:** check the tag is still `printinbox/docling-windows/1`.
  - **`uv lock`:** run it.
  - **Prose:** read the diff of every prose file (templates, `SKILL.md`, `.env.example`, script headers, help text) and fix any sentence the substitution made awkward. `SKILL.md` and the MCP `INSTRUCTIONS` must not name the printer, because its name varies by install: say "the household's virtual printer".

- [ ] **Step 5: Run everything** (`--build` is safe now: the tag is `ai-print-knowledge-server:local`, so the live image is untouched)

Run: `scripts/test.sh --build` → `0 failed`. Run: `scripts/test-host.sh` → all pass.

- [ ] **Step 6: Commit:** `git add -A && git commit -m "refactor: rename Print Inbox to AI Print Knowledge Server"`

---

### Task 3: Neutral wording and the `ASSISTANT_NAME` setting

**Files:**
- Modify: `src/ai_print_knowledge_server/config.py` (new field), `edits.py:46` (`BY`), `:318` (event text), `:610`, `:689` (docstrings)
- Modify: `export.py:116,144,149,181` (`created_by` literal, default, and `publish_file`'s hard-coded `"hermes"`)
- Modify: `mcp_server.py` (writes `"assistant"`; docstrings `:1`, `:312`)
- Modify: `api/app.py` (`create_app` sets `routes_ui.templates.env.globals["assistant_name"] = s.assistant_name`)
- Modify: templates `_changes.html:10`, `exports.html:7,18`, `export.html:13`, `edit_picture.html:21`
- Modify: `__init__.py`, `library.py:1`, `cli.py:25`, `pyproject.toml` description, `compose.yaml` (`ASSISTANT_NAME: ${ASSISTANT_NAME:-the assistant}` in `x-environment`), `.env.example` (document `ASSISTANT_NAME`; replace "Hermes" with "the assistant"), `frontend/run-ipp.sh` (`-M Hermes` → `-M "AI Print Knowledge Server"`)
- Test: `tests/test_config.py`, `tests/test_edits.py`, `tests/test_mcp.py`, `tests/test_export.py`, `tests/api/test_ui.py`

**Interfaces:**
- Produces:
  - `Settings.assistant_name: str = Field("the assistant", validation_alias="ASSISTANT_NAME")`.
  - `edits.BY == ("portal", "assistant", "hermes")`.
  - MCP tools write `by="assistant"` and `created_by="assistant"`.
  - Templates read the Jinja global `assistant_name`. Any stored `by` or `created_by` other than `"portal"` displays as `assistant_name`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_config.py
def test_assistant_name(monkeypatch):
    monkeypatch.delenv("ASSISTANT_NAME", raising=False)
    assert Settings().assistant_name == "the assistant"
    monkeypatch.setenv("ASSISTANT_NAME", "Hermes")
    assert Settings().assistant_name == "Hermes"

# tests/test_edits.py  (replaces test_by_must_be_portal_or_hermes)
def test_by_is_portal_assistant_or_legacy_hermes(s, conn, ready_job):
    for by in ("portal", "assistant", "hermes"):
        edits.update(conn, s, ready_job, by=by, notes=by)
    with pytest.raises(ValueError):
        edits.update(conn, s, ready_job, by="codex", notes="x")

def test_legacy_hermes_change_still_undoes(s, conn, ready_job):
    edits.update(conn, s, ready_job, by="hermes", tags=["a"])
    n = edits.history(s, ready_job)[-1]["n"]
    assert edits.undo(conn, s, ready_job, n, by="assistant")["tags"] == []

# tests/test_mcp.py
def test_mcp_edits_and_exports_are_labelled_assistant(lib, clean):
    lib.ok("update_print", job_id=lib.job_id, notes="x")
    assert lib.ok("print_history", job_id=lib.job_id)["changes"][-1]["by"] == "assistant"
    # and the export record from create_export has created_by == "assistant"

# tests/api/test_ui.py
def test_history_and_exports_show_the_assistant_name(...):
    # ASSISTANT_NAME="Hermes"; one change by "assistant", one legacy by "hermes", one export created_by "hermes":
    # job page shows "from Hermes" twice, exports page shows "made by Hermes";
    # with the default name: "from the assistant".
```

Update the tests that pin the old values: `test_mcp.py:308,457` and `test_export.py:432` (`"hermes"` → `"assistant"`).

- [ ] **Step 2: Run them to see them fail**

Run: `scripts/test.sh tests/test_config.py tests/test_edits.py tests/test_mcp.py tests/api/test_ui.py -q` → FAIL.

- [ ] **Step 3: Implement**

`BY = ("portal", "assistant", "hermes")`. Event text: `where = "the portal" if by == "portal" else s.assistant_name`. Export `created_by: Literal["assistant", "portal", "hermes"] = "assistant"`. Templates: `{% if c.by == "portal" %}from the portal{% else %}from {{ assistant_name }}{% endif %}`, and the same pattern elsewhere. Replace the remaining "Hermes" in docstrings and help text with "the assistant" or "MCP clients".

- [ ] **Step 4: Run everything**

Run: `scripts/test.sh` → `0 failed`. Run: `scripts/test-host.sh` → pass.
Run: `grep -rn Hermes src compose.yaml .env.example frontend` → no output.

- [ ] **Step 5: Commit:** `git add -A && git commit -m "feat: neutral wording; ASSISTANT_NAME labels assistant changes"`

---

### Task 4: One skill, an installer for every harness

**Files:**
- Modify: `skills/ai-print-knowledge-server/SKILL.md` (body: "the portal or Hermes" → "the portal or the assistant")
- Create: `scripts/install-skill.sh`. Delete: `scripts/install-hermes.sh`
- Create: `skills/ai-print-knowledge-server/tests/test_install.py` (the three install tests move here from `test_skill.py` and are extended)
- Modify: `skills/ai-print-knowledge-server/tests/test_skill.py` (drop the moved tests; add `assert "Hermes" not in body`)

**Interfaces:**
- Produces: `scripts/install-skill.sh <harness>` where harness is one of `hermes claude-code codex openclaw claude-desktop`. Env `APKS_MCP_URL`, default `http://127.0.0.1:8632/mcp`. Exits 0/1/2 as in Global Constraints. `$K` below is `ai-print-knowledge-server`.

| harness | must exist | skill copied to | printed (with `$URL`) |
|---|---|---|---|
| `hermes` | `~/.hermes` | `~/.hermes/skills/productivity/$K/SKILL.md` | `mcp_servers:\n  $K:\n    url: $URL\n    enabled: true\n`, then `launchctl kickstart -k gui/$(id -u)/ai.hermes.gateway` and `hermes mcp list` |
| `claude-code` | `~/.claude` | `~/.claude/skills/$K/SKILL.md` | `claude mcp add --transport http --scope user $K $URL`, then `claude mcp list` |
| `codex` | `~/.codex` | `~/.agents/skills/$K/SKILL.md` | for `~/.codex/config.toml`: `[mcp_servers.$K]\nurl = "$URL"\n`, then `codex mcp list` |
| `openclaw` | `~/.openclaw` | `~/.openclaw/skills/$K/SKILL.md` | `openclaw mcp add $K --url $URL --transport streamable-http`, then `openclaw mcp doctor $K --probe` |
| `claude-desktop` | (nothing) | `./$K-skill.zip` holding `$K/SKILL.md` | for `claude_desktop_config.json`: `"$K": {"command": "npx", "args": ["-y", "mcp-remote", "$URL"]}`, then "upload the zip in Settings → Capabilities → Skills" |

- [ ] **Step 1: Write the failing tests** (`run_install(home, harness, cwd=None, url=None)` runs `sh scripts/install-skill.sh <harness>` with `HOME`, `PATH` and optionally `APKS_MCP_URL`)

```python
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

@pytest.mark.parametrize("harness", CASES)
def test_install_copies_the_skill_and_prints_the_config(tmp_path, harness):
    # exit 0; byte-for-byte copy; a regular file, not a symlink; the only file in its folder; snippet in stdout

@pytest.mark.parametrize("harness", CASES)
def test_install_never_edits_harness_config(tmp_path, harness):
    # pre-create ~/.hermes/config.yaml, ~/.claude.json, ~/.codex/config.toml, ~/.openclaw/openclaw.json; all unchanged

@pytest.mark.parametrize("harness", CASES)
def test_install_twice_is_the_same_as_once(tmp_path, harness): ...

@pytest.mark.parametrize("harness", CASES)
def test_install_without_the_harness_changes_nothing(tmp_path, harness):
    # exit 1; the missing dir named in stderr; list(tmp_path.iterdir()) == []  (no ~/.agents for codex)

def test_claude_desktop_writes_a_zip_and_prints_the_bridge(tmp_path):
    # cwd=tmp_path/"out"; namelist == [f"{K}/SKILL.md"], content == SKILL.md;
    # stdout contains '"args": ["-y", "mcp-remote", "http://127.0.0.1:8632/mcp"]'

def test_custom_mcp_url_reaches_every_snippet(tmp_path):
    # APKS_MCP_URL=http://127.0.0.1:18632/mcp, all five harnesses: that URL in stdout, "127.0.0.1:8632" absent

def test_unknown_or_missing_harness_shows_usage(tmp_path):
    # args [] and ["cursor"]: exit 2; stderr names all five; nothing created
```

- [ ] **Step 2: Run them to see them fail:** `scripts/test-host.sh skills -q` → FAIL.

- [ ] **Step 3: Implement `install-skill.sh`** as POSIX sh in the style of the old installer. A `case` on the harness picks the required dir, the target dir and the snippet. Copy with `cp`, never `ln`. For `claude-desktop`, build `$K/SKILL.md` in a `mktemp -d`, run `zip -qr` there, and move the zip to `$PWD`. The header comment lists the harnesses and `APKS_MCP_URL`, and `-h` prints it. Delete `install-hermes.sh`. Edit the one line in `SKILL.md`.

- [ ] **Step 4: Run the tests:** `scripts/test-host.sh` → all pass.

- [ ] **Step 5: Commit:** `git add -A && git commit -m "feat: install the skill for Hermes, Claude Code, Codex, OpenClaw or Claude Desktop"`

---

### Task 5: README and harness setup guide

**Files:**
- Create: `README.md`. Sections:
  - **What it is.** Add one line: "Formerly Print Inbox; settings named `PRINTINBOX_*` still work."
  - **Requirements:** macOS or Linux, podman, an OpenAI-compatible vision and embedding endpoint.
  - **Quick start:** `cp .env.example .env`, `podman compose up -d --build`, then `frontend/install-macos.sh` on macOS or `--profile linux-host` on Linux, then `scripts/smoke.sh`.
  - **Ports:** 8630/8631/8632.
  - **Tests:** `scripts/test.sh`, `scripts/test-host.sh`.
  - **Connect an assistant:** link to `docs/harnesses.md`.
- Create: `docs/harnesses.md`
- Create: `skills/ai-print-knowledge-server/tests/test_docs.py`

**Interfaces:**
- Consumes: Task 4's harness names, `CASES` snippets and `APKS_MCP_URL`.

`docs/harnesses.md` sections, in this order. Each one gives: the install command, the config to add (copied from the installer's output), how to check it, and one line on restarting the harness.
1. **How it connects:** streamable HTTP at `http://127.0.0.1:8632/mcp`, stateless, no password, loopback only. The thirteen tool names. The server sends its own instructions at connect time. The skill adds the procedure and the rules.
2. **Hermes**, 3. **Claude Code**, 4. **Codex**, 5. **OpenClaw** (local), 6. **Claude Desktop** (the bridge needs Node's `npx`; claude.ai custom connectors cannot reach a loopback address).
7. **Any other MCP client:** URL and transport. Without skills, paste the body of `SKILL.md` into its system prompt or rules file.
8. **A harness on another machine:** `ssh -N -R 127.0.0.1:18632:127.0.0.1:8632 <server>` (or add the `-R` to an existing tunnel's launch agent). Then run the installer on the server with `APKS_MCP_URL=http://127.0.0.1:18632/mcp`. State plainly:
   - Use `127.0.0.1:<port>`, never the Mac's hostname: any other Host is refused, and `tests/test_mcp.py::test_http_endpoint_answers_on_this_machine_only` pins that refusal.
   - That machine's agents can read and edit every print.
   - `download_url` links point at `PORTAL_BASE_URL` on the home network and won't open from outside it.
9. **Labels:** set `ASSISTANT_NAME` in `.env` to the name shown in history and exports.

- [ ] **Step 1: Write the failing tests**

```python
HARNESSES = ["hermes", "claude-code", "codex", "openclaw", "claude-desktop"]

def test_every_harness_has_its_install_command_in_the_guide():
    guide = (REPO / "docs" / "harnesses.md").read_text()
    for h in HARNESSES:
        assert f"scripts/install-skill.sh {h}" in guide, h

def test_guide_snippets_match_the_installer(tmp_path):
    # for each harness in CASES, the snippet run_install prints is a substring of harnesses.md

def test_guide_warns_about_remote_harnesses():
    guide = " ".join((REPO / "docs" / "harnesses.md").read_text().split())
    assert "ssh -N -R 127.0.0.1:18632:127.0.0.1:8632" in guide
    assert "APKS_MCP_URL=http://127.0.0.1:18632/mcp" in guide
    assert "every print" in guide and "PORTAL_BASE_URL" in guide and "never the Mac's hostname" in guide

def test_readme_links_the_guide():
    assert "docs/harnesses.md" in (REPO / "README.md").read_text()
```

- [ ] **Step 2: Run them to see them fail:** `scripts/test-host.sh skills -q` → FAIL (files missing).
- [ ] **Step 3: Write `README.md` and `docs/harnesses.md`** as above, in the project's plain style.
- [ ] **Step 4: Run the tests:** `scripts/test-host.sh` → pass. `scripts/test.sh tests/test_names.py` → pass (the README is allowed to say "Formerly Print Inbox").
- [ ] **Step 5: Commit:** `git add -A && git commit -m "docs: README and setup for each harness"`

---

### Task 6: CI and the GitHub repo

**Files:**
- Create: `.github/workflows/test.yml`. Two jobs on `push` and `pull_request`, both `ubuntu-latest`:
  - `skill`: `astral-sh/setup-uv`, then `uv run --no-project --python 3.12 --with pytest pytest skills -q`. `tests/frontend` stays local only: it is macOS-specific.
  - `suite`: `docker build -t ai-print-knowledge-server:local -f Containerfile .`, then `docker run --rm -v "$PWD":/app -e APKS_DATA=/tmp/apks-data -e APKS_DB=/tmp/apks-db/index.sqlite -w /app ai-print-knowledge-server:local python -m pytest -q -p no:cacheprovider --ignore=tests/frontend`. These are the same arguments as `scripts/test.sh`.

- [ ] **Step 1: Write the workflow and validate it:** `uvx --from check-jsonschema check-jsonschema --builtin-schema vendor.github-workflows .github/workflows/test.yml` → `ok -- validation done`.
- [ ] **Step 2: Commit:** `git add .github/workflows/test.yml && git commit -m "ci: skill tests and the container suite"`
- [ ] **Step 3: Ask the user in chat:** "Create the private GitHub repo webhamm/ai-print-knowledge-server and push main to it?" Continue only on a clear yes.
- [ ] **Step 4: Create, push, and watch the first run**

```bash
gh repo create webhamm/ai-print-knowledge-server --private --source . --remote origin --push
gh run watch "$(gh run list --limit 1 --json databaseId -q '.[0].databaseId')" --exit-status
```

Expected: both jobs pass. If `suite` fails only on a model-download timeout, report it instead of retrying in a loop.

---

### Task 7: Move the live Mac install over

Run from the new repo. The steps below use this check, `count <volume> <image>`, which prints `ok <number of jobs>`:

```bash
count() { podman run --rm -v "$1":/db:ro "$2" python -c "import sqlite3; c = sqlite3.connect('file:/db/index.sqlite?mode=ro', uri=True); print(c.execute('pragma integrity_check').fetchone()[0], c.execute('select count(*) from jobs').fetchone()[0])"; }
```

If anything fails before Step 6 finishes, roll back: move the old plists back into `~/Library/LaunchAgents` and `launchctl bootstrap gui/$(id -u)` each one. The old volumes and `~/.print-inbox` are untouched until then.

- [ ] **Step 1: Write the new settings file**

```bash
mkdir -p ~/.ai-print-knowledge-server
sed -e '/^# *PRINTINBOX_NAME=/d' -e 's/^PRINTINBOX_/APKS_/' ~/.print-inbox/.env > ~/.ai-print-knowledge-server/.env
printf '\n# Shown in history and exports for changes the assistant made.\nASSISTANT_NAME=Hermes\n' >> ~/.ai-print-knowledge-server/.env
```

Expected: `grep -c '^APKS_DATA=/Users/christopherhamm/PrintInbox$' ~/.ai-print-knowledge-server/.env` → 1. `grep -c '^PRINTINBOX_' ~/.ai-print-knowledge-server/.env` → 0. `grep -c 'Hermes Print Inbox' ~/.ai-print-knowledge-server/.env` → 0 (so the default `AI Knowledge` applies).

- [ ] **Step 2: Build the new image:** `podman build -t localhost/ai-print-knowledge-server:local -f Containerfile .` → exits 0.
- [ ] **Step 3: Ask the user in chat:** "Stop Print Inbox now? The printer and Hermes's print tools are offline for a few minutes, and the printer comes back as AI Knowledge, so each device needs to add it once." Continue only on a clear yes.
- [ ] **Step 4: Stop the old install and park its launch agents**

```bash
launchctl bootout gui/$(id -u)/local.print-inbox-ipp
launchctl bootout gui/$(id -u)/local.print-inbox-stack
podman compose -f ~/.print-inbox/compose.yaml down
mkdir -p ~/.print-inbox/launch-agents-off
mv ~/Library/LaunchAgents/local.print-inbox-ipp.plist ~/Library/LaunchAgents/local.print-inbox-stack.plist ~/.print-inbox/launch-agents-off/
```

Expected: `podman ps --format '{{.Names}}' | grep -c printinbox` → 0. `ls ~/Library/LaunchAgents | grep -c print-inbox` → 0. `count printinbox-db localhost/printinbox:local` → `ok N`; note N.

- [ ] **Step 5: Copy the volumes**

```bash
for v in db models; do
  podman volume create ai-print-knowledge-server-$v
  podman run --rm -v printinbox-$v:/from:ro -v ai-print-knowledge-server-$v:/to localhost/ai-print-knowledge-server:local cp -a /from/. /to/
done
```

Expected: `count ai-print-knowledge-server-db localhost/ai-print-knowledge-server:local` prints the same `ok N` as Step 4.

- [ ] **Step 6: Install the new services:** `frontend/install-macos.sh --dry-run`. Check the plan it prints says: settings file "kept as it is", data folder `/Users/christopherhamm/PrintInbox`, printer `"AI Knowledge"`. Then run `frontend/install-macos.sh --yes`.
- [ ] **Step 7: Check it's up and unchanged**
  - `curl -fsS http://localhost:8630/healthz` → 200.
  - `curl -fsS http://localhost:8630/status | grep -c "AI Knowledge"` → ≥ 1, and `grep -c "Hermes Print Inbox"` on the same page → 0.
  - `dns-sd -B _ipp._tcp local. > /tmp/apks-bonjour.txt & sleep 5; kill $!; cat /tmp/apks-bonjour.txt` lists `AI Knowledge` and not `Hermes Print Inbox` (macOS has no `timeout`).
  - The search page lists N jobs.
  - `scripts/smoke.sh` → exit 0.
  - An MCP `initialize` POST to `http://127.0.0.1:8632/mcp` returns `"name":"ai-print-knowledge-server"`.
- [ ] **Step 8: Move Hermes over**
  - Run `scripts/install-skill.sh hermes`.
  - Ask the user, then replace the `printinbox:` entry under `mcp_servers:` in `~/.hermes/config.yaml` with the printed block. Back the file up first as `config.yaml.bak-apks`.
  - Move `~/.hermes/skills/productivity/print-inbox` to `~/.print-inbox/hermes-skill-old`, so Hermes doesn't load two skills.
  - Run `launchctl kickstart -k gui/$(id -u)/ai.hermes.gateway`. Then `hermes mcp list` → `ai-print-knowledge-server` is listed and `printinbox` is not.
  - An edited job's history in the portal still reads "from Hermes".
- [ ] **Step 9: Hand back to the user.** Tell them how to switch each device to the new printer: on a Mac, System Settings → Printers & Scanners, remove "Hermes Print Inbox", then Add Printer → "AI Knowledge"; on an iPhone or iPad, pick "AI Knowledge" in the print sheet (the old entry disappears by itself); on Windows, remove the old printer and add the new one. List what was kept and can be removed once they are satisfied: the volumes `printinbox-db` and `printinbox-models`, the image `localhost/printinbox:local`, `~/.print-inbox`, and hermes-agent's `feat/print-inbox` branch and worktree. Remove none of them without a yes. Update the Claude memory notes with the new name, repo location, volumes and launch agents.
