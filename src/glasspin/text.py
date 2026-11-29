"""Make hidden characters visible and diff text word by word."""

from __future__ import annotations

import difflib
import re
import unicodedata

TAG_START, TAG_END = 0xE0000, 0xE007F


def is_tag(ch: str) -> bool:
    return TAG_START <= ord(ch) <= TAG_END


def is_hidden(ch: str) -> bool:
    """Format characters (zero-width, bidi controls, BOM) and the Unicode Tags block."""
    return is_tag(ch) or unicodedata.category(ch) == "Cf"


def decode_tags(run: str) -> str:
    """Unicode tag characters U+E0020..U+E007E mirror printable ASCII; decode them."""
    return "".join(chr(ord(c) - TAG_START) if 0xE0020 <= ord(c) <= 0xE007E else "" for c in run)


def visible(text: str) -> str:
    """Render hidden characters so a reviewer can see them."""
    out: list[str] = []
    i = 0
    while i < len(text):
        ch = text[i]
        if is_tag(ch):
            j = i
            while j < len(text) and is_tag(text[j]):
                j += 1
            out.append(f' ⟦hidden tag text: "{decode_tags(text[i:j])}"⟧')
            i = j
            continue
        if is_hidden(ch):
            out.append(f"⟦U+{ord(ch):04X}⟧")
        elif ch == "\n":
            out.append(" ↵ ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


_TOKEN = re.compile(r"\s+|[^\s]+")


def inline_diff(old: str, new: str) -> str:
    """Word-level diff: [-removed-] and {+added+}, with hidden characters made visible."""
    a, b = _TOKEN.findall(visible(old)), _TOKEN.findall(visible(new))
    parts: list[str] = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if op == "equal":
            parts.append("".join(a[i1:i2]))
        if op in ("delete", "replace"):
            parts.append("[-" + "".join(a[i1:i2]) + "-]")
        if op in ("insert", "replace"):
            parts.append("{+" + "".join(b[j1:j2]) + "+}")
    return "".join(parts)
