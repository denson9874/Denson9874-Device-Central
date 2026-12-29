#!/usr/bin/env python3
"""Unit tests for expressiveos-cheetah/tools/eos-image-audit.py."""
import gzip
import importlib.util
import os
import stat
import struct
import tempfile
import unittest
import zipfile

TOOL_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), '..', 'eos-image-audit.py')
)
SPEC = importlib.util.spec_from_file_location('eos_image_audit', TOOL_PATH)
MOD = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MOD)


def make_minimal_elf64(needed=(), soname=None, runpath=None):
    """Build a minimal valid little-endian ELF64 binary with PT_LOAD + PT_DYNAMIC."""
    strtab = b'\x00'
    needed_offs = []
    for n in needed:
        needed_offs.append(len(strtab))
        strtab += n.encode('utf-8') + b'\x00'
    soname_off = None
    if soname:
        soname_off = len(strtab)
        strtab += soname.encode('utf-8') + b'\x00'
    runpath_off = None
    if runpath:
        runpath_off = len(strtab)
        strtab += runpath.encode('utf-8') + b'\x00'

    ehdr_sz = 64
    phdr_sz = 56
    phnum = 2
    dyn_off = ehdr_sz + phdr_sz * phnum

    dyn_entries = []
    for o in needed_offs:
        dyn_entries.append((MOD.DT_NEEDED, o))
    if soname_off is not None:
        dyn_entries.append((MOD.DT_SONAME, soname_off))
    if runpath_off is not None:
        dyn_entries.append((MOD.DT_RUNPATH, runpath_off))
    strtab_off = dyn_off + (len(dyn_entries) + 3) * 16
    dyn_entries.append((MOD.DT_STRTAB, strtab_off))
    dyn_entries.append((MOD.DT_STRSZ, len(strtab)))
    dyn_entries.append((MOD.DT_NULL, 0))

    dyn_bytes = b''.join(struct.pack('<qQ', tag, val) for tag, val in dyn_entries)
    total_sz = strtab_off + len(strtab)

    ehdr = bytearray(ehdr_sz)
    ehdr[0:4] = b'\x7fELF'
    ehdr[4] = 2  # ELF64
    ehdr[5] = 1  # little-endian
    ehdr[6] = 1  # EV_CURRENT
    struct.pack_into('<HHIQQQIHHHHHH', ehdr, 16,
                     3, 183, 1, 0, ehdr_sz, 0, 0, ehdr_sz, phdr_sz, phnum, 0, 0, 0)

    ph_load = struct.pack('<IIQQQQQQ', MOD.PT_LOAD, 5, 0, 0, 0, total_sz, total_sz, 0x1000)
    ph_dyn = struct.pack('<IIQQQQQQ', MOD.PT_DYNAMIC, 6, dyn_off, dyn_off, dyn_off, len(dyn_bytes), len(dyn_bytes), 8)
    return bytes(ehdr) + ph_load + ph_dyn + dyn_bytes + strtab


def make_minimal_elf32(needed=(), soname=None):
    """Build a minimal valid little-endian ELF32 binary with PT_LOAD + PT_DYNAMIC."""
    strtab = b'\x00'
    needed_offs = []
    for n in needed:
        needed_offs.append(len(strtab))
        strtab += n.encode('utf-8') + b'\x00'
    soname_off = None
    if soname:
        soname_off = len(strtab)
        strtab += soname.encode('utf-8') + b'\x00'

    ehdr_sz = 52
    phdr_sz = 32
    phnum = 2
    dyn_off = ehdr_sz + phdr_sz * phnum

    dyn_entries = []
    for o in needed_offs:
        dyn_entries.append((MOD.DT_NEEDED, o))
    if soname_off is not None:
        dyn_entries.append((MOD.DT_SONAME, soname_off))
    strtab_off = dyn_off + (len(dyn_entries) + 3) * 8
    dyn_entries.append((MOD.DT_STRTAB, strtab_off))
    dyn_entries.append((MOD.DT_STRSZ, len(strtab)))
    dyn_entries.append((MOD.DT_NULL, 0))

    dyn_bytes = b''.join(struct.pack('<iI', tag, val) for tag, val in dyn_entries)
    total_sz = strtab_off + len(strtab)

    ehdr = bytearray(ehdr_sz)
    ehdr[0:4] = b'\x7fELF'
    ehdr[4] = 1  # ELF32
    ehdr[5] = 1  # little-endian
    ehdr[6] = 1
    struct.pack_into('<HHIIIIIHHHHHH', ehdr, 16,
                     3, 40, 1, 0, ehdr_sz, 0, 0, ehdr_sz, phdr_sz, phnum, 0, 0, 0)

    ph_load = struct.pack('<IIIIIIII', MOD.PT_LOAD, 0, 0, 0, total_sz, total_sz, 5, 0x1000)
    ph_dyn = struct.pack('<IIIIIIII', MOD.PT_DYNAMIC, dyn_off, dyn_off, dyn_off, len(dyn_bytes), len(dyn_bytes), 6, 4)
    return bytes(ehdr) + ph_load + ph_dyn + dyn_bytes + strtab


def make_axml_manifest(package):
    """Build a minimal valid binary AndroidManifest.xml carrying `package`."""
    strings = ['manifest', 'package', package]
    offsets = []
    blob = bytearray()
    for s in strings:
        offsets.append(len(blob))
        raw = s.encode('utf-8')
        blob.append(len(s))
        blob.append(len(raw))
        blob += raw + b'\x00'
    while len(blob) % 4:
        blob.append(0)
    hsize = 28
    strings_start = hsize + 4 * len(strings)
    pool = struct.pack('<HHIIIIII', 0x0001, hsize, strings_start + len(blob), len(strings), 0, 0x100, strings_start, 0)
    pool += struct.pack('<%dI' % len(offsets), *offsets) + bytes(blob)
    attr = struct.pack('<IIIHBBI', 0xffffffff, 1, 2, 8, 0, 3, 2)
    elem = struct.pack('<HHIIIIIHHHHHH', 0x0102, 16, 36 + len(attr), 1, 0xffffffff, 0xffffffff, 0, 20, 20, 1, 0, 0, 0) + attr
    body = pool + elem
    return struct.pack('<HHI', 0x0003, 8, 8 + len(body)) + body


def make_test_apk(path, package, dex_bytes, sig_bytes=b'sig-a'):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('AndroidManifest.xml', make_axml_manifest(package))
        z.writestr('classes.dex', dex_bytes)
        z.writestr('META-INF/CERT.RSA', sig_bytes)


def write_bytes(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(data)


class TestEosImageAudit(unittest.TestCase):
    def test_mtime_check_catches_2009_and_empty_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            empty = os.path.join(td, 'empty')
            os.makedirs(empty)
            self.assertFalse(MOD.cmd_mtime_check([empty], fix=False))

            stale = os.path.join(td, 'proprietary', 'system_ext', 'bin', 'parserservice')
            gitfile = os.path.join(td, '.git', 'objects', 'pack')
            write_bytes(stale, b'new-dec-blob')
            write_bytes(gitfile, b'git-data')
            os.utime(stale, (1230768000, 1230768000))  # 2009-01-01
            os.utime(gitfile, (1230768000, 1230768000))

            self.assertFalse(MOD.cmd_mtime_check([td], fix=False))
            self.assertTrue(MOD.cmd_mtime_check([td], fix=True))
            self.assertTrue(MOD.cmd_mtime_check([td], fix=False))
            self.assertGreaterEqual(os.stat(stale).st_mtime, MOD.MIN_SAFE_MTIME)

    def test_blob_parity_detects_stale_out_and_missing_vendor_blob(self):
        with tempfile.TemporaryDirectory() as td:
            vdir = os.path.join(td, 'vendor_kodiak')
            gms = os.path.join(td, 'vendor_gms')
            out = os.path.join(td, 'out')

            src_v = os.path.join(vdir, 'proprietary', 'system_ext', 'bin', 'hw', 'parserservice')
            dst_v = os.path.join(out, 'system_ext', 'bin', 'hw', 'parserservice')
            src_uninstalled = os.path.join(vdir, 'proprietary', 'system_ext', 'lib64', 'libdropped.so')
            src_g = os.path.join(gms, 'system_ext', 'blobs', 'lib64', 'libpowerstatshaldataprovider.so')
            dst_g = os.path.join(out, 'system_ext', 'lib64', 'libpowerstatshaldataprovider.so')

            write_bytes(src_v, b'dec-v6-binary')
            write_bytes(dst_v, b'stale-nov-v4-binary')
            write_bytes(src_g, b'dec-proto-absl')
            write_bytes(dst_g, b'dec-proto-absl')

            # Hash mismatch fails
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], gms))
            write_bytes(dst_v, b'dec-v6-binary')
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir], gms))

            # Uninstalled vendor blob fails under default strict_missing=True (Opus Probe 5)
            write_bytes(src_uninstalled, b'never-installed')
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], gms))
            # Explicit allow_missing permits documented override
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir], gms, allow_missing=['system_ext/lib64/libdropped.so']))

    def test_blob_parity_catches_stale_gms_package_apk_and_zero_matches(self):
        """Opus Probe 6: Boot #1 stale GMS APK under packages/privileged_apps must fail."""
        with tempfile.TemporaryDirectory() as td:
            gms = os.path.join(td, 'vendor_gms')
            out = os.path.join(td, 'out')
            src_apk = os.path.join(gms, 'product', 'packages', 'privileged_apps', 'Dreamliner', 'Dreamliner.apk')
            # Destination dir name intentionally differs to exercise package-name matching too
            dst_apk = os.path.join(out, 'product', 'priv-app', 'DreamlinerPrebuilt', 'DreamlinerPrebuilt.apk')

            make_test_apk(src_apk, 'com.google.android.apps.dreamliner', b'dex-dec-new', b'google-sig')
            # Unmatched out/ (0 GMS APKs matched) must FAIL rather than return 0/0 OK
            os.makedirs(os.path.join(out, 'product', 'priv-app'), exist_ok=True)
            self.assertFalse(MOD.cmd_blob_parity(out, [], gms))

            # Stale out/ GMS APK must FAIL
            make_test_apk(dst_apk, 'com.google.android.apps.dreamliner', b'dex-nov-stale', b'google-sig')
            self.assertFalse(MOD.cmd_blob_parity(out, [], gms))

            # Updated APK (even re-signed with different META-INF) must PASS
            make_test_apk(dst_apk, 'com.google.android.apps.dreamliner', b'dex-dec-new', b'eos-platform-sig')
            self.assertTrue(MOD.cmd_blob_parity(out, [], gms))

            # Probe G: runtime META-INF/services/* change MUST FAIL (only signing metadata ignored)
            with zipfile.ZipFile(dst_apk, 'a') as z:
                z.writestr('META-INF/services/com.example.Spi', b'impl-v2')
            self.assertFalse(MOD.cmd_blob_parity(out, [], gms))
            make_test_apk(dst_apk, 'com.google.android.apps.dreamliner', b'dex-dec-new', b'eos-platform-sig')
            self.assertTrue(MOD.cmd_blob_parity(out, [], gms))

            # Shared vendor/gms pool: conditional APKs/blobs (like VelvetGo) & *.mk files are skipped
            # rather than failing strict_missing, while matched installed APKs remain verified.
            src_gms_go = os.path.join(gms, 'product', 'packages', 'privileged_apps', 'VelvetGo', 'VelvetGo.apk')
            make_test_apk(src_gms_go, 'com.google.android.googlequicksearchbox', b'velvetgo-dex', b'google-sig')
            write_bytes(os.path.join(gms, 'system', 'blobs', 'system_blobs.mk'), b'PRODUCT_COPY_FILES += ...\n')
            self.assertTrue(MOD.cmd_blob_parity(out, [], gms))

    def test_elf_closure_namespaces_symlinks_bin_siblings_and_apex(self):
        """Opus Probes 1, 2, 3, 4: linker namespace, dangling JNI link, abs symlink, bin sibling, missing deapexer."""
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'out')
            write_bytes(os.path.join(out, 'system', 'lib64', 'libc.so'), make_minimal_elf64(soname='libc.so'))
            write_bytes(os.path.join(out, 'system', 'lib64', 'libgui.so'), make_minimal_elf64(soname='libgui.so'))
            write_bytes(os.path.join(out, 'system', 'lib', 'lib32only.so'), make_minimal_elf32(soname='lib32only.so'))
            write_bytes(os.path.join(out, 'system', 'etc', 'llndk.libraries.txt'), b'libc.so\n')

            # ABI mismatch (ELF64 linking 32-bit-only lib) fails
            write_bytes(
                os.path.join(out, 'system_ext', 'bin', 'hw', 'parserservice'),
                make_minimal_elf64(needed=['libc.so', 'lib32only.so']),
            )
            self.assertFalse(MOD.cmd_elf_closure(out))

            # Probe 4: sibling .so sitting in bin/hw/ must NOT satisfy DT_NEEDED without DT_RUNPATH
            write_bytes(
                os.path.join(out, 'system_ext', 'bin', 'hw', 'lib32only.so'),
                make_minimal_elf64(soname='lib32only.so'),
            )
            self.assertFalse(MOD.cmd_elf_closure(out))
            os.remove(os.path.join(out, 'system_ext', 'bin', 'hw', 'lib32only.so'))

            # Probe 3: valid absolute in-image symlink `/system/lib64/...` MUST resolve
            os.makedirs(os.path.join(out, 'system_ext', 'lib64'), exist_ok=True)
            os.symlink('/system/lib64/libgui.so', os.path.join(out, 'system_ext', 'lib64', 'lib32only.so'))
            self.assertTrue(MOD.cmd_elf_closure(out))

            # Probe 1: vendor ELF linking system-only libgui.so (not in llndk.libraries.txt) MUST FAIL
            write_bytes(
                os.path.join(out, 'vendor', 'bin', 'hw', 'vhal'),
                make_minimal_elf64(needed=['libc.so', 'libgui.so']),
            )
            self.assertFalse(MOD.cmd_elf_closure(out))
            # Fixing vendor HAL to link only LLNDK libc.so passes
            write_bytes(
                os.path.join(out, 'vendor', 'bin', 'hw', 'vhal'),
                make_minimal_elf64(needed=['libc.so']),
            )
            self.assertTrue(MOD.cmd_elf_closure(out))

            # Private app JNI .so must NOT leak into global system pool
            write_bytes(
                os.path.join(out, 'product', 'priv-app', 'Foo', 'lib', 'arm64', 'libappjni.so'),
                make_minimal_elf64(soname='libappjni.so', needed=['libc.so']),
            )
            write_bytes(
                os.path.join(out, 'system', 'bin', 'sysdaemon'),
                make_minimal_elf64(needed=['libc.so', 'libappjni.so']),
            )
            self.assertFalse(MOD.cmd_elf_closure(out))
            os.remove(os.path.join(out, 'system', 'bin', 'sysdaemon'))
            self.assertTrue(MOD.cmd_elf_closure(out))

            # Probe 2: dangling absolute JNI symlink in priv-app/*/lib MUST FAIL
            dangling = os.path.join(out, 'product', 'priv-app', 'Foo', 'lib', 'arm64', 'libbroken.so')
            os.symlink('/system_ext/lib64/does_not_exist.so', dangling)
            self.assertFalse(MOD.cmd_elf_closure(out))
            os.remove(dangling)
            self.assertTrue(MOD.cmd_elf_closure(out))

            # Missing deapexer when APEX exists MUST FAIL
            write_bytes(os.path.join(out, 'system', 'apex', 'com.android.fake.apex'), b'fake')
            self.assertFalse(MOD.cmd_elf_closure(out, host_bin=os.path.join(td, 'no_bin')))

    def test_privapp_check_sdk23_sysconfig_aapt2_fail_and_vendor_img_fail(self):
        """Opus Probes 7, 8, 9b, 10: sdk-23 perm, sysconfig allowlist, aapt2 error, vendor.img extract error."""
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'out')
            hbin = os.path.join(td, 'host_bin')
            os.makedirs(hbin, exist_ok=True)
            write_bytes(os.path.join(out, 'system', 'framework', 'framework-res.apk'), b'PK\x05\x06' + b'\x00' * 18)
            write_bytes(os.path.join(out, 'product', 'priv-app', 'Dreamliner', 'Dreamliner.apk'), b'PK\x05\x06' + b'\x00' * 18)

            mock_aapt2 = os.path.join(hbin, 'aapt2')
            with open(mock_aapt2, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env python3\n'
                    'import sys\n'
                    'apk = sys.argv[-1]\n'
                    'if "Corrupt.apk" in apk:\n'
                    '    sys.stderr.write("error: corrupt zip\\n")\n'
                    '    sys.exit(1)\n'
                    'if sys.argv[1:3] == ["dump", "xmltree"]:\n'
                    '    print("E: permission (line=10)")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:name(0x01010003)=\\"android.permission.WATCH_APPOPS\\"")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:protectionLevel(0x01010009)=(type 0x11)0x12")\n'
                    '    print("E: permission (line=20)")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:name(0x01010003)=\\"android.permission.NORMAL_ONE\\"")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:protectionLevel(0x01010009)=(type 0x11)0x0")\n'
                    'elif sys.argv[1:3] == ["dump", "packagename"]:\n'
                    '    print("com.google.android.apps.dreamliner")\n'
                    'elif sys.argv[1:3] == ["dump", "permissions"]:\n'
                    '    print("uses-permission-sdk-23: name=\'android.permission.WATCH_APPOPS\'")\n'
                    '    print("uses-permission: name=\'android.permission.NORMAL_ONE\'")\n'
                )
            os.chmod(mock_aapt2, os.stat(mock_aapt2).st_mode | stat.S_IXUSR)

            # 1. Default min_fw_perms=200 must fail
            self.assertFalse(MOD.cmd_privapp_check(out, host_bin=hbin))

            # 2. Probe 7: uses-permission-sdk-23 MUST be caught when unallowlisted
            self.assertFalse(MOD.cmd_privapp_check(out, host_bin=hbin, min_fw_perms=1))

            # 3. Probe 10: allowlist placed under etc/sysconfig/ MUST be honored
            sysconfig_xml = os.path.join(out, 'product', 'etc', 'sysconfig', 'dreamliner.xml')
            write_bytes(
                sysconfig_xml,
                b'<config><privapp-permissions package="com.google.android.apps.dreamliner">'
                b'<permission name="android.permission.WATCH_APPOPS"/>'
                b'</privapp-permissions></config>',
            )
            self.assertTrue(MOD.cmd_privapp_check(out, host_bin=hbin, min_fw_perms=1))

            # 4. Probe 9b: failing vendor_img extraction MUST FAIL (never silently skip vendor priv-apps)
            bad_vimg = os.path.join(td, 'vendor.img')
            write_bytes(bad_vimg, b'not-erofs')
            self.assertFalse(MOD.cmd_privapp_check(out, host_bin=hbin, vendor_img=bad_vimg, min_fw_perms=1))

            # 5. Probe 8: aapt2 failure on corrupt priv-app APK MUST FAIL
            corrupt = os.path.join(out, 'product', 'priv-app', 'Corrupt', 'Corrupt.apk')
            write_bytes(corrupt, b'bad')
            self.assertFalse(MOD.cmd_privapp_check(out, host_bin=hbin, min_fw_perms=1))

    def test_init_rc_check_and_all_fails_when_verifier_missing(self):
        """Opus Probe 11: `all` must FAIL (never silently skip) when host_init_verifier is missing."""
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'out')
            hbin = os.path.join(td, 'host_bin')
            os.makedirs(hbin, exist_ok=True)
            write_bytes(os.path.join(out, 'system', 'framework', 'framework-res.apk'), b'PK\x05\x06' + b'\x00' * 18)
            rc_path = os.path.join(out, 'system', 'etc', 'init', 'demo.rc')
            write_bytes(rc_path, b'on boot\n    mkdir /data/test 0700 system system\n')
            os.chmod(rc_path, 0o664)  # group-writable like AOSP out/

            mock_aapt2 = os.path.join(hbin, 'aapt2')
            with open(mock_aapt2, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env python3\n'
                    'import sys\n'
                    'if sys.argv[1:3] == ["dump", "xmltree"]:\n'
                    '    print("E: permission (line=10)")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:name(0x01010003)=\\"android.permission.X\\"")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:protectionLevel(0x01010009)=(type 0x11)0x12")\n'
                )
            os.chmod(mock_aapt2, os.stat(mock_aapt2).st_mode | stat.S_IXUSR)

            # Without host_init_verifier, `all` MUST return 1 (FAIL)
            self.assertEqual(MOD.main(['all', out, '--host-bin', hbin, '--min-fw-perms', '1']), 1)

            # With mock host_init_verifier verifying 0644 mode, `all` MUST return 0 (OK)
            mock_hiv = os.path.join(hbin, 'host_init_verifier')
            with open(mock_hiv, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env python3\n'
                    'import os, sys\n'
                    'for arg in sys.argv[1:]:\n'
                    '    if arg.startswith("--out_system="):\n'
                    '        p = os.path.join(arg.split("=", 1)[1], "etc", "init", "demo.rc")\n'
                    '        mode = os.stat(p).st_mode & 0o777\n'
                    '        if mode & 0o022:\n'
                    '            print(f"Skipping insecure file {p}")\n'
                    '            sys.exit(0)\n'
                    'sys.exit(0)\n'
                )
            os.chmod(mock_hiv, os.stat(mock_hiv).st_mode | stat.S_IXUSR)
            self.assertEqual(MOD.main(['all', out, '--host-bin', hbin, '--min-fw-perms', '1']), 0)

    def test_blob_parity_gms_multi_variant_and_vendor_override(self):
        with tempfile.TemporaryDirectory() as td:
            vdir = os.path.join(td, 'vendor_kodiak')
            gms = os.path.join(td, 'vendor_gms')
            out = os.path.join(td, 'out')

            # Multi-variant GMS APKs sharing package name: TurboAdapter.apk + TurboAdapter_NoBatt.apk
            gms_turbo = os.path.join(gms, 'system_ext', 'packages', 'privileged_apps', 'TurboAdapter', 'TurboAdapter.apk')
            gms_nobatt = os.path.join(gms, 'system_ext', 'packages', 'privileged_apps', 'TurboAdapter', 'TurboAdapter_NoBatt.apk')
            out_turbo = os.path.join(out, 'system_ext', 'priv-app', 'TurboAdapter', 'TurboAdapter.apk')
            make_test_apk(gms_turbo, 'com.google.android.turboadapter', b'turbo-main', b'g-sig')
            make_test_apk(gms_nobatt, 'com.google.android.turboadapter', b'turbo-nobatt', b'g-sig')
            make_test_apk(out_turbo, 'com.google.android.turboadapter', b'turbo-main', b'eos-sig')

            # Shared GMS DevicePersonalizationPrebuiltPixel2020 vs device-specific Pixel2026 override
            gms_aiai_2020 = os.path.join(
                gms, 'product', 'packages', 'privileged_apps',
                'DevicePersonalizationPrebuiltPixel2020', 'DevicePersonalizationPrebuiltPixel2020.apk',
            )
            vendor_aiai_2026 = os.path.join(
                vdir, 'proprietary', 'product', 'priv-app',
                'DevicePersonalizationAiAiPrebuiltPixel2026', 'DevicePersonalizationAiAiPrebuiltPixel2026.apk',
            )
            out_aiai_2026 = os.path.join(
                out, 'product', 'priv-app',
                'DevicePersonalizationAiAiPrebuiltPixel2026', 'DevicePersonalizationAiAiPrebuiltPixel2026.apk',
            )
            make_test_apk(gms_aiai_2020, 'com.google.android.as', b'aiai-2020', b'g-sig')
            make_test_apk(vendor_aiai_2026, 'com.google.android.as', b'aiai-2026-new', b'g-sig')
            make_test_apk(out_aiai_2026, 'com.google.android.as', b'aiai-2026-new', b'eos-sig')

            self.assertTrue(MOD.cmd_blob_parity(out, [vdir], gms))

            # Stale TurboAdapter in out/ (matches neither TurboAdapter nor _NoBatt) must FAIL
            make_test_apk(out_turbo, 'com.google.android.turboadapter', b'turbo-stale', b'eos-sig')
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], gms))
            make_test_apk(out_turbo, 'com.google.android.turboadapter', b'turbo-main', b'eos-sig')

            # Stale vendor_dir override in out/ must still FAIL
            make_test_apk(out_aiai_2026, 'com.google.android.as', b'aiai-2026-stale', b'eos-sig')
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], gms))

    def test_elf_closure_allowlist_file_scoped(self):
        allow_file = os.path.abspath(
            os.path.join(os.path.dirname(__file__), '..', 'elf-closure-allowlist.txt')
        )
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'out')
            hbin = os.path.join(td, 'host_bin')
            os.makedirs(hbin, exist_ok=True)
            write_bytes(os.path.join(out, 'system', 'lib64', 'libc.so'), make_minimal_elf64(soname='libc.so'))

            # Fake deapexer extracting compos apex binary requiring libvm_payload.so
            compos_apex = os.path.join(out, 'system_ext', 'apex', 'com.android.compos.apex')
            write_bytes(compos_apex, b'apex')
            mock_deapexer = os.path.join(hbin, 'deapexer')
            with open(mock_deapexer, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env python3\n'
                    'import os, sys\n'
                    'dest = sys.argv[-1]\n'
                    'os.makedirs(os.path.join(dest, "bin"), exist_ok=True)\n'
                    'with open(os.path.join(dest, "bin", "compsvc"), "wb") as out:\n'
                    '    out.write(bytes.fromhex("' + make_minimal_elf64(needed=['libc.so', 'libvm_payload.so']).hex() + '"))\n'
                )
            os.chmod(mock_deapexer, os.stat(mock_deapexer).st_mode | stat.S_IXUSR)

            # Fails without allowlist, passes with scoped allowlist
            self.assertFalse(MOD.cmd_elf_closure(out, host_bin=hbin))
            self.assertTrue(MOD.cmd_elf_closure(out, host_bin=hbin, allowlist_file=allow_file))

            # Unscoped system binary linking libvm_payload.so MUST still FAIL even with allowlist
            write_bytes(
                os.path.join(out, 'system', 'bin', 'other_bin'),
                make_minimal_elf64(needed=['libc.so', 'libvm_payload.so']),
            )
            self.assertFalse(MOD.cmd_elf_closure(out, host_bin=hbin, allowlist_file=allow_file))

    def test_blob_parity_skips_unreferenced_pruned_vendor_files_only(self):
        with tempfile.TemporaryDirectory() as td:
            vdir = os.path.join(td, 'vendor_kodiak')
            out = os.path.join(td, 'out')
            os.makedirs(out)

            # device-vendor.mk actively installs libactive.so, while PearlOverlay2024.apk is commented out
            write_bytes(
                os.path.join(vdir, 'device-vendor.mk'),
                b'PRODUCT_COPY_FILES += vendor/google/kodiak/proprietary/system_ext/lib64/libactive.so:$(TARGET_COPY_OUT_SYSTEM_EXT)/lib64/libactive.so\n'
                b'# PRODUCT_PACKAGES += PearlOverlay2024\n',
            )
            src_active = os.path.join(vdir, 'proprietary', 'system_ext', 'lib64', 'libactive.so')
            dst_active = os.path.join(out, 'system_ext', 'lib64', 'libactive.so')
            src_pruned = os.path.join(vdir, 'proprietary', 'product', 'overlay', 'PearlOverlay2024.apk')
            write_bytes(src_active, b'active-lib')
            write_bytes(src_pruned, b'inert-overlay-apk')

            # Active referenced blob missing from out/ MUST still FAIL
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir]))

            # Once active blob is installed, commented-out/pruned inert APK does NOT fail
            write_bytes(dst_active, b'active-lib')
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir]))

            # P2: GNU Make backslash-continued comment must stay commented out (no false MISSING_DST)
            write_bytes(
                os.path.join(vdir, 'device-vendor.mk'),
                b'PRODUCT_COPY_FILES += vendor/google/kodiak/proprietary/system_ext/lib64/libactive.so:$(TARGET_COPY_OUT_SYSTEM_EXT)/lib64/libactive.so\n'
                b'# PRODUCT_PACKAGES += \\\n'
                b'    PearlOverlay2024\n',
            )
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir]))

            # P1: Android.bp glob strings ("/*.xml", "/*/") must NOT open block comments and swallow srcs
            write_bytes(
                os.path.join(vdir, 'proprietary', 'Android.bp'),
                b'prebuilt_etc { name: "g", srcs: ["proprietary/vendor/etc/*.xml"] }\n'
                b'cc_prebuilt_library_shared { name: "gone", srcs: ["proprietary/system_ext/lib64/libgone.so"] }\n'
                b'prebuilt_etc { name: "h", srcs: ["firmware/*/x.bin"] }\n',
            )
            write_bytes(os.path.join(vdir, 'proprietary', 'system_ext', 'lib64', 'libgone.so'), b'missing-gone')
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir]))

    def test_privapp_check_honors_max_sdk_version(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'out')
            hbin = os.path.join(td, 'host_bin')
            os.makedirs(hbin, exist_ok=True)
            write_bytes(os.path.join(out, 'system', 'build.prop'), b'ro.build.version.sdk=37\n')
            write_bytes(os.path.join(out, 'system', 'framework', 'framework-res.apk'), b'PK\x05\x06' + b'\x00' * 18)
            write_bytes(os.path.join(out, 'product', 'priv-app', 'Tether', 'Tether.apk'), b'PK\x05\x06' + b'\x00' * 18)

            mock_aapt2 = os.path.join(hbin, 'aapt2')
            with open(mock_aapt2, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env python3\n'
                    'import sys\n'
                    'apk = sys.argv[-1]\n'
                    'if sys.argv[1:3] == ["dump", "xmltree"]:\n'
                    '    print("E: permission (line=10)")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:name(0x01010003)=\\"android.permission.CONNECTIVITY_INTERNAL\\"")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:protectionLevel(0x01010009)=(type 0x11)0x12")\n'
                    '    print("E: permission (line=20)")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:name(0x01010003)=\\"android.permission.TETHER_PRIVILEGED\\"")\n'
                    '    print("  A: http://schemas.android.com/apk/res/android:protectionLevel(0x01010009)=(type 0x11)0x12")\n'
                    'elif sys.argv[1:3] == ["dump", "packagename"]:\n'
                    '    print("com.google.android.tetheringentitlement")\n'
                    'elif sys.argv[1:3] == ["dump", "permissions"]:\n'
                    '    print("uses-permission: name=\'android.permission.CONNECTIVITY_INTERNAL\' maxSdkVersion=\'29\'")\n'
                    '    if "Active" in apk:\n'
                    '        print("uses-permission: name=\'android.permission.TETHER_PRIVILEGED\' maxSdkVersion=\'37\'")\n'
                    '    else:\n'
                    '        print("uses-permission: name=\'android.permission.TETHER_PRIVILEGED\'")\n'
                )
            os.chmod(mock_aapt2, os.stat(mock_aapt2).st_mode | stat.S_IXUSR)

            # TETHER_PRIVILEGED is allowlisted, while expired maxSdkVersion='29' is skipped on SDK 37
            write_bytes(
                os.path.join(out, 'product', 'etc', 'permissions', 'privapp.xml'),
                b'<permissions><privapp-permissions package="com.google.android.tetheringentitlement">'
                b'<permission name="android.permission.TETHER_PRIVILEGED"/>'
                b'</privapp-permissions></permissions>',
            )
            self.assertTrue(MOD.cmd_privapp_check(out, host_bin=hbin, min_fw_perms=1))

            # Permission still active at SDK 37 (maxSdkVersion='37') MUST FAIL if missing from allowlist
            write_bytes(
                os.path.join(out, 'product', 'priv-app', 'Active', 'Active.apk'),
                b'PK\x05\x06' + b'\x00' * 18,
            )
            write_bytes(
                os.path.join(out, 'product', 'etc', 'permissions', 'privapp.xml'),
                b'<permissions><privapp-permissions package="com.google.android.tetheringentitlement">'
                b'<permission name="android.permission.NORMAL"/>'
                b'</privapp-permissions></permissions>',
            )
            self.assertFalse(MOD.cmd_privapp_check(out, host_bin=hbin, min_fw_perms=1))

    def test_blob_parity_skips_with_gms_gated_mk_and_bp_on_non_gms(self):
        with tempfile.TemporaryDirectory() as td:
            vdir = os.path.join(td, 'vendor_cheetah')
            out = os.path.join(td, 'out')

            write_bytes(os.path.join(out, 'product', 'etc', 'build.prop'), b'ro.expressiveos.version=2.0-microG\n')
            write_bytes(os.path.join(out, 'system_ext', 'lib64', 'libactive.so'), b'active-lib')

            write_bytes(
                os.path.join(vdir, 'cheetah-vendor.mk'),
                b'PRODUCT_COPY_FILES += vendor/google/cheetah/proprietary/system_ext/lib64/libactive.so:$(TARGET_COPY_OUT_SYSTEM_EXT)/lib64/libactive.so\n'
                b'ifeq ($(WITH_GMS),true)\n'
                b'PRODUCT_COPY_FILES += vendor/google/cheetah/proprietary/system_ext/etc/permissions/hotword.xml:$(TARGET_COPY_OUT_SYSTEM_EXT)/etc/permissions/hotword.xml\n'
                b'PRODUCT_PACKAGES += \\\n'
                b'    NowPlayingPrebuilt\n'
                b'endif\n',
            )
            write_bytes(
                os.path.join(vdir, 'Android.bp'),
                b'android_app_import {\n'
                b'    name: "NowPlayingPrebuilt",\n'
                b'    apk: "proprietary/product/app/NowPlayingPrebuilt/NowPlayingPrebuilt.apk",\n'
                b'}\n',
            )
            write_bytes(os.path.join(vdir, 'proprietary', 'system_ext', 'lib64', 'libactive.so'), b'active-lib')
            write_bytes(os.path.join(vdir, 'proprietary', 'system_ext', 'etc', 'permissions', 'hotword.xml'), b'<permissions/>')
            write_bytes(os.path.join(vdir, 'proprietary', 'product', 'app', 'NowPlayingPrebuilt', 'NowPlayingPrebuilt.apk'), b'apk')

            # Auto-detected microG (and explicit with_gms=False) skips GMS-gated rules cleanly
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir]))
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir], with_gms=False))

            # Explicit with_gms=True (or GApps build.prop) MUST still fail when GMS files are absent
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], with_gms=True))
            write_bytes(os.path.join(out, 'product', 'etc', 'build.prop'), b'ro.expressiveos.version=2.0\n')
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir]))

    def test_blob_parity_defers_unreferenced_vendor_blob_to_gms_overlap(self):
        """Unreferenced vendor_dir file overlapped by vendor/gms/<part>/blobs must verify against vendor/gms."""
        with tempfile.TemporaryDirectory() as td:
            vdir = os.path.join(td, 'vendor_cheetah')
            gms = os.path.join(td, 'vendor_gms')
            out = os.path.join(td, 'out')

            write_bytes(
                os.path.join(vdir, 'cheetah-vendor.mk'),
                b'PRODUCT_COPY_FILES += vendor/google/cheetah/proprietary/vendor/lib64/libfoo.so:$(TARGET_COPY_OUT_VENDOR)/lib64/libfoo.so\n',
            )
            write_bytes(os.path.join(vdir, 'proprietary', 'vendor', 'lib64', 'libfoo.so'), b'vendor-foo')
            write_bytes(os.path.join(out, 'vendor', 'lib64', 'libfoo.so'), b'vendor-foo')

            # Unreferenced leftover in vendor/google/cheetah/proprietary overlapped by vendor/gms/product/blobs
            unreferenced_v = os.path.join(vdir, 'proprietary', 'product', 'etc', 'sysconfig', 'google-hiddenapi-package-whitelist.xml')
            gms_blob = os.path.join(gms, 'product', 'blobs', 'etc', 'sysconfig', 'google-hiddenapi-package-whitelist.xml')
            dst_blob = os.path.join(out, 'product', 'etc', 'sysconfig', 'google-hiddenapi-package-whitelist.xml')
            write_bytes(unreferenced_v, b'<config><old/></config>')
            write_bytes(gms_blob, b'<config><mosey/></config>')
            write_bytes(dst_blob, b'<config><mosey/></config>')

            # Passes because dst matches vendor/gms
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir], gms))

            # Still fails if dst is stale and differs from vendor/gms!
            write_bytes(dst_blob, b'<config><stale/></config>')
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], gms))

    def test_blob_parity_defers_unreferenced_vendor_apks_to_gms_packages(self):
        """Unreferenced vendor_dir app/priv-app APKs superseded by vendor/gms/<part>/packages must verify against vendor/gms."""
        with tempfile.TemporaryDirectory() as td:
            vdir = os.path.join(td, 'vendor_husky')
            gms = os.path.join(td, 'vendor_gms')
            out = os.path.join(td, 'out')

            write_bytes(
                os.path.join(vdir, 'husky-vendor.mk'),
                b'PRODUCT_COPY_FILES += vendor/google/husky/proprietary/product/etc/husky.xml:$(TARGET_COPY_OUT_PRODUCT)/etc/husky.xml\n',
            )
            write_bytes(os.path.join(vdir, 'proprietary', 'product', 'etc', 'husky.xml'), b'<husky/>')
            write_bytes(os.path.join(out, 'product', 'etc', 'husky.xml'), b'<husky/>')

            # Unreferenced priv-app & app in vendor/google/husky/proprietary superseded by vendor/gms/product/packages/
            v_priv = os.path.join(
                vdir, 'proprietary', 'product', 'priv-app',
                'DeviceIntelligenceNetworkPrebuiltAstrea', 'DeviceIntelligenceNetworkPrebuiltAstrea.apk',
            )
            g_priv = os.path.join(
                gms, 'product', 'packages', 'privileged_apps',
                'DeviceIntelligenceNetworkPrebuiltAstrea', 'DeviceIntelligenceNetworkPrebuiltAstrea.apk',
            )
            d_priv = os.path.join(
                out, 'product', 'priv-app',
                'DeviceIntelligenceNetworkPrebuiltAstrea', 'DeviceIntelligenceNetworkPrebuiltAstrea.apk',
            )
            make_test_apk(v_priv, 'com.google.android.astrea', b'astrea-vendor-old', b'v-sig')
            make_test_apk(g_priv, 'com.google.android.astrea', b'astrea-gms-new', b'g-sig')
            make_test_apk(d_priv, 'com.google.android.astrea', b'astrea-gms-new', b'g-sig')

            v_app = os.path.join(vdir, 'proprietary', 'product', 'app', 'CalculatorGooglePrebuilt', 'CalculatorGooglePrebuilt.apk')
            g_app = os.path.join(gms, 'product', 'packages', 'apps', 'CalculatorGooglePrebuilt', 'CalculatorGooglePrebuilt.apk')
            d_app = os.path.join(out, 'product', 'app', 'CalculatorGooglePrebuilt', 'CalculatorGooglePrebuilt.apk')
            make_test_apk(v_app, 'com.google.android.calculator', b'calc-vendor-old', b'v-sig')
            make_test_apk(g_app, 'com.google.android.calculator', b'calc-gms-new', b'g-sig')
            make_test_apk(d_app, 'com.google.android.calculator', b'calc-gms-new', b'g-sig')

            # Passes because dst APKs match vendor/gms/product/packages/{privileged_apps,apps}
            self.assertTrue(MOD.cmd_blob_parity(out, [vdir], gms))

            # Fails if dst priv-app is stale (matches vendor leftover instead of vendor/gms)
            make_test_apk(d_priv, 'com.google.android.astrea', b'astrea-vendor-old', b'v-sig')
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], gms))
            make_test_apk(d_priv, 'com.google.android.astrea', b'astrea-gms-new', b'g-sig')

            # Fails if vendor rules DO explicitly reference the APK (intentional vendor override must win, not defer)
            write_bytes(
                os.path.join(vdir, 'Android.bp'),
                b'android_app_import {\n    name: "DeviceIntelligenceNetworkPrebuiltAstrea",\n    apk: "proprietary/product/priv-app/DeviceIntelligenceNetworkPrebuiltAstrea/DeviceIntelligenceNetworkPrebuiltAstrea.apk",\n}\n',
            )
            self.assertFalse(MOD.cmd_blob_parity(out, [vdir], gms))

    @staticmethod
    def _make_minimal_ko_elf64(vermagic=None):
        """Build a minimal valid little-endian ELF64 relocatable .ko with optional .modinfo."""
        shstrtab = b'\x00.shstrtab\x00.modinfo\x00'
        modinfo = (
            b'license=GPL v2\x00'
            + (f'vermagic={vermagic}\x00'.encode('utf-8') if vermagic is not None else b'')
            + b'name=test_mod\x00'
        )
        ehdr_sz = 64
        shentsize = 64
        shstr_off = ehdr_sz
        mod_off = shstr_off + len(shstrtab)
        shoff = mod_off + len(modinfo)
        # Align shoff to 8 bytes
        pad = (-shoff) & 7
        shoff += pad

        shnum = 3 if vermagic is not None else 2
        ehdr = bytearray(ehdr_sz)
        ehdr[0:4] = b'\x7fELF'
        ehdr[4] = 2  # ELF64
        ehdr[5] = 1  # little-endian
        ehdr[6] = 1  # EV_CURRENT
        struct.pack_into(
            '<HHIQQQIHHHHHH', ehdr, 16,
            1, 183, 1, 0, 0, shoff, 0, ehdr_sz, 0, 0, shentsize, shnum, 1,
        )
        sh_null = b'\x00' * shentsize
        sh_shstr = struct.pack('<IIQQQQIIQQ', 1, 3, 0, 0, shstr_off, len(shstrtab), 0, 0, 1, 0)
        sh_mod = struct.pack('<IIQQQQIIQQ', 11, 1, 0, 0, mod_off, len(modinfo), 0, 0, 1, 0)
        body = bytes(ehdr) + shstrtab + modinfo + (b'\x00' * pad) + sh_null + sh_shstr
        if vermagic is not None:
            body += sh_mod
        return body

    @staticmethod
    def _make_boot_img_v4(kernel_payload):
        """Build a minimal valid Android boot.img v4 containing kernel_payload."""
        hdr = bytearray(4096)
        hdr[0:8] = b'ANDROID!'
        struct.pack_into('<I', hdr, 8, len(kernel_payload))
        struct.pack_into('<I', hdr, 12, 0)     # ramdisk_size
        struct.pack_into('<I', hdr, 20, 1580)  # header_size
        struct.pack_into('<I', hdr, 40, 4)     # header_version = 4
        return bytes(hdr) + kernel_payload

    def test_kmi_check_matches_stock_and_wild_and_catches_drift(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'out')
            ko_path = os.path.join(out, 'vendor_dlkm', 'lib', 'modules', 'aoc_alsa_dev_util.ko')
            write_bytes(
                ko_path,
                self._make_minimal_ko_elf64(
                    '6.1.162-android14-11-g123456789abc-ab12345678 SMP preempt mod_unload modversions aarch64'
                ),
            )

            # 1. Exact stock GKI match (gzipped kernel inside boot.img v4)
            k_stock = gzip.compress(b'junk\x00Linux version 6.1.162-android14-11-g123456789abc-ab12345678 (build@host)\x00')
            write_bytes(os.path.join(out, 'boot.img'), self._make_boot_img_v4(k_stock))
            self.assertTrue(MOD.cmd_kmi_check(out))

            # 2. WildKernels BakaSU same patch + same GKI branch (6.1.162-android14-Wild) passes
            k_wild_ok = b'pad\x00Linux version 6.1.162-android14-Wild (wild@ci)\x00'
            write_bytes(os.path.join(out, 'boot.img'), self._make_boot_img_v4(k_wild_ok))
            self.assertTrue(MOD.cmd_kmi_check(out))

            # 3. CP4A regression case: 6.12.92-android16-Wild vs 6.12.81-android16-5 module MUST FAIL by default
            write_bytes(
                ko_path,
                self._make_minimal_ko_elf64(
                    '6.12.81-android16-5-gabcdef012345-ab16937301 SMP preempt mod_unload modversions aarch64'
                ),
            )
            k_wild_drift = b'Linux version 6.12.92-android16-Wild (wild@ci)\x00'
            write_bytes(os.path.join(out, 'boot.img'), self._make_boot_img_v4(k_wild_drift))
            self.assertFalse(MOD.cmd_kmi_check(out))
            self.assertTrue(MOD.cmd_kmi_check(out, allow_patch_drift=True))

            # 4. Different GKI branch (6.1-android14 vs 6.12-android16) MUST FAIL even with allow_patch_drift=True
            write_bytes(os.path.join(out, 'boot.img'), self._make_boot_img_v4(k_wild_ok))
            self.assertFalse(MOD.cmd_kmi_check(out, allow_patch_drift=True))

            # 5. Different GKI KMI generation (-android16-6 vs -android16-5) MUST FAIL
            k_gen_mismatch = b'Linux version 6.12.81-android16-6-g000000000000-ab1 (build@host)\x00'
            write_bytes(os.path.join(out, 'boot.img'), self._make_boot_img_v4(k_gen_mismatch))
            self.assertFalse(MOD.cmd_kmi_check(out))

            # 6. CLI `kmi-check` subcommand returns 0 on match and 1 on mismatch
            k_p11_ok = b'Linux version 6.12.81-android16-Wild (wild@ci)\x00'
            write_bytes(os.path.join(out, 'boot.img'), self._make_boot_img_v4(k_p11_ok))
            self.assertEqual(MOD.main(['kmi-check', out]), 0)

    def test_kmi_check_rejects_missing_vermagic_empty_dlkm_and_supports_erofs_img(self):
        with tempfile.TemporaryDirectory() as td:
            out = os.path.join(td, 'out')
            write_bytes(os.path.join(out, 'kernel'), b'Linux version 6.1.162-android14-11-g111-ab1 (host)\x00')

            # Missing vendor_dlkm fails
            self.assertFalse(MOD.cmd_kmi_check(out))

            # Empty vendor_dlkm (0 .ko files) fails
            os.makedirs(os.path.join(out, 'vendor_dlkm', 'lib', 'modules'), exist_ok=True)
            self.assertFalse(MOD.cmd_kmi_check(out))

            # .ko missing .modinfo vermagic fails
            ko_bad = os.path.join(out, 'vendor_dlkm', 'lib', 'modules', 'stripped.ko')
            write_bytes(ko_bad, self._make_minimal_ko_elf64(vermagic=None))
            self.assertFalse(MOD.cmd_kmi_check(out))

            # Prebuilt vendor_dlkm.img extracted via fsck.erofs works cleanly
            hbin = os.path.join(td, 'host_bin')
            os.makedirs(hbin, exist_ok=True)
            dlkm_img = os.path.join(td, 'vendor_dlkm.img')
            write_bytes(dlkm_img, b'fake-erofs')
            good_ko_bytes = self._make_minimal_ko_elf64(
                '6.1.162-android14-11-g111-ab1 SMP preempt mod_unload modversions aarch64'
            )
            mock_fsck = os.path.join(hbin, 'fsck.erofs')
            with open(mock_fsck, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env python3\n'
                    'import os, sys\n'
                    'dest = [a.split("=", 1)[1] for a in sys.argv[1:] if a.startswith("--extract=")][0]\n'
                    'p = os.path.join(dest, "lib", "modules", "bcmdhd.ko")\n'
                    'os.makedirs(os.path.dirname(p), exist_ok=True)\n'
                    f'open(p, "wb").write({good_ko_bytes!r})\n'
                )
            os.chmod(mock_fsck, os.stat(mock_fsck).st_mode | stat.S_IXUSR)
            self.assertTrue(MOD.cmd_kmi_check(out, host_bin=hbin, vendor_dlkm_img=dlkm_img))

            # Ext4 vendor_dlkm.img (magic 0xEF53 at offset 1080) dispatches to debugfs_static
            ext4_img = os.path.join(td, 'vendor_dlkm_ext4.img')
            ext4_hdr = bytearray(2048)
            ext4_hdr[1080:1082] = b'\x53\xef'
            write_bytes(ext4_img, bytes(ext4_hdr))
            mock_debugfs = os.path.join(hbin, 'debugfs_static')
            with open(mock_debugfs, 'w', encoding='utf-8') as f:
                f.write(
                    '#!/usr/bin/env python3\n'
                    'import os, shlex, sys\n'
                    'req = sys.argv[sys.argv.index("-R") + 1]\n'
                    'dest = shlex.split(req)[-1]\n'
                    'p = os.path.join(dest, "lib", "modules", "bcmdhd.ko")\n'
                    'os.makedirs(os.path.dirname(p), exist_ok=True)\n'
                    f'open(p, "wb").write({good_ko_bytes!r})\n'
                )
            os.chmod(mock_debugfs, os.stat(mock_debugfs).st_mode | stat.S_IXUSR)
            self.assertTrue(MOD.cmd_kmi_check(out, host_bin=hbin, vendor_dlkm_img=ext4_img))


if __name__ == '__main__':
    unittest.main()
