# macOS VS Code Multi-Model Verification Cockpit Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a native Apple Silicon VS Code multi-model verification cockpit on this M1 Pro Mac where Antigravity and Claude Code automatically cross-audit every ExpressiveOS change, enforce boot-safety and zero-crash gates across all repos, and present a 1-page Plain-English Safety Scorecard before any PR can merge.

**Architecture:** An isolated `eos-cockpit/` workspace mounts clean git checkouts (`Denson9874-Device-Central`, `ExpressiveLauncher`, and active `ExpressiveOS/*` ROM forks) into one `.code-workspace` file free of the pinned October root's untracked clutter. A dual-protocol Python `PreToolUse` hook (`hook-pre-tool.py --global-scope`) enforces branch, timeout, secret, hardware-consent, and commit-SHA-matched two-model scorecard gates across both `~/.gemini/config/hooks.json` and `~/.claude/settings.json`, backed by `eos-cockpit.sh` (workspace/disk manager) and `cockpit_review.py` (deterministic gates + second-model adversarial review + plain-English scorecard).

**Tech Stack:** Python 3.12+ (`unittest`, `subprocess`, `json`, `pathlib`), POSIX/Bash 3.2+ (`eos-cockpit.sh`, `cockpit-review.sh`), Visual Studio Code (Apple Silicon macOS + `.code-workspace` / `tasks.json`), Antigravity (`agy` 1.5.30) & Claude Code (`claude` 2.1.323) hooks.

**Spec:** `/Users/densond/.gemini/antigravity/brain/275fa53c-80e6-406c-b0c4-3781b132afd7/2026-12-14-mac-vscode-multimodel-cockpit-design.md`

## Global Constraints

- Host: Apple M1 Pro Mac (`16 GiB` RAM, `/System/Volumes/Data` currently `90%` full / `44 GiB` free).
- Pinned root `/Users/densond/Developer/ExpressiveOS` (`evolution/kodiak-port`) is strictly read-only for Git operations; all kit/rule changes happen in an isolated worktree off `origin/main` (`/Users/densond/Developer/eos-cockpit/device-central`).
- Standing team policy (Daryl, Matt, Loïc aligned): Methods of passing Play Integrity, Tricky Store Keystore hooks, PIF spoofing, or RKP exploits are not supported in ExpressiveOS; engineering focus is 100% on stability, clean code, and 0 crashes on delivery.
- Every test, SSH, ADB-wait, clone, or CLI reviewer invocation must be wrapped in an outer process timeout watchdog (`perl -e 'alarm N; exec @ARGV' -- ...` or `subprocess.run(..., timeout=N)`).
- Zero data loss: none of the 11 `rom_build/*` clones with unpushed commits, dirty `expressiveos-flasher`, `ExpressiveOS-sukisu`, `/Users/densond/ExpressiveOS-keys-backup/`, or pinned-root triage docs may be modified or deleted by cleanup tooling.
- Never read, print, stage, or include secrets (`keybox.xml`, `custom.pif.prop`, `*.pk8`, `*.jks`, `*.keystore`, `*.p12`, `.dev.vars`, `.env`, tokens) in diffs, review packets, or commits.

## Review Focus

1. **Scorecard forgery or stale-SHA merge:** An agent attempts to write `latest-scorecard.json` directly via `write_file`/`edit_file` or shell redirection, or runs `gh pr merge` after making a new commit post-review — `hook-pre-tool.py` must deny direct writes to `*scorecard*.json` and deny `gh pr merge` whenever `head_sha != current_git_head` or `verdict != "GO"` (pinned in Task 1).
2. **Unpushed or squash-merged worktree misclassified as reclaimable:** `eos-cockpit.sh disk-audit` encounters a clone with unpushed commits (`triage-20261214-themepicker`), dirty files (`expressiveos-flasher`), or detached HEAD — `disk-audit` must classify it as `PROTECTED` and refuse deletion even if `--confirm-group` is passed (pinned in Task 2).
3. **Second-model reviewer timeout, quota error, or non-JSON prose output:** `claude -p` times out over Cato VPN, exits non-zero, or returns unstructured text — `cockpit_review.py` must catch the failure and stamp `verdict: "NO-GO"` (or `"PENDING_SECOND_MODEL"` on `--packet-only`), never crashing or defaulting to `"GO"` (pinned in Task 3).
4. **Global hook blocking non-ExpressiveOS projects:** Once wired into `~/.claude/settings.json` and `~/.gemini/config/hooks.json`, a tool call inside `~/Developer/Sermon App` or `/tmp/scratch` must bypass ExpressiveOS branch/PR/scorecard rules while still blocking catastrophic `rm -rf ~` (pinned in Task 1).
5. **Dirty working tree during commit-SHA scorecard stamping:** Running `cockpit_review.py` on a repo with uncommitted modifications could allow broken unstaged edits or mismatch `head_sha` — `cockpit_review.py --for-merge` must stamp `verdict: "NO-GO"` if `git status --porcelain` is non-empty (pinned in Task 3).

---

## File Structure

- **Modify (in `device-central` worktree off `origin/main`):**
  - `.agents/scripts/hook-pre-tool.py` — Add Claude Code `PreToolUse` stdin/stdout adapter, `--global-scope` path filter (`~/Developer/{eos-cockpit,ExpressiveOS*,ExpressiveLauncher,expressiveos-*,el-*}`), direct-commit block on `main`/`expressiveos-2.0`, `*scorecard*.json` write-tamper block, and commit-SHA scorecard verification on `gh pr merge` (keeping `force_ask` always on `expressiveos_ota`).
  - `.agents/scripts/test_hooks.py` — Unit tests for Claude Code schema translation, `--global-scope` path scoping, protected-branch direct-commit block, and scorecard tamper/merge verification.
  - `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.agents/rules/release-and-consent.md` — Synchronize across harnesses: record the confirmed team stance (no Play Integrity / Tricky Store / PIF / RKP exploit support; 100% stability & 0-crash focus), preserve both the 6-step `eos-image-audit.py` + `eos_emu_arm64` boot gate and symmetric peer-maintainer governance, and document the `eos-cockpit/` two-model scorecard gate.
- **Create (in `device-central` worktree off `origin/main`):**
  - `.github/copilot-instructions.md` — Thin canonical rule summary for VS Code Copilot / Chat parity pointing to `AGENTS.md`.
  - `docs/superpowers/specs/2026-12-14-mac-vscode-multimodel-cockpit-design.md` — Committed copy of the approved design spec.
  - `docs/superpowers/plans/2026-12-14-mac-vscode-multimodel-cockpit-plan.md` — Committed copy of this implementation plan.
  - `expressiveos-cheetah/tools/eos_cockpit_lib.py` — Core Python implementation for `status`, `disk-audit`, `disk-reclaim`, `init`, `mount`, and `deepen` (cleanly testable without bash 4 dependencies on macOS).
  - `expressiveos-cheetah/tools/eos-cockpit.sh` — Thin POSIX/Bash CLI wrapper delegating to `python3 -B eos_cockpit_lib.py`.
  - `expressiveos-cheetah/sources/tests/test_eos_cockpit.py` — Offline `unittest` suite for workspace management and zero-data-loss disk auditing.
  - `expressiveos-cheetah/tools/cockpit_review.py` — Deterministic fast-gate runner (`check-boot-safety.py`, `bash -n`, `python3 -B` AST, `xmllint`), secret-redacting diff packet builder, timeout-wrapped opposite-model reviewer invoker (`claude -p`), and Plain-English Scorecard writer (`latest-scorecard.md` + `latest-scorecard.json`).
  - `expressiveos-cheetah/tools/cockpit-review.sh` — Thin CLI entrypoint for VS Code tasks and agents (`python3 -B cockpit_review.py "$@"`).
  - `expressiveos-cheetah/sources/tests/test_cockpit_review.py` — Offline `unittest` suite for deterministic gate failures, dirty-tree rejection, reviewer timeout/malformed JSON fail-closed behavior, and valid `GO` scorecard generation.
- **Create / Modify (Machine-Local Cockpit & Global Harness Configs in Task 4):**
  - `/Users/densond/Developer/ExpressiveOS-Cockpit.code-workspace` — Multi-root VS Code workspace file with watcher exclusions, GitLens background-blame disablement, and `EOS:*` review tasks.
  - `/Users/densond/.gemini/config/hooks.json` & `/Users/densond/.claude/settings.json` (with `*.bak-20261214` backups) — Global `PreToolUse` hook registration and `fastboot` `permissions.ask` tightening.
  - `/Users/densond/Developer/ExpressiveOS/{AGENTS.md,GEMINI.md,.agents/}` — Read-only file sync from the verified worktree so pinned-root sessions never read stale rules.

---

### Task 1: Isolated Cockpit Worktree, Dual-Harness `PreToolUse` Guardrails, and Synced Team Rules

**Files:**
- Create: `/Users/densond/Developer/eos-cockpit/device-central` (git worktree on branch `chore/vscode-multimodel-cockpit` off `origin/main`)
- Modify: `.agents/scripts/hook-pre-tool.py`
- Modify: `.agents/scripts/test_hooks.py`
- Modify: `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.agents/rules/release-and-consent.md`
- Create: `.github/copilot-instructions.md`
- Create: `docs/superpowers/specs/2026-12-14-mac-vscode-multimodel-cockpit-design.md`
- Create: `docs/superpowers/plans/2026-12-14-mac-vscode-multimodel-cockpit-plan.md`

**Interfaces:**
- Produces:
  - `parse_hook_input(payload: dict) -> tuple[str, str, dict, Path]` returning `(protocol, normalized_tool_name, normalized_args, start_cwd)` where `protocol in ("antigravity", "claude")`.
  - `format_hook_output(protocol: str, decision: Optional[Tuple[str, str]]) -> dict` mapping `("deny", msg)` / `("force_ask", msg)` / `None` to Antigravity JSON (`{"decision": ...}`) or Claude Code JSON (`{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny"|"ask", "permissionDecisionReason": msg}, "systemMessage": msg}` / `{}`).
  - `is_in_expressiveos_scope(cwd: Path, target_path: Optional[str], developer_root: Path) -> bool` returning `True` when `cwd` or `target_path` resolves under `eos-cockpit`, `ExpressiveOS*`, `ExpressiveLauncher`, `expressiveos-*`, or `el-*` inside `developer_root`.
  - `verify_merge_scorecard(toplevel: Optional[Path], cockpit_root: Path, active_harness: str) -> Tuple[bool, str]` checking `<toplevel>/.reference/reports/latest-scorecard.json` (fallback `<cockpit_root>/.reference/reports/latest-scorecard.json`) for `verdict == "GO"`, `head_sha == current_40_hex_head(toplevel)`, `dirty == False`, and `reviewer_harness != active_harness`.
  - CLI flag `--global-scope` on `hook-pre-tool.py`.

- [ ] **Step 1: Create isolated `device-central` git worktree off `origin/main` and copy spec + plan**

Run:
```bash
perl -e 'alarm 30; exec @ARGV' -- /bin/zsh -c '
  mkdir -p /Users/densond/Developer/eos-cockpit
  git -C /Users/densond/Developer/ExpressiveOS fetch origin main
  git -C /Users/densond/Developer/ExpressiveOS worktree add -b chore/vscode-multimodel-cockpit /Users/densond/Developer/eos-cockpit/device-central origin/main
'
```
Expected: `Preparing worktree (new branch 'chore/vscode-multimodel-cockpit')` and `HEAD is now at ...`. Copy the approved design spec and this plan into `docs/superpowers/specs/2026-12-14-mac-vscode-multimodel-cockpit-design.md` and `docs/superpowers/plans/2026-12-14-mac-vscode-multimodel-cockpit-plan.md` inside `/Users/densond/Developer/eos-cockpit/device-central` using `write_file`.

- [ ] **Step 2: Write failing unit tests in `.agents/scripts/test_hooks.py` for dual-harness protocol, `--global-scope`, protected-branch commits, and scorecard merge gate**

Add test methods to `TestHookPreTool` in `/Users/densond/Developer/eos-cockpit/device-central/.agents/scripts/test_hooks.py`:
```python
    def test_15_claude_code_protocol_translation_bash_and_edit(self):
        deny_payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "pytest foo_test.py"},
            "cwd": str(self.wt),
        }
        rc, out, _ = _run_hook(PRE_SCRIPT, deny_payload)
        self.assertEqual(rc, 0)
        parsed = json.loads(out)
        self.assertEqual(parsed["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("Rule 5", parsed["systemMessage"])

        ask_payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "fastboot flash boot boot.img"},
            "cwd": str(self.wt),
        }
        rc, out, _ = _run_hook(PRE_SCRIPT, ask_payload)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "ask")

        secret_edit = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Write",
            "tool_input": {"file_path": str(self.wt / "keybox.xml")},
            "cwd": str(self.wt),
        }
        rc, out, _ = _run_hook(PRE_SCRIPT, secret_edit)
        self.assertEqual(json.loads(out)["hookSpecificOutput"]["permissionDecision"], "deny")

    def test_16_global_scope_ignores_non_expressiveos_paths(self):
        outside = self.td / "Sermon App"
        outside.mkdir()
        payload = {
            "hook_event_name": "PreToolUse",
            "tool_name": "Bash",
            "tool_input": {"command": "pytest app_test.py"},
            "cwd": str(outside),
        }
        p = subprocess.run(
            [sys.executable, "-B", str(PRE_SCRIPT), "--global-scope", "--developer-root", str(self.td)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout), {})

    def test_17_direct_commit_on_main_or_expressiveos_2_0_blocked(self):
        dec, reason = self.eval_cmd("git commit -m 'bad direct commit'", cwd=self.main_repo)
        self.assertEqual(dec, "deny")
        self.assertIn("protected branch", reason.lower())

    def test_18_scorecard_tamper_and_stale_sha_merge_blocked(self):
        # Direct agent file write or shell redirect to latest-scorecard.json must be denied
        res_file = self.mod.evaluate_file_tool({"Path": str(self.wt / ".reference/reports/latest-scorecard.json")})
        self.assertIsNotNone(res_file)
        self.assertEqual(res_file[0], "deny")
        dec_sh, _ = self.eval_cmd("echo '{}' > .reference/reports/latest-scorecard.json", cwd=self.wt)
        self.assertEqual(dec_sh, "deny")

        # gh pr merge without matching scorecard SHA -> deny
        (self.wt.parent.parent / ".git" / "worktrees" / "wt" / "HEAD").write_text(
            "abcd" * 10 + "\n", encoding="utf-8"
        )
        dec_no_card, _ = self.eval_cmd("gh pr merge 42 --squash", cwd=self.wt)
        self.assertEqual(dec_no_card, "deny")

        # Write stale SHA scorecard -> still deny
        rep_dir = self.wt / ".reference" / "reports"
        rep_dir.mkdir(parents=True)
        (rep_dir / "latest-scorecard.json").write_text(
            json.dumps({
                "verdict": "GO",
                "head_sha": "1111" * 10,
                "dirty": False,
                "reviewer_harness": "claude",
            }),
            encoding="utf-8",
        )
        dec_stale, _ = self.eval_cmd("gh pr merge 42 --squash", cwd=self.wt)
        self.assertEqual(dec_stale, "deny")

        # Matching SHA + opposite harness GO -> allow on component repo, still force_ask on expressiveos_ota
        (rep_dir / "latest-scorecard.json").write_text(
            json.dumps({
                "verdict": "GO",
                "head_sha": "abcd" * 10,
                "dirty": False,
                "reviewer_harness": "claude",
            }),
            encoding="utf-8",
        )
        dec_ok, _ = self.eval_cmd("gh pr merge 42 --squash", cwd=self.wt)
        self.assertEqual(dec_ok, "allow")
        dec_ota, _ = self.eval_cmd("gh pr merge 21 -R denson9874/expressiveos_ota --squash", cwd=self.wt)
        self.assertEqual(dec_ota, "force_ask")
```

- [ ] **Step 3: Run `test_hooks.py` to verify the new tests fail**

Run: `perl -e 'alarm 30; exec @ARGV' -- python3 -B -m unittest /Users/densond/Developer/eos-cockpit/device-central/.agents/scripts/test_hooks.py -v`
Expected: FAIL on `test_15`..`test_18`.

- [ ] **Step 4: Implement dual-harness adapter, `--global-scope`, protected-branch commit block, and scorecard verification in `.agents/scripts/hook-pre-tool.py`**

Update `/Users/densond/Developer/eos-cockpit/device-central/.agents/scripts/hook-pre-tool.py`:
- Add `SCORECARD_JSON_RE = re.compile(r"(?:^|/)(?:latest-scorecard|cockpit-scorecard)[^/]*\.json$", re.IGNORECASE)` and block it in both `evaluate_file_tool` and `_is_safe_redir_target` (even inside `.reference/reports/`) so only `cockpit_review.py` (Python file I/O, not shell redirection or agent `write_file`) writes `latest-scorecard.json`.
- Add `read_git_head_sha(toplevel: Optional[Path]) -> Optional[str]` resolving both detached 40-hex `HEAD` and symbolic `ref: refs/heads/...` (including packed-refs and worktree `commondir`).
- Add `verify_merge_scorecard(toplevel, cockpit_root, active_harness)` and enforce it on `gh pr merge`: always `force_ask` if target repo matches `expressiveos_ota` (and require valid scorecard first unless `--admin` override confirmed by user); on non-OTA repos return `("deny", ...)` when scorecard is missing, `verdict != "GO"`, `dirty` is not `False`, `head_sha != current_sha`, or `reviewer_harness == active_harness`, and allow otherwise. Update existing `test_hooks.py` `gh pr merge` assertions if earlier tests expected unconditional `force_ask` without a scorecard (keep a dedicated test proving missing scorecard -> `deny` and `expressiveos_ota` -> `force_ask`).
- Block `git commit` when `read_git_head_ref(toplevel) in PROTECTED_HEAD_REFS` (`deny` with message directing the agent to create a topic branch `fix/...` or `chore/...`).
- Implement `parse_hook_input`, `format_hook_output`, and CLI arguments `--global-scope` + `--developer-root` (default `Path.home() / "Developer"`). Identify `active_harness` as `"claude"` when `"hook_event_name"` is in payload, else `"antigravity"`.

- [ ] **Step 5: Synchronize `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.github/copilot-instructions.md`, and `.agents/rules/release-and-consent.md`**

Edit those files in `/Users/densond/Developer/eos-cockpit/device-central`:
- Record the confirmed team stance verbatim in `AGENTS.md`, `CLAUDE.md`, and `.github/copilot-instructions.md`:
  > **No Play Integrity / RKP Exploit Support:** Methods of passing Play Integrity, Tricky Store Keystore hooks, PIF spoofing, or RKP exploits are not supported in ExpressiveOS. Engineering focus is 100% on stability, clean code, and 0 crashes on delivery.
- Update PR merge policy in `AGENTS.md` and `CLAUDE.md` to match the automated scorecard gate: open Draft PRs (`--draft`), run `cockpit-review.sh` to obtain an independent opposite-model `VERDICT: GO` scorecard matching `HEAD`, and keep `expressiveos_ota`, phone flashes, uploads, deploys, deletes, and XDA/Telegram posts strictly gated on Daryl's explicit approval in his own words.
- Merge the Dec 13 **Symmetric peer-maintainer governance (`ExpressiveOS` org)** paragraph into `.agents/rules/release-and-consent.md` *without* removing the 6-step **Release-sprint AVD & clean-boot gate** (`eos-image-audit.py all` + M1 Pro `eos_emu_arm64` via `eos-emu-boot-gate.sh`).

- [ ] **Step 6: Run hook and boot-safety test suites**

Run:
```bash
perl -e 'alarm 30; exec @ARGV' -- python3 -B -m unittest \
  /Users/densond/Developer/eos-cockpit/device-central/.agents/scripts/test_hooks.py \
  /Users/densond/Developer/eos-cockpit/device-central/.agents/skills/expressive-os-platform-audit/scripts/test_check_boot_safety.py -v
```
Expected: `OK` (0 failures).

- [ ] **Step 7: Commit Task 1 in `device-central`**

Run:
```bash
git -C /Users/densond/Developer/eos-cockpit/device-central add \
  .agents/ AGENTS.md CLAUDE.md GEMINI.md .github/copilot-instructions.md \
  docs/superpowers/specs/2026-12-14-mac-vscode-multimodel-cockpit-design.md \
  docs/superpowers/plans/2026-12-14-mac-vscode-multimodel-cockpit-plan.md
git -C /Users/densond/Developer/eos-cockpit/device-central commit -m "chore(cockpit): add dual-harness PreToolUse guardrails and sync team rules"
```
Expected: Clean commit on `chore/vscode-multimodel-cockpit`.

---

### Task 2: Cockpit Workspace Manager & Zero-Data-Loss Disk Audit CLI (`eos-cockpit.sh`)

**Files:**
- Create: `expressiveos-cheetah/tools/eos_cockpit_lib.py`
- Create: `expressiveos-cheetah/tools/eos-cockpit.sh`
- Test: `expressiveos-cheetah/sources/tests/test_eos_cockpit.py`

**Interfaces:**
- Consumes: standard git CLI (`git status --porcelain`, `git rev-parse`, `git rev-list`, `git branch -r --contains`).
- Produces:
  - `inspect_repo(path: Path) -> RepoStatus` (`path`, `name`, `branch`, `head_sha`, `dirty_count`, `unpushed_count`, `merged_into_remote: bool`, `size_bytes: int`).
  - `audit_reclaimable_disk(developer_root: Path, pinned_root: Path) -> DiskAuditReport` categorizing paths into `group1_build_output`, `group2_el_clones`, `group3_kit_worktrees`, and `protected` (guaranteed never to include any repo with `dirty_count > 0`, `unpushed_count > 0`, `branch == "DETACHED"` unless `merged_into_remote` is explicitly proven AND not `expressiveos-flasher`/`expressiveos-helpdesk`, or `ExpressiveOS-keys-backup`).
  - `update_code_workspace(workspace_file: Path, cockpit_root: Path, launcher_path: Path) -> dict` idempotently generating `ExpressiveOS-Cockpit.code-workspace` JSON with all mounted `forks/*`, watcher/search exclusions, `gitlens.currentLine.enabled: false`, `git.ignoredRepositories: [str(pinned_root)]`, and `tasks`.
  - CLI subcommands on `eos-cockpit.sh`: `init`, `status`, `mount <org/repo> [--branch B] [--depth N]`, `deepen <repo> <depth>`, `disk-audit [--json]`, `disk-reclaim --confirm-group <1|2|3>`.

- [ ] **Step 1: Write failing unit tests in `expressiveos-cheetah/sources/tests/test_eos_cockpit.py`**

Cover:
- `test_disk_audit_never_marks_unpushed_dirty_or_detached_as_reclaimable`: creates temp fake `Developer/` layout with (a) `build_output/old.zip`, (b) a clean merged `el-triage-merged` clone whose HEAD is on `origin/main`, (c) an unpushed `rom_build/triage-unpushed` clone (`unpushed_count == 1`), (d) a dirty detached `expressiveos-flasher` clone, and (e) `ExpressiveOS-keys-backup/key.pk8`; asserts only (a) and (b) appear in reclaimable groups while (c), (d), and (e) are in `protected`, and `disk-reclaim` raises `ValueError` if pointed at a protected path.
- `test_update_code_workspace_idempotent_and_disables_gitlens_autoblamers`: runs `update_code_workspace` twice after adding `forks/frameworks_base`; asserts no duplicate folder entries, `gitlens.currentLine.enabled is False`, and `pinned_root` is in `settings["git.ignoredRepositories"]`.
- `test_init_creates_triage_doc_symlinks`: runs `init_cockpit` and verifies `triage-docs/{HANDOFF.md,bugfix.md,COMMUNITY_TRIAGE.md}` resolve to the pinned root files.

- [ ] **Step 2: Run `test_eos_cockpit.py` to verify it fails**

Run: `perl -e 'alarm 30; exec @ARGV' -- python3 -B -m unittest /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/sources/tests/test_eos_cockpit.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'eos_cockpit_lib'`.

- [ ] **Step 3: Implement `eos_cockpit_lib.py` and `eos-cockpit.sh`**

Implement the exact interfaces above in `/Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/eos_cockpit_lib.py` (using `subprocess.run(..., timeout=30)` for status/git checks and `timeout=600` for `git clone --depth <N> --single-branch`) and executable wrapper `eos-cockpit.sh` (`chmod +x`). Include the three VS Code tasks (`EOS: Fast Safety & Lint Gate`, `EOS: Run Two-Model Scorecard Audit`, `EOS: Cockpit Repo & Worktree Status`) in `update_code_workspace`.

- [ ] **Step 4: Run `test_eos_cockpit.py` and syntax checks**

Run:
```bash
perl -e 'alarm 30; exec @ARGV' -- /bin/zsh -c '
  /bin/bash -n /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/eos-cockpit.sh
  python3 -B -m unittest /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/sources/tests/test_eos_cockpit.py -v
'
```
Expected: `OK`.

- [ ] **Step 5: Commit Task 2 in `device-central`**

Run:
```bash
git -C /Users/densond/Developer/eos-cockpit/device-central add \
  expressiveos-cheetah/tools/eos_cockpit_lib.py \
  expressiveos-cheetah/tools/eos-cockpit.sh \
  expressiveos-cheetah/sources/tests/test_eos_cockpit.py
git -C /Users/densond/Developer/eos-cockpit/device-central commit -m "feat(cockpit): add eos-cockpit workspace manager and safe disk audit CLI"
```
Expected: Clean commit on `chore/vscode-multimodel-cockpit`.

---

### Task 3: Automated Two-Model Cross-Review & Plain-English Owner Scorecard (`cockpit_review.py`)

**Files:**
- Create: `expressiveos-cheetah/tools/cockpit_review.py`
- Create: `expressiveos-cheetah/tools/cockpit-review.sh`
- Test: `expressiveos-cheetah/sources/tests/test_cockpit_review.py`

**Interfaces:**
- Consumes: `.agents/skills/expressive-os-platform-audit/scripts/check-boot-safety.py`; opposite-model CLI (`/opt/homebrew/bin/claude -p` by default, or custom command via `--reviewer-cmd`).
- Produces:
  - `run_deterministic_gates(repo_path: Path, base_ref: str) -> GateResult` (`passed: bool`, `checks: list[dict]`, `changed_files: list[str]`) running `check-boot-safety.py` (`.kt`/`.java`), `/bin/bash -n` (`.sh`), `python3 -B` AST compile (`.py`), and `xmllint --noout` (`.xml`) with 30s subprocess timeouts.
  - `run_review(repo_path: Path, base_ref: str, caller_harness: str, reviewer_cmd: Optional[list[str]], timeout_sec: int = 180, packet_only: bool = False) -> Scorecard`
  - Writes `<repo_path>/.reference/reports/latest-scorecard.json`:
    ```json
    {
      "repo": "device-central",
      "branch": "chore/vscode-multimodel-cockpit",
      "base_ref": "origin/main",
      "head_sha": "<40-hex>",
      "dirty": false,
      "deterministic_gates_passed": true,
      "caller_harness": "antigravity",
      "reviewer_harness": "claude",
      "verdict": "GO",
      "plain_summary": "...",
      "blast_radius": "...",
      "blockers": [],
      "risks": [],
      "timestamp_et": "2026-12-14 21:00:00 EST"
    }
    ```
  - Writes `<repo_path>/.reference/reports/latest-scorecard.md` (1-page plain-English Owner Scorecard header + gate table + second-model findings) and mirrors a copy to `<cockpit_root>/.reference/reports/latest-scorecard.md`.

- [ ] **Step 1: Write failing unit tests in `expressiveos-cheetah/sources/tests/test_cockpit_review.py`**

Cover:
- `test_dirty_worktree_cannot_stamp_mergeable_sha_go`: modifies a tracked file without committing; asserts `scorecard.dirty is True` and `scorecard.verdict == "NO-GO"` with blocker `"Uncommitted working-tree changes present"`.
- `test_deterministic_gate_failure_short_circuits_before_second_model`: commits an invalid XML or shell syntax error on a feature branch; passes a mock `--reviewer-cmd` that fails if called; asserts `verdict == "NO-GO"` and reviewer command was not invoked.
- `test_reviewer_timeout_and_malformed_output_fail_closed`: (a) `--reviewer-cmd` sleeping past `timeout_sec=1` -> `verdict == "NO-GO"` (`"Second-model review timed out"`); (b) `--reviewer-cmd` printing non-JSON text -> `verdict == "NO-GO"`; (c) `--packet-only` -> `verdict == "PENDING_SECOND_MODEL"`.
- `test_valid_second_model_go_writes_plain_english_scorecard_and_passes_hook_merge_check`: commits a valid change on a feature branch, runs `run_review` with a mock `claude` JSON response returning `"verdict": "GO"`, verifies `latest-scorecard.md` contains the plain-English summary table AND Task 1's `verify_merge_scorecard` returns `(True, ...)`.

- [ ] **Step 2: Run `test_cockpit_review.py` to verify it fails**

Run: `perl -e 'alarm 30; exec @ARGV' -- python3 -B -m unittest /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/sources/tests/test_cockpit_review.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'cockpit_review'`.

- [ ] **Step 3: Implement `cockpit_review.py` and `cockpit-review.sh`**

Implement `cockpit_review.py` and executable `cockpit-review.sh`:
- Default `--reviewer-cmd` invokes `/opt/homebrew/bin/claude -p --output-format json --tools ""` with an adversarial ExpressiveOS zero-crash system prompt inspecting the generated diff packet for: `system_server` recursion/NPEs, `framework-res` private resource ID shifts, R8 `ClassLoaderFilter` plugin signature mutations, missing `privapp-permissions`, SELinux neverallows, kernel/module ABI mismatches, and any prohibited Play Integrity / Tricky Store / RKP exploit additions.
- Strip/refuse diff generation if any changed path matches `SECRET_FILE_RE`.
- Format `timestamp_et` using `ZoneInfo("America/New_York")`.

- [ ] **Step 4: Run all cockpit and fast kit Python tests**

Run:
```bash
perl -e 'alarm 60; exec @ARGV' -- /bin/zsh -c '
  /bin/bash -n /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/cockpit-review.sh
  python3 -B -m unittest \
    /Users/densond/Developer/eos-cockpit/device-central/.agents/scripts/test_hooks.py \
    /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/sources/tests/test_eos_cockpit.py \
    /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/sources/tests/test_cockpit_review.py \
    /Users/densond/Developer/eos-cockpit/device-central/.agents/skills/expressive-os-platform-audit/scripts/test_check_boot_safety.py -v
'
```
Expected: `OK` across all suites.

- [ ] **Step 5: Commit Task 3 in `device-central`**

Run:
```bash
git -C /Users/densond/Developer/eos-cockpit/device-central add \
  expressiveos-cheetah/tools/cockpit_review.py \
  expressiveos-cheetah/tools/cockpit-review.sh \
  expressiveos-cheetah/sources/tests/test_cockpit_review.py
git -C /Users/densond/Developer/eos-cockpit/device-central commit -m "feat(cockpit): add automated two-model cross-review and plain-English scorecard"
```
Expected: Clean commit on `chore/vscode-multimodel-cockpit`.

---

### Task 4: Native VS Code Setup, Global Hook Activation, Disk Audit Report, and Live Cross-Review Smoke Test

**Files:**
- Modify: `/Users/densond/.gemini/config/hooks.json` (after backup to `hooks.json.bak-20261214`)
- Modify: `/Users/densond/.claude/settings.json` (after backup to `settings.json.bak-20261214`)
- Sync: `/Users/densond/Developer/ExpressiveOS/{AGENTS.md,GEMINI.md,.agents/}` (file contents only; zero Git mutations in pinned root)
- Create: `/Users/densond/Developer/ExpressiveOS-Cockpit.code-workspace`

**Interfaces:**
- Consumes: `hook-pre-tool.py --global-scope` (Task 1), `eos-cockpit.sh` (Task 2), `cockpit-review.sh` (Task 3).
- Produces: Live installed `Visual Studio Code.app` + extensions, active global hooks in both harnesses, populated `/Users/densond/Developer/eos-cockpit/` workspace, dry-run disk reclamation report for Daryl's approval, and a live Claude Code second-opinion scorecard on `chore/vscode-multimodel-cockpit` + Draft PR on `Denson9874-Device-Central`.

- [ ] **Step 1: Install native Apple Silicon VS Code and review/language extensions**

Run:
```bash
perl -e 'alarm 300; exec @ARGV' -- brew install --cask visual-studio-code
perl -e 'alarm 180; exec @ARGV' -- /bin/zsh -c '
  export PATH="/opt/homebrew/bin:/Applications/Visual Studio Code.app/Contents/Resources/app/bin:$PATH"
  code --version
  for ext in anthropic.claude-code eamodio.gitlens redhat.vscode-xml timonwong.shellcheck ms-python.python fwcd.kotlin; do
    code --install-extension "$ext" --force
  done
'
```
Expected: `code --version` prints arm64 version and all 6 extensions install cleanly.

- [ ] **Step 2: Initialize `eos-cockpit/`, generate `ExpressiveOS-Cockpit.code-workspace`, and run read-only `disk-audit`**

Run:
```bash
perl -e 'alarm 60; exec @ARGV' -- /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/eos-cockpit.sh init
perl -e 'alarm 60; exec @ARGV' -- /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/eos-cockpit.sh disk-audit
```
Expected: Creates `/Users/densond/Developer/ExpressiveOS-Cockpit.code-workspace` + `triage-docs/` symlinks and prints the exact byte/SHA dry-run report for Groups 1–3 vs Protected repos (do **not** run `disk-reclaim` until Daryl approves the printed groups).

- [ ] **Step 3: Mount lightweight crash-triage ROM forks (`manifest`, `vendor_expressiveos`, `packages_apps_Evolver`, `system_sepolicy`) and check free space before `frameworks_base`**

Run:
```bash
perl -e 'alarm 300; exec @ARGV' -- /bin/zsh -c '
  COCKPIT=/Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/eos-cockpit.sh
  "$COCKPIT" mount ExpressiveOS/manifest --branch expressiveos-2.0 --depth 50
  "$COCKPIT" mount ExpressiveOS/vendor_expressiveos --branch expressiveos-2.0 --depth 50
  "$COCKPIT" mount ExpressiveOS/packages_apps_Evolver --branch expressiveos-2.0 --depth 50
  "$COCKPIT" mount ExpressiveOS/system_sepolicy --branch expressiveos-2.0 --depth 50
  "$COCKPIT" status
'
```
Expected: All 4 forks mounted and registered in `ExpressiveOS-Cockpit.code-workspace` (`frameworks_base` ~2.3 GiB mounted right after Daryl approves Group 1 `build_output/` cleanup, or immediately if `df -h` shows >= 35 GiB free).

- [ ] **Step 4: Back up and wire global `PreToolUse` hooks in `~/.gemini/config/hooks.json` and `~/.claude/settings.json`, plus sync pinned-root rule files**

- Copy `~/.gemini/config/hooks.json` -> `~/.gemini/config/hooks.json.bak-20261214` and `~/.claude/settings.json` -> `~/.claude/settings.json.bak-20261214`.
- Copy the canonical `hook-pre-tool.py` to `~/.gemini/config/scripts/hook-pre-tool.py` (so global hooks never depend on a transient worktree path) AND sync `AGENTS.md`, `GEMINI.md`, and `.agents/` files into `/Users/densond/Developer/ExpressiveOS/` via `write_file`/`edit_file` (no Git commands in pinned root).
- Add `PreToolUse` calling `python3 -B /Users/densond/.gemini/config/scripts/hook-pre-tool.py --global-scope` to both `~/.gemini/config/hooks.json` and `~/.claude/settings.json`, and move `Bash(fastboot *)` from `permissions.allow` to `permissions.ask` in `~/.claude/settings.json` (without printing or altering any `env` secrets).
- Verify both JSON configs parse cleanly and pass a dry-run stdin pipe test.

- [ ] **Step 5: Run live end-to-end Two-Model Cross-Review (`cockpit-review.sh`) on `chore/vscode-multimodel-cockpit` and open Draft PR**

Run:
```bash
perl -e 'alarm 240; exec @ARGV' -- /Users/densond/Developer/eos-cockpit/device-central/expressiveos-cheetah/tools/cockpit-review.sh \
  --repo /Users/densond/Developer/eos-cockpit/device-central --base origin/main
```
Expected: Deterministic gates pass, `claude -p` completes independent review, `.reference/reports/latest-scorecard.md` and `latest-scorecard.json` are generated (`VERDICT: GO`), any blocker raised by Claude is fixed and re-verified, branch is pushed, and Draft PR is opened (`gh pr create --draft`) on `denson9874/Denson9874-Device-Central`.
