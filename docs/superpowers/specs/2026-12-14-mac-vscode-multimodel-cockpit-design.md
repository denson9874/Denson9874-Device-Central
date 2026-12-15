# Native macOS VS Code Multi-Model Verification Cockpit — Design

**Date:** 2026-12-14 (America/New_York)  
**Host:** Apple M1 Pro Mac (`16 GiB` RAM, `/System/Volumes/Data` currently `90%` full / `44 GiB` free)

> [!IMPORTANT]
> **Designed for a Product Owner, Not Manual Code-Diff Auditing:** You should not have to read 500-line Java/C++ diffs to catch Android framework bugs. In this design, **AI Model 1 + AI Model 2 (`Antigravity` + `Claude Code`) + automated boot/lint gates** cross-examine every code change automatically and produce a **1-page Plain-English Safety Scorecard** in VS Code. Manual prompts are reserved strictly for **irreversible real-world actions** (flashing your phone, publishing an OTA/release, deleting files, or posting to Telegram/XDA).

---

## 1. Intent and Why

Recent ExpressiveOS 2.0 builds suffered regressions that forced a return to stock alongside user reports on crashes and integrity features. Auditing this Mac revealed why mistakes slipped through:

1. **No automated second-opinion gate across harnesses:** Work has been scattered across 30+ nested clones in `rom_build/*` under an October `evolution/kodiak-port` root. Pinned-root [release-and-consent.md](file:///Users/densond/Developer/ExpressiveOS/.agents/rules/release-and-consent.md) accidentally lost `origin/main`'s 6-step **AVD & clean-boot gate**, and Claude Code ([settings.json](file:///Users/densond/.claude/settings.json)) had zero `PreToolUse` hooks (`hooks: []`) and `Bash(fastboot *)` auto-allowed.
2. **Low SSD headroom (`44 GiB` free / `90%` used):** `15 GiB` of old Nov 21–22 Unofficial test zips in `build_output/` plus ~4.7 GiB of already-merged triage clones crowd out local `eos_emu_arm64` emulator boot testing.
3. **Standing Project Stance (Daryl, Matt, and Loïc Aligned — Confirmed 2026-12-14):**
   - **No Play Integrity / RKP Exploit Support in ExpressiveOS:** Methods of passing Play Integrity, Tricky Store Keystore hooks, PIF spoofing, or RKP exploits are **not supported** in ExpressiveOS. Users who want those workarounds must seek external solutions on their own.
   - **100% Core Engineering Focus:** Stability, clean code, and **0 crashes on delivery** (including diagnosing and fixing real hardware/platform crashes such as the Pixel 11 `6.12.92` vs `6.12.81` WLAN watchdog black-screen resets, `PixelModemService` crashes, and cleanly retiring/preventing crashes in any legacy spoofing/keybox UI in a follow-up sprint once the cockpit is live).

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Install native Apple Silicon **VS Code** (`Visual Studio Code.app` + `code` CLI) on this M1 Pro Mac, paired with `Claude Code` (`anthropic.claude-code` + `/opt/homebrew/bin/claude`) alongside `Antigravity` (`Antigravity.app` / `Antigravity IDE.app` / `agy`).
- Set up a clean multi-root workspace (`/Users/densond/Developer/ExpressiveOS-Cockpit.code-workspace`) outside the dirty October root so VS Code shows only active repos and plain-English verification scorecards.
- Enforce **automated two-model adversarial review + deterministic boot-safety checks** via global path-scoped hooks in **both** `~/.gemini/config/hooks.json` and `~/.claude/settings.json` before any PR can be merged (`gh pr merge` blocked unless a fresh `VERDICT: GO` scorecard exists, and always blocked for manual approval on `expressiveos_ota`).
- Restore the M1 Pro **`eos_emu_arm64` off-device Android 17 boot gate** (`eos-emu-boot-gate.sh`) in `release-and-consent.md` so framework/SystemUI changes must boot crash-free in the emulator before touching physical phones.
- Safely reclaim `~18–20 GiB` of Mac disk space (strictly dry-run listed and gated on your explicit OK, preserving 100% of unpushed work).

### Non-Goals & Anti-Goals
- **Non-Goal:** Moving onto the 8 GiB RAM / 10th-Gen i5 Windows PC (rejected due to RAM swap-thrashing and loss of Apple Silicon `arm64` Android emulator acceleration).
- **Anti-Goal (Zero Data Loss):** Touching any of the 11 `rom_build/*` directories with unpushed commits, dirty `expressiveos-flasher`, `ExpressiveOS-keys-backup/`, or pinned-root triage notes ([HANDOFF.md](file:///Users/densond/Developer/ExpressiveOS/HANDOFF.md), [bugfix.md](file:///Users/densond/Developer/ExpressiveOS/bugfix.md), [COMMUNITY_TRIAGE.md](file:///Users/densond/Developer/ExpressiveOS/COMMUNITY_TRIAGE.md)).
- **Anti-Goal (No Rubber-Stamp Theater):** Dumping raw code diffs on you without an automated plain-English two-model verdict and test scorecard.
- **Anti-Goal (No Attestation Bypass):** Sourcing keyboxes or engineering Tricky Store / PIF attestation-bypass mechanisms.

---

## 3. Approaches Considered

| Approach | Summary | Trade-off / Verdict |
|:---|:---|:---|
| **A. Native M1 Pro Mac + VS Code Automated Multi-Model Cockpit** | Keep work on the 16 GiB M1 Pro Mac, install VS Code, create clean `eos-cockpit/` workspace, wire automated Antigravity + Claude cross-review scorecards + global hooks + `eos_emu_arm64` boot gate. | **Selected.** Keeps 16 GiB RAM + hardware `arm64` emulator crash gating and automates technical review across two independent models. |
| **B. Hybrid Windows VS Code `Remote - SSH` to Mac** | Sit at Windows PC monitor/keyboard while remoting into the M1 Pro Mac. | Unnecessary extra network hop since you prefer working directly on the Mac. |
| **C. Full Migration to 8 GiB i5 Windows PC** | Move repos, keys, and WSL2/VS Code onto the Windows PC. | **Rejected.** 8 GiB RAM swap-thrashes under Windows + WSL2 + VS Code + Gradle, and `x86_64` loses `eos_emu_arm64` hardware boot testing. |

---

## 4. Architecture & How It Works Day-to-Day

```mermaid
flowchart LR
    A["Model 1 writes fix on feature branch"] --> B["cockpit-review.sh runs fast checks\n(check-boot-safety, lint, unit tests)"]
    B --> C["Model 2 (Claude / Antigravity)\nruns independent adversarial audit"]
    C --> D{"Both models + tests\nsay VERDICT: GO?"}
    D -- "No" --> A
    D -- "Yes" --> E["Plain-English Scorecard opened in VS Code\n(What changed, what passed, risks)"]
    E --> F["Component PR allowed to merge;\nEmulator / Build / Phone Flash still waits for Daryl's Go"]
```

### 4.1 VS Code & Plain-English Scorecard Experience
- **Installed via Homebrew:** `Visual Studio Code.app` + `code` CLI + lightweight extensions (`anthropic.claude-code`, `eamodio.gitlens` with auto-background blame disabled on huge AOSP repos to prevent Cato VPN hangs, `redhat.vscode-xml`, `timonwong.shellcheck`, `ms-python.python`, `fwcd.kotlin`).
- **Plain-English Scorecard (`.reference/reports/latest-scorecard.md`):** Every time `cockpit-review.sh` runs (via agent or VS Code `Cmd+Shift+B`), it generates a short, non-jargon card at the top of the report:
  1. **What problem this fixes** (1–2 plain sentences).
  2. **Blast radius** (which app/partition changes and what could break if wrong).
  3. **Automated Gate Results** (`Boot-Safety Static Check`, `Unit/Robolectric Tests`, `Manifest/XML Lint`).
  4. **Independent Second-Model Verdict** (`Claude Code` auditing `Antigravity`'s diff, or vice versa: `VERDICT: GO` or `VERDICT: NO-GO` with plain-English reasons).

### 4.2 Clean Multi-Root Workspace (`/Users/densond/Developer/eos-cockpit/`)
- `/Users/densond/Developer/ExpressiveOS-Cockpit.code-workspace` mounts clean folders with zero October untracked clutter:
  1. `device-central` — clean worktree of `Denson9874-Device-Central` off `origin/main`.
  2. `ExpressiveLauncher` — existing `/Users/densond/Developer/ExpressiveLauncher`.
  3. `forks/manifest` — `ExpressiveOS/manifest` (`expressiveos-2.0`).
  4. `forks/frameworks_base` — full working tree, shallow history (`--depth 50 --single-branch -b expressiveos-2.0`, `~2.3 GiB` on disk — Builder Call: avoids `sparse-checkout` search blind spots AND avoids `--filter=blob:none` serial promisor-fetch hangs over Cato VPN).
  5. `forks/vendor_expressiveos`, `forks/packages_apps_Evolver`, `forks/system_sepolicy` — clean `expressiveos-2.0` checkouts.
  6. `triage-docs` — symlink folder exposing `HANDOFF.md`, `bugfix.md`, and `COMMUNITY_TRIAGE.md` in VS Code with Git indexing disabled on the pinned root.
- Helper `expressiveos-cheetah/tools/eos-cockpit.sh` provides `mount <org/repo>`, `deepen <repo>`, and `status` (reporting dirty/unpushed state across all cockpit and legacy `rom_build/` folders).

### 4.3 Global Two-Harness Guardrails (`Antigravity` + `Claude Code`)
- **Builder Call (adapted to your workflow):** Install a shared dual-protocol `PreToolUse` adapter wired into **both** `~/.gemini/config/hooks.json` and `~/.claude/settings.json` (path-scoped to `~/Developer/{eos-cockpit,ExpressiveOS*,ExpressiveLauncher}` so shared `ExpressiveOS/*` forks stay free of local `.agents/` files):
  - **Hard Blocks (`deny`):** Mutating pinned root `/Users/densond/Developer/ExpressiveOS`, committing directly onto `main` or `expressiveos-2.0` (forces topic branches), reading/staging secrets (`keybox.xml`, `*.pk8`, `*.jks`, `.env`), running test/SSH/ADB-wait commands without an outer timeout, or merging a PR when `.reference/reports/latest-scorecard.json` does not have a matching commit-SHA `VERDICT: GO` from the second model.
  - **Always Ask Daryl (`ask` / `force_ask`):** `fastboot flash/update/erase` (tightening `~/.claude/settings.json`'s `Bash(fastboot *)` auto-allow, with a pre-edit backup saved), `expressiveos_ota` live feed merges, `eos-pack.sh --upload/--testers`, `eos-ota.sh --upload`, `cf/wrangler deploy`, `server-cleanup`, and any XDA/Telegram post.
- **Synced Rules:** Reconcile `AGENTS.md`, `CLAUDE.md`, `GEMINI.md`, `.github/copilot-instructions.md`, and `.agents/rules/release-and-consent.md` (restoring the 6-step `eos-image-audit.py` + `eos_emu_arm64` boot gate alongside symmetric peer-maintainer governance) on `Denson9874-Device-Central` and mirror to the pinned root.

### 4.4 Consent-Gated Disk Reclamation (`~18–20 GiB` Recovery)
Run a dry-run audit first (before cloning `frameworks_base`), printing exact paths, sizes, and Git reachability proofs, then wait for your explicit OK on:
- **Group 1 (`~15.0 GiB`):** Stale Nov 21–22 Unofficial test zips/images in `/Users/densond/Developer/ExpressiveOS/build_output/`.
- **Group 2 (`~3.3 GiB`):** Clean (`dirty=0`), already-merged `el-triage-*` clones.
- **Group 3 (`~1.4 GiB`):** Clean (`dirty=0`), already-merged `rom_build/kit-*` worktrees.
- *(All 11 unpushed `rom_build/*` clones, dirty `expressiveos-flasher`, and `ExpressiveOS-keys-backup/` are strictly excluded from cleanup.)*

---

## 5. What Is Left to the Builder
- Exact JSON translation layer between Antigravity `PreToolUse` stdin/stdout and Claude Code `PreToolUse` hook exit/JSON format (covered by automated unit tests in `test_hooks.py`).
- VS Code `.code-workspace` watcher/search exclusions (`**/out/**`, `**/build/**`, `**/node_modules/**`) so CPU/RAM usage stays minimal.
