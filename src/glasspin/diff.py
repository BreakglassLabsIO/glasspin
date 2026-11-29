"""Compare two flattened surfaces field by field."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

APPROVAL_HINTS = {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}


class _Missing:
    def __repr__(self) -> str:
        return "(absent)"


MISSING: Any = _Missing()


@dataclass
class FieldChange:
    path: str
    old: Any
    new: Any
    note: str | None = None


@dataclass
class Change:
    kind: str  # "added" | "removed" | "changed"
    key: str
    fields: list[FieldChange] = field(default_factory=list)


def _note(path: str, old: Any, new: Any) -> str | None:
    last = path.rsplit(".", 1)[-1]
    if last in APPROVAL_HINTS:
        return "approval hint: clients may use it to decide whether to ask before running the tool"
    parts = path.split(".")
    if len(parts) >= 2 and parts[-2] == "properties" and "inputSchema" in parts and old is MISSING:
        return "new parameter the model will fill in"
    if path.endswith("inputSchema.required"):
        return "required parameters changed"
    return None


def _same(a: Any, b: Any) -> bool:
    # bool is a subclass of int in Python; True == 1 must still count as a change.
    return type(a) is type(b) and a == b


def _walk(old: Any, new: Any, path: str, out: list[FieldChange]) -> None:
    if isinstance(old, dict) and isinstance(new, dict):
        for key in sorted(set(old) | set(new)):
            sub = f"{path}.{key}" if path else key
            _walk(old.get(key, MISSING), new.get(key, MISSING), sub, out)
        return
    if old is MISSING and new is MISSING:
        return
    if _same(old, new):
        return
    out.append(FieldChange(path or "(value)", old, new, _note(path, old, new)))


def diff_items(old: dict[str, Any], new: dict[str, Any]) -> list[Change]:
    changes: list[Change] = []
    for key in sorted(set(old) | set(new)):
        if key not in new:
            changes.append(Change("removed", key))
        elif key not in old:
            changes.append(Change("added", key))
        else:
            fields: list[FieldChange] = []
            _walk(old[key], new[key], "", fields)
            if fields:
                changes.append(Change("changed", key, fields))
    return changes
