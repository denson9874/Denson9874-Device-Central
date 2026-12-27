#!/usr/bin/env python3
"""Unit tests for ExpressiveOS PR Reviewer (agy-gemini default, MLX/gemini-free fallbacks) and Org Deterministic Stability Sweep."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

TESTS_DIR = Path(__file__).resolve().parent
PR_REVIEWER_DIR = TESTS_DIR.parent
REPO_ROOT = PR_REVIEWER_DIR.parent.parent

if str(PR_REVIEWER_DIR) not in sys.path:
    sys.path.insert(0, str(PR_REVIEWER_DIR))

import eos_pr_review as epr
import org_stability_sweep as sweep


class TestConfigAndRegexes(unittest.TestCase):
    def test_all_toml_profiles_and_root_config_parse(self) -> None:
        toml_files = [
            REPO_ROOT / ".pr_agent.toml",
            PR_REVIEWER_DIR / "profiles" / "expressiveos.toml",
            PR_REVIEWER_DIR / "profiles" / "expressiveos-devices.toml",
            PR_REVIEWER_DIR / "profiles" / "expressiveos-asb.toml",
            PR_REVIEWER_DIR / "profiles" / "device-central.toml",
        ]
        for path in toml_files:
            self.assertTrue(path.is_file(), f"Missing TOML file: {path}")
            with path.open("rb") as fh:
                data = tomllib.load(fh)
            self.assertIn("config", data, f"[config] missing in {path}")
            self.assertIn("pr_reviewer", data, f"[pr_reviewer] missing in {path}")
            self.assertIn("ignore_glob", data["config"], f"ignore_glob missing in {path}")
            self.assertIn("*.so", data["config"]["ignore_glob"])
            self.assertIn("proprietary/**", data["config"]["ignore_glob"])
            self.assertTrue(data["pr_reviewer"].get("inline_key_issues"))
            self.assertTrue(data["pr_code_suggestions"].get("committable_code_suggestions"))

    def test_extra_risky_shapes_compile_and_respect_pr_agent_redos_rules(self) -> None:
        # PR-Agent rejects patterns >200 chars or quantified groups holding quantifiers/alternation.
        quantified_group_re = re.compile(r"\([^)]*[+*|][^)]*\)[+*?{]")
        for pattern in epr.EXTRA_RISKY_SHAPES:
            self.assertLessEqual(len(pattern), 200, f"Pattern too long: {pattern}")
            self.assertIsNone(
                quantified_group_re.search(pattern),
                f"Pattern risks PR-Agent ReDoS rejection: {pattern}",
            )
            re.compile(pattern)

        bad_samples = [
            "val h = Handler()",
            "new android.os.Handler()",
            "Modifier.width(IntrinsicSize.Max)",
            "private val scrim: Lazy<ScrimController>",
            "Settings.Secure.EOS_BLACK_THEME",
            "neverallow appdomain system_data_file:file write;",
            "vendor/foo/keybox.xml",
            "sed -i 's/a/b/' file.txt",
        ]
        for sample in bad_samples:
            self.assertTrue(
                any(re.search(p, sample) for p in epr.EXTRA_RISKY_SHAPES),
                f"Expected risky shape match for: {sample!r}",
            )

        clean_samples = [
            "val h = Handler(Looper.getMainLooper())",
            "Modifier.fillMaxWidth()",
            "private val shade: ShadeController",
            'Settings.Secure.getInt(cr, "eos_black_theme", 0)',
        ]
        for sample in clean_samples:
            self.assertFalse(
                any(re.search(p, sample) for p in epr.EXTRA_RISKY_SHAPES),
                f"Unexpected risky shape match for clean sample: {sample!r}",
            )


class TestRoutingAndGuards(unittest.TestCase):
    def test_parse_pr_url(self) -> None:
        pr = epr.parse_pr_url("https://github.com/ExpressiveOS-Devices/device_google_husky/pull/42/files")
        self.assertEqual(pr.owner, "ExpressiveOS-Devices")
        self.assertEqual(pr.repo, "device_google_husky")
        self.assertEqual(pr.number, 42)
        self.assertEqual(pr.url, "https://github.com/ExpressiveOS-Devices/device_google_husky/pull/42")

        with self.assertRaises(ValueError):
            epr.parse_pr_url("https://github.com/ExpressiveOS/manifest/issues/1")

    def test_profile_routing_and_exclusions(self) -> None:
        self.assertEqual(
            epr.select_profile_path("ExpressiveOS", "frameworks_base").name,
            "expressiveos.toml",
        )
        self.assertEqual(
            epr.select_profile_path("ExpressiveOS-Devices", "device_google_husky").name,
            "expressiveos-devices.toml",
        )
        self.assertEqual(
            epr.select_profile_path("ExpressiveOS-ASB", "external_libpng").name,
            "expressiveos-asb.toml",
        )
        self.assertEqual(
            epr.select_profile_path("denson9874", "Denson9874-Device-Central").name,
            "device-central.toml",
        )
        self.assertTrue(epr.is_repo_excluded("ExpressiveOS", "blobs"))
        self.assertFalse(epr.is_repo_excluded("ExpressiveOS", "frameworks_base"))

    def test_private_repo_blocks_gemini_free_but_allows_agy_gemini_and_mlx(self) -> None:
        private_pr = epr.PullRequestRef(
            owner="denson9874",
            repo="expressiveos-feedback",
            number=7,
            url="https://github.com/denson9874/expressiveos-feedback/pull/7",
            head_sha="abc123",
            is_private=True,
        )
        with self.assertRaises(ValueError):
            epr.validate_provider_for_pr("gemini-free", private_pr)
        # Headless agy-gemini (Google AI Ultra) and local MLX are both allowed for private repos.
        epr.validate_provider_for_pr("agy-gemini", private_pr)
        epr.validate_provider_for_pr("mlx", private_pr)

    def test_state_deduplication(self) -> None:
        pr = epr.PullRequestRef(
            owner="ExpressiveOS",
            repo="vendor_expressiveos",
            number=10,
            url="https://github.com/ExpressiveOS/vendor_expressiveos/pull/10",
            head_sha="1111aaaa",
        )
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            state = epr.load_state(state_path)
            self.assertTrue(epr.should_review_pr(pr, state))
            state[pr.state_key] = {"head_sha": "1111aaaa", "reviewed_at": "2026-12-25T15:00:00Z"}
            epr.save_state(state_path, state)
            reloaded = epr.load_state(state_path)
            self.assertFalse(epr.should_review_pr(pr, reloaded))
            self.assertTrue(epr.should_review_pr(pr, reloaded, force=True))
            updated = epr.PullRequestRef(**{**pr.__dict__, "head_sha": "2222bbbb"})
            self.assertTrue(epr.should_review_pr(updated, reloaded))

    def test_build_env_mlx(self) -> None:
        env = epr.build_pr_agent_env(
            base_env={},
            provider="mlx",
            mlx_model="mlx-community/Qwen2.5-Coder-7B-Instruct-4bit",
            mlx_base_url="http://127.0.0.1:8080/v1",
            github_token="ghp_test",
            artifact_path=Path("/tmp/static-findings.txt"),
        )
        self.assertEqual(env["CONFIG__MODEL"], "openai/mlx-community/Qwen2.5-Coder-7B-Instruct-4bit")
        self.assertEqual(env["OPENAI__API_BASE"], "http://127.0.0.1:8080/v1")
        self.assertEqual(env["CONFIG__GLOBAL_SETTINGS_REPO"], ".github")
        self.assertEqual(env["PR_REVIEWER__INLINE_KEY_ISSUES"], "true")
        self.assertEqual(env["PR_CODE_SUGGESTIONS__COMMITTABLE_CODE_SUGGESTIONS"], "true")
        self.assertEqual(env["PR_REVIEWER__REQUIRE_ARTIFACT_FINDINGS"], "true")
        self.assertEqual(json.loads(env["PR_REVIEWER__EXTRA_RISKY_SHAPES"]), list(epr.EXTRA_RISKY_SHAPES))


class TestStaticPreScanAndSweep(unittest.TestCase):
    def test_static_prescan_catches_boot_safety_xml_secret_and_scene_container(self) -> None:
        files = {
            "packages/SystemUI/src/Foo.kt": (
                "class Foo(private val scrim: Lazy<ScrimController>) {\n"
                "    fun bad() { val h = Handler() }\n"
                "}\n"
            ),
            "packages/SettingsLib/src/Bar.java": (
                "class Bar { String k = Settings.Secure.EOS_BLACK_THEME; }\n"
            ),
            "overlay/res/values/config.xml": "<resources><bool name='a'>true</resources>\n",
            "secrets/keybox.xml": "<AndroidAttestation></AndroidAttestation>\n",
        }
        findings = epr.scan_files_static(files)
        rules = {f.rule for f in findings}
        self.assertIn("BARE_HANDLER_NO_LOOPER", rules)
        self.assertIn("SCENE_CONTAINER_LEGACY_LAZY", rules)
        self.assertIn("SYSTEM_CURRENT_HIDE_API", rules)
        self.assertIn("MALFORMED_XML", rules)
        self.assertIn("SECRET_FILE_COMMITTED", rules)

    def test_manifest_parsing_skips_binary_stores_and_filters_asb(self) -> None:
        sample_xml = """<?xml version='1.0' encoding='utf-8'?>
        <manifest>
          <remote name="aosp" fetch="https://android.googlesource.com" />
          <remote name="expressiveos" fetch="https://github.com/ExpressiveOS" revision="expressiveos-2.0" />
          <remote name="expressiveos-devices" fetch="https://github.com/ExpressiveOS-Devices" revision="expressiveos-2.0" />
          <remote name="expressiveos-asb" fetch="https://github.com/ExpressiveOS-ASB" revision="expressiveos-2.0" />
          <project path="frameworks/base" name="frameworks_base" remote="expressiveos" upstream="expressiveos-2.0" />
          <project path="vendor/gms" name="vendor_gms" remote="expressiveos" upstream="expressiveos-2.0" />
          <project path="vendor/google/husky" name="vendor_google_husky" remote="expressiveos-devices" upstream="expressiveos-2.0" />
          <project path="device/google/husky" name="device_google_husky" remote="expressiveos-devices" upstream="expressiveos-2.0" />
          <project path="external/libpng" name="external_libpng" remote="expressiveos-asb" upstream="expressiveos-2.0" />
          <project path="art" name="platform/art" remote="aosp" />
        </manifest>
        """
        repos_no_asb = sweep.parse_manifest_xml(sample_xml, include_asb=False)
        self.assertEqual(
            [r.slug for r in repos_no_asb],
            ["ExpressiveOS/frameworks_base", "ExpressiveOS-Devices/device_google_husky"],
        )
        repos_with_asb = sweep.parse_manifest_xml(sample_xml, include_asb=True)
        self.assertEqual(
            [r.slug for r in repos_with_asb],
            [
                "ExpressiveOS/frameworks_base",
                "ExpressiveOS-Devices/device_google_husky",
                "ExpressiveOS-ASB/external_libpng",
            ],
        )

    def test_sweep_scan_checkout_and_markdown_render(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "Bad.kt").write_text("class Bad { val h = Handler() }\n", encoding="utf-8")
            (root / "broken.xml").write_text("<manifest><broken></manifest>\n", encoding="utf-8")
            findings = sweep.scan_checkout("ExpressiveOS/test_repo", root)
            rules = {f.rule for f in findings}
            self.assertIn("BARE_HANDLER_NO_LOOPER", rules)
            self.assertIn("MALFORMED_XML", rules)
            md = sweep.render_markdown_report(
                scanned_repos=["ExpressiveOS/test_repo"],
                skipped_or_failed=[],
                findings=findings,
            )
            self.assertIn("ExpressiveOS/test_repo", md)
            self.assertIn("BARE_HANDLER_NO_LOOPER", md)

    def test_timeout_sha_recorded_prevents_retry_loop_until_new_commit(self) -> None:
        pr = epr.PullRequestRef(
            owner="denson9874",
            repo="Denson9874-Device-Central",
            number=212,
            url="https://github.com/denson9874/Denson9874-Device-Central/pull/212",
            head_sha="aaaa1111",
        )
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            state = epr.load_state(state_path)
            epr.record_pr_state(state_path, state, pr, status="timeout")
            reloaded = epr.load_state(state_path)
            self.assertEqual(reloaded[pr.state_key]["status"], "timeout")
            self.assertFalse(epr.should_review_pr(pr, reloaded))
            self.assertTrue(epr.should_review_pr(pr, reloaded, force=True))
            next_pr = epr.PullRequestRef(**{**pr.__dict__, "head_sha": "bbbb2222"})
            self.assertTrue(epr.should_review_pr(next_pr, reloaded))

    def test_launchd_plist_template_uses_provider_model_interval_and_unbuffered(self) -> None:
        plist_text = (PR_REVIEWER_DIR / "org.expressiveos.pr-reviewer.plist.tmpl").read_text(encoding="utf-8")
        self.assertIn("<key>PYTHONUNBUFFERED</key>", plist_text)
        self.assertIn("<string>--provider</string>", plist_text)
        self.assertIn("<string>__PROVIDER__</string>", plist_text)
        self.assertIn("<string>--model</string>", plist_text)
        self.assertIn("<string>__MODEL__</string>", plist_text)
        self.assertIn("<string>--interval</string>", plist_text)
        self.assertIn("<string>180</string>", plist_text)
        self.assertNotIn("--idle-unload", plist_text)

        install_script = (PR_REVIEWER_DIR / "install-launchd.sh").read_text(encoding="utf-8")
        self.assertIn('PROVIDER="agy-gemini"', install_script)
        self.assertIn('MODEL="gemini-4-carbon-low"', install_script)
        self.assertIn('INTERVAL="180"', install_script)

    def test_sweep_filters_aosp_public_testkeys_and_benchmarks_but_keeps_real_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, content in [
                ("target/product/security/testkey.pk8", "public-dev-key"),
                ("target/product/security/platform.pk8", "public-dev-key"),
                ("build/apex/com.android.art.pk8", "public-apex-key"),
                ("tools/releasetools/testdata/testkey.pk8", "fixture"),
                ("benchmarks/test_suites/test_small.xml", "<a/><b/>"),
                ("core/build_properties_template.xml", "<a/><b/>"),
                ("tools/ahat/src/test-dump/DumpedStuff.java", "class X { Object h = new Handler(); }"),
                ("vendor/expressiveos/keybox.xml", "<real/>"),
                ("vendor/expressiveos/release.pk8", "real-private-key"),
                ("overlay/broken_overlay.xml", "<resources><broken></resources>"),
            ]:
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content, encoding="utf-8")
            findings = sweep.scan_checkout("ExpressiveOS/build", root)
            flagged_paths = {f.path for f in findings}
            self.assertEqual(
                flagged_paths,
                {
                    "vendor/expressiveos/keybox.xml",
                    "vendor/expressiveos/release.pk8",
                    "overlay/broken_overlay.xml",
                },
            )


class TestAgyGeminiProvider(unittest.TestCase):
    def test_default_provider_and_model_resolution(self) -> None:
        args = epr.build_arg_parser().parse_args([])
        self.assertEqual(args.provider, "agy-gemini")
        self.assertEqual(epr.resolve_agy_model(args.agy_model, args.model), "gemini-4-carbon-low")
        # Deep-audit override via --agy-model or --model still supported
        self.assertEqual(epr.resolve_agy_model("gemini-4-carbon-high", "other"), "gemini-4-carbon-high")
        self.assertEqual(epr.resolve_agy_model(None, "gemini-4-carbon-high"), "gemini-4-carbon-high")
        # Opt-in MLX & gemini-free defaults remain intact
        self.assertEqual(epr.resolve_mlx_model(None), "mlx-community/Qwen2.5-Coder-7B-Instruct-4bit")
        self.assertEqual(epr.resolve_mlx_model("14b"), "mlx-community/Qwen2.5-Coder-14B-Instruct-4bit")
        self.assertEqual(epr.resolve_gemini_free_model(None), epr.DEFAULT_GEMINI_FREE_MODEL)

    def test_diff_chunking_enforces_38kb_and_680_line_limits(self) -> None:
        # Build a large multi-file diff exceeding both 38 KB and 680 lines
        file_a = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,1 +1,800 @@\n" + (
            "+x = 'abcdef0123456789' * 4\n" * 800
        )
        file_b = "diff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1,1 +1,400 @@\n" + (
            ("+" + ("z" * 180) + "\n") * 400
        )
        chunks = epr.split_diff_into_chunks(file_a + file_b)
        self.assertGreaterEqual(len(chunks), 4)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), epr.AGY_DIFF_CHUNK_MAX_BYTES)
            self.assertLessEqual(len(chunk.splitlines()), epr.AGY_DIFF_CHUNK_MAX_LINES)
            self.assertTrue(chunk.strip())

        # Empty diff yields no chunks
        self.assertEqual(epr.split_diff_into_chunks("   \n\n"), [])

    def test_build_agy_command_follows_rule_9_flags(self) -> None:
        with tempfile.TemporaryDirectory(prefix="eos-test-bundle-") as td:
            bundle = Path(td)
            cmd = epr.build_agy_command(
                agy_bin=Path("/Users/densond/.local/bin/agy"),
                model="gemini-4-carbon-high",
                prompt="Review the bundle files.",
                bundle_dir=bundle,
                print_timeout=240,
            )
        self.assertEqual(cmd[0], "/Users/densond/.local/bin/agy")
        self.assertNotIn("--mode", cmd)
        self.assertNotIn("plan", cmd)
        self.assertIn("--model", cmd)
        self.assertEqual(cmd[cmd.index("--model") + 1], "gemini-4-carbon-high")
        self.assertIn("--sandbox", cmd)
        self.assertIn("--dangerously-skip-permissions", cmd)
        self.assertIn("--disable-slash-commands", cmd)
        self.assertIn("--add-dir", cmd)
        self.assertEqual(cmd[cmd.index("--add-dir") + 1], str(bundle))
        self.assertIn("--output-format", cmd)
        self.assertEqual(cmd[cmd.index("--output-format") + 1], "stream-json")
        self.assertIn("--print-timeout", cmd)
        self.assertEqual(cmd[cmd.index("--print-timeout") + 1], "240s")
        self.assertTrue(cmd[-1].startswith("-p="))

        with self.assertRaises(ValueError):
            epr.build_agy_command(
                agy_bin=Path("/Users/densond/.local/bin/agy"),
                model="gemini-4-carbon-high",
                prompt="x" * (epr.AGY_PROMPT_MAX_BYTES + 100),
            )

    def test_parse_agy_stream_json_success_and_errors(self) -> None:
        # Nested result schema (real agy CLI output)
        ndjson_nested = "\n".join(
            [
                json.dumps({"event": "init", "init": {"model": "gemini-4-carbon-high"}}),
                json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response", "text_delta": "Hi"}}),
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "SUCCESS",
                            "response": "## Summary\n- Clean diff.\n",
                        },
                    }
                ),
            ]
        )
        self.assertEqual(epr.parse_agy_stream_json(ndjson_nested), "## Summary\n- Clean diff.")

        # Flat result schema fallback
        ndjson_flat = json.dumps({"event": "result", "status": "SUCCESS", "response": "GEMINI_OK\n"})
        self.assertEqual(epr.parse_agy_stream_json(ndjson_flat), "GEMINI_OK")

        # Non-SUCCESS status raises
        ndjson_fail = json.dumps({"event": "result", "result": {"status": "ERROR", "error": "quota exceeded"}})
        with self.assertRaises(RuntimeError):
            epr.parse_agy_stream_json(ndjson_fail)

        # Missing result event raises
        with self.assertRaises(RuntimeError):
            epr.parse_agy_stream_json(json.dumps({"event": "init"}) + "\n")

        # Sanitizer strips any accidental mermaid blocks and /tmp file:// links
        dirty_md = (
            "## Summary\nSee [summary.md](file:///tmp/eos-pr-bundle-123/summary.md)\n"
            "```mermaid\ngraph TD;\nA-->B\n```\n## Verdict\nAPPROVE\n"
        )
        clean_md = epr.sanitize_review_markdown(dirty_md)
        self.assertNotIn("mermaid", clean_md.lower())
        self.assertNotIn("file:///tmp", clean_md)
        self.assertIn("`summary.md`", clean_md)
        self.assertIn("## Verdict", clean_md)

    def test_agy_doctor_runs_in_isolated_tmp_cwd_with_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_agy = Path(td) / "agy"
            fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")
            captured: dict[str, object] = {}

            def fake_run_cmd(cmd, *, timeout, env=None, cwd=None, input_text=None, check=False):
                captured["cmd"] = list(cmd)
                captured["timeout"] = timeout
                captured["cwd"] = cwd
                stdout = json.dumps(
                    {"event": "result", "result": {"status": "SUCCESS", "response": "GEMINI_OK\n"}}
                )
                return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

            with mock.patch.object(epr, "run_cmd", side_effect=fake_run_cmd):
                rc, diag = epr.run_agy_doctor(agy_bin=fake_agy, model="gemini-4-carbon-high", print_timeout=45)

            self.assertEqual(rc, 0)
            self.assertIn("GEMINI_OK", diag)
            self.assertEqual(captured["timeout"], 75)
            cwd_path = Path(str(captured["cwd"]))
            self.assertTrue(cwd_path.name.startswith("eos-agy-cwd-"))
            self.assertIn("/tmp", str(cwd_path))
            cmd_list = captured["cmd"]
            self.assertIn("--output-format", cmd_list)
            self.assertIn("stream-json", cmd_list)
            self.assertTrue(any(str(a).startswith("-p=") and "GEMINI_OK" in str(a) for a in cmd_list))

    def test_agy_dry_run_and_persistent_comment_upsert(self) -> None:
        pr = epr.PullRequestRef(
            owner="denson9874",
            repo="Denson9874-Device-Central",
            number=216,
            url="https://github.com/denson9874/Denson9874-Device-Central/pull/216",
            head_sha="abcdef1234567890",
            is_draft=True,
            is_private=True,
            title="Test PR",
        )
        sample_diff = (
            "diff --git a/foo.py b/foo.py\n"
            "--- a/foo.py\n"
            "+++ b/foo.py\n"
            "@@ -1,1 +1,2 @@\n"
            " x = 1\n"
            "+y = 2\n"
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_agy = root / "agy"
            fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")
            out_dir = root / "dry-run"
            seen_bundle_files: list[str] = []
            seen_cwd: list[str] = []

            def fake_run_cmd(cmd, *, timeout, env=None, cwd=None, input_text=None, check=False):
                if str(cmd[0]) == str(fake_agy):
                    seen_cwd.append(str(cwd))
                    add_dir = Path(cmd[cmd.index("--add-dir") + 1])
                    seen_bundle_files.extend(sorted(p.name for p in add_dir.iterdir()))
                    stdout = json.dumps(
                        {
                            "event": "result",
                            "result": {
                                "status": "SUCCESS",
                                "response": "## Summary\n- Safe change.\n\n## Verdict\n`APPROVE` — clean.\n",
                            },
                        }
                    )
                    return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
                raise AssertionError(f"Unexpected subprocess call in dry-run: {cmd}")

            with (
                mock.patch.object(epr, "fetch_pr_view_metadata", return_value={"title": "Test PR", "files": []}),
                mock.patch.object(epr, "fetch_pr_unified_diff", return_value=sample_diff),
                mock.patch.object(epr, "fetch_pr_changed_text_files", return_value={}),
                mock.patch.object(epr, "run_cmd", side_effect=fake_run_cmd),
            ):
                rc = epr.review_single_pr(
                    pr,
                    provider="agy-gemini",
                    mlx_model="7b",
                    mlx_manager=None,
                    github_token="",
                    commands=["review"],
                    dry_run=True,
                    static_scan=True,
                    explicit_profile=None,
                    output_dir=out_dir,
                    venv_dir=root / "unused-venv",
                    agy_model="gemini-4-carbon-high",
                    agy_bin=fake_agy,
                    print_timeout=180,
                )

            self.assertEqual(rc, 0)
            self.assertIn("summary.md", seen_bundle_files)
            self.assertIn("profile-instructions.txt", seen_bundle_files)
            self.assertIn("static-findings.txt", seen_bundle_files)
            self.assertIn("diff_part_01.patch", seen_bundle_files)
            self.assertTrue(any("eos-agy-cwd-" in c for c in seen_cwd))
            dry_file = out_dir / "denson9874__Denson9874-Device-Central__216.md"
            self.assertTrue(dry_file.is_file())
            content = dry_file.read_text(encoding="utf-8")
            self.assertIn(epr.AGY_REVIEW_COMMENT_MARKER, content)
            self.assertIn("gemini-4-carbon-high", content)
            self.assertIn("## Verdict", content)

        # Upsert test: first call creates via `gh pr comment`, second updates in place via PATCH
        calls: list[list[str]] = []

        def fake_gh_create(cmd, *, timeout, env=None, cwd=None, input_text=None, check=False):
            calls.append(list(cmd))
            if cmd[:2] == ["gh", "api"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="[[]]", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout="https://github.com/comment/1", stderr="")

        with mock.patch.object(epr, "run_cmd", side_effect=fake_gh_create):
            action, cid = epr.upsert_pr_review_comment(pr, f"{epr.AGY_REVIEW_COMMENT_MARKER}\nhello")
        self.assertEqual(action, "created")
        self.assertIsNone(cid)
        self.assertTrue(any(c[:3] == ["gh", "pr", "comment"] for c in calls))

        patch_calls: list[tuple[list[str], str | None]] = []

        def fake_gh_update(cmd, *, timeout, env=None, cwd=None, input_text=None, check=False):
            patch_calls.append((list(cmd), input_text))
            if "-X" not in cmd:
                existing = [[{"id": 9991, "body": f"{epr.AGY_REVIEW_COMMENT_MARKER}\nold review"}]]
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(existing), stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout='{"id": 9991}', stderr="")

        with mock.patch.object(epr, "run_cmd", side_effect=fake_gh_update):
            action2, cid2 = epr.upsert_pr_review_comment(pr, f"{epr.AGY_REVIEW_COMMENT_MARKER}\nnew review")
        self.assertEqual(action2, "updated")
        self.assertEqual(cid2, 9991)
        self.assertTrue(any("issues/comments/9991" in " ".join(c) for c, _ in patch_calls))

    def test_agy_diff_file_mode_writes_markdown_without_github_calls(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_agy = root / "agy"
            fake_agy.write_text("#!/bin/sh\n", encoding="utf-8")
            patch_path = root / "local.patch"
            patch_path.write_text("diff --git a/a.py b/a.py\n+print(1)\n", encoding="utf-8")
            out_path = root / "out.md"

            def fake_run_cmd(cmd, *, timeout, env=None, cwd=None, input_text=None, check=False):
                self.assertEqual(str(cmd[0]), str(fake_agy))
                stdout = json.dumps(
                    {"event": "result", "result": {"status": "SUCCESS", "response": "## Summary\n- Local diff OK.\n"}}
                )
                return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")

            with mock.patch.object(epr, "run_cmd", side_effect=fake_run_cmd):
                rc = epr.main(
                    [
                        "--diff-file",
                        str(patch_path),
                        "--output",
                        str(out_path),
                        "--agy-bin",
                        str(fake_agy),
                        "--profile",
                        "device-central",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(out_path.is_file())
            self.assertIn("Local diff OK.", out_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
