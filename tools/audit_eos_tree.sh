#!/usr/bin/env bash
# Pre-build deterministic security & policy auditor for ExpressiveOS ROM forks.
# macOS Bash 3.2 and Ubuntu Linux compatible.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd -P)"
RULES_FILE="${REPO_ROOT}/.opengrep/expressive-security.yaml"
BETTERLEAKS_CFG="${REPO_ROOT}/.betterleaks.toml"
BOOT_SAFETY="${REPO_ROOT}/.agents/skills/expressive-os-platform-audit/scripts/check-boot-safety.py"

TARGET="${1:-.}"
if [ ! -e "$TARGET" ]; then
  echo "Target path does not exist: $TARGET" >&2
  exit 2
fi

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
FAILURES=0

echo "=== ExpressiveOS Tree Audit: ${TARGET} ==="
TZ=America/New_York date

if command -v opengrep >/dev/null 2>&1 && [ -f "$RULES_FILE" ]; then
  echo "[1/4] Opengrep custom ExpressiveOS security rules"
  if ! perl -e 'alarm 120; exec @ARGV' -- opengrep scan --config "$RULES_FILE" --error "$TARGET"; then
    FAILURES=$((FAILURES + 1))
  fi
else
  echo "[1/4] Opengrep skipped (binary or rules missing)"
fi

if command -v betterleaks >/dev/null 2>&1 && [ -f "$BETTERLEAKS_CFG" ]; then
  echo "[2/4] Betterleaks v2 secret scan (filesystem)"
  if ! perl -e 'alarm 120; exec @ARGV' -- betterleaks fs --config "$BETTERLEAKS_CFG" --no-color "$TARGET"; then
    FAILURES=$((FAILURES + 1))
  fi
else
  echo "[2/4] Betterleaks skipped (binary or config missing)"
fi

if [ -f "$BOOT_SAFETY" ]; then
  echo "[3/4] ExpressiveOS Android 17 boot-safety static gate"
  if ! perl -e 'alarm 120; exec @ARGV' -- python3 -B "$BOOT_SAFETY" "$TARGET"; then
    FAILURES=$((FAILURES + 1))
  fi
fi

if command -v selint >/dev/null 2>&1; then
  if find "$TARGET" -maxdepth 4 -name '*.te' -print -quit 2>/dev/null | grep -q .; then
    echo "[4/4] SELint policy check"
    if ! perl -e 'alarm 120; exec @ARGV' -- selint -s -r -F -l W "$TARGET"; then
      FAILURES=$((FAILURES + 1))
    fi
  else
    echo "[4/4] SELint skipped (no .te files under ${TARGET})"
  fi
else
  echo "[4/4] SELint skipped (Linux build-host tool not installed locally)"
fi

if [ "$FAILURES" -ne 0 ]; then
  echo "AUDIT_EOS_TREE=FAIL (${FAILURES} gate(s) failed)" >&2
  exit 1
fi
echo "AUDIT_EOS_TREE=OK"
