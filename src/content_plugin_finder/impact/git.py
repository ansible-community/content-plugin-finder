from __future__ import annotations

import subprocess
from pathlib import Path


def list_changed_files(
    repo: Path,
    *,
    base: str,
    head: str = "HEAD",
    merge_base: bool = True,
) -> list[str]:
    """Return paths changed between base and head (repo-relative).

    Uses three-dot ``base...head`` (merge-base) by default, which is what you
    want for PR CI. Set ``merge_base=False`` for two-dot ``base head``.
    """
    changed, _ = list_changed_files_with_rename_sources(
        repo, base=base, head=head, merge_base=merge_base
    )
    return changed


def list_changed_files_with_rename_sources(
    repo: Path,
    *,
    base: str,
    head: str = "HEAD",
    merge_base: bool = True,
) -> tuple[list[str], list[str]]:
    """Return the usual changed paths and the old paths of detected renames."""
    args = ["git", "diff", "--name-status", "--diff-filter=ACMRD"]
    if merge_base:
        args.append(f"{base}...{head}")
    else:
        args.extend((base, head))

    try:
        out = subprocess.check_output(
            args, cwd=repo.resolve(), stderr=subprocess.PIPE, text=True
        )
    except subprocess.CalledProcessError as exc:
        err = (exc.stderr or "").strip() or str(exc)
        raise RuntimeError(f"git diff failed: {err}") from exc
    except FileNotFoundError as exc:
        raise RuntimeError("git executable not found") from exc

    changed = []
    rename_sources = []
    for line in out.splitlines():
        status, *paths = line.split("\t")
        if not paths:
            continue
        changed.append(paths[-1].strip())
        if status.startswith("R"):
            rename_sources.append(paths[0].strip())
    return changed, rename_sources


def read_changed_files_from_lines(lines: list[str]) -> list[str]:
    """Normalize a list of path lines (e.g. from stdin)."""
    files: list[str] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        files.append(line)
    return files
