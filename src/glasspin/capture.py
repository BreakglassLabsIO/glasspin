"""Connect to an MCP server and capture everything a model can read from it."""

from __future__ import annotations

import contextlib
import os
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import anyio
from mcp import Client, MCPError, StdioServerParameters
from mcp.client.sse import sse_client
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared._httpx_utils import create_mcp_http_client
from mcp_types import Implementation

from . import __version__


@dataclass
class Target:
    """Where the server lives: a command to launch over stdio, or a Streamable HTTP URL."""

    command: list[str] | None = None
    url: str | None = None
    transport: str = "http"  # "http" (streamable HTTP) or "sse" (legacy) for URLs
    headers: dict[str, str] = field(default_factory=dict)
    env: dict[str, str] = field(default_factory=dict)
    inherit_env: bool = False
    cwd: str | None = None
    show_server_output: bool = False

    def label(self) -> str:
        if self.url:
            return f"{self.transport}: {self.url}"
        return "stdio: " + " ".join(self.command or [])


def _dump(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


async def _paged(fetch: Callable[..., Awaitable[Any]], attr: str) -> list[Any]:
    """Follow next_cursor until the listing ends. Always bypass the client cache."""
    items: list[Any] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        result = await fetch(cursor=cursor, cache_mode="bypass")
        items.extend(getattr(result, attr))
        cursor = result.next_cursor
        if not cursor or cursor in seen:
            return items
        seen.add(cursor)


async def _optional(fetch: Callable[..., Awaitable[Any]], attr: str) -> list[Any]:
    """List a capability the server may not implement; treat 'method not found' as empty."""
    try:
        return await _paged(fetch, attr)
    except MCPError as exc:
        if getattr(exc, "code", None) == -32601:
            return []
        raise


async def _capture(target: Target, include_resources: bool) -> dict[str, Any]:
    async with contextlib.AsyncExitStack() as stack:
        if target.url and target.transport == "sse":
            transport = sse_client(target.url, headers=target.headers or None)
        elif target.url:
            http = await stack.enter_async_context(create_mcp_http_client(headers=target.headers or None))
            transport = streamable_http_client(target.url, http_client=http)
        else:
            if not target.command:
                raise ValueError("no server command given")
            env = dict(os.environ) if target.inherit_env else {}
            env.update(target.env)
            params = StdioServerParameters(
                command=target.command[0], args=target.command[1:], env=env or None, cwd=target.cwd
            )
            errlog = sys.stderr if target.show_server_output else stack.enter_context(open(os.devnull, "w"))
            transport = stdio_client(params, errlog=errlog)

        client = await stack.enter_async_context(
            Client(transport, cache=None, client_info=Implementation(name="glasspin", version=__version__))
        )

        info = client.server_info
        caps = client.server_capabilities
        server: dict[str, Any] = {}
        meta: dict[str, Any] = {"protocolVersion": client.protocol_version}
        if info is not None:
            dumped = _dump(info)
            server = {k: dumped[k] for k in ("name", "title", "description") if k in dumped}
            if "version" in dumped:
                meta["serverVersion"] = dumped["version"]

        surface: dict[str, Any] = {"server": server, "instructions": client.instructions}

        tools = await _paged(client.list_tools, "tools") if caps.tools is not None else []
        surface["tools"] = {t.name: _dump(t) for t in tools}

        if caps.prompts is not None:
            prompts = await _optional(client.list_prompts, "prompts")
            surface["prompts"] = {p.name: _dump(p) for p in prompts}
        else:
            surface["prompts"] = {}

        if caps.resources is not None:
            templates = await _optional(client.list_resource_templates, "resource_templates")
            surface["resourceTemplates"] = {r.uri_template: _dump(r) for r in templates}
            if include_resources:
                resources = await _optional(client.list_resources, "resources")
                surface["resources"] = {str(r.uri): _dump(r) for r in resources}
        else:
            surface["resourceTemplates"] = {}
            if include_resources:
                surface["resources"] = {}

        return {"surface": surface, "meta": meta}


def capture(target: Target, *, include_resources: bool = False, timeout: float = 60.0) -> dict[str, Any]:
    """Return {"surface": ..., "meta": ...} for the target server."""

    async def run() -> dict[str, Any]:
        with anyio.fail_after(timeout):
            return await _capture(target, include_resources)

    return anyio.run(run)


def http_status_hint(target: Target, timeout: float = 10.0) -> str | None:
    """For a URL target that failed: a short note on the HTTP status the server gives, if it is an error.

    The SDK turns HTTP errors into a generic "Server returned an error response", so this sends a
    bare initialize request with the same headers to find out what the server actually said.
    Never raises: it only adds to an error message.
    """
    import json
    import urllib.error
    import urllib.request

    if not target.url:
        return None
    body = {"jsonrpc": "2.0", "id": 0, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "glasspin", "version": __version__}}}
    if target.transport == "sse":
        req = urllib.request.Request(target.url, headers={**target.headers, "Accept": "text/event-stream"})
    else:
        req = urllib.request.Request(target.url, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Accept": "application/json, text/event-stream", **target.headers})
    try:
        with urllib.request.urlopen(req, timeout=timeout):
            return None
    except urllib.error.HTTPError as exc:
        status, reason = exc.code, exc.reason
    except Exception:
        return None
    hint = f"the server answered HTTP {status} {reason}".rstrip()
    if status in (401, 403):
        hint += ("; check the credentials in your headers" if target.headers
                 else "; if it needs credentials, pass them with -H 'Authorization: Bearer ...'")
    elif status == 404:
        hint += "; check the URL path (often /mcp)"
    return hint
