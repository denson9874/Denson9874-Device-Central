#!/usr/bin/env python3
"""Pre-flash static boot-safety & Compose crash gate for ExpressiveOS / EL3.

Catches five classes of runtime-only boot/UI failures before compiling or flashing:
  1. KOTLIN_INIT_BEFORE_PROPERTY:
       References inside a Kotlin `init { ... }` block (including lambdas like
       `applicationScope.launch { ... }` which run synchronously on Dispatchers.Main.immediate)
       to a member `val`/`var` with a backing field declared later in the same class/object.
  2. COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE:
       Usage of `BoxWithConstraints`, `LazyColumn`, `LazyRow`, `LazyVerticalGrid`,
       `LazyHorizontalGrid`, `LazyVerticalStaggeredGrid`, `LazyHorizontalStaggeredGrid`,
       `TabRow`, `ScrollableTabRow`, `PrimaryTabRow`, `SecondaryTabRow`,
       `PrimaryScrollableTabRow`, `SecondaryScrollableTabRow`, `HorizontalPager`,
       `VerticalPager`, or `SubcomposeLayout` reachable inside a Compose layout subtree
       whose modifier uses `IntrinsicSize.Min` or `IntrinsicSize.Max`.
  3. BARE_HANDLER_NO_LOOPER:
       Deprecated no-arg `Handler()` / `new Handler()` / `android.os.Handler()` calls which throw
       RuntimeException ("Can't create handler inside thread that has not called Looper.prepare()")
       when constructed off the main thread (e.g., SystemUIBg LifecycleListeners).
  4. SETTINGS_MISSING_FOR_USER:
       Direct `Settings.{System,Secure}.{get,put}{Int,Long,Float,String}(...)` calls inside
       SystemUI or system_server (`services`) without `ForUser`, which silently read/write
       user 0 instead of the active/target user on multi-user or work-profile setups.
       (`Settings.Global.*` is intentionally excluded because Global settings are device-wide
       and `getIntForUser`/`putIntForUser`/`getLongForUser`/`getFloatForUser` do not exist.)
  5. REGISTER_RECEIVER_MISSING_EXPORT_FLAG:
       2-arg `Context.registerReceiver(receiver, filter)` calls without Android 14+/17
       `RECEIVER_EXPORTED` / `RECEIVER_NOT_EXPORTED` flags (excluding sticky-read `null`
       receiver calls and non-Context helpers like `BroadcastDispatcher`/`LocalBroadcastManager`).

Usage:
  check-boot-safety.py <path> [<path> ...]
  check-boot-safety.py --repo <git-dir> --base <git-ref>
"""

from __future__ import annotations

import argparse
import bisect
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple


@dataclass
class Violation:
    rule: str
    path: str
    line: int
    message: str


SUBCOMPOSE_WIDGETS = (
    "BoxWithConstraints",
    "LazyColumn",
    "LazyRow",
    "LazyVerticalGrid",
    "LazyHorizontalGrid",
    "LazyVerticalStaggeredGrid",
    "LazyHorizontalStaggeredGrid",
    "TabRow",
    "ScrollableTabRow",
    "PrimaryTabRow",
    "SecondaryTabRow",
    "PrimaryScrollableTabRow",
    "SecondaryScrollableTabRow",
    "HorizontalPager",
    "VerticalPager",
    "SubcomposeLayout",
)

SUBCOMPOSE_SET: Set[str] = set(SUBCOMPOSE_WIDGETS)
SUBCOMPOSE_RE = re.compile(r"\b(" + "|".join(SUBCOMPOSE_WIDGETS) + r")\s*(?:<[^>]*>\s*)?(?:\(|\{)")
INTRINSIC_RE = re.compile(r"\bIntrinsicSize\.(?:Min|Max)\b")
BARE_HANDLER_RE = re.compile(
    r"(?:^|[^\w.])(?:new\s+)?(?:android\.os\.)?Handler\s*\(\s*\)"
)
HANDLER_DECL_PREFIX_RE = re.compile(r"\b(?:class|interface|object|fun|typealias)\s+$")
SETTINGS_MISSING_FOR_USER_RE = re.compile(
    r"\b(?:android\.provider\.)?Settings\.(System|Secure)\.(get|put)(Int|Long|Float|String)\s*\("
)
PACKAGE_DECL_RE = re.compile(r"^\s*package\s+([A-Za-z_][\w.]*)")
REGISTER_RECEIVER_RE = re.compile(r"\bregisterReceiver\s*\(")
REGISTER_RECEIVER_DECL_PREFIX_RE = re.compile(
    r"\b(?:fun|Intent\??|void|override|public|private|protected|internal|abstract|open|final|static)\s+$"
)
REGISTER_RECEIVER_HELPER_SUBSTRS = (
    "broadcastdispatcher",
    "localbroadcastmanager",
)
SYSTEMUI_OR_SERVICES_PATH_PARTS = frozenset({"SystemUI", "SystemUIGoogle", "services"})
SYSTEMUI_OR_SERVICES_PKG_PREFIXES = ("com.android.systemui", "com.android.server")

CLASS_MODIFIERS = {
    "public", "private", "protected", "internal", "abstract", "final", "open",
    "sealed", "data", "inner", "enum", "value", "annotation", "fun", "actual", "expect",
}
FUN_MODIFIERS = {
    "public", "private", "protected", "internal", "inline", "noinline", "crossinline",
    "suspend", "override", "open", "final", "operator", "infix", "tailrec", "actual", "expect",
}
PROP_MODIFIERS = {
    "public", "private", "protected", "internal", "override", "open", "final",
    "lateinit", "const", "actual", "expect",
}

COMPANION_RE = re.compile(
    r"^\s*(?:@[A-Za-z_][\w.]*(?:\([^)]*\))?\s+)*"
    r"(?:(?:private|public|internal|protected)\s+)?companion\s+object\b"
)
INIT_BLOCK_RE = re.compile(r"^\s*init\s*\{")
INIT_BARE_RE = re.compile(r"^\s*init\s*$")
NON_CLASS_CONTINUATION_RE = re.compile(
    r"^\s*(?:@|(?:public|private|protected|internal|override|open|final|abstract|sealed|"
    r"data|inner|enum|value|annotation|lateinit|const|inline|suspend|actual|expect|"
    r"companion|fun|val|var|init|class|object|interface|typealias|package|import)\b)"
)
IDENT_RE = re.compile(r"\b([A-Za-z_]\w*)\b")
LOCAL_VAR_RE = re.compile(r"\b(?:val|var)\s+([A-Za-z_]\w*)\b")
DESTRUCTURE_RE = re.compile(r"\b(?:val|var)\s*\(([^)]+)\)")
FOR_VAR_RE = re.compile(r"\bfor\s*\(\s*(?:\(([^)]+)\)|([A-Za-z_]\w*))\s+in\b")
CATCH_VAR_RE = re.compile(r"\bcatch\s*\(\s*([A-Za-z_]\w*)\s*:")
MOD_VAR_DECL_RE = re.compile(r"\b(?:val|var)\s+([A-Za-z_]\w*)\b[^=\n]*=")
WAIVER_MARKER = "boot-safety-ok:"
GIT_TIMEOUT_SEC = 30
MOD_VAR_LOOKBACK_LINES = 15


def _skip_balanced(text: str, pos: int, open_ch: str, close_ch: str) -> int:
    n = len(text)
    if pos >= n or text[pos] != open_ch:
        return pos
    depth = 0
    while pos < n:
        c = text[pos]
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return pos + 1
        pos += 1
    return n


def _skip_leading_annotations(line: str, pos: int = 0) -> int:
    n = len(line)
    while pos < n:
        while pos < n and line[pos].isspace():
            pos += 1
        if pos >= n or line[pos] != "@":
            break
        pos += 1
        while pos < n and (line[pos].isalnum() or line[pos] in "._:"):
            pos += 1
        if pos < n and line[pos] == "(":
            pos = _skip_balanced(line, pos, "(", ")")
    while pos < n and line[pos].isspace():
        pos += 1
    return pos


def _match_class_decl(line: str) -> Optional[Tuple[str, str]]:
    pos = _skip_leading_annotations(line)
    n = len(line)
    while pos < n:
        m = re.match(r"([A-Za-z_]\w*)\b", line[pos:])
        if not m:
            return None
        word = m.group(1)
        pos += len(word)
        while pos < n and line[pos].isspace():
            pos += 1
        if word in ("class", "object", "interface"):
            m_name = re.match(r"([A-Za-z_]\w*)\b", line[pos:])
            if m_name:
                return (word, m_name.group(1))
            return None
        if word in CLASS_MODIFIERS:
            continue
        return None
    return None


def _match_prop_decl(line: str) -> Optional[Tuple[str, str, str]]:
    pos = _skip_leading_annotations(line)
    n = len(line)
    while pos < n:
        m = re.match(r"([A-Za-z_]\w*)\b", line[pos:])
        if not m:
            return None
        word = m.group(1)
        pos += len(word)
        while pos < n and line[pos].isspace():
            pos += 1
        if word in ("val", "var"):
            m_name = re.match(r"([A-Za-z_]\w*)\b", line[pos:])
            if m_name:
                rest = line[pos + len(m_name.group(1)) :]
                return (word, m_name.group(1), rest)
            return None
        if word in PROP_MODIFIERS:
            continue
        return None
    return None


def _match_fun_decl(line: str) -> Optional[Tuple[str, int]]:
    pos = _skip_leading_annotations(line)
    n = len(line)
    while pos < n:
        m = re.match(r"([A-Za-z_]\w*)\b", line[pos:])
        if not m:
            return None
        word = m.group(1)
        pos += len(word)
        while pos < n and line[pos].isspace():
            pos += 1
        if word == "fun":
            break
        if word in FUN_MODIFIERS:
            continue
        return None
    else:
        return None

    if pos < n and line[pos] == "<":
        pos = _skip_balanced(line, pos, "<", ">")
        while pos < n and line[pos].isspace():
            pos += 1

    last_ident: Optional[str] = None
    while pos < n:
        m_id = re.match(r"([A-Za-z_]\w*)", line[pos:])
        if not m_id:
            return None
        last_ident = m_id.group(1)
        pos += len(last_ident)
        while pos < n and line[pos].isspace():
            pos += 1
        if pos < n and line[pos] == "<":
            pos = _skip_balanced(line, pos, "<", ">")
            while pos < n and line[pos].isspace():
                pos += 1
        if pos < n and line[pos] == "?":
            pos += 1
            while pos < n and line[pos].isspace():
                pos += 1
        if pos < n and line[pos] == ".":
            pos += 1
            while pos < n and line[pos].isspace():
                pos += 1
            continue
        if pos < n and line[pos] == "(":
            return (last_ident, pos)
        return None
    return None


def strip_comments_and_strings_preserve_lines(source: str, is_kotlin: bool = True) -> str:
    """Replace comments and string/char literals with spaces while preserving Kotlin template tokens."""
    out: List[str] = []
    i = 0
    n = len(source)
    in_block_comment = 0
    in_line_comment = False
    in_char = False
    str_stack: List[Tuple[str, int]] = []

    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        tri = source[i : i + 3]

        if in_line_comment:
            if ch == "\n":
                in_line_comment = False
                out.append("\n")
            else:
                out.append(" ")
            i += 1
            continue

        if in_block_comment > 0:
            if is_kotlin and ch == "/" and nxt == "*":
                in_block_comment += 1
                out.append("  ")
                i += 2
            elif ch == "*" and nxt == "/":
                in_block_comment -= 1
                out.append("  ")
                i += 2
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if in_char:
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
            elif ch == "'":
                in_char = False
                out.append(" ")
                i += 1
            elif ch == "\n":
                in_char = False
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        top_mode = str_stack[-1][0] if str_stack else None

        if top_mode == "triple":
            if tri == '"""':
                if i + 3 < n and source[i + 3] == '"':
                    out.append(" ")
                    i += 1
                else:
                    str_stack.pop()
                    out.append("   ")
                    i += 3
            elif is_kotlin and ch == "$" and nxt == "{":
                str_stack.append(("tmpl_expr", 1))
                out.append("  ")
                i += 2
            elif is_kotlin and ch == "$" and (nxt.isalpha() or nxt == "_"):
                out.append(" ")
                i += 1
                while i < n and (source[i].isalnum() or source[i] == "_"):
                    out.append(source[i])
                    i += 1
            elif ch == "\n":
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if top_mode == "str":
            if ch == "\\" and i + 1 < n:
                out.append("  ")
                i += 2
            elif ch == '"':
                str_stack.pop()
                out.append(" ")
                i += 1
            elif is_kotlin and ch == "$" and nxt == "{":
                str_stack.append(("tmpl_expr", 1))
                out.append("  ")
                i += 2
            elif is_kotlin and ch == "$" and (nxt.isalpha() or nxt == "_"):
                out.append(" ")
                i += 1
                while i < n and (source[i].isalnum() or source[i] == "_"):
                    out.append(source[i])
                    i += 1
            elif ch == "\n":
                str_stack.pop()
                out.append("\n")
                i += 1
            else:
                out.append(" ")
                i += 1
            continue

        if ch == "/" and nxt == "/":
            in_line_comment = True
            out.append("  ")
            i += 2
        elif ch == "/" and nxt == "*":
            in_block_comment = 1
            out.append("  ")
            i += 2
        elif is_kotlin and tri == '"""':
            str_stack.append(("triple", 0))
            out.append("   ")
            i += 3
        elif ch == '"':
            str_stack.append(("str", 0))
            out.append(" ")
            i += 1
        elif ch == "'":
            in_char = True
            out.append(" ")
            i += 1
        elif top_mode == "tmpl_expr" and ch == "{":
            str_stack[-1] = ("tmpl_expr", str_stack[-1][1] + 1)
            out.append("{")
            i += 1
        elif top_mode == "tmpl_expr" and ch == "}":
            rem = str_stack[-1][1] - 1
            if rem <= 0:
                str_stack.pop()
                out.append(" ")
            else:
                str_stack[-1] = ("tmpl_expr", rem)
                out.append("}")
            i += 1
        else:
            out.append(ch)
            i += 1

    return "".join(out)


def _extract_lambda_params(text_after_brace: str) -> List[str]:
    arrow = text_after_brace.find("->")
    if arrow == -1:
        return []
    header = text_after_brace[:arrow]
    if any(c in header for c in "{};"):
        return []
    names: List[str] = []
    for part in re.split(r"[,()]", header):
        part = part.strip()
        if not part:
            continue
        name = part.split(":", 1)[0].strip()
        if re.fullmatch(r"[A-Za-z_]\w*", name) and name != "_":
            names.append(name)
    return names


def check_kotlin_init_order(path: str, raw_lines: List[str], clean_lines: List[str]) -> List[Violation]:
    """Detect references in init { ... } to member properties declared later in the same class."""
    violations: List[Violation] = []

    class_stack: List[dict] = []
    depth = 0
    paren_depth = 0
    pending_class: Optional[dict] = None
    pending_init: Optional[dict] = None
    active_init: Optional[dict] = None

    for idx, line in enumerate(clean_lines):
        lineno = idx + 1
        raw = raw_lines[idx]
        stripped = line.strip()

        if pending_class is not None and paren_depth == 0 and lineno > pending_class["decl_line"]:
            if stripped and not stripped.startswith(("{", ":", ",", "where", "constructor")):
                if NON_CLASS_CONTINUATION_RE.match(line):
                    pending_class = None

        if pending_init is not None and active_init is None:
            if stripped.startswith("{"):
                if not pending_init["waived"] and WAIVER_MARKER not in raw:
                    active_init = {
                        "owner": pending_init["owner"],
                        "open_depth": pending_init["open_depth"],
                        "start": pending_init["start"],
                        "lines": [],
                    }
                pending_init = None
            elif stripped:
                pending_init = None

        if active_init is None and paren_depth == 0:
            if COMPANION_RE.match(line):
                pending_class = {
                    "kind": "companion",
                    "name": "companion object",
                    "open_depth": depth,
                    "decl_line": lineno,
                }
            else:
                m_cls = _match_class_decl(line)
                if m_cls:
                    kw, cname = m_cls
                    kind = "interface" if kw == "interface" else "class"
                    pending_class = {
                        "kind": kind,
                        "name": cname,
                        "open_depth": depth,
                        "decl_line": lineno,
                    }

        current_class = (
            class_stack[-1]
            if class_stack and depth == class_stack[-1]["body_depth"] and paren_depth == 0
            else None
        )

        if current_class is not None and active_init is None and pending_class is None:
            if INIT_BLOCK_RE.match(line):
                if WAIVER_MARKER not in raw:
                    active_init = {
                        "owner": current_class,
                        "open_depth": depth,
                        "start": lineno,
                        "lines": [],
                    }
            elif INIT_BARE_RE.match(line):
                pending_init = {
                    "owner": current_class,
                    "open_depth": depth,
                    "start": lineno,
                    "waived": WAIVER_MARKER in raw,
                }
            else:
                m_prop = _match_prop_decl(line)
                if m_prop and not re.search(r"\bconst\s+val\b", line):
                    _, prop_name, rest = m_prop
                    if not rest.lstrip().startswith("."):
                        is_lateinit = bool(re.search(r"\blateinit\s+var\b", line))
                        has_eq = bool(re.search(r"(?<![=!<>])=(?!=)", rest))
                        has_backing = has_eq or bool(re.search(r"\bby\b", rest)) or is_lateinit
                        if not has_backing:
                            for look in range(idx + 1, min(idx + 4, len(clean_lines))):
                                nxt_s = clean_lines[look].strip()
                                if not nxt_s:
                                    continue
                                if re.match(r"^(?:get\s*\(|get\b|set\s*\(|set\b)", nxt_s):
                                    has_backing = False
                                    break
                                if nxt_s.startswith("=") and not nxt_s.startswith("=="):
                                    has_backing = True
                                    break
                                if re.match(r"^by\b", nxt_s):
                                    has_backing = True
                                    break
                                if NON_CLASS_CONTINUATION_RE.match(clean_lines[look]):
                                    break
                        if re.search(r"\bget\s*\(\s*\)", rest):
                            has_backing = False
                        if has_backing:
                            current_class["props"].append((lineno, prop_name, is_lateinit))

        if active_init is not None:
            active_init["lines"].append((lineno, line, raw))

        for ch in line:
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth = max(0, paren_depth - 1)
            elif ch == "{":
                if pending_class is not None and paren_depth == 0:
                    class_stack.append(
                        {
                            "kind": pending_class["kind"],
                            "name": pending_class["name"],
                            "open_depth": depth,
                            "body_depth": depth + 1,
                            "inits": [],
                            "props": [],
                        }
                    )
                    pending_class = None
                depth += 1
            elif ch == "}":
                depth = max(0, depth - 1)
                if active_init is not None and depth <= active_init["open_depth"]:
                    active_init["owner"]["inits"].append(active_init)
                    active_init = None
                while class_stack and depth <= class_stack[-1]["open_depth"]:
                    finished = class_stack.pop()
                    if finished["kind"] in ("class", "companion"):
                        violations.extend(_audit_class_inits(path, finished))
            elif ch == ";" and pending_class is not None and paren_depth == 0:
                pending_class = None

        if pending_class is not None and depth < pending_class["open_depth"]:
            pending_class = None

    return violations


def _audit_class_inits(path: str, finished: dict) -> List[Violation]:
    violations: List[Violation] = []
    for init_blk in finished["inits"]:
        later_props: Dict[str, Tuple[int, bool]] = {
            pname: (pline, is_late)
            for (pline, pname, is_late) in finished["props"]
            if pline > init_blk["start"]
        }
        if not later_props:
            continue

        flagged: Set[str] = set()
        assigned_lateinit: Set[str] = set()
        local_scopes: List[Set[str]] = [set()]
        paren_depth_stack: List[int] = [0]
        rel_brace = 0

        for iline, clean_l, raw_l in init_blk["lines"]:
            waived = WAIVER_MARKER in raw_l
            pending_val_locals: List[Tuple[int, str]] = []
            block_scoped_locals: List[Tuple[int, str]] = []
            decl_ident_cols: Set[int] = set()

            for m in DESTRUCTURE_RE.finditer(clean_l):
                base_col = m.start(1)
                for dm in IDENT_RE.finditer(m.group(1)):
                    nm = dm.group(1)
                    if nm != "_":
                        col = base_col + dm.start()
                        pending_val_locals.append((col, nm))
                        decl_ident_cols.add(col)
            for m in LOCAL_VAR_RE.finditer(clean_l):
                pending_val_locals.append((m.start(1), m.group(1)))
                decl_ident_cols.add(m.start(1))
            for m in FOR_VAR_RE.finditer(clean_l):
                if m.group(1):
                    base_col = m.start(1)
                    for dm in IDENT_RE.finditer(m.group(1)):
                        nm = dm.group(1)
                        if nm != "_":
                            col = base_col + dm.start()
                            block_scoped_locals.append((m.end(), nm))
                            decl_ident_cols.add(col)
                elif m.group(2):
                    block_scoped_locals.append((m.end(), m.group(2)))
                    decl_ident_cols.add(m.start(2))
            for m in CATCH_VAR_RE.finditer(clean_l):
                block_scoped_locals.append((m.end(), m.group(1)))
                decl_ident_cols.add(m.start(1))

            lambda_param_cols: Set[int] = set()
            pending_brace_params: Dict[int, List[str]] = {}
            for pos_b, ch_b in enumerate(clean_l):
                if ch_b == "{":
                    lparams = _extract_lambda_params(clean_l[pos_b + 1 :])
                    if lparams:
                        pending_brace_params.setdefault(pos_b, []).extend(lparams)
                        arrow_rel = clean_l[pos_b + 1 :].find("->")
                        header_slice = clean_l[pos_b + 1 : pos_b + 1 + arrow_rel]
                        for hm in IDENT_RE.finditer(header_slice):
                            if hm.group(1) in lparams:
                                lambda_param_cols.add(pos_b + 1 + hm.start())

            line_only_locals: Set[str] = set()
            for hdr_end, nm in block_scoped_locals:
                brace_pos = clean_l.find("{", hdr_end)
                if brace_pos != -1:
                    pending_brace_params.setdefault(brace_pos, []).append(nm)
                else:
                    line_only_locals.add(nm)

            token_spans = list(IDENT_RE.finditer(clean_l))
            t_idx = 0
            pos = 0
            line_len = len(clean_l)
            activated_vals: Set[Tuple[int, str]] = set()

            while pos < line_len:
                while t_idx < len(token_spans) and token_spans[t_idx].start() < pos:
                    t_idx += 1
                if t_idx < len(token_spans) and token_spans[t_idx].start() == pos:
                    m_id = token_spans[t_idx]
                    t_idx += 1
                    ident = m_id.group(1)
                    start_col = m_id.start()
                    end_col = m_id.end()

                    if start_col in decl_ident_cols or start_col in lambda_param_cols:
                        pos = end_col
                        continue

                    if (
                        not waived
                        and ident in later_props
                        and ident not in flagged
                        and ident not in line_only_locals
                        and not any(ident in s for s in local_scopes)
                    ):
                        prefix = clean_l[:start_col].rstrip()
                        after = clean_l[end_col:].lstrip()
                        is_other_dot = prefix.endswith(".") and not re.search(r"(?:^|[^\w.])this\.$", prefix)
                        is_other_ref = prefix.endswith("::") and bool(
                            re.search(r"[A-Za-z0-9_\])]\s*::$", prefix)
                        ) and not re.search(r"(?:^|[^\w.])this\s*::$", prefix)
                        is_assign = after.startswith("=") and not after.startswith("==")
                        in_parens = paren_depth_stack[-1] > 0
                        is_named_arg = is_assign and (in_parens or prefix.endswith(("(", ",")))

                        pline, is_late = later_props[ident]
                        if is_late and is_assign and not in_parens and not is_other_dot and not is_other_ref:
                            assigned_lateinit.add(ident)
                        elif not is_other_dot and not is_other_ref and not is_named_arg:
                            if not (is_late and ident in assigned_lateinit):
                                flagged.add(ident)
                                violations.append(
                                    Violation(
                                        rule="KOTLIN_INIT_BEFORE_PROPERTY",
                                        path=path,
                                        line=iline,
                                        message=(
                                            f"{finished['name']}: init block (L{init_blk['start']}) "
                                            f"references member `{ident}` declared later at L{pline} "
                                            f"(null/uninitialized if executed synchronously via Dispatchers.Main.immediate)"
                                        ),
                                    )
                                )
                    pos = end_col
                    continue

                ch = clean_l[pos]
                if ch == ";":
                    for item in pending_val_locals:
                        if item[0] < pos and item not in activated_vals:
                            local_scopes[-1].add(item[1])
                            activated_vals.add(item)
                elif ch == "{":
                    rel_brace += 1
                    if rel_brace > 1:
                        new_scope = set(pending_brace_params.get(pos, ()))
                        local_scopes.append(new_scope)
                        paren_depth_stack.append(0)
                elif ch == "}":
                    if rel_brace > 1 and len(local_scopes) > 1:
                        local_scopes.pop()
                        paren_depth_stack.pop()
                    rel_brace = max(0, rel_brace - 1)
                elif ch == "(":
                    paren_depth_stack[-1] += 1
                elif ch == ")":
                    paren_depth_stack[-1] = max(0, paren_depth_stack[-1] - 1)
                pos += 1

            for item in pending_val_locals:
                if item not in activated_vals:
                    local_scopes[-1].add(item[1])

    return violations


def _build_line_offsets(lines: List[str]) -> List[int]:
    offsets: List[int] = []
    cur = 0
    for l in lines:
        offsets.append(cur)
        cur += len(l) + 1
    return offsets


def _offset_to_line(offsets: List[int], pos: int) -> int:
    return bisect.bisect_right(offsets, pos)


def _find_matching(text: str, open_pos: int, open_ch: str, close_ch: str) -> int:
    depth = 0
    for i in range(open_pos, len(text)):
        c = text[i]
        if c == open_ch:
            depth += 1
        elif c == close_ch:
            depth -= 1
            if depth == 0:
                return i
    return len(text) - 1


def _find_enclosing_call(text: str, pos: int) -> Optional[Tuple[str, int, int, Optional[Tuple[int, int]]]]:
    i = pos
    paren_balance = 0
    brace_balance = 0
    while i >= 0:
        c = text[i]
        if c == ")":
            paren_balance += 1
        elif c == "(":
            if paren_balance > 0:
                paren_balance -= 1
            else:
                j = i - 1
                while j >= 0 and text[j].isspace():
                    j -= 1
                if j >= 0 and text[j] == ">":
                    gdepth = 0
                    while j >= 0:
                        if text[j] == ">":
                            gdepth += 1
                        elif text[j] == "<":
                            gdepth -= 1
                            if gdepth == 0:
                                j -= 1
                                break
                        j -= 1
                    while j >= 0 and text[j].isspace():
                        j -= 1
                end_ident = j + 1
                while j >= 0 and (text[j].isalnum() or text[j] == "_"):
                    j -= 1
                callee = text[j + 1 : end_ident]
                k = j
                while k >= 0 and text[k].isspace():
                    k -= 1
                preceded_by_dot = k >= 0 and text[k] == "."
                is_modifier_method = preceded_by_dot and bool(callee) and callee[0].islower()
                if callee and not is_modifier_method and callee not in ("if", "while", "for", "when", "catch"):
                    close_p = _find_matching(text, i, "(", ")")
                    t = close_p + 1
                    while t < len(text) and text[t].isspace():
                        t += 1
                    trailing: Optional[Tuple[int, int]] = None
                    if t < len(text) and text[t] == "{":
                        trailing = (t, _find_matching(text, t, "{", "}"))
                    return (callee, i, close_p, trailing)
        elif c == "}":
            brace_balance += 1
        elif c == "{":
            if brace_balance > 0:
                brace_balance -= 1
            else:
                return None
        i -= 1
    return None


def _extract_param_names(param_text: str) -> Set[str]:
    names: Set[str] = set()
    depth = 0
    angle = 0
    buf: List[str] = []
    parts: List[str] = []
    for ch in param_text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "<":
            angle += 1
        elif ch == ">":
            angle = max(0, angle - 1)
        if ch == "," and depth == 0 and angle == 0:
            parts.append("".join(buf))
            buf.clear()
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    for part in parts:
        colon = part.find(":")
        if colon == -1:
            continue
        lhs = part[:colon].strip()
        m = re.search(r"([A-Za-z_]\w*)\s*$", lhs)
        if m:
            names.add(m.group(1))
    return names


def _parse_functions(clean_lines: List[str], full_clean: str, offsets: List[int]) -> Dict[str, List[dict]]:
    funcs_by_name: Dict[str, List[dict]] = {}
    n = len(clean_lines)
    i = 0
    while i < n:
        m = _match_fun_decl(clean_lines[i])
        if not m:
            i += 1
            continue
        fun_name, open_p_col = m
        open_p = offsets[i] + open_p_col
        close_p = _find_matching(full_clean, open_p, "(", ")")
        param_names = _extract_param_names(full_clean[open_p + 1 : close_p])

        cur = close_p + 1
        angle = 0
        pdepth = 0
        body_start: Optional[int] = None
        body_end: Optional[int] = None
        while cur < len(full_clean):
            ch = full_clean[cur]
            if ch == "<":
                angle += 1
            elif ch == ">" and angle > 0:
                angle -= 1
            elif ch == "(":
                pdepth += 1
            elif ch == ")" and pdepth > 0:
                pdepth -= 1
            elif angle == 0 and pdepth == 0:
                if ch == "{":
                    body_start = cur
                    body_end = _find_matching(full_clean, cur, "{", "}")
                    break
                if ch == "=":
                    body_start = cur + 1
                    ec = cur + 1
                    ep = 0
                    eb = 0
                    while ec < len(full_clean):
                        ech = full_clean[ec]
                        if ech == "(":
                            ep += 1
                        elif ech == ")" and ep > 0:
                            ep -= 1
                        elif ech == "{":
                            eb += 1
                        elif ech == "}" and eb > 0:
                            eb -= 1
                        elif ech == "\n" and ep == 0 and eb == 0:
                            nxt_i = ec + 1
                            while nxt_i < len(full_clean) and full_clean[nxt_i] in " \t\r\n":
                                nxt_i += 1
                            if nxt_i >= len(full_clean) or not full_clean[nxt_i:].startswith((".", "?.", "?:", "{")):
                                break
                        ec += 1
                    body_end = ec
                    break
                if ch == "\n":
                    nxt_i = cur + 1
                    while nxt_i < len(full_clean) and full_clean[nxt_i] in " \t\r":
                        nxt_i += 1
                    ln_end = full_clean.find("\n", nxt_i)
                    nxt_line = full_clean[nxt_i : ln_end if ln_end != -1 else len(full_clean)]
                    if NON_CLASS_CONTINUATION_RE.match(nxt_line):
                        break
            cur += 1

        if body_start is not None and body_end is not None:
            funcs_by_name.setdefault(fun_name, []).append(
                {
                    "name": fun_name,
                    "start_line": i + 1,
                    "param_names": param_names,
                    "body_start": body_start,
                    "body_end": body_end,
                    "body_text": full_clean[body_start : body_end + 1],
                }
            )
            i = max(i + 1, _offset_to_line(offsets, body_end))
        else:
            i += 1
    return funcs_by_name


def _find_call_spans(full_clean: str, fn_name: str, skip_ranges: List[Tuple[int, int]]) -> List[Tuple[int, List[Tuple[int, int]]]]:
    results: List[Tuple[int, List[Tuple[int, int]]]] = []
    call_re = re.compile(rf"(?<!\.)\b{re.escape(fn_name)}\s*(?:<[^>]*>\s*)?(\(|\{{)")
    for m in call_re.finditer(full_clean):
        pos = m.start()
        if any(a <= pos <= b for a, b in skip_ranges):
            continue
        before = full_clean[max(0, pos - 20) : pos]
        if re.search(r"\bfun\s+$", before):
            continue
        opener = m.group(1)
        open_idx = m.end() - 1
        spans: List[Tuple[int, int]] = []
        if opener == "(":
            close_p = _find_matching(full_clean, open_idx, "(", ")")
            spans.append((open_idx, close_p))
            t = close_p + 1
            while t < len(full_clean) and full_clean[t].isspace():
                t += 1
            if t < len(full_clean) and full_clean[t] == "{":
                spans.append((t, _find_matching(full_clean, t, "{", "}")))
        else:
            spans.append((open_idx, _find_matching(full_clean, open_idx, "{", "}")))
        results.append((pos, spans))
    return results


def check_compose_subcompose_intrinsic(path: str, raw_lines: List[str], clean_lines: List[str]) -> List[Violation]:
    """Flag SubcomposeLayout widgets reachable inside an IntrinsicSize.* layout subtree."""
    full_clean = "\n".join(clean_lines)
    if not INTRINSIC_RE.search(full_clean):
        return []
    if not SUBCOMPOSE_RE.search(full_clean):
        return []

    offsets = _build_line_offsets(clean_lines)
    funcs_by_name = _parse_functions(clean_lines, full_clean, offsets)

    all_fn_names = set(funcs_by_name.keys())
    call_token_re = re.compile(r"(?<!\.)\b([A-Za-z_]\w*)\s*(?:<[^>]*>\s*)?(?:\(|\{)")

    for fn_list in funcs_by_name.values():
        for fn in fn_list:
            sub_hits: List[Tuple[int, str]] = []
            for ms in SUBCOMPOSE_RE.finditer(fn["body_text"]):
                ln = _offset_to_line(offsets, fn["body_start"] + ms.start())
                if WAIVER_MARKER not in raw_lines[ln - 1]:
                    sub_hits.append((ln, ms.group(1)))
            fn["sub_hits"] = sub_hits
            callees: Set[str] = set()
            for mc in call_token_re.finditer(fn["body_text"]):
                cname = mc.group(1)
                if cname in all_fn_names:
                    callees.add(cname)
            fn["callees"] = callees

    def reachable_from_fn(fn_name: str, visited: Set[str]) -> List[Tuple[int, str, str]]:
        if fn_name in visited or fn_name not in funcs_by_name:
            return []
        visited.add(fn_name)
        hits: List[Tuple[int, str, str]] = []
        for fn in funcs_by_name[fn_name]:
            hits.extend((ln, w, fn_name) for (ln, w) in fn["sub_hits"])
            for callee in fn["callees"]:
                if callee not in visited:
                    hits.extend(reachable_from_fn(callee, visited))
        return hits

    def enclosing_fn_info(pos: int) -> Optional[dict]:
        for fn_list in funcs_by_name.values():
            for fn in fn_list:
                if fn["body_start"] <= pos <= fn["body_end"]:
                    return fn
        return None

    scopes: List[Tuple[str, List[Tuple[int, int]], int, str]] = []
    for mi in INTRINSIC_RE.finditer(full_clean):
        intr_line = _offset_to_line(offsets, mi.start())
        if WAIVER_MARKER in raw_lines[intr_line - 1]:
            continue
        host_info = enclosing_fn_info(mi.start())
        host_fn = host_info["name"] if host_info else "<top-level>"
        enc = _find_enclosing_call(full_clean, mi.start())
        if enc is not None:
            call_name, open_p, close_p, trailing = enc
            spans = [(open_p, close_p)]
            if trailing is not None:
                spans.append(trailing)
            scopes.append((call_name, spans, intr_line, host_fn))
        else:
            m_var = None
            for back in range(0, min(MOD_VAR_LOOKBACK_LINES, intr_line)):
                cand_line = clean_lines[intr_line - 1 - back]
                m_var = MOD_VAR_DECL_RE.search(cand_line)
                if m_var:
                    break
                if back > 0 and any(c in cand_line for c in "{};"):
                    break
            if m_var:
                vname = m_var.group(1)
                search_start = mi.end()
                search_end = host_info["body_end"] if host_info else len(full_clean)
                var_re = re.compile(rf"\b{re.escape(vname)}\b")
                for mv in var_re.finditer(full_clean, search_start, search_end):
                    v_enc = _find_enclosing_call(full_clean, mv.start())
                    if v_enc is not None:
                        call_name, open_p, close_p, trailing = v_enc
                        spans = [(open_p, close_p)]
                        if trailing is not None:
                            spans.append(trailing)
                        scopes.append((call_name, spans, intr_line, host_fn))

    wrapper_propagators: Set[str] = set()
    for _, spans, _, host_fn in list(scopes):
        if host_fn not in funcs_by_name:
            continue
        for fn in funcs_by_name[host_fn]:
            pnames = fn["param_names"]
            if not pnames:
                continue
            for s_start, s_end in spans:
                chunk = full_clean[s_start : s_end + 1]
                for mc in call_token_re.finditer(chunk):
                    if mc.group(1) in pnames:
                        wrapper_propagators.add(host_fn)
                        break

    for wname in sorted(wrapper_propagators):
        skip_ranges = [(fn["body_start"], fn["body_end"]) for fn in funcs_by_name.get(wname, [])]
        for call_pos, c_spans in _find_call_spans(full_clean, wname, skip_ranges):
            c_line = _offset_to_line(offsets, call_pos)
            caller_info = enclosing_fn_info(call_pos)
            caller_name = caller_info["name"] if caller_info else "<top-level>"
            scopes.append((wname, c_spans, c_line, caller_name))

    violations: List[Violation] = []
    reported: Set[Tuple[int, str]] = set()

    for call_name, spans, intr_line, host_fn in scopes:
        if call_name in SUBCOMPOSE_SET:
            key = (intr_line, call_name)
            if key not in reported:
                reported.add(key)
                violations.append(
                    Violation(
                        rule="COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE",
                        path=path,
                        line=intr_line,
                        message=(
                            f"{call_name} (SubcomposeLayout) directly uses IntrinsicSize "
                            f"(in {host_fn} at L{intr_line})"
                        ),
                    )
                )

        if call_name in funcs_by_name:
            for sln, widget, target_fn in reachable_from_fn(call_name, set()):
                key = (sln, widget)
                if key not in reported:
                    reported.add(key)
                    violations.append(
                        Violation(
                            rule="COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE",
                            path=path,
                            line=sln,
                            message=(
                                f"{widget} (SubcomposeLayout) reachable under IntrinsicSize "
                                f"(via {host_fn} L{intr_line} -> {call_name} -> {target_fn})"
                                if target_fn != call_name
                                else f"{widget} (SubcomposeLayout) reachable under IntrinsicSize "
                                f"(via {host_fn} L{intr_line} -> {target_fn})"
                            ),
                        )
                    )

        for s_start, s_end in spans:
            chunk = full_clean[s_start : s_end + 1]
            for ms in SUBCOMPOSE_RE.finditer(chunk):
                sln = _offset_to_line(offsets, s_start + ms.start())
                if WAIVER_MARKER in raw_lines[sln - 1]:
                    continue
                widget = ms.group(1)
                key = (sln, widget)
                if key not in reported:
                    reported.add(key)
                    violations.append(
                        Violation(
                            rule="COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE",
                            path=path,
                            line=sln,
                            message=(
                                f"{widget} (SubcomposeLayout) inside {call_name} with IntrinsicSize "
                                f"(in {host_fn} at L{intr_line})"
                            ),
                        )
                    )
            for mc in call_token_re.finditer(chunk):
                callee = mc.group(1)
                if callee not in funcs_by_name:
                    continue
                for sln, widget, target_fn in reachable_from_fn(callee, set()):
                    key = (sln, widget)
                    if key not in reported:
                        reported.add(key)
                        violations.append(
                            Violation(
                                rule="COMPOSE_SUBCOMPOSE_UNDER_INTRINSIC_SIZE",
                                path=path,
                                line=sln,
                                message=(
                                    f"{widget} (SubcomposeLayout) reachable under IntrinsicSize "
                                    f"(via {host_fn} L{intr_line} {call_name} -> {target_fn})"
                                ),
                            )
                        )

    return violations


def check_bare_handler(path: str, raw_lines: List[str], clean_lines: List[str]) -> List[Violation]:
    violations: List[Violation] = []
    for idx, line in enumerate(clean_lines):
        if WAIVER_MARKER in raw_lines[idx]:
            continue
        for m in BARE_HANDLER_RE.finditer(line):
            match_text = m.group(0)
            lead_trim = 0
            while lead_trim < len(match_text) and not (
                match_text[lead_trim:].startswith(("new", "android.os.", "Handler"))
            ):
                lead_trim += 1
            before = line[: m.start() + lead_trim]
            if HANDLER_DECL_PREFIX_RE.search(before):
                continue
            violations.append(
                Violation(
                    rule="BARE_HANDLER_NO_LOOPER",
                    path=path,
                    line=idx + 1,
                    message=(
                        "Bare `Handler()` without explicit `Looper` crashes if constructed "
                        "on a Looper-less background thread"
                    ),
                )
            )
            break
    return violations


def _is_systemui_or_services_file(path: str, clean_lines: List[str]) -> bool:
    norm_parts = set(Path(path).parts)
    if norm_parts & SYSTEMUI_OR_SERVICES_PATH_PARTS:
        return True
    for line in clean_lines[:40]:
        m = PACKAGE_DECL_RE.match(line)
        if m:
            pkg = m.group(1)
            return any(
                pkg == pref or pkg.startswith(pref + ".")
                for pref in SYSTEMUI_OR_SERVICES_PKG_PREFIXES
            )
    return False


def check_settings_for_user(path: str, raw_lines: List[str], clean_lines: List[str]) -> List[Violation]:
    """Flag Settings.{System,Secure}.{get,put}{Int,Long,Float,String}(...) without ForUser in SystemUI/services."""
    if not _is_systemui_or_services_file(path, clean_lines):
        return []
    violations: List[Violation] = []
    for idx, line in enumerate(clean_lines):
        if WAIVER_MARKER in raw_lines[idx]:
            continue
        for m in SETTINGS_MISSING_FOR_USER_RE.finditer(line):
            table, op, kind = m.group(1), m.group(2), m.group(3)
            violations.append(
                Violation(
                    rule="SETTINGS_MISSING_FOR_USER",
                    path=path,
                    line=idx + 1,
                    message=(
                        f"`Settings.{table}.{op}{kind}(...)` in SystemUI/services omits explicit user; "
                        f"use `Settings.{table}.{op}{kind}ForUser(..., userId)`"
                    ),
                )
            )
    return violations


def _split_top_level_args(arg_text: str) -> List[str]:
    """Split a function call's argument string at top-level commas (ignoring trailing empty arg)."""
    args: List[str] = []
    buf: List[str] = []
    paren = 0
    bracket = 0
    brace = 0
    angle = 0
    for ch in arg_text:
        if ch == "(":
            paren += 1
        elif ch == ")":
            paren = max(0, paren - 1)
        elif ch == "[":
            bracket += 1
        elif ch == "]":
            bracket = max(0, bracket - 1)
        elif ch == "{":
            brace += 1
        elif ch == "}":
            brace = max(0, brace - 1)
        elif ch == "<":
            angle += 1
        elif ch == ">" and angle > 0:
            angle -= 1

        if ch == "," and paren == 0 and bracket == 0 and brace == 0 and angle == 0:
            args.append("".join(buf).strip())
            buf.clear()
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        args.append(tail)
    return args


def _receiver_before_dot(text: str, dot_pos: int) -> str:
    """Return receiver expression immediately preceding '.' (or '?.') at dot_pos."""
    j = dot_pos - 1
    if j >= 0 and text[j] == "?":
        j -= 1
    while j >= 0 and text[j].isspace():
        j -= 1
    if j < 0:
        return ""
    # Skip balanced call/index suffixes like LocalBroadcastManager.getInstance(ctx)
    end = j + 1
    while j >= 0:
        c = text[j]
        if c == ")":
            depth = 1
            j -= 1
            while j >= 0 and depth > 0:
                if text[j] == ")":
                    depth += 1
                elif text[j] == "(":
                    depth -= 1
                j -= 1
            continue
        if c.isalnum() or c in "_.?":
            j -= 1
            continue
        break
    return text[j + 1 : end]


def check_register_receiver_flags(path: str, raw_lines: List[str], clean_lines: List[str]) -> List[Violation]:
    """Flag 2-arg Context.registerReceiver(receiver, filter) calls missing Android 14+/17 export flags."""
    full_clean = "\n".join(clean_lines)
    if "registerReceiver" not in full_clean:
        return []
    offsets = _build_line_offsets(clean_lines)
    violations: List[Violation] = []

    for m in REGISTER_RECEIVER_RE.finditer(full_clean):
        pos = m.start()
        open_p = m.end() - 1
        close_p = _find_matching(full_clean, open_p, "(", ")")
        if close_p <= open_p or full_clean[close_p] != ")":
            continue

        start_line = _offset_to_line(offsets, pos)
        end_line = _offset_to_line(offsets, close_p)

        # Honor waiver on any line spanned by the call.
        if any(WAIVER_MARKER in raw_lines[ln - 1] for ln in range(start_line, min(end_line, len(raw_lines)) + 1)):
            continue

        # Skip method/function declarations (`fun registerReceiver(...)`, `Intent registerReceiver(...)`).
        line_start = offsets[start_line - 1]
        before_on_line = full_clean[line_start:pos]
        if REGISTER_RECEIVER_DECL_PREFIX_RE.search(before_on_line):
            continue
        after_close = full_clean[close_p + 1 :].lstrip()
        if after_close.startswith("{") or re.match(r"^throws\b", after_close):
            continue

        # Skip non-Context 2-arg helpers like BroadcastDispatcher and LocalBroadcastManager.
        k = pos - 1
        while k >= 0 and full_clean[k].isspace():
            k -= 1
        if k >= 0 and full_clean[k] == ".":
            recv_expr = _receiver_before_dot(full_clean, k).lower()
            if any(h in recv_expr for h in REGISTER_RECEIVER_HELPER_SUBSTRS):
                continue

        args = _split_top_level_args(full_clean[open_p + 1 : close_p])
        if len(args) != 2:
            continue
        # Sticky broadcast read `registerReceiver(null, filter)` does not register a receiver
        # and does not require RECEIVER_EXPORTED / RECEIVER_NOT_EXPORTED on Android 14+.
        if args[0] == "null":
            continue

        violations.append(
            Violation(
                rule="REGISTER_RECEIVER_MISSING_EXPORT_FLAG",
                path=path,
                line=start_line,
                message=(
                    "2-arg `registerReceiver(receiver, filter)` without explicit "
                    "`Context.RECEIVER_EXPORTED` or `Context.RECEIVER_NOT_EXPORTED` throws "
                    "SecurityException on Android 14+/17"
                ),
            )
        )

    return violations


def scan_file(path: Path) -> List[Violation]:
    if not path.is_file():
        return []
    suffix = path.suffix.lower()
    if suffix not in (".kt", ".java"):
        return []
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    raw_lines = content.splitlines()
    clean_lines = strip_comments_and_strings_preserve_lines(
        content, is_kotlin=(suffix == ".kt")
    ).splitlines()
    if len(clean_lines) < len(raw_lines):
        clean_lines.extend([""] * (len(raw_lines) - len(clean_lines)))

    s_path = str(path)
    violations: List[Violation] = []
    if suffix == ".kt":
        violations.extend(check_kotlin_init_order(s_path, raw_lines, clean_lines))
        violations.extend(check_compose_subcompose_intrinsic(s_path, raw_lines, clean_lines))
    violations.extend(check_bare_handler(s_path, raw_lines, clean_lines))
    violations.extend(check_settings_for_user(s_path, raw_lines, clean_lines))
    violations.extend(check_register_receiver_flags(s_path, raw_lines, clean_lines))
    return violations


def collect_git_files(repo: Path, base: str) -> List[Path]:
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo), "diff", "--name-only", "--diff-filter=ACMR", base],
            capture_output=True,
            text=True,
            check=True,
            timeout=GIT_TIMEOUT_SEC,
        )
        proc2 = subprocess.run(
            ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
            capture_output=True,
            text=True,
            check=True,
            timeout=GIT_TIMEOUT_SEC,
        )
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        detail = getattr(exc, "stderr", "") or str(exc)
        raise RuntimeError(f"git file discovery failed for --repo {repo} --base {base}: {detail.strip()}") from exc

    files: List[Path] = []
    for rel in proc.stdout.splitlines() + proc2.stdout.splitlines():
        rel = rel.strip()
        if rel.endswith((".kt", ".java")):
            files.append(repo / rel)
    return sorted(set(files))


def iter_paths(paths: Iterable[str]) -> Tuple[List[Path], List[str]]:
    out: List[Path] = []
    missing: List[str] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists():
            missing.append(raw)
        elif p.is_file():
            out.append(p)
        elif p.is_dir():
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if d not in (".git", "build", ".gradle", "out", "artifacts")]
                for fn in files:
                    if fn.endswith((".kt", ".java")):
                        out.append(Path(root) / fn)
    return sorted(set(out)), missing


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ExpressiveOS pre-flash boot-safety & Compose static gate")
    parser.add_argument("--repo", help="Git repository directory to diff against --base")
    parser.add_argument("--base", default="HEAD~1", help="Git base ref when using --repo (default: HEAD~1)")
    parser.add_argument("paths", nargs="*", help="Explicit files or directories to scan")
    args = parser.parse_args(argv)

    targets: List[Path] = []
    if args.repo:
        try:
            targets.extend(collect_git_files(Path(args.repo), args.base))
        except RuntimeError as exc:
            print(f"[ERROR] {exc}", file=sys.stderr)
            return 2
    if args.paths:
        found, missing = iter_paths(args.paths)
        if missing:
            for m in missing:
                print(f"[ERROR] path does not exist: {m}", file=sys.stderr)
            return 2
        targets.extend(found)

    targets = sorted(set(targets))
    if not targets:
        print("BOOT_SAFETY_CHECK=OK (0 files matched)")
        return 0

    all_violations: List[Violation] = []
    for target in targets:
        all_violations.extend(scan_file(target))

    if all_violations:
        for v in all_violations:
            print(f"[FAIL] {v.rule} {v.path}:{v.line}: {v.message}", file=sys.stderr)
        print(
            f"BOOT_SAFETY_CHECK=FAIL ({len(all_violations)} violation(s) across {len(targets)} file(s))",
            file=sys.stderr,
        )
        return 1

    print(f"BOOT_SAFETY_CHECK=OK (0 violations across {len(targets)} file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
