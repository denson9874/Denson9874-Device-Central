# ExpressiveOS Zero-Cost AI PR & Stability Reviewer (M1 Pro MLX + PR-Agent OSS)

Runs **The-PR-Agent/pr-agent (`v0.51.0`)** locally on Apple Silicon MLX (`mlx_lm.server`) paired with ExpressiveOS's deterministic Android 17 stability checks (`check-boot-safety.py`, XML well-formedness, secret-file hygiene, and `extra_risky_shapes`) across all repositories in:

- `ExpressiveOS` (excluding `ExpressiveOS/blobs`)
- `ExpressiveOS-Devices`
- `ExpressiveOS-ASB`
- `denson9874/Denson9874-Device-Central`
- `denson9874/ExpressiveLauncher`
- `denson9874/expressiveos_ota`

Zero paid LLM subscriptions, zero cloud hosting, zero inbound ports, and zero `.github/workflows/*.yml` files polluting upstream AOSP/ASB forks.

## Setup

```bash
# Install PR-Agent v0.51.0 venv, link ~/.local/bin/eos-pr-review, and warm Qwen2.5-Coder-7B-4bit (~4.5 GB)
tools/pr_reviewer/setup-mlx-reviewer.sh

# Verify MLX + PR-Agent handshake
eos-pr-review doctor
```

## Usage

```bash
# Review a single Draft/Open PR (posts /describe Mermaid walkthrough + inline /review with committable fixes)
eos-pr-review https://github.com/ExpressiveOS-Devices/device_google_husky/pull/12

# Dry-run a PR review to local Markdown without posting to GitHub
eos-pr-review --dry-run https://github.com/ExpressiveOS/frameworks_base/pull/42

# Review every unreviewed/updated open & Draft PR across all Expressive orgs + Device Central
eos-pr-review --all-open

# Review a local unified diff before pushing a branch
git diff origin/main > /tmp/my.patch
eos-pr-review --diff-file /tmp/my.patch --profile expressiveos

# Switch to 14B MLX model when you have more RAM headroom
eos-pr-review --model 14b https://github.com/ExpressiveOS/packages_apps_Settings/pull/19

# Optional $0 Google AI Studio free-tier fallback for huge public-repo diffs (>32k tokens)
GEMINI_API_KEY=... eos-pr-review --provider gemini-free https://github.com/ExpressiveOS/frameworks_base/pull/42
```

> Private repositories are automatically blocked from `--provider gemini-free` so private code never leaves your Mac.

## Optional Background Watcher (`launchd`)

Polls open/Draft PRs every 3 minutes while your Mac is awake, deduplicates by `(repo, pr_number, head_sha)`, and unloads `mlx_lm.server` after 10 minutes of inactivity to free unified RAM:

```bash
# Install and start
tools/pr_reviewer/setup-mlx-reviewer.sh --skip-model --install-launchd

# Stop and remove
tools/pr_reviewer/setup-mlx-reviewer.sh --uninstall-launchd
```
