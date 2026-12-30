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
| `commands` | Ordered shell commands. |
| `config` | Map of `CONFIG_*` symbols to values. |
| `module_paths` | Optional source directories owned by a loadable-module integration. |
| `variants` | Optional variant overrides. |

Variant fields are `id`, `name`, `description`, `commands`, `config`,
and `module_paths`. Inheritance rules are explicit:

- A variant inherits unspecified fields from the integration.
- If a variant defines `commands`, it replaces the inherited command list.
- If a variant defines `config`, it is merged over the inherited config, with
  variant values taking precedence.
- `module_paths` is a list override when present.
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
`INTEGRATION_NAME`, `INTEGRATION_VARIANT` and `INTEGRATION_ENV_FILE` in their
environment. Writing shell exports to `INTEGRATION_ENV_FILE` adds them to
`artifacts/integrations/build.env`; Kleaf setup appends that file to the
generated `build.config`, and build workflows pass each exported name to Bazel
with `--action_env`, so kernel build actions receive the variables. Use this
for values that Bazel's source sandbox omits, such as Git version metadata. The engine does not assume Git is installed and does not clone,
fetch, checkout or resolve any references itself.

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

## Kconfig build mode and loadable modules

There is no separate build-mode flag. The final resolved kernel `.config`
determines what happens:

- `CONFIG_X = y` means built into the kernel image.
- `CONFIG_X = m` means a loadable kernel module.
- `CONFIG_X = n` means disabled.

The declared integration and variant `config` tables are merged first. After
the kernel build, verification compares every requested symbol with the final
kernel `.config`. If a symbol resolves to a different value, the build fails and
reports the change. A separate module archive is created only for integrations
whose final resolved `.config` contains at least one `m` value.

The kernel module build uses Kleaf `make modules_install` into a staging
archive. That archive contains `lib/modules/<release>/modules.order`,
`modules.dep` and installed `kernel/.../*.ko` paths. Kleaf rejects undeclared
in-tree modules during artifact collection, so all workflows pass
`--allow_undeclared_modules`. The staging archive still contains every
installed module, including undeclared ones.

The engine snapshots `kernel_root` before and after each selected integration's
commands. Newly created top-level directories become module ownership roots;
commands may also provide explicit `module_paths` when they modify existing
directories. Newly created or changed `.ko` files are tracked as prebuilt
outputs. Ownership data is retained only when the final `.config` contains an
`m` symbol for that integration.

The generic `package-modules` step:

1. Requires verified final kernel config values for every selected integration.
2. Selects integrations whose final `.config` contains at least one `m` value.
3. Skips integrations whose final symbols are all `y` or `n`; no archive is
   created for them.
4. Reads `modules.order` and cross-checks `modules.dep` if present from the
   kernel staging archive.
5. Maps installed module paths to integrations using ownership roots, never
   module filenames.
6. Fails on ambiguous ownership, unverified integration status, or a final `m`
   symbol with no owned modules.
7. Copies owned modules into the complete kernel modules distribution.
8. Creates `artifacts/integrations/modules/<id>.tar.gz` and verifies its members.
9. Optionally copies modules into the flat module output directory.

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
