# Evaluation

Two scripts measure how glasspin behaves on real servers and on known attack techniques. Results from the latest run are in the main README.

## Real servers

`real_servers.py` locks each server twice, compares the two lockfiles byte for byte, runs `check` against the unchanged server, and lists every lint finding.

```bash
npm install @modelcontextprotocol/server-everything @modelcontextprotocol/server-filesystem \
  @modelcontextprotocol/server-memory @modelcontextprotocol/server-sequential-thinking
pip install mcp-server-fetch mcp-server-time mcp-server-git
python eval/real_servers.py servers.json
```

`servers.json` is a list of `{"name": ..., "command": [...], "env": {...}}`.

## Lint accuracy

`accuracy.py` runs the lint rules over:

- `corpus/attacks.json`: 20 poisoned definitions we wrote, each modeled on a published technique (instruction tags, shadowing, Unicode tag smuggling, zero-width and bidi characters, poisoned schema fields, markdown image exfiltration, padding, encoded payloads).
- `corpus/benign_tricky.json`: 10 harmless definitions chosen to trip naive rules.
- Optionally, every item from real servers: lock them into a folder and pass it as the second argument.

```bash
python eval/accuracy.py results.json path/to/lockfiles/
```

The attack corpus was written by the same people who wrote the rules, and the rules were tuned on it. Expect lower detection against attacks nobody has seen yet. That is why the lockfile comparison, not lint, is the check glasspin relies on.
