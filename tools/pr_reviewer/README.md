# ExpressiveOS AI PR & Stability Reviewer (`eos-pr-review`)

Runs automated PR and unified-diff reviews paired with ExpressiveOS's deterministic Android 17 stability checks (`check-boot-safety.py`, XML well-formedness, secret-file hygiene, and org-specific checklists) across all repositories in:

- `ExpressiveOS` (excluding `ExpressiveOS/blobs`)
- `ExpressiveOS-Devices`
- `ExpressiveOS-ASB`
- `denson9874/Denson9874-Device-Central`
- `denson9874/ExpressiveLauncher`
- `denson9874/expressiveos_ota`

Defaults to **headless `agy` Gemini** (`--provider agy-gemini`, default model `gemini-4-carbon-low` for fast ~25s multi-chunk reviews; pass `--agy-model gemini-4-carbon-high` for deep audits) using Daryl's Google AI Ultra Antigravity session — zero standalone `GEMINI_API_KEY`, zero local MLX RAM overhead, works on both public and private repos, pre-splits large diffs into `<=38 KB` / `<=680`-line bundle chunks, runs `agy` from an isolated `/tmp` CWD (`--sandbox --dangerously-skip-permissions --disable-slash-commands --add-dir <bundle> --output-format stream-json --print-timeout <Ns> -p=...`), and updates a single persistent PR comment (`<!-- eos-pr-review-gemini -->`) with zero broken Mermaid diagrams.

Opt-in local `--provider mlx` (`mlx_lm.server` + The-PR-Agent `v0.51.0`) and public-only `--provider gemini-free` remain available as fallbacks.

## Setup & Health Check

```bash
# Link ~/.local/bin/eos-pr-review and install optional LaunchAgent watcher (agy-gemini default)
tools/pr_reviewer/install-launchd.sh

# Verify headless agy Gemini (runs a fast 1-token GEMINI_OK smoke test)
eos-pr-review doctor
```

## Usage

```bash
# Review a single Draft/Open PR (creates/updates single <!-- eos-pr-review-gemini --> bot comment)
eos-pr-review https://github.com/ExpressiveOS-Devices/device_google_husky/pull/12

# Dry-run a PR review to ~/.cache/eos-pr-review/dry-run/<owner>__<repo>__<num>.md without posting
eos-pr-review --dry-run https://github.com/ExpressiveOS/frameworks_base/pull/42

# Review every unreviewed/updated open & Draft PR across all Expressive orgs + Device Central
eos-pr-review --all-open

# Review a local unified diff before pushing a branch (never posts to GitHub)
git diff origin/main > /tmp/my.patch
eos-pr-review --diff-file /tmp/my.patch --profile expressiveos

# Override Gemini model via --agy-model or --model (e.g. high-reasoning deep audit)
eos-pr-review --agy-model gemini-4-carbon-high --dry-run https://github.com/ExpressiveOS/packages_apps_Settings/pull/19

# Opt-in local M1 Pro MLX + PR-Agent fallback (requires setup-mlx-reviewer.sh + mlx-lm)
eos-pr-review --provider mlx --model 7b https://github.com/ExpressiveOS/packages_apps_Settings/pull/19

# Opt-in $0 Google AI Studio free-tier fallback (public repos only)
GEMINI_API_KEY=... eos-pr-review --provider gemini-free https://github.com/ExpressiveOS/frameworks_base/pull/42
```

> Private repositories are allowed for `--provider agy-gemini` (Google AI Ultra session) and `--provider mlx`, and remain automatically blocked for `--provider gemini-free`.

## Background Watcher (`launchd`)

Polls open/Draft PRs every 3 minutes while your Mac is awake and deduplicates by `(repo, pr_number, head_sha)`:

```bash
# Install and start (runs: eos-pr-review --watch --provider agy-gemini --model gemini-4-carbon-low --interval 180)
tools/pr_reviewer/install-launchd.sh

# Stop and remove
tools/pr_reviewer/install-launchd.sh --uninstall
```
