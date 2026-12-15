"""Safe multi-document YAML loading for Ansible content."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import yaml


class LocatedMapping(dict):
    """A YAML mapping with source locations for declaration discovery."""

    entries: list[tuple[Any, Any, int]]


class _AnsibleLoader(yaml.SafeLoader):
    """Read Ansible YAML without evaluating templates or decrypting vaults."""

    def construct_unsafe(self, node: yaml.Node) -> Any:
        if isinstance(node, yaml.SequenceNode):
            return self.construct_yaml_seq(node)
        if isinstance(node, yaml.MappingNode):
            return self.construct_yaml_map(node)
        return self.construct_scalar(node)


_AnsibleLoader.add_constructor("!unsafe", _AnsibleLoader.construct_unsafe)
# Encrypted values are opaque and must never become role names or import paths.
_AnsibleLoader.add_constructor("!vault", lambda loader, node: None)


class _LocatedLoader(_AnsibleLoader):
    preserve_duplicates = False

    def construct_yaml_map(self, node: yaml.MappingNode) -> Iterator[LocatedMapping]:
        mapping = LocatedMapping()
        yield mapping
        # construct_mapping expands YAML merges. Only explicit keys can be
        # alternatives, so keep the usual precedence for inherited defaults.
        explicit = {key for key, _ in node.value} if self.preserve_duplicates else set()
        mapping.update(self.construct_mapping(node))
        last = {self.construct_object(key): key for key, _ in node.value}
        mapping.entries = []
        for key, value in node.value:
            name = self.construct_object(key)
            if key in explicit or key is last[name]:
                # PyYAML caches constructed values, even those overwritten
                # when masked Jinja branches declare the same key.
                mapping.entries.append(
                    (name, self.construct_object(value), key.start_mark.line + 1)
                )


_LocatedLoader.add_constructor(
    "tag:yaml.org,2002:map", _LocatedLoader.construct_yaml_map
)


class _TemplateLoader(_LocatedLoader):
    preserve_duplicates = True


def load_documents(
    text: str, *, locations: bool = False, template: bool = False
) -> list[Any]:
    loader = _LocatedLoader if locations else _AnsibleLoader
    if template:
        loader = _TemplateLoader
    return list(yaml.load_all(text, Loader=loader))
