# content-plugin-finder

> **Unsupported prototype.** This repository is an early experiment under
> active development. APIs, CLI flags, and behavior may change without notice.
> There is no support commitment, stability guarantee, or production readiness
> claim. Use at your own risk.

Find Ansible **modules**, **filters**, **lookups**, **inventory plugins**, **connection plugins**, and **roles** in test content. Map Git changes to the Molecule scenarios and ansible-test integration targets that should run.

Uses a pluggable [**crawler subsystem**](#crawler-subsystem).

![Impact view: changed file → plugin FQCNs → molecule scenarios and integration targets](docs/images/visualizer-impact.png)

## Vendored [ansible-content-capture](https://github.com/ansible/ansible-content-capture)

This project vendors [ansible-content-capture](https://github.com/ansible/ansible-content-capture) (Apache-2.0) under `src/ansible_content_capture/`. See [LICENSE.ansible-content-capture](LICENSE.ansible-content-capture) and [NOTICE](NOTICE).

The following modifications have been made to [ansible-content-capture](https://github.com/ansible/ansible-content-capture):

- `loader.get_scanner_version()` was patched to use `importlib.metadata` instead of removed `pkg_resources` (setuptools ≥83).
- `finder._get_body_data()` caches YAML file reads with `lru_cache` (keyed on path, mtime, and size) to avoid re-parsing the same file on repeated format checks.
- `model_loader.load_taskfile()` splits YAML lines once and passes the pre-split list to each `load_task()` call instead of re-splitting per task.
- `model_loader.load_collection()` propagates `skip_task_format_error` through to `load_taskfile()` so strict-error settings are honoured during collection loading.
- `parser.Parser` accepts a pre-loaded `ScanData` object to skip a redundant preliminary scan when the caller already holds one.

## Installation

```bash
# PyPI
uv pip install content-plugin-finder
# Development
pip install -e ".[dev]"
```

## Visualizer

A zero-build dual-mode graph UI lives in [`viz/`](viz/) (d3 v7 from CDN).

### 1. Export JSON

From a collection checkout:

```bash
# Plugin dependency DAG (full graph, or focus one FQCN)
content-plugin-finder --collection-graph . --format json > graph.json
content-plugin-finder --collection-graph . --plugin ansible.platform.application --format json > plugin.json

# Impact flow (needs a git base, or pipe paths)
content-plugin-finder --impact . --base origin/main --format json > impact.json
echo 'plugins/action/base_action.py' \
  | content-plugin-finder --impact . --from-stdin --format json > impact.json
```

### 2. Open the UI

```bash
# optional: from the repo root
xdg-open viz/index.html   # or open viz/index.html in your browser
```

1. Open [`viz/index.html`](viz/index.html) (double-click or `file://` is fine).
2. Click **Choose File** / **Load JSON** and select `graph.json` or `impact.json`.
3. Mode is auto-detected from the JSON shape; you can override with the **Mode** control.
4. **Plugin dependencies**: pick a **Focus plugin** FQCN (recommended). Click a node for path + owning plugins.
5. **Impact**: explore changed files → plugins or roles → molecule / integration roots. Counts appear in the toolbar.

| Mode                | JSON source                                                  | View                                                                 |
| ------------------- | ------------------------------------------------------------ | -------------------------------------------------------------------- |
| Plugin dependencies | `--collection-graph --format json` (full or `--plugin FQCN`) | Focus one FQCN (recommended) or capped “All”; nodes are Python files |
| Impact              | `--impact --format json`                                     | Changed files → plugin or role FQCNs → molecule / integration roots  |

No npm build. The file picker works with `file://` (browsers block `fetch` of local paths).

## Usage

```bash
content-plugin-finder path/to/scenario [path/to/target ...]
content-plugin-finder --format json --by-directory path/to/scenario
content-plugin-finder --types module,filter path/to/scenario
content-plugin-finder --types inventory,connection --by-directory path/to/target
content-plugin-finder --types role path/to/scenario
content-plugin-finder --list-crawlers

# Discover Molecule scenarios + integration targets under a collection/repo
content-plugin-finder --parent ../ansible.platform --depth 4 --list-roots
content-plugin-finder --parent ../ansible.platform --depth 4
content-plugin-finder --parent ../ansible.platform --workers 8
```

`--parent` walks for:

- directories containing `molecule.yml`
- `tests/integration/targets/<name>/`

`--depth` is the max relative depth under `--parent` (default `4`).
For a collection root, depth `3` reaches `extensions/molecule/<scenario>`;
depth `4` also reaches `tests/integration/targets/<target>`.

CLI directory scans use up to four processes by default. Use `--workers N` to tune
the parallelism for the available CPU and memory, or `--workers 1` for serial
execution. Library calls through `Orchestrator.scan()` remain serial unless
`workers` is explicitly set.

Static playbook and task imports stay inside each scan root by default. Passing
`--parent` lets the role crawler follow those imports elsewhere below that directory.

## Crawler subsystem

| Crawler  | Kind   | Source                                                                                      |
| -------- | ------ | ------------------------------------------------------------------------------------------- |
| `module` | module | ansible-content-capture task/module trees                                                   |
| `filter` | filter | Jinja pipes in YAML scalars                                                                 |
| `lookup` | lookup | ACC lookup/query tasks + Jinja `lookup()` / `query()`                                       |
| `role`   | role   | Role declarations, metadata dependencies, and variable imports from roles in the collection |
| `inventory` | inventory | Top-level `plugin:` declarations in YAML inventory sources and templates |
| `connection` | connection | Play, block and task `connection:` keywords and `ansible_connection` variables in YAML and INI inventories |

Modules and action plugins are reported together as modules (not distinguishable from content alone).

The registered `RoleCrawler` runs through the same orchestrator as the other
crawlers and is included in default scans. Use `--types role` to scan only roles,
or combine it with other kinds, such as `--types module,role`.

Role findings appear as `role: <name>` in text output and in the `roles` array
of merged and per-directory JSON reports. They retain short or fully qualified
names and include the source YAML file path. Impact analysis consumes these
findings to build its role-to-scenario/target index.

### Inventory and connection declarations

Both crawlers run by default. Text reports use `inventory` and `connection`.
The `inventories` and `connections` arrays in merged and per-directory JSON
include the original names and source locations.

The finder scans YAML files in each root, including `files/`, playbooks and
Molecule inventory variables. It reads extensionless YAML files under
`group_vars/` and `host_vars/` and the entry points `tasks/main` and
`handlers/main`. It also reads INI group and host assignments in
`.ini` files, `hosts`, `inventory` and inventory templates. For example, the
following declarations each identify a plugin in a different source file.

```yaml
# files/test.vms.yml
plugin: vmware.vmware.vms
```

```ini
# templates/inventory.j2
[remote:vars]
ansible_connection=amazon.aws.aws_ssm
```

For `add_host` and `set_fact`, including their `ansible.builtin` forms, the
finder reads `ansible_connection` both under the action and in the task's
separate `args` mapping.

Discovery is static. The finder reads literal names in `.j2` templates without
rendering Jinja or executing scripts. When standalone Jinja control lines
separate literal declarations, a change to a plugin in either branch can
select the test. The finder skips computed names and templates
whose structure cannot be parsed. The role, inventory and connection crawlers
treat `!unsafe` values as literal data and skip `!vault` values while retaining
other declarations in the same document.

## Collection import graph

Build a Python import tree and plugin **name map** for a collection:

```bash
content-plugin-finder --collection-graph ../ansible.platform
content-plugin-finder --collection-graph ../ansible.platform --plugin application
content-plugin-finder --collection-graph ../ansible.platform --plugin ansible.platform.application --format json
```

Output is **per plugin** (FQCN): entry files (module + action when both exist) plus the
**transitive** in-collection dependency closure (`depends_on_files`). Direct
file→import edges remain available in the JSON under `plugins` / `imports`.

The graph groups plugins by **FQCN** `{namespace}.{name}.{plugin}` using the
collection identity from `galaxy.yml` and the short plugin name.
`--plugin application` is accepted as a short alias and resolved to that FQCN.

| Kind   | Short name source (then prefixed with collection FQCN)                           |
| ------ | -------------------------------------------------------------------------------- |
| module | `DOCUMENTATION` `module:` / file stem                                            |
| action | `ActionModule.MODULE_NAME`, else matching `plugins/modules/<stem>.py`, else stem |
| filter | keys from `FilterModule.filters()` (one file may expose many filters)            |
| lookup | `DOCUMENTATION` `name:` / file stem                                              |
| inventory | File stem under `plugins/inventory/` |
| connection | File stem under `plugins/connection/` |

## Impact (git changes → tests to run)

```bash
# Local / CI with explicit base (PR target SHA or branch)
content-plugin-finder --impact . --parent . --base origin/main
content-plugin-finder --impact . --base "$PR_BASE_SHA" --head "$PR_HEAD_SHA"

# Pipe changed paths (CI escape hatch)
git diff --name-only "$BASE" "$HEAD" | content-plugin-finder --impact . --from-stdin

# Emit only names for a matrix
content-plugin-finder --impact . --base origin/main --emit molecule --names-only
content-plugin-finder --impact . --base origin/main --emit integration --names-only
content-plugin-finder --impact . --base origin/main --format json
```

In an `acme.monitoring` collection, the `agent_custom_config` Molecule scenario
checks that the agent starts with a custom configuration. The `agent_config`
integration target tests the module that writes that configuration. Both use the
`acme.monitoring.agent_config` module and the `acme.monitoring.agent` role.

The default text output lists the selected tests.

```text
molecule	extensions/molecule/agent_custom_config
integration	tests/integration/targets/agent_config
```

From the collection checkout, pass a changed file for the plugin and the role
to see both in the same JSON report.

```bash
printf '%s\n' plugins/modules/agent_config.py \
  roles/agent/templates/monitoring-agent.service.j2 \
  | content-plugin-finder --impact . --from-stdin --format json
```

```json
{
  "collection": "acme.monitoring",
  "changed_files": [
    "plugins/modules/agent_config.py",
    "roles/agent/templates/monitoring-agent.service.j2"
  ],
  "affected_plugins": ["acme.monitoring.agent_config"],
  "affected_roles": ["acme.monitoring.agent"],
  "molecule_scenarios": ["extensions/molecule/agent_custom_config"],
  "integration_targets": ["tests/integration/targets/agent_config"],
  "reasons": {
    "extensions/molecule/agent_custom_config": [
      "plugin:acme.monitoring.agent_config via plugins/modules/agent_config.py",
      "role:acme.monitoring.agent via roles/agent/templates/monitoring-agent.service.j2"
    ],
    "tests/integration/targets/agent_config": [
      "plugin:acme.monitoring.agent_config via plugins/modules/agent_config.py",
      "role:acme.monitoring.agent via roles/agent/templates/monitoring-agent.service.j2"
    ]
  }
}
```

`affected_plugins` and `affected_roles` are always present. Each uses an empty
list when its content type is unaffected.

In CI, pass the PR **base SHA** (or fetch the target branch). Bare `git diff` without a base is not reliable on shallow/detached checkouts. Three-dot `base...head` is the default; use `--two-dot` for `base head`.

```text
git changed files
        │
        ├─ under scenario/target     → that root
        │     (path layout works even if discovery depth missed the root)
        ├─ shared molecule file      → all discovered molecule scenarios
        │     (e.g. extensions/molecule/requirements.yml)
        ├─ roles/<role>/...          → collection role FQCN
        │       │
        │       └─ role index → molecule scenarios / integration targets
        └─ collection .py            → plugin kinds and FQCNs
                │
                └─ content index → molecule scenarios / integration targets
```

Direct path matches cover scenario and integration-target edits themselves, not only
plugin→content reverse mapping. Shared files under a `molecule/` directory (outside
any scenario) select every discovered molecule scenario. Deleted paths are included
in the git diff (`ACMRD`).

### Inventory and connection impact

Impact analysis matches both plugin kind and FQCN. A short name is resolved
within the scanned collection. For example, changing the `amazon.aws.aws_ssm`
connection plugin leaves tests that only call the same-named lookup unselected.
Changes to shared Python dependencies, including files under
`plugins/inventory_utils/`, select consumers of each affected plugin.

From a `vmware.vmware` checkout, this command selects `inventory_vms` because
its inventory declares `plugin: vmware.vmware.vms`.

```bash
echo plugins/inventory/vms.py | content-plugin-finder --impact . \
  --from-stdin --emit integration --names-only
```

For these two plugin kinds, integration targets inherit declarations from
siblings listed in their `aliases` file as `needs/target/<name>`, including
transitive dependencies. For example, the `connection_aws_ssm_*` targets
in `amazon.aws` inherit the connection from `setup_connection_aws_ssm`.
The `hidden` helper remains visible in direct scans and is omitted from these
plugin selections. A declared dependency counts even if a script never invokes
it, so an unused dependency can cause an extra test to run. Targets without
an `aliases` file participate normally.

### Role-aware selection

A change anywhere under `roles/<role>/` in the Ansible collection selects
discovered Molecule scenarios and ansible-test integration targets that depend on
that role. A Git rename can also affect the role that lost the file.

The crawler detects play-level `roles:`, `include_role` and `import_role` tasks,
and role metadata dependencies. Literal `vars_files` and `include_vars` imports
can establish a dependency on the whole role. A Molecule scenario that loads the
`agent` role’s defaults is selected when an `agent` template changes. Impact
analysis also follows dependencies between roles in the same collection.

Analysis is static. See the supported syntax, file search order, and variable
import rules in the [role crawler guide](docs/role-crawling.md).

### Running Molecule or ansible-test from the list

Emit leaf names, then drive the tools your collection already uses:

```bash
content-plugin-finder --impact . --base origin/main \
  --emit molecule --names-only > molecule.txt
content-plugin-finder --impact . --base origin/main \
  --emit integration --names-only > integration.txt
```

**Molecule** (scenario name = directory under `extensions/molecule/` or `molecule/`):

Serial (one scenario at a time):

```bash
while read -r scenario; do
  [ -n "$scenario" ] || continue
  molecule test -s "$scenario"
done < molecule.txt
```

With Molecule **workers** (experimental concurrent scenarios; multiple `-s` + `--workers`):

```bash
args=()
while read -r scenario; do
  [ -n "$scenario" ] || continue
  args+=(-s "$scenario")
done < molecule.txt

((${#args[@]})) || exit 0
molecule test "${args[@]}" --workers cpus-1
# optional: --continue-on-error
```

`--workers` accepts an integer, `cpus`, or `cpus-1`. Prefer this over a serial loop when the collection supports shared-state / ansible-native multi-scenario runs. See Molecule’s docs for `--workers` / `--shared-state` behavior (default scenario create/destroy stays on the main process).

**ansible-test integration** (target name = directory under `tests/integration/targets/`):

```bash
mapfile -t targets < integration.txt
if ((${#targets[@]})); then
  ansible-test integration --docker default "${targets[@]}"
fi
```

Adjust Molecule/ansible-test flags to match your collection CI. An empty file means nothing to run for that kind.

Minimal PR CI sketch (fetch full history or the base SHA first):

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0

- name: Select tests
  run: |
    content-plugin-finder --impact . \
      --base "${{ github.event.pull_request.base.sha }}" \
      --head "${{ github.sha }}" \
      --emit molecule --names-only | tee molecule.txt
    content-plugin-finder --impact . \
      --base "${{ github.event.pull_request.base.sha }}" \
      --head "${{ github.sha }}" \
      --emit integration --names-only | tee integration.txt

- name: Molecule
  run: |
    args=()
    while read -r s; do
      [ -n "$s" ] || continue
      args+=(-s "$s")
    done < molecule.txt
    ((${#args[@]})) || exit 0
    molecule test "${args[@]}" --workers cpus-1

- name: ansible-test
  run: |
    mapfile -t t < integration.txt
    ((${#t[@]})) || exit 0
    ansible-test integration --docker default "${t[@]}"
```

## Library

```python
from pathlib import Path
from content_plugin_finder.crawl.orchestrator import Orchestrator
from content_plugin_finder.collection import build_collection_graph
from content_plugin_finder.impact import compute_impact

report = Orchestrator().scan([Path("extensions/molecule/default")])
print(report.to_dict())

graph = build_collection_graph(Path("../ansible.platform"))
print(graph.resolve("application").name)  # ansible.platform.application

impact = compute_impact(
    collection_root=Path("../ansible.platform"),
    changed_files=["plugins/action/base_action.py"],
)
print(impact.molecule_scenarios)
print(impact.integration_targets)
print(impact.affected_plugins)
print(impact.affected_roles)
```

## LICENSE

**MIT** (see [LICENSE](LICENSE)).
