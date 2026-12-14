"""Exercise installer with a minimal fixture, not personal files."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

spec = importlib.util.spec_from_file_location(
    "portable_install", Path(__file__).resolve().parents[1] / "install.py")
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class PortableInstallTests(unittest.TestCase):
    def test_install_upgrade_and_unmanaged_launcher(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            source = base / "source"
            for folder in installer.DIRECTORIES:
                (source / folder).mkdir(parents=True)
            (source / "zefm" / "__init__.py").write_text("")
            (source / "zefm" / "__main__.py").write_text("")
            (source / "zefm" / "server").mkdir()
            (source / "zefm" / "server" / "__init__.py").write_text("")
            (source / "zefm" / "server" / "http.py").write_text("")
            (source / "bin" / "zefm").write_text("print('fixture')")
            (source / "config" / "keyboard.json").write_text("{}")
            prefix = base / "prefix"
            launcher, first = installer.install(source, prefix, sys.executable)
            self.assertTrue(installer.owned_launcher(launcher))
            (first / "config" / "keyboard.json").write_text('{"custom": true}')
            _, second = installer.install(source, prefix, sys.executable)
            self.assertNotEqual(first, second)
            self.assertTrue(first.is_dir())
            self.assertEqual((second / "config" / "keyboard.json").read_text(),
                             '{"custom": true}')
            self.assertEqual((prefix / "share" / "zefm-app" / "current").resolve(), second)
            launcher.write_text("# unmanaged\n")
            with self.assertRaises(ValueError):
                installer.install(source, prefix, sys.executable)
            self.assertEqual(launcher.read_text(), "# unmanaged\n")


if __name__ == "__main__":
    unittest.main()
