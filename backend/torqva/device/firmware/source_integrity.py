"""Pure helpers that define what "the same source text" means across the Code Editor, the workspace, the revisions and the build.

One text has one identity: ``(bytes, lines, sha256)`` of its LF-normalised UTF-8 form. Every stage that stores, shows or compiles a source file uses these functions, so a
file that arrives, is stored, is built and is read back can be compared byte for byte.

* line endings: CRLF and a lone CR both become LF (``normalise_text``); the line count therefore does not depend on the sender's platform;
* ``lines`` counts the way the editor's text model does: the number of LF characters plus one (an empty text has 1 line, ``"a\\n"`` has 2);
* a leading UTF-8 byte order mark is not part of the text (``strip_bom``); NUL bytes and lone surrogates (not encodable as UTF-8) are refused (``check_text``).
No file or network access happens here.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from typing import Any, Dict, List, Optional, Tuple

BOM = "﻿"
MAX_DIFF_LINES = 8000      # a side with more lines than this is not diffed (the answer says so)


class InvalidText(ValueError):
    """The text cannot be stored as source. ``code`` is a stable machine-readable reason."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code, self.detail = code, detail


def normalise_text(text: str) -> str:
    """CRLF and lone CR -> LF. Idempotent."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def strip_bom(text: str) -> Tuple[str, bool]:
    """Remove ONE leading byte order mark. Returns (text, removed)."""
    if text.startswith(BOM):
        return text[1:], True
    return text, False


def check_text(text: str) -> None:
    """Refuse text that is not valid source: a NUL byte, or a lone surrogate that cannot be encoded as UTF-8 (a JSON ``"\\ud800"`` reaches Python as such a str)."""
    if "\x00" in text:
        raise InvalidText("BINARY_CONTENT", "the text contains a NUL byte: this is not a source file")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError as e:
        raise InvalidText("INVALID_TEXT", f"the text contains a character that cannot be stored as UTF-8 (position {e.start})") from e


def text_stats(text: str) -> Dict[str, Any]:
    """bytes / lines / sha256 of the text AS GIVEN (call ``normalise_text`` first when the identity of a stored file is wanted)."""
    data = text.encode("utf-8")
    return {"bytes": len(data), "lines": text.count("\n") + 1, "sha256": hashlib.sha256(data).hexdigest()}


def prepare_text(text: str) -> Tuple[str, bool, bool]:
    """The stored form of an incoming text: validated, BOM removed, line endings normalised. Returns (text, bom_removed, eol_converted)."""
    check_text(text)
    text, bom = strip_bom(text)
    norm = normalise_text(text)
    return norm, bom, norm != text


def _range(start: int, stop: int) -> str:
    """The ``start,length`` of a unified-diff hunk header (1-based)."""
    length = stop - start
    begin = start + 1
    if length == 1:
        return str(begin)
    return f"{begin if length else start},{length}"


def unified_diff(old: str, new: str, old_name: str, new_name: str) -> Dict[str, Any]:
    """Line diff of two texts (``old`` -> ``new``): ``{status, added, removed, patch, truncated}``. ``status`` is ``same`` only when the texts are identical (a
    difference in the final newline alone is a change)."""
    if old == new:
        return {"status": "same", "added": 0, "removed": 0, "patch": "", "truncated": False}
    a, b = old.split("\n"), new.split("\n")
    if len(a) > MAX_DIFF_LINES or len(b) > MAX_DIFF_LINES:
        return {"status": "changed", "added": 0, "removed": 0, "patch": "", "truncated": True}
    # SequenceMatcher with autojunk off: with it on, the many blank lines of a real source file count as "popular" junk and the diff of a one-line change comes out wrong.
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=False)
    lines = [f"--- {old_name}", f"+++ {new_name}"]
    added = removed = 0
    for group in matcher.get_grouped_opcodes(3):
        first, last = group[0], group[-1]
        lines.append(f"@@ -{_range(first[1], last[2])} +{_range(first[3], last[4])} @@")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines += [" " + x for x in a[i1:i2]]
                continue
            if tag in ("replace", "delete"):
                lines += ["-" + x for x in a[i1:i2]]
                removed += i2 - i1
            if tag in ("replace", "insert"):
                lines += ["+" + x for x in b[j1:j2]]
                added += j2 - j1
    return {"status": "changed", "added": added, "removed": removed, "patch": "\n".join(lines), "truncated": False}


def diff_files(old: Optional[str], new: Optional[str], old_name: str, new_name: str) -> Dict[str, Any]:
    """Like ``unified_diff`` for a file that may be absent on a side: ``added`` (absent in ``old``), ``removed`` (absent in ``new``), ``changed`` or ``same``."""
    if old is None and new is None:
        return {"status": "same", "added": 0, "removed": 0, "patch": "", "truncated": False}
    if old is None:
        d = unified_diff("", new or "", "/dev/null", new_name)
        return {**d, "status": "added", "removed": 0}
    if new is None:
        d = unified_diff(old, "", old_name, "/dev/null")
        return {**d, "status": "removed", "added": 0}
    return unified_diff(old, new, old_name, new_name)


def paths_changed(a: Dict[str, Optional[str]], b: Dict[str, Optional[str]]) -> List[str]:
    """Sorted keys whose value differs between two overlays."""
    return sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))


def _code_only(text: str) -> str:
    """The text without comments and string/char literals (enough to count braces and preprocessor conditionals; not a C++ parser)."""
    out: List[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        two = text[i:i + 2]
        if two == "//":
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif two == "/*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
        elif c in "\"'":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def structure_warnings(path: str, text: str) -> List[str]:
    """Advisory only (nothing is refused): signs that a saved source file was cut off, the failure the owner met repeatedly (a clean prefix of the real file ends mid-way through an #if).
    Unbalanced braces/parentheses, an unclosed #if/#ifdef/#ifndef, and a src/main.cpp without setup() or loop()."""
    code = _code_only(text)
    out: List[str] = []
    depth = {"{": code.count("{") - code.count("}"), "(": code.count("(") - code.count(")")}
    if depth["{"] != 0:
        out.append(f"{path}: {abs(depth['{'])} {'unclosed' if depth['{'] > 0 else 'extra closing'} brace(s): the file may be incomplete")
    if depth["("] != 0:
        out.append(f"{path}: {abs(depth['('])} {'unclosed' if depth['('] > 0 else 'extra closing'} parenthesis(es): the file may be incomplete")
    opened = len(re.findall(r"^\s*#\s*if(?:def|ndef)?\b", code, re.M))
    closed = len(re.findall(r"^\s*#\s*endif\b", code, re.M))
    if opened != closed:
        out.append(f"{path}: {opened} #if/#ifdef/#ifndef but {closed} #endif: the file may be cut off")
    if path == "src/main.cpp" and not (re.search(r"\bvoid\s+setup\s*\(", code) and re.search(r"\bvoid\s+loop\s*\(", code)):
        out.append("src/main.cpp does not define setup() and loop(): a build will fail at the link step")
    return out
