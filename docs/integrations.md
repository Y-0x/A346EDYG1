# Integrations and variants

Integrations are declarative TOML files under `config/integrations/*.toml`.
Adding a new integration or variant requires only adding or editing a TOML
file. The framework discovers definitions, generates workflow controls, fetches
packages, runs declared operations, applies Kconfig symbols and records
metadata.

Plain Kconfig profiles remain `config/*.config` files. They are handled by the
same workflow input synchronizer and kernel config stage.

## Schema

Each TOML file describes one integration and contains:

| Key | Type | Meaning |
| --- | --- | --- |
| `schema` | integer | Must be `1`. |
| `id` | string | Unique lowercase identifier matching `^[a-z0-9][a-z0-9-]*$`. |
| `name` | string | Human-readable name. |
| `description` | string | Optional description. |
| `enabled_by_default` | boolean | Default selection when the workflow input is absent. Defaults to `true`. |
| `default_variant` | string | Variant id selected when enabled. Defaults to the first variant. |
| `kernel_root` | path | Repository-relative root where source and operations are allowed. |
| `required_paths` | array of paths | Paths that must exist under `kernel_root` before execution. |
| `dependencies` | array of integration ids | Other integrations that must also be selected. |
| `metadata` | table | JSON-compatible metadata copied into build reports. |
| `options` | table | JSON-compatible build-time options, merged by key and recorded in metadata. |
| `release` | table | Optional `include_metadata` and `include_notes` booleans. |
| `source` | table | Source acquisition definition. |
| `kernel_config` | table | `symbols` map of `CONFIG_*` keys to values. |
| `operations` | array of tables | Declarative source integration operations. |
| `validation` | table | Post-integration path and Kconfig checks. |
| `variants` | array of tables | Zero or more variants. |

### source

```toml
[source]
method = "git"
url = "https://example.invalid/project.git"
destination = "Project"
```

`method` currently supports `git`. `url` must be an explicit network or local
scheme. `destination` is relative to `kernel_root` and must not already exist.

The reference fields can be set in `source` or overridden by a variant:

```toml
[variants.source]
ref_type = "latest_tag"
tag_regex = '^v([0-9]+)\.([0-9]+)\.([0-9]+)$'
```

Supported `ref_type` values:

| Value | Behavior |
| --- | --- |
| `branch` | Tracks the named branch head. |
| `tag` | Uses the exact named tag. |
| `commit` | Uses the exact commit id. |
| `latest_tag` | Resolves the highest tag matching `tag_regex` with numeric capture groups. |
| `default_branch` | Resolves the remote default branch from `git ls-remote --symref`. |

Moving references are resolved on every build. The actual commit SHA is
recorded in metadata. To reproduce a specific moving-channel build, replace the
moving reference with `ref_type = "commit"` and the recorded SHA.

### kernel_config

```toml
[kernel_config]
symbols = { CONFIG_EXAMPLE = "y" }
```

Symbols are rendered as Kconfig lines (`CONFIG_X=y`, `CONFIG_X=m`,
`CONFIG_X="text"` or `# CONFIG_X is not set` for `"n"`). They are merged after
the base defconfig and existing overlays through the normal Kleaf
`DEFCONFIG_OVERLAYS` mechanism.

### operations

Operations are declarative and restricted to paths inside `kernel_root`.

```toml
[[operations]]
type = "symlink"
path = "drivers/example"
target = "Example/kernel"

[[operations]]
type = "ensure_line"
path = "drivers/Makefile"
line = "obj-$(CONFIG_EXAMPLE) += example/"
position = "end"

[[operations]]
type = "ensure_line"
path = "drivers/Kconfig"
line = 'source "drivers/example/Kconfig"'
position = "before_last"
before_last = "endmenu"
```

- `symlink`: creates a relative symlink from `path` to an existing `target`.
- `ensure_line`: adds one exact line. `position` is `end` or `before_last`;
  `before_last` requires `before_last` and inserts before the last matching
  line. Existing lines are treated as duplicate application and rejected.

All paths are normalized and must remain inside `kernel_root`. Source
destinations, symlink paths and existing lines are checked before any
modification. Duplicate or partially integrated state fails the job.

### validation

```toml
[validation]
required_paths = ["drivers/example/Kconfig"]
kconfig_files = ["drivers/example/Kconfig"]
kconfig_symbols = ["CONFIG_EXAMPLE"]
```

After operations run, required paths must exist. Every listed Kconfig symbol
must be declared with a `config NAME` entry in one of the listed Kconfig files.
Final resolved values are checked again against the kernel `.config` after the
build. A selected integration whose symbols are `changed` or `unknown` fails
the job.

### variants and inheritance

A variant is declared inside the same integration file:

```toml
[[variants]]
id = "stable"
name = "Stable"
description = "Latest stable release tag"

[variants.source]
ref_type = "latest_tag"
tag_regex = '^v([0-9]+)\.([0-9]+)\.([0-9]+)$'

[[variants]]
id = "dev"
name = "Dev"

[variants.source]
ref_type = "default_branch"
```

Inheritance rules:

- Scalars inherit from the integration and are overridden by the variant.
- Tables `source`, `kernel_config`, `validation`, `metadata`, `options` and
  `release` are merged key by key. `kernel_config.symbols` merges by symbol; variant values
  override parent values.
- Lists `operations`, `required_paths`, `dependencies` and list fields in
  `validation` are replaced if present in the variant. Omit them to inherit.
- `kernel_root` and top-level identity fields are not variant-overridable.

One variant is selected per integration. The generated workflow input is a
`choice` with `Disabled` plus each variant name. The default is the variant
named by `default_variant`, or `Disabled` when `enabled_by_default = false`.
Integrations without variants get a boolean input.

## Workflow synchronization

GitHub Actions requires `workflow_dispatch` inputs to exist in static YAML.
The `Sync config workflow inputs` workflow runs on pushes that change
`config/*.config`, `config/integrations/*.toml` or the sync script. It rewrites
the generated input block in all dispatch workflows, commits only changed
workflow YAML, and exits without committing when already synchronized.

The generated block is bounded by `BEGIN generated config profile inputs` and
`END generated config profile inputs`. Manually authored workflow inputs
outside the block are preserved. The automation commit changes only workflow
files, so it does not trigger itself. The updated controls appear on the next
Run workflow screen.

## Pipeline integration

All kernel workflows call the same generic actions:

1. `integrations` action runs `integration_framework.py integrate` with the
   workflow inputs JSON before Kleaf setup and before patches.
2. `kleaf-setup` runs `kernel_config.py prepare`, which writes integration
   Kconfig fragments and includes them in `DEFCONFIG_OVERLAYS`.
3. Patches run.
4. Kleaf/Bazel configures and builds the kernel with `olddefconfig`.
5. `kernel-config` verification checks the final `.config`, updates
   integration status and final symbol values.
6. Integration metadata is uploaded and included in release assets and notes.

Metadata is written to `artifacts/integrations/metadata.json` and
`artifacts/integrations/release-notes.md`. Each selected entry records the
integration id, name, variant, source URL, requested reference, resolved
reference and commit, operations, validation, final symbols and status.
Disabled integrations are recorded as disabled.

The framework does not allow arbitrary shell execution. It only runs source
acquisition and validated path/line operations.

## KernelSU Next example

`config/integrations/kernelsu-next.toml` defines both variants in one file:

- `Stable`: latest semver tag matching `^v([0-9]+)\.([0-9]+)\.([0-9]+)$`.
- `Dev`: upstream default branch.

It declares `CONFIG_KSU=y`, the official `drivers/kernelsu` symlink and the
`drivers/Makefile` and `drivers/Kconfig` entries. `CONFIG_KPROBES` and
`CONFIG_EXT4_FS` are already enabled by `gki_defconfig` and are not duplicated.

No KernelSU Next-specific code exists in the framework, actions or workflows.
A real kernel build and runtime validation with the upstream source were not
performed in this repository.
