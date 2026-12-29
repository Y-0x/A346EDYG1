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

    def write(self, name: str, text: str) -> None:
        (self.root / "config" / name).write_text(text)

    def test_discovery_default_enabled_and_independent_disable(self) -> None:
        self.write("gaming.config", "CONFIG_GAME=y\n")
        self.write("kernel.config", "CONFIG_BASE=y\n")
        profiles = kc.discover_profiles(self.root)
        self.assertEqual([p.name for p in profiles], ["gaming.config", "kernel.config"])
        kc.prepare(self.root, Path("artifacts/config"))
        request = json.loads((self.root / "artifacts/config/request.json").read_text())
        self.assertEqual(
            [p["name"] for p in request["profiles"]],
            ["gaming.config", "kernel.config"],
        )
        self.assertEqual(
            (self.root / "artifacts/config/overlay.txt").read_text(),
            "custom-gaming.config custom-kernel.config",
        )
        kc.prepare(
            self.root,
            Path("artifacts/config"),
            json.dumps({"config_gaming": False}),
        )
        request = json.loads((self.root / "artifacts/config/request.json").read_text())
        self.assertEqual([p["name"] for p in request["profiles"]], ["kernel.config"])
        self.assertEqual(
            (self.root / "artifacts/config/overlay.txt").read_text(),
            "custom-kernel.config",
        )

    def test_multiple_enabled_and_overlay_order(self) -> None:
        self.write("kernel.config", "CONFIG_A=y\n")
        self.write("debugging.config", "# CONFIG_B is not set\n")
        kc.prepare(self.root, Path("artifacts/config"))
        overlay = kc.compose_overlays(
            self.root, Path("artifacts/config"), "base.config mt6877_overlay.config"
        )
        self.assertEqual(
            overlay,
            "base.config mt6877_overlay.config "
            "custom-debugging.config custom-kernel.config",
        )
        self.assertTrue(
            (
                self.root
                / "src/kernel/kernel_device_modules-6.6/kernel/configs/custom-debugging.config"
            ).is_file()
        )
        self.assertTrue(
            (
                self.root
                / "src/kernel/kernel_device_modules-6.6/kernel/configs/custom-kernel.config"
            ).is_file()
        )

    def test_stale_generated_overlay_cleanup(self) -> None:
        self.write("gaming.config", "CONFIG_GAME=y\n")
        generated = (
            self.root
            / "src/kernel/kernel_device_modules-6.6/kernel/configs"
        )
        generated.mkdir(parents=True)
        (generated / "custom-old.config").write_text("stale\n")
        (generated / "custom.config").write_text("stale\n")
        self.write("debugging.config", "CONFIG_DEBUG=y\n")
        kc.prepare(
            self.root,
            Path("artifacts/config"),
            json.dumps({"config_gaming": False}),
        )
        self.assertFalse((generated / "custom-old.config").exists())
        self.assertFalse((generated / "custom.config").exists())
        self.assertFalse((generated / "custom-gaming.config").exists())
        self.assertTrue((generated / "custom-debugging.config").exists())

    def test_missing_profiles(self) -> None:
        kc.prepare(self.root, Path("artifacts/config"))
        request = json.loads((self.root / "artifacts/config/request.json").read_text())
        self.assertEqual(request["profiles"], [])
        self.assertEqual((self.root / "artifacts/config/overlay.txt").read_text(), "")
        kc.verify(self.root, Path("artifacts/config"))
        report = json.loads((self.root / "artifacts/config/report.json").read_text())
        self.assertFalse(report["custom_config"])
        self.assertEqual(report["profiles"], [])

    def test_parse_enabled_disabled_invalid_and_duplicate(self) -> None:
        self.write(
            "one.config",
            "CONFIG_A=y\nCONFIG_B=m\nCONFIG_C=\"text\"\n# CONFIG_D is not set\n",
        )
        values = kc.parse_config(self.root / "config/one.config")
        self.assertEqual(
            values,
            {"CONFIG_A": "y", "CONFIG_B": "m", "CONFIG_C": '"text"', "CONFIG_D": "n"},
        )
        self.write("bad.config", "NOT_A_CONFIG=y\n")
        with self.assertRaisesRegex(kc.ConfigError, "invalid configuration line"):
            kc.parse_config(self.root / "config/bad.config")
        self.write("dup.config", "CONFIG_A=y\nCONFIG_A=n\n")
        with self.assertRaisesRegex(kc.ConfigError, "duplicate symbol"):
            kc.parse_config(self.root / "config/dup.config")

    def test_verify_statuses_and_metadata_only_applied_profiles(self) -> None:
        self.write(
            "kernel.config",
            "CONFIG_ENABLED=y\n# CONFIG_DISABLED is not set\n",
        )
        self.write("gaming.config", "CONFIG_CHANGED=y\nCONFIG_UNKNOWN=y\n")
        self.write("private.config", "CONFIG_PRIVATE=y\n")
        kc.prepare(
            self.root,
            Path("artifacts/config"),
            json.dumps({"config_private": False}),
        )
        resolved = self.root / "resolved.config"
        resolved.write_text(
            "CONFIG_ENABLED=y\n# CONFIG_DISABLED is not set\n# CONFIG_CHANGED is not set\n"
        )
        kc.verify(self.root, Path("artifacts/config"), resolved)
        report = json.loads((self.root / "artifacts/config/report.json").read_text())
        self.assertEqual(
            [p["name"] for p in report["profiles"]],
            ["gaming.config", "kernel.config"],
        )
        self.assertEqual(
            report["summary"], {"applied": 2, "changed": 1, "unknown": 1}
        )
        all_results = {
            (profile["name"], item["symbol"]): item["status"]
            for profile in report["profiles"]
            for item in profile["results"]
        }
        self.assertEqual(
            all_results,
            {
                ("gaming.config", "CONFIG_CHANGED"): "changed",
                ("gaming.config", "CONFIG_UNKNOWN"): "unknown",
                ("kernel.config", "CONFIG_ENABLED"): "applied",
                ("kernel.config", "CONFIG_DISABLED"): "applied",
            },
        )
        self.assertTrue((self.root / "artifacts/config/report.md").is_file())
        self.assertTrue((self.root / "artifacts/config/release-notes.md").is_file())

    def test_find_resolved_config_from_bazel_output(self) -> None:
        self.write("kernel.config", "CONFIG_A=y\n")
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
        self.assertEqual(
            report["profiles"][0]["results"][0]["status"], "applied"
        )

    def test_verify_without_prepare_fails(self) -> None:
        with self.assertRaisesRegex(kc.ConfigError, "missing preparation metadata"):
            kc.verify(self.root, Path("artifacts/config"))

    def test_patch_config_and_kernel_profiles_share_directory(self) -> None:
        self.write("kernel.config", "CONFIG_A=y\n")
        (self.root / "patch").mkdir()
        (self.root / "patch" / "0001-test.patch").write_text("not used\n")
        (self.root / "config" / "0001-test.conf").write_text(
            'NAME="Test"\nDESCRIPTION="Test"\nTYPE="kernel"\nRELEASE="yes"\nCOMMANDS=""\n'
        )
        specs = pm.discover_patches(self.root)
        self.assertEqual(len(specs), 1)
        kc.prepare(self.root, Path("artifacts/config"))
        request = json.loads((self.root / "artifacts/config/request.json").read_text())
        self.assertEqual([p["name"] for p in request["profiles"]], ["kernel.config"])


if __name__ == "__main__":
    unittest.main()
