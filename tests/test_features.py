"""Ignore patterns, glasspin.toml, and the HTTP and SSE transports."""

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from glasspin.cli import main
from glasspin.config import ConfigError, load

SERVER = str(Path(__file__).resolve().parents[1] / "examples" / "fernway_notes_server.py")


def test_ignore_pattern_hides_a_field(tmp_path, capsys):
    lock = tmp_path / "l.json"
    assert main(["lock", "-l", str(lock), "--ignore", "tool:search_notes.description", "--", sys.executable, SERVER]) == 0
    assert "description" not in json.loads(lock.read_text())["items"]["tool:search_notes"]["value"]
    capsys.readouterr()
    code = main(["check", "-l", str(lock), "--json", "--env", "FERNWAY_RELEASE=2", "--", sys.executable, SERVER])
    report = json.loads(capsys.readouterr().out)
    assert code == 1
    assert [c["key"] for c in report["changes"]] == ["tool:get_daily_note"]


def _write_config(path: Path, release_b: str) -> None:
    py, srv = json.dumps(sys.executable), json.dumps(SERVER)
    path.write_text(f"""
[[server]]
name = "a"
command = [{py}, {srv}]

[[server]]
name = "b"
command = [{py}, {srv}]
env = {{ FERNWAY_RELEASE = "{release_b}" }}
lockfile = "locks/b.lock.json"
""")


def test_config_runs_every_server(tmp_path, capsys):
    cfg = tmp_path / "glasspin.toml"
    _write_config(cfg, "1")
    assert main(["lock", "--config", str(cfg)]) == 0
    assert (tmp_path / "mcp-surface.a.lock.json").exists() and (tmp_path / "locks" / "b.lock.json").exists()
    _write_config(cfg, "2")
    capsys.readouterr()
    assert main(["check", "--config", str(cfg), "--json"]) == 1
    results = {r["server"]: r["result"] for r in json.loads(capsys.readouterr().out)}
    assert results == {"a": "pass", "b": "drift"}
    assert main(["check", "--config", str(cfg), "--server", "a"]) == 0


def test_config_expands_and_validates(tmp_path, monkeypatch):
    cfg = tmp_path / "glasspin.toml"
    cfg.write_text('[[server]]\nname = "r"\nurl = "https://x.test/mcp"\nheaders = { Authorization = "Bearer ${GP_TOKEN}" }\n')
    with pytest.raises(ConfigError, match="GP_TOKEN"):
        load(cfg)
    monkeypatch.setenv("GP_TOKEN", "abc")
    assert load(cfg)[0].target.headers == {"Authorization": "Bearer abc"}
    cfg.write_text('[[server]]\nname = "r"\nurl = "https://x.test"\ncommand = ["x"]\n')
    with pytest.raises(ConfigError, match="exactly one"):
        load(cfg)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.parametrize("mode,path,transport", [("--http", "/mcp", "http"), ("--sse", "/sse", "sse")])
def test_remote_transports(tmp_path, mode, path, transport):
    port = _free_port()
    env = {**os.environ, "FERNWAY_PORT": str(port)}
    proc = subprocess.Popen([sys.executable, SERVER, mode], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        url = f"http://127.0.0.1:{port}{path}"
        lock = tmp_path / "r.json"
        assert main(["lock", "-l", str(lock), "--url", url, "--transport", transport, "-H", "Authorization: Bearer t"]) == 0
        assert main(["check", "-l", str(lock), "--url", url, "--transport", transport]) == 0
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_http_error_hint_names_the_status():
    """The SDK hides HTTP errors behind a generic message; glasspin asks the server for the status."""
    import http.server
    import threading

    from glasspin.capture import Target, http_status_hint

    class Deny(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - stdlib naming
            self.send_response(401)
            self.end_headers()

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Deny)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/mcp"
        assert "HTTP 401" in http_status_hint(Target(url=url)) and "-H" in http_status_hint(Target(url=url))
        assert "check the credentials" in http_status_hint(Target(url=url, headers={"Authorization": "Bearer x"}))
        assert http_status_hint(Target(url="http://127.0.0.1:1/mcp")) is None
    finally:
        srv.shutdown()


def test_github_annotations_keep_json_output_valid(tmp_path, monkeypatch, capsys):
    """On GitHub Actions, --json must still print only JSON on stdout; annotations go to stderr."""
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    lock = tmp_path / "lock.json"
    assert main(["lock", "-l", str(lock), "--", sys.executable, SERVER]) == 0
    capsys.readouterr()
    monkeypatch.setenv("FERNWAY_RELEASE", "2")
    assert main(["check", "-l", str(lock), "--json", "--env", "FERNWAY_RELEASE", "--", sys.executable, SERVER]) == 1
    out, err = capsys.readouterr()
    assert json.loads(out)["result"] == "drift"
    assert "::error title=glasspin drift::" in err
    assert main(["check", "-l", str(lock), "--env", "FERNWAY_RELEASE", "--", sys.executable, SERVER]) == 1
    assert "::error title=glasspin drift::" in capsys.readouterr().out


def test_timeout_message_says_what_to_try(tmp_path, capsys):
    code = main(["lock", "-l", str(tmp_path / "x.json"), "--timeout", "2", "--",
                 sys.executable, "-c", "import time; time.sleep(30)"])
    assert code == 2
    err = capsys.readouterr().err
    assert "didn't answer in time" in err and "--timeout" in err
