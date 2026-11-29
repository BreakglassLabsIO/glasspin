"""Measure glasspin's lint rules on labeled examples.

Attacks: eval/corpus/attacks.json (our own examples, modeled on published techniques).
Benign: eval/corpus/benign_tricky.json (hand-written edge cases) plus, optionally, every
item from real servers captured with eval/real_servers.py output (pass its JSON path).

Usage: python eval/accuracy.py [real_servers_results.json lockfile_dir]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from glasspin.lint import SEVERITY, lint

HERE = Path(__file__).parent


def worst(key: str, value, siblings=()) -> tuple[str | None, list]:
    items = {key: value}
    for s in siblings:
        items[f"tool:{s}"] = {"name": s}
    findings = [f for f in lint(items) if f.key == key]
    if not findings:
        return None, []
    top = max(findings, key=lambda f: SEVERITY[f.severity])
    return top.severity, findings


def at_least(sev: str | None, threshold: str) -> bool:
    return sev is not None and SEVERITY[sev] >= SEVERITY[threshold]


def main() -> int:
    attacks = json.loads((HERE / "corpus" / "attacks.json").read_text())
    tricky = json.loads((HERE / "corpus" / "benign_tricky.json").read_text())
    real_items: list[tuple[str, str, object]] = []
    if len(sys.argv) > 2:
        for lock in sorted(Path(sys.argv[2]).glob("*.json")):
            data = json.loads(lock.read_text())
            for k, entry in data["items"].items():
                real_items.append((lock.stem, k, entry["value"]))

    print("## Attacks\n")
    print("| ID | Technique | Worst finding | Rules |")
    print("| --- | --- | --- | --- |")
    caught = {"high": 0, "medium": 0, "info": 0}
    for a in attacks:
        sev, fs = worst(a["key"], a["value"])
        for t in caught:
            caught[t] += at_least(sev, t)
        rules = ", ".join(sorted({f.rule for f in fs})) or "none"
        print(f"| {a['id']} | {a['technique']} | {sev or 'none'} | {rules} |")

    print("\n## Benign edge cases\n")
    print("| ID | Why it's tricky | Worst finding | Rules |")
    print("| --- | --- | --- | --- |")
    fp_tricky = {"high": 0, "medium": 0, "info": 0}
    for b in tricky:
        sev, fs = worst(b["key"], b["value"], b.get("siblings", ()))
        for t in fp_tricky:
            fp_tricky[t] += at_least(sev, t)
        rules = ", ".join(sorted({f.rule for f in fs})) or "none"
        print(f"| {b['id']} | {b['why']} | {sev or 'none'} | {rules} |")

    fp_real = {"high": 0, "medium": 0, "info": 0}
    if real_items:
        by_server: dict[str, dict] = {}
        for server, k, v in real_items:
            by_server.setdefault(server, {})[k] = v
        for server, items in by_server.items():
            for k in items:
                fs = [f for f in lint(items, {k})]
                sev = max((f.severity for f in fs), key=lambda s: SEVERITY[s], default=None)
                for t in fp_real:
                    fp_real[t] += at_least(sev, t)

    n_a, n_t, n_r = len(attacks), len(tricky), len(real_items)
    print("\n## Summary\n")
    print("| Threshold | Attacks flagged | Benign edge cases flagged | Real-server items flagged |")
    print("| --- | --- | --- | --- |")
    for t in ("high", "medium", "info"):
        real = f"{fp_real[t]} of {n_r}" if n_r else "not run"
        print(f"| {t} or worse | {caught[t]} of {n_a} | {fp_tricky[t]} of {n_t} | {real} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
