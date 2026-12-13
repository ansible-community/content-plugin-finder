from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class PluginKind(StrEnum):
    MODULE = "module"
    FILTER = "filter"
    LOOKUP = "lookup"
    ROLE = "role"
    INVENTORY = "inventory"
    CONNECTION = "connection"


@dataclass(frozen=True, slots=True)
class Finding:
    kind: PluginKind
    name: str
    path: str = ""
    line: int | None = None
    source: str = ""

    def key(self) -> tuple[str, str]:
        return (self.kind.value, self.name)


@dataclass
class Location:
    path: str
    line: int | None = None
    source: str = ""

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"path": self.path, "source": self.source}
        if self.line is not None:
            data["line"] = self.line
        return data


@dataclass
class NamedPlugin:
    name: str
    locations: list[Location] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "locations": [loc.to_dict() for loc in self.locations],
        }


@dataclass
class DirectoryReport:
    directory: Path
    modules: list[NamedPlugin] = field(default_factory=list)
    filters: list[NamedPlugin] = field(default_factory=list)
    lookups: list[NamedPlugin] = field(default_factory=list)
    roles: list[NamedPlugin] = field(default_factory=list)
    inventories: list[NamedPlugin] = field(default_factory=list)
    connections: list[NamedPlugin] = field(default_factory=list)

    def groups(self) -> dict[PluginKind, list[NamedPlugin]]:
        return {
            PluginKind.MODULE: self.modules,
            PluginKind.FILTER: self.filters,
            PluginKind.LOOKUP: self.lookups,
            PluginKind.ROLE: self.roles,
            PluginKind.INVENTORY: self.inventories,
            PluginKind.CONNECTION: self.connections,
        }

    @classmethod
    def from_buckets(
        cls, directory: Path, buckets: dict[PluginKind, dict[str, NamedPlugin]]
    ) -> DirectoryReport:
        report = cls(directory=directory)
        for kind, group in report.groups().items():
            group.extend(sorted(buckets[kind].values(), key=lambda p: p.name))
        return report

    def to_dict(self) -> dict[str, Any]:
        return {
            "modules": [p.to_dict() for p in self.modules],
            "filters": [p.to_dict() for p in self.filters],
            "lookups": [p.to_dict() for p in self.lookups],
            "roles": [p.to_dict() for p in self.roles],
            "inventories": [p.to_dict() for p in self.inventories],
            "connections": [p.to_dict() for p in self.connections],
        }


@dataclass
class ScanReport:
    directories: dict[str, DirectoryReport] = field(default_factory=dict)

    def merged(self) -> DirectoryReport:
        by_kind: dict[PluginKind, dict[str, NamedPlugin]] = {
            kind: {} for kind in PluginKind
        }
        for dir_report in self.directories.values():
            for kind, plugins in dir_report.groups().items():
                for plugin in plugins:
                    existing = by_kind[kind].setdefault(
                        plugin.name, NamedPlugin(name=plugin.name)
                    )
                    existing.locations.extend(plugin.locations)
        return DirectoryReport.from_buckets(Path("."), by_kind)

    def to_dict(self, by_directory: bool = False) -> dict[str, Any]:
        data: dict[str, Any] = {"all": self.merged().to_dict()}
        if by_directory:
            data["directories"] = {
                path: report.to_dict()
                for path, report in sorted(self.directories.items())
            }
        return data
