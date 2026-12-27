#!/usr/bin/env bash
# Install or remove the ExpressiveOS PR Reviewer macOS LaunchAgent.
# Defaults to headless `agy` Gemini (`--provider agy-gemini`, `gemini-4-carbon-high`).
# macOS Bash 3.2 compatible.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PROVIDER="agy-gemini"
MODEL="gemini-4-carbon-high"
INTERVAL="180"
UNINSTALL=0
PLIST_DEST="$HOME/Library/LaunchAgents/org.expressiveos.pr-reviewer.plist"

usage() {
  cat <<'EOF'
Usage: install-launchd.sh [options]
  --provider <agy-gemini|mlx|gemini-free>  LLM provider (default: agy-gemini)
  --model <model-id>                       Model ID (default: gemini-4-carbon-high)
  --interval <seconds>                     Poll interval in seconds (default: 180)
  --uninstall                              Unload and remove LaunchAgent plist
  -h, --help                               Show help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --provider)
      PROVIDER="$2"
      shift 2
      ;;
    --model)
      MODEL="$2"
      shift 2
      ;;
    --interval)
      INTERVAL="$2"
      shift 2
      ;;
    --uninstall)
      UNINSTALL=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [ "$UNINSTALL" -eq 1 ]; then
  if [ -f "$PLIST_DEST" ]; then
    launchctl bootout "gui/$(id -u)" "$PLIST_DEST" 2>/dev/null || true
    rm -f "$PLIST_DEST"
    echo "Removed $PLIST_DEST"
  else
    echo "LaunchAgent not installed at $PLIST_DEST"
  fi
  exit 0
fi

command -v gh >/dev/null 2>&1 || { echo "gh CLI is required (brew install gh)" >&2; exit 1; }
if [ "$PROVIDER" = "agy-gemini" ] && [ ! -x "$HOME/.local/bin/agy" ]; then
  echo "Warning: $HOME/.local/bin/agy not found or not executable; install Antigravity CLI first." >&2
fi

mkdir -p "$HOME/.local/bin" "$HOME/Library/LaunchAgents" "$HOME/.cache/eos-pr-review"
ln -sf "${SCRIPT_DIR}/eos-pr-review" "$HOME/.local/bin/eos-pr-review"
chmod +x "${SCRIPT_DIR}/eos-pr-review" "${SCRIPT_DIR}/eos_pr_review.py"

python3 -B - "$SCRIPT_DIR/org.expressiveos.pr-reviewer.plist.tmpl" "$PLIST_DEST" "$HOME" "$PROVIDER" "$MODEL" "$INTERVAL" <<'PY'
import pathlib, sys
tmpl, dest, home, provider, model, interval = sys.argv[1:7]
text = pathlib.Path(tmpl).read_text(encoding="utf-8")
text = (
    text.replace("__HOME__", home)
    .replace("__PROVIDER__", provider)
    .replace("__MODEL__", model)
    .replace("<string>180</string>", f"<string>{interval}</string>", 1)
)
pathlib.Path(dest).write_text(text, encoding="utf-8")
PY

launchctl bootout "gui/$(id -u)" "$PLIST_DEST" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST_DEST"
echo "Installed & started LaunchAgent: $PLIST_DEST (provider=${PROVIDER}, model=${MODEL}, interval=${INTERVAL}s)"
