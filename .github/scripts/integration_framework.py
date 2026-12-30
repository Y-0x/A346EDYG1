#!/usr/bin/env python3
"""Generic declarative command-based integration framework."""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

INTEGRATION_DIR = Path("config/integrations")
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SYMBOL_RE = re.compile(r"^CONFIG_[A-Za-z0-9_]+$")
SAFE_NAME = re.compile(r"[^A-Za-z0-9]+")
TOP_KEYS = {
    "id",
    "name",
    "description",
    "enabled_by_default",
    "default_variant",
    "kernel_root",
    "required_paths",
    "commands",
    "config",
    "module_paths",
    "variants",
}
VARIANT_KEYS = {
    "id",
    "name",
    "description",
    "commands",
    "config",
    "module_paths",
}


class IntegrationError(Exception):
    pass


@dataclass(frozen=True)
class Variant:
    id: str
    name: str
    description: str
    commands: tuple[str, ...]
    config: dict[str, str]
    module_paths: tuple[str, ...]


@dataclass(frozen=True)
class Integration:
    id: str
    name: str
    description: str
    enabled_by_default: bool
    default_variant: str | None
    kernel_root: str
    required_paths: tuple[str, ...]
    commands: tuple[str, ...]
    config: dict[str, str]
    module_paths: tuple[str, ...]
    variants: tuple[Variant, ...]
    file: Path

    def variant(self, variant_id: str | None) -> Variant | None:
        if variant_id is None:
            return None
        for variant in self.variants:
            if variant.id == variant_id:
                return variant
        raise IntegrationError(f"{self.id}: unknown variant {variant_id}")


def expect_str(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise IntegrationError(f"{where} must be a non-empty string")
    return value.strip()


def expect_bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise IntegrationError(f"{where} must be a boolean")
    return value


def expect_list(value: object, where: str) -> list[object]:
    if not isinstance(value, list):
        raise IntegrationError(f"{where} must be an array")
    return value


def expect_table(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise IntegrationError(f"{where} must be a table")
    return value


def safe_rel_path(value: object, where: str) -> str:
    text = expect_str(value, where).replace("\\", "/")
    if text.startswith("/") or "\x00" in text:
        raise IntegrationError(f"{where}: unsafe absolute path: {text}")
    parts = text.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise IntegrationError(f"{where}: unsafe path component: {text}")
    return "/".join(parts)


def resolve_under(base: Path, relative: str, where: str) -> Path:
    base_resolved = base.resolve()
    target = base_resolved.joinpath(*relative.split("/"))
    resolved = target.resolve(strict=False)
    if not resolved.is_relative_to(base_resolved):
        raise IntegrationError(f"{where}: path escapes allowed root: {relative}")
    return target


def parse_commands(value: object, where: str) -> tuple[str, ...]:
    items = expect_list(value, where)
    commands = []
    for index, item in enumerate(items):
        if not isinstance(item, str) or not item.strip():
            raise IntegrationError(f"{where}[{index}] must be a non-empty string")
        commands.append(item)
    return tuple(commands)


def parse_config_table(value: object, where: str) -> dict[str, str]:
    table = expect_table(value, where)
    config: dict[str, str] = {}
    for symbol, raw in table.items():
        if not isinstance(symbol, str) or not SYMBOL_RE.match(symbol):
            raise IntegrationError(f"{where}: invalid config symbol {symbol!r}")
        if isinstance(raw, bool) or not isinstance(raw, (str, int)):
            raise IntegrationError(f"{where}.{symbol}: invalid config value")
        text = str(raw).strip()
        if not text or "\n" in text or "\r" in text:
            raise IntegrationError(f"{where}.{symbol}: invalid config value")
        config[symbol] = text
    return config


def parse_paths(value: object, where: str) -> tuple[str, ...]:
    return tuple(
        safe_rel_path(item, f"{where}[{index}]")
        for index, item in enumerate(expect_list(value, where))
    )


def load_integration_file(path: Path) -> Integration:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise IntegrationError(f"{path}: invalid TOML: {exc}") from exc
    extra = set(data) - TOP_KEYS
    if extra:
        raise IntegrationError(f"{path}: unknown keys {sorted(extra)}")
    identifier = expect_str(data.get("id"), f"{path}.id")
    if not SAFE_ID.match(identifier):
        raise IntegrationError(f"{path}.id: invalid integration id")
    name = expect_str(data.get("name"), f"{path}.name")
    description = str(data.get("description", "")).strip()
    enabled_by_default = expect_bool(
        data.get("enabled_by_default", True), f"{path}.enabled_by_default"
    )
    kernel_root = safe_rel_path(data.get("kernel_root"), f"{path}.kernel_root")
    required_paths = parse_paths(data.get("required_paths", []), f"{path}.required_paths")
    commands = parse_commands(data.get("commands", []), f"{path}.commands")
    config = parse_config_table(data.get("config", {}), f"{path}.config")
    module_paths = parse_paths(data.get("module_paths", []), f"{path}.module_paths")
    raw_variants = data.get("variants", [])
    if not isinstance(raw_variants, list):
        raise IntegrationError(f"{path}.variants must be an array")
    variants: list[Variant] = []
    variant_ids: set[str] = set()
    variant_names: set[str] = set()
    for index, raw in enumerate(raw_variants):
        loc = f"{path}.variants[{index}]"
        table = expect_table(raw, loc)
        extra = set(table) - VARIANT_KEYS
        if extra:
            raise IntegrationError(f"{loc}: unknown keys {sorted(extra)}")
        vid = expect_str(table.get("id"), f"{loc}.id")
        if not SAFE_ID.match(vid):
            raise IntegrationError(f"{loc}.id: invalid variant id")
        if vid in variant_ids:
            raise IntegrationError(f"{loc}.id: duplicate variant id {vid}")
        vname = expect_str(table.get("name"), f"{loc}.name")
        if vname.lower() in variant_names:
            raise IntegrationError(f"{loc}.name: duplicate variant name {vname}")
        vdesc = str(table.get("description", "")).strip()
        vcommands = (
            parse_commands(table["commands"], f"{loc}.commands")
            if "commands" in table
            else commands
        )
        vconfig = copy.deepcopy(config)
        if "config" in table:
            vconfig.update(parse_config_table(table["config"], f"{loc}.config"))
        vmodule_paths = (
            parse_paths(table["module_paths"], f"{loc}.module_paths")
            if "module_paths" in table
            else module_paths
        )
        variants.append(
            Variant(vid, vname, vdesc, vcommands, vconfig, vmodule_paths)
        )
        variant_ids.add(vid)
        variant_names.add(vname.lower())
    if variants:
        default_variant = str(data.get("default_variant", variants[0].id))
        if default_variant not in variant_ids:
            raise IntegrationError(
                f"{path}.default_variant: unknown variant {default_variant}"
            )
    else:
        if "default_variant" in data:
            raise IntegrationError(f"{path}: default_variant requires variants")
        default_variant = None
    return Integration(
        id=identifier,
        name=name,
        description=description,
        enabled_by_default=enabled_by_default,
        default_variant=default_variant,
        kernel_root=kernel_root,
        required_paths=required_paths,
        commands=commands,
        config=config,
        module_paths=module_paths,
        variants=tuple(variants),
        file=path,
    )


def discover_integrations(root: Path) -> list[Integration]:
    directory = root / INTEGRATION_DIR
    if not directory.is_dir():
        return []
    integrations: list[Integration] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.toml")):
        integration = load_integration_file(path)
        if integration.id in seen:
            raise IntegrationError(f"duplicate integration id: {integration.id}")
        seen.add(integration.id)
        integrations.append(integration)
    return sorted(integrations, key=lambda item: item.id)


def slug_for(text: str) -> str:
    slug = SAFE_NAME.sub("_", text.lower()).strip("_")
    return slug or "integration"


def integration_input_id(integration_id: str) -> str:
    return f"config_{slug_for(integration_id)}"


def integration_overlay_name(integration_id: str) -> str:
    return f"integration-{slug_for(integration_id)}.config"


def validate_unique_input_ids(
    profile_ids: Sequence[str], integrations: Sequence[Integration]
) -> None:
    seen: set[str] = set()
    for identifier in profile_ids:
        if identifier in seen:
            raise IntegrationError(f"duplicate workflow input id: {identifier}")
        seen.add(identifier)
    for integration in integrations:
        identifier = integration_input_id(integration.id)
        if identifier in seen:
            raise IntegrationError(f"duplicate workflow input id: {identifier}")
        seen.add(identifier)


def resolve_selection(
    integration: Integration, flags: dict[str, object]
) -> tuple[bool, Variant | None]:
    identifier = integration_input_id(integration.id)
    value = flags.get(identifier, ...)
    if value is ... or value is None:
        if integration.variants:
            if not integration.enabled_by_default:
                return False, None
            return True, integration.variant(integration.default_variant)
        return integration.enabled_by_default, None
    if isinstance(value, bool):
        if not value:
            return False, None
        if integration.variants:
            return True, integration.variant(integration.default_variant)
        return True, None
    if isinstance(value, str):
        lower = value.strip().lower()
        if lower in {"", "disabled", "none", "off", "false", "0"}:
            return False, None
        if integration.variants:
            for variant in integration.variants:
                if lower in {variant.id.lower(), variant.name.lower()}:
                    return True, variant
            raise IntegrationError(
                f"{integration.id}: unknown variant selection {value!r}"
            )
        if lower in {"true", "on", "yes", "1", integration.id.lower(), integration.name.lower()}:
            return True, None
        raise IntegrationError(
            f"{integration.id}: invalid boolean selection {value!r}"
        )
    raise IntegrationError(
        f"{integration.id}: unsupported selection value for {identifier}"
    )


def resolve_selected(
    integrations: Sequence[Integration], flags: dict[str, object]
) -> list[tuple[Integration, Variant | None]]:
    selected: list[tuple[Integration, Variant | None]] = []
    for integration in integrations:
        is_selected, variant = resolve_selection(integration, flags)
        if is_selected:
            selected.append((integration, variant))
    return selected


def selected_properties(
    integration: Integration, variant: Variant | None
) -> tuple[tuple[str, ...], dict[str, str], tuple[str, ...]]:
    if variant is None:
        return (
            integration.commands,
            copy.deepcopy(integration.config),
            integration.module_paths,
        )
    return (
        variant.commands,
        copy.deepcopy(variant.config),
        variant.module_paths,
    )


def snapshot_tree(root: Path) -> tuple[set[str], dict[str, tuple[int, int]]]:
    dirs: set[str] = set()
    files: dict[str, tuple[int, int]] = {}

    def onerror(error: OSError) -> None:
        raise IntegrationError(f"cannot inspect {error.filename}: {error}") from error

    for dirpath, _dirnames, filenames in os.walk(root, onerror=onerror):
        base = Path(dirpath)
        rel = base.relative_to(root)
        if rel.parts:
            dirs.add(rel.as_posix())
        for name in filenames:
            path = base / name
            stat = path.stat()
            files[(rel / name).as_posix()] = (stat.st_mtime_ns, stat.st_size)
    return dirs, files


def integration_digest(root: Path) -> dict[str, str]:
    directory = root / INTEGRATION_DIR
    if not directory.is_dir():
        return {}
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(directory.glob("*.toml"))
    }


def execute_commands(
    integration: Integration,
    variant: Variant | None,
    root: Path,
    kernel_root: Path,
    commands: Sequence[str],
    env_file: Path,
) -> None:
    label = integration.id + (f"/{variant.id}" if variant else "")
    env = os.environ.copy()
    env.update(
        {
            "REPO_ROOT": str(root),
            "KERNEL_ROOT": str(kernel_root),
            "INTEGRATION_ID": integration.id,
            "INTEGRATION_NAME": integration.name,
            "INTEGRATION_VARIANT": variant.id if variant else "",
            "INTEGRATION_ENV_FILE": str(env_file),
        }
    )
    total = len(commands)
    for index, command in enumerate(commands, 1):
        print(f"[{label}] command {index}/{total}")
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", command],
            cwd=kernel_root,
            env=env,
        )
        if proc.returncode != 0:
            raise IntegrationError(
                f"{label}: command {index}/{total} failed with exit code "
                f"{proc.returncode}"
            )


def write_artifacts(
    root: Path, artifact_dir: Path, entries: list[dict[str, object]]
) -> None:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "metadata.json").write_text(
        json.dumps({"integrations": entries}, indent=2) + "\n",
        encoding="utf-8",
    )
    lines = ["## Integrations", ""]
    if not entries:
        lines.append("- none")
    for entry in entries:
        if not entry.get("selected"):
            lines.append(f"- `{entry['id']}` (`{entry['name']}`): disabled")
            continue
        variant = entry.get("variant") or {}
        variant_text = (
            f"{variant.get('name')} (`{variant.get('id')}`)" if variant else "default"
        )
        lines.append(
            f"- `{entry['id']}` (`{entry['name']}`): "
            f"variant {variant_text}, status `{entry.get('status')}`"
        )
    (artifact_dir / "release-notes.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def apply_integrations(
    root: Path, flags: dict[str, object], artifact_dir: Path
) -> list[dict[str, object]]:
    root = root.resolve()
    integrations = discover_integrations(root)
    selected = resolve_selected(integrations, flags)
    selected_map = {item.id: (item, variant) for item, variant in selected}
    definitions_before = integration_digest(root)
    artifact_root = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    env_dir = artifact_root / "env"
    shutil.rmtree(env_dir, ignore_errors=True)
    env_dir.mkdir(parents=True, exist_ok=True)
    build_env = artifact_root / "build.env"
    if build_env.exists():
        build_env.unlink()
    env_chunks: list[str] = []
    entries: list[dict[str, object]] = []
    for integration in integrations:
        if integration.id not in selected_map:
            entries.append(
                {
                    "id": integration.id,
                    "name": integration.name,
                    "selected": False,
                    "variant": None,
                    "status": "disabled",
                }
            )
            continue
        _integration, variant = selected_map[integration.id]
        commands, config, module_paths = selected_properties(
            integration, variant
        )
        kernel_root = resolve_under(root, integration.kernel_root, "kernel_root")
        if not kernel_root.is_dir():
            raise IntegrationError(
                f"{integration.id}: missing kernel_root {integration.kernel_root}"
            )
        for rel in integration.required_paths:
            path = resolve_under(
                kernel_root, rel, f"{integration.id}.required_paths"
            )
            if not path.exists():
                raise IntegrationError(f"{integration.id}: required path missing: {rel}")
        entry: dict[str, object] = {
            "id": integration.id,
            "name": integration.name,
            "description": integration.description,
            "selected": True,
            "variant": (
                {"id": variant.id, "name": variant.name, "description": variant.description}
                if variant
                else None
            ),
            "kernel_root": integration.kernel_root,
            "config": config,
            "commands": len(commands),
            "status": "pending",
        }
        env_file = env_dir / f"{integration.id}.env"
        before_dirs, before_files = snapshot_tree(kernel_root)
        try:
            execute_commands(integration, variant, root, kernel_root, commands, env_file)
        except Exception:
            entry["status"] = "failed"
            entries.append(entry)
            write_artifacts(root, artifact_dir, entries)
            raise
        if env_file.is_file():
            text = env_file.read_text(encoding="utf-8")
            if text:
                env_chunks.append(text if text.endswith("\n") else text + "\n")
        after_dirs, after_files = snapshot_tree(kernel_root)
        new_dirs = sorted(after_dirs - before_dirs)
        derived_roots: list[str] = []
        for directory in new_dirs:
            if any(directory == root_dir or directory.startswith(root_dir + "/") for root_dir in derived_roots):
                continue
            derived_roots.append(directory)
        roots = list(module_paths) if module_paths else derived_roots
        prebuilt = sorted(
            path
            for path, meta in after_files.items()
            if path.endswith(".ko") and before_files.get(path) != meta
        )
        entry["module_paths"] = roots
        entry["prebuilt_modules"] = prebuilt
        entry["status"] = "applied"
        entries.append(entry)
    if integration_digest(root) != definitions_before:
        raise IntegrationError(
            "integration commands modified config/integrations definitions"
        )
    entries.sort(key=lambda item: str(item["id"]))
    if env_chunks:
        build_env.write_text("".join(env_chunks), encoding="utf-8")
    write_artifacts(root, artifact_dir, entries)
    if selected:
        print("integrations applied: " + ", ".join(item.id for item, _ in selected))
    else:
        print("integrations: none selected")
    return entries


def update_after_verify(
    root: Path, report: dict[str, object], artifact_dir: Path = Path("artifacts/integrations")
) -> list[str]:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    metadata_path = artifact_dir / "metadata.json"
    if not metadata_path.is_file():
        profiles = report.get("profiles", [])
        if any(isinstance(p, dict) and p.get("integration_id") for p in profiles):
            raise IntegrationError(
                "integration metadata missing; run the integration stage first"
            )
        return []
    try:
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntegrationError(f"invalid integration metadata: {exc}") from exc
    entries = data.get("integrations", [])
    if not isinstance(entries, list):
        raise IntegrationError("invalid integration metadata entry list")
    profiles = report.get("profiles", [])
    by_key = {}
    for profile in profiles:
        if isinstance(profile, dict) and profile.get("integration_id"):
            by_key[(profile.get("integration_id"), profile.get("variant_id"))] = profile
    failed: list[str] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("selected"):
            continue
        variant = entry.get("variant") or {}
        key = (entry.get("id"), variant.get("id"))
        profile = by_key.get(key)
        if profile is None:
            if not entry.get("config"):
                entry["final_config"] = {}
                entry["verification"] = {"results": [], "all_applied": True}
                entry["status"] = "verified"
                continue
            entry["status"] = "failed"
            entry["verification"] = {"error": "missing kernel config verification profile"}
            failed.append(f"{key[0]}:{key[1]}: missing verification profile")
            continue
        results = profile.get("results", [])
        entry["final_config"] = {
            item.get("symbol"): item.get("actual") for item in results
        }
        all_applied = all(item.get("status") == "applied" for item in results)
        entry["verification"] = {"results": results, "all_applied": all_applied}
        if all_applied:
            entry["status"] = "verified"
        else:
            entry["status"] = "failed"
            for item in results:
                if item.get("status") != "applied":
                    failed.append(
                        f"{key[0]}:{key[1]}:{item.get('symbol')}:{item.get('status')}"
                    )
        if not any(str(value) == "m" for value in entry["final_config"].values()):
            entry.pop("module_paths", None)
            entry.pop("prebuilt_modules", None)
    write_artifacts(root, artifact_dir, entries)
    return failed
def find_staging_archives(root: Path) -> list[Path]:
    base = root / "src/kernel/bazel-bin/kernel_device_modules-6.6"
    if not base.is_dir():
        return []
    return sorted(base.rglob("modules_staging_dir*.tar.gz"))


def load_installed_modules(
    root: Path,
) -> tuple[dict[str, tuple[Path, str]], dict[str, set[str]]]:
    modules: dict[str, tuple[Path, str]] = {}
    deps: dict[str, set[str]] = {}
    archives = find_staging_archives(root)
    for archive in archives:
        try:
            with tarfile.open(archive) as tar:
                names = tar.getnames()
                order_members = [
                    name
                    for name in names
                    if name.endswith("/modules.order")
                    and "/lib/modules/" in "/" + name
                ]
                if not order_members:
                    continue
                order_member = sorted(order_members)[0]
                prefix = order_member[: -len("/modules.order")]
                order_file = tar.extractfile(order_member)
                if order_file is None:
                    continue
                order_text = order_file.read().decode("utf-8", errors="replace")
                dep_member = prefix + "/modules.dep"
                dep_paths: set[str] = set()
                if dep_member in names:
                    dep_file = tar.extractfile(dep_member)
                    if dep_file is not None:
                        for line in dep_file.read().decode(
                            "utf-8", errors="replace"
                        ).splitlines():
                            if ":" in line:
                                dep_paths.add(line.split(":", 1)[0].strip())
                name_set = set(names)
                for line in order_text.splitlines():
                    entry = line.strip()
                    if not entry.endswith(".ko"):
                        continue
                    if entry.startswith("kernel/"):
                        module_rel = entry[len("kernel/"):]
                        member = prefix + "/" + entry
                    else:
                        module_rel = entry
                        member = prefix + "/kernel/" + entry
                    if member not in name_set:
                        raise IntegrationError(
                            f"staging archive {archive} lists {entry} but has no {member}"
                        )
                    if dep_paths and entry not in dep_paths and member[len(prefix):].lstrip("/") not in dep_paths:
                        raise IntegrationError(
                            f"modules.dep in {archive} does not list {entry}"
                        )
                    modules.setdefault(module_rel, (archive, member))
                    deps.setdefault(module_rel, dep_paths)
        except (OSError, tarfile.TarError) as exc:
            raise IntegrationError(f"cannot read staging archive {archive}: {exc}") from exc
    return modules, deps


def matches_root(module_rel: str, owner_root: str) -> bool:
    root = owner_root.rstrip("/")
    if root.endswith(".ko"):
        return module_rel == root
    return module_rel == root or module_rel.startswith(root + "/")


def extract_member(archive: Path, member: str, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tarfile.open(archive) as tar:
            source = tar.extractfile(member)
            if source is None:
                raise IntegrationError(
                    f"cannot extract {member} from {archive}"
                )
            destination.write_bytes(source.read())
    except (OSError, tarfile.TarError) as exc:
        raise IntegrationError(f"cannot extract {member}: {exc}") from exc
    if not destination.is_file() or destination.stat().st_size == 0:
        raise IntegrationError(f"extracted module is empty: {destination}")


def make_module_archive(archive: Path, modules_dir: Path, module_list: list[str]) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tar:
        for rel in sorted(module_list):
            path = modules_dir / rel
            if not path.is_file() or path.stat().st_size == 0:
                raise IntegrationError(f"module missing before archive: {path}")
            info = tar.gettarinfo(str(path), arcname=rel)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            with path.open("rb") as fh:
                tar.addfile(info, fh)
    with tarfile.open(archive) as tar:
        names = sorted(tar.getnames())
    expected = sorted(module_list)
    if names != expected or not names:
        raise IntegrationError(
            f"archive verification failed for {archive}: {names} != {expected}"
        )


def package_modules(
    root: Path,
    modules_dir: Path,
    artifact_dir: Path,
    flat_dir: Path | None = None,
    flat_prefix: str = "",
) -> None:
    root = root.resolve()
    modules_dir = root / modules_dir if not modules_dir.is_absolute() else modules_dir
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    metadata_path = artifact_dir / "metadata.json"
    if not metadata_path.is_file():
        print("integration modules: no integration metadata")
        return
    try:
        data = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise IntegrationError(f"invalid integration metadata: {exc}") from exc
    entries = data.get("integrations", [])
    if not isinstance(entries, list):
        raise IntegrationError("invalid integration metadata entry list")
    selected_modules: list[dict[str, object]] = []
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("selected"):
            continue
        final_config = entry.get("final_config")
        if not isinstance(final_config, dict):
            raise IntegrationError(
                f"{entry.get('id')}: final kernel config is missing; run verification before module packaging"
            )
        if entry.get("status") != "verified":
            raise IntegrationError(
                f"{entry.get('id')}: integration verification failed or is incomplete"
            )
        if any(str(value) == "m" for value in final_config.values()):
            selected_modules.append(entry)
    if not selected_modules:
        print("integration modules: no integrations with final CONFIG_*=m")
        return
    installed, _deps = load_installed_modules(root)
    owners: dict[str, list[str]] = {}
    for entry in selected_modules:
        entry_id = str(entry["id"])
        for root_path in entry.get("module_paths", []):
            for module_rel in installed:
                if matches_root(module_rel, str(root_path)):
                    owners.setdefault(module_rel, []).append(entry_id)
    ambiguous = {m: ids for m, ids in owners.items() if len(set(ids)) > 1}
    if ambiguous:
        detail = ", ".join(
            f"{m} owned by {sorted(set(ids))}" for m, ids in sorted(ambiguous.items())
        )
        raise IntegrationError(f"ambiguous module ownership: {detail}")
    modules_dir.mkdir(parents=True, exist_ok=True)
    flat_dir = (
        root / flat_dir if flat_dir is not None and not flat_dir.is_absolute() else flat_dir
    )
    if flat_dir is not None:
        flat_dir.mkdir(parents=True, exist_ok=True)
    for entry in selected_modules:
        entry_id = str(entry["id"])
        owned = sorted(
            module_rel
            for module_rel in installed
            if owners.get(module_rel) == [entry_id]
        )
        owned_set = set(owned)
        prebuilt = [str(p) for p in entry.get("prebuilt_modules", [])]
        for rel in prebuilt:
            if rel not in owned_set:
                owned.append(rel)
                owned_set.add(rel)
        owned.sort()
        if not owned:
            raise IntegrationError(
                f"{entry_id}: final kernel config contains module symbols but no owned modules were found"
            )
        entry_kernel_root = root / str(entry.get("kernel_root", ""))
        for rel in owned:
            target = modules_dir / rel
            if rel in installed:
                if not target.is_file() or target.stat().st_size == 0:
                    archive, member = installed[rel]
                    extract_member(archive, member, target)
            else:
                source = entry_kernel_root / rel
                if not source.is_file() or source.stat().st_size == 0:
                    raise IntegrationError(
                        f"{entry_id}: prebuilt module missing: {rel}"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
            if not target.is_file() or target.stat().st_size == 0:
                raise IntegrationError(f"module missing in distribution: {target}")
            if flat_dir is not None:
                flat_target = flat_dir / f"{flat_prefix}{Path(rel).name}"
                if flat_target.exists() and flat_target.read_bytes() != target.read_bytes():
                    raise IntegrationError(
                        f"duplicate flat module output: {flat_target}"
                    )
                shutil.copy2(target, flat_target)
        archive = artifact_dir / "modules" / f"{entry_id}.tar.gz"
        make_module_archive(archive, modules_dir, owned)
        entry["packaged_modules"] = owned
        entry["module_archive"] = str(archive.relative_to(root))
        print(
            f"{entry_id}: packaged {len(owned)} module(s) to "
            f"{archive.relative_to(root)}"
        )
    write_artifacts(root, artifact_dir, entries)


def parse_inputs_json(raw: str | None) -> dict[str, object]:
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise IntegrationError(f"invalid inputs JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise IntegrationError("inputs JSON must be an object")
    return data


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("list", "apply", "package-modules"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--inputs-json", default="{}")
    parser.add_argument("--artifact-dir", default="artifacts/integrations")
    parser.add_argument("--modules-dir", default=None)
    parser.add_argument("--flat-dir", default=None)
    parser.add_argument("--flat-prefix", default="")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        if args.command == "list":
            for integration in discover_integrations(root):
                variants = ", ".join(
                    f"{v.name} ({v.id})" for v in integration.variants
                ) or "none"
                print(
                    f"{integration.id}: {integration.name}; variants: {variants}"
                )
            return 0
        if args.command == "apply":
            flags = parse_inputs_json(args.inputs_json)
            apply_integrations(root, flags, Path(args.artifact_dir))
            return 0
        if not args.modules_dir:
            raise IntegrationError("--modules-dir is required for package-modules")
        package_modules(
            root,
            Path(args.modules_dir),
            Path(args.artifact_dir),
            Path(args.flat_dir) if args.flat_dir else None,
            args.flat_prefix,
        )
        return 0
    except IntegrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

