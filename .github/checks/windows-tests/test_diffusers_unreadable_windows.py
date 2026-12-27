"""On real Windows: a file held open inside the old Diffusers folder makes Windows refuse to rename it."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from freevideo_engine import install, network
from freevideo_engine.failure_details import launcher_failure


@unittest.skipUnless(sys.platform == 'win32', 'Windows only')
class HeldDiffusersFolderTests(unittest.TestCase):
    def test_a_folder_windows_will_not_rename_is_named_and_left_as_it_was(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve() / 'vdn'
            target = root / 'diffusers'
            target.mkdir(parents=True)
            (target / 'a.txt').write_text('a')
            spec = dict(diffusers=dict(url='https://example.invalid/d.git', base='0' * 40, patched_tree='1' * 40),
                        vdn=dict(diffusers_subdirectory='diffusers'))
            with open(target / 'a.txt'), patch.object(network, 'repository_state', side_effect=OSError('unreadable')), \
                    patch.object(network, 'clone') as clone:
                with self.assertRaises(RuntimeError) as caught:
                    install.prepare_diffusers(root, spec)
            clone.assert_not_called()
            self.assertEqual(sorted(p.name for p in root.iterdir()), ['diffusers'])
            self.assertEqual((target / 'a.txt').read_text(), 'a')
            message = str(caught.exception)
            self.assertIn('[WinError ', message)
            self.assertIn(install.FOLDER_DENIED_PATH + ': ' + str(target), message.splitlines())
            self.assertEqual(launcher_failure(message)['kind'], 'folder-denied')


if __name__ == '__main__':
    unittest.main()
