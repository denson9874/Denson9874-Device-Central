#!/usr/bin/env python3
"""Antigravity PreToolUse deterministic guardrail hook for ExpressiveOS.

Reads Antigravity PreToolUse JSON on stdin and emits:
  {"decision": "allow" | "deny" | "ask" | "force_ask", "reason": "..."}

Uses quote-, heredoc-, subshell-, and operator-aware shell segmentation so
keywords inside read-only command arguments (e.g. `rg "npm test"`,
`git log --grep "fastboot flash"`, `echo "sed -i"`) never trigger false positives.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional, Tuple

PINNED_ROOT = Path("/Users/densond/Developer/ExpressiveOS").resolve()
DEFAULT_COCKPIT_ROOT = Path("/Users/densond/Developer/eos-cockpit").resolve()
EOS_SCOPE_PREFIXES = (
    "eos-cockpit",
    "expressiveos",
    "expressivelauncher",
    "el-",
)

ROOT_MUTATING_GIT_SUBCMDS = {
    "add", "checkout", "switch", "reset", "rebase", "merge", "cherry-pick",
    "pull", "commit", "stash", "clean", "am", "apply", "revert",
    "restore", "rm", "mv",
}
PROTECTED_BRANCH_RE = re.compile(r"(?:^|[:/+])(main|master|expressiveos-2\.0)$")
PROTECTED_HEAD_REFS = {"refs/heads/main", "refs/heads/master", "refs/heads/expressiveos-2.0"}
WRAPPER_CMDS = {"env", "command", "nohup", "time", "nice", "sudo", "exec"}
SHELL_CONTROL_WORDS = {"!", "do", "then", "else", "if", "elif", "while", "until", "{"}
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
GH_PR_CREATE_VAL_FLAGS = {
    "-R", "--repo", "-t", "--title", "-b", "--body", "-F", "--body-file",
    "-B", "--base", "-H", "--head", "-a", "--assignee", "-l", "--label",
    "-m", "--milestone", "-p", "--project", "-r", "--reviewer", "-T", "--template",
}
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
SCORECARD_JSON_RE = re.compile(
    r"(?:^|/)[^/]*scorecard[^/]*\.json$",
    re.IGNORECASE,
)
INLINE_SCORECARD_RE = re.compile(
    r"[^\s'\"/]*scorecard[^\s'\"/]*\.json|\bcockpit_review\b.*\b(?:run_review|_write_scorecard_files)\b",
    re.IGNORECASE,
)
SAFE_REDIR_PREFIXES = ("/dev/", "/tmp/", "/private/tmp/", ".reference/reports/")
ALARM_EXEC_RE = re.compile(r"\balarm\s*\(?\s*[1-9]\d*\s*\)?\b.*\bexec\b", re.DOTALL)
MAX_EVAL_DEPTH = 8


@dataclass
class Segment:
    tokens: List[str] = field(default_factory=list)
    redirs: List[Tuple[str, str]] = field(default_factory=list)
    substs: List[str] = field(default_factory=list)
    subshell_open: int = 0
    subshell_close: int = 0


def _scan_paren_subst(cmdline: str, start: int) -> Tuple[str, int, bool]:
    """Scan `$(...)`, `<(...)`, or `>(...)` starting at index of opener prefix."""
    n = len(cmdline)
    i = start + 2
    depth = 1
    in_sq = False
    in_dq = False
    while i < n:
        ch = cmdline[i]
        nxt = cmdline[i + 1] if i + 1 < n else ""
        if in_sq:
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
                i += 1
                continue
            if ch == "$" and nxt == "(" and cmdline[i : i + 3] != "$((":
                depth += 1
                i += 2
                continue
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_sq = True
            i += 1
            continue
        if ch == '"':
            in_dq = True
            i += 1
            continue
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth -= 1
            if depth == 0:
                return cmdline[start + 2 : i], i + 1, True
            i += 1
            continue
        i += 1
    return "", n, False


def _scan_backtick(cmdline: str, start: int) -> Tuple[str, int, bool]:
    """Scan backtick command substitution starting at opening backtick."""
    n = len(cmdline)
    i = start + 1
    inner: List[str] = []
    while i < n:
        ch = cmdline[i]
        if ch == "\\" and i + 1 < n:
            nxt = cmdline[i + 1]
            if nxt in ("$", "`", "\\", '"'):
                inner.append(nxt)
                i += 2
                continue
        if ch == "`":
            return "".join(inner), i + 1, True
        inner.append(ch)
        i += 1
    return "", n, False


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
        if cur.tokens or cur.redirs or cur.substs or cur.subshell_open or cur.subshell_close:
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
            elif ch == "$" and nxt == "(" and cmdline[i : i + 3] != "$((":
                inner, next_i, ok = _scan_paren_subst(cmdline, i)
                if not ok:
                    return segments, False
                cur.substs.append(inner)
                buf.append(cmdline[i:next_i])
                i = next_i
            elif ch == "`":
                inner, next_i, ok = _scan_backtick(cmdline, i)
                if not ok:
                    return segments, False
                cur.substs.append(inner)
                buf.append(cmdline[i:next_i])
                i = next_i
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

        if ch == "$" and nxt == "(" and cmdline[i : i + 3] != "$((":
            inner, next_i, ok = _scan_paren_subst(cmdline, i)
            if not ok:
                return segments, False
            has_token = True
            cur.substs.append(inner)
            buf.append(cmdline[i:next_i])
            i = next_i
            continue

        if ch in ("<", ">") and nxt == "(":
            inner, next_i, ok = _scan_paren_subst(cmdline, i)
            if not ok:
                return segments, False
            has_token = True
            cur.substs.append(inner)
            buf.append(cmdline[i:next_i])
            i = next_i
            continue

        if ch == "`":
            inner, next_i, ok = _scan_backtick(cmdline, i)
            if not ok:
                return segments, False
            has_token = True
            cur.substs.append(inner)
            buf.append(cmdline[i:next_i])
            i = next_i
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
                            cur.substs.extend(sub_segs[0].substs)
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

        if ch == "<":
            fd_prefix = "".join(buf) if has_token and "".join(buf) == "0" else None
            if fd_prefix is not None:
                buf.clear()
                has_token = False
            else:
                flush_tok()
            if nxt in ("&", ">"):
                op = (fd_prefix or "") + ch + nxt
                i += 2
                if op.endswith("&"):
                    while i < n and (cmdline[i].isdigit() or cmdline[i] == "-"):
                        i += 1
                    continue
                pending_redir = op
            else:
                op = (fd_prefix or "") + ch
                i += 1
                pending_redir = op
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
                if fl == "--":
                    idx += 1
                    break
                idx += 1
                if (fl in ("-u", "-C", "-n") or (base == "exec" and fl == "-a")) and idx < n:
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


def _resolve_git_dirs(toplevel: Optional[Path]) -> Optional[Tuple[Path, Path]]:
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
        elif dot_git.is_dir():
            git_dir = dot_git
        else:
            return None
        commondir_file = git_dir / "commondir"
        if commondir_file.is_file():
            rel = commondir_file.read_text(encoding="utf-8", errors="ignore").strip()
            common_dir = (Path(rel) if Path(rel).is_absolute() else (git_dir / rel)).resolve()
        else:
            common_dir = git_dir
        return git_dir, common_dir
    except OSError:
        return None


def read_git_head_ref(toplevel: Optional[Path]) -> Optional[str]:
    dirs = _resolve_git_dirs(toplevel)
    if dirs is None:
        return None
    git_dir, _ = dirs
    try:
        head_txt = (git_dir / "HEAD").read_text(encoding="utf-8", errors="ignore").strip()
        if head_txt.startswith("ref:"):
            return head_txt.split(":", 1)[1].strip()
    except OSError:
        return None
    return None


def read_git_head_sha(toplevel: Optional[Path]) -> Optional[str]:
    dirs = _resolve_git_dirs(toplevel)
    if dirs is None or toplevel is None:
        return None
    git_dir, common_dir = dirs
    try:
        head_txt = (git_dir / "HEAD").read_text(encoding="utf-8", errors="ignore").strip()
        if re.fullmatch(r"[0-9a-fA-F]{40}", head_txt):
            return head_txt.lower()
        if head_txt.startswith("ref:"):
            ref_name = head_txt.split(":", 1)[1].strip()
            for base in (git_dir, common_dir):
                ref_file = base / ref_name
                if ref_file.is_file():
                    val = ref_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if re.fullmatch(r"[0-9a-fA-F]{40}", val):
                        return val.lower()
            packed = common_dir / "packed-refs"
            if packed.is_file():
                for line in packed.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if not line or line.startswith(("#", "^")):
                        continue
                    parts = line.split()
                    if len(parts) == 2 and parts[1] == ref_name and re.fullmatch(r"[0-9a-fA-F]{40}", parts[0]):
                        return parts[0].lower()
    except OSError:
        pass
    try:
        out = subprocess.run(
            ["git", "-C", str(toplevel), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        cand = out.stdout.strip()
        if out.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{40}", cand):
            return cand.lower()
    except Exception:
        return None
    return None


def _read_origin_repo_slug(toplevel: Optional[Path]) -> Optional[str]:
    if toplevel is None:
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(toplevel), "config", "--get", "remote.origin.url"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        url = out.stdout.strip()
        m = re.search(r"github\.com[:/]([^/]+/[^/\s]+?)(?:\.git)?$", url, re.IGNORECASE)
        if m:
            slug = m.group(1).lower()
            if slug == "denson9874/expressiveos":
                return "denson9874/denson9874-device-central"
            return slug
    except Exception:
        return None
    return None


def _extract_gh_match_head_commit(args: List[str], env_vars: dict[str, str]) -> Optional[str]:
    i = 0
    n = len(args)
    while i < n:
        a = _expand_shell_vars(args[i], env_vars)
        if a == "--match-head-commit" and i + 1 < n:
            return _expand_shell_vars(args[i + 1], env_vars).strip().lower()
        if a.startswith("--match-head-commit="):
            return a.split("=", 1)[1].strip().lower()
        i += 1
    return None


def _extract_gh_target_repo(args: List[str], env_vars: dict[str, str]) -> Optional[str]:
    i = 0
    n = len(args)
    while i < n:
        a = _expand_shell_vars(args[i], env_vars)
        if a in ("-R", "--repo") and i + 1 < n:
            slug = _expand_shell_vars(args[i + 1], env_vars).strip().lower().removesuffix(".git")
            return "denson9874/denson9874-device-central" if slug == "denson9874/expressiveos" else slug
        if a.startswith("--repo="):
            slug = a.split("=", 1)[1].strip().lower().removesuffix(".git")
            return "denson9874/denson9874-device-central" if slug == "denson9874/expressiveos" else slug
        m = re.search(r"github\.com/([^/]+/[^/]+)/pull/\d+", a, re.IGNORECASE)
        if m:
            slug = m.group(1).lower()
            return "denson9874/denson9874-device-central" if slug == "denson9874/expressiveos" else slug
        i += 1
    return None


def verify_merge_scorecard(
    toplevel: Optional[Path],
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
    active_harness: str = "antigravity",
) -> Tuple[bool, str]:
    del cockpit_root
    if toplevel is None:
        return False, "No git repository detected for `gh pr merge` scorecard verification."
    head_sha = read_git_head_sha(toplevel)
    if not head_sha:
        return False, f"Unable to resolve HEAD commit SHA in {toplevel}."

    card_path = toplevel / ".reference" / "reports" / "latest-scorecard.json"
    if not card_path.is_file():
        return False, f"Missing two-model verification scorecard (`latest-scorecard.json`) in {toplevel} for HEAD {head_sha[:12]}."

    try:
        data = json.loads(card_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"Malformed `latest-scorecard.json` ({exc})."

    if data.get("verdict") != "GO":
        return False, f"Scorecard verdict is `{data.get('verdict')}` (expected `GO`)."
    if data.get("dirty") is not False:
        return False, "Scorecard was generated on a dirty working tree (`dirty != false`)."
    card_sha = str(data.get("head_sha") or "").strip().lower()
    if card_sha != head_sha:
        return False, f"Scorecard SHA `{card_sha[:12]}` does not match current HEAD `{head_sha[:12]}`."
    reviewer = str(data.get("reviewer_harness") or "").strip().lower()
    if not reviewer or reviewer == active_harness.strip().lower():
        return False, f"Scorecard requires an independent opposite-harness reviewer (got `{reviewer or 'none'}`)."
    return True, "ok"


def _expand_shell_vars(val: str, env_vars: dict[str, str]) -> str:
    """Expand `$VAR` and `${VAR}` using tracked shell assignments (and os.environ fallback)."""
    def repl(m: re.Match[str]) -> str:
        name = m.group(1) or m.group(2)
        if name in env_vars:
            return env_vars[name]
        if name in os.environ:
            return os.environ[name]
        return m.group(0)

    return re.sub(r"\$\{([A-Za-z_]\w*)\}|\$([A-Za-z_]\w*)", repl, val)


def parse_git_invocation(
    tokens: List[str], eff_cwd: Path, env_vars: Optional[dict[str, str]] = None
) -> Tuple[Optional[Path], Optional[str], List[str]]:
    vars_map = env_vars or {}
    target: Optional[Path] = eff_cwd
    i = 1
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "-C" and i + 1 < n:
            raw = _expand_shell_vars(tokens[i + 1], vars_map)
            if "$" in raw:
                target = None
            else:
                p = Path(os.path.expanduser(raw))
                target = p if p.is_absolute() else ((target or eff_cwd) / p)
            i += 2
            continue
        if tok.startswith("-C") and len(tok) > 2:
            raw = _expand_shell_vars(tok[2:], vars_map)
            if "$" in raw:
                target = None
            else:
                p = Path(os.path.expanduser(raw))
                target = p if p.is_absolute() else ((target or eff_cwd) / p)
            i += 1
            continue
        if tok.startswith("--work-tree="):
            raw = _expand_shell_vars(tok.split("=", 1)[1], vars_map)
            if "$" in raw:
                target = None
            else:
                p = Path(os.path.expanduser(raw))
                target = p if p.is_absolute() else ((target or eff_cwd) / p)
            i += 1
            continue
        if tok == "--work-tree" and i + 1 < n:
            raw = _expand_shell_vars(tokens[i + 1], vars_map)
            if "$" in raw:
                target = None
            else:
                p = Path(os.path.expanduser(raw))
                target = p if p.is_absolute() else ((target or eff_cwd) / p)
            i += 2
            continue
        if tok.startswith("--git-dir="):
            raw = _expand_shell_vars(tok.split("=", 1)[1], vars_map)
            if "$" in raw:
                target = None
            else:
                gd = Path(os.path.expanduser(raw))
                gd = gd if gd.is_absolute() else ((target or eff_cwd) / gd)
                if gd.name == ".git":
                    target = gd.parent
            i += 1
            continue
        if tok == "--git-dir" and i + 1 < n:
            raw = _expand_shell_vars(tokens[i + 1], vars_map)
            if "$" in raw:
                target = None
            else:
                gd = Path(os.path.expanduser(raw))
                gd = gd if gd.is_absolute() else ((target or eff_cwd) / gd)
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


def _extract_shell_script_arg(args: List[str]) -> Optional[str]:
    """Return the first script path argument passed to sh/bash/zsh/dash (skipping options like `-o pipefail`)."""
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--":
            return args[i + 1] if i + 1 < n else None
        if a in ("-o", "+o") and i + 1 < n:
            i += 2
            continue
        if a.startswith("-") and a != "-":
            if not a.startswith("--") and "c" in a[1:]:
                return None
            i += 1
            continue
        if a.startswith("+") and len(a) > 1:
            i += 1
            continue
        return a
    return None


def _arg_targets_secret(cmd: str, arg: str) -> bool:
    """Detect secret/keystore filenames across direct args and curl `@file`/`field=@file`/`-Tfile` forms."""
    if not arg:
        return False
    if not arg.startswith("-") and SECRET_FILE_RE.search(arg):
        return True
    if cmd == "curl":
        candidates: List[str] = []
        if arg.startswith(("-d", "-F", "-T", "-K", "-E")) and len(arg) > 2:
            candidates.append(arg[2:])
        if "=" in arg:
            candidates.append(arg.split("=", 1)[1])
        if arg.startswith(("@", "<")):
            candidates.append(arg[1:])
        for cand in candidates:
            cleaned = cand.lstrip("@<")
            if ";" in cleaned:
                cleaned = cleaned.split(";", 1)[0]
            if cleaned and SECRET_FILE_RE.search(cleaned):
                return True
    return False


def _perl_has_inplace(args: List[str]) -> bool:
    """Return True if perl options (before `--` or script arg) include `-i`."""
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--" or not a.startswith("-") or a == "-":
            break
        if a in ("-e", "-E", "-I", "-M", "-m") and i + 1 < n:
            i += 2
            continue
        if a.startswith("-i"):
            return True
        if not a.startswith("--"):
            flags = a[1:]
            # Stop checking bundled chars at option-taking flags (`e`, `E`, `I`, `M`, `m`, `x`)
            for idx_c, ch_f in enumerate(flags):
                if ch_f == "i":
                    return True
                if ch_f in ("e", "E", "I", "M", "m", "x"):
                    if idx_c == len(flags) - 1 and i + 1 < n:
                        i += 1
                    break
        i += 1
    return False


def _has_flag_skipping_vals(args: List[str], long_flag: str, short_char: str, val_flags: set[str]) -> bool:
    """Check whether long_flag or short_char is present as a real flag (not a value of val_flags)."""
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--":
            break
        if a == long_flag:
            return True
        if a in val_flags and i + 1 < n:
            i += 2
            continue
        if a.startswith("-") and not a.startswith("--") and short_char in a[1:]:
            return True
        i += 1
    return False


def is_linux_only_kit_test(tokens: List[str]) -> Optional[str]:
    if not tokens:
        return None
    raw0 = tokens[0]
    base = os.path.basename(raw0)
    if LINUX_ONLY_KIT_TEST_RE.search(raw0):
        return raw0
    if base in SHELL_CMDS:
        script_arg = _extract_shell_script_arg(tokens[1:])
        if script_arg and LINUX_ONLY_KIT_TEST_RE.search(script_arg):
            return script_arg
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
        i = 0
        while i < len(args):
            a = args[i]
            if a == "--":
                if i + 1 < len(args) and PY_TEST_FILE_RE.search(args[i + 1]):
                    return f"{base} {os.path.basename(args[i + 1])}"
                break
            if a == "-m" and i + 1 < len(args):
                if args[i + 1] in ("unittest", "pytest"):
                    return f"{base} -m {args[i + 1]}"
                break
            if a.startswith("-m") and len(a) > 2:
                if a[2:] in ("unittest", "pytest"):
                    return f"{base} -m {a[2:]}"
                break
            if a == "-c" or (a.startswith("-") and not a.startswith("--") and "c" in a[1:]):
                break
            if a in ("-W", "-X", "--check-hash-based-pycs") and i + 1 < len(args):
                i += 2
                continue
            if a.startswith("-"):
                i += 1
                continue
            if PY_TEST_FILE_RE.search(a):
                return f"{base} {os.path.basename(a)}"
            break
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
        script_arg = _extract_shell_script_arg(args)
        if script_arg and SH_TEST_FILE_RE.search(script_arg):
            return f"{base} {os.path.basename(script_arg)}"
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


def _is_safe_redir_target(target: str, eff_cwd: Path) -> bool:
    if not target:
        return True
    if SCORECARD_JSON_RE.search(target.replace("\\", "/")):
        return False
    if target.startswith("/dev/"):
        return os.path.normpath(target).startswith("/dev/")
    try:
        p = Path(os.path.expanduser(target))
        resolved = (p if p.is_absolute() else (eff_cwd / p)).resolve()
    except OSError:
        return False
    r_str = str(resolved)
    if SCORECARD_JSON_RE.search(r_str.replace("\\", "/")):
        return False
    if r_str.startswith(("/dev/", "/tmp/", "/private/tmp/")):
        return True
    if "/.reference/reports/" in r_str or r_str.endswith("/.reference/reports"):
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
    segments: List[Segment],
    start_cwd: Path,
    inherited_timeout: bool = False,
    depth: int = 0,
    initial_env: Optional[dict[str, str]] = None,
    active_harness: str = "antigravity",
    cockpit_root: Path = DEFAULT_COCKPIT_ROOT,
) -> Optional[Tuple[str, str]]:
    if depth > MAX_EVAL_DEPTH:
        return None
    eff_cwd = start_cwd
    env_vars: dict[str, str] = dict(initial_env) if initial_env else {}
    cwd_stack: List[Tuple[Path, dict[str, str]]] = []
    force_ask_hit: Optional[str] = None

    for seg in segments:
        for _ in range(seg.subshell_open):
            cwd_stack.append((eff_cwd, env_vars.copy()))

        tokens, seg_timeout = unwrap_command(seg.tokens)
        has_timeout = inherited_timeout or seg_timeout
        cmd_env = dict(env_vars)
        if tokens:
            for raw_tok in seg.tokens:
                if raw_tok == tokens[0]:
                    break
                if re.match(r"^[A-Za-z_]\w*=", raw_tok):
                    k, v = raw_tok.split("=", 1)
                    cmd_env[k] = _expand_shell_vars(v, env_vars)

        if not tokens and seg.tokens:
            for raw_tok in seg.tokens:
                if re.match(r"^[A-Za-z_]\w*=", raw_tok):
                    k, v = raw_tok.split("=", 1)
                    env_vars[k] = _expand_shell_vars(v, env_vars)

        for sub_cmd in seg.substs:
            sub_segs, sub_ok = tokenize_shell(sub_cmd)
            if not sub_ok:
                fb = fallback_raw_check(sub_cmd)
                if fb:
                    if fb[0] == "deny":
                        return fb
                    force_ask_hit = force_ask_hit or fb[1]
            else:
                res = evaluate_segments(
                    sub_segs,
                    eff_cwd,
                    inherited_timeout=has_timeout,
                    depth=depth + 1,
                    initial_env=env_vars,
                    active_harness=active_harness,
                    cockpit_root=cockpit_root,
                )
                if res:
                    if res[0] == "deny":
                        return res
                    force_ask_hit = force_ask_hit or res[1]

        for op, target in seg.redirs:
            if op.startswith((">", "1>", "&>", "<>")) and SCORECARD_JSON_RE.search(target.replace("\\", "/")):
                return (
                    "deny",
                    f"Blocked shell redirection targeting verification scorecard (`{op} {target}`); run `cockpit-review.sh` instead.",
                )

        if not tokens and seg.redirs:
            for op, target in seg.redirs:
                if op.startswith((">", "1>", "&>")) and not _is_safe_redir_target(target, eff_cwd):
                    return (
                        "deny",
                        f"Blocked standalone shell file truncation (`{op} {target}`); use native `write_file` / `edit_file` instead.",
                    )

        if tokens:
            cmd = os.path.basename(tokens[0])
            args = tokens[1:]

            if cmd == "cd":
                dest_raw = next((a for a in args if not a.startswith("-")), os.path.expanduser("~"))
                dest = _expand_shell_vars(dest_raw, env_vars)
                if "$" not in dest:
                    p = Path(os.path.expanduser(dest))
                    eff_cwd = (p if p.is_absolute() else (eff_cwd / p)).resolve()
            elif cmd == "export":
                for a in args:
                    if re.match(r"^[A-Za-z_]\w*=", a):
                        k, v = a.split("=", 1)
                        env_vars[k] = _expand_shell_vars(v, env_vars)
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
                            res = evaluate_segments(
                                inner_segs,
                                eff_cwd,
                                inherited_timeout=has_timeout,
                                depth=depth + 1,
                                initial_env=env_vars,
                                active_harness=active_harness,
                                cockpit_root=cockpit_root,
                            )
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
                        if _arg_targets_secret(cmd, a):
                            return ("deny", f"Blocked reading/exfiltrating sensitive credential or keybox file: {a}")
                    for op, target in seg.redirs:
                        if op in ("<", "0<", "<>") and SECRET_FILE_RE.search(target):
                            return ("deny", f"Blocked reading/exfiltrating sensitive credential or keybox file: {target}")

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
                    last_serial = cmd_env.get("ANDROID_SERIAL", "")
                    i = 0
                    while i < len(args):
                        if args[i] == "-s" and i + 1 < len(args):
                            last_serial = args[i + 1]
                            i += 2
                            continue
                        if args[i].startswith("-s") and len(args[i]) > 2:
                            last_serial = args[i][2:]
                        i += 1
                    is_emulator = last_serial.startswith("emulator-")
                    shell_cmd = " ".join(pos[1:]) if sub == "shell" else ""
                    is_shell_reboot = bool(
                        shell_cmd
                        and re.search(
                            r"(?:^|[;&|]\s*)(?:/system/bin/)?(?:reboot\b|svc\s+power\s+reboot\b|setprop\s+sys\.powerctl\b)",
                            shell_cmd,
                        )
                    )
                    if sub in ("sideload", "disable-verity", "enable-verity", "reboot-bootloader"):
                        force_ask_hit = force_ask_hit or f"`adb {sub}` modifies device state; requires explicit user confirmation."
                    elif (sub == "reboot" or is_shell_reboot) and not is_emulator:
                        force_ask_hit = force_ask_hit or "`adb reboot` reboots a physical device; confirm user consent and attach `eos-flash-monitor.sh watch-boot` for live logcat capture."
                elif cmd == "dd":
                    for a in args:
                        if a.startswith("of=/dev/"):
                            return ("deny", f"Blocked direct raw block-device write via `dd {a}` on host.")
                elif cmd == "eos-pack.sh" and any(a in ("--upload", "--testers") for a in args):
                    force_ask_hit = force_ask_hit or "`eos-pack.sh --upload/--testers` publishes artifacts; requires Daryl's explicit go."
                elif cmd == "expressiveos-pack" and any(a in ("release", "testers") for a in args):
                    force_ask_hit = force_ask_hit or "`expressiveos-pack release/testers` publishes artifacts; requires Daryl's explicit go."
                elif cmd == "eos-ota.sh" and "--upload" in args:
                    force_ask_hit = force_ask_hit or "`eos-ota.sh --upload` uploads live OTA artifacts; requires Daryl's explicit go."
                elif cmd in ("server-cleanup", "server-cleanup.sh"):
                    force_ask_hit = force_ask_hit or "`server-cleanup` deletes server build artifacts; requires Daryl's explicit go."
                elif cmd == "eos-keys-move.sh" and "move" in args:
                    force_ask_hit = force_ask_hit or "`eos-keys-move.sh move` relocates signing keys; requires Daryl's explicit go."
                elif cmd in ("eos-cockpit.sh", "eos_cockpit_lib.py") and "disk-reclaim" in args:
                    force_ask_hit = force_ask_hit or "`eos-cockpit.sh disk-reclaim` deletes local disk groups; requires Daryl's explicit go."
                elif (cmd in ("python", "python3") or cmd.startswith("python3.")) and any(
                    os.path.basename(a) == "eos_cockpit_lib.py" for a in args
                ) and "disk-reclaim" in args:
                    force_ask_hit = force_ask_hit or "`eos_cockpit_lib.py disk-reclaim` deletes local disk groups; requires Daryl's explicit go."
                elif cmd in SHELL_CMDS and args:
                    raw_script = _extract_shell_script_arg(args)
                    script_arg = os.path.basename(raw_script) if raw_script else ""
                    if script_arg == "eos-pack.sh" and any(a in ("--upload", "--testers") for a in args):
                        force_ask_hit = force_ask_hit or "`eos-pack.sh --upload/--testers` requires Daryl's explicit go."
                    elif script_arg == "eos-ota.sh" and "--upload" in args:
                        force_ask_hit = force_ask_hit or "`eos-ota.sh --upload` requires Daryl's explicit go."
                    elif script_arg in ("server-cleanup", "server-cleanup.sh"):
                        force_ask_hit = force_ask_hit or "`server-cleanup` deletes server build artifacts; requires Daryl's explicit go."
                    elif script_arg == "eos-keys-move.sh" and "move" in args:
                        force_ask_hit = force_ask_hit or "`eos-keys-move.sh move` requires Daryl's explicit go."
                    elif script_arg == "eos-cockpit.sh" and "disk-reclaim" in args:
                        force_ask_hit = force_ask_hit or "`eos-cockpit.sh disk-reclaim` deletes local disk groups; requires Daryl's explicit go."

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
                        expanded_args = [_expand_shell_vars(a, env_vars) for a in args]
                        if "--admin" in expanded_args:
                            return ("deny", "Blocked `gh pr merge --admin`: bypassing branch protection is prohibited.")
                        targets_ota = "expressiveos_ota" in str(eff_cwd).lower() or any(
                            "expressiveos_ota" in a.lower() for a in expanded_args
                        )
                        if targets_ota:
                            force_ask_hit = (
                                force_ask_hit
                                or "`gh pr merge` on `expressiveos_ota` publishes live OTA feeds; requires Daryl's explicit go."
                            )
                        else:
                            toplevel = resolve_git_toplevel(eff_cwd)
                            explicit_repo = _extract_gh_target_repo(args, env_vars)
                            if explicit_repo is not None:
                                local_slug = _read_origin_repo_slug(toplevel)
                                if not local_slug or explicit_repo != local_slug:
                                    return (
                                        "deny",
                                        f"Blocked cross-repository `gh pr merge` targeting `{explicit_repo}` from `{toplevel}`; "
                                        "cd into the target repository checkout with its own verified HEAD scorecard first.",
                                    )
                            ok_card, card_msg = verify_merge_scorecard(
                                toplevel, cockpit_root=cockpit_root, active_harness=active_harness
                            )
                            if not ok_card:
                                return ("deny", f"Blocked `gh pr merge`: {card_msg} Run `cockpit-review.sh` first.")
                            expected_sha = read_git_head_sha(toplevel) or ""
                            match_sha = _extract_gh_match_head_commit(args, env_vars)
                            if not match_sha or match_sha != expected_sha:
                                return (
                                    "deny",
                                    f"Blocked `gh pr merge`: pass `--match-head-commit {expected_sha}` so GitHub binds the merge atomically to the reviewed commit.",
                                )
                    elif len(gh_pos) >= 2 and gh_pos[0] == "pr" and gh_pos[1] == "create":
                        if not _has_flag_skipping_vals(args, "--draft", "d", GH_PR_CREATE_VAL_FLAGS):
                            force_ask_hit = force_ask_hit or "`gh pr create` without `--draft` opens a ready-for-review PR; pass `--draft` first or confirm."
                        else:
                            force_ask_hit = force_ask_hit or "Confirm independent adversarial validation via local MLX PR-Agent (`eos-pr-review` / `cockpit-review.sh`, `VERDICT: GO`) completed before opening this PR."

                # Git worktree, secret-staging, and protected-branch guards
                if cmd == "git":
                    git_target, sub, sub_args = parse_git_invocation(tokens, eff_cwd, env_vars)
                    toplevel = resolve_git_toplevel(git_target) if git_target is not None else None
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
                    if sub == "commit":
                        head_ref = read_git_head_ref(toplevel)
                        if head_ref in PROTECTED_HEAD_REFS:
                            return (
                                "deny",
                                f"Blocked direct `git commit` on protected branch `{head_ref}`. "
                                "Create a topic branch (`fix/...`, `chore/...`, `eos/...`) first.",
                            )
                    if sub == "commit" and toplevel is not None and toplevel.name in ("manifest", "manifests", "android"):
                        force_ask_hit = force_ask_hit or (
                            "Committing to ROM manifest requires prior independent adversarial validation via local MLX PR-Agent (`eos-pr-review` / `cockpit-review.sh`, `VERDICT: GO`). Confirm."
                        )
                    if sub == "reset" and "--hard" in sub_args:
                        force_ask_hit = force_ask_hit or "`git reset --hard` discards uncommitted changes; requires explicit confirmation."
                    if sub == "clean" and (_has_short_flag(sub_args, "f") or "--force" in sub_args):
                        force_ask_hit = force_ask_hit or "`git clean -f` permanently deletes untracked files; requires explicit confirmation."
                    if sub == "push":
                        pos_args = parse_positionals(sub_args, GIT_PUSH_VAL_FLAGS)
                        refspecs = pos_args[1:]
                        is_force = (
                            _has_short_flag(sub_args, "f")
                            or "--force" in sub_args
                            or any(a.startswith("--force-with-lease") for a in sub_args)
                            or any(a.startswith("+") for a in refspecs)
                        )
                        targets_protected = any(PROTECTED_BRANCH_RE.search(a) for a in refspecs) or (
                            len(pos_args) == 1 and PROTECTED_BRANCH_RE.search(pos_args[0]) is not None
                        )
                        if not targets_protected:
                            pushes_head = len(pos_args) <= 1 or any(a in ("HEAD", "+HEAD") for a in refspecs)
                            if pushes_head:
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
                    if cmd == "perl" and _perl_has_inplace(args):
                        return ("deny", "Blocked in-place `perl -i` file mutation; use native `edit_file` instead.")
                    if cmd in ("awk", "gawk") and "-i" in args:
                        i_idx = args.index("-i")
                        if i_idx + 1 < len(args) and args[i_idx + 1] == "inplace":
                            return ("deny", "Blocked in-place `awk -i inplace` file mutation; use native `edit_file` instead.")
                    if cmd in ("cat", "echo", "printf", ":") and seg.redirs:
                        for op, target in seg.redirs:
                            if op.startswith((">", "1>", "&>")) and not _is_safe_redir_target(target, eff_cwd):
                                return (
                                    "deny",
                                    f"Blocked raw shell file overwrite (`{cmd} {op} {target}`); use native `write_file` / `edit_file` instead.",
                                )
                    if cmd in ("cp", "mv", "ln", "install", "rsync") and args:
                        dest_arg = next((a for a in reversed(args) if not a.startswith("-")), "")
                        if dest_arg and SCORECARD_JSON_RE.search(dest_arg.replace("\\", "/")):
                            return (
                                "deny",
                                f"Blocked overwriting verification scorecard via `{cmd}`; run `cockpit-review.sh` instead.",
                            )
                    if cmd in ("curl", "wget") and any(INLINE_SCORECARD_RE.search(a) for a in args):
                        return ("deny", f"Blocked writing verification scorecard via `{cmd}`; run `cockpit-review.sh` instead.")
                    if (
                        cmd in ("python", "python3", "node", "perl", "ruby")
                        or cmd.startswith("python3.")
                    ) and any(a in ("-c", "-e", "-E") or a.startswith(("-c", "-e", "-E")) for a in args):
                        if any(INLINE_SCORECARD_RE.search(a) for a in args):
                            return (
                                "deny",
                                f"Blocked inline `{cmd}` mutation referencing scorecard JSON; run `cockpit-review.sh` instead.",
                            )
                    if cmd == "tee":
                        for target in (a for a in args if not a.startswith("-")):
                            if not _is_safe_redir_target(target, eff_cwd):
                                return (
                                    "deny",
                                    f"Blocked raw shell file overwrite (`tee {target}`); use native `write_file` / `edit_file` instead.",
                                )

        for _ in range(seg.subshell_close):
            if cwd_stack:
                eff_cwd, env_vars = cwd_stack.pop()

    if force_ask_hit:
        return ("force_ask", force_ask_hit)
    return None


def evaluate_host_catastrophic_only(segments: List[Segment], start_cwd: Path) -> Optional[Tuple[str, str]]:
    """Minimal host-safety check used outside ExpressiveOS directories under --global-scope."""
    eff_cwd = start_cwd
    for seg in segments:
        tokens, _ = unwrap_command(seg.tokens)
        for sub_cmd in seg.substs:
            sub_segs, sub_ok = tokenize_shell(sub_cmd)
            res = evaluate_host_catastrophic_only(sub_segs, eff_cwd) if sub_ok else fallback_raw_check(sub_cmd)
            if res and res[0] == "deny":
                return res
        if not tokens:
            continue
        cmd = os.path.basename(tokens[0])
        args = tokens[1:]
        if cmd == "cd":
            dest_raw = next((a for a in args if not a.startswith("-")), os.path.expanduser("~"))
            if "$" not in dest_raw:
                p = Path(os.path.expanduser(dest_raw))
                eff_cwd = (p if p.is_absolute() else (eff_cwd / p)).resolve()
        elif cmd in SHELL_CMDS:
            inner = find_shell_c_script(args)
            if inner is not None:
                in_segs, in_ok = tokenize_shell(inner)
                res = evaluate_host_catastrophic_only(in_segs, eff_cwd) if in_ok else fallback_raw_check(inner)
                if res and res[0] == "deny":
                    return res
        elif cmd == "rm":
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
        elif cmd == "dd":
            for a in args:
                if a.startswith("of=/dev/"):
                    return ("deny", f"Blocked direct raw block-device write via `dd {a}` on host.")
    return None


def fallback_raw_check(cmdline: str) -> Optional[Tuple[str, str]]:
    """Conservative fallback when shell quotes are unbalanced/unparseable."""
    if re.search(r"\bfastboot\b[^\n]*\b(?:flash|update|erase|flashing|oem)\b", cmdline):
        return ("force_ask", "Unparsed command contains `fastboot` mutation; requires explicit confirmation.")
    if re.search(r"\bdd\b[^\n]*\bof=/dev/", cmdline):
        return ("deny", "Unparsed command contains raw `dd of=/dev/...` write.")
    if re.search(r"\brm\b[^\n]*-[^\n]*r[^\n]*(?:\s~(?:\s|/|$)|\s/(?:\s|$))", cmdline):
        return ("deny", "Unparsed command contains catastrophic `rm -r` targeting `/` or `~`.")
    if re.search(r"\bgit\b[^\n]*\bpush\b[^\n]*(?:--force|-f)\b", cmdline):
        return ("force_ask", "Unparsed command contains force `git push`; requires explicit confirmation.")
    return None


QA_TEST_PATH_RE = re.compile(r"(?:^|/)(?:tests?/|[^/]*Test\.(?:java|kt)$|test_[^/]+\.py$|[^/]+\.bats$)")
QA_SKIP_ANNOTATION_RE = re.compile(r"@(?:Ignore|Disabled)\b")


def _extract_written_text(args: dict) -> str:
    chunks: List[str] = []
    for key in ("Content", "Replacement", "content", "new_string", "ReplacementContent"):
        val = args.get(key)
        if isinstance(val, str):
            chunks.append(val)
    for list_key in ("Edits", "ReplacementChunks", "edits"):
        items = args.get(list_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    for sub_key in ("Replacement", "ReplacementContent", "new_string"):
                        val = item.get(sub_key)
                        if isinstance(val, str):
                            chunks.append(val)
    return "\n".join(chunks)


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
    if SCORECARD_JSON_RE.search(norm):
        return ("deny", f"Blocked direct mutation of verification scorecard `{target}`; run `cockpit-review.sh` instead.")
    if os.environ.get("QA_LOCK_TESTS") == "1":
        if QA_TEST_PATH_RE.search(norm):
            return (
                "deny",
                f"QA_LOCK_TESTS=1 active: locked Fail-to-Pass test file `{target}` cannot be mutated during implementation.",
            )
        written = _extract_written_text(args)
        if written and QA_SKIP_ANNOTATION_RE.search(written):
            return (
                "deny",
                "QA_LOCK_TESTS=1 active: never add `@Ignore` or `@Disabled` to force a Green verdict.",
            )
    if LOCK_OR_PIN_FILE_RE.search(norm):
        return (
            "force_ask",
            f"Direct edit to lockfile or release pin `{target}` requires confirmation (prefer `npm ci` or reviewed pin update).",
        )
    return None


def parse_hook_input(payload: dict) -> Tuple[str, str, dict, Path]:
    start_cwd = Path(payload.get("cwd") or os.getcwd()).resolve()
    if "hook_event_name" in payload or "tool_name" in payload:
        raw_tool = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input") or {}
        if raw_tool == "Bash":
            return "claude", "run_command", {"CommandLine": tool_input.get("command") or ""}, start_cwd
        if raw_tool in ("Write", "Edit", "MultiEdit"):
            return "claude", "write_file", tool_input, start_cwd
        return "claude", raw_tool, tool_input, start_cwd

    tool_call = payload.get("toolCall") or {}
    return "antigravity", str(tool_call.get("name") or ""), tool_call.get("args") or {}, start_cwd


def format_hook_output(protocol: str, decision: Optional[Tuple[str, str]]) -> dict:
    if protocol == "claude":
        if decision is None or decision[0] == "allow":
            return {}
        perm = "deny" if decision[0] == "deny" else "ask"
        reason = decision[1]
        return {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": perm,
                "permissionDecisionReason": reason,
            },
            "systemMessage": reason,
        }
    if decision is None:
        return {"decision": "allow"}
    return {"decision": decision[0], "reason": decision[1]}


def is_in_expressiveos_scope(cwd: Path, target_path: Optional[str], developer_root: Path) -> bool:
    dev_resolved = developer_root.resolve()
    home_resolved = Path.home().resolve()
    paths_to_check = [cwd]
    if target_path:
        try:
            tp = Path(os.path.expanduser(target_path))
            paths_to_check.append((tp if tp.is_absolute() else (cwd / tp)).resolve())
        except OSError:
            pass

    for p in paths_to_check:
        try:
            rp = p.resolve()
        except OSError:
            rp = p
        if rp == PINNED_ROOT or PINNED_ROOT in rp.parents:
            return True
        if dev_resolved in rp.parents:
            rel_top = rp.relative_to(dev_resolved).parts[0].lower()
            if any(rel_top.startswith(pref) for pref in EOS_SCOPE_PREFIXES):
                return True
        if home_resolved in rp.parents:
            rel_home = rp.relative_to(home_resolved).parts[0].lower()
            if rel_home.startswith("expressiveos"):
                return True
    return False


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--global-scope", action="store_true")
    parser.add_argument("--developer-root", default=str(Path.home() / "Developer"))
    parser.add_argument("--cockpit-root", default=str(DEFAULT_COCKPIT_ROOT))
    ns, _ = parser.parse_known_args(argv)

    try:
        payload = json.load(sys.stdin)
    except Exception:
        print(json.dumps({"decision": "allow"}))
        return 0

    protocol, tool_name, args, start_cwd = parse_hook_input(payload)
    dev_root = Path(ns.developer_root).resolve()
    cockpit_root = Path(ns.cockpit_root).resolve()

    if ns.global_scope:
        file_target = (
            args.get("Path")
            or args.get("TargetFile")
            or args.get("AbsolutePath")
            or args.get("path")
            or args.get("file_path")
        )
        cmdline_probe = (args.get("CommandLine") or args.get("command") or "") if tool_name == "run_command" else ""
        mentions_eos = any(
            kw in cmdline_probe.lower() for kw in ("expressiveos", "eos-cockpit", "expressivelauncher")
        )
        if not is_in_expressiveos_scope(start_cwd, file_target, dev_root) and not mentions_eos:
            if tool_name == "run_command" and cmdline_probe.strip():
                segs, ok = tokenize_shell(cmdline_probe)
                host_res = evaluate_host_catastrophic_only(segs, start_cwd) if ok else fallback_raw_check(cmdline_probe)
                if host_res and host_res[0] == "deny":
                    print(json.dumps(format_hook_output(protocol, host_res)))
                    return 0
            print(json.dumps(format_hook_output(protocol, None)))
            return 0

    if tool_name in ("write_file", "edit_file", "write_to_file", "replace_file_content", "multi_replace_file_content"):
        res = evaluate_file_tool(args)
        print(json.dumps(format_hook_output(protocol, res)))
        return 0

    if tool_name != "run_command":
        print(json.dumps(format_hook_output(protocol, None)))
        return 0

    cmdline = args.get("CommandLine") or args.get("command") or ""
    if not cmdline.strip():
        print(json.dumps(format_hook_output(protocol, None)))
        return 0

    segments, parse_ok = tokenize_shell(cmdline)
    res = (
        evaluate_segments(segments, start_cwd, active_harness=protocol, cockpit_root=cockpit_root)
        if parse_ok
        else fallback_raw_check(cmdline)
    )

    print(json.dumps(format_hook_output(protocol, res)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
