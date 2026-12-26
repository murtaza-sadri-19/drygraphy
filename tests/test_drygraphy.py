"""Tests for Drygraphy logical hashing, Sacred Graph, and branch diversions."""

from __future__ import annotations

from pathlib import Path
import subprocess

from drygraphy.engine import build_sacred_graph, check_diversion, query_symbol
from drygraphy.extract import extract_symbols
from drygraphy.hasher import compute_file_logic_hash, hash_symbol


def test_alpha_renamed_logic_hash_matches_and_distinguishes_literals() -> None:
    code_a = b"""
def retry_fetch(url, attempts):
    # first implementation
    count = 0
    while count < attempts:
        res = http_get(url)
        if res == 200:
            return res
        count += 1
    return None
"""
    code_b = b"""
def fetch_with_retry(endpoint, max_tries):
    idx = 0
    while idx < max_tries:
        response = http_get(endpoint)
        if response == 200:
            return response
        idx += 1
    return None
"""
    code_c = b"""
def fetch_with_different_status(endpoint, max_tries):
    idx = 0
    while idx < max_tries:
        response = http_get(endpoint)
        if response == 201:
            return response
        idx += 1
    return None
"""
    sym_a = hash_symbol(extract_symbols("a.py", "python", code_a)[0])
    sym_b = hash_symbol(extract_symbols("b.py", "python", code_b)[0])
    sym_c = hash_symbol(extract_symbols("c.py", "python", code_c)[0])

    assert sym_a.logic_hash == sym_b.logic_hash
    assert sym_a.effect_hash == sym_b.effect_hash
    assert sym_a.logic_hash != sym_c.logic_hash


def test_route_signature_normalization() -> None:
    code_a = b"""
@app.post("/v1/orders/{id}")
def create_order(id):
    return save_order(id)
"""
    code_b = b"""
@router.post("/v1/orders/{order_id}")
def make_order(order_id):
    return persist_order(order_id)
"""
    sym_a = hash_symbol(extract_symbols("a.py", "python", code_a)[0])
    sym_b = hash_symbol(extract_symbols("b.py", "python", code_b)[0])

    assert sym_a.route_signature == "POST /v1/orders/{param}"
    assert sym_a.route_signature == sym_b.route_signature


def test_file_merkle_hash_ignores_function_order() -> None:
    f1 = b"""
def alpha(x):
    return x + 1

def beta(y):
    return y * 2
"""
    f2 = b"""
def beta(z):
    return z * 2

def alpha(w):
    return w + 1
"""
    h1 = [hash_symbol(s) for s in extract_symbols("f1.py", "python", f1)]
    h2 = [hash_symbol(s) for s in extract_symbols("f2.py", "python", f2)]
    assert compute_file_logic_hash(h1) == compute_file_logic_hash(h2)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True)


def test_sacred_graph_and_branch_diversion(tmp_path: Path) -> None:
    _git(tmp_path, "init", "-b", "main")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")

    (tmp_path / ".drygraphy.yaml").write_text(
        "sacred_branch: main\nmin_ast_nodes: 15\n", encoding="utf-8"
    )
    (tmp_path / "core.py").write_text(
        """
def with_retry(url, attempts):
    idx = 0
    while idx < attempts:
        res = http_get(url)
        if res == 200:
            return res
        idx += 1
    return None

def trivial():
    return 1
""",
        encoding="utf-8",
    )
    (tmp_path / "service.py").write_text(
        """
def sync_orders(endpoint):
    data = with_retry(endpoint, 3)
    if data is None:
        raise RuntimeError("failed")
    return data
""",
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "initial sacred graph")

    build_res = build_sacred_graph(tmp_path)
    # `trivial` (<15 AST nodes) should be gated out; 2 symbols remain
    assert build_res["symbols_indexed"] == 2

    # Incremental rebuild should hit blob cache
    rebuild_res = build_sacred_graph(tmp_path)
    assert rebuild_res["cache_hits"] == 2
    assert rebuild_res["files_parsed"] == 0

    # Query check
    q = query_symbol(tmp_path, "with_retry")
    assert len(q["matches"]) == 1
    assert len(q["matches"][0]["downstream_callers"]) == 1
    assert q["matches"][0]["downstream_callers"][0]["symbol_uid"] == "service.py::sync_orders"

    # Branch diversion: introduce duplicate of with_retry + modify with_retry
    _git(tmp_path, "checkout", "-b", "feat/new-client")
    (tmp_path / "new_client.py").write_text(
        """
def duplicate_retry(target, tries):
    n = 0
    while n < tries:
        out = http_get(target)
        if out == 200:
            return out
        n += 1
    return None
""",
        encoding="utf-8",
    )
    (tmp_path / "core.py").write_text(
        """
def with_retry(url, attempts):
    idx = 0
    while idx < attempts:
        res = http_get(url)
        if res == 200:
            return res
        idx += 1
    return "fallback"
""",
        encoding="utf-8",
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "diversion")

    div = check_diversion(tmp_path)
    assert len(div["duplicate_alerts"]) == 1
    assert div["duplicate_alerts"][0]["diversion_symbol"] == "new_client.py::duplicate_retry"
    assert div["duplicate_alerts"][0]["sacred_matches"][0]["symbol_uid"] == "core.py::with_retry"

    assert len(div["blast_radius"]) == 1
    assert div["blast_radius"][0]["modified_symbol"] == "core.py::with_retry"
    assert div["blast_radius"][0]["downstream_count"] == 1
    assert "static_ast_heuristic" in div["blast_radius"][0]["resolution"]
