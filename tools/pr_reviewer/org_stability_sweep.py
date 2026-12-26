#!/usr/bin/env python3
"""Deterministic org-wide stability sweep across active ExpressiveOS forks.

Parses ExpressiveOS/manifest (default.xml), shallow-clones active source forks
(skipping multi-GB binary/LFS stores), and runs ExpressiveOS's zero-LLM
deterministic checks:
  1. check-boot-safety.py (Kotlin init{} order, Compose IntrinsicSize/Subcompose, bare Handler())
  2. SceneContainerFlag legacy Lazy<*> controller references without guard
  3. sdk_version='system_current' @hide Settings.Secure.EOS_* references
  4. XML well-formedness across manifests, VINTF, and overlay XMLs
  5. Secret-file hygiene (keybox.xml, custom.pif.prop, *.pk8, *.keystore, etc.)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent.parent
BOOT_SAFETY_SCRIPT = (
    REPO_ROOT / ".agents" / "skills" / "expressive-os-platform-audit" / "scripts" / "check-boot-safety.py"
)

ALLOWED_REMOTES: Dict[str, str] = {
    "expressiveos": "https://github.com/ExpressiveOS",
    "expressiveos-devices": "https://github.com/ExpressiveOS-Devices",
    "expressiveos-asb": "https://github.com/ExpressiveOS-ASB",
}

# Multi-GB prebuilt/binary/LFS repositories skipped by source-code stability sweep.
SKIP_REPO_PREFIXES: Tuple[str, ...] = (
    "blobs",
    "vendor_gms",
    "vendor_google_",
    "prebuilts_",
    "vendor_packages_",
)

SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:keybox\.xml|custom\.pif\.prop|\.dev\.vars|\.env(?:\.[^/]+)?|"
    r"id_rsa|id_ed25519|.*\.(?:pk8|jks|keystore|p12))$",
    re.IGNORECASE,
)
# Built-in AOSP public dev/test signing keys (never private ExpressiveOS release keys).
AOSP_PUBLIC_TEST_KEY_RE = re.compile(
    r"(?:^|/)(?:target/product/security/[^/]+\.pk8|"
    r"build/apex/com\.android\.[^/]+\.pk8|"
    r"testkey(?:_[^/]*)?\.pk8)$",
    re.IGNORECASE,
)
XML_TEMPLATE_NOISE_RE = re.compile(r"(?:^|/)[^/]*_template\.xml$", re.IGNORECASE)
SKIP_SCAN_DIRS = frozenset({
    ".git",
    "tests",
    "test",
    "testdata",
    "test-dump",
    "benchmarks",
    "androidTest",
    "prebuilt",
    "prebuilts",
})
LEGACY_SCENE_LAZY_RE = re.compile(
    r"\bLazy<(?:ScrimController|QuickSettingsControllerImpl|NotificationPanelViewController|ShadeControllerImpl)>"
)
EOS_HIDE_SETTING_RE = re.compile(r"\bSettings\.Secure\.EOS_")
BOOT_SAFETY_LINE_RE = re.compile(r"^\[FAIL\]\s+(?P<rule>[A-Z0-9_]+)\s+(?P<path>.+?):(?P<line>\d+):\s*(?P<msg>.+)$")


@dataclass(frozen=True)
class ManifestRepo:
    org: str
    name: str
    clone_url: str
    branch: str
    path: str

    @property
    def slug(self) -> str:
        return f"{self.org}/{self.name}"


@dataclass(frozen=True)
class SweepFinding:
    repo: str
    severity: str
    rule: str
    path: str
    line: int
    message: str


def should_skip_repo(name: str) -> bool:
    name_lc = name.lower()
    return any(name_lc == p or name_lc.startswith(p) for p in SKIP_REPO_PREFIXES)


def parse_manifest_xml(xml_text: str, *, include_asb: bool = False) -> List[ManifestRepo]:
    root = ET.fromstring(xml_text)
    remotes: Dict[str, Tuple[str, str]] = {}
    for elem in root.findall("remote"):
        rname = str(elem.attrib.get("name") or "")
        fetch = str(elem.attrib.get("fetch") or "").rstrip("/")
        rev = str(elem.attrib.get("revision") or "expressiveos-2.0")
        if rname in ALLOWED_REMOTES and fetch:
            remotes[rname] = (fetch, rev)

    repos: List[ManifestRepo] = []
    seen: set[str] = set()
    for proj in root.findall("project"):
        remote = str(proj.attrib.get("remote") or "")
        if remote not in remotes:
            continue
        if remote == "expressiveos-asb" and not include_asb:
            continue
        name = str(proj.attrib.get("name") or "").strip()
        if not name or should_skip_repo(name):
            continue
        fetch_base, default_branch = remotes[remote]
        org = fetch_base.rsplit("/", 1)[-1]
        branch = str(proj.attrib.get("upstream") or proj.attrib.get("dest-branch") or default_branch)
        slug = f"{org}/{name}"
        if slug in seen:
            continue
        seen.add(slug)
        repos.append(
            ManifestRepo(
                org=org,
                name=name,
                clone_url=f"{fetch_base}/{name}.git",
                branch=branch,
                path=str(proj.attrib.get("path") or name),
            )
        )
    return repos


def fetch_manifest_xml(branch: str = "expressiveos-2.0") -> str:
    proc = subprocess.run(
        [
            "gh",
            "api",
            f"repos/ExpressiveOS/manifest/contents/default.xml?ref={branch}",
            "--jq",
            ".content",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(f"Failed to fetch ExpressiveOS/manifest default.xml: {proc.stderr.strip()}")
    import base64

    return base64.b64decode(proc.stdout.strip()).decode("utf-8")


def scan_checkout(
    repo_slug: str,
    checkout_dir: Path,
    *,
    boot_safety_script: Path = BOOT_SAFETY_SCRIPT,
    max_xml_files: int = 400,
) -> List[SweepFinding]:
    findings: List[SweepFinding] = []
    kt_java_files: List[Path] = []
    xml_count = 0

    for root_dir, dirnames, filenames in os.walk(checkout_dir):
        dirnames[:] = [d for d in dirnames if d not in SKIP_SCAN_DIRS]
        for fname in filenames:
            fpath = Path(root_dir) / fname
            rel = str(fpath.relative_to(checkout_dir))

            if SECRET_FILE_RE.search(rel) and not AOSP_PUBLIC_TEST_KEY_RE.search(rel):
                findings.append(
                    SweepFinding(
                        repo=repo_slug,
                        severity="CRITICAL",
                        rule="SECRET_FILE_PRESENT",
                        path=rel,
                        line=1,
                        message="Sensitive secret/key file present in repository.",
                    )
                )
                continue

            suffix = fpath.suffix.lower()
            if suffix in (".kt", ".java"):
                kt_java_files.append(fpath)
                try:
                    if fpath.stat().st_size > 400_000:
                        continue
                    text = fpath.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                has_scene_guard = "SceneContainerFlag" in text
                if not has_scene_guard and "Lazy<" in text:
                    for idx, line_text in enumerate(text.splitlines(), start=1):
                        if LEGACY_SCENE_LAZY_RE.search(line_text):
                            findings.append(
                                SweepFinding(
                                    repo=repo_slug,
                                    severity="HIGH",
                                    rule="SCENE_CONTAINER_LEGACY_LAZY",
                                    path=rel,
                                    line=idx,
                                    message="Legacy SceneContainer Lazy<*> reference without SceneContainerFlag guard.",
                                )
                            )
                if ("SettingsLib/" in rel or "/Spa/" in rel or "ax_compose/" in rel) and "Settings.Secure.EOS_" in text:
                    for idx, line_text in enumerate(text.splitlines(), start=1):
                        if EOS_HIDE_SETTING_RE.search(line_text):
                            findings.append(
                                SweepFinding(
                                    repo=repo_slug,
                                    severity="HIGH",
                                    rule="SYSTEM_CURRENT_HIDE_API",
                                    path=rel,
                                    line=idx,
                                    message="@hide Settings.Secure.EOS_* used inside system_current module.",
                                )
                            )
            elif suffix == ".xml" and xml_count < max_xml_files and not XML_TEMPLATE_NOISE_RE.search(rel):
                xml_count += 1
                try:
                    if fpath.stat().st_size > 300_000:
                        continue
                    ET.parse(fpath)
                except ET.ParseError as exc:
                    line_no = exc.position[0] if getattr(exc, "position", None) else 1
                    findings.append(
                        SweepFinding(
                            repo=repo_slug,
                            severity="MEDIUM",
                            rule="MALFORMED_XML",
                            path=rel,
                            line=int(line_no),
                            message=f"Malformed XML: {exc}",
                        )
                    )
                except OSError:
                    continue

    # Run check-boot-safety.py in bounded batches to avoid argv limits.
    if kt_java_files and boot_safety_script.is_file():
        batch_size = 200
        for i in range(0, len(kt_java_files), batch_size):
            batch = kt_java_files[i : i + batch_size]
            try:
                proc = subprocess.run(
                    [sys.executable, "-B", str(boot_safety_script), *[str(p) for p in batch]],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                findings.append(
                    SweepFinding(
                        repo=repo_slug,
                        severity="MEDIUM",
                        rule="SCAN_TIMEOUT",
                        path=".",
                        line=1,
                        message="check-boot-safety.py timed out on a source batch.",
                    )
                )
                continue
            combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
            for raw_line in combined.splitlines():
                m = BOOT_SAFETY_LINE_RE.match(raw_line.strip())
                if not m:
                    continue
                try:
                    rel = str(Path(m.group("path")).resolve().relative_to(checkout_dir.resolve()))
                except ValueError:
                    rel = m.group("path")
                findings.append(
                    SweepFinding(
                        repo=repo_slug,
                        severity="HIGH",
                        rule=m.group("rule"),
                        path=rel,
                        line=int(m.group("line")),
                        message=m.group("msg").strip(),
                    )
                )

    return findings


def render_markdown_report(
    *,
    scanned_repos: Sequence[str],
    skipped_or_failed: Sequence[Tuple[str, str]],
    findings: Sequence[SweepFinding],
    max_listed: int = 120,
) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    by_sev: Dict[str, int] = {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0}
    for f in findings:
        by_sev[f.severity] = by_sev.get(f.severity, 0) + 1

    lines: List[str] = [
        "# ExpressiveOS Org Deterministic Stability Sweep",
        "",
        f"- **Timestamp:** {now}",
        f"- **Repositories scanned:** {len(scanned_repos)}",
        f"- **Clone/scan errors:** {len(skipped_or_failed)}",
        f"- **Findings:** {len(findings)} (`CRITICAL`: {by_sev['CRITICAL']}, `HIGH`: {by_sev['HIGH']}, `MEDIUM`: {by_sev['MEDIUM']})",
        "",
    ]

    if not findings:
        lines.append("All scanned repositories passed deterministic boot-safety, XML, and secret-hygiene checks.")
    else:
        lines.extend([
            "## Findings",
            "",
            "| Severity | Repository | Rule | Location | Detail |",
            "|---|---|---|---|---|",
        ])
        for f in findings[:max_listed]:
            detail = f.message.replace("|", "\\|").replace("\n", " ")[:180]
            lines.append(f"| `{f.severity}` | `{f.repo}` | `{f.rule}` | `{f.path}:{f.line}` | {detail} |")
        if len(findings) > max_listed:
            lines.append(f"\n*Truncated {len(findings) - max_listed} additional findings; inspect workflow JSON artifact.*")

    if skipped_or_failed:
        lines.extend(["", "## Clone / Scan Errors", ""])
        for slug, reason in skipped_or_failed:
            lines.append(f"- `{slug}`: {reason}")

    return "\n".join(lines) + "\n"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic ExpressiveOS org stability sweep")
    parser.add_argument("--manifest-branch", default="expressiveos-2.0")
    parser.add_argument("--include-asb", action="store_true")
    parser.add_argument("--max-repos", type=int, default=40)
    parser.add_argument("--repo-filter", default="", help="Optional regex filter on org/name")
    parser.add_argument("--output-md", type=Path, required=True)
    parser.add_argument("--output-json", type=Path)
    args = parser.parse_args(argv)

    xml_text = fetch_manifest_xml(args.manifest_branch)
    repos = parse_manifest_xml(xml_text, include_asb=args.include_asb)
    if args.repo_filter:
        pat = re.compile(args.repo_filter)
        repos = [r for r in repos if pat.search(r.slug)]
    repos = repos[: max(args.max_repos, 1)]

    scanned: List[str] = []
    errors: List[Tuple[str, str]] = []
    all_findings: List[SweepFinding] = []

    clone_env = dict(os.environ)
    clone_env["GIT_TERMINAL_PROMPT"] = "0"

    with tempfile.TemporaryDirectory(prefix="eos-sweep-") as tmp_dir:
        tmp_root = Path(tmp_dir)
        for repo in repos:
            dest = tmp_root / f"{repo.org}__{repo.name}"
            try:
                proc = subprocess.run(
                    [
                        "git",
                        "clone",
                        "--depth",
                        "1",
                        "--single-branch",
                        "--branch",
                        repo.branch,
                        repo.clone_url,
                        str(dest),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    env=clone_env,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                errors.append((repo.slug, "git clone timed out after 90s"))
                continue
            if proc.returncode != 0:
                errors.append((repo.slug, (proc.stderr or "clone failed").strip().splitlines()[-1][:140]))
                continue

            scanned.append(repo.slug)
            all_findings.extend(scan_checkout(repo.slug, dest))

    md = render_markdown_report(
        scanned_repos=scanned,
        skipped_or_failed=errors,
        findings=all_findings,
    )
    args.output_md.parent.mkdir(parents=True, exist_ok=True)
    args.output_md.write_text(md, encoding="utf-8")

    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(
                {
                    "scanned_repos": scanned,
                    "errors": errors,
                    "findings": [asdict(f) for f in all_findings],
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    print(f"Scanned {len(scanned)} repo(s), {len(all_findings)} finding(s), {len(errors)} error(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
