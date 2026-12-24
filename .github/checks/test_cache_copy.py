"""Windows: the package cache is a second copy on a drive without hard links (exFAT), and shares its files on one with them (NTFS).

FV_NO_LINKS names a folder on an exFAT drive. The real uv of this version puts one small package into two environments on each."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from freevideo_engine import installation_cleanup as cleanup

PACKAGE = 'pillow==12.3.0'


@unittest.skipUnless(sys.platform == 'win32' and os.environ.get('FV_NO_LINKS') and shutil.which('uv'), 'Windows with an exFAT drive and uv')
class CacheCopy(unittest.TestCase):
    def installed(self, base):
        root = Path(tempfile.mkdtemp(dir=base)).resolve()
        cache, env = root / 'downloads' / 'uv-cache', dict(os.environ, UV_LINK_MODE='hardlink', UV_PYTHON_DOWNLOADS='never')
        env.pop('UV_CACHE_DIR', None)
        for name in ('one', 'two'):
            place = root / 'envs' / name
            subprocess.run(['uv', 'venv', '--cache-dir', str(cache), '--python', sys.executable, str(place)], env=env, check=True, timeout=120)
            subprocess.run(['uv', 'pip', 'install', '--cache-dir', str(cache), '--python', str(place / 'Scripts/python.exe'), PACKAGE], env=env, check=True, timeout=300)
        files = [path for path in cache.rglob('*') if path.is_file()]
        whole, alone = sum(path.stat().st_size for path in files), cleanup.cache_bytes(cache)
        numbers = len({(path.lstat().st_dev, path.lstat().st_ino) for path in files})
        print(base, 'files', len(files), 'with a number of their own', numbers, 'bytes', whole, 'only in the cache', alone, flush=True)
        return root, whole, alone

    def test_without_hard_links_it_is_a_second_copy_and_goes(self):
        root, whole, alone = self.installed(os.environ['FV_NO_LINKS'])
        self.assertGreater(alone, .9 * whole)
        with mock.patch.object(cleanup, 'CACHE_COPIED', whole // 2):
            self.assertTrue(cleanup.cache_is_a_copy(root))
        subprocess.run(['uv', 'cache', 'clean', '--cache-dir', str(root / 'downloads' / 'uv-cache')], check=True, timeout=300)
        self.assertFalse(cleanup.cache_is_a_copy(root))
        self.works(root)

    def test_with_hard_links_it_shares_its_files_and_stays(self):
        root, whole, alone = self.installed(os.environ['RUNNER_TEMP'])
        self.assertLess(alone, .5 * whole)
        with mock.patch.object(cleanup, 'CACHE_COPIED', whole // 2):
            self.assertFalse(cleanup.cache_is_a_copy(root))
        self.works(root)

    def works(self, root):
        for name in ('one', 'two'):
            subprocess.run([str(root / 'envs' / name / 'Scripts/python.exe'), '-c', 'from PIL import Image; Image.new("RGB", (2, 2)).tobytes()'], check=True, timeout=60)


if __name__ == '__main__':
    unittest.main(verbosity=2)
