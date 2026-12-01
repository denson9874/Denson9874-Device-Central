#!/usr/bin/env python3
"""Antigravity PreInvocation feedback relay & Stop completion gate (loop-safe)."""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import re
import sys
import tempfile
from pathlib import Path

POST_EDIT_MOD_PATH = Path(__file__).resolve().parent / "hook-post-edit.py"


def load_verifier():
    spec = importlib.util.spec_from_file_location("hook_post_edit", POST_EDIT_MOD_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.verify_file


def state_paths(conv_id: str) -> tuple[Path, Path]:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", conv_id or "default")[:64]
    base = Path(tempfile.gettempdir()) / f"agy-verify-{safe}"
    return base.with_suffix(".json"), base.with_suffix(".lock")


def handle_pre_invocation(conv_id: str) -> dict:
    st_path, lk_path = state_paths(conv_id)
    if not st_path.is_file():
        return {}
    messages: list[str] = []
    with open(lk_path, "w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            state = json.loads(st_path.read_text(encoding="utf-8"))
            files = state.get("files") or {}
            changed = False
            for fpath, info in sorted(files.items()):
                if info.get("status") == "fail" and info.get("digest") != info.get("surfaced_digest"):
                    messages.append(f"- {fpath}: {info.get('detail', '')}")
                    info["surfaced_digest"] = info.get("digest", "")
                    changed = True
            if changed:
                tmp = st_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
                os.replace(tmp, st_path)
        except Exception:
            return {}
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    if not messages:
        return {}
    body = "[AUTO-VERIFY FAIL] Incremental checks failed on recently edited files. Fix before finishing:\n" + "\n".join(messages)
    return {"injectSteps": [{"systemMessage": {"systemMessage": body}}]}


def handle_stop(data: dict) -> dict:
    if (
        data.get("terminationReason") != "NO_TOOL_CALL"
        or data.get("continuationActive") is True
        or data.get("fullyIdle") is False
    ):
        return {"decision": "stop"}

    conv_id = data.get("conversationId") or "default"
    st_path, lk_path = state_paths(conv_id)
    if not st_path.is_file():
        return {"decision": "stop"}

    remaining: list[str] = []
    with open(lk_path, "w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            state = json.loads(st_path.read_text(encoding="utf-8"))
            files = state.get("files") or {}
            if not files:
                st_path.unlink(missing_ok=True)
                return {"decision": "stop"}
            verify_file = load_verifier()
            for fpath in sorted(list(files.keys())):
                status, detail = verify_file(Path(fpath))
                if status == "fail":
                    remaining.append(f"- {fpath}: {detail}")
                else:
                    files.pop(fpath, None)
            if not remaining:
                st_path.unlink(missing_ok=True)
            else:
                tmp = st_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
                os.replace(tmp, st_path)
        except Exception:
            return {"decision": "stop"}
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    if remaining:
        return {
            "decision": "continue",
            "reason": "Unresolved static verification errors remain in modified files:\n" + "\n".join(remaining),
        }
    return {"decision": "stop"}


def main() -> int:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        sys.stdout.write("{}\n")
        return 0
    event = data.get("hookEventName") or ""
    if event == "PreInvocation":
        out = handle_pre_invocation(data.get("conversationId") or "default")
    elif event == "Stop":
        out = handle_stop(data)
    else:
        out = {}
    sys.stdout.write(json.dumps(out) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
