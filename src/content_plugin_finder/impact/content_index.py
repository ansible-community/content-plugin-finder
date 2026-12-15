from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from content_plugin_finder.crawl.orchestrator import Orchestrator, default_workers
from content_plugin_finder.discover import discover_scan_roots
from content_plugin_finder.models import PluginKind


@dataclass
class ContentIndex:
    """Maps plugin FQCNs/names to scan roots that use them."""

    collection: str
    # plugin name (as found in content, plus FQCN when normalizable) -> root relpaths
    plugin_to_roots: dict[str, list[str]] = field(default_factory=dict)
    # root relpath -> root kind
    root_kinds: dict[str, str] = field(default_factory=dict)
    # role FQCN -> root relpaths
    role_to_roots: dict[str, list[str]] = field(default_factory=dict)
    # absolute root path -> relpath
    roots: dict[str, str] = field(default_factory=dict)
    # (plugin kind, FQCN) -> runnable roots. Keep the name-only view for callers.
    plugin_key_to_roots: dict[tuple[str, str], list[str]] = field(default_factory=dict)


def classify_root(root: Path, parent: Path) -> str:
    """Return ``molecule`` or ``integration`` for a scan root."""
    if (root / "molecule.yml").is_file():
        return "molecule"
    try:
        rel = root.resolve().relative_to(parent.resolve())
    except ValueError:
        rel_parts = root.parts
    else:
        rel_parts = rel.parts
    if len(rel_parts) >= 4 and rel_parts[-4:-1] == ("tests", "integration", "targets"):
        return "integration"
    if (root / "aliases").is_file() or (root / "tasks").is_dir():
        return "integration"
    return "unknown"


def _target_consumers(targets: set[Path]) -> dict[Path, set[Path]]:
    """Map each target to visible consumers, following sibling needs/target edges."""
    hidden: set[Path] = set()
    dependencies: dict[Path, set[Path]] = defaultdict(set)
    for target in targets:
        aliases = target / "aliases"
        if aliases.is_symlink():
            continue
        try:
            lines = aliases.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError):
            continue
        for line in lines:
            alias = line.partition("#")[0].strip()
            if alias == "hidden":
                hidden.add(target)
            elif alias.startswith("needs/target/"):
                name = alias.removeprefix("needs/target/")
                if name and "/" not in name and "\\" not in name:
                    dependency = target.parent / name
                    if dependency in targets:
                        dependencies[target].add(dependency)

    consumers: dict[Path, set[Path]] = defaultdict(set)
    for consumer in targets - hidden:
        pending = [consumer]
        while pending:
            target = pending.pop()
            if consumer in consumers[target]:
                continue
            consumers[target].add(consumer)
            pending.extend(dependencies[target])
    return consumers


def _lookup_redirects(collection_root: Path, collection: str) -> dict[str, str]:
    """Map lookup aliases to direct redirects within this collection."""
    runtime = collection_root / "meta" / "runtime.yml"
    try:
        if not runtime.is_file() or not runtime.resolve().is_relative_to(
            collection_root
        ):
            return {}
        routes = yaml.safe_load(runtime.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return {}

    for key in ("plugin_routing", "lookup"):
        routes = routes.get(key) if isinstance(routes, dict) else None
    if not isinstance(routes, dict):
        return {}

    redirects: dict[str, str] = {}
    for alias, route in routes.items():
        if not isinstance(alias, str) or "." in alias or not isinstance(route, dict):
            continue
        destination = route.get("redirect")
        if isinstance(destination, str) and destination.startswith(f"{collection}."):
            redirects[f"{collection}.{alias}"] = destination
    return redirects


def build_content_index(
    parent: Path,
    *,
    collection: str,
    depth: int = 4,
    kinds: list[PluginKind] | None = None,
    workers: int = default_workers(),
    collection_root: Path | None = None,
) -> ContentIndex:
    parent = parent.resolve()
    collection_root = (collection_root or parent).resolve()
    scan_roots = discover_scan_roots(parent, depth)
    report = Orchestrator().scan(
        scan_roots,
        kinds=set(kinds or list(PluginKind)) | {PluginKind.ROLE},
        workers=workers,
        parent=parent,
    )

    index = ContentIndex(collection=collection)
    typed_roots: dict[tuple[str, str], set[str]] = defaultdict(set)
    role_to_roots: dict[str, set[str]] = defaultdict(set)

    for abs_dir, dir_report in report.directories.items():
        root = Path(abs_dir)
        try:
            rel = str(root.resolve().relative_to(parent))
        except ValueError:
            rel = str(root)
        index.roots[str(root.resolve())] = rel
        kind = classify_root(root, parent)
        index.root_kinds[rel] = kind
        if kind in {"molecule", "integration"}:
            for found_role in dir_report.roles:
                name = found_role.name
                role = name if "." in name else f"{collection}.{name}"
                role_to_roots[role].add(rel)

    targets = {
        Path(path)
        for path, rel in index.roots.items()
        if index.root_kinds[rel] == "integration"
    }
    consumers = _target_consumers(targets)
    lookup_redirects = _lookup_redirects(collection_root, collection)
    for abs_dir, dir_report in report.directories.items():
        root = Path(abs_dir)
        for plugin_kind, group in dir_report.groups().items():
            if plugin_kind == PluginKind.ROLE or not group:
                continue
            roots = {index.roots[abs_dir]}
            if root in targets and plugin_kind in {
                PluginKind.INVENTORY,
                PluginKind.CONNECTION,
            }:
                roots = {index.roots[str(target)] for target in consumers[root]}
            if not roots:
                continue
            for found in group:
                name = found.name if "." in found.name else f"{collection}.{found.name}"
                typed_roots[plugin_kind, name].update(roots)
                if plugin_kind == PluginKind.LOOKUP and name in lookup_redirects:
                    typed_roots[plugin_kind, lookup_redirects[name]].update(roots)

    index.plugin_key_to_roots = {
        key: sorted(roots) for key, roots in sorted(typed_roots.items())
    }
    plugin_to_roots: dict[str, set[str]] = defaultdict(set)
    for (_, name), roots in typed_roots.items():
        plugin_to_roots[name].update(roots)
        if name.startswith(collection + "."):
            plugin_to_roots[name[len(collection) + 1 :]].update(roots)
    index.plugin_to_roots = {k: sorted(v) for k, v in sorted(plugin_to_roots.items())}
    _expand_role_dependencies(
        role_to_roots,
        collection_root=collection_root,
        collection=collection,
        workers=workers,
    )
    index.role_to_roots = {
        role: sorted(roots) for role, roots in sorted(role_to_roots.items())
    }
    return index


def _expand_role_dependencies(
    role_to_roots: dict[str, set[str]],
    *,
    collection_root: Path,
    collection: str,
    workers: int,
) -> None:
    """Propagate roots through local role references, including dependency cycles.

    Test discovery may use a narrower parent (for example extensions/), while
    role sources and their static imports are bounded by the collection root.
    Scan each reachable role once using the same crawler as scenario discovery.
    """
    pending = set(role_to_roots)
    dependencies: dict[str, set[str]] = {}
    prefix = f"{collection}."
    while pending:
        paths: dict[str, Path] = {}
        for role in sorted(pending):
            if not role.startswith(prefix):
                continue
            short = role[len(prefix) :]
            if not short or "/" in short or "\\" in short or "." in short:
                continue
            path = (collection_root / "roles" / short).resolve()
            if path.is_relative_to(collection_root) and path.is_dir():
                paths[role] = path
        dependencies.update((role, set()) for role in pending)
        report = Orchestrator().scan(
            list(paths.values()),
            kinds=[PluginKind.ROLE],
            workers=workers,
            parent=collection_root,
        )
        for role, path in paths.items():
            dependencies[role] = {
                found.name if "." in found.name else f"{collection}.{found.name}"
                for found in report.directories[str(path)].roles
            }
        pending = {
            dependency
            for role in paths
            for dependency in dependencies[role]
            if dependency not in dependencies
        }

    for role, roots in list(role_to_roots.items()):
        roots = set(roots)
        seen = {role}
        pending = set(dependencies.get(role, ()))
        while pending:
            dependency = pending.pop()
            if dependency in seen:
                continue
            seen.add(dependency)
            role_to_roots.setdefault(dependency, set()).update(roots)
            pending.update(dependencies.get(dependency, ()))


def roots_using_plugins(index: ContentIndex, plugins: set[str]) -> dict[str, list[str]]:
    """Return root_relpath -> list of matching plugin names."""
    hits: dict[str, list[str]] = defaultdict(list)
    for plugin in plugins:
        for root in index.plugin_to_roots.get(plugin, []):
            hits[root].append(plugin)
        # try FQCN / short variants
        if "." not in plugin:
            fqcn = f"{index.collection}.{plugin}"
            for root in index.plugin_to_roots.get(fqcn, []):
                if plugin not in hits[root]:
                    hits[root].append(plugin)
        elif plugin.startswith(index.collection + "."):
            short = plugin[len(index.collection) + 1 :]
            for root in index.plugin_to_roots.get(short, []):
                if plugin not in hits[root]:
                    hits[root].append(plugin)
    return {k: sorted(set(v)) for k, v in sorted(hits.items())}


def roots_using_roles(index: ContentIndex, roles: set[str]) -> dict[str, list[str]]:
    """Return root relpath to matching normalized role FQCNs."""
    hits: dict[str, set[str]] = defaultdict(set)
    for role in roles:
        for root in index.role_to_roots.get(role, []):
            hits[root].add(role)
    return {root: sorted(found) for root, found in sorted(hits.items())}
