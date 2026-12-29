#!/usr/bin/env python3
"""Public generated workflow_dispatch controls for config/*.config profiles."""
from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Sequence

import kernel_config

BEGIN = "# BEGIN generated config profile inputs"
END = "# END generated config profile inputs"


def title_for(path: Path) -> str:
    stem = path.stem.replace("_", " ").replace("-", " ").strip()
    return stem.title() if stem else path.name


def build_block(profiles: Sequence[Path]) -> str:
    lines = [f"      {BEGIN}"]
    for profile in profiles:
        identifier = kernel_config.input_id_for(profile)
        description = f"Enable {title_for(profile)} configuration ({profile.name})"
        description = description.replace('"', '\\"')
        lines += [
            f"      {identifier}:",
            f'        description: "{description}"',
            "        required: false",
            "        type: boolean",
            "        default: true",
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
    block = build_block(profiles)
    updated: list[Path] = []
    for workflow in sorted((root / ".github" / "workflows").glob("*.yml")):
        text = workflow.read_text(encoding="utf-8")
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
    updated = sync(root)
    for path in updated:
        print(f"updated {path.relative_to(root)}")
    if not updated:
        print("workflow inputs already up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
