#!/usr/bin/env bash
# ExpressiveOS VS Code Multi-Model Cockpit workspace & safe disk-audit CLI.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
exec python3 -B "${SCRIPT_DIR}/eos_cockpit_lib.py" "$@"
