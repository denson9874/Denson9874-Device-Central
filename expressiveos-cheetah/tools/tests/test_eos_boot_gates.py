#!/usr/bin/env python3
"""Regression tests for eos-emu-boot-gate.sh and eos-flash-monitor.sh using fake adb/emulator harnesses."""
import hashlib
import os
import stat
import subprocess
import tempfile
import unittest

TOOLS_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
EMU_GATE = os.path.join(TOOLS_DIR, 'eos-emu-boot-gate.sh')
FLASH_MON = os.path.join(TOOLS_DIR, 'eos-flash-monitor.sh')


def write_exec(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def make_dummy_sysimg(d):
    os.makedirs(d, exist_ok=True)
    for fn in ('system.img', 'vendor.img', 'ramdisk.img', 'kernel-ranchu'):
        with open(os.path.join(d, fn), 'wb') as f:
            f.write(b'dummy')


class TestBootGateTools(unittest.TestCase):
    def _make_fake_emu_and_adb(self, td, scenario):
        fake_emu = os.path.join(td, 'fake-emu')
        state_file = os.path.join(td, 'emu_state.txt')
        write_exec(fake_emu, f'''#!/usr/bin/env python3
import pathlib, time
pathlib.Path({state_file!r}).write_text("running")
time.sleep(30)
''')

        fake_adb = os.path.join(td, 'fake-adb')
        write_exec(fake_adb, f'''#!/usr/bin/env python3
import os, pathlib, sys, time
args = sys.argv[1:]
if len(args) >= 2 and args[0] == "-s":
    args = args[2:]
scenario = os.environ["FAKE_SCENARIO"]
state_file = pathlib.Path({state_file!r})
count_file = pathlib.Path({os.path.join(td, "bootid_count")!r})

if args == ["get-state"]:
    if scenario == "stale_port":
        print("device")
        sys.exit(0)
    if state_file.exists():
        print("device")
        sys.exit(0)
    sys.exit(1)

if args == ["emu", "kill"]:
    sys.exit(0)

if args[:1] == ["logcat"]:
    if "-d" in args:
        if scenario == "crash_buf_native":
            print("12-03 07:00:01.000 100 100 F DEBUG : pid: 500 >>> system_server <<<")
        sys.exit(0)
    # Streaming logcat -b all
    if scenario != "ss_starts_zero":
        print("12-03 07:00:00.100 673 673 I SystemServer: Entered the Android system server!", flush=True)
    if scenario == "boot2_system_server_fatal":
        print("12-03 07:00:02.000 673 673 E AndroidRuntime: *** FATAL EXCEPTION IN SYSTEM PROCESS: main", flush=True)
    elif scenario == "userdebug_rescue_party":
        print("12-03 07:00:02.000 673 713 I RescueParty: Checking available remediations for health check failure. failedPackage: com.android.systemui failureReason: 3 available impact: 0", flush=True)
    elif scenario == "launcher_crash":
        print("12-03 07:00:02.000 900 900 E AndroidRuntime: Process: dev.launcher.expressive.l3, PID: 900", flush=True)
    time.sleep(30)
    sys.exit(0)

if args[:1] == ["shell"]:
    cmd = " ".join(args[1:])
    if "boot_id" in cmd:
        n = int(count_file.read_text()) if count_file.exists() else 0
        n += 1
        count_file.write_text(str(n))
        if scenario == "mid_boot_reboot" and n >= 2:
            print("boot-id-2")
        else:
            print("boot-id-1")
    elif "sys.boot_completed" in cmd:
        print("1")
    elif "ps -A" in cmd:
        print("  673 system_server")
        print(" 1200 com.android.systemui")
        if scenario != "missing_launcher":
            print(" 1500 dev.launcher.expressive.l3")
    sys.exit(0)
sys.exit(0)
''')
        return fake_emu, fake_adb

    def _run_emu_gate(self, td, scenario, extra_env=None):
        sysimg = os.path.join(td, 'sysimg')
        make_dummy_sysimg(sysimg)
        fake_emu, fake_adb = self._make_fake_emu_and_adb(td, scenario)
        env = {
            **os.environ,
            'FAKE_SCENARIO': scenario,
            'EOS_EMULATOR_BIN': fake_emu,
            'EOS_ADB_BIN': fake_adb,
            'EOS_EMU_PORT': '5598',
            'EOS_EMU_TIMEOUT': '15',
            'EOS_EMU_SETTLE_SEC': '0',
            'EOS_EMU_POLL_SEC': '0.1',
        }
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            ['/bin/bash', EMU_GATE, sysimg, os.path.join(td, 'logs_' + scenario)],
            capture_output=True, text=True, timeout=20, env=env,
        )

    def test_emu_boot_gate_missing_dir_and_images_always_emit_status(self):
        with tempfile.TemporaryDirectory() as td:
            r = subprocess.run(
                ['/bin/bash', EMU_GATE, os.path.join(td, 'does-not-exist')],
                capture_output=True, text=True, timeout=15,
            )
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('EMU_BOOT_GATE=FAIL', r.stdout)

    def test_emu_boot_gate_scenarios(self):
        # Clean boot passes with launcher required by default
        with tempfile.TemporaryDirectory() as td:
            r = self._run_emu_gate(td, 'clean')
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('EMU_BOOT_GATE=OK', r.stdout)

        # Every Boot #2 / SystemUI / RescueParty / Launcher / reboot / stale-port hazard MUST FAIL with the exact reason
        expected_reasons = (
            ('boot2_system_server_fatal', 'FATAL/native/am_crash'),
            ('userdebug_rescue_party', 'RescueParty'),
            ('launcher_crash', 'FATAL/native/am_crash'),
            ('crash_buf_native', 'FATAL/native/am_crash'),
            ('ss_starts_zero', 'expected exactly 1 system_server start'),
            ('mid_boot_reboot', 'rebooted'),
            ('missing_launcher', 'neither dev.launcher.expressive.l3 nor com.google.android.apps.nexuslauncher is running after boot_completed'),
            ('stale_port', 'refusing to adopt stale instance'),
        )
        for bad, reason in expected_reasons:
            with self.subTest(scenario=bad), tempfile.TemporaryDirectory() as td:
                r = self._run_emu_gate(td, bad)
                self.assertNotEqual(r.returncode, 0, f'{bad} should fail:\n{r.stdout}\n{r.stderr}')
                self.assertIn('EMU_BOOT_GATE=FAIL', r.stdout)
                self.assertIn(reason, r.stderr, f'{bad} failed for unexpected reason:\n{r.stderr}')

    def test_flash_monitor_verify_push_and_watch_boot(self):
        with tempfile.TemporaryDirectory() as td:
            ota = os.path.join(td, 'ExpressiveOS-test.zip')
            payload = b'fake-ota-zip-content'
            with open(ota, 'wb') as f:
                f.write(payload)
            sha = hashlib.sha256(payload).hexdigest()
            calls_log = os.path.join(td, 'adb_calls.log')

            fake_adb = os.path.join(td, 'fake-adb')
            write_exec(fake_adb, f'''#!/usr/bin/env python3
import os, pathlib, sys, time
args = sys.argv[1:]
if len(args) >= 2 and args[0] == "-s":
    args = args[2:]
with open({calls_log!r}, "a", encoding="utf-8") as cf:
    cf.write(" ".join(args) + "\\n")
mode = os.environ.get("FM_SCENARIO", "clean")
step_f = pathlib.Path(os.environ.get("FM_STEP_FILE", {os.path.join(td, "fm_step")!r}))

if args[:1] == ["push"]:
    sys.exit(0)
if args == ["get-state"]:
    print("device")
    sys.exit(0)
if args[:1] == ["logcat"]:
    if "-d" in args:
        sys.exit(0)
    if "-b" in args and "all" in args and mode == "live_boot2_crash":
        print("12-03 07:00:02.000 673 673 E AndroidRuntime: *** FATAL EXCEPTION IN SYSTEM PROCESS: main", flush=True)
    time.sleep(30)
    sys.exit(0)
if args[:1] == ["shell"]:
    cmd = " ".join(args[1:])
    if "sha256sum" in cmd:
        print("{sha}  /sdcard/Download/ExpressiveOS-test.zip")
    elif "boot_id" in cmd:
        n = int(step_f.read_text()) if step_f.exists() else 0
        n += 1
        step_f.write_text(str(n))
        # First call returns pre-reboot id, second+ returns new boot id
        print("pre-boot-id" if n == 1 else "new-boot-id")
    elif "ro.boot.slot_suffix" in cmd:
        print("_a" if mode == "rollback" else "_b")
    elif "sys.boot_completed" in cmd:
        print("1")
    sys.exit(0)
sys.exit(0)
''')

            base_env = {**os.environ, 'EOS_ADB_BIN': fake_adb, 'EOS_FLASH_POLL_SEC': '0.1', 'EOS_FLASH_SETTLE_SEC': '0'}

            # 1. verify-push default preserves existing zips (no rm -f)
            r = subprocess.run(['/bin/bash', FLASH_MON, 'verify-push', 'SER1', ota], capture_output=True, text=True, timeout=15, env=base_env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('FLASH_MONITOR=OK', r.stdout)
            with open(calls_log, encoding='utf-8') as f:
                self.assertNotIn('rm -f', f.read())

            # 2. verify-push --prune-old removes old zips
            r = subprocess.run(['/bin/bash', FLASH_MON, 'verify-push', '--prune-old', 'SER1', ota], capture_output=True, text=True, timeout=15, env=base_env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(calls_log, encoding='utf-8') as f:
                self.assertIn('rm -f', f.read())

            # 3. watch-boot rejects invalid slot
            r = subprocess.run(['/bin/bash', FLASH_MON, 'watch-boot', 'SER1', 'c', '10', os.path.join(td, 'l_bad')], capture_output=True, text=True, timeout=15, env=base_env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('FLASH_MONITOR=FAIL', r.stdout)
            self.assertIn('expected-slot must be', r.stderr)

            # 4. watch-boot accepts normalized slot 'b' -> '_b' and waits for new boot_id
            env_clean = {**base_env, 'FM_SCENARIO': 'clean', 'FM_STEP_FILE': os.path.join(td, 's1')}
            r = subprocess.run(['/bin/bash', FLASH_MON, 'watch-boot', 'SER1', 'b', '15', os.path.join(td, 'l_ok')], capture_output=True, text=True, timeout=20, env=env_clean)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('FLASH_MONITOR=OK', r.stdout)

            # 5. watch-boot catches Boot #2 fatal crash in LIVE logcat even with empty final crash buffer
            env_crash = {**base_env, 'FM_SCENARIO': 'live_boot2_crash', 'FM_STEP_FILE': os.path.join(td, 's2')}
            r = subprocess.run(['/bin/bash', FLASH_MON, 'watch-boot', 'SER1', '_b', '15', os.path.join(td, 'l_cr')], capture_output=True, text=True, timeout=20, env=env_crash)
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('FLASH_MONITOR=FAIL', r.stdout)
            self.assertIn('FATAL/native/am_crash', r.stderr)

            # 6. watch-boot detects slot rollback
            env_rb = {**base_env, 'FM_SCENARIO': 'rollback', 'FM_STEP_FILE': os.path.join(td, 's3')}
            r = subprocess.run(['/bin/bash', FLASH_MON, 'watch-boot', 'SER1', '_b', '15', os.path.join(td, 'l_rb')], capture_output=True, text=True, timeout=20, env=env_rb)
            self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn('FLASH_MONITOR=FAIL', r.stdout)
            self.assertIn('slot rollback detected', r.stderr)


if __name__ == '__main__':
    unittest.main()
