#!/usr/bin/env python3
"""Workspace manager and zero-data-loss SSD reclamation auditor for ExpressiveOS Cockpit."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

DEFAULT_DEV_ROOT = Path("/Users/densond/Developer")
DEFAULT_PINNED_ROOT = DEFAULT_DEV_ROOT / "ExpressiveOS"
DEFAULT_COCKPIT_ROOT = DEFAULT_DEV_ROOT / "eos-cockpit"
DEFAULT_LAUNCHER_PATH = DEFAULT_DEV_ROOT / "ExpressiveLauncher"
DEFAULT_WORKSPACE_FILE = DEFAULT_DEV_ROOT / "ExpressiveOS-Cockpit.code-workspace"

TRIAGE_DOC_NAMES = ("HANDOFF.md", "bugfix.md", "COMMUNITY_TRIAGE.md")
INTEGRATION_REMOTE_BRANCHES = {
    "origin/main",
    "origin/master",
    "origin/expressiveos-2.0",
    "origin/codex/pixel-parity",
    "origin/stable",
}
ALWAYS_PROTECTED_DIRNAMES = {
    "ExpressiveOS",
    "ExpressiveLauncher",
    "eos-cockpit",
    "ExpressiveOS-sukisu",
    "expressiveos-flasher",
    "expressiveos-helpdesk",
    "ExpressiveOS-keys-backup",
    "kit-silk-aurora",
}
IGNORED_SENSITIVE_RE = re.compile(
    r"(?:^|/)(?:keybox\.xml|keystore\.properties|\.dev\.vars|\.env(?:\.[^/]+)?|.*\.(?:jks|keystore|pk8|p12))$",
    re.IGNORECASE,
)


@dataclass
class RepoStatus:
    path: str
    name: str
    branch: str
    head_sha: str
    dirty_count: int
    unpushed_count: int
    merged_into_remote: bool
    size_bytes: int


@dataclass
class DiskAuditReport:
    group1_build_output: List[Dict[str, object]] = field(default_factory=list)
    group2_el_clones: List[Dict[str, object]] = field(default_factory=list)
    group3_kit_worktrees: List[Dict[str, object]] = field(default_factory=list)
    protected: List[Dict[str, object]] = field(default_factory=list)


def _run_git(repo: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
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


def _dir_size_bytes(target: Path) -> int:
    if not target.exists():
        return 0
    if target.is_file() or target.is_symlink():
        try:
            return target.lstat().st_size
        except OSError:
            return 0
    try:
        res = subprocess.run(
            ["du", "-sk", str(target)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            kb = int(res.stdout.strip().split()[0])
            return kb * 1024
    except Exception:
        pass
    total = 0
    for root, _, files in os.walk(target):
        for fn in files:
            try:
                total += (Path(root) / fn).lstat().st_size
            except OSError:
                continue
    return total


def _human_bytes(num: int) -> str:
    val = float(num)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if val < 1024.0 or unit == "TiB":
            return f"{val:.1f} {unit}"
        val /= 1024.0
    return f"{val:.1f} TiB"


def inspect_repo(path: Path) -> RepoStatus:
    resolved = path.resolve()
    br_res = _run_git(resolved, "symbolic-ref", "--short", "HEAD")
    branch = br_res.stdout.strip() if br_res.returncode == 0 and br_res.stdout.strip() else "DETACHED"

    sha_res = _run_git(resolved, "rev-parse", "HEAD")
    head_sha = sha_res.stdout.strip() if sha_res.returncode == 0 else ""

    st_res = _run_git(resolved, "status", "--porcelain")
    dirty_lines = [ln for ln in st_res.stdout.splitlines() if ln.strip()] if st_res.returncode == 0 else ["?"]
    ign_res = _run_git(resolved, "status", "--porcelain", "--ignored=matching", "--untracked-files=all")
    if ign_res.returncode != 0:
        ign_res = _run_git(resolved, "status", "--porcelain", "--ignored")
    if ign_res.returncode == 0:
        for ln in ign_res.stdout.splitlines():
            if ln.startswith("!! "):
                ign_path = ln[3:].strip().strip('"').rstrip("/")
                if IGNORED_SENSITIVE_RE.search(ign_path):
                    dirty_lines.append(f"!secret:{ign_path}")
                elif (resolved / ign_path).is_dir():
                    for root_d, _, files_d in os.walk(resolved / ign_path):
                        if any(IGNORED_SENSITIVE_RE.search(fn) for fn in files_d):
                            dirty_lines.append(f"!secret_in:{ign_path}")
                            break
    if (resolved / ".gitmodules").is_file():
        sub_st = _run_git(resolved, "submodule", "foreach", "--quiet", "--recursive", "git status --porcelain")
        if sub_st.returncode != 0:
            dirty_lines.append("?submodule")
        else:
            dirty_lines.extend(ln for ln in sub_st.stdout.splitlines() if ln.strip())
        sub_unp = _run_git(
            resolved, "submodule", "foreach", "--quiet", "--recursive", "git rev-list --count HEAD --not --remotes"
        )
        if sub_unp.returncode != 0 or any(
            ln.strip().isdigit() and int(ln.strip()) > 0 for ln in sub_unp.stdout.splitlines()
        ):
            dirty_lines.append("?submodule_unpushed")
    dirty_count = len(dirty_lines)

    rem_res = _run_git(resolved, "remote")
    has_remotes = rem_res.returncode == 0 and bool(rem_res.stdout.strip())

    unpushed_count = 1
    merged_into_remote = False
    if has_remotes and head_sha:
        if (resolved / ".git").is_dir():
            unp_res = _run_git(resolved, "rev-list", "--count", "--branches", "--not", "--remotes")
        else:
            unp_res = _run_git(resolved, "rev-list", "--count", "HEAD", "--not", "--remotes")
        if unp_res.returncode == 0 and unp_res.stdout.strip().isdigit():
            unpushed_count = int(unp_res.stdout.strip())
        if (resolved / ".git").is_dir():
            stash_res = _run_git(resolved, "stash", "list")
            if stash_res.returncode != 0 or bool(stash_res.stdout.strip()):
                unpushed_count = max(unpushed_count, 1)
        cont_res = _run_git(resolved, "branch", "-r", "--contains", "HEAD")
        remote_branches = {
            ln.strip() for ln in cont_res.stdout.splitlines() if ln.strip() and "->" not in ln
        }
        merged_into_remote = unpushed_count == 0 and bool(remote_branches & INTEGRATION_REMOTE_BRANCHES)

    return RepoStatus(
        path=str(resolved),
        name=resolved.name,
        branch=branch,
        head_sha=head_sha,
        dirty_count=dirty_count,
        unpushed_count=unpushed_count,
        merged_into_remote=merged_into_remote,
        size_bytes=_dir_size_bytes(resolved),
    )


def audit_reclaimable_disk(
    developer_root: Path = DEFAULT_DEV_ROOT,
    pinned_root: Path = DEFAULT_PINNED_ROOT,
) -> DiskAuditReport:
    dev = developer_root.resolve()
    pinned = pinned_root.resolve()
    report = DiskAuditReport()
    seen_protected: set[str] = set()

    def add_protected(p: Path, reason: str, repo_st: Optional[RepoStatus] = None) -> None:
        rp = str(p.resolve())
        if rp in seen_protected:
            return
        seen_protected.add(rp)
        entry: Dict[str, object] = {
            "path": rp,
            "name": p.name,
            "reason": reason,
            "size_bytes": repo_st.size_bytes if repo_st else _dir_size_bytes(p),
        }
        if repo_st:
            entry["branch"] = repo_st.branch
            entry["dirty_count"] = repo_st.dirty_count
            entry["unpushed_count"] = repo_st.unpushed_count
        report.protected.append(entry)

    # Always protect pinned root & keys backup if present
    if pinned.exists():
        add_protected(pinned, "pinned root archive & triage state")
    for keys_cand in (dev / "ExpressiveOS-keys-backup", dev.parent / "ExpressiveOS-keys-backup"):
        if keys_cand.exists():
            add_protected(keys_cand, "critical ROM signing keys backup")

    # Group 1: stale artifacts inside pinned_root/build_output (preserve lexical path; never dereference symlinks!)
    build_out = pinned / "build_output"
    if build_out.is_dir():
        for child in sorted(build_out.iterdir()):
            lex_child = os.path.abspath(str(child))
            has_sensitive = bool(IGNORED_SENSITIVE_RE.search(child.name))
            if not has_sensitive and child.is_dir() and not child.is_symlink():
                for _, _, files_b in os.walk(child):
                    if any(IGNORED_SENSITIVE_RE.search(fn) for fn in files_b):
                        has_sensitive = True
                        break
            if has_sensitive:
                report.protected.append(
                    {
                        "path": lex_child,
                        "name": child.name,
                        "reason": "sensitive key/secret inside build_output",
                        "size_bytes": 0 if child.is_symlink() else _dir_size_bytes(child),
                    }
                )
                seen_protected.add(lex_child)
                continue
            sz = 0 if child.is_symlink() else _dir_size_bytes(child)
            report.group1_build_output.append(
                {
                    "path": lex_child,
                    "name": child.name,
                    "size_bytes": sz,
                    "reason": "stale local build_output artifact",
                }
            )

    # Scan top-level Developer siblings (Group 2 candidates + protected siblings)
    if dev.is_dir():
        for child in sorted(dev.iterdir()):
            if not child.is_dir() or child.resolve() == pinned:
                continue
            if child.name in ALWAYS_PROTECTED_DIRNAMES:
                st = inspect_repo(child) if (child / ".git").exists() else None
                add_protected(child, "explicitly protected workspace repository", st)
                continue
            if not (child / ".git").exists():
                continue
            st = inspect_repo(child)
            is_el_scratch = child.name.startswith(("el-triage-", "el-thread-", "EL-cmw-"))
            if (
                is_el_scratch
                and st.dirty_count == 0
                and st.unpushed_count == 0
                and st.merged_into_remote
                and st.branch != "DETACHED"
            ):
                report.group2_el_clones.append(asdict(st))
            else:
                reasons = []
                if not is_el_scratch:
                    reasons.append("non-scratch repo")
                if st.dirty_count > 0:
                    reasons.append(f"dirty={st.dirty_count}")
                if st.unpushed_count > 0:
                    reasons.append(f"unpushed={st.unpushed_count}")
                if st.branch == "DETACHED":
                    reasons.append("detached HEAD")
                if not st.merged_into_remote:
                    reasons.append("not verified on remote")
                add_protected(child, ", ".join(reasons) or "protected", st)

    # Scan pinned_root/rom_build (Group 3 candidates + protected triage clones)
    rom_build = pinned / "rom_build"
    if rom_build.is_dir():
        for child in sorted(rom_build.iterdir()):
            if not child.is_dir() or not (child / ".git").exists():
                continue
            st = inspect_repo(child)
            if child.name in ALWAYS_PROTECTED_DIRNAMES:
                add_protected(child, "explicitly protected active feature worktree", st)
                continue
            is_kit_wt = child.name.startswith("kit-")
            if (
                is_kit_wt
                and st.dirty_count == 0
                and st.unpushed_count == 0
                and st.merged_into_remote
                and st.branch != "DETACHED"
            ):
                report.group3_kit_worktrees.append(asdict(st))
            else:
                reasons = []
                if not is_kit_wt:
                    reasons.append("ROM fork/triage checkout")
                if st.dirty_count > 0:
                    reasons.append(f"dirty={st.dirty_count}")
                if st.unpushed_count > 0:
                    reasons.append(f"unpushed={st.unpushed_count}")
                if st.branch == "DETACHED":
                    reasons.append("detached HEAD")
                if not st.merged_into_remote:
                    reasons.append("not verified on remote")
                add_protected(child, ", ".join(reasons) or "protected", st)

    return report


def reclaim_protected_guard(
    target: Path,
    report: DiskAuditReport,
    expected_parent: Optional[Path] = None,
) -> None:
    lex_target = os.path.abspath(str(target))
    prot_lex = {os.path.abspath(str(x["path"])) for x in report.protected}
    prot_real = {str(Path(str(x["path"])).resolve()) for x in report.protected}

    if lex_target in prot_lex:
        raise ValueError(f"Refusing to delete protected path: {lex_target}")

    allowed_lex = {
        os.path.abspath(str(x["path"]))
        for grp in (report.group1_build_output, report.group2_el_clones, report.group3_kit_worktrees)
        for x in grp
    }
    if lex_target not in allowed_lex:
        raise ValueError(f"Path is not in any verified reclaimable group: {lex_target}")

    if expected_parent is not None:
        exp_parent_real = expected_parent.resolve()
        if Path(lex_target).parent.resolve() != exp_parent_real:
            raise ValueError(f"Candidate parent is outside expected cleanup container {exp_parent_real}: {lex_target}")
        if not os.path.islink(lex_target):
            real_target = Path(lex_target).resolve()
            if str(real_target) in prot_real or exp_parent_real not in real_target.parents:
                raise ValueError(f"Resolved target escapes cleanup container {exp_parent_real}: {real_target}")


def reclaim_group(
    group_num: int,
    developer_root: Path = DEFAULT_DEV_ROOT,
    pinned_root: Path = DEFAULT_PINNED_ROOT,
) -> List[str]:
    if group_num not in (1, 2, 3):
        raise ValueError(f"Invalid cleanup group: {group_num} (expected 1, 2, or 3)")
    report = audit_reclaimable_disk(developer_root=developer_root, pinned_root=pinned_root)
    items = {
        1: report.group1_build_output,
        2: report.group2_el_clones,
        3: report.group3_kit_worktrees,
    }[group_num]
    expected_parent = {
        1: pinned_root.resolve() / "build_output",
        2: developer_root.resolve(),
        3: pinned_root.resolve() / "rom_build",
    }[group_num]

    removed: List[str] = []
    for item in items:
        lex_str = os.path.abspath(str(item["path"]))
        target = Path(lex_str)
        reclaim_protected_guard(target, report, expected_parent=expected_parent)
        if not os.path.lexists(lex_str):
            continue
        if os.path.islink(lex_str):
            os.unlink(lex_str)
        elif (target / ".git").is_file() and not os.path.islink(str(target / ".git")):
            common_res = _run_git(target, "rev-parse", "--path-format=absolute", "--git-common-dir", timeout=15)
            common_dir = Path(common_res.stdout.strip()) if common_res.returncode == 0 and common_res.stdout.strip() else pinned_root.resolve() / ".git"
            res = subprocess.run(
                ["git", f"--git-dir={common_dir}", "worktree", "remove", lex_str],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if res.returncode != 0 and "working trees containing submodules cannot be moved or removed" in res.stderr:
                res = subprocess.run(
                    ["git", f"--git-dir={common_dir}", "worktree", "remove", "--force", lex_str],
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
            if res.returncode != 0:
                raise RuntimeError(f"git worktree remove failed for {lex_str}: {res.stderr.strip()}")
        elif target.is_dir():
            shutil.rmtree(lex_str)
        else:
            os.unlink(lex_str)
        removed.append(lex_str)
    return removed


def update_code_workspace(
    workspace_file: Path = DEFAULT_WORKSPACE_FILE,
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
    launcher_path: Path = DEFAULT_LAUNCHER_PATH,
    pinned_root: Path = DEFAULT_PINNED_ROOT,
) -> dict:
    cockpit = cockpit_root.resolve()
    pinned = pinned_root.resolve()
    launcher = launcher_path.resolve()
    dev_central = cockpit / "device-central"
    triage_docs = cockpit / "triage-docs"
    forks_dir = cockpit / "forks"

    raw_folders: List[Dict[str, str]] = []
    if dev_central.is_dir():
        raw_folders.append({"name": "Device-Central (Kit & Rules)", "path": str(dev_central)})
    if launcher.is_dir():
        raw_folders.append({"name": "ExpressiveLauncher", "path": str(launcher)})
    if forks_dir.is_dir():
        for fork in sorted(forks_dir.iterdir()):
            if fork.is_dir() and not fork.name.startswith("."):
                raw_folders.append({"name": f"ROM: {fork.name}", "path": str(fork.resolve())})
    if triage_docs.is_dir():
        raw_folders.append({"name": "Triage & Reference Docs", "path": str(triage_docs)})

    folders: List[Dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw_folders:
        if entry["path"] not in seen:
            seen.add(entry["path"])
            folders.append(entry)

    review_script = str(dev_central / "expressiveos-cheetah" / "tools" / "cockpit-review.sh")
    cockpit_script = str(dev_central / "expressiveos-cheetah" / "tools" / "eos-cockpit.sh")

    ws_data = {
        "folders": folders,
        "settings": {
            "git.ignoredRepositories": [str(pinned), str(triage_docs)],
            "git.autofetch": False,
            "gitlens.currentLine.enabled": False,
            "gitlens.codeLens.enabled": False,
            "gitlens.statusBar.enabled": True,
            "files.watcherExclude": {
                "**/.git/objects/**": True,
                "**/.git/subtree-cache/**": True,
                "**/node_modules/**": True,
                "**/out/**": True,
                "**/build/**": True,
                "**/build_output/**": True,
                "**/.superpowers/**": True,
            },
            "search.exclude": {
                "**/node_modules": True,
                "**/out": True,
                "**/build": True,
                "**/build_output": True,
                "**/.superpowers": True,
            },
        },
        "tasks": {
            "version": "2.0.0",
            "tasks": [
                {
                    "label": "EOS: Fast Safety & Lint Gate",
                    "type": "shell",
                    "command": f"perl -e 'alarm 60; exec @ARGV' -- \"{review_script}\" --packet-only",
                    "options": {"cwd": "${fileWorkspaceFolder}"},
                    "problemMatcher": [],
                    "presentation": {"reveal": "always", "panel": "shared"},
                },
                {
                    "label": "EOS: Run Two-Model Scorecard Audit",
                    "type": "shell",
                    "command": f"perl -e 'alarm 390; exec @ARGV' -- \"{review_script}\" --timeout 360",
                    "options": {"cwd": "${fileWorkspaceFolder}"},
                    "group": {"kind": "build", "isDefault": True},
                    "problemMatcher": [],
                    "presentation": {"reveal": "always", "panel": "shared"},
                },
                {
                    "label": "EOS: Cockpit Repo & Worktree Status",
                    "type": "shell",
                    "command": f"perl -e 'alarm 30; exec @ARGV' -- \"{cockpit_script}\" status",
                    "problemMatcher": [],
                    "presentation": {"reveal": "always", "panel": "shared"},
                },
            ],
        },
    }

    workspace_file.parent.mkdir(parents=True, exist_ok=True)
    workspace_file.write_text(json.dumps(ws_data, indent=2) + "\n", encoding="utf-8")
    return ws_data


def init_cockpit(
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
    pinned_root: Path = DEFAULT_PINNED_ROOT,
    launcher_path: Path = DEFAULT_LAUNCHER_PATH,
    workspace_file: Path = DEFAULT_WORKSPACE_FILE,
) -> Path:
    cockpit = cockpit_root.resolve()
    pinned = pinned_root.resolve()
    (cockpit / "forks").mkdir(parents=True, exist_ok=True)
    (cockpit / "triage-docs").mkdir(parents=True, exist_ok=True)
    (cockpit / ".reference" / "reports").mkdir(parents=True, exist_ok=True)

    for doc_name in TRIAGE_DOC_NAMES:
        src = pinned / doc_name
        dst = cockpit / "triage-docs" / doc_name
        if src.exists():
            if dst.is_symlink() or dst.exists():
                dst.unlink()
            dst.symlink_to(src)

    scorecard_link = cockpit / "triage-docs" / "LATEST-SCORECARD.md"
    scorecard_target = cockpit / ".reference" / "reports" / "latest-scorecard.md"
    if scorecard_link.is_symlink() or scorecard_link.exists():
        scorecard_link.unlink()
    scorecard_link.symlink_to(scorecard_target)

    update_code_workspace(
        workspace_file=workspace_file,
        cockpit_root=cockpit,
        launcher_path=launcher_path,
        pinned_root=pinned,
    )
    return workspace_file


def mount_fork(
    repo_spec: str,
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
    workspace_file: Path = DEFAULT_WORKSPACE_FILE,
    launcher_path: Path = DEFAULT_LAUNCHER_PATH,
    pinned_root: Path = DEFAULT_PINNED_ROOT,
    branch: str = "expressiveos-2.0",
    depth: int = 50,
    clone_url_override: Optional[str] = None,
) -> Path:
    if "/" not in repo_spec and not clone_url_override:
        repo_spec = f"ExpressiveOS/{repo_spec}"
    repo_name = repo_spec.split("/")[-1].removesuffix(".git")
    forks_dir = cockpit_root.resolve() / "forks"
    forks_dir.mkdir(parents=True, exist_ok=True)
    dest = forks_dir / repo_name

    if not (dest / ".git").exists():
        url = clone_url_override or f"https://github.com/{repo_spec}.git"
        cmd = ["git", "clone", "--depth", str(depth), "--single-branch", "-b", branch, url, str(dest)]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=600, check=False)
        if res.returncode != 0:
            if dest.exists() and not any(dest.iterdir()):
                dest.rmdir()
            raise RuntimeError(f"Failed to clone {url} ({branch}): {res.stderr.strip()}")

    update_code_workspace(
        workspace_file=workspace_file,
        cockpit_root=cockpit_root,
        launcher_path=launcher_path,
        pinned_root=pinned_root,
    )
    return dest


def deepen_fork(repo_name: str, depth: int, cockpit_root: Path = DEFAULT_COCKPIT_ROOT) -> None:
    dest = cockpit_root.resolve() / "forks" / repo_name
    if not (dest / ".git").exists():
        raise FileNotFoundError(f"Mounted fork not found: {dest}")
    res = subprocess.run(
        ["git", "-C", str(dest), "fetch", "--depth", str(depth)],
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"git fetch --depth {depth} failed in {dest}: {res.stderr.strip()}")


def collect_status(
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
    launcher_path: Path = DEFAULT_LAUNCHER_PATH,
    pinned_root: Path = DEFAULT_PINNED_ROOT,
) -> List[RepoStatus]:
    cockpit = cockpit_root.resolve()
    candidates: List[Path] = []
    if (cockpit / "device-central" / ".git").exists():
        candidates.append(cockpit / "device-central")
    if (launcher_path / ".git").exists():
        candidates.append(launcher_path.resolve())
    if (cockpit / "forks").is_dir():
        for child in sorted((cockpit / "forks").iterdir()):
            if (child / ".git").exists():
                candidates.append(child)
    rom_build = pinned_root.resolve() / "rom_build"
    if rom_build.is_dir():
        for child in sorted(rom_build.iterdir()):
            if (child / ".git").exists():
                candidates.append(child)
    return [inspect_repo(p) for p in candidates]


def _print_disk_audit(report: DiskAuditReport, as_json: bool) -> None:
    if as_json:
        print(json.dumps(asdict(report), indent=2))
        return
    for idx, (title, items) in enumerate(
        [
            ("Group 1: Stale pinned-root build_output artifacts", report.group1_build_output),
            ("Group 2: Clean, already-merged Launcher triage clones", report.group2_el_clones),
            ("Group 3: Clean, already-merged rom_build/kit-* worktrees", report.group3_kit_worktrees),
        ],
        start=1,
    ):
        total = sum(int(x.get("size_bytes", 0)) for x in items)
        print(f"=== {title} ({len(items)} items, {_human_bytes(total)}) ===")
        for item in items:
            br = f" [{item['branch']}]" if "branch" in item else ""
            print(f"  [G{idx}] {_human_bytes(int(item.get('size_bytes', 0))):>10}  {item['path']}{br}")
    print(f"=== Protected / Never Touched ({len(report.protected)} items) ===")
    for item in report.protected:
        print(f"  [KEEP] {_human_bytes(int(item.get('size_bytes', 0))):>10}  {item['path']}  ({item['reason']})")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ExpressiveOS VS Code Multi-Model Cockpit Manager")
    parser.add_argument("--developer-root", default=str(DEFAULT_DEV_ROOT))
    parser.add_argument("--pinned-root", default=str(DEFAULT_PINNED_ROOT))
    parser.add_argument("--cockpit-root", default=str(DEFAULT_COCKPIT_ROOT))
    parser.add_argument("--launcher-path", default=str(DEFAULT_LAUNCHER_PATH))
    parser.add_argument("--workspace-file", default=str(DEFAULT_WORKSPACE_FILE))

    sub = parser.add_subparsers(dest="subcmd", required=True)
    sub.add_parser("init")
    sub.add_parser("status")

    p_mount = sub.add_parser("mount")
    p_mount.add_argument("repo")
    p_mount.add_argument("--branch", default="expressiveos-2.0")
    p_mount.add_argument("--depth", type=int, default=50)

    p_deep = sub.add_parser("deepen")
    p_deep.add_argument("repo")
    p_deep.add_argument("depth", type=int)

    p_audit = sub.add_parser("disk-audit")
    p_audit.add_argument("--json", action="store_true")

    p_reclaim = sub.add_parser("disk-reclaim")
    p_reclaim.add_argument("--confirm-group", type=int, choices=[1, 2, 3], required=True)

    ns = parser.parse_args(argv)
    dev_root = Path(ns.developer_root).resolve()
    pinned_root = Path(ns.pinned_root).resolve()
    cockpit_root = Path(ns.cockpit_root).resolve()
    launcher_path = Path(ns.launcher_path).resolve()
    ws_file = Path(ns.workspace_file).resolve()

    if ns.subcmd == "init":
        out = init_cockpit(cockpit_root, pinned_root, launcher_path, ws_file)
        print(f"COCKPIT_INIT=OK workspace={out}")
        return 0
    if ns.subcmd == "mount":
        dest = mount_fork(
            ns.repo,
            cockpit_root=cockpit_root,
            workspace_file=ws_file,
            launcher_path=launcher_path,
            pinned_root=pinned_root,
            branch=ns.branch,
            depth=ns.depth,
        )
        print(f"COCKPIT_MOUNT=OK path={dest}")
        return 0
    if ns.subcmd == "deepen":
        deepen_fork(ns.repo, ns.depth, cockpit_root=cockpit_root)
        print(f"COCKPIT_DEEPEN=OK repo={ns.repo} depth={ns.depth}")
        return 0
    if ns.subcmd == "status":
        rows = collect_status(cockpit_root, launcher_path, pinned_root)
        print(f"{'REPO':<36} {'BRANCH':<40} {'DIRTY':>5} {'UNPUSHED':>8}")
        print("-" * 93)
        for r in rows:
            print(f"{r.name:<36} {r.branch:<40} {r.dirty_count:>5} {r.unpushed_count:>8}")
        return 0
    if ns.subcmd == "disk-audit":
        rep = audit_reclaimable_disk(developer_root=dev_root, pinned_root=pinned_root)
        _print_disk_audit(rep, as_json=ns.json)
        return 0
    if ns.subcmd == "disk-reclaim":
        removed = reclaim_group(ns.confirm_group, developer_root=dev_root, pinned_root=pinned_root)
        for p in removed:
            print(f"RECLAIMED: {p}")
        print(f"DISK_RECLAIM_GROUP_{ns.confirm_group}=OK count={len(removed)}")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
