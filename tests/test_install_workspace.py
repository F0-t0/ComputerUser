import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('install_local', Path(__file__).resolve().parents[1] / 'scripts/install-local.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallWorkspaceTests(unittest.TestCase):
    def test_application_launcher(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            wrapper = root / 'bin path/computeruser-tray'
            dest = installer.install_application_launcher(root, wrapper)
            self.assertEqual(dest, root / 'applications/computeruser.desktop')
            content = dest.read_text()
            self.assertIn(f'Exec="{wrapper}" --show-workspace', content)
            self.assertIn('Terminal=false', content)
            installer.install_application_launcher(root, wrapper)
            self.assertEqual(dest.read_text(), content)

    def test_workspace_config_idempotent_and_backed_up(self):
        for suffix, original in [('lua', '-- existing config\n'), ('conf', '# existing config\n')]:
            with self.subTest(suffix=suffix), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                path = root / 'hypr' / f'hyprland.{suffix}'
                path.parent.mkdir()
                path.write_text(original)
                installer.add_hyprland_block(root, Path('/tmp/test bin/computeruserctl'), workspace=True)
                contents = path.read_text()
                self.assertIn('special:computeruser', contents)
                self.assertIn('viewer-toggle', contents)
                self.assertEqual(path.with_name(path.name + '.computeruser-workspace.bak').read_text(), original)
                installer.add_hyprland_block(root, Path('/tmp/test bin/computeruserctl'), workspace=True)
                self.assertEqual(path.read_text(), contents)
