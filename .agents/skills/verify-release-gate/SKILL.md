---
name: verify-release-gate
description: Runs the deterministic shift-left bug-finding suite (Betterleaks v2, Opengrep, OSV-Scanner, ShellCheck, unit tests) and optional local MLX PR-Agent scorecard in at most 2 passes. Do not use for flashing hardware or uploading OTAs.
---

# Verify Release Gate Skill

1. Run `TZ=America/New_York date` and execute `./scripts/verify-all.sh` (pass `--mlx` to also invoke the local M1 Pro MLX scorecard).
2. If Pass 1 exits `0`, report First-Pass Green with measured exit codes and `.reference/reports/verify-latest.log`.
3. If Pass 1 fails, compress failure output from `.reference/reports/verify-latest.log` into a <=25-line Telemetry Brief (via `@release-auditor`), fix production code (via `@carbon-implementer` with `QA_LOCK_TESTS=1` so test assertions cannot be weakened), and re-run `./scripts/verify-all.sh` once (Pass 2).
4. If Pass 2 still fails, stop immediately — never run a 3rd blind retry loop — and escalate to `/boost` (for concurrency/race bugs) or present measured diagnostics to Daryl.
