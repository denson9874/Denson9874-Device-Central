#!/usr/bin/env python3
"""Antigravity PostToolUse sub-second incremental verifier (lock-safe; outputs `{}`)."""

from __future__ import annotations

import ast
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

AGENTS_DIR = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = AGENTS_DIR.parent
BOOT_SAFETY_SCRIPT = AGENTS_DIR / "skills/expressive-os-platform-audit/scripts/check-boot-safety.py"


def state_paths(conv_id: str) -> tuple[Path, Path]:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", conv_id or "default")[:64]
    base = Path(tempfile.gettempdir()) / f"agy-verify-{safe}"
    return base.with_suffix(".json"), base.with_suffix(".lock")


def run_cmd(cmd: list[str], cwd: Path | None = None, timeout: int = 10) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=timeout)
        out = (p.stdout + p.stderr).strip()
        return p.returncode, out[:1200]
    except subprocess.TimeoutExpired:
        return 124, f"Verification timed out after {timeout}s: {' '.join(cmd)}"
    except OSError:
        return 0, ""


def find_pkg_root(path: Path) -> Path | None:
    for parent in path.parents:
        if (parent / "package.json").is_file():
            return parent
        if parent == WORKSPACE_ROOT or parent == parent.parent:
            break
    return None


def _find_update_aosp() -> Path | None:
    direct = [
        WORKSPACE_ROOT / "expressiveos-cheetah/sources/update-aosp.py",
        WORKSPACE_ROOT / "rom_build/kit-silk-aurora/expressiveos-cheetah/sources/update-aosp.py",
    ]
    for cand in direct:
        if cand.is_file():
            return cand
    rb = WORKSPACE_ROOT / "rom_build"
    if rb.is_dir():
        for cand in sorted(rb.glob("*/expressiveos-cheetah/sources/update-aosp.py")):
            if cand.is_file():
                return cand
    return None


def _is_repo_manifest_xml(path: Path) -> bool:
    if path.name != "default.xml":
        return False
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:4096]
    except OSError:
        return False
    return "<manifest" in head


def verify_file(path: Path) -> tuple[str, str]:
    """Returns (status: 'ok'|'fail'|'skip', detail)."""
    if not path.is_file():
        return "skip", ""
    ext = path.suffix.lower()

    if ext == ".sh":
        rc, out = run_cmd(["/bin/bash", "-n", str(path)], timeout=5)
        if rc != 0:
            return "fail", f"[bash -n] {out}"
        if shutil.which("shellcheck"):
            rc2, out2 = run_cmd(
                ["shellcheck", "-x", "-P", str(path.parent), "-P", str(path.parent.parent), "-S", "warning", str(path)],
                timeout=6,
            )
            if rc2 != 0:
                return "fail", f"[shellcheck] {out2}"
        return "ok", ""

    if ext == ".py":
        try:
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            return "ok", ""
        except SyntaxError as e:
            return "fail", f"[python ast] {path}:{e.lineno}:{e.offset}: {e.msg}"
        except (UnicodeDecodeError, ValueError) as e:
            return "fail", f"[python ast] {path}: {e}"
        except OSError:
            return "skip", ""

    if ext == ".xml":
        if shutil.which("xmllint"):
            rc, out = run_cmd(["xmllint", "--noout", str(path)], timeout=5)
            if rc != 0:
                return "fail", f"[xmllint] {out}"
        if _is_repo_manifest_xml(path):
            cand = _find_update_aosp()
            if cand is not None:
                rc, out = run_cmd(["python3", "-B", str(cand), "lint", str(path)], timeout=8)
                if rc != 0:
                    return "fail", f"[update-aosp lint] {out}"
        return "ok", ""

    if ext in (".kt", ".java"):
        if BOOT_SAFETY_SCRIPT.is_file():
            rc, out = run_cmd(["python3", "-B", str(BOOT_SAFETY_SCRIPT), str(path)], timeout=8)
            if rc != 0:
                return "fail", f"[check-boot-safety] {out}"
        return "ok", ""

    if ext in (".ts", ".tsx"):
        pkg = find_pkg_root(path)
        if not pkg:
            return "skip", ""
        tsc = pkg / "node_modules/.bin/tsc"
        if not tsc.is_file():
            return "skip", ""
        configs: list[Path] = []
        rel = str(path.relative_to(pkg)).replace("\\", "/")
        if rel.startswith("test/") and (pkg / "tsconfig.test.json").is_file():
            configs = [pkg / "tsconfig.test.json"]
        elif rel.startswith("worker/") and (pkg / "tsconfig.worker.json").is_file():
            configs = [pkg / "tsconfig.worker.json"]
        elif (pkg / "tsconfig.json").is_file():
            configs = [pkg / "tsconfig.json"]
        for cfg in configs:
            cfg_text = cfg.read_text(encoding="utf-8", errors="replace")
            if ".cloudflare/types" in cfg_text and not (pkg / ".cloudflare/types").is_dir():
                return "skip", ""
            rc, out = run_cmd([str(tsc), "-p", str(cfg), "--noEmit"], cwd=pkg, timeout=10)
            if rc != 0:
                return "fail", f"[tsc {cfg.name}] {out}"
        return "ok", ""

    return "skip", ""


def update_state(conv_id: str, file_path: str, status: str, detail: str) -> None:
    st_path, lk_path = state_paths(conv_id)
    if status == "ok" and not st_path.is_file():
        return
    lk_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lk_path, "w") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        try:
            state = {}
            if st_path.is_file():
                try:
                    state = json.loads(st_path.read_text(encoding="utf-8"))
                except Exception:
                    state = {}
            files = state.setdefault("files", {})
            if status == "ok":
                files.pop(file_path, None)
            elif status == "fail":
                digest = hashlib.sha256(f"{file_path}\n{detail}".encode()).hexdigest()[:16]
                prev = files.get(file_path, {})
                files[file_path] = {
                    "status": "fail",
                    "detail": detail,
                    "digest": digest,
                    "surfaced_digest": prev.get("surfaced_digest", ""),
                }
            if not files:
                st_path.unlink(missing_ok=True)
            else:
                tmp = st_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
                os.replace(tmp, st_path)
        finally:
            fcntl.flock(lf.fileno(), fcntl.LOCK_UN)


def main() -> int:
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        sys.stdout.write("{}\n")
        return 0

    if data.get("error"):
        sys.stdout.write("{}\n")
        return 0

    tool = data.get("toolCall") or {}
    args = tool.get("args") or {}
    raw_path = (
        args.get("Path")
        or args.get("TargetFile")
        or args.get("AbsolutePath")
        or args.get("path")
        or args.get("file_path")
        or ""
    )
    conv_id = data.get("conversationId") or "default"

    if raw_path:
        try:
            p = Path(raw_path)
            if not p.is_absolute():
                p = Path(data.get("cwd") or WORKSPACE_ROOT) / p
            try:
                p = p.resolve()
            except OSError:
                pass
            status, detail = verify_file(p)
            if status in ("ok", "fail"):
                update_state(conv_id, str(p), status, detail)
        except Exception:
            pass

    sys.stdout.write("{}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
