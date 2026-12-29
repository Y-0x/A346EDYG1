# Custom kernel configuration

Every `config/*.config` file is a configuration profile. The file is optional.
When no enabled profile exists, the build uses the existing defconfig and
overlays.

Example profile, `config/kernel.config`:

```conf
CONFIG_KVM=y
CONFIG_KVM_ARM_HOST=y
CONFIG_VHOST=y
CONFIG_VHOST_IOTLB=y
CONFIG_IKCONFIG=y
CONFIG_IKCONFIG_PROC=y
CONFIG_DEBUG_INFO=y

# CONFIG_EXAMPLE_FEATURE is not set
```

## Workflow controls

Each discovered profile gets a boolean control in the GitHub Actions "Run
workflow" form. The input names come from the file names:

```text
config_kernel       Enable Kernel configuration (kernel.config)
config_gaming       Enable Gaming configuration (gaming.config)
```

All controls default to `true`. A missing input also defaults to `true`.
Disabling one profile does not affect the others. The workflow passes the
dispatch inputs as JSON to the setup action; `kernel_config.py` reads only the
keys that match discovered profiles.

### GitHub Actions limitation

GitHub Actions does not generate `workflow_dispatch` inputs from repository
files at run time. The input fields are static YAML. This repository keeps the
discovery automatic by generating the input block in every workflow from
`config/*.config`:

```bash
python3 .github/scripts/sync_workflow_inputs.py sync --root .
```

Run this command after adding, renaming or removing a profile, then commit the
workflow changes. The generated section is marked `BEGIN generated config
profile inputs` and `END generated config profile inputs`. The control IDs,
descriptions and defaults are produced by the script; they are not written by
hand.

## How it integrates

The repository builds with Kleaf/Bazel. The defconfig pipeline is:

1. `gki_defconfig`
2. `mediatek-bazel_defconfig`
3. the existing `DEFCONFIG_OVERLAYS`
4. enabled `config/*.config` profiles in sorted file-name order

For each enabled profile, the setup action copies the file to
`src/kernel/kernel_device_modules-6.6/kernel/configs/custom-name.config` and
adds it to `DEFCONFIG_OVERLAYS`. The Bazel `mgk_build_config` rule places it in
the existing `PRE_DEFCONFIG_CMDS` list. Kleaf runs `merge_config.sh` and
`olddefconfig`, so dependency resolution stays in the normal build path. The
original defconfig and overlays are preserved.

Before copying enabled profiles, the setup removes all generated
`custom-*.config` and old `custom.config` overlays. Disabling a profile does not
leave a stale overlay from an earlier run.

## Verification and metadata

After the build, the verification step reads the final `.config` from the Bazel
output and writes:

- `artifacts/config/report.json`
- `artifacts/config/report.md`
- `artifacts/config/release-notes.md`

Metadata includes only enabled profiles. Each profile records its source file,
SHA-256, overlay name, requested symbols and result status.

Each requested symbol gets one status:

- `applied`: the final value matches the requested value.
- `changed`: the symbol exists, but Kconfig resolution or another override
  changed the value.
- `unknown`: the symbol is absent from the final `.config` and may not exist in
  this kernel tree.

The verification step fails if no resolved config is available.

## Local checks

```bash
python3 .github/scripts/sync_workflow_inputs.py sync --root .
python3 .github/scripts/kernel_config.py prepare --root .
python3 .github/scripts/kernel_config.py verify --root . --config path/to/.config
```

To prepare with selected profiles:

```bash
python3 .github/scripts/kernel_config.py prepare --root . \
  --input-flags '{"config_gaming": false}'
```
