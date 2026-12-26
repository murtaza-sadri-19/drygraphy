"""Drygraphy CLI: build, check, query, and install agent skill."""

from __future__ import annotations

import json
from pathlib import Path
import shutil

import click

from drygraphy.engine import build_sacred_graph, check_diversion, query_symbol


@click.group()
def main() -> None:
    """Drygraphy: Logical AST hasher & Sacred Graph vs. Branch Diversion analyzer."""


@main.command()
@click.option("--repo", type=click.Path(exists=True, file_okay=False), default=".")
@click.option("--json-out", is_flag=True, help="Emit versioned JSON output.")
def build(repo: str, json_out: bool) -> None:
    """Build or incrementally update the Sacred Graph (.drygraphy/sacred.db)."""
    result = build_sacred_graph(Path(repo).resolve())
    if json_out:
        click.echo(json.dumps(result, indent=2))
        return
    click.echo(
        f"Sacred Graph updated ({result['sacred_branch']} @ {result['sacred_commit_sha'][:8]}): "
        f"{result['symbols_indexed']} symbols across {result['files_indexed']} files "
        f"({result['cache_hits']} blob-cache hits, {result['files_parsed']} parsed)."
    )


@main.command()
@click.option("--repo", type=click.Path(exists=True, file_okay=False), default=".")
@click.option("--depth", type=int, default=3, help="Max caller hop depth.")
@click.option("--json-out", is_flag=True, help="Emit versioned JSON output.")
def check(repo: str, depth: int, json_out: bool) -> None:
    """Check current branch/working-tree diversion against the Sacred Graph."""
    result = check_diversion(Path(repo).resolve(), max_depth=depth)
    if json_out:
        click.echo(json.dumps(result, indent=2))
        return

    if result["stale_index_warning"]:
        click.echo(
            f"[WARN] Sacred Graph index ({result['indexed_sacred_sha'][:8]}) is behind "
            f"{result['sacred_branch']}. Run `drygraphy build` to refresh.",
            err=True,
        )

    dups = result["duplicate_alerts"]
    blast = result["blast_radius"]
    click.echo(
        f"Checked {len(result['changed_files_checked'])} changed file(s): "
        f"{len(dups)} duplicate alert(s), {len(blast)} modified Sacred symbol(s)."
    )
    for d in dups:
        targets = ", ".join(m["symbol_uid"] for m in d["sacred_matches"])
        click.echo(f"  [DUPLICATE:{d['match_type']}] {d['diversion_symbol']} -> matches: {targets}")
    for b in blast:
        click.echo(
            f"  [BLAST RADIUS] {b['modified_symbol']} -> {b['downstream_count']} caller(s) "
            f"[{b['resolution']}]"
        )


@main.command()
@click.argument("term")
@click.option("--repo", type=click.Path(exists=True, file_okay=False), default=".")
@click.option("--json-out", is_flag=True, help="Emit versioned JSON output.")
def query(term: str, repo: str, json_out: bool) -> None:
    """Search Sacred Graph symbols, duplicates, and downstream callers."""
    result = query_symbol(Path(repo).resolve(), term)
    if json_out:
        click.echo(json.dumps(result, indent=2))
        return

    matches = result["matches"]
    if not matches:
        click.echo(f"No Sacred Graph symbols matching '{term}'.")
        return
    for m in matches:
        click.echo(
            f"{m['symbol_uid']} (line {m['start_line']}, {m['ast_nodes']} AST nodes) | "
            f"callers={len(m['downstream_callers'])}, duplicates={len(m['duplicate_symbols'])}"
        )


@main.command()
@click.option(
    "--target",
    type=click.Choice(["antigravity", "claude", "cursor", "codex", "gemini"]),
    default="antigravity",
    help="Agent platform to install the /drygraphy skill for.",
)
def install(target: str) -> None:
    """Install the thin /drygraphy agent skill into your coding assistant."""
    skill_src = Path(__file__).parent / "skill" / "SKILL.md"
    home = Path.home()
    dest_map = {
        "antigravity": home / ".gemini" / "config" / "skills" / "drygraphy" / "SKILL.md",
        "gemini": home / ".gemini" / "skills" / "drygraphy" / "SKILL.md",
        "claude": home / ".claude" / "skills" / "drygraphy" / "SKILL.md",
        "cursor": Path.cwd() / ".cursor" / "rules" / "drygraphy.mdc",
        "codex": home / ".codex" / "skills" / "drygraphy" / "SKILL.md",
    }
    dest = dest_map[target]
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(skill_src, dest)
    click.echo(f"Installed /drygraphy skill for {target} at {dest}")
