#!/usr/bin/env bash
# Setup script for zero-cost M1 Pro MLX + The-PR-Agent (v0.51.0) reviewer.
# macOS Bash 3.2 compatible.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
VENV_DIR="${EOS_PR_AGENT_VENV:-$HOME/.local/share/eos-pr-agent/.venv}"
PR_AGENT_TAG="${EOS_PR_AGENT_TAG:-v0.51.0}"
PROVIDER="agy-gemini"
MODEL_PRESET=""
INSTALL_LAUNCHD=0
UNINSTALL_LAUNCHD=0
SKIP_MODEL=0
PLIST_DEST="$HOME/Library/LaunchAgents/org.expressiveos.pr-reviewer.plist"

usage() {
  cat <<'EOF'
Usage: setup-mlx-reviewer.sh [options]
  --provider <agy-gemini|mlx>  LaunchAgent provider (default: agy-gemini)
  --model <model|7b|14b>       Model to warm/configure (default: gemini-4-carbon-high or 7b for mlx)
  --skip-model                 Skip pre-downloading MLX model weights
  --install-launchd            Install optional macOS LaunchAgent watcher
  --uninstall-launchd          Unload and remove macOS LaunchAgent watcher
  -h, --help                   Show help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --provider)
      PROVIDER="$2"
      shift 2
      ;;
    --model)
      MODEL_PRESET="$2"
      shift 2
      ;;
    --skip-model)
      SKIP_MODEL=1
      shift
      ;;
    --install-launchd)
      INSTALL_LAUNCHD=1
      shift
      ;;
    --uninstall-launchd)
      UNINSTALL_LAUNCHD=1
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

if [ "$UNINSTALL_LAUNCHD" -eq 1 ]; then
  if [ -f "$PLIST_DEST" ]; then
    launchctl bootout "gui/$(id -u)" "$PLIST_DEST" 2>/dev/null || true
    rm -f "$PLIST_DEST"
    echo "Removed $PLIST_DEST"
  else
    echo "LaunchAgent not installed at $PLIST_DEST"
  fi
  exit 0
fi

command -v uv >/dev/null 2>&1 || { echo "uv is required (brew install uv)" >&2; exit 1; }
command -v gh >/dev/null 2>&1 || { echo "gh CLI is required (brew install gh)" >&2; exit 1; }

mkdir -p "$(dirname "$VENV_DIR")" "$HOME/.local/bin"
echo "[1/3] Installing The-PR-Agent/pr-agent@${PR_AGENT_TAG} into ${VENV_DIR}"
uv venv --python 3.12 --allow-existing "$VENV_DIR"
uv pip install --python "${VENV_DIR}/bin/python" \
  "pr-agent[github] @ git+https://github.com/The-PR-Agent/pr-agent.git@${PR_AGENT_TAG}"

ln -sf "${SCRIPT_DIR}/eos-pr-review" "$HOME/.local/bin/eos-pr-review"
chmod +x "${SCRIPT_DIR}/eos-pr-review" "${SCRIPT_DIR}/eos_pr_review.py"
echo "[2/3] Linked $HOME/.local/bin/eos-pr-review -> ${SCRIPT_DIR}/eos-pr-review"

if [ "$SKIP_MODEL" -eq 0 ]; then
  MLX_PRESET="${MODEL_PRESET:-7b}"
  case "$MLX_PRESET" in
    7b) MODEL_ID="mlx-community/Qwen2.5-Coder-7B-Instruct-4bit" ;;
    14b) MODEL_ID="mlx-community/Qwen2.5-Coder-14B-Instruct-4bit" ;;
    *) MODEL_ID="$MLX_PRESET" ;;
  esac
  MLX_BIN="${HOME}/.local/bin/mlx_lm.server"
  if [ ! -x "$MLX_BIN" ]; then
    echo "Warning: $MLX_BIN not found; install mlx-lm to use local MLX mode." >&2
  else
    MLX_PY="$(head -n 1 "$MLX_BIN" | sed 's/^#!//')"
    echo "[3/3] Warming MLX weights: ${MODEL_ID}"
    "$MLX_PY" -c "from huggingface_hub import snapshot_download; print('MODEL_READY:', snapshot_download('${MODEL_ID}'))"
  fi
fi

if [ "$INSTALL_LAUNCHD" -eq 1 ]; then
  if [ -n "$MODEL_PRESET" ]; then
    LAUNCHD_MODEL="$MODEL_PRESET"
  elif [ "$PROVIDER" = "mlx" ]; then
    LAUNCHD_MODEL="7b"
  else
    LAUNCHD_MODEL="gemini-4-carbon-high"
  fi
  "${SCRIPT_DIR}/install-launchd.sh" --provider "$PROVIDER" --model "$LAUNCHD_MODEL"
fi

echo "Done. Run: eos-pr-review doctor"
