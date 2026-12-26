"""Tree-sitter AST extraction for Python and JavaScript functions, calls, and routes."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from tree_sitter import Language, Node, Parser
import tree_sitter_javascript
import tree_sitter_python


@dataclass(frozen=True)
class ExtractedSymbol:
    """A function or method extracted from a source file."""

    symbol_uid: str
    name: str
    qualified_name: str
    rel_path: str
    language: str
    start_line: int
    end_line: int
    ast_nodes: int
    params: tuple[str, ...]
    decorators: tuple[str, ...]
    calls: tuple[str, ...]
    node: Node
    source_bytes: bytes


@lru_cache(maxsize=4)
def _get_parser(language: str) -> Parser:
    if language == "python":
        return Parser(Language(tree_sitter_python.language()))
    if language == "javascript":
        return Parser(Language(tree_sitter_javascript.language()))
    raise ValueError(f"Unsupported language: {language}")


def _count_nodes(node: Node) -> int:
    count = 1
    for child in node.children:
        count += _count_nodes(child)
    return count


def _node_text(node: Node, source: bytes) -> str:
    return source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _extract_calls(node: Node, source: bytes, language: str) -> tuple[str, ...]:
    calls: list[str] = []
    call_type = "call" if language == "python" else "call_expression"

    def walk(curr: Node) -> None:
        if curr.type == call_type:
            fn_node = curr.child_by_field_name("function")
            if fn_node is not None:
                calls.append(_node_text(fn_node, source))
        for child in curr.children:
            walk(child)

    walk(node)
    return tuple(calls)


def _extract_python_params(fn_node: Node, source: bytes) -> tuple[str, ...]:
    params_node = fn_node.child_by_field_name("parameters")
    if params_node is None:
        return ()
    names: list[str] = []
    for child in params_node.named_children:
        if child.type == "identifier":
            names.append(_node_text(child, source))
        elif child.type in ("typed_parameter", "default_parameter", "typed_default_parameter"):
            ident = child.child_by_field_name("name") or (
                child.named_children[0] if child.named_children else None
            )
            if ident is not None and ident.type == "identifier":
                names.append(_node_text(ident, source))
    return tuple(names)


def _extract_js_params(fn_node: Node, source: bytes) -> tuple[str, ...]:
    params_node = fn_node.child_by_field_name("parameters")
    if params_node is None:
        return ()
    names: list[str] = []
    for child in params_node.named_children:
        if child.type == "identifier":
            names.append(_node_text(child, source))
    return tuple(names)


def extract_symbols(
    rel_path: str, language: str, source_bytes: bytes
) -> list[ExtractedSymbol]:
    """Parse source_bytes with tree-sitter and return all functions/methods."""
    parser = _get_parser(language)
    tree = parser.parse(source_bytes)
    symbols: list[ExtractedSymbol] = []

    def walk(node: Node, class_stack: list[str], decorators: tuple[str, ...]) -> None:
        if language == "python":
            if node.type == "decorated_definition":
                decs = tuple(
                    _node_text(c, source_bytes)
                    for c in node.children
                    if c.type == "decorator"
                )
                for c in node.named_children:
                    if c.type in ("function_definition", "class_definition"):
                        walk(c, class_stack, decs)
                return

            if node.type == "class_definition":
                name_node = node.child_by_field_name("name")
                cls_name = _node_text(name_node, source_bytes) if name_node else "Class"
                for c in node.named_children:
                    walk(c, [*class_stack, cls_name], ())
                return

            if node.type == "function_definition":
                name_node = node.child_by_field_name("name")
                fn_name = _node_text(name_node, source_bytes) if name_node else "<anon>"
                qname = ".".join([*class_stack, fn_name])
                body = node.child_by_field_name("body") or node
                symbols.append(
                    ExtractedSymbol(
                        symbol_uid=f"{rel_path}::{qname}",
                        name=fn_name,
                        qualified_name=qname,
                        rel_path=rel_path,
                        language=language,
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        ast_nodes=_count_nodes(node),
                        params=_extract_python_params(node, source_bytes),
                        decorators=decorators,
                        calls=_extract_calls(body, source_bytes, language),
                        node=node,
                        source_bytes=source_bytes,
                    )
                )
                return

        elif language == "javascript":
            if node.type == "class_declaration":
                name_node = node.child_by_field_name("name")
                cls_name = _node_text(name_node, source_bytes) if name_node else "Class"
                for c in node.named_children:
                    walk(c, [*class_stack, cls_name], ())
                return

            if node.type in ("function_declaration", "method_definition"):
                name_node = node.child_by_field_name("name")
                fn_name = _node_text(name_node, source_bytes) if name_node else "<anon>"
                qname = ".".join([*class_stack, fn_name])
                body = node.child_by_field_name("body") or node
                symbols.append(
                    ExtractedSymbol(
                        symbol_uid=f"{rel_path}::{qname}",
                        name=fn_name,
                        qualified_name=qname,
                        rel_path=rel_path,
                        language=language,
                        start_line=node.start_point[0] + 1,
                        end_line=node.end_point[0] + 1,
                        ast_nodes=_count_nodes(node),
                        params=_extract_js_params(node, source_bytes),
                        decorators=decorators,
                        calls=_extract_calls(body, source_bytes, language),
                        node=node,
                        source_bytes=source_bytes,
                    )
                )
                return

        for child in node.named_children:
            walk(child, class_stack, ())

    walk(tree.root_node, [], ())
    return symbols
