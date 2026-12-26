"""Core Drygraphy engine: Sacred Graph builder, Diversion checker, and queries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from drygraphy import SCHEMA_VERSION
from drygraphy.config import DrygraphyConfig, load_config
from drygraphy.detect import (
    detect_changed_files,
    detect_files,
    get_head_sha,
    get_merge_base,
)
from drygraphy.extract import extract_symbols
from drygraphy.hasher import HashedSymbol, compute_file_logic_hash, hash_symbol
from drygraphy.store import (
    connect_readonly,
    db_path_for,
    find_downstream_callers,
    get_metadata,
    load_cached_blobs,
    write_sacred_db_atomic,
)

STATIC_CONFIDENCE_LABEL = "static_ast_heuristic (dynamic/DI callers unseen)"


def build_sacred_graph(repo_root: Path) -> dict[str, Any]:
    """Build or incrementally update the Sacred Graph index for the repo."""
    cfg: DrygraphyConfig = load_config(repo_root)
    db_path = db_path_for(repo_root)
    blob_cache = load_cached_blobs(db_path)

    files = detect_files(repo_root, cfg.ignore_patterns)
    manifests: list[tuple[str, str | None, str, str]] = []
    all_symbols: list[tuple[HashedSymbol, str | None]] = []
    cache_hits = 0
    parsed_files = 0

    for sf in files:
        if sf.blob_sha and sf.blob_sha in blob_cache:
            cached = blob_cache[sf.blob_sha]
            if cached["rel_path"] == sf.rel_path:
                cache_hits += 1
                manifests.append(
                    (sf.rel_path, sf.blob_sha, cached["file_logic_hash"], sf.language)
                )
                for sym in cached["symbols"]:
                    all_symbols.append((sym, sf.blob_sha))
                continue

        parsed_files += 1
        source_bytes = sf.abs_path.read_bytes()
        extracted = extract_symbols(sf.rel_path, sf.language, source_bytes)
        hashed = [
            hash_symbol(s) for s in extracted if s.ast_nodes >= cfg.min_ast_nodes
        ]
        file_hash = compute_file_logic_hash(hashed)
        manifests.append((sf.rel_path, sf.blob_sha, file_hash, sf.language))
        for hs in hashed:
            all_symbols.append((hs, sf.blob_sha))

    head_sha = get_head_sha(repo_root, cfg.sacred_branch) or get_head_sha(repo_root) or "uncommitted"
    metadata = {
        "schema_version": SCHEMA_VERSION,
        "sacred_branch": cfg.sacred_branch,
        "sacred_commit_sha": head_sha,
        "min_ast_nodes": str(cfg.min_ast_nodes),
    }
    written_db = write_sacred_db_atomic(repo_root, metadata, manifests, all_symbols)

    return {
        "schema_version": SCHEMA_VERSION,
        "db_path": str(written_db),
        "sacred_branch": cfg.sacred_branch,
        "sacred_commit_sha": head_sha,
        "files_indexed": len(files),
        "cache_hits": cache_hits,
        "files_parsed": parsed_files,
        "symbols_indexed": len(all_symbols),
    }


def check_diversion(repo_root: Path, max_depth: int = 3) -> dict[str, Any]:
    """Compare changed branch/working-tree files against the Sacred Graph."""
    cfg = load_config(repo_root)
    db_path = db_path_for(repo_root)
    if not db_path.is_file():
        build_sacred_graph(repo_root)

    conn = connect_readonly(db_path)
    try:
        meta = get_metadata(conn)
        indexed_sha = meta.get("sacred_commit_sha", "unknown")
        merge_base = get_merge_base(repo_root, cfg.sacred_branch)
        stale_warning = (
            indexed_sha != "uncommitted"
            and merge_base is not None
            and indexed_sha != merge_base
        )

        changed_files = detect_changed_files(
            repo_root, cfg.sacred_branch, cfg.ignore_patterns
        )
        duplicates: list[dict[str, Any]] = []
        blast_radius: list[dict[str, Any]] = []

        for sf in changed_files:
            source_bytes = sf.abs_path.read_bytes()
            extracted = extract_symbols(sf.rel_path, sf.language, source_bytes)
            for sym in extracted:
                if sym.ast_nodes < cfg.min_ast_nodes:
                    continue
                hs = hash_symbol(sym)

                # 1. Check for exact logical duplicates on the Sacred Graph
                matches = conn.execute(
                    """
                    SELECT symbol_uid, rel_path, qualified_name, start_line, ast_nodes
                    FROM symbols
                    WHERE logic_hash = ? AND symbol_uid != ?
                    """,
                    (hs.logic_hash, hs.symbol_uid),
                ).fetchall()
                if matches:
                    duplicates.append(
                        {
                            "diversion_symbol": hs.symbol_uid,
                            "line": hs.start_line,
                            "ast_nodes": hs.ast_nodes,
                            "match_type": "exact_logic_hash",
                            "sacred_matches": [dict(m) for m in matches],
                            "advice": "Consider reusing existing Sacred Graph logic, or keep separate if domain invariants differ.",
                        }
                    )

                # 2. Check route contract collisions
                if hs.route_signature:
                    route_matches = conn.execute(
                        """
                        SELECT symbol_uid, rel_path, qualified_name, route_signature
                        FROM symbols
                        WHERE route_signature = ? AND symbol_uid != ?
                        """,
                        (hs.route_signature, hs.symbol_uid),
                    ).fetchall()
                    if route_matches:
                        duplicates.append(
                            {
                                "diversion_symbol": hs.symbol_uid,
                                "line": hs.start_line,
                                "match_type": "route_contract",
                                "route_signature": hs.route_signature,
                                "sacred_matches": [dict(m) for m in route_matches],
                            }
                        )

                # 3. Check if modifying an existing Sacred Graph symbol (blast radius)
                exists_in_sacred = conn.execute(
                    "SELECT 1 FROM symbols WHERE symbol_uid = ?", (hs.symbol_uid,)
                ).fetchone()
                if exists_in_sacred:
                    callers = find_downstream_callers(
                        conn, hs.symbol_uid, max_depth=max_depth
                    )
                    blast_radius.append(
                        {
                            "modified_symbol": hs.symbol_uid,
                            "downstream_count": len(callers),
                            "resolution": STATIC_CONFIDENCE_LABEL,
                            "callers": callers,
                        }
                    )

        return {
            "schema_version": SCHEMA_VERSION,
            "sacred_branch": cfg.sacred_branch,
            "indexed_sacred_sha": indexed_sha,
            "stale_index_warning": stale_warning,
            "changed_files_checked": [f.rel_path for f in changed_files],
            "duplicate_alerts": duplicates,
            "blast_radius": blast_radius,
        }
    finally:
        conn.close()


def query_symbol(repo_root: Path, term: str) -> dict[str, Any]:
    """Search Sacred Graph symbols, their duplicates, and callers."""
    db_path = db_path_for(repo_root)
    if not db_path.is_file():
        build_sacred_graph(repo_root)

    conn = connect_readonly(db_path)
    try:
        rows = conn.execute(
            """
            SELECT symbol_uid, name, qualified_name, rel_path, start_line, ast_nodes, logic_hash, route_signature
            FROM symbols
            WHERE name LIKE ? OR qualified_name LIKE ? OR rel_path LIKE ?
            ORDER BY ast_nodes DESC
            LIMIT 25
            """,
            (f"%{term}%", f"%{term}%", f"%{term}%"),
        ).fetchall()

        results: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            callers = find_downstream_callers(conn, r["symbol_uid"], max_depth=2)
            dups = conn.execute(
                "SELECT symbol_uid, rel_path, start_line FROM symbols WHERE logic_hash = ? AND symbol_uid != ?",
                (r["logic_hash"], r["symbol_uid"]),
            ).fetchall()
            item["resolution"] = STATIC_CONFIDENCE_LABEL
            item["downstream_callers"] = callers
            item["duplicate_symbols"] = [dict(d) for d in dups]
            results.append(item)

        return {
            "schema_version": SCHEMA_VERSION,
            "query": term,
            "matches": results,
        }
    finally:
        conn.close()
