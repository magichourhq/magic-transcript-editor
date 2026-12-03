"""Small packaging safety units. These do not create a release/model archive."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import package_offline as packaging


class PackageAllowlistUnitTests(unittest.TestCase):
    def test_allowlist_excludes_projects_credentials_and_disposable_files(self):
        with tempfile.TemporaryDirectory(prefix="mte-package-allowlist-unit-") as temporary:
            root = Path(temporary)
            for name in packaging.REQUIRED:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"UNIT source fixture\n")
            included = root / "magic_transcript_editor" / "transcription.py"
            included.write_bytes(b"# UNIT source fixture\n")
            forbidden = [".env", ".git/config", "data/customer/project.json", "data/media.mp4",
                         "node_modules/dependency/index.js", ".venv/bin/python", "evidence/private-customer.json"]
            for name in forbidden:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"UNIT secret/data sentinel; must never be packaged\n")
            paths = packaging.source_paths(root)
            self.assertIn("magic_transcript_editor/transcription.py", paths)
            for name in forbidden:
                self.assertNotIn(name, paths)

    def test_source_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix="mte-package-symlink-unit-") as temporary:
            root = Path(temporary)
            for name in packaging.REQUIRED:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"UNIT source fixture\n")
            outside = root / "private-sentinel"
            outside.write_bytes(b"UNIT must not traverse source links\n")
            target = root / "LICENSE"
            target.unlink()
            target.symlink_to(outside)
            with self.assertRaises(ValueError):
                packaging.source_paths(root)

    def test_tiny_archive_readback_detects_concurrent_source_change(self):
        with tempfile.TemporaryDirectory(prefix="mte-package-archive-unit-") as temporary:
            root = Path(temporary)
            source = root / "unit.txt"
            source.write_bytes(b"alpha")
            entries = [packaging.file_entry(root, "unit.txt")]
            source.write_bytes(b"bravo")
            archive = root / "unit-not-a-release.tar.gz"
            packaging.write_archive(archive, root, entries, "UNIT/app", 0)
            with self.assertRaises(ValueError):
                packaging.check_archive(archive, entries, "UNIT/app")

    def test_installer_refuses_nonempty_prefix_without_touching_data(self):
        with tempfile.TemporaryDirectory(prefix="mte-install-refusal-unit-") as temporary:
            prefix = Path(temporary) / "existing"
            prefix.mkdir()
            sentinel = prefix / "saved-project.json"
            content = b'{"unit":"preserve existing project"}\n'
            sentinel.write_bytes(content)
            result = subprocess.run([str(ROOT / "install.sh"), "--prefix", str(prefix)], capture_output=True, text=True, timeout=20)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("new or empty", result.stderr)
            self.assertEqual(sentinel.read_bytes(), content)
            self.assertEqual(sorted(path.name for path in prefix.iterdir()), [sentinel.name])


if __name__ == "__main__":
    unittest.main()
