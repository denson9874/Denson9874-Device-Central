#!/usr/bin/env python3
"""Zero-cost local M1 Pro MLX + The-PR-Agent OSS reviewer & org watcher.

Covers all repositories across:
  - ExpressiveOS (excluding blobs)
  - ExpressiveOS-Devices
  - ExpressiveOS-ASB
  - denson9874/Denson9874-Device-Central
  - denson9874/ExpressiveLauncher
  - denson9874/expressiveos_ota

Uses local `mlx_lm.server` (Apple Silicon MLX) by default ($0/mo, zero inbound
ports, zero workflow files polluting upstream AOSP/ASB forks), with an optional
`--provider gemini-free` switch for public-repo diffs exceeding local context.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
PROFILES_DIR = SCRIPT_DIR / "profiles"
BOOT_SAFETY_SCRIPT = (
    REPO_ROOT / ".agents" / "skills" / "expressive-os-platform-audit" / "scripts" / "check-boot-safety.py"
)

DEFAULT_PR_AGENT_VENV = Path.home() / ".local" / "share" / "eos-pr-agent" / ".venv"
DEFAULT_MLX_SERVER_BIN = Path.home() / ".local" / "bin" / "mlx_lm.server"
DEFAULT_STATE_PATH = Path.home() / ".cache" / "eos-pr-review" / "state.json"

DEFAULT_MLX_HOST = "127.0.0.1"
DEFAULT_MLX_PORT = 8080

MLX_MODEL_PRESETS: Dict[str, str] = {
    "7b": "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit",
    "14b": "mlx-community/Qwen2.5-Coder-14B-Instruct-4bit",
}

DEFAULT_GEMINI_FREE_MODEL = "gemini/gemini-2.5-flash"

WATCHED_ORGS: Tuple[str, ...] = (
    "ExpressiveOS",
    "ExpressiveOS-Devices",
    "ExpressiveOS-ASB",
)

WATCHED_REPOS: Tuple[str, ...] = (
    "denson9874/Denson9874-Device-Central",
    "denson9874/ExpressiveLauncher",
    "denson9874/expressiveos_ota",
)

EXCLUDED_REPOS: frozenset[str] = frozenset({
    "expressiveos/blobs",
})

PR_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[^/]+)/(?P<repo>[^/]+)/pull/(?P<number>\d+)(?:/.*)?$"
)

SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:keybox\.xml|custom\.pif\.prop|\.dev\.vars|\.env(?:\.[^/]+)?|"
    r"id_rsa|id_ed25519|.*\.(?:pk8|jks|keystore|p12))$",
    re.IGNORECASE,
)

LEGACY_SCENE_LAZY_RE = re.compile(
    r"\bLazy<(?:ScrimController|QuickSettingsControllerImpl|NotificationPanelViewController|ShadeControllerImpl)>"
)
EOS_HIDE_SETTING_RE = re.compile(r"\bSettings\.Secure\.EOS_")

# Host-only deterministic risk shapes passed to PR-Agent via PR_REVIEWER__EXTRA_RISKY_SHAPES.
# Every pattern must stay <= 200 chars with zero quantified groups (PR-Agent ReDoS guard).
EXTRA_RISKY_SHAPES: Tuple[str, ...] = (
    r"\bHandler\s*\(\s*\)",
    r"\bIntrinsicSize\.(?:Min|Max)\b",
    r"Lazy<(?:ScrimController|QuickSettingsControllerImpl|NotificationPanelViewController|ShadeControllerImpl)>",
    r"\bSettings\.Secure\.EOS_",
    r"\bneverallow\b",
    r"(?:keybox\.xml|custom\.pif\.prop|\.pk8|\.keystore|\.jks)",
    r"\b(?:sed|perl)\s+-i\b",
)

SYSTEM_INSTRUCTIONS = (
    "You are reviewing code for ExpressiveOS (Android 17 / API 37 custom ROM ecosystem & Device Central tooling). "
    "Standing invariants: "
    "1. ZERO CRASHES ON DELIVERY: Prioritize bootloops, system_server/SystemUI crashes, SELinux neverallow violations, "
    "Soong/Make/VINTF/RRO/init.rc errors, ABI breaks, unguarded nulls, and missing command timeouts. "
    "2. EXISTING INTEGRITY / SPOOFING / ROOT FEATURES ARE FROZEN AS-IS: Do not ask to remove untouched Tricky Store, "
    "Play Integrity Fix, spoofing UI, or WildKernels BakaSU code; flag any NEW Play Integrity/RKP bypass tuning or "
    "keybox-fetching logic. "
    "3. SECRET SAFETY: Immediately flag any accidental commit of keybox.xml, custom.pif.prop, *.pk8, *.jks, "
    "*.keystore, *.p12, .env, .dev.vars, or API tokens. "
    "4. Keep findings concrete, file/line-accurate, and free of formatting nitpicks."
)


@dataclass(frozen=True)
class PullRequestRef:
    owner: str
    repo: str
    number: int
    url: str
    head_sha: str = ""
    is_draft: bool = False
    is_private: bool = False
    author_type: str = "User"
    title: str = ""

    @property
    def full_repo(self) -> str:
        return f"{self.owner}/{self.repo}"

    @property
    def state_key(self) -> str:
        return f"{self.owner}/{self.repo}#{self.number}"


@dataclass
class StaticFinding:
    rule: str
    path: str
    line: int
    message: str


def parse_pr_url(pr_url: str) -> PullRequestRef:
    match = PR_URL_RE.match(pr_url.strip())
    if not match:
        raise ValueError(f"Invalid GitHub PR URL: {pr_url!r}")
    owner = match.group("owner")
    repo = match.group("repo")
    number = int(match.group("number"))
    return PullRequestRef(
        owner=owner,
        repo=repo,
        number=number,
        url=f"https://github.com/{owner}/{repo}/pull/{number}",
    )


def select_profile_path(owner: str, repo: str, explicit_profile: Optional[str] = None) -> Path:
    if explicit_profile:
        candidate = PROFILES_DIR / f"{explicit_profile}.toml"
        if not candidate.is_file():
            raise FileNotFoundError(f"Unknown profile {explicit_profile!r}: {candidate}")
        return candidate

    owner_lc = owner.lower()
    if owner_lc == "expressiveos-devices":
        return PROFILES_DIR / "expressiveos-devices.toml"
    if owner_lc == "expressiveos-asb":
        return PROFILES_DIR / "expressiveos-asb.toml"
    if owner_lc == "expressiveos":
        return PROFILES_DIR / "expressiveos.toml"
    return PROFILES_DIR / "device-central.toml"


def is_repo_excluded(owner: str, repo: str) -> bool:
    return f"{owner}/{repo}".lower() in EXCLUDED_REPOS


def resolve_mlx_model(model_arg: str) -> str:
    key = model_arg.strip().lower()
    return MLX_MODEL_PRESETS.get(key, model_arg.strip())


def run_cmd(
    cmd: Sequence[str],
    *,
    timeout: int,
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[Path] = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        list(cmd),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        cwd=str(cwd) if cwd else None,
        check=False,
    )
    if check and proc.returncode != 0:
        raise RuntimeError(
            f"Command failed (rc={proc.returncode}): {' '.join(cmd)}\n"
            f"stdout: {proc.stdout[-800:]}\nstderr: {proc.stderr[-800:]}"
        )
    return proc


def get_gh_token() -> str:
    env_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if env_token:
        return env_token.strip()
    proc = run_cmd(["gh", "auth", "token"], timeout=15)
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(
            "Unable to obtain GitHub token via `gh auth token` or GITHUB_TOKEN. "
            "Run `gh auth login` first."
        )
    return proc.stdout.strip()


def fetch_pr_metadata(pr: PullRequestRef) -> PullRequestRef:
    proc = run_cmd(
        [
            "gh",
            "api",
            f"repos/{pr.owner}/{pr.repo}/pulls/{pr.number}",
        ],
        timeout=30,
        check=True,
    )
    data = json.loads(proc.stdout)
    head = data.get("head") or {}
    base_repo = (data.get("base") or {}).get("repo") or {}
    user = data.get("user") or {}
    return PullRequestRef(
        owner=pr.owner,
        repo=pr.repo,
        number=pr.number,
        url=pr.url,
        head_sha=str(head.get("sha") or ""),
        is_draft=bool(data.get("draft")),
        is_private=bool(base_repo.get("private")),
        author_type=str(user.get("type") or "User"),
        title=str(data.get("title") or ""),
    )


def discover_open_prs(
    *,
    orgs: Sequence[str] = WATCHED_ORGS,
    repos: Sequence[str] = WATCHED_REPOS,
    limit: int = 50,
) -> List[PullRequestRef]:
    qualifiers: List[str] = ["is:pr", "is:open"]
    for org in orgs:
        qualifiers.append(f"org:{org}")
    for repo in repos:
        qualifiers.append(f"repo:{repo}")
    query = " ".join(qualifiers)

    proc = run_cmd(
        [
            "gh",
            "api",
            "-X",
            "GET",
            "search/issues",
            "-f",
            f"q={query}",
            "-f",
            f"per_page={min(max(limit, 1), 100)}",
        ],
        timeout=30,
        check=True,
    )
    payload = json.loads(proc.stdout)
    found: List[PullRequestRef] = []
    seen: set[str] = set()
    for item in payload.get("items") or []:
        html_url = str(item.get("html_url") or "")
        if "/pull/" not in html_url:
            continue
        ref = parse_pr_url(html_url)
        if is_repo_excluded(ref.owner, ref.repo):
            continue
        user = item.get("user") or {}
        if str(user.get("type") or "") == "Bot":
            continue
        if ref.state_key in seen:
            continue
        seen.add(ref.state_key)
        found.append(fetch_pr_metadata(ref))
        if len(found) >= limit:
            break
    return found


def load_state(state_path: Path) -> Dict[str, Dict[str, str]]:
    if not state_path.is_file():
        return {}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(state_path: Path, state: Dict[str, Dict[str, str]]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = state_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(state_path)


def should_review_pr(
    pr: PullRequestRef,
    state: Dict[str, Dict[str, str]],
    *,
    force: bool = False,
) -> bool:
    if is_repo_excluded(pr.owner, pr.repo):
        return False
    if pr.author_type == "Bot":
        return False
    if force:
        return True
    prev = state.get(pr.state_key) or {}
    return bool(pr.head_sha) and prev.get("head_sha") != pr.head_sha


def scan_files_static(files_map: Dict[str, str], *, boot_safety_script: Path = BOOT_SAFETY_SCRIPT) -> List[StaticFinding]:
    """Run deterministic ExpressiveOS stability & secret checks on changed files."""
    findings: List[StaticFinding] = []
    if not files_map:
        return findings

    with tempfile.TemporaryDirectory(prefix="eos-pr-static-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        kt_java_paths: List[Path] = []

        for rel_path, content in sorted(files_map.items()):
            norm_rel = rel_path.lstrip("/")
            if SECRET_FILE_RE.search(norm_rel):
                findings.append(
                    StaticFinding(
                        rule="SECRET_FILE_COMMITTED",
                        path=norm_rel,
                        line=1,
                        message="Sensitive secret/key material file touched in PR — must never be committed.",
                    )
                )

            dest = tmp_root / norm_rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(content, encoding="utf-8", errors="replace")

            suffix = dest.suffix.lower()
            if suffix in (".kt", ".java"):
                kt_java_paths.append(dest)
                lines = content.splitlines()
                has_scene_guard = "SceneContainerFlag" in content
                for idx, line_text in enumerate(lines, start=1):
                    if LEGACY_SCENE_LAZY_RE.search(line_text) and not has_scene_guard:
                        findings.append(
                            StaticFinding(
                                rule="SCENE_CONTAINER_LEGACY_LAZY",
                                path=norm_rel,
                                line=idx,
                                message=(
                                    "References legacy SceneContainer Lazy<*> controller without a "
                                    "SceneContainerFlag guard (crashes on Android 17 CP4A when enabled)."
                                ),
                            )
                        )
                    if (
                        ("SettingsLib/" in norm_rel or "/Spa/" in norm_rel or "ax_compose/" in norm_rel)
                        and EOS_HIDE_SETTING_RE.search(line_text)
                    ):
                        findings.append(
                            StaticFinding(
                                rule="SYSTEM_CURRENT_HIDE_API",
                                path=norm_rel,
                                line=idx,
                                message=(
                                    "References @hide Settings.Secure.EOS_* inside sdk_version='system_current' "
                                    "module; use literal string key instead."
                                ),
                            )
                        )
            elif suffix == ".xml":
                try:
                    ET.fromstring(content)
                except ET.ParseError as exc:
                    line_no = exc.position[0] if getattr(exc, "position", None) else 1
                    findings.append(
                        StaticFinding(
                            rule="MALFORMED_XML",
                            path=norm_rel,
                            line=int(line_no),
                            message=f"XML syntax error: {exc}",
                        )
                    )

        if kt_java_paths and boot_safety_script.is_file():
            proc = run_cmd(
                [sys.executable, "-B", str(boot_safety_script), *[str(p) for p in kt_java_paths]],
                timeout=30,
            )
            output = (proc.stdout or "") + "\n" + (proc.stderr or "")
            # check-boot-safety.py prints: [FAIL] <RULE> <path>:<line>: <message>
            line_re = re.compile(r"^\[FAIL\]\s+(?P<rule>[A-Z0-9_]+)\s+(?P<path>.+?):(?P<line>\d+):\s*(?P<msg>.+)$")
            for raw_line in output.splitlines():
                m = line_re.match(raw_line.strip())
                if not m:
                    continue
                raw_path = m.group("path")
                try:
                    rel = str(Path(raw_path).resolve().relative_to(tmp_root.resolve()))
                except ValueError:
                    rel = raw_path
                findings.append(
                    StaticFinding(
                        rule=m.group("rule"),
                        path=rel,
                        line=int(m.group("line")),
                        message=m.group("msg").strip(),
                    )
                )

    return findings


def fetch_pr_changed_text_files(pr: PullRequestRef, *, max_files: int = 40, max_bytes: int = 250_000) -> Dict[str, str]:
    """Fetch text contents of relevant changed files in a PR for deterministic static scan."""
    proc = run_cmd(
        [
            "gh",
            "api",
            f"repos/{pr.owner}/{pr.repo}/pulls/{pr.number}/files?per_page={min(max_files, 100)}",
        ],
        timeout=30,
    )
    if proc.returncode != 0:
        return {}
    entries = json.loads(proc.stdout)
    files_map: Dict[str, str] = {}
    ref = pr.head_sha or "HEAD"

    for entry in entries:
        if len(files_map) >= max_files:
            break
        status = str(entry.get("status") or "")
        if status == "removed":
            continue
        filename = str(entry.get("filename") or "")
        if not filename:
            continue
        is_secret = bool(SECRET_FILE_RE.search(filename))
        suffix = Path(filename).suffix.lower()
        if not is_secret and suffix not in (".kt", ".java", ".xml"):
            continue
        if is_secret:
            files_map[filename] = ""
            continue

        content_proc = run_cmd(
            [
                "gh",
                "api",
                f"repos/{pr.owner}/{pr.repo}/contents/{filename}?ref={ref}",
            ],
            timeout=20,
        )
        if content_proc.returncode != 0:
            continue
        try:
            blob = json.loads(content_proc.stdout)
            if int(blob.get("size") or 0) > max_bytes:
                continue
            raw_b64 = str(blob.get("content") or "")
            if not raw_b64:
                continue
            files_map[filename] = base64.b64decode(raw_b64).decode("utf-8", errors="replace")
        except (ValueError, KeyError, OSError):
            continue

    return files_map


def format_static_artifact(pr: PullRequestRef, findings: Sequence[StaticFinding]) -> str:
    header = [
        f"ExpressiveOS Deterministic Stability Pre-Scan for {pr.full_repo}#{pr.number} ({pr.head_sha[:12]})",
        f"Total deterministic findings: {len(findings)}",
        "",
    ]
    if not findings:
        header.append("No deterministic static boot-safety, XML, or secret-file violations detected.")
        return "\n".join(header) + "\n"
    for f in findings:
        header.append(f"- [{f.rule}] {f.path}:{f.line} — {f.message}")
    return "\n".join(header) + "\n"


def validate_provider_for_pr(provider: str, pr: Optional[PullRequestRef]) -> None:
    if provider == "gemini-free" and pr is not None and pr.is_private:
        raise ValueError(
            f"Refusing `--provider gemini-free` on private repository {pr.full_repo}. "
            "Use local `--provider mlx` so private code never leaves this machine."
        )


def build_pr_agent_env(
    *,
    base_env: Dict[str, str],
    provider: str,
    mlx_model: str,
    mlx_base_url: str,
    github_token: Optional[str],
    artifact_path: Optional[Path] = None,
    gemini_model: str = DEFAULT_GEMINI_FREE_MODEL,
) -> Dict[str, str]:
    env = dict(base_env)
    env["CONFIG__BOT_DISPLAY_NAME"] = (
        "ExpressiveOS PR Reviewer (MLX)" if provider == "mlx" else "ExpressiveOS PR Reviewer (Gemini Free)"
    )
    env["CONFIG__GIT_PROVIDER"] = "github"
    env["CONFIG__USE_REPO_SETTINGS_FILE"] = "true"
    env["CONFIG__USE_GLOBAL_SETTINGS_FILE"] = "true"
    env["CONFIG__GLOBAL_SETTINGS_REPO"] = ".github"
    env["CONFIG__REPO_CONTEXT_FILES"] = '["AGENTS.md"]'
    env["CONFIG__REPO_CONTEXT_FROM_DEFAULT_BRANCH"] = "true"
    env["CONFIG__LARGE_PATCH_POLICY"] = "clip"
    env["CONFIG__PATCH_EXTRA_LINES_BEFORE"] = "3"
    env["CONFIG__PATCH_EXTRA_LINES_AFTER"] = "1"
    env["CONFIG__AI_TIMEOUT"] = "240"
    env["CONFIG__NUM_RETRIES"] = "2"
    env["CONFIG__SYSTEM_INSTRUCTIONS"] = SYSTEM_INSTRUCTIONS
    env["PR_REVIEWER__EXTRA_RISKY_SHAPES"] = json.dumps(list(EXTRA_RISKY_SHAPES))
    env["PR_REVIEWER__INLINE_KEY_ISSUES"] = "true"
    env["PR_REVIEWER__PERSISTENT_COMMENT"] = "true"
    env["PR_REVIEWER__PERSISTENT_FINDING_STATE"] = "true"
    env["PR_REVIEWER__SHOW_PREVIOUS_FINDINGS_SUMMARY"] = "true"
    env["PR_REVIEWER__ENABLE_RISK_CHECKS"] = "true"
    env["PR_CODE_SUGGESTIONS__COMMITTABLE_CODE_SUGGESTIONS"] = "true"

    if github_token:
        env["GITHUB__USER_TOKEN"] = github_token
        env["GITHUB_TOKEN"] = github_token

    if provider == "mlx":
        model_id = mlx_model if mlx_model.startswith("openai/") else f"openai/{mlx_model}"
        env["CONFIG__MODEL"] = model_id
        env["CONFIG__FALLBACK_MODELS"] = "[]"
        env["CONFIG__CUSTOM_MODEL_MAX_TOKENS"] = "32768"
        env["CONFIG__MAX_TOKENS"] = "4096"
        env["OPENAI__API_BASE"] = mlx_base_url.rstrip("/")
        env["OPENAI__KEY"] = "mlx-local"
        env["OPENAI_API_BASE"] = mlx_base_url.rstrip("/")
        env["OPENAI_API_KEY"] = "mlx-local"
        env["PR_DESCRIPTION__ENABLE_PR_DIAGRAM"] = "false"
    elif provider == "gemini-free":
        api_key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_AI_STUDIO__GEMINI_API_KEY") or ""
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Export a Google AI Studio free-tier key or use `--provider mlx`."
            )
        env["CONFIG__MODEL"] = gemini_model
        env["CONFIG__FALLBACK_MODELS"] = "[]"
        env["GOOGLE_AI_STUDIO__GEMINI_API_KEY"] = api_key
    else:
        raise ValueError(f"Unsupported provider: {provider!r}")

    if artifact_path is not None:
        env["PR_AGENT_ARTIFACT_PATH"] = str(artifact_path)
        env["ARTIFACTS__ENABLE"] = "true"
        env["PR_REVIEWER__REQUIRE_ARTIFACT_FINDINGS"] = "true"
        env["ARTIFACTS__ARTIFACT_INSTRUCTIONS"] = (
            "These are deterministic ExpressiveOS static stability/boot-safety/XML/secret findings "
            "for this PR. Surface every confirmed violation as a concrete inline review finding."
        )

    return env


class MlxServerManager:
    """Starts and stops `mlx_lm.server` on demand with bounded timeouts."""

    def __init__(
        self,
        *,
        model: str,
        host: str = DEFAULT_MLX_HOST,
        port: int = DEFAULT_MLX_PORT,
        server_bin: Path = DEFAULT_MLX_SERVER_BIN,
    ) -> None:
        self.model = model
        self.host = host
        self.port = port
        self.server_bin = server_bin
        self._proc: Optional[subprocess.Popen[str]] = None
        self.last_used: float = 0.0

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}/v1"

    def is_healthy(self, timeout: float = 3.0) -> bool:
        try:
            with urllib.request.urlopen(f"{self.base_url}/models", timeout=timeout) as resp:
                return 200 <= resp.status < 300
        except (urllib.error.URLError, TimeoutError, OSError):
            return False

    def ensure_running(self, startup_timeout: int = 90) -> bool:
        """Ensure server is reachable. Returns True if this manager spawned it."""
        self.last_used = time.monotonic()
        if self.is_healthy():
            return False
        if not self.server_bin.is_file():
            raise FileNotFoundError(
                f"mlx_lm.server not found at {self.server_bin}. Install mlx-lm first."
            )
        cmd = [
            str(self.server_bin),
            "--model",
            self.model,
            "--host",
            self.host,
            "--port",
            str(self.port),
            "--kv-bits",
            "8",
            "--max-tokens",
            "4096",
            "--log-level",
            "WARNING",
        ]
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + startup_timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                err = (self._proc.stderr.read() if self._proc.stderr else "")[-800:]
                raise RuntimeError(f"mlx_lm.server exited prematurely (rc={self._proc.returncode}): {err}")
            if self.is_healthy(timeout=2.0):
                self.last_used = time.monotonic()
                return True
            time.sleep(1.0)
        self.stop()
        raise TimeoutError(f"mlx_lm.server did not become ready within {startup_timeout}s")

    def stop(self) -> None:
        if self._proc is None:
            return
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._proc.kill()
                self._proc.wait(timeout=5)
        self._proc = None

    def stop_if_idle(self, idle_seconds: int) -> bool:
        if self._proc is None:
            return False
        if (time.monotonic() - self.last_used) >= idle_seconds:
            self.stop()
            return True
        return False


def pr_agent_python(venv_dir: Path = DEFAULT_PR_AGENT_VENV) -> Path:
    py = venv_dir / "bin" / "python"
    if not py.is_file():
        raise FileNotFoundError(
            f"PR-Agent virtualenv not found at {py}. Run `tools/pr_reviewer/setup-mlx-reviewer.sh` first."
        )
    return py


def run_pr_agent_command(
    *,
    py_bin: Path,
    env: Dict[str, str],
    extra_config_path: Optional[Path],
    command: str,
    pr_url: Optional[str] = None,
    diff_file: Optional[Path] = None,
    output_file: Optional[Path] = None,
    timeout: int = 360,
) -> subprocess.CompletedProcess[str]:
    cmd: List[str] = [str(py_bin), "-m", "pr_agent.cli"]
    if extra_config_path is not None:
        cmd.append(f"--extra_config_url={extra_config_path}")
    if pr_url is not None:
        cmd.append(f"--pr_url={pr_url}")
    if diff_file is not None:
        cmd.append(f"--diff-file={diff_file}")
    if output_file is not None:
        cmd.append(f"--output={output_file}")
    cmd.append(command)
    return run_cmd(cmd, timeout=timeout, env=env)


def review_single_pr(
    pr: PullRequestRef,
    *,
    provider: str,
    mlx_model: str,
    mlx_manager: Optional[MlxServerManager],
    github_token: str,
    commands: Sequence[str],
    dry_run: bool,
    static_scan: bool,
    explicit_profile: Optional[str],
    output_dir: Optional[Path],
    venv_dir: Path,
) -> int:
    validate_provider_for_pr(provider, pr)
    profile_path = select_profile_path(pr.owner, pr.repo, explicit_profile)
    py_bin = pr_agent_python(venv_dir)

    if provider == "mlx" and mlx_manager is not None:
        mlx_manager.ensure_running()

    with tempfile.TemporaryDirectory(prefix="eos-pr-run-") as tmp_dir:
        tmp_path = Path(tmp_dir)
        artifact_file: Optional[Path] = None
        if static_scan:
            changed = fetch_pr_changed_text_files(pr)
            findings = scan_files_static(changed)
            artifact_file = tmp_path / "static-findings.txt"
            artifact_file.write_text(format_static_artifact(pr, findings), encoding="utf-8")
            print(f"[static-scan] {pr.state_key}: {len(findings)} deterministic finding(s)")

        env = build_pr_agent_env(
            base_env=dict(os.environ),
            provider=provider,
            mlx_model=mlx_model,
            mlx_base_url=mlx_manager.base_url if mlx_manager else f"http://{DEFAULT_MLX_HOST}:{DEFAULT_MLX_PORT}/v1",
            github_token=github_token,
            artifact_path=artifact_file,
        )

        effective_commands = list(commands)
        if dry_run:
            # PR-Agent --output with --pr_url supports review/improve (unpublished Markdown)
            effective_commands = ["review"]

        rc = 0
        for cmd_name in effective_commands:
            out_path: Optional[Path] = None
            if dry_run:
                target_dir = output_dir or (Path.home() / ".cache" / "eos-pr-review" / "dry-run")
                target_dir.mkdir(parents=True, exist_ok=True)
                safe_name = f"{pr.owner}__{pr.repo}__{pr.number}.md"
                out_path = target_dir / safe_name

            print(f"[pr-agent] running `{cmd_name}` on {pr.url} (profile={profile_path.name}, dry_run={dry_run})", flush=True)
            proc = run_pr_agent_command(
                py_bin=py_bin,
                env=env,
                extra_config_path=profile_path,
                command=cmd_name,
                pr_url=pr.url,
                output_file=out_path,
                timeout=360,
            )
            if mlx_manager is not None:
                mlx_manager.last_used = time.monotonic()
            if proc.returncode != 0:
                print(f"[error] `{cmd_name}` failed on {pr.url} (rc={proc.returncode})", file=sys.stderr, flush=True)
                if proc.stdout:
                    print(proc.stdout[:2000], file=sys.stderr, flush=True)
                if proc.stderr:
                    print(proc.stderr[-1500:], file=sys.stderr, flush=True)
                rc = proc.returncode
            else:
                if out_path and out_path.is_file():
                    print(f"[dry-run] saved review output to {out_path}", flush=True)
                else:
                    print(f"[ok] `{cmd_name}` completed for {pr.url}", flush=True)
        return rc


def record_pr_state(
    state_path: Path,
    state: Dict[str, Dict[str, str]],
    pr: PullRequestRef,
    *,
    status: str,
) -> None:
    if not pr.head_sha:
        return
    state[pr.state_key] = {
        "head_sha": pr.head_sha,
        "status": status,
        "reviewed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    save_state(state_path, state)


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="eos-pr-review",
        description="Zero-cost local M1 Pro MLX + PR-Agent OSS reviewer across ExpressiveOS & Device Central.",
    )
    p.add_argument("target", nargs="?", help="GitHub PR URL, or `doctor` for model/environment check")
    p.add_argument("--all-open", action="store_true", help="Discover and review all open/Draft PRs across Expressive orgs & Device Central")
    p.add_argument("--watch", action="store_true", help="Continuously poll open/Draft PRs (launchd mode) with idle MLX auto-unload")
    p.add_argument("--diff-file", type=Path, help="Review a local unified diff file (plain-diff mode, never posts to GitHub)")
    p.add_argument("--output", type=Path, help="Output Markdown path for --diff-file or directory for --dry-run")
    p.add_argument("--provider", choices=("mlx", "gemini-free"), default="mlx", help="LLM provider (default: mlx)")
    p.add_argument("--model", default="7b", help="MLX preset (7b, 14b) or Hugging Face MLX model repo ID")
    p.add_argument("--host", default=DEFAULT_MLX_HOST, help="MLX server bind host (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=DEFAULT_MLX_PORT, help="MLX server port (default: 8080)")
    p.add_argument("--commands", default="describe,review", help="Comma-separated PR-Agent commands (default: describe,review)")
    p.add_argument("--profile", choices=("expressiveos", "expressiveos-devices", "expressiveos-asb", "device-central"), help="Override org profile")
    p.add_argument("--dry-run", action="store_true", help="Generate unpublished local Markdown review without posting to GitHub")
    p.add_argument("--no-static-scan", action="store_true", help="Skip deterministic check-boot-safety/XML/secret pre-scan")
    p.add_argument("--force", action="store_true", help="Re-review even if HEAD SHA was already reviewed")
    p.add_argument("--keep-server", action="store_true", help="Do not stop a newly started mlx_lm.server on exit")
    p.add_argument("--interval", type=int, default=180, help="Watch poll interval in seconds (default: 180)")
    p.add_argument("--idle-unload", type=int, default=120, help="Seconds of inactivity before stopping MLX in --watch mode (default: 120)")
    p.add_argument("--limit", type=int, default=30, help="Max open PRs per --all-open / --watch cycle (default: 30)")
    p.add_argument("--state-file", type=Path, default=DEFAULT_STATE_PATH, help="State JSON file for SHA deduplication")
    p.add_argument("--venv", type=Path, default=DEFAULT_PR_AGENT_VENV, help="PR-Agent Python virtualenv directory")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    mlx_model = resolve_mlx_model(args.model)
    commands = [c.strip() for c in args.commands.split(",") if c.strip()]
    mlx_manager = MlxServerManager(model=mlx_model, host=args.host, port=args.port) if args.provider == "mlx" else None
    spawned = False

    def _cleanup(*_args: object) -> None:
        if mlx_manager is not None and not args.keep_server:
            mlx_manager.stop()

    signal.signal(signal.SIGTERM, lambda *a: (_cleanup(), sys.exit(0)))

    try:
        if args.target == "doctor":
            if mlx_manager is not None:
                spawned = mlx_manager.ensure_running()
            py_bin = pr_agent_python(args.venv)
            env = build_pr_agent_env(
                base_env=dict(os.environ),
                provider=args.provider,
                mlx_model=mlx_model,
                mlx_base_url=mlx_manager.base_url if mlx_manager else f"http://{args.host}:{args.port}/v1",
                github_token=None,
            )
            proc = run_pr_agent_command(
                py_bin=py_bin,
                env=env,
                extra_config_path=None,
                command="doctor",
                timeout=120,
            )
            sys.stdout.write(proc.stdout)
            sys.stderr.write(proc.stderr)
            return proc.returncode

        if args.diff_file is not None:
            if not args.diff_file.is_file():
                print(f"Diff file not found: {args.diff_file}", file=sys.stderr)
                return 2
            if mlx_manager is not None:
                spawned = mlx_manager.ensure_running()
            py_bin = pr_agent_python(args.venv)
            profile_path = select_profile_path("denson9874", "Denson9874-Device-Central", args.profile)
            out_path = args.output or Path(tempfile.gettempdir()) / f"eos-diff-review-{int(time.time())}.md"
            env = build_pr_agent_env(
                base_env=dict(os.environ),
                provider=args.provider,
                mlx_model=mlx_model,
                mlx_base_url=mlx_manager.base_url if mlx_manager else f"http://{args.host}:{args.port}/v1",
                github_token=None,
            )
            proc = run_pr_agent_command(
                py_bin=py_bin,
                env=env,
                extra_config_path=profile_path,
                command="review",
                diff_file=args.diff_file.resolve(),
                output_file=out_path,
                timeout=360,
            )
            sys.stdout.write(proc.stdout)
            sys.stderr.write(proc.stderr)
            if proc.returncode == 0 and out_path.is_file():
                print(f"[ok] diff review written to {out_path}")
            return proc.returncode

        if args.watch:
            print(
                f"[watch] polling ExpressiveOS orgs & Device Central every {args.interval}s "
                f"(provider={args.provider}, model={mlx_model}, idle_unload={args.idle_unload}s)",
                flush=True,
            )
            while True:
                try:
                    token = get_gh_token()
                    state = load_state(args.state_file)
                    prs = discover_open_prs(limit=args.limit)
                    pending = [pr for pr in prs if should_review_pr(pr, state, force=args.force)]
                    for pr in pending:
                        try:
                            rc = review_single_pr(
                                pr,
                                provider=args.provider,
                                mlx_model=mlx_model,
                                mlx_manager=mlx_manager,
                                github_token=token,
                                commands=commands,
                                dry_run=args.dry_run,
                                static_scan=not args.no_static_scan,
                                explicit_profile=args.profile,
                                output_dir=args.output,
                                venv_dir=args.venv,
                            )
                            if not args.dry_run:
                                record_pr_state(
                                    args.state_file,
                                    state,
                                    pr,
                                    status="ok" if rc == 0 else f"error:{rc}",
                                )
                        except subprocess.TimeoutExpired as exc:
                            print(
                                f"[watch-timeout] {pr.state_key}@{pr.head_sha[:12]} timed out ({exc}); "
                                "recording SHA to avoid retry loop until next commit",
                                file=sys.stderr,
                                flush=True,
                            )
                            if mlx_manager is not None:
                                mlx_manager.last_used = time.monotonic()
                            if not args.dry_run:
                                record_pr_state(args.state_file, state, pr, status="timeout")
                    if mlx_manager is not None and mlx_manager.stop_if_idle(args.idle_unload):
                        print("[watch] unloaded idle mlx_lm.server to free unified RAM", flush=True)
                except Exception as exc:
                    print(f"[watch-error] {exc}", file=sys.stderr, flush=True)
                time.sleep(max(args.interval, 30))

        if args.all_open:
            token = get_gh_token()
            state = load_state(args.state_file)
            prs = discover_open_prs(limit=args.limit)
            pending = [pr for pr in prs if should_review_pr(pr, state, force=args.force)]
            print(f"[all-open] discovered {len(prs)} open PR(s), {len(pending)} needing review", flush=True)
            overall_rc = 0
            for pr in pending:
                try:
                    rc = review_single_pr(
                        pr,
                        provider=args.provider,
                        mlx_model=mlx_model,
                        mlx_manager=mlx_manager,
                        github_token=token,
                        commands=commands,
                        dry_run=args.dry_run,
                        static_scan=not args.no_static_scan,
                        explicit_profile=args.profile,
                        output_dir=args.output,
                        venv_dir=args.venv,
                    )
                    if not args.dry_run:
                        record_pr_state(
                            args.state_file,
                            state,
                            pr,
                            status="ok" if rc == 0 else f"error:{rc}",
                        )
                    if rc != 0:
                        overall_rc = rc
                except subprocess.TimeoutExpired as exc:
                    print(f"[timeout] {pr.state_key}: {exc}", file=sys.stderr, flush=True)
                    if not args.dry_run:
                        record_pr_state(args.state_file, state, pr, status="timeout")
                    overall_rc = 124
            return overall_rc

        if not args.target:
            build_arg_parser().print_help()
            return 2

        token = get_gh_token()
        pr = fetch_pr_metadata(parse_pr_url(args.target))
        if is_repo_excluded(pr.owner, pr.repo) and not args.force:
            print(f"[skip] {pr.full_repo} is excluded (binary LFS store); pass --force to override")
            return 0
        state = load_state(args.state_file)
        if not should_review_pr(pr, state, force=args.force) and not args.dry_run:
            print(f"[skip] {pr.state_key} at {pr.head_sha[:12]} already reviewed (pass --force to re-run)")
            return 0

        rc = review_single_pr(
            pr,
            provider=args.provider,
            mlx_model=mlx_model,
            mlx_manager=mlx_manager,
            github_token=token,
            commands=commands,
            dry_run=args.dry_run,
            static_scan=not args.no_static_scan,
            explicit_profile=args.profile,
            output_dir=args.output,
            venv_dir=args.venv,
        )
        if rc == 0 and not args.dry_run:
            state[pr.state_key] = {
                "head_sha": pr.head_sha,
                "reviewed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            save_state(args.state_file, state)
        return rc
    finally:
        if mlx_manager is not None and not args.keep_server:
            mlx_manager.stop()


if __name__ == "__main__":
    raise SystemExit(main())
