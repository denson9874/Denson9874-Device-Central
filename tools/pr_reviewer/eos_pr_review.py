#!/usr/bin/env python3
"""Zero-cost ExpressiveOS AI PR Reviewer & org watcher.

Covers all repositories across:
  - ExpressiveOS (excluding blobs)
  - ExpressiveOS-Devices
  - ExpressiveOS-ASB
  - denson9874/Denson9874-Device-Central
  - denson9874/ExpressiveLauncher
  - denson9874/expressiveos_ota

Defaults to headless `agy` Gemini (`--provider agy-gemini`, model
`gemini-4-carbon-low` via Google AI Ultra — zero standalone GEMINI_API_KEY
needed, ~26s turnaround on multi-chunk PRs; use `--agy-model gemini-4-carbon-high`
for deep audits; works on both public and private repos, pre-splits large diffs into
<=38 KB / <=680-line chunks in a temp bundle dir, and runs from an isolated
`/tmp` CWD per Rule §9). Retains local `--provider mlx` (`mlx_lm.server` +
The-PR-Agent) and public-only `--provider gemini-free` as opt-in fallbacks.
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
DEFAULT_AGY_BIN = Path(os.environ.get("EOS_AGY_BIN") or (Path.home() / ".local" / "bin" / "agy"))
DEFAULT_STATE_PATH = Path.home() / ".cache" / "eos-pr-review" / "state.json"

DEFAULT_PROVIDER = "agy-gemini"
DEFAULT_AGY_GEMINI_MODEL = "gemini-4-carbon-low"
DEFAULT_MLX_MODEL_PRESET = "7b"
AGY_DIFF_CHUNK_MAX_BYTES = 38_000
AGY_DIFF_CHUNK_MAX_LINES = 680
AGY_PROMPT_MAX_BYTES = 60_000
AGY_DEFAULT_PRINT_TIMEOUT = 300
AGY_DOCTOR_PRINT_TIMEOUT = 60
AGY_REVIEW_COMMENT_MARKER = "<!-- eos-pr-review-gemini -->"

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


def resolve_mlx_model(model_arg: Optional[str]) -> str:
    raw = (model_arg or DEFAULT_MLX_MODEL_PRESET).strip()
    key = raw.lower()
    return MLX_MODEL_PRESETS.get(key, raw)


def resolve_agy_model(agy_model: Optional[str] = None, model_arg: Optional[str] = None) -> str:
    if agy_model and agy_model.strip():
        return agy_model.strip()
    if model_arg and model_arg.strip():
        return model_arg.strip()
    return DEFAULT_AGY_GEMINI_MODEL


def resolve_gemini_free_model(model_arg: Optional[str] = None) -> str:
    if model_arg and model_arg.strip():
        return model_arg.strip()
    return DEFAULT_GEMINI_FREE_MODEL


def run_cmd(
    cmd: Sequence[str],
    *,
    timeout: int,
    env: Optional[Dict[str, str]] = None,
    cwd: Optional[Path] = None,
    input_text: Optional[str] = None,
    check: bool = False,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        list(cmd),
        input=input_text,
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
            "Use `--provider agy-gemini` (Google AI Ultra) or local `--provider mlx` instead."
        )


def _tmp_root_dir() -> Optional[str]:
    return "/tmp" if Path("/tmp").is_dir() else None


def _split_long_utf8_line(line: str, max_bytes: int) -> List[str]:
    """Split a single line so each piece plus trailing newline fits within max_bytes UTF-8 bytes."""
    budget = max(max_bytes - 1, 1)
    if len(line.encode("utf-8")) <= budget:
        return [line]
    pieces: List[str] = []
    cur_chars: List[str] = []
    cur_bytes = 0
    for ch in line:
        ch_bytes = len(ch.encode("utf-8"))
        if cur_chars and cur_bytes + ch_bytes > budget:
            pieces.append("".join(cur_chars))
            cur_chars = [ch]
            cur_bytes = ch_bytes
        else:
            cur_chars.append(ch)
            cur_bytes += ch_bytes
    if cur_chars:
        pieces.append("".join(cur_chars))
    return pieces


def split_diff_into_chunks(
    diff_text: str,
    *,
    max_bytes: int = AGY_DIFF_CHUNK_MAX_BYTES,
    max_lines: int = AGY_DIFF_CHUNK_MAX_LINES,
) -> List[str]:
    """Split a unified diff into chunks each <= max_bytes UTF-8 bytes and <= max_lines lines."""
    if not diff_text or not diff_text.strip():
        return []
    if max_bytes < 16 or max_lines < 1:
        raise ValueError(f"Invalid chunk limits: max_bytes={max_bytes}, max_lines={max_lines}")

    raw_lines = diff_text.splitlines()
    sections: List[List[str]] = []
    current_section: List[str] = []
    for line in raw_lines:
        if line.startswith("diff --git ") and current_section:
            sections.append(current_section)
            current_section = [line]
        else:
            current_section.append(line)
    if current_section:
        sections.append(current_section)

    chunks: List[str] = []
    cur_lines: List[str] = []
    cur_bytes = 0

    def _flush() -> None:
        nonlocal cur_lines, cur_bytes
        if cur_lines:
            chunks.append("\n".join(cur_lines) + "\n")
            cur_lines = []
            cur_bytes = 0

    for section in sections:
        expanded: List[str] = []
        for line in section:
            expanded.extend(_split_long_utf8_line(line, max_bytes))
        sec_bytes = sum(len(ln.encode("utf-8")) + 1 for ln in expanded)

        if len(expanded) <= max_lines and sec_bytes <= max_bytes:
            if cur_lines and (len(cur_lines) + len(expanded) > max_lines or cur_bytes + sec_bytes > max_bytes):
                _flush()
            cur_lines.extend(expanded)
            cur_bytes += sec_bytes
        else:
            _flush()
            for line in expanded:
                ln_bytes = len(line.encode("utf-8")) + 1
                if cur_lines and (len(cur_lines) + 1 > max_lines or cur_bytes + ln_bytes > max_bytes):
                    _flush()
                cur_lines.append(line)
                cur_bytes += ln_bytes

    _flush()
    return chunks


def load_profile_instructions(profile_path: Path) -> str:
    """Render system + org-profile review instructions from a TOML profile file."""
    sections = [
        "# ExpressiveOS Standing Review Invariants",
        SYSTEM_INSTRUCTIONS,
    ]
    if profile_path.is_file():
        data = tomllib.loads(profile_path.read_text(encoding="utf-8"))
        pr_rev = data.get("pr_reviewer") or {}
        extra = str(pr_rev.get("extra_instructions") or "").strip()
        if extra:
            sections.append(f"\n# Org Profile Instructions ({profile_path.name})\n{extra}")
        sensitive = pr_rev.get("sensitive_paths") or []
        if sensitive:
            paths_md = "\n".join(f"- `{p}`" for p in sensitive)
            sections.append(f"\n# Sensitive Paths\n{paths_md}")
    return "\n\n".join(sections) + "\n"


def fetch_pr_view_metadata(pr: PullRequestRef) -> Dict[str, object]:
    """Fetch extended PR metadata via `gh pr view` with safe fallback."""
    proc = run_cmd(
        [
            "gh",
            "pr",
            "view",
            str(pr.number),
            "-R",
            pr.full_repo,
            "--json",
            "number,title,body,author,baseRefName,headRefName,headRefOid,isDraft,url,files,additions,deletions,changedFiles",
        ],
        timeout=30,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        try:
            data = json.loads(proc.stdout)
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            pass
    return {
        "number": pr.number,
        "title": pr.title,
        "body": "",
        "author": {"login": pr.author_type},
        "baseRefName": "",
        "headRefName": "",
        "headRefOid": pr.head_sha,
        "isDraft": pr.is_draft,
        "url": pr.url,
        "files": [],
        "additions": 0,
        "deletions": 0,
        "changedFiles": 0,
    }


def fetch_pr_unified_diff(pr: PullRequestRef) -> str:
    """Fetch unified PR diff via `gh pr diff`."""
    proc = run_cmd(
        [
            "gh",
            "pr",
            "diff",
            str(pr.number),
            "-R",
            pr.full_repo,
        ],
        timeout=60,
        check=True,
    )
    return proc.stdout


def build_agy_review_bundle(
    bundle_dir: Path,
    *,
    diff_text: str,
    profile_path: Path,
    pr: Optional[PullRequestRef] = None,
    pr_view: Optional[Dict[str, object]] = None,
    static_artifact_text: Optional[str] = None,
    diff_label: Optional[str] = None,
    max_chunk_bytes: int = AGY_DIFF_CHUNK_MAX_BYTES,
    max_chunk_lines: int = AGY_DIFF_CHUNK_MAX_LINES,
) -> Tuple[Path, List[Path]]:
    """Populate a temp bundle directory with summary, profile instructions, static scan, and chunked diff."""
    bundle_dir.mkdir(parents=True, exist_ok=True)
    chunks = split_diff_into_chunks(diff_text, max_bytes=max_chunk_bytes, max_lines=max_chunk_lines)
    chunk_paths: List[Path] = []
    chunk_manifest: List[str] = []
    for idx, chunk in enumerate(chunks, start=1):
        name = f"diff_part_{idx:02d}.patch"
        dest = bundle_dir / name
        dest.write_text(chunk, encoding="utf-8")
        chunk_paths.append(dest)
        chunk_manifest.append(
            f"- `{name}` ({len(chunk.splitlines())} lines, {len(chunk.encode('utf-8'))} bytes)"
        )

    instructions_path = bundle_dir / "profile-instructions.txt"
    instructions_path.write_text(load_profile_instructions(profile_path), encoding="utf-8")

    has_static = static_artifact_text is not None
    if static_artifact_text is not None:
        (bundle_dir / "static-findings.txt").write_text(static_artifact_text, encoding="utf-8")

    summary_lines: List[str] = ["# ExpressiveOS PR Review Bundle", ""]
    if pr is not None:
        meta = pr_view or {}
        title = str(meta.get("title") or pr.title or "(untitled)")
        author_obj = meta.get("author")
        author_login = (
            str(author_obj.get("login") or "") if isinstance(author_obj, dict) else str(author_obj or "")
        ) or pr.author_type
        base_ref = str(meta.get("baseRefName") or "")
        head_ref = str(meta.get("headRefName") or "")
        head_sha = str(meta.get("headRefOid") or pr.head_sha)
        is_draft = bool(meta.get("isDraft") if "isDraft" in meta else pr.is_draft)
        additions = meta.get("additions")
        deletions = meta.get("deletions")
        changed_files = meta.get("changedFiles")
        summary_lines.extend(
            [
                f"- **Repository:** `{pr.full_repo}` ({'private' if pr.is_private else 'public'})",
                f"- **PR:** `#{pr.number}` — {title}",
                f"- **URL:** {pr.url}",
                f"- **Author:** `{author_login}` | **Draft:** `{is_draft}`",
                f"- **Branches:** `{head_ref or 'head'}` -> `{base_ref or 'base'}` (`{head_sha[:12]}`)",
                f"- **Profile:** `{profile_path.name}`",
            ]
        )
        if changed_files is not None:
            summary_lines.append(
                f"- **Stats:** {changed_files} file(s), +{additions or 0} / -{deletions or 0}"
            )
        files_list = meta.get("files") or []
        if isinstance(files_list, list) and files_list:
            summary_lines.append("")
            summary_lines.append("## Changed Files")
            for item in files_list[:120]:
                if isinstance(item, dict) and item.get("path"):
                    adds = item.get("additions", 0)
                    dels = item.get("deletions", 0)
                    summary_lines.append(f"- `{item['path']}` (+{adds}/-{dels})")
            if len(files_list) > 120:
                summary_lines.append(f"- ... ({len(files_list) - 120} more files)")
        body = str(meta.get("body") or "").strip()
        if body:
            if len(body) > 6000:
                body = body[:6000] + "\n... [PR description truncated]"
            summary_lines.extend(["", "## PR Description", body])
    else:
        summary_lines.extend(
            [
                f"- **Mode:** Local unified diff review (`{diff_label or 'diff.patch'}`)",
                f"- **Profile:** `{profile_path.name}`",
            ]
        )

    summary_lines.extend(
        [
            "",
            "## Bundle Files",
            "- `profile-instructions.txt` — ExpressiveOS standing invariants & org checklist",
        ]
    )
    if has_static:
        summary_lines.append("- `static-findings.txt` — Deterministic boot-safety/XML/secret pre-scan results")
    if chunk_manifest:
        summary_lines.extend(chunk_manifest)
    else:
        summary_lines.append("- *(Unified diff is empty — no changed lines to review.)*")

    summary_path = bundle_dir / "summary.md"
    summary_path.write_text("\n".join(summary_lines) + "\n", encoding="utf-8")
    return summary_path, chunk_paths


def build_agy_review_prompt(
    bundle_dir: Path,
    chunk_paths: Sequence[Path],
    *,
    has_static_findings: bool,
    pr: Optional[PullRequestRef] = None,
) -> str:
    """Build a compact prompt (<4 KB) pointing headless agy to the bundle directory."""
    files_to_read = ["summary.md", "profile-instructions.txt"]
    if has_static_findings:
        files_to_read.append("static-findings.txt")
    files_to_read.extend(p.name for p in chunk_paths)
    file_list = ", ".join(f"`{name}`" for name in files_to_read)
    target_desc = f"PR {pr.full_repo}#{pr.number}" if pr is not None else "local unified diff"
    return (
        f"You are reviewing {target_desc} for ExpressiveOS. "
        f"Read ONLY these bundle files inside `{bundle_dir}` in a single parallel batch: {file_list}. "
        "Do NOT read any SKILL.md files, plugin docs, or files outside that bundle directory. "
        "Do NOT run shell commands, search the web, invoke subagents, or modify any files. "
        "After reading the bundle files, immediately output ONLY a clean, concise GitHub-flavored Markdown review with these exact sections:\n"
        "## Summary\n"
        "(2-4 concise bullets explaining what changed)\n\n"
        "## Verdict\n"
        "One of `APPROVE`, `COMMENT`, or `REQUEST CHANGES` followed by a 1-sentence justification.\n\n"
        "## Key Findings\n"
        "List concrete defects ordered by severity (`BLOCKER`, `MAJOR`, `MINOR`) with exact repo-relative `path:line` in backticks and concrete fix. "
        "Only report issues directly supported by the diff or `static-findings.txt`. "
        "If none, write `None — no defects found in the reviewed diff.`\n\n"
        "## Deterministic Pre-Scan & Security\n"
        "Confirm status of `static-findings.txt` (if present) and verify secret hygiene (no keybox.xml, *.pk8, *.jks, .env, tokens).\n\n"
        "## Residual Risks\n"
        "Short list of edge cases or follow-ups to verify, or `None noted.`\n\n"
        "STRICT RULES: Never include Mermaid diagrams (no ```mermaid blocks) and never include `file:///tmp/...` links. "
        "Do not ask to remove untouched Tricky Store / Play Integrity Fix / BakaSU features; flag only NEW bypass/keybox logic. "
        "Skip formatting nitpicks."
    )


def build_agy_command(
    *,
    agy_bin: Path,
    model: str,
    prompt: str,
    bundle_dir: Optional[Path] = None,
    print_timeout: int = AGY_DEFAULT_PRINT_TIMEOUT,
) -> List[str]:
    """Construct headless `agy` CLI command adhering strictly to Rule §9."""
    if len(prompt.encode("utf-8")) > AGY_PROMPT_MAX_BYTES:
        raise ValueError(
            f"Refusing to pass >{AGY_PROMPT_MAX_BYTES} bytes in agy `-p=` argv; place diffs in bundle_dir instead."
        )
    cmd: List[str] = [
        str(agy_bin),
        "--model",
        model,
        "--sandbox",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
    ]
    if bundle_dir is not None:
        cmd.extend(["--add-dir", str(bundle_dir)])
    cmd.extend(
        [
            "--output-format",
            "stream-json",
            "--print-timeout",
            f"{int(print_timeout)}s",
            f"-p={prompt}",
        ]
    )
    return cmd


def parse_agy_stream_json(raw_stdout: str) -> str:
    """Extract the final Markdown response from `agy --output-format stream-json` NDJSON."""
    result_event: Optional[Dict[str, object]] = None
    error_messages: List[str] = []
    delta_chunks: List[str] = []

    for raw_line in raw_stdout.splitlines():
        line = raw_line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue

        ev_type = str(obj.get("event") or "").strip().lower()
        if ev_type == "result":
            result_event = obj
        elif ev_type == "error":
            err_obj = obj.get("error")
            if isinstance(err_obj, dict):
                error_messages.append(str(err_obj.get("message") or err_obj))
            else:
                error_messages.append(str(err_obj or obj.get("message") or obj))
        elif ev_type == "step_update":
            step = obj.get("step_update")
            if isinstance(step, dict) and step.get("step_type") == "agent_response":
                delta = step.get("text_delta")
                if isinstance(delta, str):
                    delta_chunks.append(delta)

    if result_event is None:
        detail = "; ".join(error_messages) if error_messages else raw_stdout.strip()[-600:]
        raise RuntimeError(f"No 'result' event found in agy stream-json output: {detail or '(empty stdout)'}")

    payload = result_event.get("result")
    res_dict: Dict[str, object] = payload if isinstance(payload, dict) else result_event

    if res_dict.get("is_error") is True or result_event.get("is_error") is True:
        err_detail = res_dict.get("error") or res_dict.get("response") or result_event.get("error") or res_dict
        raise RuntimeError(f"agy stream-json reported error: {err_detail}")

    status = res_dict.get("status") if "status" in res_dict else result_event.get("status")
    if status is not None and str(status).strip().upper() != "SUCCESS":
        err_detail = res_dict.get("error") or res_dict.get("response") or res_dict
        raise RuntimeError(f"agy stream-json non-SUCCESS status ({status}): {err_detail}")

    response = res_dict.get("response")
    if not isinstance(response, str) or not response.strip():
        alt = result_event.get("response")
        if isinstance(alt, str) and alt.strip():
            response = alt
        elif delta_chunks and "".join(delta_chunks).strip():
            response = "".join(delta_chunks)
        else:
            raise RuntimeError("Empty response in agy stream-json result event")

    return response.strip()


def sanitize_review_markdown(markdown_text: str) -> str:
    """Strip any accidental Mermaid fenced blocks and local /tmp file:// links."""
    cleaned = re.sub(r"```mermaid\b[\s\S]*?```", "", markdown_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"\[([^\]]+)\]\(file:///(?:private/)?tmp/[^)]+\)", r"`\1`", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def run_agy_prompt(
    *,
    agy_bin: Path,
    model: str,
    prompt: str,
    bundle_dir: Optional[Path] = None,
    print_timeout: int = AGY_DEFAULT_PRINT_TIMEOUT,
) -> str:
    """Execute headless `agy` from an isolated `/tmp` CWD and parse stream-json output."""
    if not agy_bin.is_file():
        raise FileNotFoundError(f"agy CLI binary not found at {agy_bin}")
    cmd = build_agy_command(
        agy_bin=agy_bin,
        model=model,
        prompt=prompt,
        bundle_dir=bundle_dir,
        print_timeout=print_timeout,
    )
    with tempfile.TemporaryDirectory(prefix="eos-agy-cwd-", dir=_tmp_root_dir()) as cwd_dir:
        proc = run_cmd(
            cmd,
            timeout=int(print_timeout) + 30,
            cwd=Path(cwd_dir),
        )
    if proc.returncode != 0:
        err_tail = (proc.stderr or proc.stdout or "").strip()[-800:]
        raise RuntimeError(f"agy exited with rc={proc.returncode}: {err_tail}")
    return parse_agy_stream_json(proc.stdout)


def format_agy_pr_review_comment(
    pr: PullRequestRef,
    review_md: str,
    *,
    model: str,
    profile_name: str,
    static_findings_count: Optional[int] = None,
) -> str:
    """Wrap Gemini review Markdown with persistent comment marker and concise metadata header."""
    body = sanitize_review_markdown(review_md)
    sha_short = pr.head_sha[:12] if pr.head_sha else "HEAD"
    static_part = (
        f" | **Static Pre-Scan:** `{static_findings_count}` finding(s)"
        if static_findings_count is not None
        else ""
    )
    return (
        f"{AGY_REVIEW_COMMENT_MARKER}\n"
        f"# ExpressiveOS PR Review (Gemini)\n\n"
        f"> **Provider:** `agy-gemini` | **Model:** `{model}` | **Commit:** `{sha_short}` | "
        f"**Profile:** `{profile_name}`{static_part}\n\n"
        f"{body}\n"
    )


def upsert_pr_review_comment(
    pr: PullRequestRef,
    body: str,
    *,
    marker: str = AGY_REVIEW_COMMENT_MARKER,
) -> Tuple[str, Optional[int]]:
    """Update existing persistent marker comment in place, or create one via `gh pr comment`."""
    list_proc = run_cmd(
        [
            "gh",
            "api",
            "--paginate",
            "--slurp",
            f"repos/{pr.owner}/{pr.repo}/issues/{pr.number}/comments",
        ],
        timeout=30,
        check=True,
    )
    existing_id: Optional[int] = None
    raw = list_proc.stdout.strip()
    if raw:
        parsed = json.loads(raw)
        comments: List[Dict[str, object]] = []
        if isinstance(parsed, list):
            for entry in parsed:
                if isinstance(entry, list):
                    comments.extend(c for c in entry if isinstance(c, dict))
                elif isinstance(entry, dict):
                    comments.append(entry)
        for comment in comments:
            if marker in str(comment.get("body") or ""):
                cid = comment.get("id")
                if isinstance(cid, int):
                    existing_id = cid

    if existing_id is not None:
        run_cmd(
            [
                "gh",
                "api",
                "-X",
                "PATCH",
                f"repos/{pr.owner}/{pr.repo}/issues/comments/{existing_id}",
                "--input",
                "-",
            ],
            timeout=30,
            input_text=json.dumps({"body": body}),
            check=True,
        )
        return ("updated", existing_id)

    with tempfile.TemporaryDirectory(prefix="eos-pr-comment-", dir=_tmp_root_dir()) as tmp_dir:
        body_path = Path(tmp_dir) / "review.md"
        body_path.write_text(body, encoding="utf-8")
        run_cmd(
            [
                "gh",
                "pr",
                "comment",
                str(pr.number),
                "-R",
                pr.full_repo,
                "--body-file",
                str(body_path),
            ],
            timeout=30,
            check=True,
        )
    return ("created", None)


def run_agy_doctor(
    *,
    agy_bin: Path = DEFAULT_AGY_BIN,
    model: str = DEFAULT_AGY_GEMINI_MODEL,
    print_timeout: int = AGY_DOCTOR_PRINT_TIMEOUT,
) -> Tuple[int, str]:
    """Run a fast 1-token GEMINI_OK smoke test via headless `agy`."""
    try:
        response = run_agy_prompt(
            agy_bin=agy_bin,
            model=model,
            prompt="Reply with exactly one word: GEMINI_OK",
            bundle_dir=None,
            print_timeout=print_timeout,
        )
    except Exception as exc:
        return (
            1,
            f"provider: agy-gemini\nagy_bin: {agy_bin}\nmodel: {model}\nstatus: ERROR\ndetail: {exc}\n",
        )
    token = response.strip().splitlines()[0].strip() if response.strip() else ""
    if "GEMINI_OK" not in response.upper():
        return (
            1,
            f"provider: agy-gemini\nagy_bin: {agy_bin}\nmodel: {model}\nstatus: ERROR\n"
            f"detail: unexpected smoke-test response: {token!r}\n",
        )
    return (
        0,
        f"provider: agy-gemini\nagy_bin: {agy_bin}\nmodel: {model}\nstatus: OK\nsmoke_test: {token}\n",
    )


def review_single_pr_agy(
    pr: PullRequestRef,
    *,
    agy_model: str,
    agy_bin: Path,
    print_timeout: int,
    dry_run: bool,
    static_scan: bool,
    explicit_profile: Optional[str],
    output_dir: Optional[Path],
) -> int:
    """Review a single PR using headless `agy` Gemini with chunked temp bundle."""
    validate_provider_for_pr("agy-gemini", pr)
    profile_path = select_profile_path(pr.owner, pr.repo, explicit_profile)

    static_text: Optional[str] = None
    static_count: Optional[int] = None
    if static_scan:
        changed = fetch_pr_changed_text_files(pr)
        findings = scan_files_static(changed)
        static_count = len(findings)
        static_text = format_static_artifact(pr, findings)
        print(f"[static-scan] {pr.state_key}: {static_count} deterministic finding(s)", flush=True)

    pr_view = fetch_pr_view_metadata(pr)
    diff_text = fetch_pr_unified_diff(pr)

    with tempfile.TemporaryDirectory(prefix="eos-pr-bundle-", dir=_tmp_root_dir()) as bundle_tmp:
        bundle_dir = Path(bundle_tmp)
        _, chunk_paths = build_agy_review_bundle(
            bundle_dir,
            diff_text=diff_text,
            profile_path=profile_path,
            pr=pr,
            pr_view=pr_view,
            static_artifact_text=static_text,
        )
        prompt = build_agy_review_prompt(
            bundle_dir,
            chunk_paths,
            has_static_findings=static_text is not None,
            pr=pr,
        )
        print(
            f"[agy-gemini] reviewing {pr.url} (model={agy_model}, profile={profile_path.name}, "
            f"chunks={len(chunk_paths)}, dry_run={dry_run})",
            flush=True,
        )
        review_md = run_agy_prompt(
            agy_bin=agy_bin,
            model=agy_model,
            prompt=prompt,
            bundle_dir=bundle_dir,
            print_timeout=print_timeout,
        )

    comment_body = format_agy_pr_review_comment(
        pr,
        review_md,
        model=agy_model,
        profile_name=profile_path.name,
        static_findings_count=static_count,
    )

    if dry_run:
        target_dir = output_dir or (Path.home() / ".cache" / "eos-pr-review" / "dry-run")
        target_dir.mkdir(parents=True, exist_ok=True)
        out_path = target_dir / f"{pr.owner}__{pr.repo}__{pr.number}.md"
        out_path.write_text(comment_body, encoding="utf-8")
        print(f"[dry-run] saved review output to {out_path}", flush=True)
        return 0

    action, comment_id = upsert_pr_review_comment(pr, comment_body)
    cid_info = f" (comment_id={comment_id})" if comment_id is not None else ""
    print(f"[ok] agy-gemini review {action} for {pr.url}{cid_info}", flush=True)
    return 0


def review_diff_file_agy(
    diff_file: Path,
    *,
    agy_model: str,
    agy_bin: Path,
    print_timeout: int,
    explicit_profile: Optional[str],
    output_path: Optional[Path],
) -> int:
    """Review a local unified diff file using headless `agy` Gemini without GitHub posting."""
    profile_path = select_profile_path("denson9874", "Denson9874-Device-Central", explicit_profile)
    diff_text = diff_file.read_text(encoding="utf-8", errors="replace")
    out_path = output_path or (Path(tempfile.gettempdir()) / f"eos-diff-review-{int(time.time())}.md")

    with tempfile.TemporaryDirectory(prefix="eos-pr-bundle-", dir=_tmp_root_dir()) as bundle_tmp:
        bundle_dir = Path(bundle_tmp)
        _, chunk_paths = build_agy_review_bundle(
            bundle_dir,
            diff_text=diff_text,
            profile_path=profile_path,
            diff_label=diff_file.name,
        )
        prompt = build_agy_review_prompt(
            bundle_dir,
            chunk_paths,
            has_static_findings=False,
            pr=None,
        )
        print(
            f"[agy-gemini] reviewing diff {diff_file} (model={agy_model}, profile={profile_path.name}, "
            f"chunks={len(chunk_paths)})",
            flush=True,
        )
        review_md = run_agy_prompt(
            agy_bin=agy_bin,
            model=agy_model,
            prompt=prompt,
            bundle_dir=bundle_dir,
            print_timeout=print_timeout,
        )

    final_md = (
        f"# ExpressiveOS Local Diff Review (Gemini)\n\n"
        f"> **Provider:** `agy-gemini` | **Model:** `{agy_model}` | "
        f"**Profile:** `{profile_path.name}` | **Diff:** `{diff_file.name}`\n\n"
        f"{sanitize_review_markdown(review_md)}\n"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(final_md, encoding="utf-8")
    print(f"[ok] diff review written to {out_path}", flush=True)
    return 0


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
    elif provider == "gemini-free":
        api_key = env.get("GEMINI_API_KEY") or env.get("GOOGLE_AI_STUDIO__GEMINI_API_KEY") or ""
        if not api_key:
            raise RuntimeError(
                "GEMINI_API_KEY is not set. Export a Google AI Studio free-tier key or use `--provider agy-gemini`."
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
    agy_model: str = DEFAULT_AGY_GEMINI_MODEL,
    agy_bin: Path = DEFAULT_AGY_BIN,
    print_timeout: int = AGY_DEFAULT_PRINT_TIMEOUT,
    gemini_model: str = DEFAULT_GEMINI_FREE_MODEL,
) -> int:
    validate_provider_for_pr(provider, pr)
    if provider == "agy-gemini":
        return review_single_pr_agy(
            pr,
            agy_model=agy_model,
            agy_bin=agy_bin,
            print_timeout=print_timeout,
            dry_run=dry_run,
            static_scan=static_scan,
            explicit_profile=explicit_profile,
            output_dir=output_dir,
        )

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
            gemini_model=gemini_model,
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
        description=(
            "ExpressiveOS AI PR reviewer & org watcher "
            "(defaults to headless agy Gemini via Google AI Ultra; opt-in local MLX & gemini-free fallbacks)."
        ),
    )
    p.add_argument("target", nargs="?", help="GitHub PR URL, or `doctor` for model/environment check")
    p.add_argument("--all-open", action="store_true", help="Discover and review all open/Draft PRs across Expressive orgs & Device Central")
    p.add_argument("--watch", action="store_true", help="Continuously poll open/Draft PRs (launchd mode)")
    p.add_argument("--diff-file", type=Path, help="Review a local unified diff file (plain-diff mode, never posts to GitHub)")
    p.add_argument("--output", type=Path, help="Output Markdown path for --diff-file or directory for --dry-run")
    p.add_argument(
        "--provider",
        choices=("agy-gemini", "mlx", "gemini-free"),
        default=DEFAULT_PROVIDER,
        help=f"LLM provider (default: {DEFAULT_PROVIDER})",
    )
    p.add_argument(
        "--model",
        default=None,
        help=(
            f"Model override (agy-gemini default: {DEFAULT_AGY_GEMINI_MODEL}; "
            f"mlx default: {DEFAULT_MLX_MODEL_PRESET} or HF repo ID; "
            f"gemini-free default: {DEFAULT_GEMINI_FREE_MODEL})"
        ),
    )
    p.add_argument(
        "--agy-model",
        default=None,
        help=f"Explicit Gemini model ID for --provider agy-gemini (default: {DEFAULT_AGY_GEMINI_MODEL})",
    )
    p.add_argument(
        "--agy-bin",
        type=Path,
        default=DEFAULT_AGY_BIN,
        help=f"Path to headless agy binary (default: {DEFAULT_AGY_BIN})",
    )
    p.add_argument(
        "--print-timeout",
        type=int,
        default=AGY_DEFAULT_PRINT_TIMEOUT,
        help=f"Headless agy --print-timeout in seconds (default: {AGY_DEFAULT_PRINT_TIMEOUT})",
    )
    p.add_argument("--host", default=DEFAULT_MLX_HOST, help="MLX server bind host (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=DEFAULT_MLX_PORT, help="MLX server port (default: 8080)")
    p.add_argument("--commands", default="describe,review", help="Comma-separated PR-Agent commands for mlx/gemini-free (default: describe,review)")
    p.add_argument("--profile", choices=("expressiveos", "expressiveos-devices", "expressiveos-asb", "device-central"), help="Override org profile")
    p.add_argument("--dry-run", action="store_true", help="Generate unpublished local Markdown review without posting to GitHub")
    p.add_argument("--no-static-scan", action="store_true", help="Skip deterministic check-boot-safety/XML/secret pre-scan")
    p.add_argument("--force", action="store_true", help="Re-review even if HEAD SHA was already reviewed")
    p.add_argument("--keep-server", action="store_true", help="Do not stop a newly started mlx_lm.server on exit (mlx only)")
    p.add_argument("--interval", type=int, default=180, help="Watch poll interval in seconds (default: 180)")
    p.add_argument("--idle-unload", type=int, default=120, help="Seconds of inactivity before stopping MLX in --watch mode (mlx only; ignored in agy-gemini)")
    p.add_argument("--limit", type=int, default=30, help="Max open PRs per --all-open / --watch cycle (default: 30)")
    p.add_argument("--state-file", type=Path, default=DEFAULT_STATE_PATH, help="State JSON file for SHA deduplication")
    p.add_argument("--venv", type=Path, default=DEFAULT_PR_AGENT_VENV, help="PR-Agent Python virtualenv directory (mlx/gemini-free only)")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_arg_parser().parse_args(argv)
    agy_model = resolve_agy_model(args.agy_model, args.model)
    mlx_model = resolve_mlx_model(args.model)
    gemini_free_model = resolve_gemini_free_model(args.model)
    active_model = (
        agy_model
        if args.provider == "agy-gemini"
        else (mlx_model if args.provider == "mlx" else gemini_free_model)
    )
    commands = [c.strip() for c in args.commands.split(",") if c.strip()]
    mlx_manager = MlxServerManager(model=mlx_model, host=args.host, port=args.port) if args.provider == "mlx" else None
    spawned = False

    def _cleanup(*_args: object) -> None:
        if mlx_manager is not None and not args.keep_server:
            mlx_manager.stop()

    signal.signal(signal.SIGTERM, lambda *a: (_cleanup(), sys.exit(0)))

    try:
        if args.target == "doctor":
            if args.provider == "agy-gemini":
                rc, diag = run_agy_doctor(
                    agy_bin=args.agy_bin,
                    model=agy_model,
                    print_timeout=min(args.print_timeout, AGY_DOCTOR_PRINT_TIMEOUT),
                )
                stream = sys.stdout if rc == 0 else sys.stderr
                stream.write(diag)
                return rc
            if mlx_manager is not None:
                spawned = mlx_manager.ensure_running()
            py_bin = pr_agent_python(args.venv)
            env = build_pr_agent_env(
                base_env=dict(os.environ),
                provider=args.provider,
                mlx_model=mlx_model,
                mlx_base_url=mlx_manager.base_url if mlx_manager else f"http://{args.host}:{args.port}/v1",
                github_token=None,
                gemini_model=gemini_free_model,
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
            if args.provider == "agy-gemini":
                return review_diff_file_agy(
                    args.diff_file.resolve(),
                    agy_model=agy_model,
                    agy_bin=args.agy_bin,
                    print_timeout=args.print_timeout,
                    explicit_profile=args.profile,
                    output_path=args.output,
                )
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
                gemini_model=gemini_free_model,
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
            idle_note = f", idle_unload={args.idle_unload}s" if args.provider == "mlx" else ""
            print(
                f"[watch] polling ExpressiveOS orgs & Device Central every {args.interval}s "
                f"(provider={args.provider}, model={active_model}{idle_note})",
                flush=True,
            )
            while True:
                try:
                    token = "" if args.provider == "agy-gemini" else get_gh_token()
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
                                agy_model=agy_model,
                                agy_bin=args.agy_bin,
                                print_timeout=args.print_timeout,
                                gemini_model=gemini_free_model,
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
            token = "" if args.provider == "agy-gemini" else get_gh_token()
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
                        agy_model=agy_model,
                        agy_bin=args.agy_bin,
                        print_timeout=args.print_timeout,
                        gemini_model=gemini_free_model,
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

        token = "" if args.provider == "agy-gemini" else get_gh_token()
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
            agy_model=agy_model,
            agy_bin=args.agy_bin,
            print_timeout=args.print_timeout,
            gemini_model=gemini_free_model,
        )
        if rc == 0 and not args.dry_run:
            record_pr_state(args.state_file, state, pr, status="ok")
        return rc
    finally:
        if mlx_manager is not None and not args.keep_server:
            mlx_manager.stop()


if __name__ == "__main__":
    raise SystemExit(main())
