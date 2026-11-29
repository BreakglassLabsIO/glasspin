"""Guard the lint rules against regressions on the labeled corpus in eval/corpus."""

import json
from pathlib import Path

import anyio

from glasspin.capture import _paged
from glasspin.lint import SEVERITY, lint

CORPUS = Path(__file__).resolve().parents[1] / "eval" / "corpus"


def worst(key, value, siblings=()):
    items = {key: value, **{f"tool:{s}": {"name": s} for s in siblings}}
    sevs = [SEVERITY[f.severity] for f in lint(items) if f.key == key]
    return max(sevs, default=-1)


def test_attacks_are_flagged():
    attacks = json.loads((CORPUS / "attacks.json").read_text())
    scores = {a["id"]: worst(a["key"], a["value"]) for a in attacks}
    high = [i for i, s in scores.items() if s >= SEVERITY["high"]]
    medium = [i for i, s in scores.items() if s >= SEVERITY["medium"]]
    assert len(high) >= 14, high
    assert set(scores) - set(medium) <= {"A10"}, scores  # a URL default is only info


def test_benign_edge_cases_never_reach_high():
    tricky = json.loads((CORPUS / "benign_tricky.json").read_text())
    for b in tricky:
        assert worst(b["key"], b["value"], b.get("siblings", ())) < SEVERITY["high"], b["id"]


def test_paged_follows_cursors_and_stops_on_a_loop():
    pages = {None: (["a", "b"], "c1"), "c1": (["c"], "c2"), "c2": (["d"], "c1")}

    class Result:
        def __init__(self, items, cursor):
            self.tools, self.next_cursor = items, cursor

    async def fetch(cursor=None, cache_mode=None):
        assert cache_mode == "bypass"
        return Result(*pages[cursor])

    assert anyio.run(_paged, fetch, "tools") == ["a", "b", "c", "d"]
