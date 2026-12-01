#!/usr/bin/env python3
"""Antigravity PreToolUse deterministic guardrail hook for ExpressiveOS.

Reads Antigravity PreToolUse JSON on stdin and emits:
  {"decision": "allow" | "deny" | "ask" | "force_ask", "reason": "..."}

Uses quote-, heredoc-, subshell-, and operator-aware shell segmentation so
keywords inside read-only command arguments (e.g. `rg "npm test"`,
`git log --grep "fastboot flash"`, `echo "sed -i"`) never trigger false positives.
"""

from __future__ import annotations

import json
import os
import platform
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

PINNED_ROOT = Path("/Users/densond/Developer/ExpressiveOS").resolve()

ROOT_MUTATING_GIT_SUBCMDS = {
    "checkout", "switch", "reset", "rebase", "merge", "cherry-pick",
    "pull", "commit", "stash", "clean", "am", "apply", "revert",
    "restore", "rm", "mv",
}
PROTECTED_BRANCH_RE = re.compile(r"(?:^|[:/+])(main|master|expressiveos-2\.0)$")
PROTECTED_HEAD_REFS = {"refs/heads/main", "refs/heads/master", "refs/heads/expressiveos-2.0"}
WRAPPER_CMDS = {"env", "command", "nohup", "time", "nice", "sudo"}
SHELL_CONTROL_WORDS = {"!", "do", "then", "else"}
SHELL_CMDS = {"sh", "bash", "zsh", "dash"}
TIMEOUT_CMDS = {"timeout", "gtimeout"}
NPM_MUTATE_SUBCMDS = {
    "install", "i", "in", "ins", "inst", "insta", "instal",
    "add", "update", "up", "upgrade",
}
NPM_VAL_FLAGS = {"--prefix", "-C", "--workspace", "-w", "--userconfig", "--cache", "--registry"}
NPX_VAL_FLAGS = {"-p", "--package", "-c", "--call", "--userconfig", "--cache"}
FASTBOOT_VAL_FLAGS = {
    "-s", "-S", "-p", "-b", "-c", "--slot", "--base", "--kernel-offset",
    "--ramdisk-offset", "--tags-offset", "--pagesize", "--cmdline", "--dtb",
    "--dtb-offset", "--header-version", "--os-version", "--os-patch-level", "--fs-options",
}
ADB_VAL_FLAGS = {"-s", "-t", "-H", "-P", "-L"}
CF_WRANGLER_VAL_FLAGS = {"-c", "--config", "-e", "--env", "--cwd"}
GH_VAL_FLAGS = {"-R", "--repo"}
GIT_PUSH_VAL_FLAGS = {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}
PY_TEST_FILE_RE = re.compile(r"(?:^|/)(?:test_[^/]+|[^/]+[-_]test)\.py$")
SH_TEST_FILE_RE = re.compile(r"(?:^|/)[^/]+[-_]test\.sh$")
LINUX_ONLY_KIT_TEST_RE = re.compile(
    r"(?:^|/)expressiveos-cheetah/(?:tools/tests/[^/]+\.sh|sources/tests/run\.sh)$"
)
SECRET_FILE_RE = re.compile(
    r"(?:^|/)(?:keybox\.xml|custom\.pif\.prop|\.dev\.vars|\.env(?:\.[^/]+)?|"
    r"id_rsa|id_ed25519|.*\.(?:pk8|jks|keystore|p12))$",
    re.IGNORECASE,
)
LOCK_OR_PIN_FILE_RE = re.compile(
    r"(?:^|/)(?:package-lock\.json|expressiveos-cheetah/launcher/launcher\.conf)$"
)
SAFE_REDIR_PREFIXES = ("/dev/", "/tmp/", "/private/tmp/", ".reference/reports/")
ALARM_EXEC_RE = re.compile(r"\balarm\s*\(?\s*[1-9]\d*\s*\)?\b.*\bexec\b", re.DOTALL)


@dataclass
class Segment:
    tokens: List[str] = field(default_factory=list)
    redirs: List[Tuple[str, str]] = field(default_factory=list)
    subshell_open: int = 0
    subshell_close: int = 0


def tokenize_shell(cmdline: str) -> Tuple[List[Segment], bool]:
    """Split a shell command line into segments with unquoted tokens and file redirections."""
    segments: List[Segment] = []
    cur = Segment()
    buf: List[str] = []
    has_token = False
    i = 0
    n = len(cmdline)
    in_sq = False
    in_dq = False
    cmd_subst_depth = 0
    pending_redir: Optional[str] = None

    def flush_tok() -> None:
        nonlocal has_token, pending_redir
        if not has_token:
            return
        tok = "".join(buf)
        buf.clear()
        has_token = False
        if pending_redir is not None:
            cur.redirs.append((pending_redir, tok))
            pending_redir = None
        else:
            cur.tokens.append(tok)

    def flush_seg() -> None:
        nonlocal cur
        flush_tok()
        if cur.tokens or cur.redirs or cur.subshell_open or cur.subshell_close:
            segments.append(cur)
            cur = Segment()

    while i < n:
        ch = cmdline[i]
        nxt = cmdline[i + 1] if i + 1 < n else ""

        if in_sq:
            if ch == "'":
                in_sq = False
            else:
                buf.append(ch)
            i += 1
            continue

        if in_dq:
            if ch == "\\" and i + 1 < n:
                buf.append(cmdline[i + 1])
                i += 2
            elif ch == '"':
                in_dq = False
                i += 1
            else:
                buf.append(ch)
                i += 1
            continue

        if ch == "#":
            if not has_token:
                nl = cmdline.find("\n", i)
                if nl == -1:
                    break
                i = nl
                continue
            buf.append(ch)
            i += 1
            continue

        if ch == "$" and nxt == "'":
            has_token = True
            i += 2
            closed = False
            while i < n:
                c2 = cmdline[i]
                if c2 == "\\" and i + 1 < n:
                    buf.append(cmdline[i + 1])
                    i += 2
                elif c2 == "'":
                    closed = True
                    i += 1
                    break
                else:
                    buf.append(c2)
                    i += 1
            if not closed:
                return segments, False
            continue

        if ch == "$" and nxt == "(":
            cmd_subst_depth += 1
            has_token = True
            buf.append("$(")
            i += 2
            continue

        if ch == "'":
            in_sq = True
            has_token = True
            i += 1
            continue

        if ch == '"':
            in_dq = True
            has_token = True
            i += 1
            continue

        if ch == "\\" and i + 1 < n:
            if nxt == "\n":
                i += 2
                continue
            has_token = True
            buf.append(nxt)
            i += 2
            continue

        if ch in " \t\r":
            flush_tok()
            i += 1
            continue

        if ch in (";", "\n"):
            flush_seg()
            i += 1
            continue

        if ch == "&" and nxt == ">":
            flush_tok()
            if i + 2 < n and cmdline[i + 2] == ">":
                pending_redir = "&>>"
                i += 3
            else:
                pending_redir = "&>"
                i += 2
            continue

        if ch == "&" and nxt == "&":
            flush_seg()
            i += 2
            continue

        if ch == "|" and nxt in ("|", "&"):
            flush_seg()
            i += 2
            continue

        if ch == "|":
            flush_seg()
            i += 1
            continue

        if ch == "&" and not has_token and pending_redir is None:
            flush_seg()
            i += 1
            continue

        if ch == "(" and not has_token:
            flush_seg()
            cur.subshell_open += 1
            i += 1
            continue

        if ch == ")":
            if cmd_subst_depth > 0:
                cmd_subst_depth -= 1
                has_token = True
                buf.append(")")
                i += 1
                continue
            flush_seg()
            if segments:
                segments[-1].subshell_close += 1
            i += 1
            continue

        if ch == ">":
            fd_prefix = "".join(buf) if has_token and "".join(buf) in ("1", "2", "&") else None
            if fd_prefix is not None:
                buf.clear()
                has_token = False
            else:
                flush_tok()
            if nxt in (">", "|", "&"):
                op = (fd_prefix or "") + ch + nxt
                i += 2
            else:
                op = (fd_prefix or "") + ch
                i += 1
            if op.endswith("&"):
                while i < n and (cmdline[i].isdigit() or cmdline[i] == "-"):
                    i += 1
                continue
            pending_redir = op
            continue

        if ch == "<" and nxt == "<":
            flush_tok()
            i += 2
            if i < n and cmdline[i] == "<":
                i += 1
                continue
            if i < n and cmdline[i] == "-":
                i += 1
            while i < n and cmdline[i] in " \t":
                i += 1
            delim_buf: List[str] = []
            while i < n and cmdline[i] not in " \t\r\n;|&><":
                if cmdline[i] not in ("'", '"', "\\"):
                    delim_buf.append(cmdline[i])
                i += 1
            delim = "".join(delim_buf)
            if delim:
                nl_pos = cmdline.find("\n", i)
                if nl_pos != -1:
                    rest_of_line = cmdline[i:nl_pos]
                    rest_stripped = rest_of_line.lstrip(" \t")
                    sub_segs, _ = tokenize_shell(rest_of_line)
                    if sub_segs:
                        if rest_stripped.startswith(("|", "&&", "||", ";", "&")) and not rest_stripped.startswith("&>"):
                            flush_seg()
                            segments.extend(sub_segs)
                        else:
                            cur.tokens.extend(sub_segs[0].tokens)
                            cur.redirs.extend(sub_segs[0].redirs)
                            cur.subshell_open += sub_segs[0].subshell_open
                            cur.subshell_close += sub_segs[0].subshell_close
                            for extra in sub_segs[1:]:
                                flush_seg()
                                segments.append(extra)
                    j = nl_pos + 1
                    while j < n:
                        end_l = cmdline.find("\n", j)
                        if end_l == -1:
                            end_l = n
                        if cmdline[j:end_l].strip() == delim:
                            i = end_l + 1 if end_l < n else n
                            break
                        j = end_l + 1
                    else:
                        i = n
                    flush_seg()
                    continue
            continue

        has_token = True
        buf.append(ch)
        i += 1

    if in_sq or in_dq:
        return segments, False

    flush_seg()
    return segments, True


def unwrap_command(tokens: List[str]) -> Tuple[List[str], bool]:
    """Strip leading shell control words, env assignments, wrappers, and timeout watchdogs."""
    has_timeout = False
    idx = 0
    n = len(tokens)
    while idx < n:
        tok = tokens[idx]
        if tok in SHELL_CONTROL_WORDS:
            idx += 1
            continue
        if re.match(r"^[A-Za-z_]\w*=", tok):
            idx += 1
            continue
        base = os.path.basename(tok)
        if base in TIMEOUT_CMDS:
            has_timeout = True
            idx += 1
            while idx < n and tokens[idx].startswith("-"):
                flag = tokens[idx]
                idx += 1
                if flag in ("-k", "-s", "--kill-after", "--signal") and idx < n:
                    idx += 1
            if idx < n:
                idx += 1
            if idx < n and tokens[idx] == "--":
                idx += 1
            continue
        if base == "perl":
            j = idx + 1
            code_parts: List[str] = []
            while j < n and tokens[j].startswith("-"):
                fl = tokens[j]
                if fl == "--":
                    j += 1
                    break
                if fl in ("-e", "-E") and j + 1 < n:
                    code_parts.append(tokens[j + 1])
                    j += 2
                else:
                    j += 1
            if code_parts and ALARM_EXEC_RE.search(" ".join(code_parts)) and j < n:
                has_timeout = True
                idx = j
                continue
            break
        if base in WRAPPER_CMDS:
            idx += 1
            while idx < n and (tokens[idx].startswith("-") or re.match(r"^[A-Za-z_]\w*=", tokens[idx])):
                fl = tokens[idx]
                idx += 1
                if fl in ("-u", "-C", "-n") and idx < n:
                    idx += 1
            if idx < n and tokens[idx] == "--":
                idx += 1
            continue
        break
    return tokens[idx:], has_timeout


def parse_positionals(args: List[str], val_flags: set[str]) -> List[str]:
    pos: List[str] = []
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--":
            pos.extend(args[i + 1 :])
            break
        if a in val_flags and i + 1 < n:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        pos.append(a)
        i += 1
    return pos


def find_shell_c_script(args: List[str]) -> Optional[str]:
    """Return script string passed via `-c` (including combined flags like `-lc`, `-ec`)."""
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--" or not a.startswith("-") or a == "-":
            break
        if a == "-o" and i + 1 < n:
            i += 2
            continue
        if not a.startswith("--") and "c" in a[1:]:
            return args[i + 1] if i + 1 < n else None
        i += 1
    return None


def resolve_git_toplevel(target: Path) -> Optional[Path]:
    try:
        cur = target.resolve()
    except OSError:
        return None
    if cur.is_file():
        cur = cur.parent
    for cand in (cur, *cur.parents):
        if (cand / ".git").exists():
            return cand
    return None


def read_git_head_ref(toplevel: Optional[Path]) -> Optional[str]:
    if toplevel is None:
        return None
    dot_git = toplevel / ".git"
    try:
        if dot_git.is_file():
            txt = dot_git.read_text(encoding="utf-8", errors="ignore").strip()
            if txt.startswith("gitdir:"):
                gd = Path(txt.split(":", 1)[1].strip())
                git_dir = gd if gd.is_absolute() else (toplevel / gd).resolve()
            else:
                return None
        else:
            git_dir = dot_git
        head_txt = (git_dir / "HEAD").read_text(encoding="utf-8", errors="ignore").strip()
        if head_txt.startswith("ref:"):
            return head_txt.split(":", 1)[1].strip()
    except OSError:
        return None
    return None


def parse_git_invocation(tokens: List[str], eff_cwd: Path) -> Tuple[Path, Optional[str], List[str]]:
    target = eff_cwd
    i = 1
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "-C" and i + 1 < n:
            p = Path(os.path.expanduser(tokens[i + 1]))
            target = p if p.is_absolute() else (target / p)
            i += 2
            continue
        if tok.startswith("-C") and len(tok) > 2:
            p = Path(os.path.expanduser(tok[2:]))
            target = p if p.is_absolute() else (target / p)
            i += 1
            continue
        if tok.startswith("--work-tree="):
            p = Path(os.path.expanduser(tok.split("=", 1)[1]))
            target = p if p.is_absolute() else (target / p)
            i += 1
            continue
        if tok == "--work-tree" and i + 1 < n:
            p = Path(os.path.expanduser(tokens[i + 1]))
            target = p if p.is_absolute() else (target / p)
            i += 2
            continue
        if tok.startswith("--git-dir="):
            gd = Path(os.path.expanduser(tok.split("=", 1)[1]))
            gd = gd if gd.is_absolute() else (target / gd)
            if gd.name == ".git":
                target = gd.parent
            i += 1
            continue
        if tok == "--git-dir" and i + 1 < n:
            gd = Path(os.path.expanduser(tokens[i + 1]))
            gd = gd if gd.is_absolute() else (target / gd)
            if gd.name == ".git":
                target = gd.parent
            i += 2
            continue
        if tok in ("-c", "--namespace", "--super-prefix") and i + 1 < n:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        return target, tok, tokens[i + 1 :]
    return target, None, []


def parse_npm_positionals(args: List[str]) -> List[str]:
    pos: List[str] = []
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--":
            break
        if a in NPM_VAL_FLAGS and i + 1 < n:
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        pos.append(a)
        i += 1
    return pos


def is_linux_only_kit_test(tokens: List[str]) -> Optional[str]:
    if not tokens:
        return None
    raw0 = tokens[0]
    base = os.path.basename(raw0)
    if LINUX_ONLY_KIT_TEST_RE.search(raw0):
        return raw0
    if base in SHELL_CMDS:
        for a in tokens[1:]:
            if a.startswith("-") and not a.startswith("--") and "c" in a[1:]:
                break
            if not a.startswith("-") and LINUX_ONLY_KIT_TEST_RE.search(a):
                return a
    return None


def is_timeout_required_cmd(tokens: List[str]) -> Optional[str]:
    if not tokens:
        return None
    raw0 = tokens[0]
    base = os.path.basename(raw0)
    args = tokens[1:]
    if PY_TEST_FILE_RE.search(raw0) or SH_TEST_FILE_RE.search(raw0):
        return base
    if base in ("pytest", "py.test", "vitest", "ssh"):
        return base
    if base == "adb":
        pos = parse_positionals(args, ADB_VAL_FLAGS)
        if pos and pos[0] == "wait-for-device":
            return "adb wait-for-device"
    if base in ("python", "python3") or base.startswith("python3."):
        for i, a in enumerate(args):
            if a == "-m" and i + 1 < len(args) and args[i + 1] in ("unittest", "pytest"):
                return f"{base} -m {args[i + 1]}"
            if a == "-c":
                break
            if not a.startswith("-") and PY_TEST_FILE_RE.search(a):
                return f"{base} {os.path.basename(a)}"
    if base == "npm":
        sub_args = parse_npm_positionals(args)
        if sub_args and sub_args[0] in ("test", "t"):
            return "npm test"
        if len(sub_args) >= 2 and sub_args[0] == "run" and (
            sub_args[1] == "test" or sub_args[1].startswith("test:")
        ):
            return f"npm run {sub_args[1]}"
    if base == "npx":
        npx_pos = parse_positionals(args, NPX_VAL_FLAGS)
        if npx_pos and npx_pos[0] in ("vitest", "jest", "playwright"):
            return f"npx {npx_pos[0]}"
    if base == "node" and "--test" in args:
        return "node --test"
    if base in SHELL_CMDS:
        for a in args:
            if not a.startswith("-") and SH_TEST_FILE_RE.search(a):
                return f"{base} {os.path.basename(a)}"
            if a.startswith("-") and not a.startswith("--") and "c" in a[1:]:
                break
    if base in ("gradlew", "gradle"):
        for a in args:
            if not a.startswith("-") and ("Test" in a or a == "test" or a.endswith(":test")):
                return f"{base} {a}"
    if base in ("cargo", "go", "flutter", "dart"):
        for a in args:
            if not a.startswith("-"):
                if a == "test":
                    return f"{base} test"
                break
    return None


def _is_safe_redir_target(target: str) -> bool:
    if not target:
        return True
    for pref in SAFE_REDIR_PREFIXES:
        if target.startswith(pref) or f"/{pref}" in target:
            return True
    return False


def _has_short_flag(args: List[str], flag_char: str) -> bool:
    for a in args:
        if a == "--":
            break
        if a.startswith("-") and not a.startswith("--") and flag_char in a[1:]:
            return True
    return False


def evaluate_segments(
    segments: List[Segment], start_cwd: Path, inherited_timeout: bool = False
) -> Optional[Tuple[str, str]]:
    eff_cwd = start_cwd
    cwd_stack: List[Path] = []
    force_ask_hit: Optional[str] = None

    for seg in segments:
        for _ in range(seg.subshell_open):
            cwd_stack.append(eff_cwd)

        tokens, seg_timeout = unwrap_command(seg.tokens)
        has_timeout = inherited_timeout or seg_timeout

        if not tokens and seg.redirs:
            for op, target in seg.redirs:
                if op.startswith((">", "1>", "&>")) and not _is_safe_redir_target(target):
                    return (
                        "deny",
                        f"Blocked standalone shell file truncation (`{op} {target}`); use native `write_file` / `edit_file` instead.",
                    )

        if tokens:
            cmd = os.path.basename(tokens[0])
            args = tokens[1:]

            if cmd == "cd":
                dest = next((a for a in args if not a.startswith("-")), os.path.expanduser("~"))
                p = Path(os.path.expanduser(dest))
                eff_cwd = (p if p.is_absolute() else (eff_cwd / p)).resolve()
            else:
                if cmd in SHELL_CMDS:
                    inner_script = find_shell_c_script(args)
                    if inner_script is not None:
                        inner_segs, inner_ok = tokenize_shell(inner_script)
                        if not inner_ok:
                            fb = fallback_raw_check(inner_script)
                            if fb:
                                if fb[0] == "deny":
                                    return fb
                                force_ask_hit = force_ask_hit or fb[1]
                        else:
                            res = evaluate_segments(inner_segs, eff_cwd, inherited_timeout=has_timeout)
                            if res:
                                if res[0] == "deny":
                                    return res
                                force_ask_hit = force_ask_hit or res[1]

                # Block Linux-only kit bash tests locally on macOS (Bash 3.2 / BSD coreutils)
                if platform.system() == "Darwin":
                    linux_test = is_linux_only_kit_test(tokens)
                    if linux_test is not None:
                        return (
                            "deny",
                            f"`{linux_test}` requires GNU sed/stat + Bash 4+ mapfile + tmux/flock/runuser and fails on macOS. "
                            "Verify via GitHub Actions `kit-tests.yml` or on Linux (`voltage-build`).",
                        )

                # Block reading/exfiltrating secrets/keystores
                if cmd in ("cat", "head", "tail", "less", "more", "base64", "xxd", "hexdump", "strings", "curl"):
                    for a in args:
                        if not a.startswith("-") and SECRET_FILE_RE.search(a):
                            return ("deny", f"Blocked reading/exfiltrating sensitive credential or keybox file: {a}")

                # Block catastrophic rm -rf
                if cmd == "rm":
                    has_r = _has_short_flag(args, "r") or _has_short_flag(args, "R") or "--recursive" in args
                    has_f = _has_short_flag(args, "f") or "--force" in args
                    if has_r and has_f:
                        for a in args:
                            if a.startswith("-"):
                                continue
                            try:
                                rp = Path(os.path.expanduser(a))
                                resolved = (rp if rp.is_absolute() else (eff_cwd / rp)).resolve()
                            except OSError:
                                continue
                            home = Path.home().resolve()
                            if resolved in (Path("/"), home, home / "Developer", PINNED_ROOT):
                                return ("deny", f"Blocked catastrophic `rm -rf` targeting protected root path: {a}")

                # Consent-gated hardware / release / deploy commands
                if cmd == "fastboot":
                    pos = parse_positionals(args, FASTBOOT_VAL_FLAGS)
                    sub = pos[0] if pos else ""
                    if sub in ("flash", "update", "erase", "flashing", "oem", "boot", "format", "set_active"):
                        force_ask_hit = force_ask_hit or f"`fastboot {sub}` mutates connected hardware; requires explicit user confirmation."
                elif cmd == "adb":
                    pos = parse_positionals(args, ADB_VAL_FLAGS)
                    sub = pos[0] if pos else ""
                    if sub in ("sideload", "disable-verity", "enable-verity", "reboot-bootloader"):
                        force_ask_hit = force_ask_hit or f"`adb {sub}` modifies device state; requires explicit user confirmation."
                elif cmd == "dd":
                    for a in args:
                        if a.startswith("of=/dev/"):
                            return ("deny", f"Blocked direct raw block-device write via `dd {a}` on host.")
                elif cmd == "eos-pack.sh" and any(a in ("--upload", "--testers") for a in args):
                    force_ask_hit = force_ask_hit or "`eos-pack.sh --upload/--testers` publishes artifacts; requires Daryl's explicit go."
                elif cmd == "eos-ota.sh" and "--upload" in args:
                    force_ask_hit = force_ask_hit or "`eos-ota.sh --upload` uploads live OTA artifacts; requires Daryl's explicit go."
                elif cmd in ("server-cleanup", "server-cleanup.sh"):
                    force_ask_hit = force_ask_hit or "`server-cleanup` deletes server build artifacts; requires Daryl's explicit go."
                elif cmd == "eos-keys-move.sh" and "move" in args:
                    force_ask_hit = force_ask_hit or "`eos-keys-move.sh move` relocates signing keys; requires Daryl's explicit go."
                elif cmd in SHELL_CMDS and args:
                    script_arg = next((os.path.basename(a) for a in args if not a.startswith("-")), "")
                    if script_arg == "eos-pack.sh" and any(a in ("--upload", "--testers") for a in args):
                        force_ask_hit = force_ask_hit or "`eos-pack.sh --upload/--testers` requires Daryl's explicit go."
                    elif script_arg == "eos-ota.sh" and "--upload" in args:
                        force_ask_hit = force_ask_hit or "`eos-ota.sh --upload` requires Daryl's explicit go."
                    elif script_arg == "eos-keys-move.sh" and "move" in args:
                        force_ask_hit = force_ask_hit or "`eos-keys-move.sh move` requires Daryl's explicit go."

                if cmd in ("wrangler", "cf"):
                    pos = parse_positionals(args, CF_WRANGLER_VAL_FLAGS)
                    sub = pos[0] if pos else ""
                    if sub == "deploy":
                        force_ask_hit = force_ask_hit or f"`{cmd} deploy` pushes to live Cloudflare Workers; requires explicit confirmation."
                elif cmd == "npx":
                    npx_pos = parse_positionals(args, NPX_VAL_FLAGS)
                    if npx_pos and npx_pos[0] in ("wrangler", "cf"):
                        inner_pos = parse_positionals(npx_pos[1:], CF_WRANGLER_VAL_FLAGS)
                        if inner_pos and inner_pos[0] == "deploy":
                            force_ask_hit = force_ask_hit or f"`npx {npx_pos[0]} deploy` pushes to live Cloudflare Workers; requires explicit confirmation."
                elif cmd == "npm":
                    sub_args = parse_npm_positionals(args)
                    if sub_args and sub_args[0] in NPM_MUTATE_SUBCMDS:
                        force_ask_hit = force_ask_hit or (
                            f"`npm {sub_args[0]}` can drift unpinned 'beta' deps (@cloudflare/vite-plugin, cf) "
                            "and rewrite package-lock.json. Use `npm ci` for deterministic installs, or confirm."
                        )
                    elif len(sub_args) >= 2 and sub_args[0] == "run" and sub_args[1] == "deploy":
                        force_ask_hit = force_ask_hit or "`npm run deploy` pushes to live Cloudflare Workers; requires explicit confirmation."
                elif cmd == "gh":
                    gh_pos = parse_positionals(args, GH_VAL_FLAGS)
                    if len(gh_pos) >= 2 and gh_pos[0] == "pr" and gh_pos[1] == "merge":
                        force_ask_hit = force_ask_hit or "`gh pr merge` requires explicit user confirmation (never auto-merge PRs)."
                    elif len(gh_pos) >= 2 and gh_pos[0] == "pr" and gh_pos[1] == "create":
                        if "--draft" not in args and not _has_short_flag(args, "d"):
                            force_ask_hit = force_ask_hit or "`gh pr create` without `--draft` opens a ready-for-review PR; pass `--draft` first or confirm."

                # Git worktree, secret-staging, and protected-branch guards
                if cmd == "git":
                    git_target, sub, sub_args = parse_git_invocation(tokens, eff_cwd)
                    toplevel = resolve_git_toplevel(git_target)
                    is_pinned = toplevel == PINNED_ROOT

                    if sub in ("add", "commit") and any(SECRET_FILE_RE.search(a) for a in sub_args):
                        return ("deny", "Blocked staging/committing secret or keystore material (`keybox.xml`, `*.pk8`, `*.jks`, `.env`, etc.).")
                    if sub in ROOT_MUTATING_GIT_SUBCMDS and is_pinned:
                        return (
                            "deny",
                            f"Blocked `git {sub}` in pinned workspace root ({PINNED_ROOT}, branch evolution/kodiak-port). "
                            "Use a dedicated git worktree off `origin/main` instead.",
                        )
                    if sub == "branch" and is_pinned and any(
                        a in ("-d", "-D", "-m", "-M", "-f", "--delete", "--move", "--force") for a in sub_args
                    ):
                        return ("deny", f"Blocked mutating `git branch` in pinned workspace root ({PINNED_ROOT}).")
                    if sub == "reset" and "--hard" in sub_args:
                        force_ask_hit = force_ask_hit or "`git reset --hard` discards uncommitted changes; requires explicit confirmation."
                    if sub == "clean" and (_has_short_flag(sub_args, "f") or "--force" in sub_args):
                        force_ask_hit = force_ask_hit or "`git clean -f` permanently deletes untracked files; requires explicit confirmation."
                    if sub == "push":
                        pos_args = parse_positionals(sub_args, GIT_PUSH_VAL_FLAGS)
                        is_force = (
                            _has_short_flag(sub_args, "f")
                            or "--force" in sub_args
                            or any(a.startswith("--force-with-lease") for a in sub_args)
                            or any(a.startswith("+") for a in pos_args[1:])
                        )
                        targets_protected = any(PROTECTED_BRANCH_RE.search(a) for a in pos_args[1:]) or (
                            len(pos_args) == 1 and PROTECTED_BRANCH_RE.search(pos_args[0]) is not None
                        )
                        if not targets_protected and len(pos_args) <= 1:
                            head_ref = read_git_head_ref(toplevel)
                            if head_ref in PROTECTED_HEAD_REFS:
                                targets_protected = True
                        if is_force and targets_protected:
                            return ("deny", "Blocked force-push to protected branch (`main` / `expressiveos-2.0`).")
                        if targets_protected:
                            force_ask_hit = force_ask_hit or "Direct `git push` to protected branch (`main` / `expressiveos-2.0`) requires explicit confirmation."
                        elif is_force:
                            force_ask_hit = force_ask_hit or "Force `git push` rewrites remote history; requires explicit confirmation."

                # Rule 5: Mandatory outer process timeout watchdog for test/SSH/ADB-wait commands
                timed_cmd = is_timeout_required_cmd(tokens)
                if timed_cmd is not None and not has_timeout:
                    return (
                        "deny",
                        f"Rule 5 (Mandatory Test Timeouts): `{timed_cmd}` must be wrapped in an outer process "
                        "timeout watchdog, e.g. `perl -e 'alarm 60; exec @ARGV' -- ...` or `timeout 60 ...` "
                        "(flags like `--testTimeout` or `ConnectTimeout=` do not satisfy Rule 5).",
                    )

                # Native edit tool enforcement (exempt remote ssh / adb)
                if cmd not in ("ssh", "adb"):
                    if cmd == "sed" and (_has_short_flag(args, "i") or any(a.startswith("--in-place") for a in args)):
                        return ("deny", "Blocked in-place `sed -i` file mutation; use native `edit_file` instead.")
                    if cmd == "perl" and (_has_short_flag(args, "i") or any(a.startswith("-i") for a in args)):
                        return ("deny", "Blocked in-place `perl -i` file mutation; use native `edit_file` instead.")
                    if cmd in ("awk", "gawk") and "-i" in args:
                        i_idx = args.index("-i")
                        if i_idx + 1 < len(args) and args[i_idx + 1] == "inplace":
                            return ("deny", "Blocked in-place `awk -i inplace` file mutation; use native `edit_file` instead.")
                    if cmd in ("cat", "echo", "printf", ":") and seg.redirs:
                        for op, target in seg.redirs:
                            if op.startswith((">", "1>", "&>")) and not _is_safe_redir_target(target):
                                return (
                                    "deny",
                                    f"Blocked raw shell file overwrite (`{cmd} {op} {target}`); use native `write_file` / `edit_file` instead.",
                                )
                    if cmd == "tee":
                        for target in (a for a in args if not a.startswith("-")):
                            if not _is_safe_redir_target(target):
                                return (
                                    "deny",
                                    f"Blocked raw shell file overwrite (`tee {target}`); use native `write_file` / `edit_file` instead.",
                                )

        for _ in range(seg.subshell_close):
            if cwd_stack:
                eff_cwd = cwd_stack.pop()

    if force_ask_hit:
        return ("force_ask", force_ask_hit)
    return None


def fallback_raw_check(cmdline: str) -> Optional[Tuple[str, str]]:
    """Conservative fallback when shell quotes are unbalanced/unparseable."""
    if re.search(r"\bfastboot\b[^\n]*\b(?:flash|update|erase|flashing|oem)\b", cmdline):
        return ("force_ask", "Unparsed command contains `fastboot` mutation; requires explicit confirmation.")
    if re.search(r"\bdd\b[^\n]*\bof=/dev/", cmdline):
        return ("deny", "Unparsed command contains raw `dd of=/dev/...` write.")
    if re.search(r"\bgit\b[^\n]*\bpush\b[^\n]*(?:--force|-f)\b", cmdline):
        return ("force_ask", "Unparsed command contains force `git push`; requires explicit confirmation.")
    return None


def evaluate_file_tool(args: dict) -> Optional[Tuple[str, str]]:
    target = (
        args.get("Path")
        or args.get("TargetFile")
        or args.get("AbsolutePath")
        or args.get("path")
        or args.get("file_path")
        or ""
    )
    if not target:
        return None
    norm = target.replace("\\", "/")
    if SECRET_FILE_RE.search(norm):
        return ("deny", f"Blocked direct mutation of sensitive credential/keybox file `{target}`.")
    if LOCK_OR_PIN_FILE_RE.search(norm):
        return (
            "force_ask",
            f"Direct edit to lockfile or release pin `{target}` requires confirmation (prefer `npm ci` or reviewed pin update).",
        )
    return None


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return 0

    tool_call = payload.get("toolCall") or {}
    tool_name = tool_call.get("name", "")
    args = tool_call.get("args") or {}

    if tool_name in ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"):
        res = evaluate_file_tool(args)
        print(json.dumps({"decision": res[0], "reason": res[1]} if res else {"decision": "allow"}))
        return 0

    if tool_name != "run_command":
        print(json.dumps({"decision": "allow"}))
        return 0

    cmdline = args.get("CommandLine") or args.get("command") or ""
    if not cmdline.strip():
        print(json.dumps({"decision": "allow"}))
        return 0

    start_cwd = Path(payload.get("cwd") or os.getcwd()).resolve()
    segments, parse_ok = tokenize_shell(cmdline)
    res = evaluate_segments(segments, start_cwd) if parse_ok else fallback_raw_check(cmdline)

    print(json.dumps({"decision": res[0], "reason": res[1]} if res else {"decision": "allow"}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
