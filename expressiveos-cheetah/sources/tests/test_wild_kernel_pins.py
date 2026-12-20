#!/usr/bin/env python3
"""Unit tests for WildKernels BakaSU KMI pins and release-notes parity.

Enforces exact parity between expressiveos-cheetah/ksu/ksu.conf and
expressiveos-cheetah/pins/wild-kernel.conf, plus CP4A module-ABI alignment:
  - android14-6.1 (cheetah/husky): 6.1.162-android14-2026-03-BakaSU-AnyKernel3.zip
  - android16-6.12 (Pixel 11s):    6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip
"""

import re
import unittest
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
KIT_DIR = TESTS_DIR.parent.parent
KSU_CONF = KIT_DIR / "ksu" / "ksu.conf"
KSU_README = KIT_DIR / "ksu" / "README.md"
FETCH_KSU_SH = KIT_DIR / "ksu" / "fetch-ksu.sh"
PIN_CONF = KIT_DIR / "pins" / "wild-kernel.conf"
REL_NOTES_2X = (
    KIT_DIR / "release-notes" / "2.0.md",
    KIT_DIR / "release-notes" / "2.0.1.md",
)

SHARED_KEYS = (
    "version",
    "release_url",
    "src_url",
    "bakasu_version_code",
    "zip_android14-6.1",
    "zip_android14-6.1_sha256",
    "uname_android14-6.1",
    "zip_android16-6.12",
    "zip_android16-6.12_sha256",
    "uname_android16-6.12",
)


def parse_kv(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise AssertionError(f"malformed non-comment line in {path}: {raw!r}")
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


class TestWildKernelPins(unittest.TestCase):
    def test_ksu_conf_and_wild_kernel_conf_stay_in_exact_sync(self) -> None:
        ksu = parse_kv(KSU_CONF)
        pin = parse_kv(PIN_CONF)
        for key in SHARED_KEYS:
            self.assertIn(key, ksu, f"missing {key} in {KSU_CONF}")
            self.assertIn(key, pin, f"missing {key} in {PIN_CONF}")
            self.assertEqual(
                ksu[key],
                pin[key],
                f"{key} mismatch between ksu.conf ({ksu[key]!r}) and wild-kernel.conf ({pin[key]!r})",
            )

    def test_cp4a_module_abi_matched_kmi_pins(self) -> None:
        ksu = parse_kv(KSU_CONF)
        self.assertEqual(ksu["version"], "r24")
        self.assertEqual(ksu["bakasu_version_code"], "35345")
        self.assertIn(
            ksu["release_url"],
            {
                "https://github.com/WildKernels/GKI_KernelSU_SUSFS/releases/download/r24",
                "https://github.com/ExpressiveOS/GKI_KernelSU_SUSFS/releases/download/r24",
            },
        )

        # Tensor G2/G3 (cheetah/husky): 6.1.162 matches stock CP4A aoc_alsa_dev_util.ko jiffies ABI
        self.assertEqual(
            ksu["zip_android14-6.1"],
            "6.1.162-android14-2026-03-BakaSU-AnyKernel3.zip",
        )
        self.assertEqual(
            ksu["zip_android14-6.1_sha256"],
            "aa3137d54c7f63dc9646b94daa34e9ce9660734eb532392190eaeb9544d92960",
        )
        self.assertEqual(ksu["uname_android14-6.1"], "6.1.162-android14-Wild")

        # Tensor G6 (kodiak/grizzly/cubs/yogi): 6.12.81 matches stock CP4A google_pcie_v2.ko & bcmdhd4390.ko
        self.assertEqual(
            ksu["zip_android16-6.12"],
            "6.12.81-android16-2026-06-BakaSU-AnyKernel3.zip",
        )
        self.assertEqual(
            ksu["zip_android16-6.12_sha256"],
            "0048c3c8d7fe1f58f8ebf15747143b9cf50ca011ef124248f8b78f237beac2ed",
        )
        self.assertEqual(ksu["uname_android16-6.12"], "6.12.81-android16-Wild")

        for k in ("zip_android14-6.1_sha256", "zip_android16-6.12_sha256"):
            self.assertRegex(ksu[k], r"^[0-9a-f]{64}$")

    def test_release_notes_match_pinned_kernel_versions(self) -> None:
        for notes_path in REL_NOTES_2X:
            notes = notes_path.read_text(encoding="utf-8")
            self.assertNotIn(
                "6.12.92",
                notes,
                f"{notes_path.name} still advertises 6.12.92 instead of CP4A-matched 6.12.81",
            )
            self.assertIn(
                "https://github.com/Baka-SU/BakaSU/releases/tag/v1.0.0",
                notes,
                f"{notes_path.name} must link to BakaSU v1.0.0 release matching r24 UAPI",
            )
            for p11 in ("kodiak", "grizzly", "cubs", "yogi"):
                self.assertRegex(
                    notes,
                    rf"(?m)^@{p11}\s+.*6\.12\.81",
                    f"{notes_path.name} missing @{p11} 6.12.81 bullet",
                )

    def test_ksu_readme_and_fetch_script_match_6_12_81_and_curl_timeouts(self) -> None:
        readme = KSU_README.read_text(encoding="utf-8")
        self.assertRegex(
            readme,
            r"The Pixel 11s \(`android16-6\.12`\): `6\.12\.81-android16-2026-06`",
            "ksu/README.md must list 6.12.81-android16-2026-06 as the active Pixel 11 pin",
        )
        fetch_sh = FETCH_KSU_SH.read_text(encoding="utf-8")
        self.assertIn("--connect-timeout", fetch_sh)
        self.assertIn("--max-time", fetch_sh)


if __name__ == "__main__":
    unittest.main()
