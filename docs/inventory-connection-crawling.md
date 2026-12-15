# Inventory and connection crawling

Inventory and connection declarations link test content to the plugins it uses.
Impact analysis selects discovered Molecule scenarios and ansible-test integration
targets when those plugins or their Python dependencies change. For CLI usage,
see the [README](../README.md).

## Inventory and connection declarations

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

## Impact selection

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

### Lookup aliases

For lookups, impact indexing also follows direct redirects within the collection
from `meta/runtime.yml` under `plugin_routing.lookup`. A test using a short or
fully qualified lookup alias is indexed under the redirect destination as well.
Connection plugins with the same name remain separate.
