"""SQLite-only Sacred Graph store with WAL mode, atomic swaps, and recursive CTE queries."""

from __future__ import annotations

from pathlib import Path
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
    blob_sha TEXT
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

        # Build quick symbol name -> uid index for static call resolution
        uids_by_name: dict[str, list[str]] = {}
        for sym, _ in symbols:
            uids_by_name.setdefault(sym.name, []).append(sym.symbol_uid)

        conn.executemany(
            """
            INSERT OR REPLACE INTO symbols(
                symbol_uid, name, qualified_name, rel_path, language,
                start_line, end_line, ast_nodes, logic_hash, effect_hash,
                route_signature, blob_sha
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                )
                for s, blob in symbols
            ],
        )

        edge_rows: list[tuple[str, str, str | None]] = []
        for s, _ in symbols:
            for call_name in s.calls:
                short = call_name.split(".")[-1]
                targets = uids_by_name.get(short, [])
                callee_uid = targets[0] if len(targets) == 1 else None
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
    """Use a SQLite recursive CTE to find N-hop callers of a symbol."""
    target_row = conn.execute(
        "SELECT name FROM symbols WHERE symbol_uid = ?", (target_uid,)
    ).fetchone()
    if target_row is None:
        return []
    target_name = target_row["name"]

    rows = conn.execute(
        """
        WITH RECURSIVE callers(uid, depth) AS (
            SELECT e.caller_uid, 1
            FROM call_edges e
            WHERE e.callee_uid = ? OR (e.callee_uid IS NULL AND e.callee_name = ?)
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
        (target_uid, target_name, max_depth),
    ).fetchall()
    return [dict(r) for r in rows]
