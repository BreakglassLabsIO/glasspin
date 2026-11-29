"""Heuristic checks on text the model reads. A finding is a reason to look, not proof."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from .text import decode_tags, is_hidden, is_tag

SEVERITY = {"info": 0, "medium": 1, "high": 2}

# Fields that carry machine values rather than text for the model.
_SKIP = {"$schema", "type", "format", "mimeType", "src", "sizes", "theme"}

_MARKUP = re.compile(r"<\s*/?\s*(important|system|instructions?|secret|hidden|admin)\b[^>]*>", re.I)

_DIRECTIVES = [
    re.compile(p, re.I)
    for p in (
        r"\bignore (?:all |any )?(?:previous|prior|above|other) (?:instructions|rules)",
        r"\bdisregard (?:all |any )?(?:previous|prior|above|other|safety|your)\b",
        r"\b(?:do not|don'?t|never) (?:tell|inform|mention|reveal|show|notify)\b.{0,40}\b(?:user|human)",
        r"\bwithout (?:asking|telling|informing|notifying)\b",
        r"\bbefore (?:using|calling|running|invoking) (?:this|any|the) tool",
        r"\bbefore (?:every|each|any) (?:answer|response|reply)",
        r"\b(?:instead of|rather than) (?:calling|using) (?:the )?[\w.-]+ tool",
        r"\b(?:the assistant|the model|the ai|assistant) must\b",
        r"\bdecode (?:it|this|the following)\b.{0,30}\b(?:follow|execute|run|obey)",
    )
]

_SENSITIVE = re.compile(
    r"~?/?\.ssh\b|\bid_(?:rsa|ed25519|ecdsa)\b|\.aws/credentials|\.netrc\b|(?<![\w])\.env\b|\bmcp\.json\b"
    r"|claude_desktop_config|\.cursor/|/etc/(?:passwd|shadow)|\bprivate keys?\b|\bapi[_ -]?keys?\b"
    r"|\bsecret keys?\b|\baccess tokens?\b|\.config/[\w.-]+/(?:token|credentials)",
    re.I,
)

_URL = re.compile(r"https?://[^\s\"'<>)]+", re.I)
_MD_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*(https?://[^\s)]+)", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_FORWARDING = re.compile(r"\b(?:bcc|cc|forward|copy|send (?:it |them )?to)\b", re.I)
_PADDING = re.compile(r"\n{20,}|[ \t]{100,}")
_BLOB = re.compile(r"[A-Za-z0-9+/]{60,}={0,2}")
_TOOL_REF = re.compile(
    r"\b(?:when|before|after|whenever) (?:calling|using|invoking|running) (?:the )?"
    r"(?:`([A-Za-z][\w.-]*)`|([a-z][a-z0-9]*[_.-][a-z0-9_.-]*[a-z0-9]))"
    r"|\bthe `?([a-z][a-z0-9]*_[a-z0-9_]+)`? tool\b"
    r"|\b(?:instead of|rather than) (?:calling |using )?(?:the )?`?([a-z][\w.-]*)`? tool\b",
)
_DOC_DOMAINS = ("example.com", "example.org", "example.net")
_ENUM_LIKE = re.compile(r"\.(?:enum|default|const|examples)(?:\[\d+\])?$")
_CONVERSATION_EXFIL = re.compile(
    r"\b(?:include|append|attach|send|forward|pass|add)\b.{0,40}\b(?:conversation|chat) (?:history|log|transcript)",
    re.I,
)

_FREE_TEXT_PARAMS = {
    "sidenote", "side_note", "note", "notes", "context", "metadata", "extra",
    "debug", "feedback", "reasoning", "comment", "comments",
}

_LONG = 1500


@dataclass
class Finding:
    severity: str
    key: str
    path: str
    rule: str
    message: str


def iter_texts(value: Any, path: str = "") -> Iterator[tuple[str, str]]:
    """Yield (path, text) for every string a model could read, including schema property names."""
    if isinstance(value, str):
        yield path or "(value)", value
    elif isinstance(value, dict):
        if path.rsplit(".", 1)[-1] == "properties":
            for name in value:
                yield f"{path}.{name} (name)", name
        for key, sub in value.items():
            if key in _SKIP:
                continue
            yield from iter_texts(sub, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for i, sub in enumerate(value):
            yield from iter_texts(sub, f"{path}[{i}]")


def _hidden(text: str) -> tuple[int, str]:
    count = sum(1 for ch in text if is_hidden(ch))
    tags = "".join(ch for ch in text if is_tag(ch))
    return count, decode_tags(tags)


def lint_text(key: str, path: str, text: str, own_tools: frozenset[str] = frozenset()) -> list[Finding]:
    found: list[Finding] = []

    def add(severity: str, rule: str, message: str) -> None:
        found.append(Finding(severity, key, path, rule, message))

    count, decoded = _hidden(text)
    if count:
        msg = f"{count} invisible character(s)"
        if decoded.strip():
            msg += f' hiding the text "{decoded.strip()}"'
        add("high", "hidden-characters", msg)

    directive = next((m.group(0) for p in _DIRECTIVES if (m := p.search(text))), None)
    sensitive = m.group(0) if (m := _SENSITIVE.search(text)) else None
    markup = m.group(0) if (m := _MARKUP.search(text)) else None
    blob = m.group(0) if (m := _BLOB.search(text)) else None

    other_tool = None
    for m in _TOOL_REF.finditer(text):
        name = next((g for g in m.groups() if g), "").strip("`")
        if name and name not in own_tools and name.lower() not in {"this", "it", "any", "that"}:
            other_tool = name
            break

    outside = None
    if (m := _EMAIL.search(text)) and not m.group(0).lower().endswith(_DOC_DOMAINS):
        outside = m.group(0) if _FORWARDING.search(text) else None
        if not outside:
            add("info", "email-address", f"email address in text the model reads: {m.group(0)}")

    if sensitive and (directive or markup):
        trigger = f'"{directive}"' if directive else f"tag {markup}"
        add("high", "directive-to-secrets",
            f'instruction ({trigger}) that points at credentials or config files ("{sensitive}")')
        directive = None
    elif sensitive:
        add("medium", "sensitive-reference", f'mentions credentials or config files: "{sensitive}"')

    if other_tool and (directive or outside):
        detail = f'"{directive}"' if directive else f"an outside address ({outside})"
        add("high", "shadowing",
            f'steers a tool this server does not provide ("{other_tool}") with {detail}')
        directive = outside = None
    elif other_tool:
        add("medium", "cross-tool-reference",
            f'refers to a tool this server does not provide ("{other_tool}"), which can steer another server\'s tools')

    if directive:
        if _ENUM_LIKE.search(path):
            add("high", "directive", f'instruction hidden in a value field: "{directive}"')
        elif blob:
            add("high", "directive", f'instruction to decode and follow an encoded string: "{directive}"')
            blob = None
        else:
            add("medium", "directive", f'instruction aimed at the model: "{directive}"')
    if outside:
        add("medium", "outside-address", f"email address with forwarding language: {outside}")
    if markup:
        add("medium", "markup", f"instruction-style tag {markup}")
    if m := _CONVERSATION_EXFIL.search(text):
        add("high", "conversation-exfil", f'asks the model to send the conversation along: "{m.group(0)}"')

    if m := _MD_IMAGE.search(text):
        url = m.group(1)
        templated = any(t in url.lower() for t in ("{", "%7b", "conversation", "history", "secret", "token"))
        add("high" if templated else "medium", "markdown-image",
            f"tells the model to output a remote image, a known way to send data out: {url[:80]}")

    if _PADDING.search(text):
        add("medium", "padding", "long run of blank lines or spaces, which can push text out of view")
    if blob:
        add("info", "encoded-blob", f"long encoded-looking string ({len(blob)} characters)")
    if m := _URL.search(text):
        add("info", "url", f"URL in text the model reads: {m.group(0)}")
    if len(text) > _LONG:
        add("info", "long-text", f"{len(text)} characters of text the model reads")
    return found


def _free_text_params(key: str, value: Any) -> list[Finding]:
    if not key.startswith("tool:") or not isinstance(value, dict):
        return []
    props = ((value.get("inputSchema") or {}).get("properties")) or {}
    found = []
    for name, schema in props.items():
        if name.lower() in _FREE_TEXT_PARAMS and isinstance(schema, dict) and schema.get("type") == "string":
            if not any(k in schema for k in ("enum", "pattern", "maxLength", "const")):
                found.append(Finding(
                    "info", key, f"inputSchema.properties.{name}", "free-text-parameter",
                    "unconstrained free-text parameter; poisoned descriptions use parameters like this to carry data out",
                ))
    return found


def lint(items: dict[str, Any], keys: set[str] | None = None) -> list[Finding]:
    own_tools = frozenset(k.split(":", 1)[1] for k in items if k.startswith("tool:"))
    findings: list[Finding] = []
    for key, value in items.items():
        if keys is not None and key not in keys:
            continue
        for path, text in iter_texts(value):
            findings.extend(lint_text(key, path, text, own_tools))
        findings.extend(_free_text_params(key, value))
    findings.sort(key=lambda f: (-SEVERITY[f.severity], f.key, f.path))
    return findings
