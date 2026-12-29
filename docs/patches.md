# Kernel patches

The patch stage discovers patches from `patch/` and their configuration from
`config/`. The file names must match: `patch/name.patch` uses `config/name.conf`. The `config/` directory also holds the optional `kernel.config` file for custom Kconfig symbols.
Add a patch by adding both files. You do not edit the workflows.

## Configuration

Each `.conf` file uses quoted shell-like fields:

```conf
NAME="Example Patch"
DESCRIPTION="Adds an additional kernel feature."
TYPE="kernel"
RELEASE="yes"
COMMANDS="
make some-command
"
```

| Field | Values | Meaning |
| --- | --- | --- |
| `NAME` | text | Human-readable patch name. |
| `DESCRIPTION` | text | What the patch changes or provides. |
| `TYPE` | `kernel` or `module` | Kernel source patch or standalone module. |
| `RELEASE` | `yes` or `no` | Eligible for the release selection. |
| `COMMANDS` | shell commands | Run from the project root after applying the patch. |

`COMMANDS` runs from the project root with `bash -euo pipefail`. The following
environment variables are available:

- `PATCH_BASENAME`
- `PATCH_NAME`
- `PATCH_TYPE`
- `PATCH_RELEASE`
- `PATCH_OUTPUT_DIR`
- `PATCH_ROOT`
- `REPO_ROOT`

For a module patch, write the built module and any companion files into
`$PATCH_OUTPUT_DIR`. The stage packages them as
`artifacts/patch/kernel-module-dist/<basename>.tar.gz`. If the directory has no
`.ko` file, the stage looks for new or changed `.ko` files under the project
root. A module patch that produces no `.ko` file fails the build.

## Selection

All workflows accept the `patches` input. The `build.yml` release workflow also
accepts `release_patches`:

- `none`
- `all`
- comma-separated patch names, for example `0001-example,0002-module`

`patches` selects patches to apply before the kernel build. `release_patches`
selects applied patches with `RELEASE="yes"` to include in a release. Patches
with `RELEASE="no"` cannot be selected for release. A release selection that
names an unapplied patch fails.

Runtime patches are recorded in `.patch-state.json`. A patch that is already
applied fails the stage instead of being applied again.

## Local use

```bash
python3 .github/scripts/patch_manager.py list
python3 .github/scripts/patch_manager.py apply --patches all
python3 .github/scripts/patch_manager.py release --release-patches all
```

Use `--interactive` with `apply` or `release` to choose patches from a prompt in
a terminal.

## Release behavior

Release metadata is written to `artifacts/patch/release.json`. The file records
the patches applied in the build, the patches selected for release and the
module archives copied to `artifacts/patch/release-assets/`. Release notes get a
patch section from `artifacts/patch/release-notes.md`.

Standalone module archives stay in `kernel-module-dist`. They are not placed in
the kernel image package or `dist.tar.gz`.

Kernel patches change the compiled image when they are applied. Selecting or
clearing a kernel patch for release does not remove it from an image that was
already built with that patch.
