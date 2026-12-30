#!/usr/bin/env python3
"""Discover, prepare and verify custom kernel configuration profiles."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Sequence

import integration_framework as ifw

CONFIG_DIR = Path("config")
KERNEL_CONFIGS = Path("src/kernel/kernel_device_modules-6.6/kernel/configs")
SYM_VALUE = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.+)$")
SYM_UNSET = re.compile(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$")
SAFE_NAME = re.compile(r"[^A-Za-z0-9]+")


class ConfigError(Exception):
    pass


def discover_profiles(root: Path) -> list[Path]:
    config_dir = root / CONFIG_DIR
    if not config_dir.is_dir():
        return []
    return sorted(config_dir.glob("*.config"))


def slug_for(path: Path) -> str:
    stem = path.stem.lower()
    slug = SAFE_NAME.sub("_", stem).strip("_")
    return slug or "profile"


def input_id_for(path: Path) -> str:
    return f"config_{slug_for(path)}"


def overlay_name_for(path: Path) -> str:
    return f"custom-{slug_for(path)}.config"


def parse_config(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    values: dict[str, str] = {}
    for lineno, raw in enumerate(lines, 1):
        line = raw.strip()
        if not line:
            continue
        unsetset = SYM_UNSET.match(line)
        if unsetset:
            symbol = unsetset.group(1)
            if symbol in values:
                raise ConfigError(f"{path}:{lineno}: duplicate symbol {symbol}")
            values[symbol] = "n"
            continue
        if line.startswith("#"):
            continue
        match = SYM_VALUE.match(line)
        if not match:
            raise ConfigError(f"{path}:{lineno}: invalid configuration line: {line}")
        symbol, value = match.group(1), match.group(2).strip()
        if not value:
            raise ConfigError(f"{path}:{lineno}: empty value for {symbol}")
        if symbol in values:
            raise ConfigError(f"{path}:{lineno}: duplicate symbol {symbol}")
        values[symbol] = value
    return values


def parse_input_flags(raw: str | None) -> dict[str, object]:
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid input flags JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError("input flags must be a JSON object")
    return data


def enabled_by_flags(path: Path, flags: dict[str, object]) -> bool:
    value = flags.get(input_id_for(path), True)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"false", "0", "no", "off"}
    return True


def cleanup_overlays(kernel_configs: Path) -> None:
    if not kernel_configs.is_dir():
        return
    for path in kernel_configs.glob("custom-*.config"):
        path.unlink(missing_ok=True)
    for path in kernel_configs.glob("custom.config"):
        path.unlink(missing_ok=True)
    for path in kernel_configs.glob("integration-*.config"):
        path.unlink(missing_ok=True)


def render_symbols(symbols: dict[str, object]) -> str:
    lines = []
    for symbol in sorted(symbols):
        value = str(symbols[symbol])
        if value == "n":
            lines.append(f"# {symbol} is not set")
        else:
            lines.append(f"{symbol}={value}")
    return "\n".join(lines) + ("\n" if lines else "")


def prepare(root: Path, artifact_dir: Path, input_flags: str | None = None) -> None:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    artifact_dir.mkdir(parents=True, exist_ok=True)
    overlay_file = artifact_dir / "overlay.txt"
    request_path = artifact_dir / "request.json"
    flags = parse_input_flags(input_flags)
    profiles = discover_profiles(root)
    integrations = ifw.discover_integrations(root)
    ifw.validate_unique_input_ids(
        [input_id_for(profile) for profile in profiles], integrations
    )
    selected_integrations = ifw.resolve_selected(integrations, flags)
    kernel_configs = root / KERNEL_CONFIGS
    cleanup_overlays(kernel_configs)
    seen_ids: set[str] = set()
    selected: list[dict[str, object]] = []
    overlay_names: list[str] = []
    for profile in profiles:
        identifier = input_id_for(profile)
        if identifier in seen_ids:
            raise ConfigError(f"duplicate config input id {identifier}")
        seen_ids.add(identifier)
        requested = parse_config(profile)
        if not enabled_by_flags(profile, flags):
            continue
        overlay_name = overlay_name_for(profile)
        target = kernel_configs / overlay_name
        target.parent.mkdir(parents=True, exist_ok=True)
        data = profile.read_bytes()
        if data and not data.endswith(b"\n"):
            data += b"\n"
        target.write_bytes(data)
        digest = hashlib.sha256(profile.read_bytes()).hexdigest()
        selected.append(
            {
                "name": profile.name,
                "source": str(profile.relative_to(root)),
                "sha256": digest,
                "requested": requested,
                "overlay": overlay_name,
            }
        )
        overlay_names.append(overlay_name)
    for integration, variant in selected_integrations:
        symbols = variant.config if variant else integration.config
        if not symbols:
            continue
        overlay_name = ifw.integration_overlay_name(integration.id)
        target = kernel_configs / overlay_name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(render_symbols(symbols), encoding="utf-8")
        digest = hashlib.sha256(integration.file.read_bytes()).hexdigest()
        selected.append(
            {
                "name": f"integration:{integration.id}:{variant.id if variant else 'default'}",
                "source": str(integration.file.relative_to(root)),
                "sha256": digest,
                "requested": symbols,
                "overlay": overlay_name,
                "integration_id": integration.id,
                "variant_id": variant.id if variant else None,
                "variant_name": variant.name if variant else None,
            }
        )
        overlay_names.append(overlay_name)
    overlay_file.write_text(" ".join(overlay_names), encoding="utf-8")
    request_path.write_text(
        json.dumps({"profiles": selected}, indent=2) + "\n",
        encoding="utf-8",
    )
    if selected:
        print(
            "custom kernel config: "
            + ", ".join(str(item["name"]) for item in selected)
        )
    else:
        print("custom kernel config: no enabled profiles")


def parse_resolved(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        raise ConfigError(f"cannot read resolved config {path}: {exc}") from exc
    for raw in lines:
        line = raw.strip()
        unsetset = SYM_UNSET.match(line)
        if unsetset:
            values[unsetset.group(1)] = "n"
            continue
        match = SYM_VALUE.match(line)
        if match:
            values[match.group(1)] = match.group(2).strip()
    return values


def find_config(root: Path) -> Path | None:
    bazel_bin = root / "src/kernel/bazel-bin/kernel_device_modules-6.6"
    candidates = sorted(bazel_bin.rglob(".config")) if bazel_bin.is_dir() else []
    if not candidates:
        return None
    preferred = [
        p
        for p in candidates
        if p.as_posix().endswith("_kernel_aarch64.user_config/out_dir/.config")
    ]
    return preferred[0] if preferred else candidates[0]


def status_for(requested: str, actual: str | None) -> tuple[str, str]:
    if actual is None:
        return (
            "unknown",
            "Symbol is not present in the final .config; it may not be defined in this kernel tree.",
        )
    if actual == requested:
        return "applied", ""
    return (
        "changed",
        "Kconfig dependency resolution or an existing override changed the value.",
    )


def verify(root: Path, artifact_dir: Path, config_path: Path | None = None) -> int:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    request_path = artifact_dir / "request.json"
    if not request_path.is_file():
        raise ConfigError(f"missing preparation metadata: {request_path}")
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"invalid preparation metadata: {exc}") from exc
    profiles = request.get("profiles", [])
    if not isinstance(profiles, list):
        raise ConfigError("invalid profile list in preparation metadata")
    report_path = artifact_dir / "report.json"
    markdown_path = artifact_dir / "report.md"
    notes_path = artifact_dir / "release-notes.md"
    report_profiles: list[dict[str, object]] = []
    notes = ["## Custom kernel configuration", ""]
    total = {"applied": 0, "changed": 0, "unknown": 0}
    failed_all: list[str] = []
    resolved = config_path or find_config(root)
    if profiles:
        if resolved is None or not resolved.is_file():
            raise ConfigError("no resolved kernel .config found; run the build first")
        actual = parse_resolved(resolved)
        resolved_rel = (
            str(resolved.relative_to(root))
            if resolved.is_relative_to(root)
            else str(resolved)
        )
        for profile in profiles:
            requested = profile.get("requested", {})
            if not isinstance(requested, dict):
                raise ConfigError("invalid requested symbol map")
            results = []
            enabled: list[str] = []
            disabled: list[str] = []
            failed: list[str] = []
            for symbol, wanted in requested.items():
                actual_value = actual.get(symbol)
                status, note = status_for(str(wanted), actual_value)
                results.append(
                    {
                        "symbol": symbol,
                        "requested": str(wanted),
                        "actual": actual_value,
                        "status": status,
                        "note": note,
                    }
                )
                if status == "applied":
                    if actual_value == "n":
                        disabled.append(symbol)
                    else:
                        enabled.append(symbol)
                else:
                    failed.append(symbol)
                    failed_all.append(f"{profile.get('name')}:{symbol}")
            report_profile = {
                "name": profile.get("name"),
                "source": profile.get("source"),
                "sha256": profile.get("sha256"),
                "overlay": profile.get("overlay"),
                "requested": requested,
                "results": results,
                "enabled": enabled,
                "disabled": disabled,
                "failed": failed,
            }
            for key in ("integration_id", "variant_id", "variant_name"):
                if key in profile:
                    report_profile[key] = profile[key]
            report_profiles.append(report_profile)
            total["applied"] += len(enabled) + len(disabled)
            total["changed"] += sum(
                1 for item in results if item["status"] == "changed"
            )
            total["unknown"] += sum(
                1 for item in results if item["status"] == "unknown"
            )
            notes.append(
                f"- `{profile.get('name')}`: `{profile.get('sha256')}`"
            )
        notes += [
            "",
            f"- Resolved config: `{resolved_rel}`",
            f"- Profiles: {len(profiles)}",
            f"- Applied: {total['applied']}",
            f"- Changed: {total['changed']}",
            f"- Unknown: {total['unknown']}",
            "",
        ]
    else:
        resolved_rel = None
        notes += ["- No enabled configuration profiles.", ""]
    if failed_all:
        notes += ["Failed symbols: " + ", ".join(f"`{item}`" for item in failed_all), ""]
    report = {
        "custom_config": bool(profiles),
        "profiles": report_profiles,
        "resolved_config": resolved_rel,
        "summary": total,
    }
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if resolved is not None and resolved.is_file():
        (artifact_dir / "config.gz").write_bytes(
            gzip.compress(resolved.read_bytes(), mtime=0)
        )
    lines = ["# Custom kernel configuration report", ""]
    if not profiles:
        lines += ["No enabled configuration profiles.", ""]
    else:
        lines += [
            f"- Resolved config: `{resolved_rel}`",
            f"- Applied: {total['applied']}",
            f"- Changed: {total['changed']}",
            f"- Unknown: {total['unknown']}",
            "",
        ]
        for profile in report_profiles:
            lines += [
                f"## {profile['name']}",
                "",
                f"- SHA-256: `{profile['sha256']}`",
                f"- Overlay: `{profile['overlay']}`",
                "",
                "| Symbol | Requested | Actual | Status |",
                "| --- | --- | --- | --- |",
            ]
            for item in profile["results"]:
                lines.append(
                    f"| {item['symbol']} | {item['requested']} | "
                    f"{item['actual'] if item['actual'] is not None else 'absent'} | "
                    f"{item['status']} |"
                )
            lines.append("")
        if failed_all:
            lines.append("Failed symbols: " + ", ".join(f"`{x}`" for x in failed_all))
            lines.append("")
    markdown_path.write_text("\n".join(lines), encoding="utf-8")
    notes_path.write_text("\n".join(notes) + "\n", encoding="utf-8")
    failed_integrations = ifw.update_after_verify(root, report)
    print(
        f"custom kernel config: {total['applied']} applied, "
        f"{total['changed']} changed, {total['unknown']} unknown "
        f"across {len(profiles)} profile(s)"
    )
    if failed_integrations:
        raise ConfigError(
            "integration verification failed: " + "; ".join(failed_integrations)
        )
    return 0


def compose_overlays(root: Path, artifact_dir: Path, base: str) -> str:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    overlay_file = artifact_dir / "overlay.txt"
    extra = overlay_file.read_text(encoding="utf-8").strip() if overlay_file.is_file() else ""
    parts = [part for part in base.split() if part]
    if extra:
        parts.extend(extra.split())
    return " ".join(parts)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "verify", "overlays"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--artifact-dir", default="artifacts/config")
    parser.add_argument("--config", default=None)
    parser.add_argument("--base", default="")
    parser.add_argument("--input-flags", default="")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    artifact_dir = Path(args.artifact_dir)
    try:
        if args.command == "prepare":
            prepare(root, artifact_dir, args.input_flags)
        elif args.command == "overlays":
            print(compose_overlays(root, artifact_dir, args.base))
        else:
            config_path = Path(args.config) if args.config else None
            if config_path is not None and not config_path.is_absolute():
                config_path = root / config_path
            verify(root, artifact_dir, config_path)
        return 0
    except (ConfigError, ifw.IntegrationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
