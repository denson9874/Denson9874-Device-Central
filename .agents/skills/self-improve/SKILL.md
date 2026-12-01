---
name: self-improve
description: Captures recurring build/test failures, non-obvious CLI or OS workarounds, and user corrections into durable Antigravity hooks, rules, or skills via an approval-gated learning_proposal.md artifact compatible with /learn. Activate automatically whenever verification fails twice for the same root cause, a workaround is discovered, or the user corrects an agent assumption.
---

# Closed-Loop Self-Improvement Protocol

Use this skill to turn session friction into permanent, zero-regression workspace behavior without bloating always-on context.

## Activation Triggers
1. A compilation, typecheck, lint, or test command fails **twice** for the same underlying cause.
2. A non-obvious CLI flag, environment requirement, macOS/Linux delta, or tool conflict is discovered.
3. The user corrects an assumption, workflow order, or policy boundary.
4. The user invokes `/self-improve` or `/learn`.

## 5-Step Protocol (Never Edit `.agents/` Before Human Approval)

### Step 1 — Isolate Root Cause vs. Symptom
- Quote exact direct evidence (command, exit code, file:line, error text).
- Distinguish **root cause** (e.g., `tsconfig.worker.json` requires `.cloudflare/types` from `cf workers types`) from **symptom** (e.g., `TS2304: Cannot find name 'R2Bucket'`).
- If the incident was a one-off typo with no reusable lesson, stop and say so.

### Step 2 — Select the Minimum Effective Persistence Tier
Pick the **highest-determinism, lowest-token** tier that solves the root cause:

| Tier | Target Location | When to Choose | Token Cost |
| :--- | :--- | :--- | :---: |
| **1. Hook** | `.agents/hooks.json` + `.agents/scripts/` | Deterministically machine-detectable command, path, syntax, or static-analysis check (`PreToolUse`/`PostToolUse`/`Stop`). | `0` tokens/turn |
| **2. Rule** | `.agents/rules/<domain>.md` (`glob` / `model_decision`) or `AGENTS.md` | Short constraint, invariant, or prohibition that cannot be checked purely by regex/AST. Use `glob` or `model_decision` first; add to `AGENTS.md` **only** if universal across every task. | `0`–low |
| **3. Skill** | `.agents/skills/<name>/SKILL.md` (+ `scripts/`, `resources/`) | Multi-step runbook, command sequence, or troubleshooting procedure. | On-demand |

### Step 3 — Deduplicate & Check Rollout Track
- Inspect existing `AGENTS.md`, `.agents/rules/*.md`, `.agents/hooks.json`, and `.agents/skills/*/SKILL.md` first. **Prefer updating an existing file over creating a new one.**
- Validate frontmatter against Antigravity schema (`trigger: glob | model_decision | always_on | manual`, quoted comma-separated `globs`, no brace expansion, `hooks.json` top-level named keys, flat `.agents/rules/*.md`).
- Assign the proper scope:
  - **Track A (`origin/main` Draft PR via clean worktree):** Shareable across all ExpressiveOS worktrees & CI.
  - **Track B (local pinned root):** Only if specific to Daryl's local `~/Developer/ExpressiveOS` triage tree.
  - **Track C (`~/.gemini/config/`):** Only if valid across *all* projects (`ExpressiveOS`, `ExpressiveLauncher`, `Sermon App`).

### Step 4 — Draft `learning_proposal.md` Artifact (Compatible with `/learn`)
Create a `learning_proposal.md` artifact using [resources/learning-proposal-template.md](./resources/learning-proposal-template.md) with `UserFacing: true` and `RequestFeedback: true` containing:
- Trigger & direct evidence
- Root cause vs. symptom
- Tier & scope justification
- Exact unified diffs (ready to apply verbatim)
- Verification command proving the new hook/rule/skill catches the failure mode

### Step 5 — Wait for Approval, Apply, Verify
- Stop after presenting `learning_proposal.md`.
- Only after explicit approval, apply the diffs, run the verification test, and confirm zero regressions.
