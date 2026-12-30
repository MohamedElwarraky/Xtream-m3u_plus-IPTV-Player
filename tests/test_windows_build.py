import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform == "win32", "Windows batch script")
class WindowsBuildTests(unittest.TestCase):
    def test_build_preserves_existing_user_data(self):
        source = Path(__file__).resolve().parents[1] / "build_IPTV_Player_Win.bat"
        for fail_build in (False, True):
            with self.subTest(fail_build=fail_build), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                script = root / source.name
                shutil.copy2(source, script)
                python = root / ".venv" / "Scripts" / "python.exe"
                python.parent.mkdir(parents=True)
                shutil.copy2(getattr(sys, "_base_executable", sys.executable), python)

                fake_modules = root / "fake_modules"
                for package in ("pip", "PyInstaller", "PyQt5", "lxml"):
                    package_dir = fake_modules / package
                    package_dir.mkdir(parents=True)
                    (package_dir / "__init__.py").write_text("", encoding="utf-8")
                for module in ("requests", "dateutil", "vlc"):
                    (fake_modules / f"{module}.py").write_text("", encoding="utf-8")
                for module in ("PyQt5/QtCore.py", "lxml/etree.py", "pip/__main__.py"):
                    (fake_modules / module).write_text("", encoding="utf-8")
                (fake_modules / "PyInstaller" / "__main__.py").write_text(
                    "import os, pathlib, sys\n"
                    "if '--version' in sys.argv:\n"
                    "    print('test PyInstaller')\n"
                    "elif os.environ.get('FAKE_BUILD_FAIL') == '1':\n"
                    "    sys.exit(1)\n"
                    "else:\n"
                    "    output = pathlib.Path('dist')\n"
                    "    output.mkdir(exist_ok=True)\n"
                    "    name = sys.argv[sys.argv.index('--name') + 1]\n"
                    "    (output / f'{name}.exe').write_bytes(b'rebuilt')\n",
                    encoding="utf-8",
                )

                dist = root / "dist"
                dist.mkdir()
                files = {
                    "userdata.ini": b"synthetic configuration",
                    "provider_favorites.test.json": b"synthetic favorites",
                    "provider_history.test.json": b"synthetic history",
                }
                for name, contents in files.items():
                    (dist / name).write_bytes(contents)
                (dist / "IPTV.Player.exe").write_bytes(b"old executable")

                env = os.environ.copy()
                env.update({
                    "CI": "1",
                    "PYTHONHOME": sys.base_prefix,
                    "PYTHONPATH": str(fake_modules),
                    "PYTHONNOUSERSITE": "1",
                    "FAKE_BUILD_FAIL": "1" if fail_build else "0",
                    "PATH": os.pathsep.join((sys.base_prefix, env.get("PATH", ""))),
                })
                result = subprocess.run(
                    [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(script)],
                    cwd=root, env=env, capture_output=True, text=True, timeout=60,
                )
                if fail_build:
                    self.assertNotEqual(result.returncode, 0)
                else:
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertEqual((dist / "NovaIPTV.exe").read_bytes(), b"rebuilt")
                self.assertEqual((dist / "IPTV.Player.exe").read_bytes(), b"old executable")
                for name, contents in files.items():
                    self.assertTrue((dist / name).is_file(), name)
                    self.assertEqual((dist / name).read_bytes(), contents)


if __name__ == "__main__":
    unittest.main()
