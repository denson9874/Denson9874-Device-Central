---
trigger: glob
globs: "**/expressiveos-cheetah/**/*.sh, **/expressiveos-cheetah/**/*.py, **/expressiveos-cheetah/**/*.conf, **/.github/workflows/*.yml, **/tools/build_speed/**"
description: Rules for ExpressiveOS build-kit scripts, macOS vs Linux test constraints, manifest linting, and CI workflows.
---

# ExpressiveOS Build Kit & CI Rules
- Run `/bin/bash -n <file>` on edited `.sh` files and `python3 -B` AST parsing on `.py` files (never leave `__pycache__/` in worktrees).
- **Do not run** `expressiveos-cheetah/tools/tests/*.sh` or `expressiveos-cheetah/sources/tests/run.sh` locally on macOS (they require GNU `sed -i`, `stat -c`, Bash 4+ `mapfile`, `tmux`, `flock`, `runuser`). Verify them via GitHub Actions `kit-tests.yml` or on Linux (`voltage-build`) as a non-root user.
- Parse `payload_properties.txt` with `sed -n 's/^FILE_HASH=//p'` (never `awk -F=`, which strips base64 `=` padding).
- Pass `</dev/null` to every `adb shell` invocation inside shell loops or heredocs.
- Apply kit patches from repo root using `git apply --directory=expressiveos-cheetah` (never bare `git apply` inside `expressiveos-cheetah/`).
- Every device check or release-note update must pass for all 6 phones (`cheetah`, `husky`, `kodiak`, `grizzly`, `cubs`, `yogi`) within the 200-line Updater cap.
- `test_update_aosp.py` takes ~35s (use `alarm 60`); `test_flasher_publish.py` takes ~46s (use `alarm 120`).
- When bumping `expressiveos-cheetah/launcher/launcher.conf`, verify `fetch-launcher.sh --out` on Linux (`LAUNCHER_FETCH=OK`), stage the verified APK in gitignored `<worktree>/.reference/<EL_FILE>` so `git status --porcelain` stays clean while sandboxed `cockpit-review.sh` can inspect it offline, and note `LAUNCHER_FETCH=OK` + any 4096-byte `apksigner` size-alignment invariant in a `#` comment above `EL_SIZE`.
