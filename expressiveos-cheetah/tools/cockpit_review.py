#!/usr/bin/env python3
"""Automated Two-Model Cross-Review & Plain-English Owner Scorecard generator."""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

DEFAULT_COCKPIT_ROOT = Path("/Users/densond/Developer/eos-cockpit")
DEFAULT_CLAUDE_BIN = Path("/opt/homebrew/bin/claude")
DEFAULT_AGY_BIN = Path("/Users/densond/.local/bin/agy")
DEFAULT_MLX_HOST = "127.0.0.1"
DEFAULT_MLX_PORT = 8080
DEFAULT_MLX_MODEL = "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit"
DEFAULT_MLX_SERVER_BIN = Path.home() / ".local" / "bin" / "mlx_lm.server"
MLX_MAX_PACKET_CHARS = 28_000

SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:keybox\.xml|custom\.pif\.prop|\.dev\.vars|\.env(?:\.[^/]+)?|"
    r"id_rsa|id_ed25519|.*\.(?:pk8|jks|keystore|p12))$",
    re.IGNORECASE,
)

REVIEW_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": ["GO", "NO-GO"]},
        "plain_summary": {"type": "string"},
        "blast_radius": {"type": "string"},
        "blockers": {"type": "array", "items": {"type": "string"}},
        "risks": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["verdict", "plain_summary", "blast_radius", "blockers", "risks"],
    "additionalProperties": False,
}

ADVERSARIAL_SYSTEM_PROMPT = """You are an independent, adversarial Android 17 (API 37) & systems code reviewer for ExpressiveOS.
Your human partner relies on your verdict in plain English rather than reading raw diffs himself.

Standing project invariants you MUST enforce:
1. ZERO CRASHES ON DELIVERY: Flag as a BLOCKER (`verdict: "NO-GO"`) any unguarded null dereference, `system_server` recursion (e.g. `ComputerEngine` re-entrancy), `framework-res` private resource ID shift before public/prebuilt-referenced resources, R8 `ClassLoaderFilter` plugin descriptor mutation, missing `privapp-permissions` entry for privileged permissions, SELinux `neverallow` risk, kernel vs vendor module ABI mismatch, or shell/Python command lacking timeout/error handling.
2. EXISTING INTEGRITY / SPOOFING / ROOT FEATURES FROZEN AS-IS: Keep existing built-in Tricky Store, Play Integrity Fix, spoofing UI, and WildKernels BakaSU + Stock boot choice (`EOS_KSU=wild`) in place as-is (do NOT flag untouched existing features or ask to remove them). Flag as a BLOCKER (`verdict: "NO-GO"`) any NEW addition or tuning of Play Integrity / RKP attestation-bypass or keybox-fetching logic.
3. EVIDENCE REQUIRED: Only report a BLOCKER when you can quote a concrete defect from the diff itself (`file` + line/symbol). Never invent a blocker that is not present in the shown diff lines, and do not reject code solely for being new or large.
4. PLAIN ENGLISH FOR OWNER: Write `plain_summary` (1-2 clear sentences explaining what user/developer problem this fixes without code jargon) and `blast_radius` (which tool, app, or Android partition is affected and what could go wrong if broken).
5. Return ONLY valid JSON matching the requested schema (`verdict`, `plain_summary`, `blast_radius`, `blockers`, `risks`). If `blockers` is non-empty, `verdict` MUST be `"NO-GO"`.
"""

HOST_TOOLING_SYSTEM_PROMPT = """You are an independent, practical code reviewer for ExpressiveOS host tooling, bots, web apps, and CI scripts.
Your human partner relies on your verdict in plain English rather than reading raw diffs himself.

Review criteria (evaluate ONLY what appears in the diff below):
1. Flag as a BLOCKER (`verdict: "NO-GO"`) ONLY concrete defects you can cite directly from the diff (`file` + symbol/line): crashes, unhandled exceptions that break normal flow, hardcoded secrets/tokens or secret leakage, auth/permission bypasses, injection bugs, or missing timeouts on network/subprocess calls.
2. Do NOT reject a diff simply for adding a new feature or file, and do NOT invent blockers outside the diff. Remember tests may live in separate files omitted from the packet; passing deterministic checks are listed in the packet header.
3. Write `plain_summary` (1-2 clear sentences explaining what changed without jargon) and `blast_radius` (which CLI tool, bot, worker, or workflow is affected).
4. Return ONLY valid JSON matching the requested schema (`verdict`, `plain_summary`, `blast_radius`, `blockers`, `risks`). If no concrete defect exists in the diff, return `"verdict": "GO"` with `"blockers": []`. If `blockers` is non-empty, `verdict` MUST be `"NO-GO"`.
"""

_HOST_TOOLING_PREFIXES = (
    "tools/",
    "docs/",
    ".github/",
    "expressiveos-cheetah/tools/",
    "expressiveos-cheetah/sources/",
)
_HOST_TOOLING_ROOT_EXTS = (".md", ".yml", ".yaml", ".json", ".toml", ".gitignore")
_ANDROID_PATH_MARKERS = (
    "frameworks/",
    "packages/",
    "device/",
    "vendor/",
    "hardware/",
    "sepolicy/",
    "android.bp",
    "android.mk",
    "privapp-permissions",
)
_LOCKFILE_NAMES = ("package-lock.json", "yarn.lock", "pnpm-lock.yaml", "cargo.lock", "poetry.lock", "uv.lock")


def select_system_prompt(changed_files: List[str]) -> str:
    """Use host-tooling prompt for pure tools/bots/docs/CI diffs; Android prompt otherwise."""
    if not changed_files:
        return ADVERSARIAL_SYSTEM_PROMPT
    for path in changed_files:
        low = path.strip().lower().replace("\\", "/")
        if not low:
            continue
        if any(m in low for m in _ANDROID_PATH_MARKERS) or low.endswith(".te"):
            return ADVERSARIAL_SYSTEM_PROMPT
        is_host_prefix = low.startswith(_HOST_TOOLING_PREFIXES)
        is_root_meta = "/" not in low and (low in (".gitignore", ".pr_agent.toml") or low.endswith(_HOST_TOOLING_ROOT_EXTS))
        if not (is_host_prefix or is_root_meta):
            return ADVERSARIAL_SYSTEM_PROMPT
    return HOST_TOOLING_SYSTEM_PROMPT


def _extract_packet_changed_files(packet_text: str) -> List[str]:
    m = re.search(r"^- \*\*Changed files \(\d+\):\*\*\s*(.+)$", packet_text, re.MULTILINE)
    if not m:
        return []
    raw = m.group(1).strip()
    if not raw or raw.lower() == "none":
        return []
    return [part.strip() for part in raw.split(",") if part.strip()]


def _diff_priority_key(path: str) -> Tuple[int, str]:
    low = path.lower().replace("\\", "/")
    name = low.rsplit("/", 1)[-1]
    if name in _LOCKFILE_NAMES or low.endswith(".lock"):
        return (4, path)
    if low.startswith("docs/") or low.endswith(".md"):
        return (3, path)
    if "/test/" in f"/{low}" or "/tests/" in f"/{low}" or ".test." in name or name.startswith("test_"):
        return (2, path)
    return (0, path)


@dataclass
class GateResult:
    passed: bool
    checks: List[Dict[str, object]] = field(default_factory=list)
    changed_files: List[str] = field(default_factory=list)


@dataclass
class Scorecard:
    repo: str
    branch: str
    base_ref: str
    head_sha: str
    dirty: bool
    deterministic_gates_passed: bool
    caller_harness: str
    reviewer_harness: str
    verdict: str
    plain_summary: str
    blast_radius: str
    blockers: List[str] = field(default_factory=list)
    risks: List[str] = field(default_factory=list)
    checks: List[Dict[str, object]] = field(default_factory=list)
    timestamp_et: str = ""


def _git(repo: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return subprocess.CompletedProcess(args=["git", "-C", str(repo), *args], returncode=124, stdout="", stderr=str(exc))


def _now_et() -> str:
    return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d %H:%M:%S %Z")


def detect_caller_harness(env: Optional[Dict[str, str]] = None) -> str:
    e = env if env is not None else dict(os.environ)
    explicit = str(e.get("EOS_CALLER_HARNESS") or "").strip().lower()
    if explicit in ("claude", "antigravity"):
        return explicit
    caller_model = str(e.get("EOS_CALLER_MODEL") or "").strip().lower()
    if caller_model.startswith("claude"):
        return "claude"
    if e.get("CLAUDECODE") or e.get("CLAUDE_CODE_ENTRYPOINT"):
        return "claude"
    return "antigravity"


def _mlx_is_healthy(base_url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url}/models", timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _ensure_mlx_server(
    *,
    host: str = DEFAULT_MLX_HOST,
    port: int = DEFAULT_MLX_PORT,
    model: str = DEFAULT_MLX_MODEL,
    server_bin: Path = DEFAULT_MLX_SERVER_BIN,
    startup_timeout: int = 90,
) -> Tuple[str, Optional[subprocess.Popen[str]]]:
    base_url = f"http://{host}:{port}/v1"
    if _mlx_is_healthy(base_url):
        return base_url, None
    if not server_bin.is_file():
        raise FileNotFoundError(
            f"mlx_lm.server not found at {server_bin}. Run tools/pr_reviewer/setup-mlx-reviewer.sh first."
        )
    cmd = [
        str(server_bin),
        "--model",
        model,
        "--host",
        host,
        "--port",
        str(port),
        "--kv-bits",
        "8",
        "--max-tokens",
        "4096",
        "--log-level",
        "WARNING",
    ]
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + startup_timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            err = (proc.stderr.read() if proc.stderr else "")[-800:]
            raise RuntimeError(f"mlx_lm.server exited prematurely (rc={proc.returncode}): {err}")
        if _mlx_is_healthy(base_url, timeout=2.0):
            return base_url, proc
        time.sleep(1.0)
    _stop_mlx_server(proc)
    raise TimeoutError(f"mlx_lm.server did not become ready within {startup_timeout}s")


def _stop_mlx_server(proc: Optional[subprocess.Popen[str]]) -> None:
    if proc is None:
        return
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _run_mlx_eval(
    *,
    packet_path: Path,
    model: str = DEFAULT_MLX_MODEL,
    host: str = DEFAULT_MLX_HOST,
    port: int = DEFAULT_MLX_PORT,
    timeout_sec: int = 180,
    server_bin: Path = DEFAULT_MLX_SERVER_BIN,
) -> int:
    """Invoke local M1 Pro MLX OpenAI-compatible server for adversarial scorecard JSON."""
    proc: Optional[subprocess.Popen[str]] = None
    try:
        packet_text = packet_path.read_text(encoding="utf-8")
        system_prompt = select_system_prompt(_extract_packet_changed_files(packet_text))
        if len(packet_text) > MLX_MAX_PACKET_CHARS:
            packet_text = (
                packet_text[:MLX_MAX_PACKET_CHARS]
                + f"\n\n... [PACKET TRUNCATED FOR LOCAL MLX CONTEXT AT {MLX_MAX_PACKET_CHARS} CHARS] ...\n"
            )
        payload = {
            "model": model,
            "temperature": 0.1,
            "max_tokens": 1024,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": (
                        "Audit the following ExpressiveOS git diff review packet and return ONLY a single valid JSON object "
                        'with keys "verdict" ("GO" or "NO-GO"), "plain_summary" (string), "blast_radius" (string), '
                        '"blockers" (array of strings), and "risks" (array of strings). No prose outside the JSON object.\n\n'
                        + packet_text
                    ),
                },
            ],
        }
        body = None
        last_exc: Optional[Exception] = None
        for attempt in range(3):
            base_url, spawned = _ensure_mlx_server(
                host=host,
                port=port,
                model=model,
                server_bin=server_bin,
                startup_timeout=min(90, max(15, timeout_sec)),
            )
            if spawned is not None:
                proc = spawned
            req = urllib.request.Request(
                f"{base_url}/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": "Bearer mlx-local"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                break
            except (urllib.error.URLError, ConnectionResetError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt < 2 and proc is None:
                    time.sleep(2.0)
                    continue
                raise
        if body is None:
            raise RuntimeError(f"MLX request failed: {last_exc}")
        choices = body.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise ValueError(f"Unexpected MLX response payload: {body!r}")
        content = str((choices[0].get("message") or {}).get("content") or "").strip()
        if not content:
            raise ValueError("Empty completion content from local MLX server")
        print(json.dumps({"status": "SUCCESS", "result": content}))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "ERROR", "is_error": True, "result": f"Local MLX reviewer error: {exc}"}))
        return 1
    finally:
        _stop_mlx_server(proc)


def build_default_reviewer_cmd(
    caller_harness: str,
    packet_path: Optional[Path] = None,
    reviewer: str = "gemini",
    mlx_model: str = DEFAULT_MLX_MODEL,
    mlx_host: str = DEFAULT_MLX_HOST,
    mlx_port: int = DEFAULT_MLX_PORT,
    timeout_sec: int = 360,
    repo_path: Optional[Path] = None,
) -> List[str]:
    mode = reviewer.strip().lower()
    if mode == "mlx":
        pkt = str(packet_path) if packet_path is not None else ".reference/reports/cockpit-diff-packet.md"
        return [
            sys.executable,
            "-B",
            str(Path(__file__).resolve()),
            "--mlx-eval",
            "--packet",
            pkt,
            "--mlx-model",
            mlx_model,
            "--mlx-host",
            mlx_host,
            "--mlx-port",
            str(mlx_port),
            "--timeout",
            str(timeout_sec),
        ]

    if mode == "claude":
        target_model = "claude-opus-5-5-high"
    elif mode == "gemini":
        target_model = "gemini-4-carbon-high"
    else:
        is_claude_caller = caller_harness.strip().lower() == "claude"
        target_model = "gemini-4-carbon-high" if is_claude_caller else "claude-opus-5-5-high"

    loc_hint = (
        f"Read the complete git diff review packet at `{packet_path}` and inspect any referenced files in this repository as needed."
        if packet_path is not None
        else "Audit the ExpressiveOS git diff packet in `.reference/reports/cockpit-diff-packet.md`."
    )
    full_prompt = (
        f"{ADVERSARIAL_SYSTEM_PROMPT}\n\n"
        f"{loc_hint}\n"
        "You are being invoked BY `cockpit-review.sh` as the independent opposite-model auditor. "
        "Perform the real code review now and return ONLY valid JSON matching `--json-schema`."
    )
    cmd: List[str] = [
        str(DEFAULT_AGY_BIN),
        "--model",
        target_model,
        "--sandbox",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
    ]
    add_dirs: List[str] = []
    if packet_path is not None:
        add_dirs.append(str(packet_path.resolve().parent))
    if repo_path is not None:
        repo_str = str(repo_path.resolve())
        if repo_str not in add_dirs:
            add_dirs.append(repo_str)
    for d in add_dirs:
        cmd.extend(["--add-dir", d])
    cmd.extend(
        [
            "--output-format",
            "json",
            "--print-timeout",
            f"{max(10, int(timeout_sec))}s",
            "--json-schema",
            json.dumps(REVIEW_JSON_SCHEMA),
            f"-p={full_prompt}",
        ]
    )
    return cmd


def resolve_default_base_ref(repo: Path) -> str:
    sym = _git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    candidates: List[str] = []
    if sym.returncode == 0 and sym.stdout.strip():
        candidates.append(sym.stdout.strip())
    for cand in ("origin/codex/pixel-parity", "origin/expressiveos-2.0", "origin/main", "main"):
        if cand not in candidates:
            candidates.append(cand)

    best_ref = ""
    best_ahead: Optional[int] = None
    fallback_valid = ""
    for cand in candidates:
        if _git(repo, "rev-parse", "--verify", cand).returncode != 0:
            continue
        if not fallback_valid:
            fallback_valid = cand
        cnt_res = _git(repo, "rev-list", "--count", f"{cand}..HEAD")
        if cnt_res.returncode == 0 and cnt_res.stdout.strip().isdigit():
            ahead = int(cnt_res.stdout.strip())
            if ahead >= 1 and (best_ahead is None or ahead < best_ahead):
                best_ahead = ahead
                best_ref = cand
    return best_ref or fallback_valid or "HEAD~1"


def _find_boot_safety_script(repo_path: Path, cockpit_root: Path) -> Optional[Path]:
    rel = Path(".agents/skills/expressive-os-platform-audit/scripts/check-boot-safety.py")
    candidates = [
        repo_path / rel,
        cockpit_root / "device-central" / rel,
        Path(__file__).resolve().parents[2] / rel,
    ]
    return next((p for p in candidates if p.is_file()), None)


def run_deterministic_gates(
    repo_path: Path,
    base_ref: str = "origin/main",
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
) -> GateResult:
    repo = repo_path.resolve()
    checks: List[Dict[str, object]] = []
    if _git(repo, "rev-parse", "--verify", base_ref).returncode != 0:
        checks.append(
            {"name": "Base Ref & Commit Range", "passed": False, "detail": f"Base ref `{base_ref}` could not be resolved"}
        )
        return GateResult(passed=False, checks=checks, changed_files=[])

    ahead_res = _git(repo, "rev-list", "--count", f"{base_ref}..HEAD")
    ahead_cnt = int(ahead_res.stdout.strip()) if ahead_res.returncode == 0 and ahead_res.stdout.strip().isdigit() else 0
    diff_names = _git(repo, "diff", "--name-only", "--diff-filter=ACMR", f"{base_ref}...HEAD")
    changed = [ln.strip() for ln in diff_names.stdout.splitlines() if ln.strip()] if diff_names.returncode == 0 else []
    full_diff_probe = _git(repo, "diff", f"{base_ref}...HEAD", timeout=45)
    if ahead_cnt < 1 or diff_names.returncode != 0 or full_diff_probe.returncode != 0 or not full_diff_probe.stdout.strip():
        checks.append(
            {
                "name": "Base Ref & Commit Range",
                "passed": False,
                "detail": f"Empty or uncomputable diff against `{base_ref}` (ahead={ahead_cnt})",
            }
        )
        return GateResult(passed=False, checks=checks, changed_files=changed)

    all_ok = True

    # Secret path guard
    secret_hits = [f for f in changed if SECRET_FILE_RE.search(f)]
    if secret_hits:
        all_ok = False
        checks.append({"name": "Secret Hygiene", "passed": False, "detail": f"Forbidden secret files in diff: {secret_hits}"})
    else:
        checks.append({"name": "Secret Hygiene", "passed": True, "detail": "0 secret/keystore files in diff"})

    sh_files = [repo / f for f in changed if f.endswith(".sh") and (repo / f).is_file()]
    if sh_files:
        sh_ok = True
        sh_err = ""
        for sf in sh_files:
            try:
                r = subprocess.run(["/bin/bash", "-n", str(sf)], capture_output=True, text=True, timeout=30, check=False)
                if r.returncode != 0:
                    sh_ok = False
                    sh_err = r.stderr.strip() or f"Syntax error in {sf.name}"
                    break
            except (subprocess.TimeoutExpired, OSError) as exc:
                sh_ok = False
                sh_err = f"{sf.name}: {exc}"
                break
        all_ok = all_ok and sh_ok
        checks.append(
            {"name": "Shell Syntax (`bash -n`)", "passed": sh_ok, "detail": sh_err or f"{len(sh_files)} file(s) OK"}
        )

    py_files = [repo / f for f in changed if f.endswith(".py") and (repo / f).is_file()]
    if py_files:
        py_ok = True
        py_err = ""
        for pf in py_files:
            try:
                src = pf.read_bytes().decode("utf-8")
                if "\x00" in src:
                    raise SyntaxError("Null byte in Python source")
                ast.parse(src, filename=str(pf))
            except Exception as exc:
                py_ok = False
                py_err = f"{pf.name}: {exc}"
                break
        all_ok = all_ok and py_ok
        checks.append(
            {"name": "Python AST Parse", "passed": py_ok, "detail": py_err or f"{len(py_files)} file(s) OK"}
        )

    xml_files = [repo / f for f in changed if f.endswith(".xml") and (repo / f).is_file()]
    if xml_files:
        xml_ok = True
        xml_err = ""
        for xf in xml_files:
            try:
                r = subprocess.run(
                    ["xmllint", "--noout", str(xf)], capture_output=True, text=True, timeout=30, check=False
                )
                if r.returncode != 0:
                    xml_ok = False
                    xml_err = r.stderr.strip() or f"Malformed XML in {xf.name}"
                    break
            except (subprocess.TimeoutExpired, OSError) as exc:
                xml_ok = False
                xml_err = f"{xf.name}: {exc}"
                break
        all_ok = all_ok and xml_ok
        checks.append(
            {"name": "XML Well-Formedness (`xmllint`)", "passed": xml_ok, "detail": xml_err or f"{len(xml_files)} file(s) OK"}
        )

    jvm_files = [str(repo / f) for f in changed if f.endswith((".kt", ".java")) and (repo / f).is_file()]
    if jvm_files:
        bs_script = _find_boot_safety_script(repo, cockpit_root)
        if bs_script is None:
            all_ok = False
            checks.append({"name": "Android Boot-Safety Static Gate", "passed": False, "detail": "check-boot-safety.py missing"})
        else:
            try:
                r = subprocess.run(
                    [sys.executable, "-B", str(bs_script), *jvm_files],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                bs_ok = r.returncode == 0
                lines = (r.stdout.strip() or r.stderr.strip()).splitlines()
                detail = lines[-1] if lines else "ran"
            except (subprocess.TimeoutExpired, OSError) as exc:
                bs_ok = False
                detail = str(exc)
            all_ok = all_ok and bs_ok
            checks.append({"name": "Android Boot-Safety Static Gate", "passed": bs_ok, "detail": detail})

    return GateResult(passed=all_ok, checks=checks, changed_files=changed)


def _collect_caller_context(repo: Path, raw_diff: str, changed_files: List[str], max_chars: int = 4_000) -> str:
    """Gather bounded read-only call-site snippets for symbols touched in diff hunk headers."""
    sym_re = re.compile(r"(?:function|def|class|const|let|var)\s+([A-Za-z_][A-Za-z0-9_]{3,})")
    symbols: List[str] = []
    for line in raw_diff.splitlines():
        if line.startswith("@@"):
            for m in sym_re.finditer(line):
                name = m.group(1)
                if name not in symbols:
                    symbols.append(name)
    if not symbols:
        return ""
    changed_set = set(changed_files)
    sections: List[str] = []
    total = 0
    for sym in symbols[:5]:
        res = _git(repo, "grep", "-n", "-C", "3", "--fixed-strings", sym, timeout=10)
        if res.returncode != 0 or not res.stdout.strip():
            continue
        # Prioritize call sites outside the diff's own files first, plus relevant references
        lines = [ln for ln in res.stdout.splitlines() if not any(ln.startswith(cf + ":") or ln.startswith(cf + "-") for cf in changed_set)]
        if not lines:
            continue
        snippet = "\n".join(lines[:40])
        block = f"### Callers of `{sym}`\n```\n{snippet}\n```"
        if total + len(block) > max_chars:
            break
        sections.append(block)
        total += len(block)
    return "\n\n".join(sections)


def _build_diff_packet(repo: Path, base_ref: str, branch: str, head_sha: str, gate: GateResult) -> Tuple[str, bool]:
    log_res = _git(repo, "log", "--format=%h %s%n%b", "-n", "20", f"{base_ref}..HEAD")
    stat_res = _git(repo, "diff", "--stat", f"{base_ref}...HEAD")
    diff_chunks: List[str] = []
    lock_files = [f for f in gate.changed_files if _diff_priority_key(f)[0] == 4]
    non_lock_files = [f for f in gate.changed_files if _diff_priority_key(f)[0] < 4]
    if non_lock_files:
        for bucket in (0, 2, 3):
            bucket_files = [f for f in non_lock_files if _diff_priority_key(f)[0] == bucket]
            if bucket_files:
                chunk = _git(repo, "diff", f"{base_ref}...HEAD", "--", *bucket_files, timeout=45).stdout
                if chunk:
                    diff_chunks.append(chunk)
        raw_diff = "".join(diff_chunks)
    elif not gate.changed_files:
        diff_res = _git(repo, "diff", f"{base_ref}...HEAD", timeout=45)
        raw_diff = diff_res.stdout
    else:
        raw_diff = ""
    if lock_files:
        raw_diff = (raw_diff + "\n" if raw_diff else "") + f"# [lockfile diff omitted: {', '.join(lock_files)}]\n"
    max_chars = 240_000
    truncated = len(raw_diff) > max_chars
    if truncated:
        raw_diff = (
            raw_diff[:max_chars]
            + f"\n\n... [DIFF TRUNCATED AT {max_chars} CHARS — INSPECT REMAINING CHANGED FILES DIRECTLY ON DISK IN {repo}] ...\n"
        )

    caller_ctx = _collect_caller_context(repo, raw_diff, gate.changed_files)
    caller_block = f"\n## Caller Context (Read-Only `git grep`)\n{caller_ctx}\n" if caller_ctx else ""
    gate_lines = "\n".join(
        f"- [{'PASS' if c['passed'] else 'FAIL'}] {c['name']}: {c['detail']}" for c in gate.checks
    )
    text = (
        f"# ExpressiveOS Cockpit Diff Review Packet\n\n"
        f"- **Repository:** `{repo.name}` (`{repo}`)\n"
        f"- **Branch:** `{branch}` (base `{base_ref}`, HEAD `{head_sha}`)\n"
        f"- **Changed files ({len(gate.changed_files)}):** {', '.join(gate.changed_files) or 'none'}\n\n"
        f"## Deterministic Pre-Gate Results\n{gate_lines}\n\n"
        f"## Commits\n```\n{log_res.stdout.strip()[:4000]}\n```\n\n"
        f"## Diff Stat\n```\n{stat_res.stdout.strip()}\n```\n\n"
        f"## Unified Diff\n```diff\n{raw_diff}\n```\n"
        f"{caller_block}"
    )
    return text, truncated


def _parse_reviewer_output(raw_stdout: str) -> Dict[str, object]:
    txt = raw_stdout.strip()
    if not txt:
        raise ValueError("Empty stdout from second-model reviewer")
    outer = json.loads(txt)
    if not isinstance(outer, dict):
        raise ValueError("Reviewer stdout JSON is not an object")
    if outer.get("is_error") is True:
        raise ValueError(f"Reviewer CLI reported error: {outer.get('result') or outer}")
    if outer.get("status") not in (None, "SUCCESS"):
        raise ValueError(f"Reviewer CLI non-SUCCESS status ({outer.get('status')}): {outer.get('response') or outer}")

    candidate: object = outer
    if "verdict" not in outer:
        if isinstance(outer.get("structured_output"), dict):
            candidate = outer["structured_output"]
        elif "result" in outer:
            res_field = outer["result"]
            if isinstance(res_field, dict):
                candidate = res_field
            elif isinstance(res_field, str):
                cleaned = res_field.strip()
                fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, re.DOTALL)
                if fence:
                    cleaned = fence.group(1)
                elif not cleaned.startswith("{"):
                    brace_start = cleaned.find("{")
                    brace_end = cleaned.rfind("}")
                    if brace_start != -1 and brace_end > brace_start:
                        cleaned = cleaned[brace_start : brace_end + 1]
                candidate = json.loads(cleaned)

    if not isinstance(candidate, dict):
        raise ValueError("Parsed reviewer verdict payload is not a JSON object")

    verdict = str(candidate.get("verdict") or "").strip().upper()
    if verdict not in ("GO", "NO-GO"):
        raise ValueError(f"Invalid verdict value: {verdict!r}")
    blockers = [str(x) for x in (candidate.get("blockers") or [])]
    if blockers and verdict == "GO":
        verdict = "NO-GO"
    return {
        "verdict": verdict,
        "plain_summary": str(candidate.get("plain_summary") or "").strip() or "No summary provided.",
        "blast_radius": str(candidate.get("blast_radius") or "").strip() or "Unspecified.",
        "blockers": blockers,
        "risks": [str(x) for x in (candidate.get("risks") or [])],
    }


def _render_markdown_scorecard(card: Scorecard) -> str:
    badge = {
        "GO": "VERDICT: GO — Safe for PR Merge (Irreversible flash/release steps still require Daryl's Go)",
        "NO-GO": "VERDICT: NO-GO — Blocked until findings below are fixed",
        "PENDING_SECOND_MODEL": "VERDICT: PENDING_SECOND_MODEL — Fast checks ran; second-model audit not yet executed",
    }.get(card.verdict, f"VERDICT: {card.verdict}")

    check_rows = "\n".join(
        f"| {c['name']} | {'PASS' if c['passed'] else 'FAIL'} | {c['detail']} |" for c in card.checks
    ) or "| (No file-type gates triggered) | PASS | — |"

    blocker_lines = "\n".join(f"- **BLOCKER:** {b}" for b in card.blockers) or "- None"
    risk_lines = "\n".join(f"- {r}" for r in card.risks) or "- None noted"

    return (
        f"# ExpressiveOS Plain-English Safety Scorecard\n\n"
        f"**{badge}**\n\n"
        f"- **Generated:** {card.timestamp_et}\n"
        f"- **Repository & Branch:** `{card.repo}` (`{card.branch}` @ `{card.head_sha[:12]}`, base `{card.base_ref}`)\n"
        f"- **Working Tree Clean:** `{'Yes' if not card.dirty else 'NO (uncommitted changes)'}`\n"
        f"- **Cross-Check Pair:** `{card.caller_harness}` -> audited independently by `{card.reviewer_harness}`\n\n"
        f"---\n\n"
        f"## 1. What Changed (Plain English)\n"
        f"{card.plain_summary}\n\n"
        f"## 2. Blast Radius (What Could Be Affected)\n"
        f"{card.blast_radius}\n\n"
        f"## 3. Automated Safety Checks\n"
        f"| Check | Status | Details |\n"
        f"|:---|:---|:---|\n"
        f"{check_rows}\n\n"
        f"## 4. Blockers (Must Be Empty to Merge)\n"
        f"{blocker_lines}\n\n"
        f"## 5. Residual Risks / Things to Watch\n"
        f"{risk_lines}\n"
    )


def _write_scorecard_files(repo: Path, cockpit_root: Path, card: Scorecard) -> None:
    md_text = _render_markdown_scorecard(card)
    json_text = json.dumps(asdict(card), indent=2) + "\n"

    for base in {repo.resolve(), cockpit_root.resolve()}:
        if not base.exists():
            continue
        rep_dir = base / ".reference" / "reports"
        rep_dir.mkdir(parents=True, exist_ok=True)
        (rep_dir / "latest-scorecard.json").write_text(json_text, encoding="utf-8")
        (rep_dir / "latest-scorecard.md").write_text(md_text, encoding="utf-8")


def _is_dirty_ignoring_scratch(repo: Path) -> bool:
    st_res = _git(repo, "status", "--porcelain")
    if st_res.returncode != 0:
        return True
    for ln in st_res.stdout.splitlines():
        if not ln.strip():
            continue
        if ln.startswith("?? "):
            norm = ln[3:].strip().strip('"').replace("\\", "/").removeprefix("./")
            if norm in (".reference", ".superpowers") or norm.startswith((".reference/", ".superpowers/")):
                continue
        return True
    return False


def run_review(
    repo_path: Path,
    base_ref: str = "origin/main",
    caller_harness: str = "antigravity",
    reviewer_cmd: Optional[List[str]] = None,
    timeout_sec: int = 360,
    packet_only: bool = False,
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
    reviewer: str = "gemini",
    mlx_model: str = DEFAULT_MLX_MODEL,
    mlx_host: str = DEFAULT_MLX_HOST,
    mlx_port: int = DEFAULT_MLX_PORT,
) -> Scorecard:
    repo = repo_path.resolve()
    br_res = _git(repo, "symbolic-ref", "--short", "HEAD")
    branch = br_res.stdout.strip() if br_res.returncode == 0 and br_res.stdout.strip() else "DETACHED"
    sha_res = _git(repo, "rev-parse", "HEAD")
    head_sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""
    dirty = _is_dirty_ignoring_scratch(repo)

    reviewer_mode = reviewer.strip().lower()
    if reviewer_mode == "mlx":
        reviewer_harness = "mlx-pr-agent"
    elif reviewer_mode == "claude":
        reviewer_harness = "claude"
    elif reviewer_mode == "gemini":
        reviewer_harness = "agy-gemini"
    else:
        reviewer_harness = "claude" if caller_harness.lower() != "claude" else "agy-gemini"
    gate = run_deterministic_gates(repo, base_ref=base_ref, cockpit_root=cockpit_root)

    rep_dir = repo / ".reference" / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)
    packet, packet_truncated = _build_diff_packet(
        repo, base_ref=base_ref, branch=branch, head_sha=head_sha, gate=gate
    )
    packet_path = rep_dir / "cockpit-diff-packet.md"
    packet_path.write_text(packet, encoding="utf-8")

    if dirty:
        card = Scorecard(
            repo=repo.name,
            branch=branch,
            base_ref=base_ref,
            head_sha=head_sha,
            dirty=True,
            deterministic_gates_passed=gate.passed,
            caller_harness=caller_harness,
            reviewer_harness=reviewer_harness,
            verdict="NO-GO",
            plain_summary="Working tree has uncommitted modifications; commit or stash changes before stamping a merge scorecard.",
            blast_radius="Local working copy.",
            blockers=["Uncommitted working-tree changes present (`git status --porcelain` non-empty)."],
            risks=[],
            checks=gate.checks,
            timestamp_et=_now_et(),
        )
        _write_scorecard_files(repo, cockpit_root, card)
        return card

    if not gate.passed:
        failed_names = [f"{c['name']}: {c['detail']}" for c in gate.checks if not c["passed"]]
        card = Scorecard(
            repo=repo.name,
            branch=branch,
            base_ref=base_ref,
            head_sha=head_sha,
            dirty=False,
            deterministic_gates_passed=False,
            caller_harness=caller_harness,
            reviewer_harness=reviewer_harness,
            verdict="NO-GO",
            plain_summary="Automated static safety or syntax checks failed before invoking the second AI model.",
            blast_radius=", ".join(gate.changed_files) or repo.name,
            blockers=failed_names,
            risks=[],
            checks=gate.checks,
            timestamp_et=_now_et(),
        )
        _write_scorecard_files(repo, cockpit_root, card)
        return card

    if packet_only:
        card = Scorecard(
            repo=repo.name,
            branch=branch,
            base_ref=base_ref,
            head_sha=head_sha,
            dirty=False,
            deterministic_gates_passed=True,
            caller_harness=caller_harness,
            reviewer_harness=reviewer_harness,
            verdict="PENDING_SECOND_MODEL",
            plain_summary="Fast deterministic checks passed and diff review packet is ready for second-model audit.",
            blast_radius=", ".join(gate.changed_files) or repo.name,
            blockers=[],
            risks=[],
            checks=gate.checks,
            timestamp_et=_now_et(),
        )
        _write_scorecard_files(repo, cockpit_root, card)
        return card

    cmd = reviewer_cmd or build_default_reviewer_cmd(
        caller_harness,
        packet_path=packet_path,
        reviewer=reviewer_mode,
        mlx_model=mlx_model,
        mlx_host=mlx_host,
        mlx_port=mlx_port,
        timeout_sec=timeout_sec,
        repo_path=repo,
    )

    use_isolated_tmp_cwd = reviewer_cmd is None and reviewer_mode != "mlx"
    tmp_cwd_ctx = (
        tempfile.TemporaryDirectory(
            prefix="eos-cockpit-agy-",
            dir="/tmp" if Path("/tmp").is_dir() else None,
        )
        if use_isolated_tmp_cwd
        else None
    )
    try:
        run_cwd = tmp_cwd_ctx.name if tmp_cwd_ctx is not None else str(repo)
        proc = subprocess.run(
            cmd,
            input=None if use_isolated_tmp_cwd else packet,
            cwd=run_cwd,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
    except subprocess.TimeoutExpired:
        if tmp_cwd_ctx is not None:
            tmp_cwd_ctx.cleanup()
        card = Scorecard(
            repo=repo.name,
            branch=branch,
            base_ref=base_ref,
            head_sha=head_sha,
            dirty=False,
            deterministic_gates_passed=True,
            caller_harness=caller_harness,
            reviewer_harness=reviewer_harness,
            verdict="NO-GO",
            plain_summary="Second-model adversarial review did not finish within the timeout budget.",
            blast_radius=", ".join(gate.changed_files) or repo.name,
            blockers=[f"Second-model review timed out after {timeout_sec}s."],
            risks=[],
            checks=gate.checks,
            timestamp_et=_now_et(),
        )
        _write_scorecard_files(repo, cockpit_root, card)
        return card
    except OSError as exc:
        if tmp_cwd_ctx is not None:
            tmp_cwd_ctx.cleanup()
        card = Scorecard(
            repo=repo.name,
            branch=branch,
            base_ref=base_ref,
            head_sha=head_sha,
            dirty=False,
            deterministic_gates_passed=True,
            caller_harness=caller_harness,
            reviewer_harness=reviewer_harness,
            verdict="NO-GO",
            plain_summary="Second-model reviewer binary could not be executed.",
            blast_radius=", ".join(gate.changed_files) or repo.name,
            blockers=[f"Failed to invoke reviewer command: {exc}"],
            risks=[],
            checks=gate.checks,
            timestamp_et=_now_et(),
        )
        _write_scorecard_files(repo, cockpit_root, card)
        return card
    finally:
        if tmp_cwd_ctx is not None:
            tmp_cwd_ctx.cleanup()

    if proc.returncode != 0:
        raw_err = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
        clean_err = raw_err[-400:]
        try:
            err_obj = json.loads(proc.stdout.strip())
            if isinstance(err_obj, dict) and isinstance(err_obj.get("result"), str) and err_obj["result"].strip():
                clean_err = err_obj["result"].strip()
        except Exception:
            pass
        card = Scorecard(
            repo=repo.name,
            branch=branch,
            base_ref=base_ref,
            head_sha=head_sha,
            dirty=False,
            deterministic_gates_passed=True,
            caller_harness=caller_harness,
            reviewer_harness=reviewer_harness,
            verdict="NO-GO",
            plain_summary="Second-model reviewer exited before completing code review (check blocker below).",
            blast_radius=", ".join(gate.changed_files) or repo.name,
            blockers=[f"Second-model reviewer error: {clean_err}"],
            risks=[],
            checks=gate.checks,
            timestamp_et=_now_et(),
        )
        _write_scorecard_files(repo, cockpit_root, card)
        return card

    try:
        parsed = _parse_reviewer_output(proc.stdout)
    except Exception as exc:
        card = Scorecard(
            repo=repo.name,
            branch=branch,
            base_ref=base_ref,
            head_sha=head_sha,
            dirty=False,
            deterministic_gates_passed=True,
            caller_harness=caller_harness,
            reviewer_harness=reviewer_harness,
            verdict="NO-GO",
            plain_summary="Second-model reviewer returned malformed or unparseable output (failed closed).",
            blast_radius=", ".join(gate.changed_files) or repo.name,
            blockers=[f"Unparseable second-model output: {exc}"],
            risks=[],
            checks=gate.checks,
            timestamp_et=_now_et(),
        )
        _write_scorecard_files(repo, cockpit_root, card)
        return card

    risks_list = list(parsed["risks"])
    if packet_truncated:
        risks_list.append("Diff packet exceeded 240,000 chars; reviewer was instructed to inspect remaining changed files directly on disk.")
    card = Scorecard(
        repo=repo.name,
        branch=branch,
        base_ref=base_ref,
        head_sha=head_sha,
        dirty=False,
        deterministic_gates_passed=True,
        caller_harness=caller_harness,
        reviewer_harness=reviewer_harness,
        verdict=str(parsed["verdict"]),
        plain_summary=str(parsed["plain_summary"]),
        blast_radius=str(parsed["blast_radius"]),
        blockers=list(parsed["blockers"]),
        risks=risks_list,
        checks=gate.checks,
        timestamp_et=_now_et(),
    )
    _write_scorecard_files(repo, cockpit_root, card)
    return card


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ExpressiveOS Adversarial Review & Scorecard Runner (Headless agy Gemini Default)")
    parser.add_argument("--repo", default=os.getcwd(), help="Target git repository path (default: CWD)")
    parser.add_argument("--base", default="", help="Base git ref (default: auto-detect origin/main or origin/expressiveos-2.0)")
    parser.add_argument("--caller-harness", default="")
    parser.add_argument("--cockpit-root", default=str(DEFAULT_COCKPIT_ROOT))
    parser.add_argument("--reviewer", choices=("gemini", "mlx", "claude"), default="gemini", help="Reviewer backend (default: agy gemini)")
    parser.add_argument("--mlx-model", default=os.environ.get("EOS_MLX_MODEL", DEFAULT_MLX_MODEL))
    parser.add_argument("--mlx-host", default=os.environ.get("EOS_MLX_HOST", DEFAULT_MLX_HOST))
    parser.add_argument("--mlx-port", type=int, default=int(os.environ.get("EOS_MLX_PORT", str(DEFAULT_MLX_PORT))))
    parser.add_argument("--timeout", type=int, default=360)
    parser.add_argument("--packet-only", action="store_true")
    parser.add_argument("--mlx-eval", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--packet", default="", help=argparse.SUPPRESS)
    ns = parser.parse_args(argv)

    if ns.mlx_eval:
        if not ns.packet:
            print(json.dumps({"status": "ERROR", "is_error": True, "result": "Missing --packet for --mlx-eval"}))
            return 1
        return _run_mlx_eval(
            packet_path=Path(ns.packet).resolve(),
            model=ns.mlx_model,
            host=ns.mlx_host,
            port=ns.mlx_port,
            timeout_sec=ns.timeout,
        )

    repo = Path(ns.repo).resolve()
    caller_harness = ns.caller_harness.strip() or detect_caller_harness()
    base_ref = ns.base or resolve_default_base_ref(repo)

    card = run_review(
        repo_path=repo,
        base_ref=base_ref,
        caller_harness=caller_harness,
        timeout_sec=ns.timeout,
        packet_only=ns.packet_only,
        cockpit_root=Path(ns.cockpit_root).resolve(),
        reviewer=ns.reviewer,
        mlx_model=ns.mlx_model,
        mlx_host=ns.mlx_host,
        mlx_port=ns.mlx_port,
    )
    md_path = repo / ".reference" / "reports" / "latest-scorecard.md"
    print(f"SCORECARD_VERDICT={card.verdict} sha={card.head_sha[:12]} file={md_path}")
    for b in card.blockers:
        print(f"BLOCKER: {b}")
    if card.verdict == "NO-GO":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
