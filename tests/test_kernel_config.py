import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "scripts"))
import kernel_config as kc  # noqa: E402
import patch_manager as pm  # noqa: E402


class KernelConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "config").mkdir()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_source(self, text: str) -> None:
        (self.root / "config" / "kernel.config").write_text(text)

    def test_missing_config_preserves_absence(self) -> None:
        kc.prepare(self.root, Path("artifacts/config"))
        request = json.loads((self.root / "artifacts/config/request.json").read_text())
        self.assertFalse(request["present"])
        self.assertEqual((self.root / "artifacts/config/overlay.txt").read_text(), "")
        kc.verify(self.root, Path("artifacts/config"))
        report = json.loads((self.root / "artifacts/config/report.json").read_text())
        self.assertFalse(report["custom_config"])

    def test_parse_enabled_disabled_and_values(self) -> None:
        self.write_source(
            "CONFIG_A=y\nCONFIG_B=m\nCONFIG_C=\"text\"\n# CONFIG_D is not set\n# comment\n"
        )
        values = kc.parse_config(self.root / "config/kernel.config")
        self.assertEqual(
            values,
            {"CONFIG_A": "y", "CONFIG_B": "m", "CONFIG_C": '"text"', "CONFIG_D": "n"},
        )

    def test_invalid_syntax_and_duplicate_symbols(self) -> None:
        self.write_source("NOT_A_CONFIG=y\n")
        with self.assertRaisesRegex(kc.ConfigError, "invalid configuration line"):
            kc.parse_config(self.root / "config/kernel.config")
        self.write_source("CONFIG_A=y\nCONFIG_A=n\n")
        with self.assertRaisesRegex(kc.ConfigError, "duplicate symbol"):
            kc.parse_config(self.root / "config/kernel.config")

    def test_prepare_and_verify_statuses(self) -> None:
        self.write_source(
            "CONFIG_ENABLED=y\n"
            "# CONFIG_DISABLED is not set\n"
            "CONFIG_CHANGED=y\n"
            "CONFIG_UNKNOWN=y\n"
        )
        kc.prepare(self.root, Path("artifacts/config"))
        generated = (
            self.root
            / "src/kernel/kernel_device_modules-6.6/kernel/configs/custom.config"
        )
        self.assertTrue(generated.is_file())
        resolved = self.root / "resolved.config"
        resolved.write_text(
            "CONFIG_ENABLED=y\n"
            "CONFIG_DISABLED not set\n"
            "# CONFIG_CHANGED is not set\n"
            "CONFIG_DISABLED is not set\n"
        )
        # Use a valid resolved file instead of the intentionally malformed line.
        resolved.write_text(
            "CONFIG_ENABLED=y\n"
            "# CONFIG_DISABLED is not set\n"
            "# CONFIG_CHANGED is not set\n"
        )
        kc.verify(self.root, Path("artifacts/config"), resolved)
        report = json.loads((self.root / "artifacts/config/report.json").read_text())
        by_symbol = {item["symbol"]: item for item in report["results"]}
        self.assertEqual(by_symbol["CONFIG_ENABLED"]["status"], "applied")
        self.assertEqual(by_symbol["CONFIG_DISABLED"]["status"], "applied")
        self.assertEqual(by_symbol["CONFIG_CHANGED"]["status"], "changed")
        self.assertEqual(by_symbol["CONFIG_UNKNOWN"]["status"], "unknown")
        self.assertEqual(report["summary"], {"applied": 2, "changed": 1, "unknown": 1})
        self.assertIn("CONFIG_CHANGED", report["failed"])
        notes = (self.root / "artifacts/config/release-notes.md").read_text()
        self.assertIn("SHA-256", notes)

    def test_overlay_is_applied_after_existing_overlays(self) -> None:
        self.write_source("CONFIG_A=y\n")
        kc.prepare(self.root, Path("artifacts/config"))
        result = kc.compose_overlays(
            self.root, Path("artifacts/config"), "base.config overlay.config"
        )
        self.assertEqual(result, "base.config overlay.config custom.config")
        self.write_source("")
        kc.prepare(self.root, Path("artifacts/config"))
        # An empty source still composes the overlay name; an absent source does not.
        (self.root / "config" / "kernel.config").unlink()
        kc.prepare(self.root, Path("artifacts/config"))
        self.assertEqual(
            kc.compose_overlays(self.root, Path("artifacts/config"), "base.config"),
            "base.config",
        )

    def test_find_resolved_config_from_bazel_output(self) -> None:
        self.write_source("CONFIG_A=y\n")
        kc.prepare(self.root, Path("artifacts/config"))
        resolved = (
            self.root
            / "src/kernel/bazel-bin/kernel_device_modules-6.6/"
            "mgk_64_k66_kernel_aarch64.user_config/out_dir/.config"
        )
        resolved.parent.mkdir(parents=True)
        resolved.write_text("CONFIG_A=y\n")
        kc.verify(self.root, Path("artifacts/config"))
        report = json.loads((self.root / "artifacts/config/report.json").read_text())
        self.assertEqual(report["results"][0]["status"], "applied")

    def test_verify_without_prepare_fails(self) -> None:
        with self.assertRaisesRegex(kc.ConfigError, "missing preparation metadata"):
            kc.verify(self.root, Path("artifacts/config"))

    def test_patch_config_and_kernel_config_share_directory(self) -> None:
        self.write_source("CONFIG_A=y\n")
        (self.root / "patch").mkdir()
        (self.root / "patch" / "0001-test.patch").write_text("not used\n")
        (self.root / "config" / "0001-test.conf").write_text(
            'NAME="Test"\nDESCRIPTION="Test"\nTYPE="kernel"\nRELEASE="yes"\nCOMMANDS=""\n'
        )
        specs = pm.discover_patches(self.root)
        self.assertEqual(len(specs), 1)
        kc.prepare(self.root, Path("artifacts/config"))
        self.assertTrue((self.root / "artifacts/config/request.json").is_file())


if __name__ == "__main__":
    unittest.main()
