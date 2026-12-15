#!/usr/bin/env bash
# ExpressiveOS Two-Model Cross-Review & Plain-English Owner Scorecard CLI.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
exec python3 -B "${SCRIPT_DIR}/cockpit_review.py" "$@"
