"""Logical hashing: alpha-renamed AST BLAKE2b, effect sequence, route contract, and file Merkle hash."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re

from tree_sitter import Node

from drygraphy.extract import ExtractedSymbol

_IGNORED_AST_TYPES = {"comment"}
_ROUTE_RE = re.compile(
    r"@([A-Za-z_][A-Za-z0-9_]*)\.(get|post|put|patch|delete|route)\(\s*['\"]([^'\"]+)['\"]",
    re.IGNORECASE,
)
_PATH_PARAM_RE = re.compile(r"\{[^}]+\}|:[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class HashedSymbol:
    """Extracted symbol enriched with deterministic logical fingerprints."""

    symbol_uid: str
    name: str
    qualified_name: str
    rel_path: str
    language: str
    start_line: int
    end_line: int
    ast_nodes: int
    logic_hash: str
    effect_hash: str
    route_signature: str | None
    calls: tuple[str, ...]
    imports: tuple[tuple[str, str], ...] = ()
    class_name: str | None = None


def _blake2b(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).hexdigest()


def _collect_local_vars(sym: ExtractedSymbol) -> dict[str, str]:
    """Map local variable and parameter names to canonical $v0, $v1..."""
    mapping: dict[str, str] = {}

    def register(name: str) -> None:
        if name not in mapping and name not in ("self", "cls", "this"):
            mapping[name] = f"$v{len(mapping)}"

    for p in sym.params:
        register(p)

    # Also alpha-rename Python assignment targets & JS variable declarators
    def walk(node: Node) -> None:
        if sym.language == "python" and node.type == "assignment":
            left = node.child_by_field_name("left")
            if left is not None and left.type == "identifier":
                register(
                    sym.source_bytes[left.start_byte : left.end_byte].decode(
                        "utf-8", errors="replace"
                    )
                )
        elif sym.language == "javascript" and node.type == "variable_declarator":
            name_node = node.child_by_field_name("name")
            if name_node is not None and name_node.type == "identifier":
                register(
                    sym.source_bytes[name_node.start_byte : name_node.end_byte].decode(
                        "utf-8", errors="replace"
                    )
                )
        for child in node.named_children:
            walk(child)

    walk(sym.node)
    return mapping


def _canonical_ast_sexpr(
    node: Node, source: bytes, local_vars: dict[str, str], fn_name: str
) -> str:
    """Serialize AST into a canonical S-expression with alpha-renamed locals (O(N) buffer)."""
    out: list[str] = []

    def emit(curr: Node) -> None:
        if curr.type in _IGNORED_AST_TYPES:
            return
        if curr.type == "expression_statement" and len(curr.named_children) == 1:
            if curr.named_children[0].type == "string":
                return

        if not curr.named_children:
            raw = source[curr.start_byte : curr.end_byte].decode("utf-8", errors="replace")
            if curr.type == "identifier":
                if raw == fn_name:
                    out.append("(fn_name)")
                else:
                    out.append(f"(id:{local_vars.get(raw, raw)})")
            else:
                out.append(f"({curr.type}:{raw})")
            return

        out.append(f"({curr.type}")
        for c in curr.children:
            # Keep ALL unnamed operator/keyword tokens (e.g. and, or, +=, -=, in, not in, is, is not, //, %)
            # while skipping pure punctuation delimiters.
            if c.is_named or c.type not in ("(", ")", "[", "]", "{", "}", ",", ":", ";", "."):
                emit(c)
        out.append(")")

    emit(node)
    return "".join(out)


def compute_route_signature(
    decorators: tuple[str, ...],
    router_prefixes: tuple[tuple[str, str], ...] = (),
) -> str | None:
    """Normalize HTTP route decorators (with router prefix) into method + path shape."""
    prefix_map = dict(router_prefixes)
    for dec in decorators:
        match = _ROUTE_RE.search(dec)
        if match:
            router_var = match.group(1)
            verb = match.group(2).upper()
            raw_path = match.group(3)
            prefix = prefix_map.get(router_var, "").rstrip("/")
            if prefix and not raw_path.startswith("/"):
                raw_path = f"/{raw_path}"
            full_path = f"{prefix}{raw_path}" or "/"
            norm_path = _PATH_PARAM_RE.sub("{param}", full_path)
            return f"{verb} {norm_path}"
    return None


def hash_symbol(sym: ExtractedSymbol) -> HashedSymbol:
    """Compute logic_hash, effect_hash, and route_signature for a symbol."""
    local_vars = _collect_local_vars(sym)
    body = sym.node.child_by_field_name("body") or sym.node
    canonical = _canonical_ast_sexpr(body, sym.source_bytes, local_vars, sym.name)

    logic_hash = _blake2b(f"{sym.language}:{canonical}")
    effect_hash = _blake2b("|".join(sym.calls)) if sym.calls else ""
    route_sig = compute_route_signature(sym.decorators, sym.router_prefixes)

    return HashedSymbol(
        symbol_uid=sym.symbol_uid,
        name=sym.name,
        qualified_name=sym.qualified_name,
        rel_path=sym.rel_path,
        language=sym.language,
        start_line=sym.start_line,
        end_line=sym.end_line,
        ast_nodes=sym.ast_nodes,
        logic_hash=logic_hash,
        effect_hash=effect_hash,
        route_signature=route_sig,
        calls=sym.calls,
        imports=sym.imports,
        class_name=sym.class_name,
    )


def compute_file_logic_hash(hashed_symbols: list[HashedSymbol]) -> str:
    """Compute a Merkle-style hash over sorted symbol logic hashes in a file."""
    ordered = sorted(s.logic_hash for s in hashed_symbols)
    return _blake2b("|".join(ordered))
