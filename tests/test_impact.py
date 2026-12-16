import json
import subprocess
from pathlib import Path

import pytest
import yaml

from content_plugin_finder.cli import main
from content_plugin_finder.collection.graph import build_collection_graph
from content_plugin_finder.impact.content_index import (
    build_content_index,
    roots_using_roles,
)
from content_plugin_finder.impact.engine import (
    compute_impact,
    format_impact_json,
    format_impact_text,
)
from content_plugin_finder.impact.git import read_changed_files_from_lines
from content_plugin_finder.models import PluginKind


def _mini_collection(tmp_path: Path) -> Path:
    (tmp_path / "galaxy.yml").write_text(
        "namespace: acme\nname: widgets\n",
        encoding="utf-8",
    )
    modules = tmp_path / "plugins" / "modules"
    action = tmp_path / "plugins" / "action"
    utils = tmp_path / "plugins" / "module_utils"
    for d in (modules, action, utils):
        d.mkdir(parents=True)

    (utils / "core.py").write_text("X = 1\n", encoding="utf-8")
    (action / "base.py").write_text(
        "from ansible_collections.acme.widgets.plugins.module_utils.core import X\n"
        "class Base:\n"
        "    pass\n",
        encoding="utf-8",
    )
    (action / "thing.py").write_text(
        "from ansible_collections.acme.widgets.plugins.action.base import Base\n"
        "class ActionModule(Base):\n"
        '    MODULE_NAME = "thing"\n',
        encoding="utf-8",
    )
    (modules / "thing.py").write_text(
        'DOCUMENTATION = """\nmodule: thing\n"""\n',
        encoding="utf-8",
    )

    # molecule scenario using the module
    mol = tmp_path / "extensions" / "molecule" / "thing_mock"
    mol.mkdir(parents=True)
    (mol / "molecule.yml").write_text("driver:\n  name: default\n", encoding="utf-8")
    role = tmp_path / "roles" / "agent" / "tasks"
    role.mkdir(parents=True)
    (role / "main.yml").write_text(
        "- ansible.builtin.debug:\n    msg: agent\n",
        encoding="utf-8",
    )
    (mol / "converge.yml").write_text(
        "- hosts: localhost\n"
        "  roles:\n"
        "    - role: acme.widgets.agent\n"
        "  tasks:\n"
        "    - acme.widgets.thing:\n"
        "        name: x\n",
        encoding="utf-8",
    )

    # integration target using the module
    target = tmp_path / "tests" / "integration" / "targets" / "thing_test"
    target.mkdir(parents=True)
    (target / "aliases").write_text("thing\n", encoding="utf-8")
    (target / "tasks").mkdir()
    (target / "tasks" / "main.yml").write_text(
        "- acme.widgets.thing:\n    name: y\n"
        "- ansible.builtin.import_tasks: role.yml\n",
        encoding="utf-8",
    )
    (target / "tasks" / "role.yml").write_text(
        "- ansible.builtin.include_role:\n    name: agent\n",
        encoding="utf-8",
    )

    # unrelated scenario
    other = tmp_path / "extensions" / "molecule" / "other"
    other.mkdir(parents=True)
    (other / "molecule.yml").write_text("driver:\n  name: default\n", encoding="utf-8")
    (other / "converge.yml").write_text(
        "- hosts: localhost\n"
        "  roles:\n"
        "    - external.vendor.agent\n"
        "  tasks:\n"
        "    - ansible.builtin.debug:\n"
        "        msg: hi\n",
        encoding="utf-8",
    )
    return tmp_path


def test_read_changed_files_from_lines():
    assert read_changed_files_from_lines(
        ["plugins/action/thing.py\n", "# comment\n", "\n", "  foo.yml  \n"]
    ) == ["plugins/action/thing.py", "foo.yml"]


def test_content_index_maps_roles_to_molecule_and_integration_roots(tmp_path: Path):
    root = _mini_collection(tmp_path)
    graph = build_collection_graph(root)
    index = build_content_index(root, collection=graph.collection, depth=4)

    assert index.role_to_roots["acme.widgets.agent"] == [
        "extensions/molecule/thing_mock",
        "tests/integration/targets/thing_test",
    ]
    assert index.role_to_roots["external.vendor.agent"] == [
        "extensions/molecule/other",
    ]
    assert roots_using_roles(index, {"acme.widgets.agent"}) == {
        "extensions/molecule/thing_mock": ["acme.widgets.agent"],
        "tests/integration/targets/thing_test": ["acme.widgets.agent"],
    }


def test_content_index_always_scans_roles_and_keeps_them_out_of_plugin_map(
    tmp_path: Path,
):
    root = _mini_collection(tmp_path)
    graph = build_collection_graph(root)
    index = build_content_index(
        root,
        collection=graph.collection,
        depth=4,
        kinds=[PluginKind.FILTER],
    )

    assert index.role_to_roots["acme.widgets.agent"] == [
        "extensions/molecule/thing_mock",
        "tests/integration/targets/thing_test",
    ]
    assert not any("agent" in name for name in index.plugin_to_roots)


def test_impact_plugin_change_selects_scenarios(tmp_path: Path):
    root = _mini_collection(tmp_path)
    graph = build_collection_graph(root)
    index = build_content_index(root, collection=graph.collection, depth=4)

    report = compute_impact(
        collection_root=root,
        changed_files=["plugins/module_utils/core.py"],
        parent=root,
        graph=graph,
        content_index=index,
    )
    assert "acme.widgets.thing" in report.affected_plugins
    assert "extensions/molecule/thing_mock" in report.molecule_scenarios
    assert "tests/integration/targets/thing_test" in report.integration_targets
    assert "extensions/molecule/other" not in report.molecule_scenarios


def test_impact_direct_scenario_edit(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=["extensions/molecule/thing_mock/converge.yml"],
        parent=root,
    )
    assert report.molecule_scenarios == ["extensions/molecule/thing_mock"]
    assert report.integration_targets == []


def test_impact_direct_integration_edit(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=["tests/integration/targets/thing_test/tasks/main.yml"],
        parent=root,
    )
    assert report.integration_targets == ["tests/integration/targets/thing_test"]
    assert report.molecule_scenarios == []


def test_impact_path_prefix_when_depth_too_low(tmp_path: Path):
    """Scenario/target edits still map via path layout when discovery finds nothing."""
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=[
            "extensions/molecule/thing_mock/converge.yml",
            "tests/integration/targets/thing_test/tasks/main.yml",
        ],
        parent=root,
        depth=0,
    )
    assert report.molecule_scenarios == ["extensions/molecule/thing_mock"]
    assert report.integration_targets == ["tests/integration/targets/thing_test"]


def test_impact_shared_molecule_selects_all_scenarios(tmp_path: Path):
    root = _mini_collection(tmp_path)
    changed = [
        "extensions/molecule/requirements.yml",
        "extensions/molecule/inventory/hosts.yml",
        "extensions/molecule/resources/create.yml",
        "extensions/molecule/resources/playbooks/create.yml",
        "extensions/molecule/custom/shared.yml",
    ]
    for path in changed:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).touch()
    changed.append("extensions/molecule/deleted/molecule.yml")
    report = compute_impact(
        collection_root=root,
        changed_files=changed,
        parent=root,
    )
    assert set(report.molecule_scenarios) == {
        "extensions/molecule/thing_mock",
        "extensions/molecule/other",
    }
    assert report.integration_targets == []
    for root_rel in report.molecule_scenarios:
        assert set(report.reasons[root_rel]) == {
            f"changed:{path} (shared molecule)" for path in changed
        }


def test_impact_scenario_local_still_only_that_scenario(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=["extensions/molecule/other/converge.yml"],
        parent=root,
    )
    assert report.molecule_scenarios == ["extensions/molecule/other"]
    assert "extensions/molecule/thing_mock" not in report.molecule_scenarios


def test_format_impact_text_names_only(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=["plugins/action/thing.py"],
        parent=root,
    )
    text = format_impact_text(report, emit="molecule", names_only=True)
    assert text.strip() == "thing_mock"


def test_cli_impact_from_stdin(tmp_path: Path, monkeypatch, capsys):
    root = _mini_collection(tmp_path)
    monkeypatch.setattr(
        "sys.stdin",
        type("S", (), {"readlines": lambda self: ["plugins/action/base.py\n"]})(),
    )
    assert (
        main(
            [
                "--impact",
                str(root),
                "--parent",
                str(root),
                "--from-stdin",
                "--emit",
                "all",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "molecule\textensions/molecule/thing_mock" in out
    assert "integration\ttests/integration/targets/thing_test" in out


def _commit_file_change(root: Path, source: str, destination: str | None) -> None:
    (root / source).parent.mkdir(parents=True, exist_ok=True)
    (root / source).write_text("original content\n", encoding="utf-8")
    git = [
        "git",
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.org",
        "-c",
        "commit.gpgsign=false",
    ]
    for args in (
        ["init", "-q"],
        ["config", "diff.renames", "true"],
        ["config", "core.quotePath", "true"],
        ["add", "."],
        ["commit", "-qm", "Before change"],
    ):
        subprocess.run([*git, *args], cwd=root, check=True, capture_output=True)
    if destination is None:
        (root / source).write_text("modified content\n", encoding="utf-8")
    else:
        (root / destination).parent.mkdir(parents=True, exist_ok=True)
        (root / source).rename(root / destination)
    subprocess.run([*git, "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        [*git, "commit", "-qm", "Change file"],
        cwd=root,
        check=True,
        capture_output=True,
    )


@pytest.mark.parametrize("diff_args", [[], ["--two-dot"]], ids=["three-dot", "two-dot"])
@pytest.mark.parametrize(
    "filename,destination",
    [
        ("service.j2", "docs/service.j2"),
        ("café.j2", "docs/service.j2"),
        ("café.j2", None),
    ],
)
def test_cli_impact_role_file_change(
    tmp_path: Path, capsys, diff_args: list[str], filename, destination
):
    root = _mini_collection(tmp_path)
    source = f"roles/agent/templates/{filename}"
    _commit_file_change(root, source, destination)

    assert (
        main(
            [
                "--impact",
                str(root),
                "--base",
                "HEAD^",
                "--format",
                "json",
                "--workers",
                "1",
                *diff_args,
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    molecule = "extensions/molecule/thing_mock"
    integration = "tests/integration/targets/thing_test"
    reason = f"role:acme.widgets.agent via {source}"
    assert report["changed_files"] == [destination or source]
    assert report["affected_roles"] == ["acme.widgets.agent"]
    assert report["molecule_scenarios"] == [molecule]
    assert report["integration_targets"] == [integration]
    assert report["reasons"] == {molecule: [reason], integration: [reason]}


def test_cli_impact_scenario_file_move(tmp_path: Path, capsys):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    destination = f"{molecule}/data.txt"
    _commit_file_change(root, "extensions/molecule/other/data.txt", destination)

    assert (
        main(
            [
                "--impact",
                str(root),
                "--base",
                "HEAD^",
                "--format",
                "json",
                "--workers",
                "1",
            ]
        )
        == 0
    )
    report = json.loads(capsys.readouterr().out)
    assert report["changed_files"] == [destination]
    assert report["affected_roles"] == []
    assert report["molecule_scenarios"] == [molecule]
    assert report["integration_targets"] == []
    assert report["reasons"] == {molecule: [f"changed:{destination}"]}


@pytest.mark.parametrize(
    "changed",
    [
        "roles/agent/defaults/main.yml",
        "roles/agent/handlers/main.yml",
        "roles/agent/meta/main.yml",
        "roles/agent/tasks/main.yml",
        "roles/agent/tasks/agent_present.yml",
        "roles/agent/templates/service.j2",
        "roles/agent/vars/main.yml",
        "roles/agent/files/archive.tar.gz",
    ],
)
def test_role_file_selects_molecule_and_integration_roots(
    tmp_path: Path,
    changed: str,
):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=[changed],
        parent=root,
    )

    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.affected_plugins == []
    assert report.molecule_scenarios == ["extensions/molecule/thing_mock"]
    assert report.integration_targets == ["tests/integration/targets/thing_test"]
    expected_reason = f"role:acme.widgets.agent via {changed}"
    assert report.reasons == {
        "extensions/molecule/thing_mock": [expected_reason],
        "tests/integration/targets/thing_test": [expected_reason],
    }


def test_role_change_selects_all_rfe_molecule_scenarios(tmp_path: Path):
    (tmp_path / "galaxy.yml").write_text(
        "namespace: community\nname: beszel\n",
        encoding="utf-8",
    )
    for name in ("agent_airgap", "agent_default", "agent_token"):
        scenario = tmp_path / "extensions" / "molecule" / name
        scenario.mkdir(parents=True)
        (scenario / "molecule.yml").write_text(
            "driver:\n  name: default\n",
            encoding="utf-8",
        )
        (scenario / "converge.yml").write_text(
            "- hosts: localhost\n  roles:\n    - role: community.beszel.agent\n",
            encoding="utf-8",
        )

    report = compute_impact(
        collection_root=tmp_path,
        changed_files=["roles/agent/tasks/agent_present.yml"],
        parent=tmp_path / "extensions",
    )

    assert report.affected_roles == ["community.beszel.agent"]
    assert report.molecule_scenarios == [
        "molecule/agent_airgap",
        "molecule/agent_default",
        "molecule/agent_token",
    ]


def test_affected_roles_are_sorted(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=[
            "roles/zebra/tasks/main.yml",
            "roles/alpha/tasks/main.yml",
        ],
        parent=root,
    )

    assert report.affected_roles == [
        "acme.widgets.alpha",
        "acme.widgets.zebra",
    ]


def test_reason_lists_are_deterministic_for_reversed_changed_files(tmp_path: Path):
    root = _mini_collection(tmp_path)
    changed_files = [
        "roles/agent/vars/main.yml",
        "roles/agent/tasks/main.yml",
    ]

    forward = compute_impact(
        collection_root=root,
        changed_files=changed_files,
        parent=root,
    )
    reverse = compute_impact(
        collection_root=root,
        changed_files=list(reversed(changed_files)),
        parent=root,
    )

    expected_reasons = [
        "role:acme.widgets.agent via roles/agent/tasks/main.yml",
        "role:acme.widgets.agent via roles/agent/vars/main.yml",
    ]
    assert forward.reasons == reverse.reasons
    assert forward.reasons == {
        "extensions/molecule/thing_mock": expected_reasons,
        "tests/integration/targets/thing_test": expected_reasons,
    }


def test_impact_json_always_contains_affected_roles(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=["plugins/module_utils/core.py"],
        parent=root,
    )

    payload = json.loads(format_impact_json(report))
    assert (
        list(payload).index("affected_roles")
        == list(payload).index("affected_plugins") + 1
    )
    assert payload["affected_roles"] == []


def test_unreferenced_local_role_has_no_affected_roots(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=["roles/unrelated/tasks/main.yml"],
        parent=root,
    )

    assert report.affected_roles == ["acme.widgets.unrelated"]
    assert report.molecule_scenarios == []
    assert report.integration_targets == []
    assert report.reasons == {}


@pytest.mark.parametrize(
    "changed",
    [
        "roles/agent",
        "roles//tasks/main.yml",
        "other/roles/agent/tasks/main.yml",
    ],
)
def test_malformed_role_path_does_not_affect_roles(
    tmp_path: Path,
    changed: str,
):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=[changed],
        parent=root,
    )

    assert report.affected_roles == []
    assert report.molecule_scenarios == []
    assert report.integration_targets == []
    assert report.reasons == {}


def test_mixed_plugin_and_role_changes_are_deduplicated(tmp_path: Path):
    root = _mini_collection(tmp_path)
    report = compute_impact(
        collection_root=root,
        changed_files=[
            "plugins/module_utils/core.py",
            "roles/agent/tasks/main.yml",
        ],
        parent=root,
    )

    assert report.affected_plugins == ["acme.widgets.thing"]
    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.molecule_scenarios == ["extensions/molecule/thing_mock"]
    assert report.integration_targets == ["tests/integration/targets/thing_test"]
    for reasons in report.reasons.values():
        assert len(reasons) == 2
        assert len(reasons) == len(set(reasons))


@pytest.mark.parametrize(
    "action",
    [
        "include_role",
        "import_role",
        "ansible.builtin.include_role",
        "ansible.builtin.import_role",
    ],
)
def test_role_key_value_arguments_select_molecule_and_integration(
    tmp_path: Path, action
):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    integration = "tests/integration/targets/thing_test"
    (root / molecule / "converge.yml").write_text(
        f'- hosts: localhost\n  tasks:\n    - {action}: name="acme.widgets.agent" tasks_from=main\n',
        encoding="utf-8",
    )
    (root / integration / "tasks" / "role.yml").write_text(
        f"- {action}: tasks_from=main name=agent\n", encoding="utf-8"
    )
    changed = "roles/agent/tasks/main.yml"

    report = compute_impact(collection_root=root, changed_files=[changed], workers=1)

    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.affected_plugins == []
    assert report.molecule_scenarios == [molecule]
    assert report.integration_targets == [integration]
    assert report.reasons == {
        molecule: [f"role:acme.widgets.agent via {changed}"],
        integration: [f"role:acme.widgets.agent via {changed}"],
    }


@pytest.mark.parametrize(
    "tagged_value",
    [
        "!unsafe literal",
        "!unsafe [one, two]",
        "!unsafe {one: two}",
        "!vault encrypted-placeholder",
    ],
)
def test_role_impact_preserves_references_with_ansible_tags(
    tmp_path: Path, tagged_value: str
):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    (root / molecule / "converge.yml").write_text(
        "- import_playbook: ../../shared.yml\n", encoding="utf-8"
    )
    (root / "extensions/shared.yml").write_text(
        f"- hosts: localhost\n  vars:\n    unrelated: {tagged_value}\n"
        "  roles:\n    - acme.widgets.agent\n",
        encoding="utf-8",
    )
    report = compute_impact(
        collection_root=root, changed_files=["roles/agent/tasks/main.yml"], workers=1
    )
    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.molecule_scenarios == [molecule]
    assert report.reasons[molecule] == [
        "role:acme.widgets.agent via roles/agent/tasks/main.yml"
    ]


@pytest.mark.parametrize(
    "dependency",
    [
        "agent",
        "acme.widgets.agent",
        "role: agent",
        "role: acme.widgets.agent",
        "name: agent",
        "name: acme.widgets.agent",
    ],
)
def test_role_impact_selects_integration_metadata_dependency(
    tmp_path: Path, dependency: str
):
    root = _mini_collection(tmp_path)
    integration = "tests/integration/targets/thing_test"
    (root / integration / "tasks/role.yml").write_text("[]\n", encoding="utf-8")
    metadata = root / integration / "meta/main.yml"
    metadata.parent.mkdir()
    metadata.write_text(f"dependencies:\n  - {dependency}\n", encoding="utf-8")
    report = compute_impact(
        collection_root=root, changed_files=["roles/agent/tasks/main.yml"], workers=1
    )
    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.integration_targets == [integration]
    assert report.reasons[integration] == [
        "role:acme.widgets.agent via roles/agent/tasks/main.yml"
    ]


@pytest.mark.parametrize(
    "task",
    [
        {"ansible.builtin.include_role": None, "args": {"name": "acme.widgets.agent"}},
        {"action": "ansible.builtin.include_role name=acme.widgets.agent"},
    ],
)
def test_role_task_forms_select_both_target_types(tmp_path: Path, task):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    integration = "tests/integration/targets/thing_test"
    (root / molecule / "converge.yml").write_text(
        yaml.safe_dump([{"hosts": "localhost", "tasks": [task]}]), encoding="utf-8"
    )
    (root / integration / "tasks/role.yml").write_text(
        yaml.safe_dump([task]), encoding="utf-8"
    )
    report = compute_impact(
        collection_root=root, changed_files=["roles/agent/tasks/main.yml"], workers=1
    )
    assert report.molecule_scenarios == [molecule]
    assert report.integration_targets == [integration]
    assert report.reasons == {
        target: ["role:acme.widgets.agent via roles/agent/tasks/main.yml"]
        for target in (molecule, integration)
    }


def test_inline_file_import_selects_both_target_types(tmp_path: Path):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    integration = "tests/integration/targets/thing_test"
    shared = root / "shared/roles.yml"
    shared.parent.mkdir()
    shared.write_text(
        "- ansible.builtin.include_role:\n    name: acme.widgets.agent\n",
        encoding="utf-8",
    )
    (root / molecule / "converge.yml").write_text(
        "- hosts: localhost\n  tasks:\n"
        "    - ansible.builtin.import_tasks: file=../../../shared/roles.yml\n",
        encoding="utf-8",
    )
    (root / integration / "tasks/role.yml").write_text(
        "- ansible.builtin.import_tasks: file=../../../../../shared/roles.yml\n",
        encoding="utf-8",
    )
    report = compute_impact(
        collection_root=root, changed_files=["roles/agent/tasks/main.yml"], workers=1
    )
    assert report.molecule_scenarios == [molecule]
    assert report.integration_targets == [integration]
    assert report.reasons == {
        target: ["role:acme.widgets.agent via roles/agent/tasks/main.yml"]
        for target in (molecule, integration)
    }


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("narrow_parent", [False, True])
@pytest.mark.parametrize(
    "dependency", ["agent", "role: acme.widgets.agent", "name: acme.widgets.agent"]
)
def test_transitive_roles_select_referencing_roots(
    tmp_path: Path, workers: int, narrow_parent: bool, dependency: str
):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    integration = "tests/integration/targets/thing_test"
    (root / molecule / "converge.yml").write_text(
        "- hosts: localhost\n  roles:\n    - acme.widgets.wrapper\n", encoding="utf-8"
    )
    (root / integration / "tasks/role.yml").write_text(
        "- include_role:\n    name: wrapper\n", encoding="utf-8"
    )
    metadata = root / "roles/wrapper/meta/main.yml"
    metadata.parent.mkdir(parents=True)
    metadata.write_text(f"dependencies:\n  - {dependency}\n", encoding="utf-8")
    parent = root / "extensions" if narrow_parent else root
    report = compute_impact(
        collection_root=root,
        parent=parent,
        changed_files=["roles/agent/tasks/main.yml"],
        workers=workers,
    )
    selected_molecule = "molecule/thing_mock" if narrow_parent else molecule
    assert report.molecule_scenarios == [selected_molecule]
    assert report.integration_targets == ([] if narrow_parent else [integration])
    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.reasons == {
        target: ["role:acme.widgets.agent via roles/agent/tasks/main.yml"]
        for target in report.molecule_scenarios + report.integration_targets
    }


@pytest.mark.parametrize("workers", [1, 2])
def test_role_dependency_closure_handles_cycles_and_external_roles(tmp_path, workers):
    root = _mini_collection(tmp_path)
    files = {
        "roles/agent/meta/main.yml": "dependencies:\n  - acme.widgets.middle\n  - external.vendor.shadow\n",
        "roles/middle/tasks/main.yml": "- include_role:\n    name: leaf\n",
        "roles/leaf/meta/main.yml": "dependencies:\n  - agent\n  - missing\n",
        # An external FQCN must never resolve to a local role with the same name.
        "roles/shadow/meta/main.yml": "dependencies:\n  - unrelated\n",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    index = build_content_index(
        root, collection="acme.widgets", kinds=[PluginKind.ROLE], workers=workers
    )
    expected = [
        "extensions/molecule/thing_mock",
        "tests/integration/targets/thing_test",
    ]
    for role in ("agent", "middle", "leaf", "missing"):
        assert index.role_to_roots[f"acme.widgets.{role}"] == expected
    assert "acme.widgets.shadow" not in index.role_to_roots
    assert "acme.widgets.unrelated" not in index.role_to_roots
    report = compute_impact(
        collection_root=root,
        content_index=index,
        changed_files=["roles/leaf/tasks/deleted.yml"],
        workers=workers,
    )
    assert report.molecule_scenarios == expected[:1]
    assert report.integration_targets == expected[1:]


def test_role_dependencies_do_not_follow_symlinks_outside_collection(tmp_path):
    root = tmp_path / "collection"
    root.mkdir()
    _mini_collection(root)
    outside = tmp_path / "outside"
    (outside / "meta").mkdir(parents=True)
    (outside / "meta/main.yml").write_text(
        "dependencies:\n  - unrelated\n", encoding="utf-8"
    )
    (root / "roles/escape").symlink_to(outside, target_is_directory=True)
    metadata = root / "roles/agent/meta/main.yml"
    metadata.parent.mkdir()
    metadata.write_text("dependencies:\n  - escape\n", encoding="utf-8")
    index = build_content_index(root, collection="acme.widgets", workers=1)
    assert "acme.widgets.escape" in index.role_to_roots
    assert "acme.widgets.unrelated" not in index.role_to_roots


@pytest.mark.parametrize("name", ["agent", "acme.widgets.agent"])
def test_play_role_name_alias_selects_scenario(tmp_path: Path, name: str):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    (root / molecule / "converge.yml").write_text(
        yaml.safe_dump([{"hosts": "localhost", "roles": [{"name": name}]}]),
        encoding="utf-8",
    )
    report = compute_impact(
        collection_root=root, changed_files=["roles/agent/tasks/main.yml"], workers=1
    )
    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.molecule_scenarios == [molecule]
    assert report.reasons[molecule] == [
        "role:acme.widgets.agent via roles/agent/tasks/main.yml"
    ]


@pytest.mark.parametrize("workers", [1, 2])
def test_nested_shared_playbook_import_selects_scenario(tmp_path, workers):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    files = {
        f"{molecule}/converge.yml": "- import_playbook: ../../../shared/play.yml\n",
        "shared/play.yml": "- hosts: localhost\n  tasks:\n    - import_tasks: sub/child.yml\n",
        "shared/sub/child.yml": "- import_tasks: common.yml\n",
        "shared/common.yml": "- import_role:\n    name: acme.widgets.agent\n",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    report = compute_impact(
        collection_root=root,
        changed_files=["roles/agent/tasks/main.yml"],
        workers=workers,
    )

    assert report.molecule_scenarios == [molecule]
    assert report.reasons[molecule] == [
        "role:acme.widgets.agent via roles/agent/tasks/main.yml"
    ]


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("entry_point", ["main", "main.yml"])
def test_extensionless_role_tasks_select_referencing_roots(
    tmp_path, workers, entry_point
):
    root = _mini_collection(tmp_path)
    molecule = "extensions/molecule/thing_mock"
    integration = "tests/integration/targets/thing_test"
    (root / molecule / "converge.yml").write_text(
        "- hosts: localhost\n  roles:\n    - acme.widgets.wrapper\n", encoding="utf-8"
    )
    (root / integration / "tasks/role.yml").write_text(
        "- include_role:\n    name: wrapper\n", encoding="utf-8"
    )
    tasks = root / "roles/wrapper/tasks"
    tasks.mkdir(parents=True)
    (tasks / entry_point).write_text("- import_tasks: dependency\n", encoding="utf-8")
    (tasks / "dependency").write_text(
        "- import_role:\n    name: acme.widgets.agent\n", encoding="utf-8"
    )

    report = compute_impact(
        collection_root=root,
        changed_files=["roles/agent/tasks/main.yml"],
        workers=workers,
    )

    assert report.molecule_scenarios == [molecule]
    assert report.integration_targets == [integration]
    assert report.reasons == {
        target: ["role:acme.widgets.agent via roles/agent/tasks/main.yml"]
        for target in (molecule, integration)
    }


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("narrow_parent", [False, True])
@pytest.mark.parametrize(
    "form", ["vars_files", "include_vars", "builtin_file", "dir", "builtin_dir"]
)
@pytest.mark.parametrize(
    "changed",
    [
        "roles/agent/defaults/main.yml",
        "roles/agent/templates/unit.j2",
        "roles/agent/defaults/deleted.yml",
    ],
)
def test_variable_import_selects_consumer_for_whole_role(
    tmp_path, workers, narrow_parent, form, changed
):
    root = _mini_collection(tmp_path)
    relative = "../../../roles/agent/defaults/main.yml"
    play = {"hosts": "localhost"}
    if form == "vars_files":
        play["vars_files"] = [relative]
    else:
        action = (
            "ansible.builtin.include_vars"
            if form.startswith("builtin")
            else "include_vars"
        )
        value = (
            {"dir": "../../../roles/agent/defaults"}
            if "dir" in form
            else {"file": relative}
        )
        play["tasks"] = [{action: value}]
    scenario = root / "extensions/molecule/thing_mock/converge.yml"
    scenario.write_text(yaml.safe_dump([play]))
    defaults = root / "roles/agent/defaults/main.yml"
    defaults.parent.mkdir()
    defaults.write_text("enabled: true\n")
    parent = root / "extensions" if narrow_parent else root
    index = build_content_index(
        parent,
        collection="acme.widgets",
        collection_root=root,
        kinds=[PluginKind.ROLE],
        workers=workers,
    )
    selected = (
        "molecule/thing_mock" if narrow_parent else "extensions/molecule/thing_mock"
    )
    assert selected in index.role_to_roots["acme.widgets.agent"]
    report = compute_impact(
        collection_root=root,
        parent=parent,
        content_index=index,
        changed_files=[changed],
        workers=workers,
    )
    assert report.affected_roles == ["acme.widgets.agent"]
    assert report.molecule_scenarios == [selected]
    unrelated = compute_impact(
        collection_root=root,
        parent=parent,
        content_index=index,
        changed_files=["roles/unrelated/tasks/main.yml"],
        workers=workers,
    )
    assert unrelated.molecule_scenarios == []


@pytest.mark.parametrize("kind", ["file", "dir"])
@pytest.mark.parametrize("workers", [1, 2])
def test_variable_imports_propagate_transitively_with_cycles(tmp_path, kind, workers):
    root = _mini_collection(tmp_path)
    (root / "extensions/molecule/thing_mock/converge.yml").write_text(
        "- hosts: localhost\n  roles: [wrapper]\n"
    )
    files = {
        "roles/wrapper/tasks/main.yml": yaml.safe_dump(
            [
                {
                    "include_vars": {
                        kind: "../../agent/defaults"
                        + ("/main.yml" if kind == "file" else "")
                    }
                }
            ]
        ),
        "roles/wrapper/vars/local.yml": "value: true\n",
        "roles/agent/defaults/main.yml": "hosts: localhost\nroles: [bogus]\n",
        "roles/agent/tasks/main.yml": "- include_vars:\n    file: ../../wrapper/vars/local.yml\n",
    }
    for relative, content in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    index = build_content_index(
        root, collection="acme.widgets", kinds=[PluginKind.ROLE], workers=workers
    )
    assert "extensions/molecule/thing_mock" in index.role_to_roots["acme.widgets.agent"]
    assert "acme.widgets.bogus" not in index.role_to_roots
    report = compute_impact(
        collection_root=root,
        content_index=index,
        changed_files=["roles/agent/templates/unit.j2"],
        workers=workers,
    )
    assert report.molecule_scenarios == ["extensions/molecule/thing_mock"]


@pytest.mark.parametrize(
    "case", ["filtered_dir", "search_fallback", "freeform", "payload"]
)
@pytest.mark.parametrize("workers", [1, 2])
def test_reviewed_variable_import_cases_select_whole_role(tmp_path, case, workers):
    root = _mini_collection(tmp_path)
    scenario = root / "extensions/molecule/thing_mock"
    relative = "../../../roles/agent/defaults/main.yml"
    play = {"hosts": "localhost"}
    files = {"roles/agent/defaults/main.yml": "enabled: true\n"}
    if case == "filtered_dir":
        play.update(
            roles=["agent"],
            tasks=[
                {
                    "include_vars": {
                        "dir": ".",
                        "files_matching": "^settings[.]yml$",
                    }
                }
            ],
        )
        files["extensions/molecule/thing_mock/settings.yml"] = "enabled: true\n"
    elif case == "search_fallback":
        play["roles"] = ["wrapper"]
        files["roles/wrapper/tasks/main.yml"] = (
            "- include_vars: ../../../roles/agent/defaults/main.yml\n"
        )
    elif case == "freeform":
        play["tasks"] = [{"include_vars": f"{relative} name=loaded"}]
    else:
        play.update(roles=["agent"], vars_files=["a_data.yml"])
        files.update(
            {
                "extensions/molecule/thing_mock/a_data.yml": "some_variable:\n  - import_tasks: ../../../shared/fake_tasks.yml\n",
                "shared/fake_tasks.yml": "- include_vars: ../extensions/molecule/thing_mock/converge.yml\n",
            }
        )
    (scenario / "converge.yml").write_text(yaml.safe_dump([play]))
    for relative_path, content in files.items():
        path = root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    index = build_content_index(
        root, collection="acme.widgets", kinds=[PluginKind.ROLE], workers=workers
    )
    for changed in ("roles/agent/defaults/main.yml", "roles/agent/templates/unit.j2"):
        report = compute_impact(
            collection_root=root,
            content_index=index,
            changed_files=[changed],
            workers=workers,
        )
        assert report.affected_roles == ["acme.widgets.agent"]
        assert report.molecule_scenarios == ["extensions/molecule/thing_mock"]
    unrelated = compute_impact(
        collection_root=root,
        content_index=index,
        changed_files=["roles/unrelated/tasks/main.yml"],
        workers=workers,
    )
    assert unrelated.molecule_scenarios == []


def test_script_target_with_tasks_resolves_variable_directory_from_playbook(
    tmp_path: Path,
):
    (tmp_path / "galaxy.yml").write_text("namespace: acme\nname: widgets\n")
    defaults = tmp_path / "roles/agent/defaults"
    defaults.mkdir(parents=True)
    (defaults / "main.yml").write_text("enabled: true\n")
    target = tmp_path / "tests/integration/targets/demo"
    (target / "tasks").mkdir(parents=True)
    (target / "runme.sh").write_text("#!/bin/sh\nansible-playbook test.yml\n")
    (target / "runme.sh").chmod(0o755)
    (target / "test.yml").write_text(
        "- hosts: localhost\n"
        "  tasks:\n"
        "    - include_vars:\n"
        "        dir: ../../../../roles/agent/defaults\n"
        "    - import_tasks: tasks/check.yml\n"
    )
    (target / "tasks/check.yml").write_text("- assert: {that: enabled}\n")

    report = compute_impact(
        collection_root=tmp_path,
        changed_files=["roles/agent/templates/unit.j2"],
        workers=1,
    )
    assert report.integration_targets == ["tests/integration/targets/demo"]
    assert report.reasons["tests/integration/targets/demo"] == [
        "role:acme.widgets.agent via roles/agent/templates/unit.j2"
    ]


def test_nested_integration_role_variable_directory(tmp_path: Path):
    root = _mini_collection(tmp_path)
    target = "tests/integration/targets/thing_test"
    (root / target / "vars").mkdir()
    tasks = root / target / "tasks"
    (tasks / "role.yml").write_text("- import_tasks: nested/check.yml\n")
    (tasks / "nested").mkdir()
    (tasks / "nested/check.yml").write_text(
        "- include_vars:\n    dir: ../../../../../roles/agent/defaults\n"
    )
    defaults = root / "roles/agent/defaults"
    defaults.mkdir()
    (defaults / "main.yml").write_text("enabled: true\n")

    report = compute_impact(
        collection_root=root, changed_files=["roles/agent/templates/unit.j2"], workers=1
    )
    assert report.integration_targets == [target]


@pytest.mark.parametrize("directory", ["files", "templates"])
def test_role_payload_requires_explicit_import(tmp_path: Path, directory: str):
    root = _mini_collection(tmp_path)
    role = root / "roles/agent"
    (role / directory).mkdir()
    (role / directory / "example.yml").write_text("- include_role: {name: example}\n")

    def consumers():
        return compute_impact(
            collection_root=root,
            changed_files=["roles/example/tasks/main.yml"],
            workers=1,
        ).molecule_scenarios

    assert consumers() == []
    (role / "tasks/main.yml").write_text(
        f"- import_tasks: ../{directory}/example.yml\n"
    )
    assert consumers() == ["extensions/molecule/thing_mock"]


@pytest.mark.parametrize(
    "directory", ["roles/agent/tasks", "extensions/molecule/thing_mock"]
)
def test_invalid_timestamp_preserves_valid_role_dependencies(
    tmp_path: Path, directory: str
):
    root = _mini_collection(tmp_path)
    (root / directory / "bad.yml").write_text("date: 2026-02-30\n")
    (root / "roles/agent/tasks/main.yml").write_text("- import_role: {name: leaf}\n")
    report = compute_impact(
        collection_root=root, changed_files=["roles/leaf/tasks/main.yml"], workers=1
    )
    assert report.molecule_scenarios == ["extensions/molecule/thing_mock"]
