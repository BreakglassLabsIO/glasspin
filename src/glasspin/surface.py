"""Turn a captured surface into stable, hashable items and a lockfile."""

from __future__ import annotations

import hashlib
import json
from fnmatch import fnmatchcase
from typing import Any

LOCK_FORMAT = 1

_SECTIONS = (
    ("tools", "tool"),
    ("prompts", "prompt"),
    ("resourceTemplates", "template"),
    ("resources", "resource"),
)


def canonical(value: Any) -> bytes:
    """Deterministic JSON. No Unicode normalization: invisible characters must change the hash."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256(value: Any) -> str:
    return "sha256:" + hashlib.sha256(canonical(value)).hexdigest()


def items(surface: dict[str, Any]) -> dict[str, Any]:
    """Flatten a surface into keyed items: 'server', 'instructions', 'tool:<name>', and so on."""
    out: dict[str, Any] = {}
    if surface.get("server"):
        out["server"] = surface["server"]
    if surface.get("instructions") is not None:
        out["instructions"] = surface["instructions"]
    for section, prefix in _SECTIONS:
        for name, value in sorted((surface.get(section) or {}).items()):
            out[f"{prefix}:{name}"] = value
    return out


def prune(flat: dict[str, Any], patterns: list[str] | tuple[str, ...]) -> dict[str, Any]:
    """Drop items or fields whose path matches a glob, e.g. 'tool:*._meta' or 'resource:*'.

    Paths look like '<item key>.<field>.<field>', for example 'tool:get_note.annotations.title'.
    """
    if not patterns:
        return flat

    def hit(path: str) -> bool:
        return any(fnmatchcase(path, p) for p in patterns)

    def walk(value: Any, path: str) -> Any:
        if isinstance(value, dict):
            return {k: walk(v, f"{path}.{k}") for k, v in value.items() if not hit(f"{path}.{k}")}
        return value

    return {key: walk(value, key) for key, value in flat.items() if not hit(key)}


def build_lock(captured: dict[str, Any], *, include_resources: bool, ignore: list[str] | None = None) -> dict[str, Any]:
    ignore = list(ignore or [])
    flat = prune(items(captured["surface"]), ignore)
    options: dict[str, Any] = {"includeResources": include_resources}
    if ignore:
        options["ignore"] = ignore
    return {
        "glasspin": LOCK_FORMAT,
        "options": options,
        "observed": captured.get("meta", {}),
        "digest": sha256(flat),
        "items": {key: {"sha256": sha256(value), "value": value} for key, value in flat.items()},
    }


def lock_items(lock: dict[str, Any]) -> dict[str, Any]:
    if lock.get("glasspin") != LOCK_FORMAT:
        raise ValueError(f"unsupported lockfile format: {lock.get('glasspin')!r}")
    return {key: entry["value"] for key, entry in lock["items"].items()}


def dumps_lock(lock: dict[str, Any]) -> str:
    """ASCII-only output, so invisible characters show up as \\u escapes in code review."""
    return json.dumps(lock, indent=2, sort_keys=True, ensure_ascii=True) + "\n"
