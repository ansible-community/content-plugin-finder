import json
from pathlib import Path

import pytest
import yaml

from content_plugin_finder.cli import main
from content_plugin_finder.crawl import context
from content_plugin_finder.crawl.orchestrator import Orchestrator
from content_plugin_finder.models import PluginKind

KINDS = [PluginKind.INVENTORY, PluginKind.CONNECTION]


@pytest.mark.parametrize(
    "value", ["!vault encrypted", "!unsafe literal", "!unsafe [a, b]", "!unsafe {a: b}"]
)
def test_tags_and_multiple_documents(tmp_path, value):
    source = tmp_path / "hosts.yml"
    source.write_text(
        f"password: {value}\nplugin: !unsafe acme.cloud.hosts\n"
        f"---\nall:\n  vars:\n    secret: {value}\n    ansible_connection: !unsafe session\n"
        "---\nplugin: !vault encrypted\nansible_connection: !vault encrypted\n"
        "---\nplugin: !unsafe '{{ dynamic }}'\nansible_connection: !unsafe '{{ dynamic }}'\n"
    )
    (tmp_path / "bad.yml").write_text("plugin: [broken\n")
    report = Orchestrator().scan([tmp_path], kinds=KINDS)
    merged = report.merged()
    assert [p.name for p in merged.inventories] == ["acme.cloud.hosts"]
    assert [p.name for p in merged.connections] == ["session"]
    assert merged.inventories[0].locations[0].line == 2
    assert merged.connections[0].locations[0].line == 7
    assert "encrypted" not in json.dumps(report.to_dict(True))
    with pytest.raises(yaml.constructor.ConstructorError):
        yaml.safe_load("key: !unsafe literal")


def test_yaml_contexts_and_false_positives(tmp_path):
    (tmp_path / "converge.yml").write_text(
        "- hosts: all\n  connection: acme.cloud.play\n"
        "  vars:\n    connection: unrelated\n    plugin: unrelated\n"
        "  tasks:\n    - block:\n        - debug:\n            msg: 'connection: unrelated'\n"
        "          connection: task\n      connection: block\n"
        "    - example:\n        plugin: unrelated\n        connection: unrelated\n"
        "        ansible_connection: unrelated\n"
        "    - debug: {msg: \"{{ lookup('acme.cloud.other') }}\"}\n"
        "    - connection: '{{ dynamic }}'\n      debug:\n"
    )
    (tmp_path / "molecule.yml").write_text(
        "provisioner:\n  inventory:\n    group_vars:\n      all:\n        ansible_connection: group\n"
    )
    (tmp_path / "vars.yaml").write_text(
        "# plugin: ignored\nconnection: unrelated\nplugin: '{{ name }}'\n"
    )
    (tmp_path / "runme.sh").write_text("ansible_connection=ignored\n")
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert report.inventories == []
    assert [p.name for p in report.connections] == [
        "acme.cloud.play",
        "block",
        "group",
        "task",
    ]


def test_template_branches_and_embedded_ini_examples(tmp_path):
    (tmp_path / "conditional.yml.j2").write_text(
        "plugin: {% if condition %}first{% else %}second{% endif %}\n"
    )
    (tmp_path / "plain.j2").write_text(
        "plugin: acme.cloud.hosts\n# example ansible_connection=unused\n"
        "notes: |\n  host ansible_connection=unused\n"
    )
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert [p.name for p in report.inventories] == ["acme.cloud.hosts"]
    assert report.connections == []


def test_conditional_template_locations(tmp_path):
    source = tmp_path / "inventory.yml.j2"
    source.write_text(
        "defaults: &defaults {plugin: overridden}\n<<: *defaults\n"
        "{% if flag %}\nplugin: !unsafe acme.cloud.first\n"
        "{% else %}\nplugin: acme.cloud.second\n{% endif %}\n"
        "---\nall:\n"
        "{% if flag %}\n  vars:\n    ansible_connection: first\n"
        "{% else %}\n  vars:\n    ansible_connection: second\n{% endif %}\n"
    )
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert [
        (p.name, loc.path, loc.line) for p in report.inventories for loc in p.locations
    ] == [
        ("acme.cloud.first", str(source), 4),
        ("acme.cloud.second", str(source), 6),
    ]
    assert [
        (p.name, loc.path, loc.line) for p in report.connections for loc in p.locations
    ] == [("first", str(source), 12), ("second", str(source), 15)]


def test_conditional_template_ignores_computed_and_vaulted_alternatives(tmp_path):
    (tmp_path / "hosts.j2").write_text(
        "all:\n  vars:\n"
        "{% if flag %}\n    ansible_connection: literal\n"
        "{% elif other %}\n    ansible_connection: !vault secret\n"
        "{% else %}\n    ansible_connection: acme.cloud.{{ name }}\n{% endif %}\n"
    )
    (tmp_path / "plain.yml").write_text("plugin: overridden\nplugin: actual\n")
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert [p.name for p in report.inventories] == ["actual"]
    assert [p.name for p in report.connections] == ["literal"]
    assert report.connections[0].locations[0].line == 4


@pytest.mark.parametrize(
    "path",
    [
        "group_vars/all",
        "host_vars/server",
        "group_vars/all/network",
        "tasks/main",
        "handlers/main",
    ],
)
def test_extensionless_yaml_matches_yml(tmp_path, path):
    source = tmp_path / path
    source.parent.mkdir(parents=True)
    if source.parent.name in {"tasks", "handlers"}:
        body = "- debug: {}\n  connection: session\n"
    else:
        body = "---\nansible_connection: session\n"
    source.write_text(body)
    source.with_suffix(".yml").write_text(body)
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert [p.name for p in report.connections] == ["session"]
    assert sorted((loc.path, loc.line) for loc in report.connections[0].locations) == [
        (str(source), 2),
        (str(source.with_suffix(".yml")), 2),
    ]


def test_extensionless_yaml_exclusions(tmp_path):
    for name in [
        "files/example",
        "aliases",
        "runme",
        "tasks/other",
        ".hidden/group_vars/all",
    ]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("ansible_connection: unrelated\n")
    (tmp_path / "host_vars").mkdir()
    (tmp_path / "host_vars/server").write_text("server ansible_connection=ignored\n")
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert report.connections == []


@pytest.mark.parametrize(
    "action",
    ["add_host", "ansible.builtin.add_host", "set_fact", "ansible.builtin.set_fact"],
)
def test_variable_action_args(tmp_path, action):
    (tmp_path / "tasks.yml").write_text(
        f"- {action}:\n  args:\n    ansible_connection: acme.cloud.first\n"
        "    connection: ignored\n    plugin: ignored\n"
        "- args:\n    ansible_connection: second\n"
        f"  {action}:\n"
        f"- {action}:\n  args:\n    ansible_connection: '{{{{ dynamic }}}}'\n"
    )
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert report.inventories == []
    assert [(p.name, loc.line) for p in report.connections for loc in p.locations] == [
        ("acme.cloud.first", 3),
        ("second", 7),
    ]


def test_unrelated_action_args(tmp_path):
    (tmp_path / "tasks.yml").write_text(
        "- debug:\n  vars: {flag: true}\n  args:\n    ansible_connection: ignored\n"
        "- other.cloud.set_fact:\n  args:\n    ansible_connection: ignored\n"
    )
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert report.connections == []


def test_templates_and_ini_locations(tmp_path):
    (tmp_path / "inventory.yml.j2").write_text(
        "{# plugin: ignored #}\nplugin: 'acme.cloud.hosts' # comment\n"
        "{% if token %}\ntoken: {{ token }}\n{% endif %}\n"
    )
    (tmp_path / "dynamic.j2").write_text("plugin: acme.cloud.{{ dynamic }}\n")
    (tmp_path / "inventory.j2").write_text(
        "[remote:vars]\n{% if enabled %}\nansible_connection=acme.cloud.remote\n{% endif %}\n"
        "ansible_connection={{ dynamic }}\n"
    )
    (tmp_path / "hosts").write_text(
        "server ansible_user=admin ansible_connection='ssh'\n"
    )
    (tmp_path / "inventory.ini").write_text(
        "[group:vars]\nansible_connection = local # comment\n"
        "; ansible_connection=ignored\n# ansible_connection=ignored\n"
    )
    report = Orchestrator().scan([tmp_path], kinds=KINDS).merged()
    assert [p.name for p in report.inventories] == ["acme.cloud.hosts"]
    assert report.inventories[0].locations[0].line == 2
    assert [p.name for p in report.connections] == ["acme.cloud.remote", "local", "ssh"]
    assert report.connections[0].locations[0].line == 3


def test_cli_declarations_filter_locations_and_parallelism(
    tmp_path: Path, capsys, monkeypatch
):
    def unexpected(*args, **kwargs):
        pytest.fail("No ACC or filter/lookup preparation needed")

    monkeypatch.setattr(context, "build_acc_result", unexpected)
    monkeypatch.setattr(context, "build_yaml_scalar_index", unexpected)
    roots = [tmp_path / "a", tmp_path / "b"]
    for root in roots:
        root.mkdir()
        (root / "inventory.yml").write_text(
            "plugin: acme.cloud.hosts\nansible_connection: session\n"
        )
    assert main(["--list-crawlers"]) == 0
    out = capsys.readouterr().out
    for kind in KINDS:
        assert f"{kind}\tkinds={kind}" in out
    assert main([str(roots[0]), "--types", "connection"]) == 0
    assert capsys.readouterr().out == "connection: session\n"
    assert main([str(roots[0]), "--types", "inventory"]) == 0
    assert capsys.readouterr().out == "inventory: acme.cloud.hosts\n"
    args = [
        *map(str, roots),
        "--format",
        "json",
        "--by-directory",
        "--types",
        "inventory,connection",
    ]
    assert main([*args, "--workers", "1"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert main([*args, "--workers", "2"]) == 0
    assert json.loads(capsys.readouterr().out) == payload
    for key, name in [("inventories", "acme.cloud.hosts"), ("connections", "session")]:
        assert [p["name"] for p in payload["all"][key]] == [name]
        assert len(payload["all"][key][0]["locations"]) == 2
        for root in roots:
            location = payload["directories"][str(root.resolve())][key][0]["locations"][
                0
            ]
            assert location["path"] == str(root.resolve() / "inventory.yml")
            assert location["source"].startswith("yaml-")
