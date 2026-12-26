# Drygraphy

> **Git tracks text diffs. Drygraphy catches duplicate logic and blast radius on every branch before it hits `main`.**

**Drygraphy** is a local-first Python CLI + thin AI agent skill that turns your `main` branch into a canonical **Sacred Graph** and checks personal/feature branches (**Diversions**) for:
1. **Duplicate Logic:** Alpha-renamed `BLAKE2b` AST hashing + HTTP route contract & effect sequence fingerprinting.
2. **Cascading Blast Radius:** N-hop downstream caller lookup via SQLite recursive CTEs.

No vector database, no API keys, and zero config required.

---

## Quickstart (60 Seconds)

```bash
# 1. Install
pip install drygraphy

# 2. Index your canonical main branch ("The Sacred Graph")
drygraphy build

# 3. On any feature branch, check your diversion against main
drygraphy check
```

### Query Before You Write
```bash
drygraphy query "retry"
drygraphy check --json-out
```

### Pair with Your AI Coding Agent
Install the thin `/drygraphy` skill so Antigravity, Claude Code, Cursor, Codex, or Gemini CLI checks the Sacred Graph before reinventing existing helpers:

```bash
drygraphy install --target antigravity   # or: claude | cursor | codex | gemini
```

---

## How It Works

```
main (Sacred Graph) ──► tree-sitter AST ──► Noise Gate (>=35 AST nodes) ──► Alpha-Renamed BLAKE2b ──► .drygraphy/sacred.db (SQLite)
                                                                                                              ▲
feature branch (Diversion) ──► git diff main...HEAD ──► Hash changed files only ─────────────────────────────┘
```

* **Content-Addressed Incremental Builds:** Unchanged files are skipped by `git blob SHA`.
* **Boilerplate Noise Gate:** Trivial getters and 1-liners (`< 35` AST nodes by default) are ignored.
* **Honest Static Confidence:** Blast-radius output explicitly labels static AST limits (`dynamic/DI callers unseen`).

---

## Optional Team Heuristics (`.drygraphy.yaml`)
Works with zero config out of the box. Drop `.drygraphy.yaml` in your repo root to customize:

```yaml
sacred_branch: main
min_ast_nodes: 35
ignore_patterns:
  - "**/test_*"
  - "**/migrations/**"
```

---

## CI Integration
See [`.github/workflows/diversion-check.yml`](.github/workflows/diversion-check.yml) for a ready-to-use GitHub Action that runs `drygraphy check --json-out` on every Pull Request.

## License
MIT
