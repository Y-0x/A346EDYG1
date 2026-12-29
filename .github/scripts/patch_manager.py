#!/usr/bin/env python3
"""Discover, apply and release kernel patches."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

KEYS = {"NAME", "DESCRIPTION", "COMMANDS", "RELEASE", "TYPE"}
REQUIRED = ("NAME", "DESCRIPTION", "TYPE", "RELEASE")


class PatchError(Exception):
    pass


@dataclass(frozen=True)
class PatchSpec:
    basename: str
    patch_path: Path
    conf_path: Path
    name: str
    description: str
    commands: str
    release: bool
    kind: str


def parse_conf(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError as exc:
        raise PatchError(f"cannot read {path}: {exc}") from exc
    values: dict[str, str] = {}
    i = 0
    while i < len(lines):
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        match = re.match(r"^([A-Z][A-Z0-9_]*)=(.*)$", raw.rstrip("\n"))
        if not match:
            raise PatchError(f"{path}:{i + 1}: expected KEY=\"value\"")
        key, rest = match.group(1), match.group(2).strip()
        if key not in KEYS:
            raise PatchError(f"{path}:{i + 1}: unknown key {key}")
        if key in values:
            raise PatchError(f"{path}:{i + 1}: duplicate key {key}")
        if not rest.startswith('"'):
            raise PatchError(f"{path}:{i + 1}: {key} must be double quoted")
        buf: list[str] = []
        j = i
        segment = rest[1:]
        closed = False
        while True:
            k = 0
            while k < len(segment):
                ch = segment[k]
                if ch == "\\" and k + 1 < len(segment):
                    nxt = segment[k + 1]
                    if nxt in ('"', "\\"):
                        buf.append(nxt)
                    else:
                        buf.append(ch + nxt)
                    k += 2
                    continue
                if ch == '"':
                    trailing = segment[k + 1 :].strip()
                    if trailing and not trailing.startswith("#"):
                        raise PatchError(f"{path}:{j + 1}: text after closing quote")
                    closed = True
                    break
                buf.append(ch)
                k += 1
            if closed:
                break
            j += 1
            if j >= len(lines):
                raise PatchError(f"{path}:{i + 1}: unclosed quote for {key}")
            if not segment.endswith("\n"):
                buf.append("\n")
            segment = lines[j]
        values[key] = "".join(buf)
        i = j + 1
    for key in REQUIRED:
        if not values.get(key, "").strip():
            raise PatchError(f"{path}: missing or empty {key}")
    kind = values["TYPE"].strip()
    if kind not in ("kernel", "module"):
        raise PatchError(f"{path}: TYPE must be kernel or module")
    release_value = values["RELEASE"].strip()
    if release_value not in ("yes", "no"):
        raise PatchError(f"{path}: RELEASE must be yes or no")
    return {
        "NAME": values["NAME"].strip(),
        "DESCRIPTION": values["DESCRIPTION"].strip(),
        "COMMANDS": values.get("COMMANDS", ""),
        "RELEASE": release_value,
        "TYPE": kind,
    }


def discover_patches(root: Path) -> list[PatchSpec]:
    patch_dir = root / "patch"
    conf_dir = root / "config"
    if not patch_dir.is_dir():
        return []
    patch_files = sorted(patch_dir.glob("*.patch"))
    if not patch_files:
        return []
    if not conf_dir.is_dir():
        raise PatchError(f"missing configuration directory: {conf_dir}")
    confs = {p.stem: p for p in sorted(conf_dir.glob("*.conf"))}
    specs: list[PatchSpec] = []
    for patch_path in patch_files:
        conf_path = confs.get(patch_path.stem)
        if conf_path is None:
            raise PatchError(
                f"missing configuration: config/{patch_path.stem}.conf "
                f"for patch/{patch_path.name}"
            )
        if patch_path.stat().st_size == 0:
            raise PatchError(f"empty patch file: patch/{patch_path.name}")
        conf = parse_conf(conf_path)
        specs.append(
            PatchSpec(
                basename=patch_path.stem,
                patch_path=patch_path,
                conf_path=conf_path,
                name=conf["NAME"],
                description=conf["DESCRIPTION"],
                commands=conf["COMMANDS"],
                release=conf["RELEASE"] == "yes",
                kind=conf["TYPE"],
            )
        )
    known = {p.stem for p in patch_files}
    extra = sorted(set(confs) - known)
    if extra:
        raise PatchError(
            "configuration without a matching patch: "
            + ", ".join(f"config/{name}.conf" for name in extra)
        )
    return specs


def resolve_selection(
    specs: Sequence[PatchSpec], selection: str, eligible_only: bool = False
) -> list[PatchSpec]:
    raw = (selection or "none").strip()
    if not raw or raw.lower() == "none":
        return []
    if raw.lower() == "all":
        return [s for s in specs if not eligible_only or s.release]
    index: dict[str, PatchSpec] = {}
    for spec in specs:
        index[spec.basename] = spec
        index[f"{spec.basename}.patch"] = spec
    selected: list[PatchSpec] = []
    seen: set[str] = set()
    for name in (x.strip() for x in raw.split(",") if x.strip()):
        spec = index.get(name)
        if spec is None:
            raise PatchError(f"unknown patch: {name}")
        if eligible_only and not spec.release:
            raise PatchError(f"patch {spec.basename} is not eligible for release")
        if spec.basename not in seen:
            selected.append(spec)
            seen.add(spec.basename)
    return selected


def prompt_selection(specs: Sequence[PatchSpec], eligible_only: bool = False) -> list[PatchSpec]:
    for i, spec in enumerate(specs, 1):
        tag = "release" if spec.release else "no-release"
        print(f"{i:2d}. {spec.basename} [{spec.kind}/{tag}] {spec.name}")
        print(f"    {spec.description}")
    answer = input("Select patches (names, numbers, all, none): ").strip()
    if not answer or answer.lower() == "none":
        return []
    names: list[str] = []
    for item in answer.split(","):
        item = item.strip()
        if not item:
            continue
        if item.isdigit() and 1 <= int(item) <= len(specs):
            names.append(specs[int(item) - 1].basename)
        else:
            names.append(item)
    return resolve_selection(specs, ",".join(names), eligible_only=eligible_only)


def run_git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=root, text=True, capture_output=True
    )


def snapshot_kos(root: Path) -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    skip = {".git", "artifacts", "out", "dist", "logs", "src"}
    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        if rel.parts and rel.parts[0] in skip:
            dirnames[:] = []
            continue
        if rel.parts[:2] == ("src", "kernel") and len(rel.parts) > 2:
            # Only skip large prebuilt directories.
            if rel.parts[2] in {"prebuilts", "out"}:
                dirnames[:] = []
                continue
        for name in filenames:
            if name.endswith(".ko"):
                path = Path(dirpath) / name
                stat = path.stat()
                result[str(path.relative_to(root))] = (stat.st_mtime_ns, stat.st_size)
    return result


def snapshot_tree(root: Path, include_src: bool = False) -> dict[str, tuple[int, int]]:
    result: dict[str, tuple[int, int]] = {}
    skip = {".git", "artifacts", "out", "dist", "logs"}
    if not include_src:
        skip.add("src")
    for dirpath, dirnames, filenames in os.walk(root):
        rel = Path(dirpath).relative_to(root)
        if rel.parts and rel.parts[0] in skip:
            dirnames[:] = []
            continue
        if rel.parts[:2] == ("src", "kernel") and len(rel.parts) > 2:
            if rel.parts[2] in {"prebuilts", "out"}:
                dirnames[:] = []
                continue
        for name in filenames:
            if name.endswith(".ko"):
                path = Path(dirpath) / name
                stat = path.stat()
                result[str(path.relative_to(root))] = (stat.st_mtime_ns, stat.st_size)
    return result


def run_commands(spec: PatchSpec, root: Path, output_dir: Path) -> None:
    commands = spec.commands.strip()
    if not commands:
        return
    output_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.update(
        {
            "PATCH_BASENAME": spec.basename,
            "PATCH_NAME": spec.name,
            "PATCH_TYPE": spec.kind,
            "PATCH_RELEASE": "yes" if spec.release else "no",
            "PATCH_OUTPUT_DIR": str(output_dir),
            "PATCH_ROOT": str(root),
            "REPO_ROOT": str(root),
        }
    )
    proc = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", commands], cwd=root, env=env
    )
    if proc.returncode != 0:
        raise PatchError(
            f"commands for patch {spec.basename} failed with exit code "
            f"{proc.returncode}"
        )


def make_deterministic_tar(archive: Path, top: Path, name: str) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tar:
        for path in sorted(top.rglob("*")):
            if not path.is_file():
                continue
            arcname = f"{name}/{path.relative_to(top).as_posix()}"
            info = tar.gettarinfo(str(path), arcname=arcname)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            with path.open("rb") as fh:
                tar.addfile(info, fh)


def package_module(
    spec: PatchSpec,
    root: Path,
    artifact_dir: Path,
    output_dir: Path,
    before: dict[str, tuple[int, int]],
) -> tuple[Path, list[str]]:
    files: list[tuple[Path, str]] = []
    if output_dir.is_dir():
        for path in sorted(output_dir.rglob("*")):
            if path.is_file():
                files.append((path, path.relative_to(output_dir).as_posix()))
    if not any(dest.endswith(".ko") for _, dest in files):
        after = snapshot_tree(root)
        for rel, meta in after.items():
            if not rel.endswith(".ko"):
                continue
            if before.get(rel) == meta:
                continue
            files.append((root / rel, Path(rel).name))
    if not any(dest.endswith(".ko") for _, dest in files):
        raise PatchError(f"module patch {spec.basename} produced no .ko files")
    stage = artifact_dir / ".module-stage" / spec.basename
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)
    for path, rel in files:
        target = stage / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    archive = artifact_dir / "kernel-module-dist" / f"{spec.basename}.tar.gz"
    make_deterministic_tar(archive, stage, spec.basename)
    shutil.rmtree(stage)
    if not archive.is_file() or archive.stat().st_size == 0:
        raise PatchError(f"failed to create archive {archive}")
    return archive, sorted(dest for _, dest in files)


def apply_patches(
    root: Path,
    specs: Sequence[PatchSpec],
    selected: Sequence[PatchSpec],
    artifact_dir: Path,
    state_path: Path,
) -> list[dict[str, object]]:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    state_path = root / state_path if not state_path.is_absolute() else state_path
    needs_snapshot = any(spec.kind == "module" for spec in selected)
    before = snapshot_tree(root, include_src=True) if needs_snapshot else {}
    state_patches: list[dict[str, object]] = []
    state_modules: list[dict[str, object]] = []
    for spec in selected:
        rev = run_git(root, "apply", "--reverse", "--check", str(spec.patch_path))
        if rev.returncode == 0:
            raise PatchError(f"patch {spec.basename} is already applied")
        check = run_git(root, "apply", "--check", str(spec.patch_path))
        if check.returncode != 0:
            detail = (check.stderr or check.stdout).strip()
            raise PatchError(f"patch {spec.basename} cannot be applied: {detail}")
        applied = run_git(root, "apply", str(spec.patch_path))
        if applied.returncode != 0:
            detail = (applied.stderr or applied.stdout).strip()
            raise PatchError(f"patch {spec.basename} failed to apply: {detail}")
        print(f"applied {spec.basename}: {spec.name}")
        output_dir = artifact_dir / "patch-output" / spec.basename
        run_commands(spec, root, output_dir)
        digest = hashlib.sha256(spec.patch_path.read_bytes()).hexdigest()
        state_patches.append(
            {
                "basename": spec.basename,
                "name": spec.name,
                "description": spec.description,
                "type": spec.kind,
                "release": "yes" if spec.release else "no",
                "patch": str(spec.patch_path.relative_to(root)),
                "conf": str(spec.conf_path.relative_to(root)),
                "sha256": digest,
            }
        )
        if spec.kind == "module":
            archive, files = package_module(spec, root, artifact_dir, output_dir, before)
            state_modules.append(
                {
                    "basename": spec.basename,
                    "archive": str(archive.relative_to(root)),
                    "files": files,
                }
            )
            print(f"packaged {spec.basename}: {archive.relative_to(root)}")
    artifact_dir.mkdir(parents=True, exist_ok=True)
    state = {
        "version": 1,
        "patches": state_patches,
        "modules": state_modules,
    }
    state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return state_patches


def load_state(state_path: Path) -> dict[str, object]:
    if not state_path.is_file():
        raise PatchError(f"missing patch state: {state_path}; run apply first")
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise PatchError(f"invalid patch state {state_path}: {exc}") from exc
    if not isinstance(data, dict):
        raise PatchError(f"invalid patch state {state_path}")
    return data


def resolve_release_selection(
    records: Sequence[dict[str, object]], selection: str
) -> list[dict[str, object]]:
    raw = (selection or "none").strip()
    if not raw or raw.lower() == "none":
        return []
    if raw.lower() == "all":
        return [r for r in records if r.get("release") == "yes"]
    index = {str(r["basename"]): r for r in records}
    selected: list[dict[str, object]] = []
    seen: set[str] = set()
    for name in (x.strip() for x in raw.split(",") if x.strip()):
        base = name[:-6] if name.endswith(".patch") else name
        record = index.get(base)
        if record is None:
            raise PatchError(f"unknown or unapplied patch: {name}")
        if record.get("release") != "yes":
            raise PatchError(f"patch {base} is not eligible for release")
        if base not in seen:
            selected.append(record)
            seen.add(base)
    return selected


def write_release(
    root: Path,
    artifact_dir: Path,
    state_path: Path,
    release_selection: str,
) -> None:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    state_path = root / state_path if not state_path.is_absolute() else state_path
    state = load_state(state_path)
    records = state.get("patches", [])
    if not isinstance(records, list):
        raise PatchError(f"invalid patch state {state_path}")
    selected = resolve_release_selection(records, release_selection)
    selected_names = {str(r["basename"]) for r in selected}
    modules = {
        str(m["basename"]): m
        for m in state.get("modules", [])
        if isinstance(m, dict)
    }
    release_dir = artifact_dir / "release-assets"
    if release_dir.exists():
        shutil.rmtree(release_dir)
    release_dir.mkdir(parents=True)
    assets: list[str] = []
    for record in selected:
        if record.get("type") != "module":
            continue
        base = str(record["basename"])
        module = modules.get(base)
        if module is None:
            raise PatchError(f"module archive missing for patch {base}")
        archive = root / str(module["archive"])
        if not archive.is_file() or archive.stat().st_size == 0:
            raise PatchError(f"module archive missing or empty: {archive}")
        target = release_dir / archive.name
        shutil.copy2(archive, target)
        assets.append(str(target.relative_to(root)))
    build_records = [
        {
            "basename": str(r["basename"]),
            "name": str(r["name"]),
            "type": str(r["type"]),
            "release": str(r["release"]),
            "sha256": str(r.get("sha256", "")),
            "included_in_release": str(r["basename"]) in selected_names,
        }
        for r in records
        if isinstance(r, dict)
    ]
    metadata = {
        "build_patches": build_records,
        "release_patches": [
            str(r["basename"]) for r in selected
        ],
        "release_assets": assets,
    }
    (artifact_dir / "release.json").write_text(
        json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
    )
    lines = ["## Patches", "", "### Applied in build", ""]
    if records:
        for r in records:
            mark = "included in release" if str(r["basename"]) in selected_names else "not selected for release"
            lines.append(
                f"- `{r['basename']}`: **{r['name']}** "
                f"({r['type']}, {mark})"
            )
    else:
        lines.append("- none")
    lines += ["", "### Included in release", ""]
    if selected:
        for r in selected:
            lines.append(f"- `{r['basename']}`: **{r['name']}** ({r['type']})")
    else:
        lines.append("- none")
    (artifact_dir / "release-notes.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("release patches: " + (", ".join(sorted(selected_names)) or "none"))


def print_patches(specs: Sequence[PatchSpec]) -> None:
    if not specs:
        print("No patches found in patch/.")
        return
    print("Available patches:")
    for spec in specs:
        print(
            f"- {spec.basename}: {spec.name} "
            f"[type={spec.kind}, release={'yes' if spec.release else 'no'}]"
        )
        print(f"  {spec.description}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("list", "apply", "release"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--patches", default=None)
    parser.add_argument("--release-patches", default=None)
    parser.add_argument("--artifact-dir", default="artifacts/patch")
    parser.add_argument("--state", default=".patch-state.json")
    parser.add_argument("--interactive", action="store_true")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    artifact_dir = Path(args.artifact_dir)
    state_path = Path(args.state)
    try:
        if args.command == "list":
            print_patches(discover_patches(root))
            return 0
        if args.command == "apply":
            specs = discover_patches(root)
            print_patches(specs)
            if args.interactive and args.patches is None:
                selected = prompt_selection(specs)
            else:
                selected = resolve_selection(specs, args.patches or "none")
            apply_patches(root, specs, selected, artifact_dir, state_path)
            print("applied patches: " + (", ".join(s.basename for s in selected) or "none"))
            return 0
        state_path_abs = root / state_path if not state_path.is_absolute() else state_path
        state = load_state(state_path_abs)
        records = state.get("patches", [])
        if not isinstance(records, list):
            raise PatchError(f"invalid patch state {state_path}")
        if args.interactive and args.release_patches is None:
            specs = [
                PatchSpec(
                    basename=str(r["basename"]),
                    patch_path=root / str(r["patch"]),
                    conf_path=root / str(r["conf"]),
                    name=str(r["name"]),
                    description=str(r["description"]),
                    commands="",
                    release=str(r["release"]) == "yes",
                    kind=str(r["type"]),
                )
                for r in records
            ]
            chosen = prompt_selection(specs, eligible_only=True)
            selection = ",".join(s.basename for s in chosen)
        else:
            selection = args.release_patches or "none"
        write_release(root, artifact_dir, state_path, selection)
        return 0
    except PatchError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
