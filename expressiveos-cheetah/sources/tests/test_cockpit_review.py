#!/usr/bin/env python3
"""Offline unit tests for expressiveos-cheetah/tools/cockpit_review.py."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
TOOLS_DIR = TESTS_DIR.parent.parent / "tools"
REPO_ROOT = TESTS_DIR.parent.parent.parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import cockpit_review as cr  # noqa: E402


def _load_hook_mod():
    hook_path = REPO_ROOT / ".agents" / "scripts" / "hook-pre-tool.py"
    spec = importlib.util.spec_from_file_location("hook_pre_tool_for_scorecard_test", hook_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hook_pre_tool_for_scorecard_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    return res.stdout.strip()


def _make_feature_repo(base: Path) -> Path:
    repo = base / "sample-repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@expressiveos.dev")
    _git(repo, "config", "user.name", "Test Runner")
    (repo / "README.md").write_text("# Sample\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "base commit")
    _git(repo, "checkout", "-b", "fix/crash-guard")
    return repo


class TestCockpitReview(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="test-cockpit-review-")
        self.td = Path(self._td.name).resolve()
        self.cockpit_root = self.td / "eos-cockpit"
        self.cockpit_root.mkdir(parents=True)

    def tearDown(self):
        self._td.cleanup()

    def test_dirty_worktree_cannot_stamp_mergeable_sha_go(self):
        repo = _make_feature_repo(self.td)
        (repo / "README.md").write_text("# Uncommitted edit\n", encoding="utf-8")

        card = cr.run_review(
            repo_path=repo,
            base_ref="main",
            caller_harness="antigravity",
            cockpit_root=self.cockpit_root,
        )
        self.assertTrue(card.dirty)
        self.assertEqual(card.verdict, "NO-GO")
        self.assertTrue(any("Uncommitted working-tree changes present" in b for b in card.blockers))

    def test_deterministic_gate_failure_short_circuits_before_second_model(self):
        repo = _make_feature_repo(self.td)
        marker = self.td / "reviewer_was_called"
        (repo / "broken.xml").write_text("<manifest><unclosed></manifest>\n", encoding="utf-8")
        _git(repo, "add", "broken.xml")
        _git(repo, "commit", "-m", "add broken xml")

        reviewer_cmd = [
            sys.executable,
            "-c",
            f"from pathlib import Path; Path({str(marker)!r}).write_text('called'); print('{{}}')",
        ]
        card = cr.run_review(
            repo_path=repo,
            base_ref="main",
            caller_harness="antigravity",
            reviewer_cmd=reviewer_cmd,
            cockpit_root=self.cockpit_root,
        )
        self.assertFalse(card.deterministic_gates_passed)
        self.assertEqual(card.verdict, "NO-GO")
        self.assertFalse(marker.exists())

    def test_reviewer_timeout_and_malformed_output_fail_closed(self):
        repo = _make_feature_repo(self.td)
        (repo / "ok.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
        _git(repo, "add", "ok.py")
        _git(repo, "commit", "-m", "valid python helper")

        # (a) Timeout -> NO-GO
        sleep_cmd = [sys.executable, "-c", "import time; time.sleep(5)"]
        card_timeout = cr.run_review(
            repo_path=repo,
            base_ref="main",
            caller_harness="antigravity",
            reviewer_cmd=sleep_cmd,
            timeout_sec=1,
            cockpit_root=self.cockpit_root,
        )
        self.assertEqual(card_timeout.verdict, "NO-GO")
        self.assertTrue(any("Second-model review timed out" in b for b in card_timeout.blockers))

        # (b) Malformed non-JSON output -> NO-GO
        prose_cmd = [sys.executable, "-c", "print('Looks fine to me, ship it!')"]
        card_malformed = cr.run_review(
            repo_path=repo,
            base_ref="main",
            caller_harness="antigravity",
            reviewer_cmd=prose_cmd,
            timeout_sec=10,
            cockpit_root=self.cockpit_root,
        )
        self.assertEqual(card_malformed.verdict, "NO-GO")

        # (c) --packet-only -> PENDING_SECOND_MODEL
        card_packet = cr.run_review(
            repo_path=repo,
            base_ref="main",
            caller_harness="antigravity",
            packet_only=True,
            cockpit_root=self.cockpit_root,
        )
        self.assertEqual(card_packet.verdict, "PENDING_SECOND_MODEL")

        # (d) Non-zero exit with Claude JSON error envelope -> extracts clean human-readable `result` string
        auth_err_json = {
            "type": "result",
            "is_error": True,
            "result": "Failed to authenticate: this login reached its time limit. Run `claude auth login` to sign in again.",
        }
        auth_fail_cmd = [
            sys.executable,
            "-c",
            f"import json, sys; print(json.dumps({auth_err_json!r})); sys.exit(1)",
        ]
        card_auth = cr.run_review(
            repo_path=repo,
            base_ref="main",
            caller_harness="antigravity",
            reviewer_cmd=auth_fail_cmd,
            timeout_sec=10,
            cockpit_root=self.cockpit_root,
        )
        self.assertEqual(card_auth.verdict, "NO-GO")
        self.assertEqual(len(card_auth.blockers), 1)
        self.assertIn("claude auth login", card_auth.blockers[0])
        self.assertNotIn('"is_error"', card_auth.blockers[0])

    def test_valid_second_model_go_writes_plain_english_scorecard_and_passes_hook_merge_check(self):
        repo = _make_feature_repo(self.td)
        (repo / "fix.sh").write_text("#!/usr/bin/env bash\nset -euo pipefail\necho ok\n", encoding="utf-8")
        _git(repo, "add", "fix.sh")
        _git(repo, "commit", "-m", "add safe shell script")

        # Simulate Claude Code `--output-format json` envelope wrapping structured JSON verdict
        inner_verdict = {
            "verdict": "GO",
            "plain_summary": "Adds a syntax-checked helper script with strict error handling.",
            "blast_radius": "Host build-kit CLI only; zero Android runtime partitions touched.",
            "blockers": [],
            "risks": ["Low: verify executable bit in callers."],
        }
        claude_envelope = {"type": "result", "subtype": "success", "is_error": False, "result": json.dumps(inner_verdict)}
        mock_claude_cmd = [sys.executable, "-c", f"import json; print(json.dumps({claude_envelope!r}))"]

        card = cr.run_review(
            repo_path=repo,
            base_ref="main",
            caller_harness="antigravity",
            reviewer_cmd=mock_claude_cmd,
            timeout_sec=15,
            cockpit_root=self.cockpit_root,
        )
        self.assertEqual(card.verdict, "GO")
        self.assertFalse(card.dirty)
        self.assertEqual(card.reviewer_harness, "agy-gemini")

        md_path = repo / ".reference" / "reports" / "latest-scorecard.md"
        self.assertTrue(md_path.is_file())
        md_text = md_path.read_text(encoding="utf-8")
        self.assertIn("Plain-English Safety Scorecard", md_text)
        self.assertIn("Adds a syntax-checked helper script", md_text)
        self.assertIn("VERDICT: GO", md_text)

        hook_mod = _load_hook_mod()
        for caller in ("antigravity", "claude"):
            ok, msg = hook_mod.verify_merge_scorecard(
                repo, cockpit_root=self.cockpit_root, active_harness=caller
            )
            self.assertTrue(ok, msg)

    def test_default_reviewer_is_agy_gemini_with_rule_9_flags_and_opt_in_mlx_claude_still_work(self):
        self.assertEqual(cr.detect_caller_harness({"CLAUDECODE": "1"}), "claude")
        self.assertEqual(cr.detect_caller_harness({"EOS_CALLER_MODEL": "claude-opus-5-5-high"}), "claude")
        self.assertEqual(cr.detect_caller_harness({}), "antigravity")

        packet_file = self.td / "sample-packet.md"
        packet_file.write_text("# Diff Packet\n", encoding="utf-8")

        # Standing default -> headless agy Gemini (`gemini-4-carbon-high`) with Rule §9 flags
        cmd_default = cr.build_default_reviewer_cmd("antigravity", packet_path=packet_file, timeout_sec=240)
        self.assertEqual(Path(cmd_default[0]).name, "agy")
        self.assertIn("gemini-4-carbon-high", cmd_default)
        self.assertNotIn("claude-opus-5-5-high", cmd_default)
        self.assertNotIn("--mode", cmd_default)
        self.assertNotIn("plan", cmd_default)
        self.assertIn("--sandbox", cmd_default)
        self.assertIn("--dangerously-skip-permissions", cmd_default)
        self.assertIn("--disable-slash-commands", cmd_default)
        self.assertIn("--add-dir", cmd_default)
        self.assertEqual(cmd_default[cmd_default.index("--add-dir") + 1], str(packet_file.resolve().parent))
        self.assertIn("--print-timeout", cmd_default)
        self.assertEqual(cmd_default[cmd_default.index("--print-timeout") + 1], "240s")
        self.assertTrue(any(a.startswith("-p=") and str(packet_file) in a for a in cmd_default))

        # Explicit opt-in `--reviewer mlx` -> local MLX PR-Agent (`--mlx-eval`)
        cmd_mlx = cr.build_default_reviewer_cmd("antigravity", packet_path=packet_file, reviewer="mlx")
        self.assertIn("--mlx-eval", cmd_mlx)
        self.assertNotIn("claude-opus-5-5-high", cmd_mlx)
        self.assertIn(str(packet_file), cmd_mlx)

        # Explicit opt-in `--reviewer claude` -> Ultra `agy --model claude-opus-5-5-high`
        cmd_claude = cr.build_default_reviewer_cmd("antigravity", packet_path=packet_file, reviewer="claude")
        self.assertEqual(Path(cmd_claude[0]).name, "agy")
        self.assertIn("claude-opus-5-5-high", cmd_claude)
        self.assertIn("--dangerously-skip-permissions", cmd_claude)
        self.assertTrue(any(a.startswith("-p=") and str(packet_file) in a for a in cmd_claude))

        # Explicit opt-in `--reviewer gemini` -> Ultra `agy --model gemini-4-carbon-high`
        cmd_gemini = cr.build_default_reviewer_cmd("claude", packet_path=packet_file, reviewer="gemini")
        self.assertEqual(Path(cmd_gemini[0]).name, "agy")
        self.assertIn("gemini-4-carbon-high", cmd_gemini)
        self.assertTrue(any(a.startswith("-p=") and str(packet_file) in a for a in cmd_gemini))

        # agy JSON envelope (`status: "SUCCESS"`, `structured_output`) parses cleanly, and non-SUCCESS fails closed
        agy_env = {
            "status": "SUCCESS",
            "structured_output": {
                "verdict": "GO",
                "plain_summary": "Clean change.",
                "blast_radius": "Kit CLI only.",
                "blockers": [],
                "risks": [],
            },
        }
        parsed = cr._parse_reviewer_output(json.dumps(agy_env))
        self.assertEqual(parsed["verdict"], "GO")
        with self.assertRaises(ValueError):
            cr._parse_reviewer_output(json.dumps({"status": "ERROR", "response": "quota error"}))

    def test_local_mlx_http_eval_end_to_end_and_fail_closed(self):
        repo = _make_feature_repo(self.td)
        (repo / "helper.py").write_text("def double(x: int) -> int:\n    return x * 2\n", encoding="utf-8")
        _git(repo, "add", "helper.py")
        _git(repo, "commit", "-m", "add helper")

        state = {"mode": "good"}

        class MockMlxHandler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):  # noqa: A002
                return

            def do_GET(self):
                if self.path == "/v1/models":
                    body = json.dumps({"data": [{"id": "mock-mlx"}]}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                if self.path != "/v1/chat/completions":
                    self.send_response(404)
                    self.end_headers()
                    return
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if state["mode"] == "good":
                    content = (
                        "```json\n"
                        + json.dumps({
                            "verdict": "GO",
                            "plain_summary": "Adds a small pure helper function.",
                            "blast_radius": "Single helper module only.",
                            "blockers": [],
                            "risks": [],
                        })
                        + "\n```"
                    )
                else:
                    content = "Looks good to me without JSON"
                body = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockMlxHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            card_go = cr.run_review(
                repo_path=repo,
                base_ref="main",
                caller_harness="antigravity",
                timeout_sec=15,
                cockpit_root=self.cockpit_root,
                reviewer="mlx",
                mlx_host="127.0.0.1",
                mlx_port=port,
            )
            self.assertEqual(card_go.verdict, "GO")
            self.assertEqual(card_go.reviewer_harness, "mlx-pr-agent")
            hook_mod = _load_hook_mod()
            for caller in ("antigravity", "claude"):
                ok, msg = hook_mod.verify_merge_scorecard(
                    repo, cockpit_root=self.cockpit_root, active_harness=caller
                )
                self.assertTrue(ok, msg)

            state["mode"] = "malformed"
            card_bad = cr.run_review(
                repo_path=repo,
                base_ref="main",
                caller_harness="antigravity",
                timeout_sec=15,
                cockpit_root=self.cockpit_root,
                reviewer="mlx",
                mlx_host="127.0.0.1",
                mlx_port=port,
            )
            self.assertEqual(card_bad.verdict, "NO-GO")
        finally:
            srv.shutdown()
            srv.server_close()
            t.join(timeout=5)

    def test_empty_or_base_head_diff_fails_closed_no_go(self):
        repo = _make_feature_repo(self.td)
        marker = self.td / "should_not_run"
        reviewer_cmd = [
            sys.executable,
            "-c",
            f"from pathlib import Path; Path({str(marker)!r}).write_text('ran'); print('{{}}')",
        ]
        card = cr.run_review(
            repo_path=repo,
            base_ref="HEAD",
            caller_harness="antigravity",
            reviewer_cmd=reviewer_cmd,
            cockpit_root=self.cockpit_root,
        )
        self.assertEqual(card.verdict, "NO-GO")
        self.assertFalse(marker.exists())

    def test_staged_rename_to_scratch_is_treated_as_dirty_and_nearest_base_ref_selected(self):
        repo = _make_feature_repo(self.td)
        # Create an old `origin/main` ref and a newer `origin/codex/pixel-parity` ref closer to HEAD
        base_sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "update-ref", "refs/remotes/origin/main", base_sha)
        (repo / "step1.txt").write_text("1\n", encoding="utf-8")
        _git(repo, "add", "step1.txt")
        _git(repo, "commit", "-m", "parity base")
        parity_sha = _git(repo, "rev-parse", "HEAD")
        _git(repo, "update-ref", "refs/remotes/origin/codex/pixel-parity", parity_sha)
        (repo / "step2.txt").write_text("2\n", encoding="utf-8")
        _git(repo, "add", "step2.txt")
        _git(repo, "commit", "-m", "feature commit")

        self.assertEqual(cr.resolve_default_base_ref(repo), "origin/codex/pixel-parity")

        # Stage a tracked file rename into .superpowers/ -> MUST be treated as dirty!
        (repo / ".superpowers").mkdir()
        _git(repo, "mv", "README.md", ".superpowers/README.md")
        card = cr.run_review(
            repo_path=repo,
            base_ref="origin/codex/pixel-parity",
            caller_harness="antigravity",
            cockpit_root=self.cockpit_root,
        )
        self.assertTrue(card.dirty)
        self.assertEqual(card.verdict, "NO-GO")

    def test_adversarial_prompt_aligns_with_frozen_integrity_policy(self):
        self.assertNotIn("does NOT support", cr.ADVERSARIAL_SYSTEM_PROMPT)
        self.assertIn("FROZEN AS-IS", cr.ADVERSARIAL_SYSTEM_PROMPT)
        self.assertIn("NEW addition or tuning", cr.ADVERSARIAL_SYSTEM_PROMPT)

    def test_select_system_prompt_scopes_host_tooling_away_from_rom_invariants(self):
        host_files = [
            ".github/workflows/kit-tests.yml",
            "docs/superpowers/specs/design.md",
            "tools/expressiveos_guard_bot/src/rules.ts",
            "tools/expressiveos_guard_bot/package-lock.json",
        ]
        prompt = cr.select_system_prompt(host_files)
        self.assertEqual(prompt, cr.HOST_TOOLING_SYSTEM_PROMPT)
        self.assertNotIn("Play Integrity", prompt)
        self.assertNotIn("keybox", prompt)
        self.assertNotIn("RKP", prompt)

        rom_files = ["tools/helper.py", "frameworks/base/services/core/java/Foo.java"]
        self.assertEqual(cr.select_system_prompt(rom_files), cr.ADVERSARIAL_SYSTEM_PROMPT)
        self.assertEqual(cr.select_system_prompt([]), cr.ADVERSARIAL_SYSTEM_PROMPT)

    def test_build_diff_packet_prioritizes_runtime_code_and_omits_lockfile_hunks(self):
        repo = _make_feature_repo(self.td)
        (repo / "docs").mkdir()
        (repo / "docs" / "notes.md").write_text("# Doc\n" + ("doc line\n" * 50), encoding="utf-8")
        (repo / "tools" / "bot" / "src").mkdir(parents=True)
        (repo / "tools" / "bot" / "src" / "main.ts").write_text("export const ok = true;\n", encoding="utf-8")
        (repo / "tools" / "bot" / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
        (repo / "tools" / "bot" / "test").mkdir(parents=True)
        (repo / "tools" / "bot" / "test" / "main.test.ts").write_text("export const t = 1;\n", encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-m", "mixed files")

        gate = cr.run_deterministic_gates(repo, base_ref="main", cockpit_root=self.cockpit_root)
        packet, _ = cr._build_diff_packet(repo, "main", "fix/crash-guard", _git(repo, "rev-parse", "HEAD"), gate)
        idx_code = packet.index("diff --git a/tools/bot/src/main.ts")
        idx_test = packet.index("diff --git a/tools/bot/test/main.test.ts")
        idx_doc = packet.index("diff --git a/docs/notes.md")
        self.assertLess(idx_code, idx_test)
        self.assertLess(idx_test, idx_doc)
        self.assertNotIn("diff --git a/tools/bot/package-lock.json", packet)
        self.assertIn("lockfile diff omitted", packet)
        self.assertEqual(cr._extract_packet_changed_files(packet), gate.changed_files)


if __name__ == "__main__":
    unittest.main()
