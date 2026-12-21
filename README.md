# A346EDYG1

Samsung SM-A346E (Galaxy A34 5G, MediaTek MT6877) kernel source for release
A346EXXSADYG1, based on Linux 6.6.50, with a host-clang build driver.

## Source tree

`src/` holds the source as released by Samsung with the A346EXXSADYG1 update
applied. See `docs/sources.md` for the download location and checksums.

    src/kernel-6.6/      Linux kernel tree
    src/kernel/          device modules, Kleaf rules, configs
    src/vendor/          MediaTek vendor modules
    src/build_kernel.sh  Samsung build entry

## Building

`build.py` builds the kernel and modules with a host clang:

    ./build.py config
    ./build.py kernel     --jobs 4
    ./build.py modules    --jobs 4
    ./build.py devmodules --jobs 4
    ./build.py extmodules --jobs 4
    ./build.py dist

Or run all stages in order:

    ./build.py all --jobs 4

Build output goes to `out/` (default `out/<device>`), and `dist` collects the
boot image, `System.map`, symbol versions and kernel modules.

Requirements: clang and ld.lld, make, Python 3.10 or later, and about 20 GB
of free disk space. Options, exit codes and CI notes are in
`docs/building.md`; known issues are in `docs/known-issues.md`.

## License

Samsung's sources under `src/` are licensed under GPL-2.0. `build.py` and
the files outside `src/` are licensed under GPL-3.0; see `LICENSE`.
