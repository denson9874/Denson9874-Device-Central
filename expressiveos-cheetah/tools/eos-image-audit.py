#!/usr/bin/env python3
"""Assembled-image and vendor-tree boot-safety audit for ExpressiveOS builds.

Catches build-time and packaging defects that Android's incremental Ninja/Soong
build and `check_elf_files: false` modules silently let through:

  1. mtime-check   Detect (or --fix) pre-2020 mtimes (e.g. 2009-01-01 from
                   ext4/erofs blob extraction) that cause Ninja to skip copying
                   updated proprietary blobs over newer out/ files.
  2. blob-parity   Verify SHA-256 (or non-META-INF APK payload) parity between
                   vendor proprietary trees, vendor/gms blobs AND vendor/gms
                   packages/{apps,privileged_apps} APKs against assembled files
                   in out/target/product/<dev>/.
  3. elf-closure   Parse every ELF binary and shared library across system,
                   system_ext, product, vendor (including prebuilt vendor.img),
                   and decompressed APEXes, ignoring `check_elf_files: false`,
                   enforcing system vs vendor linker namespaces (with LLNDK),
                   resolving in-image symlinks (failing on dangling .so links),
                   and honoring DT_RUNPATH/DT_RPATH rather than bin/ siblings.
  4. privapp-check Verify XML well-formedness across etc/{permissions,sysconfig,
                   default-permissions}, collect <privapp-permissions> from both
                   etc/permissions and etc/sysconfig, and check every priv-app
                   APK (including uses-permission-sdk-23) against framework-res
                   privileged permissions (asserting >=200 parsed permissions).
  5. init-rc-check Run host_init_verifier on 0644-normalized copies of all
                   assembled .rc files (asserting 0 skipped insecure files).
  6. kmi-check     Verify kernel `utsrelease` (from boot.img or kernel) matches
                   every `vendor_dlkm` kernel module (.ko) `vermagic` KMI
                   (enforcing GKI major.minor.patch + androidN + KMI gen parity).

Terminal status line: IMAGE_AUDIT=OK or IMAGE_AUDIT=FAIL.
"""
import argparse
import fnmatch
import glob
import gzip
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zipfile

# 2020-01-01 00:00:00 UTC: any vendor blob older than this is almost certainly
# a canonical 2009-01-01 (1230768000) timestamp preserved from Android image
# extraction, which breaks incremental Ninja copy rules.
MIN_SAFE_MTIME = 1577836800

PARTITIONS = ('system', 'system_ext', 'product', 'vendor')
PRIVAPP_PARTITIONS = ('system', 'system_ext', 'product', 'vendor')
ELF_MAGIC = b'\x7fELF'
PT_LOAD = 1
PT_DYNAMIC = 2
DT_NULL = 0
DT_NEEDED = 1
DT_STRTAB = 5
DT_STRSZ = 10
DT_SONAME = 14
DT_RPATH = 15
DT_RUNPATH = 29

# Linker-provided virtual libraries or compiler-rt sanitizers that do not appear
# as regular files in partition lib directories.
LINKER_VIRTUAL_LIBS = frozenset({
    'ld-android.so',
    'libdl_android.so',
    'libclang_rt.hwasan-aarch64-android.so',
})

# Minimal fallback bionic/LLNDK libraries used ONLY when an assembled image has
# no system/etc/llndk.libraries*.txt (e.g., synthetic minimal unit test trees
# or A17 images where LLNDK is encoded via linkerconfig).
FALLBACK_LLNDK_LIBS = frozenset({
    'libc.so',
    'libm.so',
    'libdl.so',
    'liblog.so',
    'libz.so',
    'libbinder_ndk.so',
    'libvndksupport.so',
    'libvendorsupport.so',
    'libnativewindow.so',
    'libsync.so',
    'libEGL.so',
    'libGLESv1_CM.so',
    'libGLESv2.so',
    'libGLESv3.so',
    'libvulkan.so',
    'libmediandk.so',
    'libselinux.so',
    'libcgrouprc.so',
    'libft2.so',
    'libandroid_net.so',
    'libneuralnetworks.so',
    'libapexsupport.so',
    'libaconfig_storage_read_api_cc.so',
})

EROFS_TIMEOUT_SEC = 180
DEAPEX_TIMEOUT_SEC = 60
AAPT2_TIMEOUT_SEC = 30
HIV_TIMEOUT_SEC = 60
LZ4_TIMEOUT_SEC = 30

BOOT_IMG_MAGIC = b'ANDROID!'
LZ4_MAGIC_STD = b'\x04\x22\x4d\x18'
LZ4_MAGIC_LEGACY = b'\x02\x21\x4c\x18'
LINUX_VERSION_RE = re.compile(rb'Linux version (\d+\.\d+\.\d+[^\s\x00]*)')
GKI_RELEASE_RE = re.compile(r'^(\d+\.\d+)\.(\d+)-(android\d+)(?:-(\d+)(?:-|$)|-|$)')


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def parse_elf_needed(path):
    """Return (ei_class, soname, needed_list, runpaths) for an ELF file, or None.

    ei_class: 1 for ELF32, 2 for ELF64. Pure Python; no external readelf needed.
    """
    try:
        with open(path, 'rb') as f:
            ident = f.read(16)
            if len(ident) < 16 or ident[:4] != ELF_MAGIC:
                return None
            ei_class = ident[4]
            ei_data = ident[5]
            if ei_class not in (1, 2) or ei_data not in (1, 2):
                return None
            endian = '<' if ei_data == 1 else '>'
            f.seek(0)
            if ei_class == 2:
                ehdr = f.read(64)
                if len(ehdr) < 64:
                    return None
                e_phoff, = struct.unpack_from(endian + 'Q', ehdr, 32)
                e_phentsize, e_phnum = struct.unpack_from(endian + 'HH', ehdr, 54)
            else:
                ehdr = f.read(52)
                if len(ehdr) < 52:
                    return None
                e_phoff, = struct.unpack_from(endian + 'I', ehdr, 28)
                e_phentsize, e_phnum = struct.unpack_from(endian + 'HH', ehdr, 42)
            if e_phoff == 0 or e_phnum == 0 or e_phentsize == 0:
                return (ei_class, None, [], [])

            loads = []  # (p_vaddr, p_offset, p_filesz)
            dyn_off = dyn_sz = None
            for i in range(e_phnum):
                f.seek(e_phoff + i * e_phentsize)
                ph = f.read(e_phentsize)
                if len(ph) < (56 if ei_class == 2 else 32):
                    continue
                if ei_class == 2:
                    p_type, _flags, p_offset, p_vaddr, _paddr, p_filesz, _memsz = (
                        struct.unpack_from(endian + 'IIQQQQQ', ph, 0)
                    )
                else:
                    p_type, p_offset, p_vaddr, _paddr, p_filesz, _memsz, _flags = (
                        struct.unpack_from(endian + 'IIIIIII', ph, 0)
                    )
                if p_type == PT_LOAD and p_filesz > 0:
                    loads.append((p_vaddr, p_offset, p_filesz))
                elif p_type == PT_DYNAMIC and p_filesz > 0:
                    dyn_off, dyn_sz = p_offset, p_filesz

            if dyn_off is None:
                return (ei_class, None, [], [])

            f.seek(dyn_off)
            dyn_bytes = f.read(dyn_sz)
            ent_fmt = endian + ('qQ' if ei_class == 2 else 'iI')
            ent_sz = 16 if ei_class == 2 else 8
            strtab_va = None
            strsz = 0
            needed_offs = []
            soname_off = None
            runpath_offs = []
            for off in range(0, len(dyn_bytes) - ent_sz + 1, ent_sz):
                d_tag, d_val = struct.unpack_from(ent_fmt, dyn_bytes, off)
                if d_tag == DT_NULL:
                    break
                if d_tag == DT_NEEDED:
                    needed_offs.append(d_val)
                elif d_tag == DT_STRTAB:
                    strtab_va = d_val
                elif d_tag == DT_STRSZ:
                    strsz = d_val
                elif d_tag == DT_SONAME:
                    soname_off = d_val
                elif d_tag in (DT_RPATH, DT_RUNPATH):
                    runpath_offs.append(d_val)

            if strtab_va is None or strsz == 0:
                return (ei_class, None, [], [])

            strtab_foff = None
            for p_vaddr, p_offset, p_filesz in loads:
                if p_vaddr <= strtab_va < p_vaddr + p_filesz:
                    strtab_foff = p_offset + (strtab_va - p_vaddr)
                    break
            if strtab_foff is None:
                return (ei_class, None, [], [])

            f.seek(strtab_foff)
            strtab = f.read(strsz)

            def read_cstr(offset):
                if offset >= len(strtab):
                    return ''
                end = strtab.find(b'\x00', offset)
                if end == -1:
                    end = len(strtab)
                return strtab[offset:end].decode('utf-8', 'replace')

            soname = read_cstr(soname_off) if soname_off is not None else None
            needed = [s for s in (read_cstr(o) for o in needed_offs) if s]
            runpaths = []
            for o in runpath_offs:
                rp = read_cstr(o)
                for entry in rp.split(':'):
                    if entry:
                        runpaths.append(entry)
            return (ei_class, soname, needed, runpaths)
    except OSError:
        return None


def _parse_axml_package_name(data):
    """Extract manifest `package` attribute from binary AndroidManifest.xml."""
    if len(data) < 8:
        return None
    ctype, hsize, total = struct.unpack_from('<HHI', data, 0)
    if ctype != 0x0003:
        return None
    strings = []
    pos = hsize
    limit = min(total, len(data))
    while pos + 8 <= limit:
        t, hs, sz = struct.unpack_from('<HHI', data, pos)
        if sz < 8 or pos + sz > limit:
            break
        if t == 0x0001 and hs >= 28:  # RES_STRING_POOL_TYPE
            scount, _stcount, flags, sstart, _ststart = struct.unpack_from('<IIIII', data, pos + 8)
            utf8 = bool(flags & 0x100)
            off_base = pos + hs
            str_base = pos + sstart
            for i in range(scount):
                if off_base + (i + 1) * 4 > pos + sz:
                    break
                so = struct.unpack_from('<I', data, off_base + i * 4)[0]
                p = str_base + so
                if p >= pos + sz:
                    strings.append('')
                    continue
                if utf8:
                    # UTF-16 length (1-2 bytes), then UTF-8 byte length (1-2 bytes)
                    b = data[p]
                    p += 2 if (b & 0x80) else 1
                    if p >= pos + sz:
                        strings.append('')
                        continue
                    b2 = data[p]
                    if b2 & 0x80:
                        if p + 1 >= pos + sz:
                            strings.append('')
                            continue
                        blen = ((b2 & 0x7F) << 8) | data[p + 1]
                        p += 2
                    else:
                        blen = b2
                        p += 1
                    strings.append(data[p:p + blen].decode('utf-8', 'replace'))
                else:
                    if p + 2 > pos + sz:
                        strings.append('')
                        continue
                    ulen = struct.unpack_from('<H', data, p)[0]
                    if ulen & 0x8000:
                        if p + 4 > pos + sz:
                            strings.append('')
                            continue
                        ulen = ((ulen & 0x7FFF) << 16) | struct.unpack_from('<H', data, p + 2)[0]
                        p += 4
                    else:
                        p += 2
                    strings.append(data[p:p + ulen * 2].decode('utf-16-le', 'replace'))
        elif t == 0x0102 and pos + hs + 20 <= pos + sz:  # RES_XML_START_ELEMENT_TYPE
            _ns, name_idx, attr_start, attr_size, attr_count = struct.unpack_from('<IIHHH', data, pos + hs)
            tag = strings[name_idx] if 0 <= name_idx < len(strings) else ''
            if tag == 'manifest':
                abase = pos + hs + attr_start
                for i in range(attr_count):
                    aoff = abase + i * attr_size
                    if aoff + 20 > pos + sz:
                        break
                    _ans, aname_idx, raw_idx, _asz, _ar0, dtype, dval = struct.unpack_from('<IIIHBBI', data, aoff)
                    aname = strings[aname_idx] if 0 <= aname_idx < len(strings) else ''
                    if aname == 'package':
                        idx = dval if dtype == 3 else raw_idx
                        if 0 <= idx < len(strings):
                            return strings[idx]
                return None
        pos += sz
    return None


def apk_package_name(path):
    """Return Android package name from an APK's binary AndroidManifest.xml, or None."""
    try:
        with zipfile.ZipFile(path) as z:
            return _parse_axml_package_name(z.read('AndroidManifest.xml'))
    except (zipfile.BadZipFile, KeyError, OSError):
        return None


def cmd_mtime_check(dirs, fix=False, min_mtime=MIN_SAFE_MTIME):
    """Find (or optionally touch) files with mtime older than min_mtime."""
    stale = []
    scanned = 0
    for root in dirs:
        if not os.path.isdir(root):
            continue
        for dp, dnames, fnames in os.walk(root):
            dnames[:] = sorted(d for d in dnames if d != '.git')
            for fn in sorted(fnames):
                fp = os.path.join(dp, fn)
                if os.path.islink(fp):
                    continue
                try:
                    st = os.stat(fp)
                except OSError:
                    continue
                scanned += 1
                if st.st_mtime < min_mtime:
                    stale.append((fp, int(st.st_mtime)))
    if dirs and scanned == 0:
        print(f'FAIL: mtime-check scanned 0 files across {dirs}', file=sys.stderr)
        return False
    if fix and stale:
        for fp, _ in stale:
            os.utime(fp, None)
        print(f'MTIME_FIXED: touched {len(stale)} pre-2020 files (scanned {scanned})')
        return True
    if stale:
        print(f'FAIL: {len(stale)} files have mtime < 2020-01-01 (scanned {scanned}); Ninja will silently skip copying updated blobs over newer out/ files:', file=sys.stderr)
        for fp, mt in stale[:25]:
            print(f'  STALE_MTIME ({mt}): {fp}', file=sys.stderr)
        if len(stale) > 25:
            print(f'  ... and {len(stale) - 25} more', file=sys.stderr)
        return False
    print(f'OK: mtime-check passed (0 pre-2020 files among {scanned} scanned)')
    return True


def _is_apk_sig_entry(name):
    if name == 'stamp-cert-sha256' or name == 'META-INF/MANIFEST.MF':
        return True
    if name.startswith('META-INF/') and '/' not in name[len('META-INF/'):]:
        upper = name.upper()
        if upper.endswith(('.SF', '.RSA', '.DSA', '.EC')):
            return True
    return False


def apk_payload_sig(path):
    """Return sorted tuple of (filename, crc, size) excluding APK signing metadata only.

    Preserves runtime files like META-INF/services/* so ServiceLoader changes are caught.
    """
    try:
        with zipfile.ZipFile(path) as z:
            return tuple(sorted(
                (zi.filename, zi.CRC, zi.file_size)
                for zi in z.infolist()
                if not zi.is_dir() and not _is_apk_sig_entry(zi.filename)
            ))
    except (zipfile.BadZipFile, OSError):
        return None


def _is_allow_missing(rel_path, patterns):
    for pat in patterns:
        if fnmatch.fnmatch(rel_path, pat) or rel_path == pat or rel_path.startswith(pat.rstrip('/') + '/'):
            return True
    return False


_BP_STR_COMMENT_RE = re.compile(
    r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*.*?\*/|//[^\n]*',
    re.DOTALL,
)


def _strip_bp_comments(text):
    return _BP_STR_COMMENT_RE.sub(
        lambda m: m.group(0) if m.group(0)[0] in ('"', "'") else ' ',
        text,
    )


def _parse_mk_with_gms(text, with_gms=True):
    """Strip comments and optionally filter `ifeq ($(WITH_GMS),true)` blocks.

    Returns `(active_text, excluded_names)` where `excluded_names` holds module
    or file identifiers only referenced inside the excluded GMS blocks.
    """
    active_lines = []
    excluded_lines = []
    in_comment = False
    # Stack entries: (is_with_gms_cond, true_branch_active, currently_active)
    cond_stack = []

    def all_active():
        return all(item[2] for item in cond_stack)

    def push_line(line):
        if all_active():
            active_lines.append(line)
        else:
            excluded_lines.append(line)

    for ln in text.splitlines():
        if in_comment:
            in_comment = ln.rstrip().endswith('\\')
            continue
        stripped = ln.lstrip()
        if stripped.startswith('#'):
            in_comment = ln.rstrip().endswith('\\')
            continue
        clean = re.sub(r'#.*', '', ln)
        s = clean.strip()

        if re.match(r'^(ifeq|ifneq|ifdef|ifndef)\b', s):
            if not with_gms and re.match(r'^ifeq\s*\(\s*\$\(WITH_GMS\)\s*,\s*true\s*\)\s*$', s):
                cond_stack.append((True, False, False))
            elif not with_gms and re.match(r'^ifneq\s*\(\s*\$\(WITH_GMS\)\s*,\s*true\s*\)\s*$', s):
                cond_stack.append((True, True, True))
            else:
                # Unknown Make conditional: keep both branches visible as before.
                cond_stack.append((False, True, True))
            push_line(clean)
            continue

        if re.match(r'^else\b', s) and cond_stack:
            is_gms, true_active, _ = cond_stack[-1]
            # Bare `else` flips a known WITH_GMS conditional; treat chained `else if*` as neutral.
            if is_gms and s == 'else':
                cond_stack[-1] = (True, true_active, not true_active)
            else:
                cond_stack[-1] = (False, True, True)
            push_line(clean)
            continue

        if s == 'endif' and cond_stack:
            push_line(clean)
            cond_stack.pop()
            continue

        push_line(clean)

    active_text = '\n'.join(active_lines)
    if with_gms or not excluded_lines:
        return active_text, set()

    excl_tokens = set(re.findall(r'\b([A-Za-z][A-Za-z0-9_.-]{2,})\b', '\n'.join(excluded_lines)))
    active_tokens = set(re.findall(r'\b([A-Za-z][A-Za-z0-9_.-]{2,})\b', active_text))
    return active_text, (excl_tokens - active_tokens)


def _strip_bp_named_modules(bp_text, excluded_names):
    """Remove top-level Soong module stanzas whose `name: \"...\"` is in excluded_names."""
    if not excluded_names:
        return bp_text
    out = []
    i = 0
    n = len(bp_text)
    in_str = False
    while i < n:
        ch = bp_text[i]
        if in_str:
            out.append(ch)
            if ch == '\\' and i + 1 < n:
                out.append(bp_text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == '{':
            # Walk backward to start of current top-level module header (`module_type {`)
            joined = ''.join(out)
            last_nl = joined.rfind('\n')
            header_start = last_nl + 1 if last_nl != -1 else 0
            # Capture balanced `{ ... }` respecting string literals
            depth = 1
            j = i + 1
            b_str = False
            while j < n and depth > 0:
                c = bp_text[j]
                if b_str:
                    if c == '\\' and j + 1 < n:
                        j += 2
                        continue
                    if c == '"':
                        b_str = False
                else:
                    if c == '"':
                        b_str = True
                    elif c == '{':
                        depth += 1
                    elif c == '}':
                        depth -= 1
                j += 1
            stanza = bp_text[i:j]
            nm = re.search(r'\bname\s*:\s*"([^"]+)"', stanza)
            if nm and nm.group(1) in excluded_names:
                out = list(joined[:header_start])
                i = j
                continue
            out.append(stanza)
            i = j
            continue
        out.append(ch)
        i += 1
    return ''.join(out)


def _detect_with_gms(product_out, gms_dir=None, explicit=None):
    """Determine whether the audited product_out is a GMS build."""
    if explicit is not None:
        return explicit
    if gms_dir:
        return True
    for bp_rel in (('product', 'etc', 'build.prop'), ('system', 'build.prop')):
        fp = os.path.join(product_out, *bp_rel)
        if not os.path.isfile(fp):
            continue
        try:
            with open(fp, encoding='utf-8', errors='replace') as f:
                for line in f:
                    if line.startswith('ro.expressiveos.version='):
                        ver = line.split('=', 1)[1].strip()
                        if ver.endswith(('-microG', '-Vanilla')):
                            return False
                        return True
        except OSError:
            pass
    return True


def _load_vendor_build_rules_text(vdir, with_gms=True):
    """Collect active (uncommented) *.mk and *.bp rule text inside a vendor dir."""
    mk_chunks = []
    bp_texts = []
    excluded_names = set()
    has_rules = False
    for dp, dnames, fnames in os.walk(vdir):
        dnames[:] = sorted(d for d in dnames if d != '.git')
        for fn in sorted(fnames):
            if not fn.endswith(('.mk', '.bp')):
                continue
            has_rules = True
            fp = os.path.join(dp, fn)
            try:
                with open(fp, encoding='utf-8', errors='replace') as f:
                    text = f.read()
            except OSError:
                continue
            if fn.endswith('.bp'):
                bp_texts.append(_strip_bp_comments(text))
            else:
                active_mk, excl = _parse_mk_with_gms(text, with_gms=with_gms)
                mk_chunks.append(active_mk)
                excluded_names.update(excl)
    if not with_gms and excluded_names:
        bp_texts = [_strip_bp_named_modules(bp, excluded_names) for bp in bp_texts]
    return has_rules, '\n'.join(mk_chunks + bp_texts)


def _is_referenced_in_vendor_rules(fn, rel, has_build_rules, build_rules_text):
    """Return True if a proprietary file is referenced by active .mk/.bp rules (or if no rules exist)."""
    if not has_build_rules:
        return True
    if rel in build_rules_text:
        return True
    fn_pat = rf'(?<![A-Za-z0-9_.-]){re.escape(fn)}(?![A-Za-z0-9_.-])'
    if re.search(fn_pat, build_rules_text) is not None:
        return True
    if fn.endswith(('.apk', '.jar', '.apex')):
        stem = os.path.splitext(fn)[0]
        if re.search(rf'\b{re.escape(stem)}\b', build_rules_text) is not None:
            return True
    return False


def _has_gms_override(gms_dir, part, rel):
    """Return True if vendor/gms provides a non-symlink blob or package APK for <part>/<rel>."""
    if not gms_dir or part not in ('system', 'system_ext', 'product'):
        return False
    blob_cand = os.path.join(gms_dir, part, 'blobs', rel)
    if os.path.isfile(blob_cand) and not os.path.islink(blob_cand):
        return True
    rel_posix = rel.replace(os.sep, '/')
    if rel_posix.endswith('.apk') and rel_posix.startswith(('app/', 'priv-app/')):
        pkg_dir = 'privileged_apps' if rel_posix.startswith('priv-app/') else 'apps'
        subrel = rel_posix.split('/', 1)[1]
        pkg_cand = os.path.join(gms_dir, part, 'packages', pkg_dir, *subrel.split('/'))
        if os.path.isfile(pkg_cand) and not os.path.islink(pkg_cand):
            return True
    return False


def cmd_blob_parity(product_out, vendor_dirs, gms_dir=None, strict_missing=True, allow_missing=None, with_gms=None):
    """Compare SHA-256 (or non-META-INF payload for re-signed APKs) against product_out.

    Covers:
      - vendor_dir/proprietary/<part>/** -> product_out/<part>/**
      - gms_dir/<part>/blobs/** -> product_out/<part>/**
      - gms_dir/<part>/packages/{apps,privileged_apps}/**/*.apk -> product_out/<part>/{app,priv-app}/**
        (matched by relative path or binary AndroidManifest.xml package name).
    """
    allow_pats = list(allow_missing or ())
    checked = 0
    mismatches = []
    missing_vendor = []
    zero_roots = []
    vendor_checked_dsts = set()

    def compare_files(src, dst):
        nonlocal checked
        checked += 1
        s_sha = sha256_file(src)
        d_sha = sha256_file(dst)
        if s_sha == d_sha:
            return
        if src.endswith('.apk'):
            s_sig = apk_payload_sig(src)
            d_sig = apk_payload_sig(dst)
            if s_sig is not None and s_sig == d_sig:
                return
        mismatches.append((src, dst, s_sha[:12], d_sha[:12]))

    effective_with_gms = _detect_with_gms(product_out, gms_dir=gms_dir, explicit=with_gms)
    for vdir in vendor_dirs:
        prop = os.path.join(vdir, 'proprietary') if os.path.isdir(os.path.join(vdir, 'proprietary')) else vdir
        if not os.path.isdir(prop):
            zero_roots.append(f'vendor-dir missing: {vdir}')
            continue
        has_build_rules, build_rules_text = _load_vendor_build_rules_text(vdir, with_gms=effective_with_gms)
        root_checked_before = checked
        for part in PARTITIONS:
            src_part = os.path.join(prop, part)
            dst_part = os.path.join(product_out, part)
            if not os.path.isdir(src_part) or not os.path.isdir(dst_part):
                continue
            for dp, dnames, fnames in os.walk(src_part):
                dnames.sort()
                for fn in sorted(fnames):
                    if fn in ('Android.bp', 'Android.mk') or fn.endswith(('.mk', '.bp')):
                        continue
                    src = os.path.join(dp, fn)
                    if os.path.islink(src):
                        continue
                    rel = os.path.relpath(src, src_part)
                    dst = os.path.join(dst_part, rel)
                    if not os.path.isfile(dst):
                        part_rel = f'{part}/{rel}'
                        if strict_missing and not _is_allow_missing(part_rel, allow_pats):
                            if _is_referenced_in_vendor_rules(fn, rel, has_build_rules, build_rules_text):
                                missing_vendor.append((src, dst))
                        continue
                    if (
                        gms_dir
                        and has_build_rules
                        and not _is_referenced_in_vendor_rules(fn, rel, has_build_rules, build_rules_text)
                        and _has_gms_override(gms_dir, part, rel)
                    ):
                        # Unreferenced file in vendor_dir/proprietary overlapped by vendor/gms/<part>/{blobs,packages}
                        # (e.g. google-hiddenapi-package-whitelist.xml or DeviceIntelligenceNetworkPrebuiltAstrea.apk):
                        # defer parity check to the gms_dir pass below so dst is verified against vendor/gms.
                        continue
                    vendor_checked_dsts.add(os.path.abspath(dst))
                    compare_files(src, dst)
        if checked == root_checked_before:
            zero_roots.append(f'vendor-dir matched 0 installed files: {vdir}')

    gms_apks_seen = 0
    gms_apks_checked = 0
    if gms_dir:
        if not os.path.isdir(gms_dir):
            zero_roots.append(f'gms-dir missing: {gms_dir}')
        else:
            gms_checked_before = checked
            for part in ('system', 'system_ext', 'product'):
                dst_part = os.path.join(product_out, part)
                if not os.path.isdir(dst_part):
                    continue
                # 1. vendor/gms/<part>/blobs/** (shared pool: skip unbuilt conditional blobs)
                blobs = os.path.join(gms_dir, part, 'blobs')
                if os.path.isdir(blobs):
                    for dp, dnames, fnames in os.walk(blobs):
                        dnames.sort()
                        for fn in sorted(fnames):
                            if fn in ('Android.bp', 'Android.mk') or fn.endswith(('.mk', '.bp')):
                                continue
                            src = os.path.join(dp, fn)
                            if os.path.islink(src):
                                continue
                            rel = os.path.relpath(src, blobs)
                            dst = os.path.join(dst_part, rel)
                            if os.path.isfile(dst) and os.path.abspath(dst) not in vendor_checked_dsts:
                                compare_files(src, dst)

                # 2. vendor/gms/<part>/packages/{apps,privileged_apps}/**/*.apk
                for src_sub, dst_sub in (('apps', 'app'), ('privileged_apps', 'priv-app')):
                    pkg_src_root = os.path.join(gms_dir, part, 'packages', src_sub)
                    pkg_dst_root = os.path.join(dst_part, dst_sub)
                    if not os.path.isdir(pkg_src_root) or not os.path.isdir(pkg_dst_root):
                        continue
                    # Index GMS source APKs so device-installed dst picks exact relative path first
                    # or checks all source variants sharing its package/file name.
                    src_by_rel = {}
                    src_by_pkg = {}
                    src_by_name = {}
                    for dp, dnames, fnames in os.walk(pkg_src_root):
                        dnames.sort()
                        for fn in sorted(fnames):
                            if not fn.endswith('.apk'):
                                continue
                            src = os.path.join(dp, fn)
                            if os.path.islink(src):
                                continue
                            gms_apks_seen += 1
                            rel = os.path.relpath(src, pkg_src_root)
                            src_by_rel[rel] = src
                            src_by_name.setdefault(fn, []).append(src)
                            pn = apk_package_name(src)
                            if pn:
                                src_by_pkg.setdefault(pn, []).append(src)

                    for dp, dnames, fnames in os.walk(pkg_dst_root):
                        dnames.sort()
                        for fn in sorted(fnames):
                            if not fn.endswith('.apk'):
                                continue
                            dst = os.path.join(dp, fn)
                            if os.path.abspath(dst) in vendor_checked_dsts:
                                continue
                            rel = os.path.relpath(dst, pkg_dst_root)
                            if rel in src_by_rel:
                                candidates = [src_by_rel[rel]]
                            else:
                                pn = apk_package_name(dst)
                                if pn and pn in src_by_pkg:
                                    candidates = src_by_pkg[pn]
                                else:
                                    candidates = src_by_name.get(fn, [])
                            if not candidates:
                                continue
                            gms_apks_checked += 1
                            checked += 1
                            d_sha = sha256_file(dst)
                            d_sig = None
                            matched = False
                            first_sha = None
                            for src in candidates:
                                s_sha = sha256_file(src)
                                if first_sha is None:
                                    first_sha = s_sha
                                if s_sha == d_sha:
                                    matched = True
                                    break
                                if d_sig is None:
                                    d_sig = apk_payload_sig(dst)
                                if d_sig is not None and apk_payload_sig(src) == d_sig:
                                    matched = True
                                    break
                            if not matched:
                                mismatches.append((candidates[0], dst, first_sha[:12], d_sha[:12]))

            if checked == gms_checked_before:
                zero_roots.append(f'gms-dir matched 0 installed files: {gms_dir}')
            elif gms_apks_seen > 0 and gms_apks_checked == 0:
                zero_roots.append(f'gms-dir had {gms_apks_seen} package APKs but matched 0 in product_out: {gms_dir}')

    ok = True
    if zero_roots:
        for msg in zero_roots:
            print(f'FAIL: blob-parity: {msg}', file=sys.stderr)
        ok = False
    if missing_vendor:
        print(f'FAIL: {len(missing_vendor)} vendor proprietary file(s) missing from product_out:', file=sys.stderr)
        for src, dst in missing_vendor[:30]:
            print(f'  MISSING_DST: {dst} (expected from {src})', file=sys.stderr)
        if len(missing_vendor) > 30:
            print(f'  ... and {len(missing_vendor) - 30} more', file=sys.stderr)
        ok = False
    if mismatches:
        print(f'FAIL: {len(mismatches)} blob parity mismatch(es) out of {checked} checked (stale out/ files from incremental build!):', file=sys.stderr)
        for src, dst, s_sha, d_sha in mismatches[:30]:
            print(f'  MISMATCH: {dst} ({d_sha}) != {src} ({s_sha})', file=sys.stderr)
        if len(mismatches) > 30:
            print(f'  ... and {len(mismatches) - 30} more', file=sys.stderr)
        ok = False
    if not ok:
        return False
    if checked == 0 and (vendor_dirs or gms_dir):
        print('FAIL: blob-parity checked 0 files despite source directories being specified', file=sys.stderr)
        return False
    extra = f', {gms_apks_checked} GMS APKs' if gms_apks_checked else ''
    print(f'OK: blob-parity passed ({checked}/{checked} exact SHA-256/payload matches{extra})')
    return True


def _extract_erofs(img_path, dest_dir, host_bin):
    """Extract an EROFS image into dest_dir. Returns (ok, error_message)."""
    if not os.path.isfile(img_path):
        return False, f'vendor image not found: {img_path}'
    fsck = os.path.join(host_bin, 'fsck.erofs') if host_bin else shutil.which('fsck.erofs')
    if not fsck or not os.path.isfile(fsck):
        return False, f'fsck.erofs not found (needed to extract {img_path})'
    try:
        r = subprocess.run(
            [fsck, f'--extract={dest_dir}', '--overwrite', img_path],
            capture_output=True, text=True, timeout=EROFS_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return False, f'fsck.erofs timed out after {EROFS_TIMEOUT_SEC}s extracting {img_path}'
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip().splitlines()[:5]
        return False, f'fsck.erofs exited {r.returncode} on {img_path}: {"; ".join(err)}'
    return True, ''


def _find_tool(host_bin, *names):
    """Locate a host tool in host_bin first, falling back to PATH."""
    for name in names:
        if host_bin:
            cand = os.path.join(host_bin, name)
            if os.path.isfile(cand):
                return cand
        found = shutil.which(name)
        if found:
            return found
    return None


def _extract_ext4(img_path, dest_dir, host_bin):
    """Extract an ext4 image into dest_dir using debugfs_static/debugfs. Returns (ok, error_message)."""
    debugfs = _find_tool(host_bin, 'debugfs_static', 'debugfs')
    if not debugfs:
        return False, f'debugfs_static/debugfs not found (needed to extract ext4 {img_path})'
    try:
        r = subprocess.run(
            [debugfs, '-R', f'rdump / "{dest_dir}"', img_path],
            capture_output=True, text=True, timeout=EROFS_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return False, f'debugfs timed out after {EROFS_TIMEOUT_SEC}s extracting {img_path}'
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip().splitlines()[:5]
        return False, f'debugfs exited {r.returncode} on {img_path}: {"; ".join(err)}'
    if not os.listdir(dest_dir):
        err = (r.stderr or r.stdout).strip().splitlines()[:5]
        return False, f'debugfs extracted 0 entries from {img_path}: {"; ".join(err)}'
    return True, ''


def _extract_partition_image(img_path, dest_dir, host_bin):
    """Extract an EROFS, ext4, or Android-sparse partition image into dest_dir."""
    if not os.path.isfile(img_path):
        return False, f'partition image not found: {img_path}'
    try:
        with open(img_path, 'rb') as f:
            hdr = f.read(2048)
    except OSError as exc:
        return False, f'could not read {img_path}: {exc}'

    raw_path = img_path
    tmp_raw_dir = None
    try:
        # Android sparse image magic (0xED26FF3A little-endian)
        if len(hdr) >= 4 and hdr[:4] == b'\x3a\xff\x26\xed':
            simg2img = _find_tool(host_bin, 'simg2img')
            if not simg2img:
                return False, f'simg2img not found (needed to unsparse {img_path})'
            tmp_raw_dir = tempfile.mkdtemp(prefix='eos_unsparse_')
            raw_path = os.path.join(tmp_raw_dir, 'raw.img')
            try:
                r = subprocess.run(
                    [simg2img, img_path, raw_path],
                    capture_output=True, text=True, timeout=EROFS_TIMEOUT_SEC,
                )
            except subprocess.TimeoutExpired:
                return False, f'simg2img timed out after {EROFS_TIMEOUT_SEC}s on {img_path}'
            if r.returncode != 0:
                err = (r.stderr or r.stdout).strip().splitlines()[:5]
                return False, f'simg2img exited {r.returncode} on {img_path}: {"; ".join(err)}'
            try:
                with open(raw_path, 'rb') as f:
                    hdr = f.read(2048)
            except OSError as exc:
                return False, f'could not read unsparsed image {raw_path}: {exc}'

        # ext4 superblock magic 0xEF53 (little-endian 53 ef) at offset 1080
        if len(hdr) >= 1082 and hdr[1080:1082] == b'\x53\xef':
            return _extract_ext4(raw_path, dest_dir, host_bin)

        return _extract_erofs(raw_path, dest_dir, host_bin)
    finally:
        if tmp_raw_dir:
            shutil.rmtree(tmp_raw_dir, ignore_errors=True)


def _extract_apexes(part_roots, tmpdir, host_bin):
    """Extract all .apex/.capex packages into tmpdir from active partition roots.

    Returns (roots_list, errors_list) where roots_list has (label, part, apex_name, dest).
    Never silently drops missing deapexer or failed extractions when APEXes exist.
    """
    apex_files = []
    for part in PARTITIONS:
        proot = part_roots.get(part)
        if not proot:
            continue
        adir = os.path.join(proot, 'apex')
        if not os.path.isdir(adir):
            continue
        for fn in sorted(os.listdir(adir)):
            if fn.endswith('.apex') or fn.endswith('.capex'):
                apex_files.append((part, fn, os.path.join(adir, fn)))

    if not apex_files:
        return [], []

    deapexer = os.path.join(host_bin, 'deapexer') if host_bin else shutil.which('deapexer')
    if not deapexer or not os.path.isfile(deapexer):
        return [], [f'found {len(apex_files)} APEX file(s) in product_out but deapexer was not found (pass --host-bin)']
    debugfs = os.path.join(host_bin, 'debugfs_static') if host_bin else shutil.which('debugfs_static')
    fsck = os.path.join(host_bin, 'fsck.erofs') if host_bin else shutil.which('fsck.erofs')

    roots = []
    errors = []
    for part, fn, fp in apex_files:
        dest = os.path.join(tmpdir, 'apex', f'{part}_{fn}')
        os.makedirs(dest, exist_ok=True)
        cmd = [deapexer]
        if debugfs and os.path.isfile(debugfs):
            cmd += ['--debugfs_path', debugfs]
        if fsck and os.path.isfile(fsck):
            cmd += ['--fsckerofs_path', fsck]
        cmd += ['extract', fp, dest]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=DEAPEX_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            errors.append(f'deapexer timed out after {DEAPEX_TIMEOUT_SEC}s on {part}/apex/{fn}')
            continue
        if r.returncode != 0:
            err = (r.stderr or r.stdout).strip().splitlines()[:3]
            errors.append(f'deapexer exited {r.returncode} on {part}/apex/{fn}: {"; ".join(err)}')
            continue
        apex_stem = re.sub(r'\.(c?apex)$', '', fn)
        roots.append((f'apex:{part}/{fn}', part, apex_stem, dest))
    return roots, errors


def _resolve_image_symlink(link_path, cur_root, part_roots, apex_by_name):
    """Resolve a symlink inside an assembled Android image against partition roots.

    Never resolves absolute `/system/...` paths against the host filesystem.
    Returns resolved real file path inside the image roots, or None if dangling.
    """
    cur = link_path
    root = cur_root
    for _ in range(16):
        if not os.path.islink(cur):
            return cur if os.path.isfile(cur) else None
        target = os.readlink(cur)
        if target.startswith('/'):
            parts = target.lstrip('/').split('/', 1)
            head = parts[0]
            rest = parts[1] if len(parts) > 1 else ''
            if head in part_roots:
                root = part_roots[head]
                cur = os.path.normpath(os.path.join(root, rest))
            elif head == 'apex' and '/' in rest:
                aname, arest = rest.split('/', 1)
                aroot = apex_by_name.get(aname)
                if not aroot:
                    return None
                root = aroot
                cur = os.path.normpath(os.path.join(root, arest))
            else:
                return None
        else:
            cand = os.path.normpath(os.path.join(os.path.dirname(cur), target))
            # Prevent escaping the partition root into host filesystem
            if os.path.commonpath([os.path.abspath(root), os.path.abspath(cand)]) != os.path.abspath(root):
                return None
            cur = cand
    return None


def _load_llndk_names(part_roots):
    """Read LLNDK / VNDK-SP library names from assembled system/vendor config files."""
    names = set()
    found_any_file = False
    sys_etc = os.path.join(part_roots.get('system', ''), 'etc')
    if os.path.isdir(sys_etc):
        patterns = (
            'llndk.libraries*.txt',
            'vndkcore.libraries*.txt',
            'vndksp.libraries*.txt',
        )
        for pat in patterns:
            for fp in sorted(glob.glob(os.path.join(sys_etc, pat))):
                if not os.path.isfile(fp):
                    continue
                found_any_file = True
                try:
                    with open(fp, 'r', encoding='utf-8', errors='replace') as f:
                        for line in f:
                            tok = line.split('#', 1)[0].strip().split()
                            if tok:
                                names.add(tok[0])
                except OSError:
                    pass
    if not found_any_file:
        names.update(FALLBACK_LLNDK_LIBS)
    return names


def _load_allowlist_file(path):
    """Parse allowlist file: either `libfoo.so` or `path_substring:libfoo.so`."""
    global_libs = set()
    scoped_rules = []  # (path_substr, libname)
    with open(path, 'r', encoding='utf-8') as f:
        for raw in f:
            line = raw.split('#', 1)[0].strip()
            if not line:
                continue
            if ':' in line:
                psub, lib = line.split(':', 1)
                scoped_rules.append((psub.strip(), lib.strip()))
            else:
                global_libs.add(line)
    return global_libs, scoped_rules


def _resolve_runpath_dir(entry, elf_dir, elf_root, part_roots, apex_by_name):
    """Map an ELF DT_RUNPATH/DT_RPATH entry to a directory inside the image."""
    e = entry.replace('${ORIGIN}', '$ORIGIN')
    if e == '$ORIGIN':
        return elf_dir
    if e.startswith('$ORIGIN/'):
        cand = os.path.normpath(os.path.join(elf_dir, e[len('$ORIGIN/'):]))
        if os.path.commonpath([os.path.abspath(elf_root), os.path.abspath(cand)]) == os.path.abspath(elf_root):
            return cand
        return None
    if e.startswith('/'):
        parts = e.lstrip('/').split('/', 1)
        head = parts[0]
        rest = parts[1] if len(parts) > 1 else ''
        if head in part_roots:
            return os.path.normpath(os.path.join(part_roots[head], rest))
        if head == 'apex' and '/' in rest:
            aname, arest = rest.split('/', 1)
            aroot = apex_by_name.get(aname)
            if aroot:
                return os.path.normpath(os.path.join(aroot, arest))
    return None


def cmd_elf_closure(product_out, host_bin=None, vendor_img=None, allowlist=None, allowlist_file=None):
    """Verify every ELF binary and .so DT_NEEDED resolves for its ABI and linker namespace."""
    extra_allow = set(LINKER_VIRTUAL_LIBS)
    scoped_allow = []
    if allowlist:
        extra_allow.update(allowlist)
    if allowlist_file:
        if not os.path.isfile(allowlist_file):
            print(f'FAIL: elf-closure allowlist file not found: {allowlist_file}', file=sys.stderr)
            return False
        gl, sr = _load_allowlist_file(allowlist_file)
        extra_allow.update(gl)
        scoped_allow.extend(sr)

    tmpdir = tempfile.mkdtemp(prefix='eos_elf_audit_')
    try:
        part_roots = {}
        roots = []  # (label, namespace, root_dir)
        for part in ('system', 'system_ext', 'product'):
            pdir = os.path.join(product_out, part)
            if os.path.isdir(pdir):
                part_roots[part] = pdir
                roots.append((part, 'system', pdir))

        if vendor_img:
            vdest = os.path.join(tmpdir, 'vendor_img')
            os.makedirs(vdest, exist_ok=True)
            ok_v, err_v = _extract_erofs(vendor_img, vdest, host_bin)
            if not ok_v:
                print(f'FAIL: elf-closure: {err_v}', file=sys.stderr)
                return False
            part_roots['vendor'] = vdest
            roots.append(('vendor_img', 'vendor', vdest))
        elif os.path.isdir(os.path.join(product_out, 'vendor')):
            vdir = os.path.join(product_out, 'vendor')
            part_roots['vendor'] = vdir
            roots.append(('vendor', 'vendor', vdir))
        if os.path.isdir(os.path.join(product_out, 'odm')):
            odir = os.path.join(product_out, 'odm')
            part_roots['odm'] = odir
            roots.append(('odm', 'vendor', odir))

        apex_roots, apex_errors = _extract_apexes(part_roots, tmpdir, host_bin)
        if apex_errors:
            print(f'FAIL: elf-closure APEX extraction errors ({len(apex_errors)}):', file=sys.stderr)
            for e in apex_errors[:20]:
                print(f'  {e}', file=sys.stderr)
            return False

        apex_by_name = {}
        for label, part, stem, adest in apex_roots:
            apex_by_name[stem] = adest
            # Also map canonical APEX name without Google prefix (e.g. com.google.android.art -> com.android.art)
            if stem.startswith('com.google.android.'):
                apex_by_name['com.android.' + stem[len('com.google.android.'):]] = adest
            ns = 'vendor' if part == 'vendor' else 'system'
            roots.append((label, ns, adest))

        system_pool = {1: set(extra_allow), 2: set(extra_allow)}
        vendor_pool = {1: set(extra_allow), 2: set(extra_allow)}
        runtime_apex_libs = {1: set(), 2: set()}
        apex_own_pool = {}  # label -> {1: set(), 2: set()}
        dir_libs = {}       # abs_dir -> {1: set(), 2: set()}
        dangling_links = []
        elf_targets = []    # (label_rel, ns, root_label, root_dir, elf_dir, ei_class, needed, runpaths, is_lib_dir)

        for label, ns, root in roots:
            is_apex = label.startswith('apex:')
            if is_apex:
                apex_own_pool[label] = {1: set(), 2: set()}
            for dp, dnames, fnames in os.walk(root):
                dnames.sort()
                rel_dir = os.path.relpath(dp, root)
                is_global_lib_dir = rel_dir in ('lib', 'lib64') or rel_dir.startswith(('lib/', 'lib64/'))
                is_app_jni_dir = (
                    not is_global_lib_dir
                    and (
                        '/lib/' in f'/{rel_dir}/'
                        or '/lib64/' in f'/{rel_dir}/'
                        or rel_dir.endswith(('/lib', '/lib64'))
                    )
                )
                is_lib_dir = is_global_lib_dir or is_app_jni_dir
                is_scan_dir = is_lib_dir or rel_dir in ('bin', 'xbin') or rel_dir.startswith(('bin/', 'xbin/'))
                if not is_scan_dir:
                    continue
                abs_dp = os.path.abspath(dp)
                for fn in sorted(fnames):
                    fp = os.path.join(dp, fn)
                    is_so_name = fn.endswith('.so') or '.so.' in fn
                    if os.path.islink(fp):
                        if is_lib_dir and is_so_name:
                            resolved = _resolve_image_symlink(fp, root, part_roots, apex_by_name)
                            if resolved is None:
                                dangling_links.append((f'{label}/{os.path.relpath(fp, root)}', os.readlink(fp)))
                                continue
                            tinfo = parse_elf_needed(resolved)
                            if tinfo is None:
                                dangling_links.append((f'{label}/{os.path.relpath(fp, root)}', f'non-ELF target {os.readlink(fp)}'))
                                continue
                            abi = tinfo[0]
                            dir_libs.setdefault(abs_dp, {1: set(), 2: set()})[abi].add(fn)
                            if is_global_lib_dir:
                                if is_apex:
                                    apex_own_pool[label][abi].add(fn)
                                if ns == 'vendor':
                                    vendor_pool[abi].add(fn)
                                else:
                                    system_pool[abi].add(fn)
                        continue

                    info = parse_elf_needed(fp)
                    if info is None:
                        continue
                    ei_class, soname, needed, runpaths = info
                    if is_lib_dir and is_so_name:
                        names_to_add = [fn] + ([soname] if soname else [])
                        dir_libs.setdefault(abs_dp, {1: set(), 2: set()})[ei_class].update(names_to_add)
                        if is_global_lib_dir:
                            if is_apex:
                                apex_own_pool[label][ei_class].update(names_to_add)
                                if 'com.android.runtime' in label:
                                    runtime_apex_libs[ei_class].update(names_to_add)
                            if ns == 'vendor':
                                vendor_pool[ei_class].update(names_to_add)
                            else:
                                system_pool[ei_class].update(names_to_add)
                    elf_targets.append((
                        f'{label}/{os.path.relpath(fp, root)}',
                        ns, label, root, abs_dp, ei_class, needed, runpaths, is_lib_dir,
                    ))

        # Populate vendor_pool with LLNDK/VNDK-SP libs that actually exist in system_pool
        # plus runtime APEX bionic libs (libc, libm, libdl).
        llndk_names = _load_llndk_names(part_roots)
        for abi in (1, 2):
            vendor_pool[abi].update(llndk_names & system_pool[abi])
            vendor_pool[abi].update(runtime_apex_libs[abi])

        if dangling_links:
            print(f'FAIL: {len(dangling_links)} dangling .so symlink(s) in assembled image:', file=sys.stderr)
            for link_rel, tgt in dangling_links[:40]:
                print(f'  DANGLING_SYMLINK: {link_rel} -> {tgt}', file=sys.stderr)
            return False

        missing = []
        for target_rel, ns, root_label, root_dir, elf_dir, ei_class, needed, runpaths, is_lib_dir in elf_targets:
            avail = set(vendor_pool[ei_class] if ns == 'vendor' else system_pool[ei_class])
            if root_label in apex_own_pool:
                avail.update(apex_own_pool[root_label][ei_class])
            # Same-directory resolution is ONLY valid for shared libraries (e.g. APK JNI lib/arm64)
            # or when explicitly requested via DT_RUNPATH/DT_RPATH ($ORIGIN), NEVER for bin/ siblings.
            if is_lib_dir and elf_dir in dir_libs:
                avail.update(dir_libs[elf_dir][ei_class])
            for rp in runpaths:
                rdir = _resolve_runpath_dir(rp, elf_dir, root_dir, part_roots, apex_by_name)
                if rdir and os.path.abspath(rdir) in dir_libs:
                    avail.update(dir_libs[os.path.abspath(rdir)][ei_class])

            for dep in needed:
                if dep in avail:
                    continue
                if any(psub in target_rel and dep == lib for psub, lib in scoped_allow):
                    continue
                missing.append((target_rel, 'ELF64' if ei_class == 2 else 'ELF32', ns, dep))

        if missing:
            print(f'FAIL: {len(missing)} unresolved ELF DT_NEEDED dependenc(ies) across {len(elf_targets)} ELFs:', file=sys.stderr)
            for t, abi, ns, dep in missing[:40]:
                print(f'  UNRESOLVED ({abi}, ns={ns}): {t} -> {dep}', file=sys.stderr)
            if len(missing) > 40:
                print(f'  ... and {len(missing) - 40} more', file=sys.stderr)
            return False
        print(f'OK: elf-closure passed ({len(elf_targets)} ELFs checked, 0 unresolved DT_NEEDED, 0 dangling symlinks; {len(apex_roots)} APEXes audited)')
        return True
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _parse_framework_priv_perms(aapt2, fw_apk):
    """Return set of privileged permissions (protectionLevel & 0x10) declared by framework-res.apk."""
    try:
        r = subprocess.run(
            [aapt2, 'dump', 'xmltree', '--file', 'AndroidManifest.xml', fw_apk],
            capture_output=True, text=True, timeout=AAPT2_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'aapt2 timed out after {AAPT2_TIMEOUT_SEC}s on {fw_apk}')
    if r.returncode != 0:
        raise RuntimeError(f'aapt2 failed on {fw_apk}: {r.stderr.strip()}')
    priv_perms = set()
    in_perm = False
    perm_indent = 0
    cur_name = None
    cur_prot = None
    for line in r.stdout.splitlines():
        indent = len(line) - len(line.lstrip())
        s = line.strip()
        if in_perm and indent <= perm_indent and s.startswith('E:'):
            if cur_name and cur_prot is not None and (cur_prot & 0x10):
                priv_perms.add(cur_name)
            in_perm = False
            cur_name = None
            cur_prot = None
        if re.match(r'E: permission(\s|\(|$)', s):
            in_perm = True
            perm_indent = indent
            cur_name = None
            cur_prot = None
        elif in_perm:
            nm = re.search(r'name\(0x01010003\)="([^"]+)"', s)
            if nm:
                cur_name = nm.group(1)
            pm = re.search(r'protectionLevel\(0x01010009\)=(?:\(type 0x[0-9a-fA-F]+\))?0x([0-9a-fA-F]+)', s)
            if pm:
                cur_prot = int(pm.group(1), 16)
    if in_perm and cur_name and cur_prot is not None and (cur_prot & 0x10):
        priv_perms.add(cur_name)
    return priv_perms


def _detect_platform_sdk(product_out, aapt2=None, fw_apk=None):
    """Return integer platform SDK level from system/build.prop or framework-res.apk, else None."""
    sys_bp = os.path.join(product_out, 'system', 'build.prop')
    if os.path.isfile(sys_bp):
        try:
            with open(sys_bp, encoding='utf-8', errors='replace') as f:
                for line in f:
                    if line.startswith('ro.build.version.sdk='):
                        val = line.split('=', 1)[1].strip()
                        if val.isdigit():
                            return int(val)
        except OSError:
            pass
    if aapt2 and fw_apk and os.path.isfile(fw_apk):
        try:
            r = subprocess.run(
                [aapt2, 'dump', 'badging', fw_apk],
                capture_output=True, text=True, timeout=AAPT2_TIMEOUT_SEC,
            )
            if r.returncode == 0:
                m = re.search(r"platformBuildVersionCode='(\d+)'", r.stdout)
                if m:
                    return int(m.group(1))
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def _apk_pkg_and_uses_perms(aapt2, apk, platform_sdk=None):
    """Return (pkg, uses_set, error_str). Never silently swallows aapt2 failures."""
    try:
        r_pkg = subprocess.run(
            [aapt2, 'dump', 'packagename', apk],
            capture_output=True, text=True, timeout=AAPT2_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return None, set(), f'aapt2 dump packagename timed out on {apk}'
    if r_pkg.returncode != 0 or not r_pkg.stdout.strip():
        return None, set(), f'aapt2 dump packagename failed (rc={r_pkg.returncode}) on {apk}: {r_pkg.stderr.strip()}'
    pkg = r_pkg.stdout.strip().splitlines()[0].strip()

    try:
        r_perm = subprocess.run(
            [aapt2, 'dump', 'permissions', apk],
            capture_output=True, text=True, timeout=AAPT2_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired:
        return None, set(), f'aapt2 dump permissions timed out on {apk}'
    if r_perm.returncode != 0:
        return None, set(), f'aapt2 dump permissions failed (rc={r_perm.returncode}) on {apk}: {r_perm.stderr.strip()}'
    uses = set()
    for line in r_perm.stdout.splitlines():
        m = re.search(r"uses-permission(?:-sdk-23)?: name='([^']+)'", line)
        if not m:
            continue
        if platform_sdk is not None:
            m_max = re.search(r"maxSdkVersion='(\d+)'", line)
            if m_max and int(m_max.group(1)) < platform_sdk:
                continue
            m_min = re.search(r"minSdkVersion='(\d+)'", line)
            if m_min and int(m_min.group(1)) > platform_sdk:
                continue
        uses.add(m.group(1))
    return pkg, uses, ''


def cmd_privapp_check(product_out, host_bin=None, vendor_img=None, min_fw_perms=200):
    """Check XML validity and privapp-permissions completeness across all partitions."""
    aapt2 = os.path.join(host_bin, 'aapt2') if host_bin else shutil.which('aapt2')
    if not aapt2 or not os.path.isfile(aapt2):
        print('FAIL: privapp-check requires aapt2 (pass --host-bin)', file=sys.stderr)
        return False

    fw_apk = os.path.join(product_out, 'system', 'framework', 'framework-res.apk')
    if not os.path.isfile(fw_apk):
        print(f'FAIL: missing {fw_apk}', file=sys.stderr)
        return False

    try:
        fw_priv = _parse_framework_priv_perms(aapt2, fw_apk)
    except RuntimeError as e:
        print(f'FAIL: privapp-check: {e}', file=sys.stderr)
        return False
    if len(fw_priv) < min_fw_perms:
        print(
            f'FAIL: parsed only {len(fw_priv)} privileged permissions from framework-res.apk '
            f'(expected >= {min_fw_perms}); aapt2 output format or parser is broken',
            file=sys.stderr,
        )
        return False

    platform_sdk = _detect_platform_sdk(product_out, aapt2=aapt2, fw_apk=fw_apk)

    tmpdir = tempfile.mkdtemp(prefix='eos_privapp_audit_')
    try:
        part_roots = {p: os.path.join(product_out, p) for p in ('system', 'system_ext', 'product')}
        if vendor_img:
            vdest = os.path.join(tmpdir, 'vendor_img')
            os.makedirs(vdest, exist_ok=True)
            ok_v, err_v = _extract_erofs(vendor_img, vdest, host_bin)
            if not ok_v:
                print(f'FAIL: privapp-check: {err_v}', file=sys.stderr)
                return False
            part_roots['vendor'] = vdest
        elif os.path.isdir(os.path.join(product_out, 'vendor')):
            part_roots['vendor'] = os.path.join(product_out, 'vendor')

        xml_errors = []
        allow = {p: {} for p in PRIVAPP_PARTITIONS}
        xml_count = 0

        for part, proot in part_roots.items():
            if not os.path.isdir(proot):
                continue
            for sub in ('etc/permissions', 'etc/sysconfig', 'etc/default-permissions'):
                sdir = os.path.join(proot, sub)
                if not os.path.isdir(sdir):
                    continue
                for fn in sorted(os.listdir(sdir)):
                    if not fn.endswith('.xml'):
                        continue
                    fp = os.path.join(sdir, fn)
                    xml_count += 1
                    try:
                        root = ET.parse(fp).getroot()
                    except Exception as e:
                        xml_errors.append((fp, str(e)))
                        continue
                    # SystemConfig reads <privapp-permissions> from BOTH etc/permissions and etc/sysconfig.
                    if sub in ('etc/permissions', 'etc/sysconfig'):
                        for pa in root.findall('privapp-permissions'):
                            pkg = pa.attrib.get('package')
                            if not pkg:
                                continue
                            aset = allow[part].setdefault(pkg, set())
                            for elem in list(pa.findall('permission')) + list(pa.findall('deny-permission')):
                                pname = elem.attrib.get('name')
                                if pname:
                                    aset.add(pname)

        if xml_errors:
            print(f'FAIL: {len(xml_errors)} XML parse error(s) in etc/ config files:', file=sys.stderr)
            for fp, err in xml_errors[:20]:
                print(f'  XML_ERR: {fp}: {err}', file=sys.stderr)
            return False

        gaps = []
        aapt_errors = []
        priv_apk_count = 0
        for part, proot in part_roots.items():
            papp_dir = os.path.join(proot, 'priv-app')
            if not os.path.isdir(papp_dir):
                continue
            for dp, dnames, fnames in os.walk(papp_dir):
                dnames.sort()
                for fn in sorted(fnames):
                    if not fn.endswith('.apk'):
                        continue
                    apk = os.path.join(dp, fn)
                    priv_apk_count += 1
                    pkg, uses, err = _apk_pkg_and_uses_perms(aapt2, apk, platform_sdk=platform_sdk)
                    if err or not pkg:
                        aapt_errors.append(err or f'empty package name for {apk}')
                        continue
                    allowed = allow[part].get(pkg, set())
                    for perm in sorted(uses & fw_priv):
                        if perm not in allowed:
                            gaps.append((part, pkg, fn, perm))

        if aapt_errors:
            print(f'FAIL: {len(aapt_errors)} priv-app APK(s) could not be inspected by aapt2:', file=sys.stderr)
            for e in aapt_errors[:20]:
                print(f'  AAPT2_ERR: {e}', file=sys.stderr)
            return False

        if gaps:
            print(f'FAIL: {len(gaps)} unallowlisted privileged permission(s) across {priv_apk_count} priv-apps (fatal under ro.control_privapp_permissions=enforce):', file=sys.stderr)
            for part, pkg, fn, perm in gaps[:40]:
                print(f'  PRIVAPP_GAP [{part}]: {pkg} ({fn}) missing {perm}', file=sys.stderr)
            if len(gaps) > 40:
                print(f'  ... and {len(gaps) - 40} more', file=sys.stderr)
            return False
        print(f'OK: privapp-check passed ({priv_apk_count} priv-apps, {len(fw_priv)} framework priv perms, {xml_count} XMLs valid, 0 gaps)')
        return True
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def cmd_init_rc_check(product_out, host_bin=None, vendor_img=None):
    """Run host_init_verifier on 0644-normalized copies of all assembled .rc files."""
    hiv = os.path.join(host_bin, 'host_init_verifier') if host_bin else shutil.which('host_init_verifier')
    if not hiv or not os.path.isfile(hiv):
        print('FAIL: init-rc-check requires host_init_verifier (pass --host-bin)', file=sys.stderr)
        return False

    tmpdir = tempfile.mkdtemp(prefix='eos_hiv_audit_')
    try:
        part_src = {p: os.path.join(product_out, p) for p in PARTITIONS}
        if vendor_img:
            vdest = os.path.join(tmpdir, 'vendor_img')
            os.makedirs(vdest, exist_ok=True)
            ok_v, err_v = _extract_erofs(vendor_img, vdest, host_bin)
            if not ok_v:
                print(f'FAIL: init-rc-check: {err_v}', file=sys.stderr)
                return False
            part_src['vendor'] = vdest

        cmd = [hiv]
        rc_count = 0
        for part in PARTITIONS:
            dst_part = os.path.join(tmpdir, 'stage', part)
            os.makedirs(os.path.join(dst_part, 'etc', 'init'), exist_ok=True)
            src_init = os.path.join(part_src[part], 'etc', 'init')
            if os.path.isdir(src_init):
                for dp, dnames, fnames in os.walk(src_init):
                    dnames.sort()
                    for fn in sorted(fnames):
                        if not fn.endswith('.rc'):
                            continue
                        sp = os.path.join(dp, fn)
                        if os.path.islink(sp):
                            continue
                        rel = os.path.relpath(sp, src_init)
                        dp2 = os.path.join(dst_part, 'etc', 'init', rel)
                        os.makedirs(os.path.dirname(dp2), exist_ok=True)
                        shutil.copyfile(sp, dp2)
                        os.chmod(dp2, 0o644)
                        rc_count += 1
            cmd.append(f'--out_{part}={dst_part}')
            passwd = os.path.join(part_src[part], 'etc', 'passwd')
            if os.path.isfile(passwd):
                cmd += ['-p', passwd]

        for part, pc_name in (
            ('system', 'plat_property_contexts'),
            ('system_ext', 'system_ext_property_contexts'),
            ('product', 'product_property_contexts'),
            ('vendor', 'vendor_property_contexts'),
        ):
            pc_path = os.path.join(part_src[part], 'etc', 'selinux', pc_name)
            if os.path.isfile(pc_path):
                cmd.append(f'--property-contexts={pc_path}')

        if rc_count == 0:
            print('FAIL: init-rc-check found 0 .rc files to verify', file=sys.stderr)
            return False

        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=HIV_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            print(f'FAIL: host_init_verifier timed out after {HIV_TIMEOUT_SEC}s', file=sys.stderr)
            return False
        combined = (r.stdout + '\n' + r.stderr).strip()
        skipped = combined.count('Skipping insecure')
        if r.returncode != 0 or skipped > 0:
            print(f'FAIL: host_init_verifier exited {r.returncode} (skipped_insecure={skipped}, rc_files={rc_count}):', file=sys.stderr)
            for line in combined.splitlines()[:40]:
                print(f'  {line}', file=sys.stderr)
            return False
        print(f'OK: init-rc-check passed ({rc_count} .rc files verified, 0 skipped, exit 0)')
        return True
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def extract_kernel_from_boot_img(data):
    """Return raw/compressed kernel payload from an Android boot.img (v0-v4) or raw kernel bytes."""
    if len(data) < 44 or data[:8] != BOOT_IMG_MAGIC:
        return data, ''
    kernel_size, = struct.unpack_from('<I', data, 8)
    header_version, = struct.unpack_from('<I', data, 40)
    if header_version >= 3:
        page_size = 4096
    else:
        page_size, = struct.unpack_from('<I', data, 36)
    if kernel_size == 0 or page_size == 0:
        return None, f'invalid boot.img header (version={header_version}, kernel_size={kernel_size}, page_size={page_size})'
    if page_size + kernel_size > len(data):
        return None, f'truncated boot.img (need {page_size + kernel_size} bytes, have {len(data)})'
    return data[page_size:page_size + kernel_size], ''


def extract_kernel_utsrelease(path):
    """Extract Linux kernel utsrelease string from boot.img or raw/gzip/lz4 kernel image.

    Returns (utsrelease, error_message).
    """
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except OSError as e:
        return None, f'failed to read kernel image {path}: {e}'

    payload, err = extract_kernel_from_boot_img(raw)
    if err:
        return None, f'{path}: {err}'

    if payload[:2] == b'\x1f\x8b':
        try:
            payload = gzip.decompress(payload)
        except OSError as e:
            return None, f'{path}: failed to gunzip kernel payload: {e}'
    elif payload[:4] in (LZ4_MAGIC_STD, LZ4_MAGIC_LEGACY):
        lz4_bin = shutil.which('lz4')
        if not lz4_bin:
            return None, f'{path}: kernel payload is LZ4-compressed but lz4 binary was not found'
        try:
            r = subprocess.run(
                [lz4_bin, '-dc'],
                input=payload, capture_output=True, timeout=LZ4_TIMEOUT_SEC,
            )
        except subprocess.TimeoutExpired:
            return None, f'{path}: lz4 timed out after {LZ4_TIMEOUT_SEC}s'
        if r.returncode != 0:
            err_msg = r.stderr.decode('utf-8', 'replace').strip().splitlines()[:3]
            return None, f'{path}: lz4 -dc exited {r.returncode}: {"; ".join(err_msg)}'
        payload = r.stdout

    m = LINUX_VERSION_RE.search(payload)
    if not m:
        return None, f'{path}: could not locate "Linux version <utsrelease>" banner in kernel payload'
    return m.group(1).decode('utf-8', 'replace'), ''


def parse_ko_vermagic(path):
    """Extract vermagic string from an ELF kernel module (.ko) .modinfo section.

    Pure Python (ELF32 & ELF64). Returns vermagic string or None if absent/invalid.
    """
    try:
        with open(path, 'rb') as f:
            data = f.read()
    except OSError:
        return None
    if len(data) < 64 or data[:4] != ELF_MAGIC:
        return None
    ei_class = data[4]
    ei_data = data[5]
    if ei_class not in (1, 2) or ei_data not in (1, 2):
        return None
    endian = '<' if ei_data == 1 else '>'
    if ei_class == 2:
        e_shoff, = struct.unpack_from(endian + 'Q', data, 40)
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(endian + 'HHH', data, 58)
        sh_fmt = endian + 'IIQQQQIIQQ'
        sh_min = 64
    else:
        e_shoff, = struct.unpack_from(endian + 'I', data, 32)
        e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(endian + 'HHH', data, 46)
        sh_fmt = endian + 'IIIIIIIIII'
        sh_min = 40

    if e_shoff == 0 or e_shnum == 0 or e_shentsize < sh_min or e_shstrndx >= e_shnum:
        return None
    if e_shoff + e_shnum * e_shentsize > len(data):
        return None

    def read_shdr(idx):
        off = e_shoff + idx * e_shentsize
        fields = struct.unpack_from(sh_fmt, data, off)
        # (sh_name, sh_type, sh_flags, sh_addr, sh_offset, sh_size, ...)
        return fields[0], fields[4], fields[5]

    _, str_off, str_sz = read_shdr(e_shstrndx)
    if str_off + str_sz > len(data):
        return None
    shstrtab = data[str_off:str_off + str_sz]

    for i in range(e_shnum):
        sh_name, sh_offset, sh_size = read_shdr(i)
        if sh_name >= len(shstrtab) or sh_offset + sh_size > len(data):
            continue
        name_end = shstrtab.find(b'\x00', sh_name)
        name = shstrtab[sh_name:name_end if name_end != -1 else len(shstrtab)]
        if name == b'.modinfo':
            modinfo = data[sh_offset:sh_offset + sh_size]
            for entry in modinfo.split(b'\x00'):
                if entry.startswith(b'vermagic='):
                    val = entry[len(b'vermagic='):].decode('utf-8', 'replace').strip()
                    return val if val else None
            return None
    return None


def parse_kmi_release(release_str):
    """Parse a Linux utsrelease/vermagic release token into structured GKI KMI fields."""
    m = GKI_RELEASE_RE.match(release_str)
    if not m:
        return {'raw': release_str, 'is_gki': False}
    return {
        'raw': release_str,
        'is_gki': True,
        'major_minor': m.group(1),
        'patch': m.group(2),
        'android': m.group(3),
        'kmi_gen': m.group(4),
    }


def check_kmi_parity(kernel_uts, ko_vermagic, allow_patch_drift=False):
    """Verify kernel utsrelease matches a .ko module's vermagic KMI.

    Returns (ok, reason).
    """
    tokens = ko_vermagic.strip().split()
    if not tokens:
        return False, 'empty vermagic'
    mod_rel = tokens[0]
    k = parse_kmi_release(kernel_uts)
    m = parse_kmi_release(mod_rel)

    if k['is_gki'] and m['is_gki']:
        if k['major_minor'] != m['major_minor'] or k['android'] != m['android']:
            return (
                False,
                f"GKI branch mismatch: kernel {k['major_minor']}-{k['android']} ({kernel_uts}) "
                f"!= module {m['major_minor']}-{m['android']} ({mod_rel})",
            )
        if k['kmi_gen'] is not None and m['kmi_gen'] is not None and k['kmi_gen'] != m['kmi_gen']:
            return (
                False,
                f"GKI KMI generation mismatch: kernel -{k['kmi_gen']} ({kernel_uts}) "
                f"!= module -{m['kmi_gen']} ({mod_rel})",
            )
        if not allow_patch_drift and k['patch'] != m['patch']:
            return (
                False,
                f"GKI kernel patch drift: kernel {k['major_minor']}.{k['patch']} ({kernel_uts}) "
                f"!= module {m['major_minor']}.{m['patch']} ({mod_rel})",
            )
        return True, ''

    if k['is_gki'] != m['is_gki']:
        return False, f'GKI vs non-GKI release mismatch: kernel {kernel_uts} != module {mod_rel}'

    if kernel_uts != mod_rel:
        return False, f'non-GKI release mismatch: kernel {kernel_uts} != module {mod_rel}'
    return True, ''


def _resolve_kmi_inputs(product_out, boot_img=None, vendor_dlkm_img=None):
    """Locate kernel image and vendor_dlkm source (dir or image) under product_out."""
    k_path = boot_img
    if not k_path:
        for cand in ('boot.img', 'kernel'):
            p = os.path.join(product_out, cand)
            if os.path.isfile(p):
                k_path = p
                break

    dlkm_dir = None
    dlkm_img = vendor_dlkm_img
    if not dlkm_img:
        d = os.path.join(product_out, 'vendor_dlkm')
        img = os.path.join(product_out, 'vendor_dlkm.img')
        if os.path.isdir(d):
            dlkm_dir = d
        elif os.path.isfile(img):
            dlkm_img = img
    return k_path, dlkm_dir, dlkm_img


def cmd_kmi_check(product_out, host_bin=None, boot_img=None, vendor_dlkm_img=None, allow_patch_drift=False):
    """Verify kernel utsrelease matches every vendor_dlkm .ko module's vermagic KMI."""
    k_path, dlkm_dir, dlkm_img = _resolve_kmi_inputs(product_out, boot_img=boot_img, vendor_dlkm_img=vendor_dlkm_img)
    if not k_path or not os.path.isfile(k_path):
        print(
            f'FAIL: kmi-check could not find boot.img or kernel under {product_out}'
            + (f' (boot_img={boot_img})' if boot_img else ''),
            file=sys.stderr,
        )
        return False

    kernel_uts, k_err = extract_kernel_utsrelease(k_path)
    if k_err or not kernel_uts:
        print(f'FAIL: kmi-check: {k_err}', file=sys.stderr)
        return False

    tmpdir = tempfile.mkdtemp(prefix='eos_kmi_audit_')
    try:
        if dlkm_img:
            vdest = os.path.join(tmpdir, 'vendor_dlkm_img')
            os.makedirs(vdest, exist_ok=True)
            ok_v, err_v = _extract_partition_image(dlkm_img, vdest, host_bin)
            if not ok_v:
                print(f'FAIL: kmi-check: {err_v}', file=sys.stderr)
                return False
            scan_root = vdest
        elif dlkm_dir:
            scan_root = dlkm_dir
        else:
            print(
                f'FAIL: kmi-check could not find vendor_dlkm/ or vendor_dlkm.img under {product_out}',
                file=sys.stderr,
            )
            return False

        ko_files = []
        for dp, dnames, fnames in os.walk(scan_root):
            dnames.sort()
            for fn in sorted(fnames):
                if fn.endswith('.ko'):
                    fp = os.path.join(dp, fn)
                    if not os.path.islink(fp):
                        ko_files.append((os.path.relpath(fp, scan_root), fp))

        if not ko_files:
            print(f'FAIL: kmi-check found 0 .ko modules in {scan_root}', file=sys.stderr)
            return False

        missing_vermagic = []
        mismatches = []
        for rel, fp in ko_files:
            vm = parse_ko_vermagic(fp)
            if not vm:
                missing_vermagic.append(rel)
                continue
            ok_pair, reason = check_kmi_parity(kernel_uts, vm, allow_patch_drift=allow_patch_drift)
            if not ok_pair:
                mismatches.append((rel, vm, reason))

        if missing_vermagic:
            print(f'FAIL: kmi-check: {len(missing_vermagic)} vendor_dlkm .ko module(s) missing .modinfo vermagic:', file=sys.stderr)
            for rel in missing_vermagic[:30]:
                print(f'  MISSING_VERMAGIC: vendor_dlkm/{rel}', file=sys.stderr)
            return False

        if mismatches:
            print(
                f'FAIL: kmi-check: {len(mismatches)}/{len(ko_files)} vendor_dlkm .ko module(s) '
                f'mismatched kernel utsrelease {kernel_uts}:',
                file=sys.stderr,
            )
            for rel, vm, reason in mismatches[:30]:
                print(f'  KMI_MISMATCH: vendor_dlkm/{rel} ({reason}; vermagic="{vm}")', file=sys.stderr)
            if len(mismatches) > 30:
                print(f'  ... and {len(mismatches) - 30} more', file=sys.stderr)
            return False

        print(f'OK: kmi-check passed (kernel={kernel_uts}, {len(ko_files)} vendor_dlkm .ko modules matched)')
        return True
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description='ExpressiveOS assembled-image boot-safety auditor')
    sub = ap.add_subparsers(dest='cmd', required=True)

    p_mt = sub.add_parser('mtime-check', help='Check for pre-2020 mtimes that break incremental Ninja')
    p_mt.add_argument('--fix', action='store_true', help='Touch stale pre-2020 files to current time')
    p_mt.add_argument('dirs', nargs='+', help='Directories to scan')

    p_bp = sub.add_parser('blob-parity', help='Verify SHA-256 parity between vendor/GMS sources and product_out')
    p_bp.add_argument('product_out')
    p_bp.add_argument('--vendor-dir', action='append', default=[], help='Vendor proprietary directory')
    p_bp.add_argument('--gms-dir', default=None, help='vendor/gms directory')
    p_bp.add_argument('--no-strict-missing', action='store_true', help='Do not fail when vendor-dir files are absent in product_out')
    p_bp.add_argument('--allow-missing', action='append', default=[], help='Glob/path under <part>/ allowed to be absent in product_out')
    bp_gms = p_bp.add_mutually_exclusive_group()
    bp_gms.add_argument('--with-gms', dest='with_gms', action='store_const', const=True, default=None, help='Audit as WITH_GMS=true')
    bp_gms.add_argument('--without-gms', dest='with_gms', action='store_const', const=False, default=None, help='Audit as non-GMS (WITH_GMS=false)')

    p_elf = sub.add_parser('elf-closure', help='Verify DT_NEEDED closure across all ELFs in product_out')
    p_elf.add_argument('product_out')
    p_elf.add_argument('--host-bin', default=None, help='Path to out/host/linux-x86/bin')
    p_elf.add_argument('--vendor-img', default=None, help='Optional prebuilt vendor.img (EROFS)')
    p_elf.add_argument('--allow-lib', action='append', default=[], help='Additional allowed virtual/stub library')
    p_elf.add_argument('--allowlist-file', default=None, help='Optional file listing allowed unresolved libs')

    p_pa = sub.add_parser('privapp-check', help='Verify privapp-permissions allowlists under enforce mode')
    p_pa.add_argument('product_out')
    p_pa.add_argument('--host-bin', default=None, help='Path to out/host/linux-x86/bin')
    p_pa.add_argument('--vendor-img', default=None, help='Optional prebuilt vendor.img (EROFS)')
    p_pa.add_argument('--min-fw-perms', type=int, default=200)

    p_rc = sub.add_parser('init-rc-check', help='Verify assembled init .rc scripts with host_init_verifier')
    p_rc.add_argument('product_out')
    p_rc.add_argument('--host-bin', default=None, help='Path to out/host/linux-x86/bin')
    p_rc.add_argument('--vendor-img', default=None, help='Optional prebuilt vendor.img (EROFS)')

    p_kmi = sub.add_parser('kmi-check', help='Verify kernel utsrelease vs vendor_dlkm .ko vermagic KMI parity')
    p_kmi.add_argument('product_out')
    p_kmi.add_argument('--host-bin', default=None, help='Path to out/host/linux-x86/bin')
    p_kmi.add_argument('--boot-img', default=None, help='Optional explicit boot.img or kernel path')
    p_kmi.add_argument('--vendor-dlkm-img', default=None, help='Optional prebuilt vendor_dlkm.img (EROFS)')
    p_kmi.add_argument('--allow-patch-drift', action='store_true', help='Allow GKI kernel minor patch drift within the same major.minor-androidN KMI')

    p_all = sub.add_parser('all', help='Run mtime-check, blob-parity, elf-closure, privapp-check, init-rc-check, and kmi-check')
    p_all.add_argument('product_out')
    p_all.add_argument('--host-bin', default=None)
    p_all.add_argument('--vendor-dir', action='append', default=[])
    p_all.add_argument('--gms-dir', default=None)
    p_all.add_argument('--vendor-img', default=None)
    p_all.add_argument('--boot-img', default=None)
    p_all.add_argument('--vendor-dlkm-img', default=None)
    p_all.add_argument('--allow-lib', action='append', default=[])
    p_all.add_argument('--allowlist-file', default=None)
    p_all.add_argument('--no-strict-missing', action='store_true')
    p_all.add_argument('--allow-missing', action='append', default=[])
    p_all.add_argument('--min-fw-perms', type=int, default=200)
    p_all.add_argument('--skip-init-rc', action='store_true')
    p_all.add_argument('--skip-kmi-check', action='store_true')
    p_all.add_argument('--allow-kmi-patch-drift', action='store_true')
    all_gms = p_all.add_mutually_exclusive_group()
    all_gms.add_argument('--with-gms', dest='with_gms', action='store_const', const=True, default=None, help='Audit as WITH_GMS=true')
    all_gms.add_argument('--without-gms', dest='with_gms', action='store_const', const=False, default=None, help='Audit as non-GMS (WITH_GMS=false)')

    args = ap.parse_args(argv)
    ok = True
    if args.cmd == 'mtime-check':
        ok = cmd_mtime_check(args.dirs, fix=args.fix)
    elif args.cmd == 'blob-parity':
        ok = cmd_blob_parity(
            args.product_out, args.vendor_dir, args.gms_dir,
            strict_missing=not args.no_strict_missing,
            allow_missing=args.allow_missing,
            with_gms=args.with_gms,
        )
    elif args.cmd == 'elf-closure':
        ok = cmd_elf_closure(args.product_out, args.host_bin, args.vendor_img, args.allow_lib, args.allowlist_file)
    elif args.cmd == 'privapp-check':
        ok = cmd_privapp_check(args.product_out, args.host_bin, args.vendor_img, args.min_fw_perms)
    elif args.cmd == 'init-rc-check':
        ok = cmd_init_rc_check(args.product_out, args.host_bin, args.vendor_img)
    elif args.cmd == 'kmi-check':
        ok = cmd_kmi_check(
            args.product_out,
            host_bin=args.host_bin,
            boot_img=args.boot_img,
            vendor_dlkm_img=args.vendor_dlkm_img,
            allow_patch_drift=args.allow_patch_drift,
        )
    elif args.cmd == 'all':
        mtime_dirs = list(args.vendor_dir) + ([args.gms_dir] if args.gms_dir else [])
        if mtime_dirs:
            ok = cmd_mtime_check(mtime_dirs) and ok
            ok = cmd_blob_parity(
                args.product_out, args.vendor_dir, args.gms_dir,
                strict_missing=not args.no_strict_missing,
                allow_missing=args.allow_missing,
                with_gms=args.with_gms,
            ) and ok
        ok = cmd_elf_closure(args.product_out, args.host_bin, args.vendor_img, args.allow_lib, args.allowlist_file) and ok
        ok = cmd_privapp_check(args.product_out, args.host_bin, args.vendor_img, args.min_fw_perms) and ok
        if not args.skip_init_rc:
            ok = cmd_init_rc_check(args.product_out, args.host_bin, args.vendor_img) and ok
        if not args.skip_kmi_check:
            k_path, dlkm_dir, dlkm_img = _resolve_kmi_inputs(
                args.product_out, boot_img=args.boot_img, vendor_dlkm_img=args.vendor_dlkm_img,
            )
            if args.boot_img or args.vendor_dlkm_img or (k_path and (dlkm_dir or dlkm_img)):
                ok = cmd_kmi_check(
                    args.product_out,
                    host_bin=args.host_bin,
                    boot_img=args.boot_img,
                    vendor_dlkm_img=args.vendor_dlkm_img,
                    allow_patch_drift=args.allow_kmi_patch_drift,
                ) and ok

    print('IMAGE_AUDIT=OK' if ok else 'IMAGE_AUDIT=FAIL')
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
