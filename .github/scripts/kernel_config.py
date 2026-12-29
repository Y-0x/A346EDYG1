#!/usr/bin/env python3
"""Prepare and verify custom kernel configuration."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Sequence

SOURCE = Path("config/kernel.config")
OVERLAY = Path("src/kernel/kernel_device_modules-6.6/kernel/configs/custom.config")
OVERLAY_NAME = "custom.config"
SYM_VALUE = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.+)$")
SYM_UNSET = re.compile(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$")


class ConfigError(Exception):
    pass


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


def prepare(root: Path, artifact_dir: Path) -> None:
    source = root / SOURCE
    generated = root / OVERLAY
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    artifact_dir.mkdir(parents=True, exist_ok=True)
    overlay_file = artifact_dir / "overlay.txt"
    request_path = artifact_dir / "request.json"
    if not source.is_file():
        generated.unlink(missing_ok=True)
        overlay_file.write_text("", encoding="utf-8")
        request_path.write_text(
            json.dumps(
                {"present": False, "source": str(SOURCE), "sha256": None, "requested": {}},
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        print("custom kernel config: not present")
        return
    requested = parse_config(source)
    generated.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, generated)
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    overlay_file.write_text(OVERLAY_NAME + "\n", encoding="utf-8")
    request_path.write_text(
        json.dumps(
            {
                "present": True,
                "source": str(SOURCE),
                "sha256": digest,
                "requested": requested,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(
        f"custom kernel config: {len(requested)} symbols, "
        f"overlay={OVERLAY_NAME}, sha256={digest}"
    )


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


def compose_overlays(root: Path, artifact_dir: Path, base: str) -> str:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    overlay_file = artifact_dir / "overlay.txt"
    extra = overlay_file.read_text(encoding="utf-8").strip() if overlay_file.is_file() else ""
    parts = [part for part in base.split() if part]
    if extra:
        parts.append(extra)
    return " ".join(parts)


def write_markdown(report: dict[str, object], path: Path) -> None:
    lines = ["# Custom kernel configuration report", ""]
    if not report.get("custom_config"):
        lines += ["No `config/kernel.config` file was present.", ""]
        path.write_text("\n".join(lines), encoding="utf-8")
        return
    summary = report["summary"]
    lines += [
        f"- Source: `{report['source']}`",
        f"- SHA-256: `{report['sha256']}`",
        f"- Resolved config: `{report.get('resolved_config', 'not found')}`",
        f"- Applied: {summary['applied']}",
        f"- Changed: {summary['changed']}",
        f"- Unknown: {summary['unknown']}",
        "",
        "| Symbol | Requested | Actual | Status |",
        "| --- | --- | --- | --- |",
    ]
    for item in report["results"]:
        lines.append(
            f"| {item['symbol']} | {item['requested']} | "
            f"{item['actual'] if item['actual'] is not None else 'absent'} | "
            f"{item['status']} |"
        )
    lines.append("")
    for item in report["results"]:
        if item["note"]:
            lines.append(f"- `{item['symbol']}`: {item['note']}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def verify(
    root: Path, artifact_dir: Path, config_path: Path | None = None
) -> int:
    artifact_dir = root / artifact_dir if not artifact_dir.is_absolute() else artifact_dir
    request_path = artifact_dir / "request.json"
    if not request_path.is_file():
        raise ConfigError(f"missing preparation metadata: {request_path}")
    try:
        request = json.loads(request_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"invalid preparation metadata: {exc}") from exc
    report_path = artifact_dir / "report.json"
    markdown_path = artifact_dir / "report.md"
    notes_path = artifact_dir / "release-notes.md"
    if not request.get("present"):
        report = {
            "custom_config": False,
            "source": str(SOURCE),
            "sha256": None,
            "resolved_config": None,
            "results": [],
            "summary": {"applied": 0, "changed": 0, "unknown": 0},
        }
        report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        write_markdown(report, markdown_path)
        notes_path.write_text(
            "## Custom kernel configuration\n\nNo `config/kernel.config` file was present.\n",
            encoding="utf-8",
        )
        print("custom kernel config: not present; skipped verification")
        return 0
    resolved = config_path
    if resolved is None:
        resolved = find_config(root)
    if resolved is None or not resolved.is_file():
        raise ConfigError("no resolved kernel .config found; run the build first")
    actual = parse_resolved(resolved)
    requested = request.get("requested", {})
    if not isinstance(requested, dict):
        raise ConfigError("invalid requested symbol map")
    results = []
    enabled = []
    disabled = []
    failed = []
    for symbol, wanted in requested.items():
        actual_value = actual.get(symbol)
        status, note = status_for(str(wanted), actual_value)
        item = {
            "symbol": symbol,
            "requested": str(wanted),
            "actual": actual_value,
            "status": status,
            "note": note,
        }
        results.append(item)
        if status == "applied":
            if actual_value == "n":
                disabled.append(symbol)
            else:
                enabled.append(symbol)
        else:
            failed.append(symbol)
    summary = {
        "applied": len(enabled) + len(disabled),
        "changed": sum(1 for item in results if item["status"] == "changed"),
        "unknown": sum(1 for item in results if item["status"] == "unknown"),
    }
    resolved_rel = (
        str(resolved.relative_to(root))
        if resolved.is_relative_to(root)
        else str(resolved)
    )
    report = {
        "custom_config": True,
        "source": str(SOURCE),
        "sha256": request.get("sha256"),
        "resolved_config": resolved_rel,
        "requested": requested,
        "results": results,
        "enabled": enabled,
        "disabled": disabled,
        "failed": failed,
        "summary": summary,
    }
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    write_markdown(report, markdown_path)
    notes = [
        "## Custom kernel configuration",
        "",
        f"- Source: `{SOURCE}`",
        f"- SHA-256: `{request.get('sha256')}`",
        f"- Requested: {len(results)}",
        f"- Applied: {summary['applied']}",
        f"- Changed: {summary['changed']}",
        f"- Unknown: {summary['unknown']}",
        "",
    ]
    if failed:
        notes += ["Failed symbols: " + ", ".join(f"`{s}`" for s in failed), ""]
    notes_path.write_text("\n".join(notes), encoding="utf-8")
    print(
        f"custom kernel config: {summary['applied']} applied, "
        f"{summary['changed']} changed, {summary['unknown']} unknown"
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("prepare", "verify", "overlays"))
    parser.add_argument("--root", default=".")
    parser.add_argument("--artifact-dir", default="artifacts/config")
    parser.add_argument("--config", default=None)
    parser.add_argument("--base", default="")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    artifact_dir = Path(args.artifact_dir)
    try:
        if args.command == "prepare":
            prepare(root, artifact_dir)
        elif args.command == "overlays":
            print(compose_overlays(root, artifact_dir, args.base))
        else:
            config_path = Path(args.config) if args.config else None
            if config_path is not None and not config_path.is_absolute():
                config_path = root / config_path
            verify(root, artifact_dir, config_path)
        return 0
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
