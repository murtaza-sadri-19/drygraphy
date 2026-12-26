"""Configuration loader with strict schema validation and zero-config defaults."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_IGNORE_PATTERNS = [
    "**/test_*",
    "**/*_test.py",
    "**/*.test.js",
    "**/*.spec.js",
    "**/*.min.js",
    "**/migrations/**",
    "**/node_modules/**",
    "**/.venv/**",
    "**/dist/**",
    "**/build/**",
    "**/.drygraphy/**",
]


@dataclass(frozen=True)
class DrygraphyConfig:
    """Validated configuration for Drygraphy."""

    sacred_branch: str = "main"
    min_ast_nodes: int = 35
    ignore_patterns: tuple[str, ...] = field(
        default_factory=lambda: tuple(DEFAULT_IGNORE_PATTERNS)
    )


def load_config(repo_root: Path) -> DrygraphyConfig:
    """Load `.drygraphy.yaml` if present; otherwise return safe defaults."""
    cfg_path = repo_root / ".drygraphy.yaml"
    if not cfg_path.is_file():
        return DrygraphyConfig()

    raw: Any = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(".drygraphy.yaml must be a YAML mapping")

    sacred_branch = raw.get("sacred_branch", "main")
    if not isinstance(sacred_branch, str) or not sacred_branch.strip():
        raise ValueError("sacred_branch must be a non-empty string")

    min_ast_nodes = raw.get("min_ast_nodes", 35)
    if not isinstance(min_ast_nodes, int) or min_ast_nodes < 1:
        raise ValueError("min_ast_nodes must be a positive integer")

    ignore_raw = raw.get("ignore_patterns", DEFAULT_IGNORE_PATTERNS)
    if not isinstance(ignore_raw, list) or not all(
        isinstance(p, str) and ".." not in Path(p).parts for p in ignore_raw
    ):
        raise ValueError("ignore_patterns must be a list of relative glob strings")

    return DrygraphyConfig(
        sacred_branch=sacred_branch.strip(),
        min_ast_nodes=min_ast_nodes,
        ignore_patterns=tuple(ignore_raw),
    )
