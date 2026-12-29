#!/usr/bin/env python3
"""Generate workflow_dispatch controls for config profiles and integrations."""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Sequence

import integration_framework as ifw
import kernel_config

BEGIN = "# BEGIN generated config profile inputs"
END = "# END generated config profile inputs"


def title_for(path: Path) -> str:
    stem = path.stem.replace("_", " ").replace("-", " ").strip()
    return stem.title() if stem else path.name


def quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def build_block(
    profiles: Sequence[Path], integrations: Sequence[object] = ()
) -> str:
    lines = [f"      {BEGIN}"]
    for profile in profiles:
        identifier = kernel_config.input_id_for(profile)
        description = f"Enable {title_for(profile)} configuration ({profile.name})"
        lines += [
            f"      {identifier}:",
            f'        description: "{quote(description)}"',
            "        required: false",
            "        type: boolean",
            "        default: true",
        ]
    for integration in integrations:
        identifier = ifw.integration_input_id(integration.id)
        name = quote(integration.name)
        variants = getattr(integration, "variants", ())
        if variants:
            default_variant = next(
                (v for v in variants if v.id == integration.default_variant),
                variants[0],
            )
            default_label = (
                default_variant.name
                if integration.enabled_by_default
                else "Disabled"
            )
            options = ["Disabled", *[v.name for v in variants]]
            lines += [
                f"      {identifier}:",
                f'        description: "Select {name} integration variant"',
                "        required: false",
                "        type: choice",
                f'        default: "{quote(default_label)}"',
                "        options:",
            ]
            for option in options:
                lines.append(f'          - "{quote(option)}"')
        else:
            default = "true" if integration.enabled_by_default else "false"
            lines += [
                f"      {identifier}:",
                f'        description: "Enable {name} integration"',
                "        required: false",
                "        type: boolean",
                f"        default: {default}",
            ]
    lines.append(f"      {END}")
    return "\n".join(lines)


def update_workflow_text(text: str, block: str) -> str:
    pattern = re.compile(
        re.escape(f"      {BEGIN}") + r".*?" + re.escape(f"      {END}"),
        re.S,
    )
    if pattern.search(text):
        return pattern.sub(lambda _match: block, text, count=1)
    anchor = "on:\n  workflow_dispatch:\n    inputs:\n"
    if anchor in text:
        return text.replace(anchor, anchor + block + "\n", 1)
    anchor = "on:\n  workflow_dispatch:\n"
    if anchor in text:
        return text.replace(
            anchor, anchor + "    inputs:\n" + block + "\n", 1
        )
    raise ValueError("workflow has no workflow_dispatch trigger")


def sync(root: Path) -> list[Path]:
    profiles = kernel_config.discover_profiles(root)
    integrations = ifw.discover_integrations(root)
    ifw.validate_unique_input_ids(
        [kernel_config.input_id_for(profile) for profile in profiles],
        integrations,
    )
    block = build_block(profiles, integrations)
    updated: list[Path] = []
    for workflow in sorted((root / ".github" / "workflows").glob("*.yml")):
        text = workflow.read_text(encoding="utf-8")
        if "workflow_dispatch:" not in text:
            continue
        new_text = update_workflow_text(text, block)
        if new_text != text:
            workflow.write_text(new_text, encoding="utf-8")
            updated.append(workflow)
    return updated


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="sync", choices=("sync",))
    parser.add_argument("--root", default=".")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        updated = sync(root)
    except ifw.IntegrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for path in updated:
        print(f"updated {path.relative_to(root)}")
    if not updated:
        print("workflow inputs already up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
