# ExpressiveOS Workspace Instructions

Global engineering rigor, mandatory test timeouts, and `voltage-build` SSH fallback rules are inherited from `~/.gemini/config/GEMINI.md` (not duplicated here).

Repository invariants, worktree boundaries, verification commands, and tool policies live in:
- `AGENTS.md` (always-on operational invariants)
- `.agents/rules/*.md` (scoped `glob` / `model_decision` rules)
- `.agents/hooks.json` (deterministic `PreToolUse` / `PostToolUse` / `Stop` guardrails)
