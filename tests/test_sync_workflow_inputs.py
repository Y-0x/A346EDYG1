import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "scripts"))
import sync_workflow_inputs as sync  # noqa: E402


class SyncWorkflowInputsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()
        (self.root / ".github" / "workflows").mkdir(parents=True)
        self.workflow = self.root / ".github" / "workflows" / "build.yml"
        self.workflow.write_text(
            """name: Build

on:
  workflow_dispatch:
    inputs:
      tag:
        description: Release tag
        required: true

jobs: {}
"""
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_sync_generates_inputs_from_discovered_configs(self) -> None:
        (self.root / "config" / "kernel.config").write_text("CONFIG_A=y\n")
        (self.root / "config" / "gaming.config").write_text("CONFIG_GAME=y\n")
        updated = sync.sync(self.root)
        self.assertEqual(updated, [self.workflow])
        text = self.workflow.read_text()
        self.assertIn("      config_gaming:\n", text)
        self.assertIn("      config_kernel:\n", text)
        self.assertIn('        description: "Enable Gaming configuration (gaming.config)"', text)
        self.assertIn("        default: true", text)
        self.assertIn("      tag:\n", text)
        self.assertIn("# BEGIN generated config profile inputs", text)
        self.assertIn("# END generated config profile inputs", text)

    def test_sync_replaces_stale_profile_and_preserves_existing_inputs(self) -> None:
        (self.root / "config" / "kernel.config").write_text("CONFIG_A=y\n")
        (self.root / "config" / "temporary.config").write_text("CONFIG_T=y\n")
        sync.sync(self.root)
        self.assertIn("config_temporary", self.workflow.read_text())
        (self.root / "config" / "temporary.config").unlink()
        (self.root / "config" / "debug.config").write_text("CONFIG_D=y\n")
        sync.sync(self.root)
        text = self.workflow.read_text()
        self.assertNotIn("config_temporary", text)
        self.assertIn("config_debug", text)
        self.assertIn("      tag:\n", text)

    def test_sync_works_without_existing_inputs(self) -> None:
        self.workflow.write_text(
            """name: Build

on:
  workflow_dispatch:

jobs: {}
"""
        )
        (self.root / "config" / "kernel.config").write_text("CONFIG_A=y\n")
        sync.sync(self.root)
        text = self.workflow.read_text()
        self.assertIn("    inputs:\n", text)
        self.assertIn("      config_kernel:\n", text)


if __name__ == "__main__":
    unittest.main()
