"""Safe multi-document YAML loading for Ansible content."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import yaml


class LocatedMapping(dict):
    """A YAML mapping with one-based source lines for its keys."""

    lines: dict[str, int]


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
    def construct_yaml_map(self, node: yaml.MappingNode) -> Iterator[LocatedMapping]:
        mapping = LocatedMapping()
        yield mapping
        mapping.update(self.construct_mapping(node))
        mapping.lines = {
            key.value: key.start_mark.line + 1
            for key, _ in node.value
            if isinstance(key, yaml.ScalarNode)
        }


_LocatedLoader.add_constructor(
    "tag:yaml.org,2002:map", _LocatedLoader.construct_yaml_map
)


def load_documents(text: str, *, locations: bool = False) -> list[Any]:
    loader = _LocatedLoader if locations else _AnsibleLoader
    return list(yaml.load_all(text, Loader=loader))
