#!/usr/bin/env python3
"""Generic declarative integration and variant framework.

Integration definitions are TOML files under config/integrations/.
The framework validates and executes those definitions without
feature-specific logic.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

INTEGRATION_DIR = Path("config/integrations")
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
SYMBOL_RE = re.compile(r"^CONFIG_[A-Za-z0-9_]+$")
SAFE_NAME = re.compile(r"[^A-Za-z0-9]+")

MERGED_TABLES = ("source", "kernel_config", "validation", "metadata", "release", "options")
VARIANT_KEYS = {
    "source",
    "kernel_config",
    "operations",
    "required_paths",
    "dependencies",
    "validation",
    "metadata",
    "options",
    "release",
}
TOP_KEYS = {
    "schema",
    "id",
    "name",
    "description",
    "enabled_by_default",
    "default_variant",
    "kernel_root",
    "required_paths",
    "dependencies",
    "metadata",
    "options",
    "release",
    "source",
    "kernel_config",
    "operations",
    "validation",
    "variants",
}


class IntegrationError(Exception):
    pass


@dataclass(frozen=True)
class Variant:
    id: str
    name: str
    description: str
    config: dict[str, object]


@dataclass(frozen=True)
class Integration:
    id: str
    name: str
    description: str
    enabled_by_default: bool
    default_variant: str | None
    variants: tuple[Variant, ...]
    base: dict[str, object]
    file: Path

    def variant(self, variant_id: str | None) -> Variant | None:
        if variant_id is None:
            return None
        for variant in self.variants:
            if variant.id == variant_id:
                return variant
        raise IntegrationError(
            f"{self.id}: unknown variant {variant_id}"
        )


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


def json_value(value: object, where: str) -> object:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, list):
        return [json_value(item, where) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise IntegrationError(f"{where}: metadata keys must be strings")
            result[key] = json_value(item, f"{where}.{key}")
        return result
    raise IntegrationError(f"{where}: unsupported metadata value type")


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


def validate_url(value: object, where: str) -> str:
    url = expect_str(value, where)
    if url.startswith("-") or re.search(r"\s", url):
        raise IntegrationError(f"{where}: invalid source URL")
    if not re.match(r"^(https?|ssh|git|file)://", url) and not re.match(
        r"^[^@\s]+@[^:\s]+:.+$", url
    ):
        raise IntegrationError(f"{where}: unsupported source URL scheme")
    return url


def validate_source(source: object, where: str) -> None:
    table = expect_table(source, where)
    method = expect_str(table.get("method"), f"{where}.method")
    if method != "git":
        raise IntegrationError(f"{where}.method: unsupported method {method}")
    validate_url(table.get("url"), f"{where}.url")
    safe_rel_path(table.get("destination"), f"{where}.destination")
    ref_type = expect_str(table.get("ref_type"), f"{where}.ref_type")
    if ref_type not in {"branch", "tag", "commit", "latest_tag", "default_branch"}:
        raise IntegrationError(f"{where}.ref_type: unsupported value {ref_type}")
    if ref_type in {"branch", "tag"}:
        ref = expect_str(table.get("ref"), f"{where}.ref")
        if ref.startswith("-"):
            raise IntegrationError(f"{where}.ref: invalid reference")
    elif ref_type == "commit":
        ref = expect_str(table.get("ref"), f"{where}.ref")
        if not re.match(r"^[0-9a-fA-F]{7,40}$", ref):
            raise IntegrationError(f"{where}.ref: invalid commit id")
    elif ref_type == "latest_tag":
        pattern = expect_str(table.get("tag_regex"), f"{where}.tag_regex")
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise IntegrationError(f"{where}.tag_regex: {exc}") from exc
        if compiled.groups < 1:
            raise IntegrationError(
                f"{where}.tag_regex: needs at least one capture group"
            )


def validate_symbol_map(symbols: object, where: str) -> None:
    table = expect_table(symbols, where)
    for symbol, value in table.items():
        if not SYMBOL_RE.match(symbol):
            raise IntegrationError(f"{where}: invalid symbol {symbol}")
        text = expect_str(value, f"{where}.{symbol}")
        if "\n" in text or "\r" in text:
            raise IntegrationError(f"{where}.{symbol}: invalid newline")


def validate_operations(operations: object, where: str) -> None:
    items = expect_list(operations, where)
    for index, item in enumerate(items):
        loc = f"{where}[{index}]"
        table = expect_table(item, loc)
        op_type = expect_str(table.get("type"), f"{loc}.type")
        if op_type == "symlink":
            if set(table) != {"type", "path", "target"}:
                raise IntegrationError(
                    f"{loc}: symlink needs only type, path and target"
                )
            safe_rel_path(table.get("path"), f"{loc}.path")
            safe_rel_path(table.get("target"), f"{loc}.target")
        elif op_type == "ensure_line":
            allowed = {"type", "path", "line", "position", "before_last"}
            extra = set(table) - allowed
            if extra:
                raise IntegrationError(f"{loc}: unknown keys {sorted(extra)}")
            safe_rel_path(table.get("path"), f"{loc}.path")
            line = expect_str(table.get("line"), f"{loc}.line")
            if "\n" in line or "\r" in line:
                raise IntegrationError(f"{loc}.line: must be a single line")
            position = table.get("position", "end")
            if position not in {"end", "before_last"}:
                raise IntegrationError(f"{loc}.position: invalid value")
            if position == "before_last":
                marker = expect_str(table.get("before_last"), f"{loc}.before_last")
                if "\n" in marker or "\r" in marker:
                    raise IntegrationError(f"{loc}.before_last: must be one line")
            elif "before_last" in table:
                raise IntegrationError(
                    f"{loc}.before_last is only valid with position=before_last"
                )
        else:
            raise IntegrationError(f"{loc}.type: unsupported operation {op_type}")


def validate_validation(validation: object, where: str) -> None:
    table = expect_table(validation, where)
    allowed = {"required_paths", "kconfig_files", "kconfig_symbols"}
    extra = set(table) - allowed
    if extra:
        raise IntegrationError(f"{where}: unknown keys {sorted(extra)}")
    for key in ("required_paths", "kconfig_files"):
        if key in table:
            for index, path in enumerate(expect_list(table[key], f"{where}.{key}")):
                safe_rel_path(path, f"{where}.{key}[{index}]")
    if "kconfig_symbols" in table:
        for index, symbol in enumerate(
            expect_list(table["kconfig_symbols"], f"{where}.kconfig_symbols")
        ):
            text = expect_str(symbol, f"{where}.kconfig_symbols[{index}]")
            if not SYMBOL_RE.match(text):
                raise IntegrationError(
                    f"{where}.kconfig_symbols[{index}]: invalid symbol {text}"
                )


def validate_merged_config(config: dict[str, object], where: str) -> None:
    validate_source(config.get("source"), f"{where}.source")
    kernel_config = expect_table(config.get("kernel_config", {}), f"{where}.kernel_config")
    extra = set(kernel_config) - {"symbols"}
    if extra:
        raise IntegrationError(f"{where}.kernel_config: unknown keys {sorted(extra)}")
    validate_symbol_map(kernel_config.get("symbols", {}), f"{where}.kernel_config.symbols")
    validate_operations(config.get("operations", []), f"{where}.operations")
    for index, path in enumerate(expect_list(config.get("required_paths", []), f"{where}.required_paths")):
        safe_rel_path(path, f"{where}.required_paths[{index}]")
    deps = expect_list(config.get("dependencies", []), f"{where}.dependencies")
    for index, dep in enumerate(deps):
        text = expect_str(dep, f"{where}.dependencies[{index}]")
        if not SAFE_ID.match(text):
            raise IntegrationError(f"{where}.dependencies[{index}]: invalid id")
    metadata = expect_table(config.get("metadata", {}), f"{where}.metadata")
    json_value(metadata, f"{where}.metadata")
    options = expect_table(config.get("options", {}), f"{where}.options")
    json_value(options, f"{where}.options")
    release = expect_table(config.get("release", {}), f"{where}.release")
    for key, value in release.items():
        if key not in {"include_metadata", "include_notes"}:
            raise IntegrationError(f"{where}.release: unknown key {key}")
        expect_bool(value, f"{where}.release.{key}")
    validate_validation(config.get("validation", {}), f"{where}.validation")


def merge_config(base: dict[str, object], override: dict[str, object]) -> dict[str, object]:
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if key in MERGED_TABLES and isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = merge_config(merged[key], value)
        else:
            merged[key] = copy.deepcopy(value)
    return merged


def load_integration_file(root: Path, path: Path) -> Integration:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise IntegrationError(f"{path}: invalid TOML: {exc}") from exc
    extra = set(data) - TOP_KEYS
    if extra:
        raise IntegrationError(f"{path}: unknown keys {sorted(extra)}")
    schema = data.get("schema", 1)
    if schema != 1:
        raise IntegrationError(f"{path}: unsupported schema {schema}")
    identifier = expect_str(data.get("id"), f"{path}.id")
    if not SAFE_ID.match(identifier):
        raise IntegrationError(f"{path}.id: invalid integration id")
    name = expect_str(data.get("name"), f"{path}.name")
    description = str(data.get("description", "")).strip()
    enabled_by_default = expect_bool(
        data.get("enabled_by_default", True), f"{path}.enabled_by_default"
    )
    kernel_root = safe_rel_path(data.get("kernel_root"), f"{path}.kernel_root")
    base = {
        "kernel_root": kernel_root,
        "source": copy.deepcopy(data.get("source", {})),
        "kernel_config": copy.deepcopy(data.get("kernel_config", {})),
        "operations": copy.deepcopy(data.get("operations", [])),
        "required_paths": copy.deepcopy(data.get("required_paths", [])),
        "dependencies": copy.deepcopy(data.get("dependencies", [])),
        "metadata": copy.deepcopy(data.get("metadata", {})),
        "options": copy.deepcopy(data.get("options", {})),
        "release": copy.deepcopy(data.get("release", {})),
        "validation": copy.deepcopy(data.get("validation", {})),
    }
    raw_variants = data.get("variants", [])
    if not isinstance(raw_variants, list):
        raise IntegrationError(f"{path}.variants must be an array")
    variants: list[Variant] = []
    variant_ids: set[str] = set()
    variant_names: set[str] = set()
    for index, raw in enumerate(raw_variants):
        loc = f"{path}.variants[{index}]"
        table = expect_table(raw, loc)
        extra = set(table) - (VARIANT_KEYS | {"id", "name", "description"})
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
        variant_overrides = {key: table[key] for key in VARIANT_KEYS if key in table}
        merged = merge_config(base, variant_overrides)
        validate_merged_config(merged, loc)
        variants.append(Variant(vid, vname, vdesc, merged))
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
        validate_merged_config(base, str(path))
        default_variant = None
    return Integration(
        id=identifier,
        name=name,
        description=description,
        enabled_by_default=enabled_by_default,
        default_variant=default_variant,
        variants=tuple(variants),
        base=base,
        file=path,
    )


def discover_integrations(root: Path) -> list[Integration]:
    directory = root / INTEGRATION_DIR
    if not directory.is_dir():
        return []
    integrations: list[Integration] = []
    seen: set[str] = set()
    for path in sorted(directory.glob("*.toml")):
        integration = load_integration_file(root, path)
        if integration.id in seen:
            raise IntegrationError(f"duplicate integration id: {integration.id}")
        seen.add(integration.id)
        integrations.append(integration)
    known = {item.id for item in integrations}
    for integration in integrations:
        configs = [v.config for v in integration.variants] or [integration.base]
        for config in configs:
            for dep in config.get("dependencies", []):
                if dep == integration.id:
                    raise IntegrationError(
                        f"{integration.id}: dependency cannot reference itself"
                    )
                if dep not in known:
                    raise IntegrationError(
                        f"{integration.id}: unknown dependency {dep}"
                    )
    return sorted(integrations, key=lambda item: item.id)


def slug_for(text: str) -> str:
    slug = SAFE_NAME.sub("_", text.lower()).strip("_")
    return slug or "integration"


def integration_input_id(integration_id: str) -> str:
    return f"config_{slug_for(integration_id)}"


def integration_overlay_name(integration_id: str) -> str:
    return f"integration-{slug_for(integration_id)}.config"


def validate_unique_input_ids(profile_ids: Sequence[str], integrations: Sequence[Integration]) -> None:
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


def resolve_integration_selection(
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


def resolve_selected_integrations(
    integrations: Sequence[Integration], flags: dict[str, object]
) -> list[tuple[Integration, Variant | None]]:
    selected: list[tuple[Integration, Variant | None]] = []
    selected_ids: set[str] = set()
    for integration in integrations:
        is_selected, variant = resolve_integration_selection(integration, flags)
        if is_selected:
            selected.append((integration, variant))
            selected_ids.add(integration.id)
    for integration, variant in selected:
        config = variant.config if variant else integration.base
        for dep in config.get("dependencies", []):
            if dep not in selected_ids:
                raise IntegrationError(
                    f"{integration.id}: required dependency {dep} is not selected"
                )
    return selected


def run_command(
    args: Sequence[str], cwd: Path | None = None, cwd_check: bool = True
) -> str:
    proc = subprocess.run(
        list(args), cwd=cwd, text=True, capture_output=True
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise IntegrationError(f"command failed: {' '.join(args)}: {detail}")
    return proc.stdout.strip()


def git_status_clean(root: Path, relative: str) -> bool:
    out = run_command(
        ["git", "status", "--porcelain", "--", relative], cwd=root
    )
    return out == ""


def parse_version_key(tag: str, pattern: str) -> tuple[int, ...]:
    compiled = re.compile(pattern)
    match = compiled.match(tag)
    if not match:
        raise IntegrationError(f"tag {tag!r} does not match {pattern!r}")
    groups = match.groups()
    if not groups or any(not group or not group.isdigit() for group in groups):
        raise IntegrationError(
            f"tag pattern {pattern!r} must capture numeric groups"
        )
    return tuple(int(group) for group in groups)


def resolve_source_reference(source: dict[str, object]) -> tuple[str, str]:
    ref_type = str(source["ref_type"])
    url = str(source["url"])
    if ref_type in {"branch", "tag"}:
        return ref_type, str(source["ref"])
    if ref_type == "commit":
        return ref_type, str(source["ref"])
    if ref_type == "latest_tag":
        pattern = str(source["tag_regex"])
        output = run_command(["git", "ls-remote", "--tags", "--refs", url])
        candidates: list[tuple[tuple[int, ...], str]] = []
        for line in output.splitlines():
            parts = line.split()
            if len(parts) != 2 or not parts[1].startswith("refs/tags/"):
                continue
            tag = parts[1][len("refs/tags/"):]
            try:
                key = parse_version_key(tag, pattern)
            except IntegrationError:
                continue
            candidates.append((key, tag))
        if not candidates:
            raise IntegrationError(
                f"no tag matching {pattern!r} in {url}"
            )
        candidates.sort()
        return ref_type, candidates[-1][1]
    if ref_type == "default_branch":
        output = run_command(["git", "ls-remote", "--symref", url, "HEAD"])
        for line in output.splitlines():
            match = re.match(r"^ref: refs/heads/(\S+)\s+HEAD$", line)
            if match:
                return ref_type, match.group(1)
        raise IntegrationError(f"cannot resolve default branch for {url}")
    raise IntegrationError(f"unsupported ref_type {ref_type}")


def clone_source(
    destination: Path,
    source: dict[str, object],
    resolved_ref: str,
) -> str:
    url = str(source["url"])
    ref_type = str(source["ref_type"])
    if destination.exists() or destination.is_symlink():
        raise IntegrationError(f"source destination already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    try:
        if ref_type == "commit":
            run_command(["git", "clone", "--no-checkout", url, str(destination)])
            run_command(
                ["git", "checkout", "--detach", resolved_ref], cwd=destination
            )
        else:
            run_command(
                [
                    "git",
                    "clone",
                    "--depth",
                    "1",
                    "--branch",
                    resolved_ref,
                    url,
                    str(destination),
                ]
            )
        actual = run_command(["git", "rev-parse", "HEAD"], cwd=destination)
    except Exception:
        if destination.exists():
            shutil.rmtree(destination)
        raise
    if ref_type == "commit":
        wanted = resolved_ref.lower()
        if not actual.lower().startswith(wanted):
            raise IntegrationError(
                f"commit mismatch: requested {resolved_ref}, got {actual}"
            )
    return actual
def validate_preconditions(kernel_root: Path, config: dict[str, object]) -> None:
    for index, rel in enumerate(config.get("required_paths", [])):
        path = resolve_under(
            kernel_root, str(rel), f"required_paths[{index}]"
        )
        if not path.exists():
            raise IntegrationError(f"required path missing: {rel}")
    source = expect_table(config.get("source"), "source")
    destination = resolve_under(
        kernel_root, str(source.get("destination")), "source.destination"
    )
    if destination.exists() or destination.is_symlink():
        raise IntegrationError(f"source destination already exists: {destination}")
    for index, op in enumerate(config.get("operations", [])):
        table = expect_table(op, f"operations[{index}]")
        path = resolve_under(kernel_root, str(table.get("path")), f"operations[{index}].path")
        if table["type"] == "symlink":
            if path.exists() or path.is_symlink():
                raise IntegrationError(f"integration already present: {table.get('path')}")
            if not path.parent.is_dir():
                raise IntegrationError(f"symlink parent missing: {table.get('path')}")
            target = resolve_under(
                kernel_root, str(table.get("target")), f"operations[{index}].target"
            )
            if target == path:
                raise IntegrationError("symlink path and target must differ")
        else:
            if not path.is_file():
                raise IntegrationError(f"operation file missing: {table.get('path')}")
            lines = path.read_text(encoding="utf-8").splitlines()
            line = str(table.get("line"))
            if line in [item.strip() for item in lines]:
                raise IntegrationError(
                    f"integration already present in {table.get('path')}: {line}"
                )
            position = table.get("position", "end")
            if position == "before_last":
                marker = str(table.get("before_last"))
                if not any(item.strip() == marker for item in lines):
                    raise IntegrationError(
                        f"marker {marker!r} not found in {table.get('path')}"
                    )


def apply_operation(kernel_root: Path, operation: dict[str, object]) -> dict[str, object]:
    op_type = str(operation["type"])
    rel_path = str(operation["path"])
    path = resolve_under(kernel_root, rel_path, "operation.path")
    if op_type == "symlink":
        rel_target = str(operation["target"])
        target = resolve_under(kernel_root, rel_target, "operation.target")
        if path.exists() or path.is_symlink():
            raise IntegrationError(f"integration already present: {rel_path}")
        if not target.exists():
            raise IntegrationError(f"symlink target missing: {rel_target}")
        relative = os.path.relpath(target, path.parent)
        path.symlink_to(relative, target_is_directory=target.is_dir())
        return {
            "type": "symlink",
            "path": rel_path,
            "target": rel_target,
            "status": "applied",
        }
    if op_type == "ensure_line":
        line = str(operation["line"])
        if not path.is_file():
            raise IntegrationError(f"operation file missing: {rel_path}")
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        if line in [item.strip() for item in lines]:
            raise IntegrationError(
                f"integration already present in {rel_path}: {line}"
            )
        position = operation.get("position", "end")
        if position == "end":
            if text and not text.endswith("\n"):
                text += "\n"
            text += line + "\n"
        else:
            marker = str(operation.get("before_last"))
            insert_at = None
            for index in range(len(lines) - 1, -1, -1):
                if lines[index].strip() == marker:
                    insert_at = index
                    break
            if insert_at is None:
                raise IntegrationError(f"marker {marker!r} not found in {rel_path}")
            lines.insert(insert_at, line)
            text = "\n".join(lines) + "\n"
        path.write_text(text, encoding="utf-8")
        return {
            "type": "ensure_line",
            "path": rel_path,
            "line": line,
            "position": position,
            "status": "applied",
        }
    raise IntegrationError(f"unsupported operation type: {op_type}")


def validate_postconditions(kernel_root: Path, config: dict[str, object]) -> dict[str, object]:
    validation = expect_table(config.get("validation", {}), "validation")
    required_ok: dict[str, bool] = {}
    for rel in validation.get("required_paths", []):
        path = resolve_under(kernel_root, str(rel), "validation.required_paths")
        if not path.exists():
            raise IntegrationError(f"post-integration path missing: {rel}")
        required_ok[str(rel)] = True
    files: list[Path] = []
    for rel in validation.get("kconfig_files", []):
        path = resolve_under(kernel_root, str(rel), "validation.kconfig_files")
        if not path.is_file():
            raise IntegrationError(f"Kconfig file missing: {rel}")
        files.append(path)
    symbols = []
    for symbol in validation.get("kconfig_symbols", []):
        name = str(symbol)
        if not SYMBOL_RE.match(name):
            raise IntegrationError(f"invalid validation symbol: {name}")
        kconfig_name = name[len("CONFIG_"):]
        pattern = re.compile(r"^\s*config\s+" + re.escape(kconfig_name) + r"\b", re.M)
        found = any(
            pattern.search(path.read_text(encoding="utf-8", errors="replace"))
            for path in files
        )
        if not found:
            raise IntegrationError(
                f"upstream Kconfig files do not declare {name}"
            )
        symbols.append(name)
    return {
        "required_paths": required_ok,
        "kconfig_files": [str(item.relative_to(kernel_root)) for item in files],
        "kconfig_symbols": symbols,
    }


def write_artifacts(
    root: Path, artifact_dir: Path, entries: list[dict[str, object]]
) -> None:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    artifact_dir.mkdir(parents=True, exist_ok=True)
    (artifact_dir / "metadata.json").write_text(
        json.dumps({"schema": 1, "integrations": entries}, indent=2) + "\n",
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
        source = entry.get("source") or {}
        commit = source.get("resolved_commit") or "unresolved"
        variant_text = f"{variant.get('name')} (`{variant.get('id')}`)" if variant else "default"
        lines.append(
            f"- `{entry['id']}` (`{entry['name']}`): "
            f"variant {variant_text}, status `{entry.get('status')}`, "
            f"commit `{commit}`"
        )
    (artifact_dir / "release-notes.md").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def base_entry(integration: Integration) -> dict[str, object]:
    return {
        "id": integration.id,
        "name": integration.name,
        "description": integration.description,
        "selected": False,
        "variant": None,
        "available_variants": [
            {"id": v.id, "name": v.name, "description": v.description}
            for v in integration.variants
        ],
        "source": None,
        "kernel_config": None,
        "operations": [],
        "validation": None,
        "metadata": copy.deepcopy(integration.base.get("metadata", {})),
        "status": "disabled",
    }


def selected_entry(
    integration: Integration,
    variant: Variant | None,
    config: dict[str, object],
) -> dict[str, object]:
    entry = base_entry(integration)
    entry.update(
        {
            "selected": True,
            "variant": (
                {"id": variant.id, "name": variant.name, "description": variant.description}
                if variant
                else None
            ),
            "kernel_config": copy.deepcopy(config.get("kernel_config", {})),
            "required_paths": copy.deepcopy(config.get("required_paths", [])),
            "dependencies": copy.deepcopy(config.get("dependencies", [])),
            "metadata": copy.deepcopy(config.get("metadata", {})),
            "options": copy.deepcopy(config.get("options", {})),
            "release": copy.deepcopy(config.get("release", {})),
            "status": "pending",
        }
    )
    return entry


def integrate(
    root: Path,
    flags: dict[str, object],
    artifact_dir: Path = Path("artifacts/integrations"),
) -> list[dict[str, object]]:
    root = root.resolve()
    integrations = discover_integrations(root)
    selected = resolve_selected_integrations(integrations, flags)
    selected_map = {integration.id: (integration, variant) for integration, variant in selected}
    entries = [base_entry(integration) for integration in integrations]
    entry_by_id = {str(entry["id"]): entry for entry in entries}
    for integration, variant in selected:
        entry = selected_entry(integration, variant, variant.config if variant else integration.base)
        entry_by_id[integration.id] = entry
        entries = [entry if item["id"] == integration.id else item for item in entries]
    entries.sort(key=lambda item: str(item["id"]))
    if not selected:
        write_artifacts(root, artifact_dir, entries)
        print("integrations: none selected")
        return entries
    checked_roots: set[str] = set()
    for integration, variant in selected:
        config = variant.config if variant else integration.base
        kernel_rel = str(config["kernel_root"])
        kernel_root = resolve_under(root, kernel_rel, "kernel_root")
        if not kernel_root.is_dir():
            raise IntegrationError(f"{integration.id}: missing kernel root {kernel_rel}")
        if kernel_rel not in checked_roots:
            if not git_status_clean(root, kernel_rel):
                raise IntegrationError(
                    f"{integration.id}: kernel source is not clean: {kernel_rel}"
                )
            checked_roots.add(kernel_rel)
        validate_preconditions(kernel_root, config)
    for integration, variant in selected:
        config = variant.config if variant else integration.base
        entry = entry_by_id[integration.id]
        kernel_root = resolve_under(root, str(config["kernel_root"]), "kernel_root")
        source = expect_table(config.get("source"), f"{integration.id}.source")
        try:
            ref_type, resolved_ref = resolve_source_reference(source)
            destination = resolve_under(
                kernel_root, str(source["destination"]), "source.destination"
            )
            resolved_commit = clone_source(destination, source, resolved_ref)
            operations = []
            for op in config.get("operations", []):
                operations.append(apply_operation(kernel_root, expect_table(op, "operation")))
            validation = validate_postconditions(kernel_root, config)
            entry["source"] = {
                "method": str(source["method"]),
                "url": str(source["url"]),
                "ref_type": ref_type,
                "requested_ref": resolved_ref,
                "resolved_ref": resolved_ref,
                "resolved_commit": resolved_commit,
            }
            entry["operations"] = operations
            entry["validation"] = validation
            entry["status"] = "integrated"
            print(
                f"{integration.id}: integrated {resolved_ref} ({resolved_commit})"
            )
        except Exception:
            entry["status"] = "failed"
            write_artifacts(root, artifact_dir, entries)
            raise
    write_artifacts(root, artifact_dir, entries)
    return entries


def update_after_verify(
    root: Path,
    report: dict[str, object],
    artifact_dir: Path = Path("artifacts/integrations"),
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
            symbols = (entry.get("kernel_config") or {}).get("symbols", {})
            if not symbols:
                entry["final_symbols"] = {}
                entry["verification"] = {"results": [], "all_applied": True}
                entry["status"] = "verified"
                continue
            entry["status"] = "failed"
            entry["verification"] = {"error": "missing kernel config verification profile"}
            failed.append(f"{key[0]}:{key[1]}: missing verification profile")
            continue
        results = profile.get("results", [])
        final_symbols = {
            item.get("symbol"): item.get("actual") for item in results
        }
        all_applied = all(item.get("status") == "applied" for item in results)
        entry["final_symbols"] = final_symbols
        entry["verification"] = {
            "results": results,
            "all_applied": all_applied,
        }
        if all_applied:
            entry["status"] = "verified"
        else:
            entry["status"] = "failed"
            for item in results:
                if item.get("status") != "applied":
                    failed.append(
                        f"{key[0]}:{key[1]}:{item.get('symbol')}:{item.get('status')}"
                    )
    write_artifacts(root, artifact_dir, entries)
    return failed


def resolve_all_sources(root: Path) -> list[dict[str, object]]:
    root = root.resolve()
    result = []
    for integration in discover_integrations(root):
        variants = integration.variants or (None,)
        for variant in variants:
            config = variant.config if variant else integration.base
            source = expect_table(config.get("source"), f"{integration.id}.source")
            ref_type, resolved = resolve_source_reference(source)
            result.append(
                {
                    "id": integration.id,
                    "name": integration.name,
                    "variant": variant.id if variant else None,
                    "url": source["url"],
                    "requested": {
                        "ref_type": ref_type,
                        "ref": resolved,
                    },
                }
            )
    return result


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
    parser.add_argument("command", choices=("list", "resolve", "integrate"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--inputs-json", default="{}")
    parser.add_argument("--artifact-dir", default="artifacts/integrations")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        if args.command == "list":
            for integration in discover_integrations(root):
                variants = ", ".join(
                    f"{v.name} ({v.id})" for v in integration.variants
                ) or "none"
                print(f"{integration.id}: {integration.name}; variants: {variants}")
            return 0
        if args.command == "resolve":
            print(json.dumps(resolve_all_sources(root), indent=2))
            return 0
        flags = parse_inputs_json(args.inputs_json)
        integrate(root, flags, Path(args.artifact_dir))
        return 0
    except IntegrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

