# A346EDYG1 kernel source and build

This repository contains the Samsung SM-A346E Galaxy A34 5G kernel source for release A346EXXSADYG1. `build.py` builds the kernel and modules with a host Clang toolchain, and `.github/` holds the Kleaf workflows that build and release the same outputs.

## Source layout

Samsung’s A346EXXSADYG1 release contains the code under `src/`. The tree has four top-level entries:

- **`src/kernel-6.6/`**: Linux 6.6.50 kernel tree
- **`src/kernel/`**: device modules, Kleaf rules, and configs
- **`src/vendor/`**: MediaTek vendor modules
- **`src/build_kernel.sh`**: Samsung’s Bazel entry script

Read [`docs/sources.md`](docs/sources.md) for the download location and checksums.

## Build the kernel

Run these build steps from the repository root with `build.py`. It needs Python 3.10 or later.

The stage commands build one part at a time and write output to `out/a34x`:

```bash
./build.py config
./build.py kernel     --jobs 4
./build.py modules    --jobs 4
./build.py devmodules --jobs 4
./build.py extmodules --jobs 4
./build.py dist
```

Run every stage in order with one command:

```bash
./build.py all --jobs 4
```

`dist/` collects the boot image, `System.map`, symbol versions, and kernel modules. For options and exit codes, read [`docs/building.md`](docs/building.md). For open issues, read [`docs/known-issues.md`](docs/known-issues.md).

## Build requirements

You’ll need Clang, `ld.lld`, `make`, Python 3.10 or later, and 20 GB of free disk space.

## Kernel patches

Add a `.patch` file under `patch/` and a matching `.conf` file under `config/`. The workflows discover them and expose patch selection inputs. Read [`docs/patches.md`](docs/patches.md). Add optional Kconfig profiles as `config/*.config` and integrations as `config/integrations/*.toml`. Workflows synchronize their controls automatically. Read [`docs/kernel-config.md`](docs/kernel-config.md) and [`docs/integrations.md`](docs/integrations.md).

## License terms

Samsung’s source under `src/` uses the GNU General Public License v2.0 (GPL-2.0). `build.py` and files outside `src/` use GPL-3.0; see [`LICENSE`](LICENSE).
