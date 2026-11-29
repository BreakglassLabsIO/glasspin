"""Run glasspin against real MCP servers and report determinism, drift and lint noise.

Usage: python eval/real_servers.py servers.json
servers.json: [{"name": "...", "command": ["..."], "env": {"K": "V"}}, ...]
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from glasspin.cli import main


def run(argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = main(argv)
    return code, buf.getvalue()


def evaluate(server: dict) -> dict:
    env_args: list[str] = []
    for k, v in server.get("env", {}).items():
        env_args += ["--env", f"{k}={v}"]
    cmd = ["--", *server["command"]]
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp) / "a.json", Path(tmp) / "b.json"
        code_a, _ = run(["lock", "-l", str(a), "--force", *env_args, *cmd])
        code_b, _ = run(["lock", "-l", str(b), "--force", *env_args, *cmd])
        if code_a != 0 or code_b != 0:
            return {"name": server["name"], "error": f"lock exit codes {code_a}/{code_b}"}
        lock = json.loads(a.read_text())
        identical = a.read_bytes() == b.read_bytes()
        code_check, _ = run(["check", "-l", str(a), "--json", *env_args, *cmd])
        _, lint_out = run(["lint", "--json", "--fail-on", "none", *env_args, *cmd])
        findings = json.loads(lint_out)["findings"]
    items = lock["items"]
    return {
        "name": server["name"],
        "items": len(items),
        "tools": sum(k.startswith("tool:") for k in items),
        "identical_locks": identical,
        "check_exit": code_check,
        "findings": findings,
    }


def main_eval() -> int:
    servers = json.loads(Path(sys.argv[1]).read_text())
    results = [evaluate(s) for s in servers]
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main_eval())
