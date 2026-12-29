# Integrations and variants

Integrations are declarative TOML files under `config/integrations/*.toml`.
Adding an integration or variant requires only a TOML definition. The engine
does not contain integration-specific logic or Git-specific behavior.

## TOML schema

```toml
id = "kernelsu-next"
name = "KernelSU Next"
description = "Kernel-based root solution for Android"

enabled_by_default = true
default_variant = "stable"

kernel_root = "src/kernel-6.6"
required_paths = ["drivers"]
built_in = true

commands = [
    "curl -fLSs https://raw.githubusercontent.com/KernelSU-Next/KernelSU-Next/next/kernel/setup.sh | bash -s dev"
]

config = { CONFIG_KSU = "y" }

[[variants]]
id = "stable"
name = "Stable"
description = "Latest stable release"
commands = [
    "curl -fLSs https://raw.githubusercontent.com/KernelSU-Next/KernelSU-Next/next/kernel/setup.sh | bash -s stable"
]
config = { CONFIG_KSU = "y" }

[[variants]]
id = "dev"
name = "Dev"
description = "Latest development version"
commands = [
    "curl -fLSs https://raw.githubusercontent.com/KernelSU-Next/KernelSU-Next/next/kernel/setup.sh | bash -s dev"
]
config = { CONFIG_KSU = "y" }
```

Fields:

| Field | Meaning |
| --- | --- |
| `id` | Unique lowercase identifier. |
| `name` | Human-readable name. |
| `description` | Optional description. |
| `enabled_by_default` | Selection when the workflow input is absent. Defaults to `true`. |
| `default_variant` | Variant selected when enabled. Defaults to the first variant. |
| `kernel_root` | Repository-relative directory where commands execute. |
| `required_paths` | Paths under `kernel_root` that must exist before commands run. |
| `built_in` | `true` for kernel image integration, `false` for loadable modules. Defaults to `true`. |
| `commands` | Ordered shell commands. |
| `config` | Map of `CONFIG_*` symbols to values. |
| `module_paths` | Optional source directories owned by a loadable-module integration. |
| `variants` | Optional variant overrides. |

Variant fields are `id`, `name`, `description`, `commands`, `config`,
`built_in`, and `module_paths`. Inheritance rules are explicit:

- A variant inherits unspecified fields from the integration.
- If a variant defines `commands`, it replaces the inherited command list.
- If a variant defines `config`, it is merged over the inherited config, with
  variant values taking precedence.
- `built_in` and `module_paths` are scalar/list overrides when present.
- Duplicate variant ids or names and invalid `default_variant` values are
  rejected.

## Commands

Commands execute sequentially from `kernel_root` through:

```text
bash -euo pipefail -c "<command>"
```

The first failing command stops the integration immediately and reports the
integration, variant, command index and exit code. `pipefail` makes pipelines
such as `curl | bash` fail when the download fails.

Commands receive `REPO_ROOT`, `KERNEL_ROOT`, `INTEGRATION_ID`,
`INTEGRATION_NAME` and `INTEGRATION_VARIANT` in their environment. The engine
does not assume Git is installed and does not clone, fetch, checkout or resolve
any references itself.

CI logs show the integration and command index only, not command arguments, to
avoid exposing secrets embedded in commands. Commands are trusted build code
because integration definitions are repository files reviewed like workflow
files. They execute only inside the ephemeral runner workspace; the engine
checks after execution that `config/integrations` was not modified.

## Configuration injection

`config` entries are merged per variant and rendered as a generated Kconfig
overlay:

- `"n"` renders `# CONFIG_NAME is not set`.
- Any other value renders `CONFIG_NAME=value`.

The overlay is added after the base defconfig and existing overlays through the
existing Kleaf `DEFCONFIG_OVERLAYS` mechanism. The final `.config` is verified
after the build. A selected integration whose symbols do not resolve to the
requested values fails the build.

## Built-in and loadable modules

The kernel module build uses Kleaf `make modules_install` into a staging
archive. That archive contains `lib/modules/<release>/modules.order`,
`modules.dep` and installed `kernel/.../*.ko` paths. Kleaf rejects undeclared
in-tree modules during artifact collection, so all workflows pass
`--allow_undeclared_modules`. The staging archive still contains every
installed module, including undeclared ones.

For `built_in = false`, the engine snapshots `kernel_root` before and after the
commands. Newly created top-level directories become the integration's owned
module roots; commands may also provide explicit `module_paths` when they
modify an existing directory. Newly created or changed `.ko` files are tracked
as prebuilt module outputs.

The generic `package-modules` step:

1. Reads `modules.order` and cross-checks `modules.dep` if present from the
   kernel staging archive.
2. Maps each installed module path to an integration using the owned source
   roots, not module filenames.
3. Fails on ambiguous ownership or missing modules.
4. Copies owned modules into the complete kernel modules distribution.
5. Creates `artifacts/integrations/modules/<id>.tar.gz` and verifies its members.
6. Optionally copies modules into the flat module output directory.

The full kernel modules distribution remains complete. Integration-specific
archives are uploaded as the `integration-modules` artifact and included in
release uploads where present.

## Workflow synchronization

All dispatch workflows expose one input per integration:

```yaml
config_kernelsu_next:
  description: "Select KernelSU Next integration variant"
  required: false
  type: choice
  default: "Stable"
  options:
    - "Disabled"
    - "Stable"
    - "Dev"
```

The `Sync config workflow inputs` workflow regenerates these blocks
automatically when `config/*.config`, `config/integrations/*.toml` or the sync
implementation changes. It commits only changed workflow YAML and does not
trigger itself. GitHub Actions still requires these inputs to be static YAML
before the Run workflow screen renders; updated controls appear on the next
dispatch after the commit.

## Pipeline order

1. Integrations apply commands and write `artifacts/integrations/metadata.json`.
2. Kleaf setup generates config overlays from plain profiles and selected
   integrations.
3. Patches run.
4. Kleaf/Bazel configures and builds the kernel.
5. Kernel config verification updates final integration values and status.
6. Packaging runs `package-modules` where kernel modules are distributed.
