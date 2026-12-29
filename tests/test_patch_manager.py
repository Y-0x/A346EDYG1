import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / ".github" / "scripts"))
import patch_manager as pm  # noqa: E402

def simple_diff(name: str) -> str:
    filename = f"{name}.txt"
    return f"""\
diff --git a/{filename} b/{filename}
new file mode 100644
--- /dev/null
+++ b/{filename}
@@ -0,0 +1 @@
+hello
"""


def git_repo(root: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=root, check=True)
    (root / "base.txt").write_text("base\n")
    subprocess.run(["git", "add", "base.txt"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=root, check=True)


def write_conf(root: Path, name: str, **fields: str) -> Path:
    values = {
        "NAME": "Example",
        "DESCRIPTION": "Example patch",
        "TYPE": "kernel",
        "RELEASE": "yes",
        "COMMANDS": "",
    }
    values.update(fields)
    text = "\n".join(f'{key}="{value}"' for key, value in values.items()) + "\n"
    path = root / "config" / f"{name}.conf"
    path.write_text(text)
    return path


class PatchManagerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "patch").mkdir()
        (self.root / "config").mkdir()
        git_repo(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def add_patch(self, name: str, diff: str | None = None, **conf: str) -> Path:
        path = self.root / "patch" / f"{name}.patch"
        path.write_text(diff if diff is not None else simple_diff(name))
        write_conf(self.root, name, **conf)
        return path

    def apply(self, selection: str = "all"):
        specs = pm.discover_patches(self.root)
        selected = pm.resolve_selection(specs, selection)
        return pm.apply_patches(
            self.root, specs, selected, Path("artifacts/patch"), Path(".patch-state.json")
        )

    def test_discovery_and_multiline_commands(self) -> None:
        self.add_patch(
            "0001-example",
            COMMANDS="echo one\necho two\n",
            NAME="Example",
            DESCRIPTION="Adds hello",
        )
        specs = pm.discover_patches(self.root)
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual(spec.basename, "0001-example")
        self.assertEqual(spec.name, "Example")
        self.assertEqual(spec.commands, "echo one\necho two\n")
        self.assertEqual(spec.kind, "kernel")
        self.assertTrue(spec.release)

    def test_missing_and_malformed_configuration(self) -> None:
        (self.root / "patch" / "orphan.patch").write_text(simple_diff("orphan"))
        with self.assertRaisesRegex(pm.PatchError, "missing configuration"):
            pm.discover_patches(self.root)
        write_conf(self.root, "orphan")
        self.add_patch("0002-bad", TYPE="invalid")
        with self.assertRaisesRegex(pm.PatchError, "TYPE must be kernel or module"):
            pm.discover_patches(self.root)
        (self.root / "patch" / "0002-bad.patch").unlink()
        (self.root / "config" / "0002-bad.conf").unlink()
        self.add_patch("0003-release", RELEASE="maybe")
        with self.assertRaisesRegex(pm.PatchError, "RELEASE must be yes or no"):
            pm.discover_patches(self.root)
        (self.root / "config" / "0003-release.conf").write_text('NAME="bad\n')
        with self.assertRaisesRegex(pm.PatchError, "unclosed quote"):
            pm.discover_patches(self.root)

    def test_selection_none_all_named_and_unknown(self) -> None:
        self.add_patch("0001-one")
        self.add_patch("0002-two")
        specs = pm.discover_patches(self.root)
        self.assertEqual(pm.resolve_selection(specs, "none"), [])
        self.assertEqual(len(pm.resolve_selection(specs, "all")), 2)
        self.assertEqual(
            [s.basename for s in pm.resolve_selection(specs, "0002-two")],
            ["0002-two"],
        )
        with self.assertRaisesRegex(pm.PatchError, "unknown patch"):
            pm.resolve_selection(specs, "missing")

    def test_apply_commands_and_double_apply_prevention(self) -> None:
        self.add_patch(
            "0001-example",
            COMMANDS='printf ran > \\"$REPO_ROOT/command-ran.txt\\"',
        )
        state = self.apply()
        self.assertEqual(len(state), 1)
        self.assertTrue((self.root / "0001-example.txt").is_file())
        self.assertEqual((self.root / "command-ran.txt").read_text(), "ran")
        with self.assertRaisesRegex(pm.PatchError, "already applied"):
            self.apply()

    def test_invalid_patch_and_command_failure(self) -> None:
        self.add_patch("0001-invalid", diff="not a real patch\n")
        with self.assertRaisesRegex(pm.PatchError, "cannot be applied"):
            self.apply()
        self.add_patch(
            "0001-invalid",
            COMMANDS="exit 7",
        )
        with self.assertRaisesRegex(pm.PatchError, "exit code 7"):
            self.apply()

    def test_module_patch_packages_standalone_archive(self) -> None:
        self.add_patch(
            "0002-module",
            TYPE="module",
            COMMANDS=(
                'printf ko > \\"$PATCH_OUTPUT_DIR/module.ko\\"\n'
                'printf sig > \\"$PATCH_OUTPUT_DIR/module.ko.sig\\"'
            ),
        )
        state = self.apply()
        archive = self.root / "artifacts/patch/kernel-module-dist/0002-module.tar.gz"
        self.assertTrue(archive.is_file())
        with tarfile.open(archive) as tar:
            names = sorted(tar.getnames())
        self.assertEqual(
            names,
            ["0002-module/module.ko", "0002-module/module.ko.sig"],
        )
        self.assertEqual(state[0]["type"], "module")

    def test_module_patch_without_output_fails(self) -> None:
        self.add_patch("0003-empty", TYPE="module")
        with self.assertRaisesRegex(pm.PatchError, "produced no .ko"):
            self.apply()

    def test_release_selection_and_asset_isolation(self) -> None:
        self.add_patch("0001-kernel", RELEASE="yes")
        self.add_patch(
            "0002-module",
            TYPE="module",
            RELEASE="yes",
            COMMANDS='printf ko > \\"$PATCH_OUTPUT_DIR/mod.ko\\"',
        )
        self.add_patch("0003-private", RELEASE="no")
        self.apply("all")
        pm.write_release(
            self.root,
            Path("artifacts/patch"),
            Path(".patch-state.json"),
            "all",
        )
        self.assertTrue((self.root / "artifacts/patch/release.json").is_file())
        self.assertTrue(
            (
                self.root
                / "artifacts/patch/release-assets/0002-module.tar.gz"
            ).is_file()
        )
        self.assertFalse(
            (
                self.root
                / "artifacts/patch/release-assets/0003-private.tar.gz"
            ).exists()
        )
        with self.assertRaisesRegex(pm.PatchError, "not eligible for release"):
            pm.write_release(
                self.root,
                Path("artifacts/patch"),
                Path(".patch-state.json"),
                "0003-private",
            )
        with self.assertRaisesRegex(pm.PatchError, "unknown or unapplied"):
            pm.write_release(
                self.root,
                Path("artifacts/patch"),
                Path(".patch-state.json"),
                "9999-missing",
            )

    def test_release_exclusion_keeps_build_metadata_accurate(self) -> None:
        self.add_patch("0001-kernel", RELEASE="yes")
        self.apply("0001-kernel")
        pm.write_release(
            self.root,
            Path("artifacts/patch"),
            Path(".patch-state.json"),
            "none",
        )
        data = (self.root / "artifacts/patch/release.json").read_text()
        self.assertIn('"build_patches"', data)
        self.assertIn('"included_in_release": false', data)
        self.assertIn('"release_patches": []', data)


if __name__ == "__main__":
    unittest.main()
