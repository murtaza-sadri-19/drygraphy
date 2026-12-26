"""Git-aware file discovery, blob SHA lookup, and branch diversion detection."""

from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatch
import os
from pathlib import Path
import subprocess

SUPPORTED_EXTENSIONS = {".py": "python", ".js": "javascript", ".mjs": "javascript"}
MAX_SOURCE_FILE_BYTES = 512 * 1024  # Skip vendored/minified bundles > 512 KB


@dataclass(frozen=True)
class SourceFile:
    """Tracked source file with optional git blob SHA."""

    rel_path: str
    abs_path: Path
    language: str
    blob_sha: str | None


def _run_git(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run git safely via parameterized argv (no shell interpolation)."""
    return subprocess.run(
        ["git", *args],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )


def is_ignored(rel_path: str, ignore_patterns: tuple[str, ...]) -> bool:
    """Return True if a relative POSIX path matches any configured ignore glob."""
    norm = rel_path.replace("\\", "/")
    for pat in ignore_patterns:
        if fnmatch(norm, pat) or (pat.startswith("**/") and fnmatch(norm, pat[3:])):
            return True
    return False


def get_head_sha(repo_root: Path, ref: str = "HEAD") -> str | None:
    """Return the resolved git commit SHA for a ref, or None if unavailable."""
    res = _run_git(repo_root, "rev-parse", "--verify", ref)
    return res.stdout.strip() if res.returncode == 0 else None


def get_merge_base(repo_root: Path, sacred_branch: str) -> str | None:
    """Return the merge-base commit SHA between sacred_branch and HEAD."""
    res = _run_git(repo_root, "merge-base", sacred_branch, "HEAD")
    return res.stdout.strip() if res.returncode == 0 else None


def detect_files(
    repo_root: Path, ignore_patterns: tuple[str, ...]
) -> list[SourceFile]:
    """Discover supported source files and their git blob SHAs."""
    ls_res = _run_git(repo_root, "ls-files", "-s")
    files: list[SourceFile] = []

    if ls_res.returncode == 0 and ls_res.stdout.strip():
        for line in ls_res.stdout.splitlines():
            # Format: <mode> <blob_sha> <stage>\t<path>
            meta, _, rel_path = line.partition("\t")
            parts = meta.split()
            if len(parts) < 2 or not rel_path:
                continue
            ext = Path(rel_path).suffix.lower()
            lang = SUPPORTED_EXTENSIONS.get(ext)
            if not lang or is_ignored(rel_path, ignore_patterns):
                continue
            abs_path = repo_root / rel_path
            if abs_path.is_file() and abs_path.stat().st_size <= MAX_SOURCE_FILE_BYTES:
                files.append(
                    SourceFile(
                        rel_path=rel_path.replace("\\", "/"),
                        abs_path=abs_path,
                        language=lang,
                        blob_sha=parts[1],
                    )
                )
        return files

    # Fallback for non-git or freshly initialized directories (prune ignored dirs early)
    skip_dirs = {".git", "node_modules", ".venv", "dist", "build", "__pycache__", ".drygraphy"}
    for root, dirnames, filenames in os.walk(repo_root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        root_path = Path(root)
        for fname in filenames:
            ext = Path(fname).suffix.lower()
            lang = SUPPORTED_EXTENSIONS.get(ext)
            if not lang:
                continue
            path = root_path / fname
            rel = path.relative_to(repo_root).as_posix()
            if is_ignored(rel, ignore_patterns) or path.stat().st_size > MAX_SOURCE_FILE_BYTES:
                continue
            files.append(
                SourceFile(rel_path=rel, abs_path=path, language=lang, blob_sha=None)
            )
    return files


def detect_changed_files(
    repo_root: Path, sacred_branch: str, ignore_patterns: tuple[str, ...]
) -> list[SourceFile]:
    """Return source files modified/added on HEAD or working tree vs sacred_branch."""
    changed_paths: set[str] = set()

    diff_branch = _run_git(
        repo_root, "diff", "--name-only", f"{sacred_branch}...HEAD"
    )
    if diff_branch.returncode == 0:
        changed_paths.update(
            p.strip() for p in diff_branch.stdout.splitlines() if p.strip()
        )

    diff_working = _run_git(repo_root, "diff", "--name-only", "HEAD")
    if diff_working.returncode == 0:
        changed_paths.update(
            p.strip() for p in diff_working.stdout.splitlines() if p.strip()
        )

    untracked = _run_git(repo_root, "ls-files", "--others", "--exclude-standard")
    if untracked.returncode == 0:
        changed_paths.update(
            p.strip() for p in untracked.stdout.splitlines() if p.strip()
        )

    results: list[SourceFile] = []
    for rel in sorted(changed_paths):
        ext = Path(rel).suffix.lower()
        lang = SUPPORTED_EXTENSIONS.get(ext)
        if not lang or is_ignored(rel, ignore_patterns):
            continue
        abs_path = repo_root / rel
        if abs_path.is_file():
            results.append(
                SourceFile(
                    rel_path=rel.replace("\\", "/"),
                    abs_path=abs_path,
                    language=lang,
                    blob_sha=None,
                )
            )
    return results
