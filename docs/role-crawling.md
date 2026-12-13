# Role crawling

A changed path under `roles/<role>/` affects that role in the Ansible collection
being analyzed. The role's fully qualified name uses the namespace and collection
name in `galaxy.yml`. Impact analysis selects the discovered Molecule scenarios
and ansible-test integration targets that depend on the role. For CLI examples,
see the [README](../README.md).

## Role declarations and task imports

- The crawler detects string and mapping entries under play-level `roles:` and
  dependencies declared in `meta/main.yml`, `meta/main.yaml`, or `meta/main`,
  including metadata in integration targets. The `name:` key is an alias when
  the `role:` key is absent.
- The short and `ansible.builtin` forms of `include_role` and `import_role`
  support task-level `args:` mappings, string `action:` syntax, and inline
  `name=...` arguments.
- Literal `import_playbook`, `import_tasks`, and `include_tasks` paths are followed
  within the scan boundary. Task imports accept direct filenames, `file:`
  mappings, and inline `file=...` arguments, including quoted paths. Explicit
  imports can point to files with any suffix or no suffix. The crawler also
  scans extensionless `tasks/main` and `handlers/main` entry points.
- Ansible `!unsafe` scalars, lists, and mappings are read as literal YAML data.
  Ansible `!vault` scalars are treated as opaque data.

Standalone scans use each scan root as the boundary by default. With `--parent`,
the crawler can follow literal imports elsewhere under that directory. Nested
task imports search the current file's directory first, followed by the recorded
include and playbook directories. The first existing file inside the boundary
wins. Importing a new playbook resets that fallback context.

Crawler output keeps the role name as written. Impact analysis prefixes short
names with the collection's namespace and name. For example, `agent` becomes
`acme.widgets.agent`.

## Variable imports

Literal variable imports establish a **whole-role dependency** when their
resolved path belongs to `roles/<role>/` in the containing Ansible collection.
This applies to play-level `vars_files` and to both the short and
`ansible.builtin` forms of `include_vars`.
`include_vars` supports free-form filenames, `file:` and `dir:` mappings,
task-level `args:`, string `action:` syntax, and inline arguments. The inferred
role FQCN comes from `galaxy.yml`. The finding points to the consuming YAML file
and has source `yaml-variable-role-reference`.

For example, a Molecule scenario under `extensions/molecule/` can load the
`agent` role's defaults directly in its playbook.

```yaml
- hosts: localhost
  vars_files:
    - ../../../roles/agent/defaults/main.yml
```

Any change under `roles/agent/`, including a template change, selects that
Molecule scenario.

### Search order

| Form                 | Search order                                                                                                                                                                               |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `vars_files`         | The containing playbook's `vars/` directory, then its directory directly. Each outer-list entry is a separate import. For a nested list, the first existing alternative wins.              |
| `include_vars: file` | The current role when applicable, then the task's source directory, then the playbook base directory. Each context tries `vars/` first, using an explicit `vars/` prefix only once.        |
| `include_vars: dir`  | Relative to the current role's `vars/` directory, or relative to the role root if the path already starts with `vars/`. Outside a role, paths are relative to the task's source directory. |

Role-based ansible-test integration targets use the target directory as the
role root for variable searches. This does not make the target a collection role.
If a target contains `runme.sh`, the crawler treats it as a script target even
when it has a `tasks/` directory. In standalone playbooks, relative
`include_vars: dir` paths resolve from the directory containing the task.

Nested task imports retain their role and playbook context. Importing a new
playbook establishes a new base. Intermediate task-include directories affect
task import lookup only.

The search rules follow these Ansible implementations. [Variable manager](https://github.com/ansible/ansible/blob/stable-2.19/lib/ansible/vars/manager.py), [file search](https://github.com/ansible/ansible/blob/devel/lib/ansible/parsing/dataloader.py), and [`include_vars` action](https://github.com/ansible/ansible/blob/stable-2.19/lib/ansible/plugins/action/include_vars.py).

### Collection boundaries and missing files

Variable paths can reach sibling roles outside a narrow `--parent`, while staying
inside the containing collection. Paths are resolved before checking ownership
to catch symlink escapes and respect nested collection boundaries.

- The first existing non-role variable file ends the search without creating a
  role dependency.
- Missing ordinary search candidates are skipped, including generated candidates
  outside the collection. An existing external candidate or a symlink escape
  ends the search without creating a dependency on a role in the collection.
- When every literal candidate is missing, the crawler retains a dependency only
  if the possible owners identify one existing role in the collection. Ambiguous
  ownership and entirely deleted role directories leave the import unresolved.
- A dynamic or invalid alternative ends the search for that candidate group
  unless an earlier literal file was already selected. Independent outer-list
  entries are still analyzed.

### Variable data and directory filters

Imported variable payloads and `vars/` and `defaults/` files from roles in the
collection are treated as data. Role discovery walks play and task sequences and
task containers, so arbitrary variable or module argument mappings cannot
introduce executable references.

Directory options such as `depth`, `extensions`, `files_matching`, and
`ignore_files` identify which files contain variable data. The dependency still
covers the entire owning role. For example, a filtered `dir: .` import leaves
playbooks and task files eligible for discovery if the filters exclude them.
Directory traversal keeps symlinks inside the collection and protects against
cycles.

With dynamic filters, the files remain eligible for scanning. A literal
role-owned directory still establishes the whole-role dependency. If sources
classify one another as variable data in a cycle, the crawler treats the disputed
files as data.

## Transitive role dependencies

Impact indexing follows references between roles in the same Ansible collection
from metadata, `include_role` and `import_role` tasks, and variable imports. For
example, a Molecule scenario using `acme.widgets.wrapper` is selected when
`acme.widgets.agent` changes if `wrapper` depends on `agent`.

Each reachable role in the collection is scanned once, including all of its YAML
task files. The crawler skips bundled files under a role's `files/` and
`templates/` directories unless a task or playbook explicitly imports them.
Role scans and their static task and playbook imports stay inside the
collection root, even when `--parent` narrows test discovery to a directory such as
`extensions/`. Library callers building an index with a narrower parent should
pass `collection_root` to `build_content_index`.

## Static analysis limits

The crawler resolves literal paths from YAML and the available role, task, and
playbook context. Jinja expressions and comments, lookups, home-directory
expansion, runtime path construction, loop-item substitution, and
caller-dependent search paths outside that context are beyond static analysis.
Dependency traversal stays within the Ansible collection being analyzed. Analysis
reads YAML without running Ansible, merging variables, decrypting vaults, or
evaluating templates.

If the YAML parser rejects a file because of malformed syntax or an invalid
timestamp, the crawler skips that file and continues scanning the others.
It may miss dependencies declared only in the skipped file.
