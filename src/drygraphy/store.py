"""SQLite-only Sacred Graph store with WAL mode, atomic swaps, and recursive CTE queries."""

from __future__ import annotations

from pathlib import Path
import json
import os
import sqlite3
from typing import Any

from drygraphy.hasher import HashedSymbol

DB_DIR_NAME = ".drygraphy"
DB_FILE_NAME = "sacred.db"

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS metadata (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS file_manifests (
    rel_path TEXT PRIMARY KEY,
    blob_sha TEXT,
    file_logic_hash TEXT NOT NULL,
    language TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS symbols (
    symbol_uid TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    qualified_name TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    language TEXT NOT NULL,
    start_line INTEGER NOT NULL,
    end_line INTEGER NOT NULL,
    ast_nodes INTEGER NOT NULL,
    logic_hash TEXT NOT NULL,
    effect_hash TEXT NOT NULL,
    route_signature TEXT,
    blob_sha TEXT,
    imports_json TEXT,
    class_name TEXT
);

CREATE TABLE IF NOT EXISTS call_edges (
    caller_uid TEXT NOT NULL,
    callee_name TEXT NOT NULL,
    callee_uid TEXT,
    PRIMARY KEY (caller_uid, callee_name)
);

CREATE INDEX IF NOT EXISTS idx_symbols_logic_hash ON symbols(logic_hash);
CREATE INDEX IF NOT EXISTS idx_symbols_effect_hash ON symbols(effect_hash);
CREATE INDEX IF NOT EXISTS idx_symbols_route ON symbols(route_signature);
CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
CREATE INDEX IF NOT EXISTS idx_edges_callee_uid ON call_edges(callee_uid);
CREATE INDEX IF NOT EXISTS idx_edges_callee_name ON call_edges(callee_name);
"""


def db_path_for(repo_root: Path) -> Path:
    return repo_root / DB_DIR_NAME / DB_FILE_NAME


def connect_readonly(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


def load_cached_blobs(db_path: Path) -> dict[str, dict[str, Any]]:
    """Load already-indexed symbols & file hashes keyed by git blob_sha."""
    if not db_path.is_file():
        return {}
    conn = connect_readonly(db_path)
    try:
        rows = conn.execute(
            "SELECT rel_path, blob_sha, file_logic_hash, language FROM file_manifests WHERE blob_sha IS NOT NULL"
        ).fetchall()
        sym_rows = conn.execute(
            "SELECT * FROM symbols WHERE blob_sha IS NOT NULL"
        ).fetchall()
        edge_rows = conn.execute(
            "SELECT e.caller_uid, e.callee_name FROM call_edges e "
            "JOIN symbols s ON s.symbol_uid = e.caller_uid WHERE s.blob_sha IS NOT NULL"
        ).fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()

    calls_by_uid: dict[str, list[str]] = {}
    for er in edge_rows:
        calls_by_uid.setdefault(er["caller_uid"], []).append(er["callee_name"])

    syms_by_blob: dict[str, list[HashedSymbol]] = {}
    for sr in sym_rows:
        blob = sr["blob_sha"]
        syms_by_blob.setdefault(blob, []).append(
            HashedSymbol(
                symbol_uid=sr["symbol_uid"],
                name=sr["name"],
                qualified_name=sr["qualified_name"],
                rel_path=sr["rel_path"],
                language=sr["language"],
                start_line=sr["start_line"],
                end_line=sr["end_line"],
                ast_nodes=sr["ast_nodes"],
                logic_hash=sr["logic_hash"],
                effect_hash=sr["effect_hash"],
                route_signature=sr["route_signature"],
                calls=tuple(calls_by_uid.get(sr["symbol_uid"], ())),
                imports=tuple(tuple(p) for p in json.loads(sr["imports_json"] or "[]")),
                class_name=sr["class_name"],
            )
        )

    cache: dict[str, dict[str, Any]] = {}
    for r in rows:
        blob = r["blob_sha"]
        cache[blob] = {
            "rel_path": r["rel_path"],
            "file_logic_hash": r["file_logic_hash"],
            "symbols": syms_by_blob.get(blob, []),
        }
    return cache


def write_sacred_db_atomic(
    repo_root: Path,
    metadata: dict[str, str],
    manifests: list[tuple[str, str | None, str, str]],
    symbols: list[tuple[HashedSymbol, str | None]],
) -> Path:
    """Write Sacred Graph to a temp SQLite DB in WAL mode and atomically swap."""
    db_dir = repo_root / DB_DIR_NAME
    db_dir.mkdir(parents=True, exist_ok=True)
    target = db_dir / DB_FILE_NAME
    tmp = db_dir / f"{DB_FILE_NAME}.tmp"
    if tmp.exists():
        tmp.unlink()

    conn = sqlite3.connect(str(tmp), timeout=10.0)
    try:
        conn.execute("PRAGMA journal_mode = WAL;")
        conn.execute("PRAGMA busy_timeout = 5000;")
        conn.executescript(_SCHEMA_SQL)

        conn.executemany(
            "INSERT OR REPLACE INTO metadata(key, value) VALUES (?, ?)",
            list(metadata.items()),
        )
        conn.executemany(
            "INSERT OR REPLACE INTO file_manifests(rel_path, blob_sha, file_logic_hash, language) VALUES (?, ?, ?, ?)",
            manifests,
        )

        # Build symbol UID lookup for precise static call resolution:
        #   1. self.<method> / this.<method> -> same file & class
        #   2. bare <fn> -> same file, or resolved via explicit imports
        #   3. <alias>.<fn> -> resolved via module import alias
        # Unresolved method calls (e.g. obj.replace(), dict.items()) stay NULL (unknown).
        all_uids: set[str] = {s.symbol_uid for s, _ in symbols}
        module_to_files: dict[str, list[str]] = {}
        for s, _ in symbols:
            mod_dotted = s.rel_path.removesuffix(".py").removesuffix(".js").replace("/", ".")
            module_to_files.setdefault(mod_dotted, []).append(s.rel_path)
            if mod_dotted.endswith(".__init__"):
                pkg = mod_dotted.removesuffix(".__init__")
                module_to_files.setdefault(pkg, []).append(s.rel_path)

        def resolve_call(caller: HashedSymbol, call_name: str) -> str | None:
            import_map = dict(caller.imports)

            # Case 1: self.method / cls.method / this.method
            if call_name.startswith(("self.", "cls.", "this.")) and caller.class_name:
                method = call_name.split(".", 1)[1]
                if "." not in method:
                    cand = f"{caller.rel_path}::{caller.class_name}.{method}"
                    return cand if cand in all_uids else None
                return None

            # Case 2: bare function call (no dots)
            if "." not in call_name:
                local_cand = f"{caller.rel_path}::{call_name}"
                if local_cand in all_uids:
                    return local_cand
                if call_name in import_map:
                    target_mod_sym = import_map[call_name]
                    if "." in target_mod_sym:
                        mod_part, sym_part = target_mod_sym.rsplit(".", 1)
                        for fpath in module_to_files.get(mod_part, ()):
                            cand = f"{fpath}::{sym_part}"
                            if cand in all_uids:
                                return cand
                return None

            # Case 3: module_alias.func_name (e.g. net.with_retry)
            parts = call_name.split(".")
            if len(parts) == 2 and parts[0] in import_map:
                mod_part = import_map[parts[0]]
                for fpath in module_to_files.get(mod_part, ()):
                    cand = f"{fpath}::{parts[1]}"
                    if cand in all_uids:
                        return cand
            return None

        conn.executemany(
            """
            INSERT OR REPLACE INTO symbols(
                symbol_uid, name, qualified_name, rel_path, language,
                start_line, end_line, ast_nodes, logic_hash, effect_hash,
                route_signature, blob_sha, imports_json, class_name
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    s.symbol_uid,
                    s.name,
                    s.qualified_name,
                    s.rel_path,
                    s.language,
                    s.start_line,
                    s.end_line,
                    s.ast_nodes,
                    s.logic_hash,
                    s.effect_hash,
                    s.route_signature,
                    blob,
                    json.dumps([list(p) for p in s.imports]),
                    s.class_name,
                )
                for s, blob in symbols
            ],
        )

        edge_rows: list[tuple[str, str, str | None]] = []
        for s, _ in symbols:
            for call_name in s.calls:
                callee_uid = resolve_call(s, call_name)
                edge_rows.append((s.symbol_uid, call_name, callee_uid))

        conn.executemany(
            "INSERT OR IGNORE INTO call_edges(caller_uid, callee_name, callee_uid) VALUES (?, ?, ?)",
            edge_rows,
        )
        conn.commit()
    finally:
        conn.close()

    os.replace(tmp, target)
    return target


def get_metadata(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM metadata").fetchall()
    return {r["key"]: r["value"] for r in rows}


def find_downstream_callers(
    conn: sqlite3.Connection, target_uid: str, max_depth: int = 3
) -> list[dict[str, Any]]:
    """Use a SQLite recursive CTE to find N-hop resolved callers of a symbol."""
    rows = conn.execute(
        """
        WITH RECURSIVE callers(uid, depth) AS (
            SELECT e.caller_uid, 1
            FROM call_edges e
            WHERE e.callee_uid = ?
            UNION
            SELECT e.caller_uid, c.depth + 1
            FROM call_edges e
            JOIN callers c ON e.callee_uid = c.uid
            WHERE c.depth < ?
        )
        SELECT DISTINCT s.symbol_uid, s.rel_path, s.qualified_name, s.start_line, MIN(c.depth) AS hop
        FROM callers c
        JOIN symbols s ON s.symbol_uid = c.uid
        GROUP BY s.symbol_uid
        ORDER BY hop ASC, s.rel_path ASC
        """,
        (target_uid, max_depth),
    ).fetchall()
    return [dict(r) for r in rows]
