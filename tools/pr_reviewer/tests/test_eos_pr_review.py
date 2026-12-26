#!/usr/bin/env python3
"""Unit tests for ExpressiveOS MLX PR Reviewer and Org Deterministic Stability Sweep."""

from __future__ import annotations

import json
import re
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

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

    def test_private_repo_blocks_gemini_free(self) -> None:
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
        # Local MLX is allowed for private repos.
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

    def test_launchd_plist_template_has_unbuffered_and_120s_idle_unload(self) -> None:
        plist_text = (PR_REVIEWER_DIR / "org.expressiveos.pr-reviewer.plist.tmpl").read_text(encoding="utf-8")
        self.assertIn("<key>PYTHONUNBUFFERED</key>", plist_text)
        self.assertIn("<string>120</string>", plist_text)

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


if __name__ == "__main__":
    unittest.main()
