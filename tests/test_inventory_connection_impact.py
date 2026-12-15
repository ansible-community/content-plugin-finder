import io
import json
from pathlib import Path

import pytest

from content_plugin_finder.cli import main
from content_plugin_finder.collection.graph import build_collection_graph
from content_plugin_finder.impact.content_index import build_content_index
from content_plugin_finder.impact.engine import compute_impact

TARGETS = "tests/integration/targets"
MOLECULE = "extensions/molecule"


def _write(path: Path, content: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


@pytest.fixture
def collection(tmp_path):
    _write(tmp_path / "galaxy.yml", "namespace: acme\nname: cloud\n")
    return tmp_path


def test_conditional_template_impact(collection):
    for kind, key in [("inventory", "plugin"), ("connection", "ansible_connection")]:
        for name in ("first", "second"):
            _write(collection / f"plugins/{kind}/{name}.py")
        _write(
            collection / TARGETS / kind / "templates/hosts.j2",
            "{% if flag %}\n"
            f"{key}: acme.cloud.first\n"
            "{% else %}\n"
            f"{key}: acme.cloud.second\n"
            "{% endif %}\n",
        )

    graph = build_collection_graph(collection)
    index = build_content_index(collection, collection=graph.collection, workers=1)
    for kind in ("inventory", "connection"):
        for names in [("first",), ("second",), ("first", "second")]:
            files = [f"plugins/{kind}/{name}.py" for name in names]
            report = compute_impact(
                collection_root=collection,
                graph=graph,
                content_index=index,
                changed_files=files,
            )
            target = f"{TARGETS}/{kind}"
            assert report.integration_targets == [target]
            assert report.reasons == {
                target: [
                    f"plugin:acme.cloud.{name} via plugins/{kind}/{name}.py"
                    for name in names
                ]
            }


def test_extensionless_connection_impact(collection):
    entry = "plugins/connection/session.py"
    _write(collection / entry)
    targets = collection / TARGETS
    for path in [
        "group/group_vars/all",
        "host/host_vars/server",
        "other/files/example",
    ]:
        _write(targets / path, "ansible_connection: acme.cloud.session\n")
    for path in ["task/tasks/main", "handler/handlers/main"]:
        _write(targets / path, "- debug: {}\n  connection: acme.cloud.session\n")
    report = compute_impact(
        collection_root=collection, changed_files=[entry], workers=1
    )
    assert report.integration_targets == [
        f"{TARGETS}/{name}" for name in ["group", "handler", "host", "task"]
    ]
    assert report.reasons == {
        target: [f"plugin:acme.cloud.session via {entry}"]
        for target in report.integration_targets
    }


def test_variable_action_args_impact(collection):
    entry = "plugins/connection/session.py"
    _write(collection / entry)
    target = f"{TARGETS}/producer"
    scenario = f"{MOLECULE}/producer"
    args = "  args:\n    ansible_connection: acme.cloud.session\n"
    _write(
        collection / target / "tasks/main.yml",
        "- ansible.builtin.add_host:\n    name: test\n" + args,
    )
    _write(collection / scenario / "molecule.yml", "driver: {name: default}\n")
    _write(
        collection / scenario / "converge.yml",
        "- hosts: all\n  tasks:\n    - set_fact:\n      args:\n        ansible_connection: session\n",
    )
    _write(collection / TARGETS / "other/tasks/main.yml", "- debug:\n" + args)
    report = compute_impact(
        collection_root=collection, changed_files=[entry], workers=1
    )
    assert report.integration_targets == [target]
    assert report.molecule_scenarios == [scenario]
    assert report.reasons == {
        root: [f"plugin:acme.cloud.session via {entry}"] for root in [target, scenario]
    }


def test_plain_yaml_inventory_and_shared_helper(collection):
    root = collection
    helper = "plugins/inventory_utils/_base.py"
    _write(root / helper)
    for name, target in [("vms", "first"), ("hosts", "second")]:
        _write(
            root / f"plugins/inventory/{name}.py",
            "from ansible_collections.acme.cloud.plugins.inventory_utils._base import Base\n",
        )
        _write(
            root / TARGETS / target / "runme.sh",
            "ansible-playbook -i files/test.yml play.yml\n",
        )
        _write(
            root / TARGETS / target / "files/test.yml",
            f"---\nplugin: acme.cloud.{name}\n",
        )
    graph = build_collection_graph(root)
    assert graph.plugins_for_file(helper) == ["acme.cloud.hosts", "acme.cloud.vms"]
    assert not graph.resolve("_base")
    index = build_content_index(root, collection=graph.collection, workers=1)
    for files, expected in [
        (["plugins/inventory/vms.py"], ["first"]),
        (["plugins/inventory/hosts.py"], ["second"]),
        (
            ["plugins/inventory/vms.py", "plugins/inventory/hosts.py"],
            ["first", "second"],
        ),
        ([helper], ["first", "second"]),
    ]:
        report = compute_impact(
            collection_root=root, graph=graph, content_index=index, changed_files=files
        )
        assert report.integration_targets == [f"{TARGETS}/{name}" for name in expected]
        assert report.molecule_scenarios == []
        assert set(report.reasons) == set(report.integration_targets)


@pytest.mark.parametrize("workers", [1, 2])
def test_hidden_helper_aliases_and_lookup_collision(collection, workers):
    root = collection
    targets = root / TARGETS
    entry = "plugins/connection/session.py"
    _write(root / entry)
    _write(targets / "helper/aliases", "hidden\nneeds/target/bridge\n")
    _write(
        targets / "helper/templates/generated.j2",
        "[group:vars]\n{% if remote %}\nansible_connection=acme.cloud.session\n{% endif %}\n",
    )
    _write(targets / "bridge/aliases", "hidden\nneeds/target/helper\n")
    _write(
        targets / "first/aliases",
        "needs/target/helper # dependency\nneeds/target/bridge\n",
    )
    _write(targets / "second/aliases", "needs/target/bridge\n")
    _write(
        targets / "other/aliases",
        "helper\n# needs/target/helper\nneeds/target/../helper\nneeds/target/missing\n",
    )
    _write(
        targets / "other/tasks/main.yml",
        """- debug:
    msg: "{{ lookup('session') }} {{ lookup('acme.cloud.session') }}"
""",
    )
    report = compute_impact(
        collection_root=root, changed_files=[entry], workers=workers
    )
    assert report.affected_plugins == ["acme.cloud.session"]
    assert report.integration_targets == [f"{TARGETS}/first", f"{TARGETS}/second"]
    assert report.reasons == {
        target: [f"plugin:acme.cloud.session via {entry}"]
        for target in report.integration_targets
    }
    for consumer in ["first", "second"]:
        (targets / consumer / "aliases").unlink()
    assert not compute_impact(
        collection_root=root, changed_files=[entry], workers=workers
    ).reasons


def test_lookup_redirect_matches_short_and_qualified_aliases(collection):
    lookup = "plugins/lookup/parameter.py"
    connection = "plugins/connection/session.py"
    _write(collection / lookup)
    _write(collection / connection)
    _write(
        collection / "meta/runtime.yml",
        """plugin_routing:
  lookup:
    session:
      redirect: acme.cloud.parameter
""",
    )
    for target, name in [("short", "session"), ("qualified", "acme.cloud.session")]:
        _write(
            collection / TARGETS / target / "tasks/main.yml",
            f"""- debug:
    msg: "{{{{ lookup('{name}', 'key') }}}}"
""",
        )

    report = compute_impact(
        collection_root=collection, changed_files=[lookup], workers=1
    )
    assert report.integration_targets == [f"{TARGETS}/qualified", f"{TARGETS}/short"]
    assert report.affected_plugins == ["acme.cloud.parameter"]
    assert report.reasons == {
        target: [f"plugin:acme.cloud.parameter via {lookup}"]
        for target in report.integration_targets
    }

    report = compute_impact(
        collection_root=collection, changed_files=[connection], workers=1
    )
    assert report.integration_targets == []


def test_same_name_providers_keep_distinct_transitive_dependencies(collection):
    root = collection
    shared = "plugins/module_utils/common.py"
    _write(root / shared)
    for kind in ("inventory", "connection", "lookup"):
        _write(root / f"plugins/module_utils/{kind}.py", "from .common import shared\n")
        _write(
            root / f"plugins/{kind}/same.py",
            f"from ..module_utils.{kind} import helper\n",
        )
        _write(root / MOLECULE / kind / "molecule.yml", "driver: {name: default}\n")
    _write(root / MOLECULE / "inventory/config.yml", "plugin: same\n")
    _write(
        root / MOLECULE / "connection/converge.yml",
        "- hosts: all\n  connection: acme.cloud.same\n",
    )
    _write(
        root / MOLECULE / "lookup/converge.yml",
        """- hosts: all
  vars:
    result: "{{ lookup('acme.cloud.same') }}"
""",
    )
    graph = build_collection_graph(root)
    assert graph.resolve("same").entry_files == [
        "plugins/connection/same.py",
        "plugins/inventory/same.py",
        "plugins/lookup/same.py",
    ]
    index = build_content_index(root, collection=graph.collection, workers=1)
    assert index.plugin_to_roots["same"] == index.plugin_to_roots["acme.cloud.same"]
    for kind in ("inventory", "connection", "lookup"):
        for path in (f"plugins/{kind}/same.py", f"plugins/module_utils/{kind}.py"):
            report = compute_impact(
                collection_root=root,
                changed_files=[path],
                graph=graph,
                content_index=index,
            )
            assert report.molecule_scenarios == [f"{MOLECULE}/{kind}"]
            assert report.affected_plugins == ["acme.cloud.same"]
    report = compute_impact(
        collection_root=root, changed_files=[shared], graph=graph, content_index=index
    )
    assert report.molecule_scenarios == [
        f"{MOLECULE}/{kind}" for kind in ("connection", "inventory", "lookup")
    ]


def test_mixed_impact_and_cli(collection, monkeypatch, capsys):
    root = collection
    inventory = "plugins/inventory/hosts.py"
    connection = "plugins/connection/remote.py"
    paths = [
        inventory,
        connection,
        "plugins/modules/provision.py",
        "plugins/filter/convert.py",
        "plugins/lookup/fetch.py",
        "roles/setup/tasks/main.yml",
    ]
    for path in paths:
        _write(root / path)
    for scenario in ("both", "inventory", "connection", "foreign"):
        _write(root / MOLECULE / scenario / "molecule.yml", "driver: {name: default}\n")
    _write(
        root / MOLECULE / "foreign/config.yml",
        "plugin: other.cloud.hosts\nansible_connection: other.cloud.remote\n",
    )
    _write(
        root / MOLECULE / "inventory/config.yaml",
        "plugin: hosts\nsecret: !vault encrypted\n",
    )
    _write(
        root / MOLECULE / "connection/molecule.yml",
        "provisioner:\n  inventory:\n    group_vars:\n      all:\n        ansible_connection: remote\n        other: !unsafe literal\n",
    )
    _write(root / MOLECULE / "both/config.yml", "plugin: acme.cloud.hosts\n")
    _write(
        root / MOLECULE / "both/converge.yml",
        """- hosts: all
  connection: remote
  roles:
    - setup
  tasks:
    - acme.cloud.provision:
        name: "{{ lookup('acme.cloud.fetch') | acme.cloud.convert }}"
""",
    )
    _write(
        root / TARGETS / "one/templates/config.j2",
        "plugin: acme.cloud.hosts\n{% if ready %}\noption: {{ option }}\n{% endif %}\n",
    )
    _write(root / TARGETS / "two/hosts.ini", "[all:vars]\nansible_connection=remote\n")
    paths.append(f"{TARGETS}/one/templates/config.j2")
    report = compute_impact(collection_root=root, changed_files=paths, workers=1)
    assert report.integration_targets == [f"{TARGETS}/one", f"{TARGETS}/two"]
    assert report.molecule_scenarios == [
        f"{MOLECULE}/{name}" for name in ("both", "connection", "inventory")
    ]
    assert report.reasons[f"{MOLECULE}/both"] == sorted(
        [f"plugin:acme.cloud.{Path(path).stem} via {path}" for path in paths[:5]]
        + ["role:acme.cloud.setup via roles/setup/tasks/main.yml"]
    )
    assert report.reasons[f"{TARGETS}/one"] == [
        f"changed:{paths[-1]}",
        f"plugin:acme.cloud.hosts via {inventory}",
    ]
    assert report.reasons[f"{MOLECULE}/inventory"] == [
        f"plugin:acme.cloud.hosts via {inventory}"
    ]
    assert report.reasons[f"{MOLECULE}/connection"] == [
        f"plugin:acme.cloud.remote via {connection}"
    ]
    monkeypatch.setattr("sys.stdin", io.StringIO("\n".join(reversed(paths))))
    assert (
        main(
            [
                "--impact",
                str(root),
                "--from-stdin",
                "--workers",
                "2",
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {
        **report.to_dict(),
        "changed_files": paths[::-1],
    }
