"""Literal inventory and connection declarations in test content."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from pathlib import Path

import yaml

from content_plugin_finder.crawl.ansible_yaml import LocatedMapping, load_documents
from content_plugin_finder.crawl.base import Crawler
from content_plugin_finder.crawl.context import YAML_SUFFIXES, CrawlContext
from content_plugin_finder.models import Finding, PluginKind

_NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")
_TASK_LISTS = {
    "tasks",
    "pre_tasks",
    "post_tasks",
    "handlers",
    "block",
    "rescue",
    "always",
}
_VARIABLE_ACTIONS = {
    "set_fact",
    "ansible.builtin.set_fact",
    "add_host",
    "ansible.builtin.add_host",
}
_VARIABLE_SOURCES = {"vars", "roles"} | _VARIABLE_ACTIONS
_JINJA = re.compile(r"{#.*?#}|{%.*?%}|{{.*?}}", re.DOTALL)


def _mask_template(match: re.Match[str]) -> str:
    # Preserve line numbers. A dynamic value must never turn into a literal name.
    token = match.group()
    marker = "__dynamic__!"
    if token.startswith("{#"):
        marker = ""
    elif token.startswith("{%"):
        # Only drop standalone statements. Joining two inline branches could
        # otherwise invent a plugin name that appears in neither branch.
        start = match.string.rfind("\n", 0, match.start()) + 1
        if not match.string[start : match.start()].strip():
            marker = ""
    return marker + "\n" * token.count("\n")


def _yaml_findings(path: Path, document: object) -> Iterator[Finding]:
    # Only play/task mappings can set the connection keyword. Inventory sources
    # use a top-level plugin key, while ansible_connection is a variable.
    pending = [(document, isinstance(document, list))]
    seen: set[int] = set()
    while pending:
        node, executable = pending.pop()
        if not isinstance(node, (LocatedMapping, list)) or id(node) in seen:
            continue
        seen.add(id(node))
        if isinstance(node, list):
            pending.extend((item, executable) for item in reversed(node))
            continue
        for key, value, line in node.entries:
            if isinstance(value, (dict, list)):
                if executable and key == "args":
                    # A task can put its action's arguments before the action key.
                    if isinstance(value, dict) and _VARIABLE_ACTIONS & node.keys():
                        pending.append((value, False))
                    continue
                if (
                    executable
                    and key not in _TASK_LISTS
                    and key not in _VARIABLE_SOURCES
                ):
                    continue
                pending.append((value, executable and key in _TASK_LISTS))
                continue
            if not isinstance(value, str) or not _NAME.fullmatch(value):
                continue
            if key == "plugin" and node is document:
                kind = PluginKind.INVENTORY
            elif key == "ansible_connection" or (key == "connection" and executable):
                kind = PluginKind.CONNECTION
            else:
                continue
            yield Finding(kind, value, str(path), line, f"yaml-{key}")


def _ini_findings(path: Path, text: str) -> Iterator[Finding]:
    for number, line in enumerate(text.splitlines(), 1):
        if "ansible_connection" not in line:
            continue
        # Group variables allow spaces around '=', host variables use key=value.
        line = re.sub(r"^\s*ansible_connection\s*=\s*", "ansible_connection=", line)
        try:
            fields = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not fields or fields[0].startswith(";"):
            continue
        for field in fields:
            if field.startswith(";"):
                break
            key, _, value = field.partition("=")
            if key == "ansible_connection" and _NAME.fullmatch(value):
                yield Finding(
                    PluginKind.CONNECTION,
                    value,
                    str(path),
                    number,
                    "ini-ansible_connection",
                )


def _extensionless_yaml(relative: Path) -> bool:
    if relative.suffix:
        return False
    if relative.name == "main" and relative.parent.name in {"tasks", "handlers"}:
        return True
    return any(part in {"group_vars", "host_vars"} for part in relative.parent.parts)


def _scan_declarations(ctx: CrawlContext) -> Iterator[Finding]:
    for path in sorted(ctx.root.rglob("*")):
        relative = path.relative_to(ctx.root)
        suffix = path.suffix.lower()
        inventory = path.name in {"inventory", "hosts"}
        if (
            suffix not in YAML_SUFFIXES | {".ini", ".j2"}
            and not inventory
            and not _extensionless_yaml(relative)
        ):
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        if not path.is_file() or not path.resolve().is_relative_to(ctx.root):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            ctx.errors.append(f"{path}: {exc}")
            continue
        if "plugin" not in text and "connection" not in text:
            continue
        conditional = suffix == ".j2" and "{%" in text
        if suffix == ".j2":
            text = _JINJA.sub(_mask_template, text)
        if suffix == ".ini":
            yield from _ini_findings(path, text)
            continue
        # A plain .j2, hosts or inventory file can be YAML or INI. Prefer
        # structured YAML so examples inside comments and scalars stay inert.
        maybe_ini = (
            (inventory or suffix == ".j2")
            and not path.name.lower().endswith((".yml.j2", ".yaml.j2"))
            and "ansible_connection" in text
        )
        try:
            documents = load_documents(text, locations=True, template=conditional)
        except (ValueError, yaml.YAMLError):
            if not maybe_ini:
                ctx.errors.append(f"{path}: invalid YAML declaration source")
                continue
            documents = []
        if maybe_ini and not any(isinstance(doc, (dict, list)) for doc in documents):
            yield from _ini_findings(path, text)
            continue
        for document in documents:
            yield from _yaml_findings(path, document)


class _DeclarationCrawler(Crawler):
    def crawl(self, ctx: CrawlContext) -> Iterator[Finding]:
        if ctx.declarations is None:
            ctx.declarations = list(_scan_declarations(ctx))
        return (finding for finding in ctx.declarations if finding.kind in self.kinds)


class InventoryCrawler(_DeclarationCrawler):
    name = "inventory"
    kinds = frozenset({PluginKind.INVENTORY})


class ConnectionCrawler(_DeclarationCrawler):
    name = "connection"
    kinds = frozenset({PluginKind.CONNECTION})
