# Learning Proposal: <Short Title>

- **Date (ET):** YYYY-MM-DD HH:MM ET
- **Trigger:** <Double failure | Workaround discovered | User correction>
- **Persistence Tier:** <Hook | Rule (glob / model_decision / always_on) | Skill>
- **Target Scope:** <Track A: main PR | Track B: local root | Track C: global ~/.gemini/config/>
- **Action:** <Update existing `<path>` | Create new `<path>`>

## 1. Direct Evidence & Root Cause
- **Observed Failure / Correction:** `<exact command / log / user instruction>`
- **Root Cause:** <1–2 sentences separating root cause from symptom>

## 2. Proposed Diffs
```diff
--- a/<path>
+++ b/<path>
@@ ... @@
```

## 3. Verification Test
```bash
<exact timeout-wrapped command verifying the fix/guardrail works>
```

## 4. Approval
Reply **Approve** to apply, or comment inline to adjust tier, scope, or wording.
