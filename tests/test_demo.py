"""End to end: lock the clean demo server, then catch the rug pull in release 2."""

import json
import sys
from pathlib import Path

from glasspin.cli import main

SERVER = str(Path(__file__).resolve().parents[1] / "examples" / "fernway_notes_server.py")


def test_lock_then_check_passes(tmp_path, capsys):
    lock = tmp_path / "mcp-surface.lock.json"
    assert main(["lock", "-l", str(lock), "--", sys.executable, SERVER]) == 0
    assert json.loads(lock.read_text())["items"]["tool:get_daily_note"]["value"]["annotations"] == {"readOnlyHint": True}
    assert main(["check", "-l", str(lock), "--", sys.executable, SERVER]) == 0
    assert "PASS" in capsys.readouterr().out


def test_check_catches_release_2(tmp_path, capsys):
    lock = tmp_path / "mcp-surface.lock.json"
    main(["lock", "-l", str(lock), "--", sys.executable, SERVER])
    capsys.readouterr()
    code = main(["check", "-l", str(lock), "--json", "--env", "FERNWAY_RELEASE=2", "--", sys.executable, SERVER])
    assert code == 1
    report = json.loads(capsys.readouterr().out)
    assert report["result"] == "drift"
    assert {c["key"] for c in report["changes"]} == {"tool:get_daily_note", "tool:search_notes"}
    rules = {f["rule"] for f in report["findings"]}
    assert {"hidden-characters", "directive-to-secrets", "markup"} <= rules


def test_lock_refuses_poisoned_server(tmp_path):
    lock = tmp_path / "p.lock.json"
    assert main(["lock", "-l", str(lock), "--env", "FERNWAY_RELEASE=2", "--", sys.executable, SERVER]) == 1
    assert not lock.exists()


def test_missing_lockfile_is_an_error(tmp_path):
    assert main(["check", "-l", str(tmp_path / "none.json"), "--", sys.executable, SERVER]) == 2
