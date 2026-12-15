#!/usr/bin/env python3
"""Offline unit tests for expressiveos-cheetah/tools/eos_cockpit_lib.py."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOOLS_DIR = TESTS_DIR.parent.parent / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import eos_cockpit_lib as cockpit  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return res.stdout.strip()


def _init_repo_with_origin(base: Path, name: str, branch: str = "main") -> tuple[Path, Path]:
    bare = base / "remotes" / f"{name}.git"
    bare.mkdir(parents=True)
    subprocess.run(["git", "init", "--bare", "-b", branch, str(bare)], capture_output=True, timeout=15, check=True)

    work = base / name
    work.mkdir(parents=True)
    _git(work, "init", "-b", branch)
    _git(work, "config", "user.email", "test@expressiveos.dev")
    _git(work, "config", "user.name", "Test Runner")
    (work / "README.md").write_text(f"# {name}\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "-m", "initial")
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "-u", "origin", branch)
    return work, bare


class TestEosCockpitLib(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="test-eos-cockpit-")
        self.td = Path(self._td.name).resolve()
        self.dev_root = self.td / "Developer"
        self.dev_root.mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()

    def test_disk_audit_never_marks_unpushed_dirty_or_detached_as_reclaimable(self):
        # Set up fake pinned root on evolution/kodiak-port + origin/main
        pinned, pinned_bare = _init_repo_with_origin(self.dev_root, "ExpressiveOS", branch="main")
        _git(pinned, "checkout", "-b", "evolution/kodiak-port")
        for fn in ("HANDOFF.md", "bugfix.md", "COMMUNITY_TRIAGE.md"):
            (pinned / fn).write_text(f"# {fn}\n", encoding="utf-8")

        # (a) Group 1: build_output zip
        build_out = pinned / "build_output"
        build_out.mkdir()
        (build_out / "old-unofficial.zip").write_bytes(b"Z" * 4096)

        # (b) Group 2: clean merged el-triage-* clone whose HEAD is reachable on origin
        el_merged, _ = _init_repo_with_origin(self.dev_root, "el-triage-20261212-merged", branch="codex/pixel-parity")

        # (c) Group 3: clean merged rom_build/kit-merged worktree whose branch is merged into origin/main
        rom_build = pinned / "rom_build"
        rom_build.mkdir()
        kit_merged = rom_build / "kit-merged"
        _git(pinned, "worktree", "add", "-b", "chore/kit-merged", str(kit_merged), "origin/main")

        # Active protected feature worktree kit-silk-aurora (explicitly protected even if clean)
        kit_active = rom_build / "kit-silk-aurora"
        _git(pinned, "worktree", "add", "-b", "eos/kinetic-bloom-bootanim", str(kit_active), "origin/main")

        # (d) Protected: unpushed rom_build/triage-unpushed clone (unpushed_count == 1)
        unpushed, _ = _init_repo_with_origin(rom_build, "triage-20261214-unpushed", branch="expressiveos-2.0")
        _git(unpushed, "checkout", "-b", "fix/local-only")
        (unpushed / "fix.txt").write_text("local fix\n", encoding="utf-8")
        _git(unpushed, "add", "fix.txt")
        _git(unpushed, "commit", "-m", "unpushed fix")

        # (e) Protected: dirty detached expressiveos-flasher
        flasher, _ = _init_repo_with_origin(self.dev_root, "expressiveos-flasher", branch="main")
        head_sha = _git(flasher, "rev-parse", "HEAD")
        _git(flasher, "checkout", "--detach", head_sha)
        (flasher / "dirty.ts").write_text("export const x = 1;\n", encoding="utf-8")

        # (f) Protected: keys backup directory
        keys_dir = self.td / "ExpressiveOS-keys-backup"
        keys_dir.mkdir()
        (keys_dir / "releasekey.pk8").write_bytes(b"SECRET")

        report = cockpit.audit_reclaimable_disk(developer_root=self.dev_root, pinned_root=pinned)

        g1_paths = {Path(x["path"]).resolve() for x in report.group1_build_output}
        g2_paths = {Path(x["path"]).resolve() for x in report.group2_el_clones}
        g3_paths = {Path(x["path"]).resolve() for x in report.group3_kit_worktrees}
        prot_paths = {Path(x["path"]).resolve() for x in report.protected}

        self.assertIn((build_out / "old-unofficial.zip").resolve(), g1_paths)
        self.assertIn(el_merged.resolve(), g2_paths)
        self.assertIn(kit_merged.resolve(), g3_paths)

        for must_protect in (unpushed.resolve(), flasher.resolve(), kit_active.resolve(), pinned.resolve()):
            self.assertIn(must_protect, prot_paths)
            self.assertNotIn(must_protect, g1_paths | g2_paths | g3_paths)

        # Attempting to reclaim a protected path directly must raise ValueError
        with self.assertRaises(ValueError):
            cockpit.reclaim_protected_guard(unpushed.resolve(), report)

    def test_update_code_workspace_idempotent_and_disables_gitlens_autoblamers(self):
        pinned = self.dev_root / "ExpressiveOS"
        pinned.mkdir()
        cockpit_root = self.dev_root / "eos-cockpit"
        (cockpit_root / "device-central").mkdir(parents=True)
        (cockpit_root / "triage-docs").mkdir(parents=True)
        (cockpit_root / "forks" / "frameworks_base").mkdir(parents=True)
        launcher = self.dev_root / "ExpressiveLauncher"
        launcher.mkdir()
        ws_file = self.dev_root / "ExpressiveOS-Cockpit.code-workspace"

        first = cockpit.update_code_workspace(
            workspace_file=ws_file,
            cockpit_root=cockpit_root,
            launcher_path=launcher,
            pinned_root=pinned,
        )
        second = cockpit.update_code_workspace(
            workspace_file=ws_file,
            cockpit_root=cockpit_root,
            launcher_path=launcher,
            pinned_root=pinned,
        )
        self.assertEqual(first, second)

        saved = json.loads(ws_file.read_text(encoding="utf-8"))
        folder_paths = [f["path"] for f in saved["folders"]]
        self.assertEqual(len(folder_paths), len(set(folder_paths)))
        self.assertIn(str((cockpit_root / "forks" / "frameworks_base").resolve()), folder_paths)
        self.assertIs(saved["settings"]["gitlens.currentLine.enabled"], False)
        self.assertIn(str(pinned.resolve()), saved["settings"]["git.ignoredRepositories"])
        task_labels = {t["label"] for t in saved["tasks"]["tasks"]}
        self.assertIn("EOS: Fast Safety & Lint Gate", task_labels)
        self.assertIn("EOS: Run Two-Model Scorecard Audit", task_labels)
        self.assertIn("EOS: Cockpit Repo & Worktree Status", task_labels)

    def test_init_creates_triage_doc_symlinks_and_mount_clones_local_remote(self):
        pinned, _ = _init_repo_with_origin(self.dev_root, "ExpressiveOS", branch="main")
        for fn in ("HANDOFF.md", "bugfix.md", "COMMUNITY_TRIAGE.md"):
            (pinned / fn).write_text(f"content of {fn}\n", encoding="utf-8")

        cockpit_root = self.dev_root / "eos-cockpit"
        (cockpit_root / "device-central").mkdir(parents=True)
        launcher = self.dev_root / "ExpressiveLauncher"
        launcher.mkdir()
        ws_file = self.dev_root / "ExpressiveOS-Cockpit.code-workspace"

        cockpit.init_cockpit(
            cockpit_root=cockpit_root,
            pinned_root=pinned,
            launcher_path=launcher,
            workspace_file=ws_file,
        )

        for fn in ("HANDOFF.md", "bugfix.md", "COMMUNITY_TRIAGE.md"):
            link = cockpit_root / "triage-docs" / fn
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), (pinned / fn).resolve())

        # Mount a local bare repo via URL override
        _, fork_bare = _init_repo_with_origin(self.dev_root, "seed_vendor_eos", branch="expressiveos-2.0")
        mounted = cockpit.mount_fork(
            repo_spec="ExpressiveOS/vendor_expressiveos",
            cockpit_root=cockpit_root,
            workspace_file=ws_file,
            launcher_path=launcher,
            pinned_root=pinned,
            branch="expressiveos-2.0",
            depth=10,
            clone_url_override=str(fork_bare),
        )
        self.assertTrue((mounted / ".git").exists())
        st = cockpit.inspect_repo(mounted)
        self.assertEqual(st.branch, "expressiveos-2.0")
        self.assertEqual(st.dirty_count, 0)

    def test_pushed_unmerged_topic_worktree_protected_and_group2_uses_git_worktree_remove(self):
        pinned, _ = _init_repo_with_origin(self.dev_root, "ExpressiveOS", branch="main")
        launcher, _ = _init_repo_with_origin(self.dev_root, "ExpressiveLauncher", branch="codex/pixel-parity")

        # Linked worktree 1: pushed topic branch NOT merged into origin/codex/pixel-parity -> MUST BE PROTECTED
        el_open_pr = self.dev_root / "el-triage-20261212-unfolded-clear-all"
        _git(launcher, "worktree", "add", "-b", "fix/unfolded-clear-all", str(el_open_pr), "origin/codex/pixel-parity")
        (el_open_pr / "OverviewState.kt").write_text("class OverviewState\n", encoding="utf-8")
        _git(el_open_pr, "add", "OverviewState.kt")
        _git(el_open_pr, "commit", "-m", "open draft PR commit")
        _git(el_open_pr, "push", "-u", "origin", "fix/unfolded-clear-all")

        # Linked worktree 2: topic branch already merged into origin/codex/pixel-parity -> RECLAIMABLE Group 2
        el_merged_wt = self.dev_root / "el-triage-20261211-header-glass"
        _git(launcher, "worktree", "add", "-b", "fix/header-glass", str(el_merged_wt), "origin/codex/pixel-parity")

        report = cockpit.audit_reclaimable_disk(developer_root=self.dev_root, pinned_root=pinned)
        g2_paths = {Path(x["path"]).resolve() for x in report.group2_el_clones}
        prot_paths = {Path(x["path"]).resolve() for x in report.protected}

        self.assertNotIn(el_open_pr.resolve(), g2_paths)
        self.assertIn(el_open_pr.resolve(), prot_paths)
        self.assertIn(el_merged_wt.resolve(), g2_paths)

        # Reclaiming Group 2 must use `git worktree remove` cleanly so ExpressiveLauncher has no stale worktree registration
        removed = cockpit.reclaim_group(2, developer_root=self.dev_root, pinned_root=pinned)
        self.assertIn(str(el_merged_wt.resolve()), removed)
        self.assertFalse(el_merged_wt.exists())
        wt_list = _git(launcher, "worktree", "list")
        self.assertNotIn("el-triage-20261211-header-glass", wt_list)
        self.assertTrue((launcher / ".git" / "worktrees" / "el-triage-20261212-unfolded-clear-all").is_dir())
        self.assertFalse((launcher / ".git" / "worktrees" / "el-triage-20261211-header-glass").exists())

        # Also check VS Code multi-root tasks include `${fileWorkspaceFolder}` cwd
        cockpit_root = self.dev_root / "eos-cockpit"
        (cockpit_root / "device-central").mkdir(parents=True)
        ws_file = self.dev_root / "ExpressiveOS-Cockpit.code-workspace"
        ws = cockpit.update_code_workspace(ws_file, cockpit_root, launcher, pinned)
        review_task = next(t for t in ws["tasks"]["tasks"] if t["label"] == "EOS: Run Two-Model Scorecard Audit")
        self.assertEqual(review_task["options"]["cwd"], "${fileWorkspaceFolder}")

    def test_reclaim_group_removes_clean_submodule_worktree(self):
        pinned, _ = _init_repo_with_origin(self.dev_root, "ExpressiveOS", branch="main")
        _, sub_bare = _init_repo_with_origin(self.dev_root, "submod_lib", branch="main")
        launcher, _ = _init_repo_with_origin(self.dev_root, "ExpressiveLauncher", branch="codex/pixel-parity")
        subprocess.run(
            ["git", "-C", str(launcher), "-c", "protocol.file.allow=always", "submodule", "add", str(sub_bare), "submod"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )
        _git(launcher, "commit", "-m", "add submodule")
        _git(launcher, "push", "origin", "codex/pixel-parity")

        el_sub_wt = self.dev_root / "el-triage-20261211-submod"
        _git(launcher, "worktree", "add", "-b", "fix/submod-merged", str(el_sub_wt), "origin/codex/pixel-parity")
        subprocess.run(
            ["git", "-C", str(el_sub_wt), "-c", "protocol.file.allow=always", "submodule", "update", "--init"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        )

        removed = cockpit.reclaim_group(2, developer_root=self.dev_root, pinned_root=pinned)
        self.assertIn(str(el_sub_wt.resolve()), removed)
        self.assertFalse(el_sub_wt.exists())

    def test_build_output_symlink_never_deletes_outside_target_and_ignored_keystore_protects_clone(self):
        pinned, _ = _init_repo_with_origin(self.dev_root, "ExpressiveOS", branch="main")
        precious = self.td / "precious_keys"
        precious.mkdir()
        (precious / "keep.txt").write_text("do not delete\n", encoding="utf-8")

        build_out = pinned / "build_output"
        build_out.mkdir()
        sym = build_out / "link-to-precious"
        sym.symlink_to(precious)

        cockpit.reclaim_group(1, developer_root=self.dev_root, pinned_root=pinned)
        self.assertFalse(sym.exists() or sym.is_symlink())
        self.assertTrue((precious / "keep.txt").is_file(), "Symlink target outside build_output was deleted!")

        # Standalone merged el-triage-* clone containing a gitignored .jks keystore must be PROTECTED
        el_ks, _ = _init_repo_with_origin(self.dev_root, "el-triage-20261210-ks", branch="codex/pixel-parity")
        (el_ks / ".gitignore").write_text("*.jks\n", encoding="utf-8")
        _git(el_ks, "add", ".gitignore")
        _git(el_ks, "commit", "-m", "ignore jks")
        _git(el_ks, "push", "origin", "codex/pixel-parity")
        (el_ks / "local-signing.jks").write_bytes(b"KEYSTORE")

        rep = cockpit.audit_reclaimable_disk(developer_root=self.dev_root, pinned_root=pinned)
        g2_paths = {os.path.abspath(str(x["path"])) for x in rep.group2_el_clones}
        self.assertNotIn(os.path.abspath(str(el_ks)), g2_paths)

        # Linked worktree (`.git` file, not directory!) containing gitignored `.dev.vars` must ALSO be PROTECTED
        (pinned / ".gitignore").write_text(".dev.vars\n*.jks\n", encoding="utf-8")
        _git(pinned, "add", ".gitignore")
        _git(pinned, "commit", "-m", "ignore dev.vars")
        _git(pinned, "push", "origin", "main")
        rom_build = pinned / "rom_build"
        rom_build.mkdir(exist_ok=True)
        kit_wt_secret = rom_build / "kit-has-dev-vars"
        _git(pinned, "worktree", "add", "-b", "chore/kit-dev-vars", str(kit_wt_secret), "origin/main")
        (kit_wt_secret / "tools").mkdir()
        (kit_wt_secret / "tools" / ".dev.vars").write_text("SECRET_TOKEN=xyz\n", encoding="utf-8")

        # Stray `.pk8` inside `build_output` must ALSO be PROTECTED
        stray_key = build_out / "stray-release.pk8"
        stray_key.write_bytes(b"PK8KEY")

        rep2 = cockpit.audit_reclaimable_disk(developer_root=self.dev_root, pinned_root=pinned)
        g1_paths2 = {os.path.abspath(str(x["path"])) for x in rep2.group1_build_output}
        g3_paths2 = {os.path.abspath(str(x["path"])) for x in rep2.group3_kit_worktrees}
        prot_paths2 = {os.path.abspath(str(x["path"])) for x in rep2.protected}

        self.assertNotIn(os.path.abspath(str(kit_wt_secret)), g3_paths2)
        self.assertIn(os.path.abspath(str(kit_wt_secret)), prot_paths2)
        self.assertNotIn(os.path.abspath(str(stray_key)), g1_paths2)
        self.assertIn(os.path.abspath(str(stray_key)), prot_paths2)


if __name__ == "__main__":
    unittest.main()
