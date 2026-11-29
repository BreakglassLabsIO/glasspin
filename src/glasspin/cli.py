"""Command line: lock, check, show, lint, diff."""

from __future__ import annotations

import argparse
import builtins
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .capture import Target, capture, http_status_hint
from .config import ConfigError, ServerConfig, load
from .diff import MISSING, Change, diff_items
from .lint import SEVERITY, Finding, lint
from .surface import build_lock, dumps_lock, items, lock_items, prune
from .text import inline_diff, visible

OK, FAIL, ERROR = 0, 1, 2
DEFAULT_LOCK = "mcp-surface.lock.json"
_GROUP = getattr(builtins, "BaseExceptionGroup", ())  # Python 3.11+


# ---------- argument parsing ----------

def _target_options(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("server (give --url, the launch command after --, or --config)")
    g.add_argument("--url", help="remote endpoint, e.g. https://example.com/mcp")
    g.add_argument("--transport", choices=["http", "sse"], default="http",
                   help="for --url: streamable HTTP (default) or the legacy SSE transport")
    g.add_argument("-H", "--header", action="append", default=[], metavar="'NAME: VALUE'",
                   help="HTTP header, repeatable (e.g. an Authorization header)")
    g.add_argument("--env", action="append", default=[], metavar="KEY[=VALUE]",
                   help="environment variable for a stdio server; KEY alone copies it from your environment")
    g.add_argument("--inherit-env", action="store_true",
                   help="pass your whole environment to a stdio server (default: the SDK's safe minimum)")
    g.add_argument("--cwd", help="working directory for a stdio server")
    g.add_argument("--show-server-output", action="store_true", help="show the server's stderr")
    g.add_argument("--timeout", type=float, default=60.0, help="seconds before giving up (default 60)")


def _config_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("-c", "--config", help="glasspin.toml listing several servers")
    p.add_argument("--server", action="append", default=[], metavar="NAME",
                   help="with --config: only these servers (repeatable)")


_SEVERITIES = ["high", "medium", "info", "none"]


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="glasspin",
        description="Pin everything an MCP server shows the model, and fail CI when it changes.",
        epilog="Example: glasspin lock -- python server.py && glasspin check -- python server.py",
    )
    p.add_argument("--version", action="version", version=f"glasspin {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    lk = sub.add_parser("lock", help="capture the server and write the lockfile")
    _target_options(lk)
    _config_options(lk)
    lk.add_argument("-l", "--lockfile", default=DEFAULT_LOCK)
    lk.add_argument("--resources", action="store_true", help="also pin the static resource list")
    lk.add_argument("--ignore", action="append", default=[], metavar="GLOB",
                    help="leave out items or fields that change for harmless reasons, e.g. 'tool:*._meta' (repeatable)")
    lk.add_argument("--fail-on", choices=_SEVERITIES, default="high",
                    help="refuse to lock when lint finds this severity or worse (default high)")
    lk.add_argument("--force", action="store_true", help="write the lockfile even if lint fails")

    ck = sub.add_parser("check", help="compare the live server with the lockfile")
    _target_options(ck)
    _config_options(ck)
    ck.add_argument("-l", "--lockfile", default=DEFAULT_LOCK)
    ck.add_argument("--fail-on", choices=_SEVERITIES, default="high",
                    help="lint severity that fails the check (default high)")
    ck.add_argument("--lint-all", action="store_true", help="lint the whole surface, not only what changed")
    ck.add_argument("--json", action="store_true", help="machine-readable output")

    sh = sub.add_parser("show", help="print the captured surface as JSON")
    _target_options(sh)
    sh.add_argument("--resources", action="store_true")

    ln = sub.add_parser("lint", help="lint the whole surface without a lockfile")
    _target_options(ln)
    ln.add_argument("--fail-on", choices=_SEVERITIES, default="high")
    ln.add_argument("--json", action="store_true")

    df = sub.add_parser("diff", help="compare two lockfiles offline")
    df.add_argument("old")
    df.add_argument("new")
    df.add_argument("--json", action="store_true")
    return p


def _target(args: argparse.Namespace, command: list[str] | None) -> Target:
    if bool(args.url) == bool(command):
        raise SystemExit("glasspin: give either --url or a server command after -- (or use --config)")
    headers: dict[str, str] = {}
    for h in args.header:
        name, sep, value = h.partition(":")
        if not sep:
            raise SystemExit(f"glasspin: header must look like 'Name: value', got {h!r}")
        headers[name.strip()] = value.strip()
    env: dict[str, str] = {}
    for e in args.env:
        k, sep, v = e.partition("=")
        env[k] = v if sep else os.environ.get(k, "")
    return Target(command=command, url=args.url, transport=args.transport, headers=headers, env=env,
                  inherit_env=args.inherit_env, cwd=args.cwd, show_server_output=args.show_server_output)


# ---------- output ----------

def _fmt(value: Any) -> str:
    if value is MISSING:
        return "(absent)"
    if isinstance(value, str):
        return visible(value)
    return visible(json.dumps(value, sort_keys=True, ensure_ascii=False))


def _label(key: str) -> str:
    kind, _, name = key.partition(":")
    return f"{kind} {name}" if name else kind


def print_changes(changes: list[Change], new_items: dict[str, Any]) -> None:
    for c in changes:
        if c.kind == "added":
            print(f"  + {_label(c.key)}  (new)")
            value = new_items[c.key]
            desc = value.get("description") if isinstance(value, dict) else value
            if isinstance(desc, str):
                print(f"      {visible(desc)[:300]}")
        elif c.kind == "removed":
            print(f"  - {_label(c.key)}  (removed)")
        else:
            print(f"  ~ {_label(c.key)}")
            for f in c.fields:
                if isinstance(f.old, str) and isinstance(f.new, str):
                    print(f"      {f.path}: {inline_diff(f.old, f.new)}")
                else:
                    print(f"      {f.path}: {_fmt(f.old)} → {_fmt(f.new)}")
                if f.note:
                    print(f"        ^ {f.note}")


def print_findings(findings: list[Finding]) -> None:
    for f in findings:
        print(f"  {f.severity.upper():<7} {_label(f.key)} · {f.path} · {f.message}")


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def _github(name: str, changes: list[Change], findings: list[Finding], threshold: int, as_json: bool = False) -> None:
    """Print GitHub Actions error annotations. With --json they go to stderr, so stdout stays valid JSON."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        return
    out = sys.stderr if as_json else sys.stdout
    prefix = f"{name}: " if name else ""
    for c in changes:
        print(f"::error title=glasspin drift::{_gh_escape(f'{prefix}{c.kind} {_label(c.key)}')}", file=out)
    for f in findings:
        if SEVERITY[f.severity] >= threshold:
            print(f"::error title=glasspin lint::{_gh_escape(f'{prefix}{_label(f.key)} {f.path}: {f.message}')}", file=out)


def _as_json(result: str, changes: list[Change], findings: list[Finding], extra: dict[str, Any]) -> dict[str, Any]:
    def val(v: Any) -> Any:
        return None if v is MISSING else v

    return {
        "result": result,
        **extra,
        "changes": [
            {"kind": c.kind, "key": c.key,
             "fields": [{"path": f.path, "old": val(f.old), "new": val(f.new), "note": f.note,
                         "absent": "old" if f.old is MISSING else "new" if f.new is MISSING else None}
                        for f in c.fields]}
            for c in changes
        ],
        "findings": [f.__dict__ for f in findings],
    }


def _threshold(name: str) -> int:
    return 99 if name == "none" else SEVERITY[name]


def _report(changes: list[Change], findings: list[Finding], new_items: dict[str, Any], threshold: int,
            as_json: bool, extra: dict[str, Any], header: str,
            pass_message: str = "PASS: no changes since the lockfile.", name: str = "") -> tuple[int, dict]:
    lint_fail = any(SEVERITY[f.severity] >= threshold for f in findings)
    result = "drift" if changes else "lint" if lint_fail else "pass"
    payload = _as_json(result, changes, findings, extra)
    if not as_json:
        print(header)
        if changes:
            print(f"\nDRIFT · {len(changes)} change(s) since the lockfile")
            print_changes(changes, new_items)
        if findings:
            print("\nLINT")
            print_findings(findings)
        print()
        if changes:
            print("FAIL. If these changes are intended, review them, run `glasspin lock`, "
                  "and commit the new lockfile so the change shows up in code review.")
        elif lint_fail:
            print("FAIL: lint findings at or above the threshold.")
        else:
            print(pass_message)
    _github(name, changes, findings, threshold, as_json)
    return (FAIL if result != "pass" else OK), payload


# ---------- commands for one server ----------

def do_lock(target: Target, lockfile: str, *, resources: bool, ignore: list[str], fail_on: str,
            force: bool, timeout: float) -> int:
    captured = capture(target, include_resources=resources, timeout=timeout)
    flat = prune(items(captured["surface"]), ignore)
    findings = lint(flat)
    threshold = _threshold(fail_on)
    blocking = [f for f in findings if SEVERITY[f.severity] >= threshold]
    print(f"glasspin lock · {target.label()}")
    print(f"Captured {len(flat)} items ({sum(k.startswith('tool:') for k in flat)} tools).")
    if findings:
        print("\nLINT")
        print_findings(findings)
    if blocking and not force:
        print(f"\nNot written: {len(blocking)} finding(s) at '{fail_on}' or worse. "
              "Review them; use --force to lock anyway.")
        return FAIL
    lock = build_lock(captured, include_resources=resources, ignore=ignore)
    path = Path(lockfile)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps_lock(lock), encoding="utf-8")
    print(f"\nWrote {lockfile} ({lock['digest'][:19]}…). Commit it next to your server code.")
    return OK


def do_check(target: Target, lockfile: str, *, fail_on: str, lint_all: bool, as_json: bool,
             timeout: float, name: str = "") -> tuple[int, dict]:
    path = Path(lockfile)
    if not path.exists():
        msg = f"no lockfile at {path}; run `glasspin lock` first"
        if not as_json:
            print(f"glasspin: {msg}", file=sys.stderr)
        return ERROR, {"result": "error", "error": msg, "target": target.label(), "lockfile": str(path)}
    lock = json.loads(path.read_text(encoding="utf-8"))
    old = lock_items(lock)
    options = lock.get("options", {})
    captured = capture(target, include_resources=bool(options.get("includeResources")), timeout=timeout)
    new = prune(items(captured["surface"]), options.get("ignore", []))
    changes = diff_items(old, new)
    scope = None if lint_all else {c.key for c in changes if c.kind != "removed"}
    findings = lint(new, scope)
    label = f"{name} · " if name else ""
    header = f"glasspin check · {label}{target.label()}\nLockfile: {path} ({lock['digest'][:19]}…)"
    extra = {"target": target.label(), "lockfile": str(path), **({"server": name} if name else {})}
    return _report(changes, findings, new, _threshold(fail_on), as_json, extra, header, name=name)


def _describe_error(exc: BaseException, target: Target | None) -> str:
    detail: BaseException = exc
    while isinstance(detail, _GROUP) and detail.exceptions:
        detail = detail.exceptions[0]
    msg = f"{type(detail).__name__}: {detail}".rstrip(": ")
    if isinstance(detail, TimeoutError):
        msg = ("TimeoutError: the server didn't answer in time. Launchers such as npx and uvx download the "
               "package on first run: try a longer --timeout, and --show-server-output to see what it's doing")
    elif target is not None and target.command and "closed" in str(detail).lower():
        msg += " (the server exited early; rerun with --show-server-output to see why)"
    elif target is not None and target.url and type(detail).__name__ == "MCPError":
        # The SDK hides the HTTP status behind a generic error; ask the server directly.
        if hint := http_status_hint(target):
            msg += f" ({hint})"
    return msg


# ---------- command dispatch ----------

def _selected(args: argparse.Namespace) -> list[ServerConfig]:
    servers = load(args.config)
    if args.server:
        wanted = set(args.server)
        missing = wanted - {s.name for s in servers}
        if missing:
            raise ConfigError(f"no server named {', '.join(sorted(missing))} in {args.config}")
        servers = [s for s in servers if s.name in wanted]
    return servers


def _run_config(args: argparse.Namespace) -> int:
    servers = _selected(args)
    worst = OK
    results: list[dict] = []
    for i, s in enumerate(servers):
        if not getattr(args, "json", False) and i:
            print("\n" + "-" * 60 + "\n")
        try:
            if args.cmd == "lock":
                code = do_lock(s.target, s.lockfile, resources=s.resources, ignore=s.ignore,
                               fail_on=args.fail_on, force=args.force, timeout=s.timeout)
            else:
                code, payload = do_check(s.target, s.lockfile, fail_on=args.fail_on, lint_all=args.lint_all,
                                         as_json=args.json, timeout=s.timeout, name=s.name)
                results.append(payload)
        except Exception as exc:  # keep going so one broken server doesn't hide the others
            msg = _describe_error(exc, s.target)
            print(f"glasspin: {s.name}: {msg}", file=sys.stderr)
            results.append({"server": s.name, "result": "error", "error": msg})
            code = ERROR
        worst = max(worst, code)
    if args.cmd == "check" and args.json:
        print(json.dumps(results, indent=2, ensure_ascii=True))
    return worst


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    command: list[str] | None = None
    if "--" in argv:
        i = argv.index("--")
        command, argv = argv[i + 1:] or None, argv[:i]
    args = _parser().parse_args(argv)
    target: Target | None = None
    try:
        if args.cmd == "diff":
            old = lock_items(json.loads(Path(args.old).read_text(encoding="utf-8")))
            new = lock_items(json.loads(Path(args.new).read_text(encoding="utf-8")))
            changes = diff_items(old, new)
            findings = lint(new, {c.key for c in changes if c.kind != "removed"})
            code, payload = _report(changes, findings, new, SEVERITY["high"], args.json,
                                    {"old": args.old, "new": args.new}, f"glasspin diff · {args.old} → {args.new}")
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=True))
            return code

        if getattr(args, "config", None):
            if command or args.url:
                raise SystemExit("glasspin: use either --config or a single server, not both")
            return _run_config(args)

        target = _target(args, command)
        if args.cmd == "lock":
            return do_lock(target, args.lockfile, resources=args.resources, ignore=args.ignore,
                           fail_on=args.fail_on, force=args.force, timeout=args.timeout)
        if args.cmd == "check":
            code, payload = do_check(target, args.lockfile, fail_on=args.fail_on, lint_all=args.lint_all,
                                     as_json=args.json, timeout=args.timeout)
            if args.json:
                print(json.dumps(payload, indent=2, ensure_ascii=True))
            return code
        captured = capture(target, include_resources=getattr(args, "resources", False), timeout=args.timeout)
        if args.cmd == "show":
            print(json.dumps(captured, indent=2, sort_keys=True, ensure_ascii=True))
            return OK
        flat = items(captured["surface"])
        code, payload = _report([], lint(flat), flat, _threshold(args.fail_on), args.json,
                                {"target": target.label()}, f"glasspin lint · {target.label()}",
                                pass_message="PASS: no lint findings at or above the threshold.")
        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=True))
        return code
    except SystemExit:
        raise
    except ConfigError as exc:
        print(f"glasspin: {exc}", file=sys.stderr)
        return ERROR
    except BrokenPipeError:  # output piped into head or similar
        return OK
    except Exception as exc:  # report connection and protocol errors without a traceback
        print(f"glasspin: {_describe_error(exc, target)}", file=sys.stderr)
        return ERROR


if __name__ == "__main__":
    sys.exit(main())
