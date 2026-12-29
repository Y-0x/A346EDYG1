# Custom kernel configuration

Write extra Kconfig symbols into `config/kernel.config`. The file is optional.
When it is missing, the build uses the existing defconfig and overlays.

Example:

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

## How it integrates

The repository builds with Kleaf/Bazel. The defconfig pipeline is:

1. `gki_defconfig`
2. `mediatek-bazel_defconfig`
3. the existing `DEFCONFIG_OVERLAYS`
4. `config/kernel.config` when present

The setup action copies `config/kernel.config` to
`src/kernel/kernel_device_modules-6.6/kernel/configs/custom.config` and adds
`custom.config` to `DEFCONFIG_OVERLAYS`. The Bazel `mgk_build_config` rule then
puts it in the existing `PRE_DEFCONFIG_CMDS` list. Kleaf runs
`merge_config.sh` and `olddefconfig`, so Kconfig dependency resolution happens
in the normal build path. The original defconfig and overlays are untouched.

## Verification

After the build, the verification step reads the final `.config` from the
Bazel output and writes:

- `artifacts/config/report.json`
- `artifacts/config/report.md`
- `artifacts/config/release-notes.md`

Each requested symbol gets a status:

- `applied`: the final value matches the requested value.
- `changed`: the symbol exists, but Kconfig resolution or another override
  changed the value.
- `unknown`: the symbol is absent from the final `.config` and may not exist in
  this kernel tree.

The report records the SHA-256 of `config/kernel.config`, requested values,
final values and failed symbols. A real build is required to verify the final
`.config`; the verification step fails if no resolved config is available.

## Local checks

```bash
python3 .github/scripts/kernel_config.py prepare --root .
python3 .github/scripts/kernel_config.py verify --root . --config path/to/.config
```
