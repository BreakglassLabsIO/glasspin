"""glasspin.toml: pin several servers with one command.

    [[server]]
    name = "notes"
    command = ["python", "server.py"]
    env = { NOTES_DB = "${NOTES_DB}" }

    [[server]]
    name = "fernway"
    url = "https://mcp.example.com/mcp"
    headers = { Authorization = "Bearer ${FERNWAY_TOKEN}" }
    lockfile = "locks/fernway.lock.json"
    ignore = ["tool:*._meta"]

${VAR} is read from the environment, so tokens stay out of the file.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from .capture import Target

_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_KEYS = {"name", "command", "url", "transport", "headers", "env", "inherit_env", "cwd",
         "lockfile", "ignore", "resources", "timeout"}


class ConfigError(ValueError):
    pass


@dataclass
class ServerConfig:
    name: str
    target: Target
    lockfile: str
    ignore: list[str] = field(default_factory=list)
    resources: bool = False
    timeout: float = 60.0


def _expand(value: str, where: str) -> str:
    def sub(m: re.Match[str]) -> str:
        var = m.group(1)
        if var not in os.environ:
            raise ConfigError(f"{where}: environment variable {var} is not set")
        return os.environ[var]

    return _VAR.sub(sub, value)


def _strings(value: Any, where: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a table of strings")
    return {str(k): _expand(str(v), f"{where}.{k}") for k, v in value.items()}


def load(path: str | Path) -> list[ServerConfig]:
    path = Path(path)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc
    entries = data.get("server")
    if not isinstance(entries, list) or not entries:
        raise ConfigError(f"{path}: add at least one [[server]] table")
    base = path.parent
    servers: list[ServerConfig] = []
    names: set[str] = set()
    for i, raw in enumerate(entries):
        where = f"server[{i}]"
        unknown = set(raw) - _KEYS
        if unknown:
            raise ConfigError(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")
        name = raw.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[\w.-]+", name):
            raise ConfigError(f"{where}: 'name' is required (letters, digits, '.', '_' or '-')")
        if name in names:
            raise ConfigError(f"{where}: duplicate name {name!r}")
        names.add(name)
        command, url = raw.get("command"), raw.get("url")
        if bool(command) == bool(url):
            raise ConfigError(f"{where} ({name}): give exactly one of 'command' or 'url'")
        if command is not None and (not isinstance(command, list) or not all(isinstance(c, str) for c in command)):
            raise ConfigError(f"{where} ({name}): 'command' must be a list of strings")
        transport = raw.get("transport", "http")
        if transport not in ("http", "sse"):
            raise ConfigError(f"{where} ({name}): 'transport' must be 'http' or 'sse'")
        target = Target(
            command=[_expand(c, f"{where}.command") for c in command] if command else None,
            url=_expand(url, f"{where}.url") if url else None,
            transport=transport,
            headers=_strings(raw.get("headers", {}), f"{where}.headers"),
            env=_strings(raw.get("env", {}), f"{where}.env"),
            inherit_env=bool(raw.get("inherit_env", False)),
            cwd=str(base / raw["cwd"]) if raw.get("cwd") else None,
        )
        lockfile = raw.get("lockfile") or f"mcp-surface.{name}.lock.json"
        servers.append(ServerConfig(
            name=name,
            target=target,
            lockfile=str(base / lockfile),
            ignore=list(raw.get("ignore", [])),
            resources=bool(raw.get("resources", False)),
            timeout=float(raw.get("timeout", 60.0)),
        ))
    return servers
