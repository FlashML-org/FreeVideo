"""Windows without Git: the model code of a new installation, going back to the version before, its repair, and forward again.

FV_BEFORE names the source of the version before. Every step runs in a Python of its own, as each version's own code; only what
needs no graphics card is done here (no video is made). The workflow puts the machine's Git away before this runs."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile
import hashlib

NEW, BEFORE = Path(sys.path[0]).resolve(), os.environ.get('FV_BEFORE')
STAND_IN = os.environ.get('STAND_IN')        # on another system: the folder of a Git to use in place of the one that is downloaded
NOWHERE = dict.fromkeys(('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'), 'http://127.0.0.1:9')

PREPARE = '''import time; from pathlib import Path
from freevideo_engine import model_code, paths
began = time.monotonic(); at = model_code.prepare(paths.data_root()); took = time.monotonic() - began
value = model_code.listing(at)
print('SAID', at.name, len(value['files']), model_code.changed(at, value), round(took, 1), paths.vdn_root().name, sep='|')'''
FINDS = '''import sys; from freevideo_engine import paths
paths.add_vdn(); found = [p for p in sys.path if 'vendor' in p]
import importlib.util
print('SAID', paths.vdn_root().name, paths.model_code_readable(), *[importlib.util.find_spec(n).origin.replace(chr(92), '/').split('/vendor/')[1] for n in ('src', 'diffusers')], sep='|')'''
BACK = '''import sys; from freevideo_engine import model_code, paths
model_code.serve_earlier(paths.data_root(), sys.argv[1]); print('SAID', *sorted(p.name for p in (paths.data_root() / 'vendor').iterdir() if p.is_dir()), sep='|')'''
REPAIR = 'from freevideo_engine import install; install.install()'


@unittest.skipUnless((sys.platform == 'win32' or STAND_IN) and BEFORE, 'Windows, and the version before')
class NoGit(unittest.TestCase):
    def run_as(self, source, code, *arguments, network=False, path=None):
        env = dict(os.environ, FREEVIDEO_HOME=str(self.home), PYTHONPATH=str(source), PYTHONUTF8='1', **({} if network else NOWHERE))
        env.pop('FREEVIDEO_VDN_ROOT', None)
        if path:
            env['PATH'] = str(path) + os.pathsep + env['PATH']
        done = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', code, *map(str, arguments)], cwd=self.home.parent, env=env,
                              capture_output=True, text=True, encoding='utf-8', timeout=900)
        self.assertEqual(done.returncode, 0, (done.stdout + done.stderr)[-3000:])
        return next((line.split('|')[1:] for line in done.stdout.splitlines() if line.startswith('SAID|')), done.stdout)

    def git(self):
        """The Git the version before downloads for its repair, from its own pinned address."""
        if STAND_IN:
            return Path(STAND_IN)
        spec = json.loads((Path(BEFORE) / 'freevideo_engine/bootstrap_versions.json').read_text(encoding='utf-8'))['windows']['git']
        archive, folder = self.home / 'downloads/MinGit.zip', self.home / 'tools' / ('git-' + spec['version'])
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.write_bytes(urllib.request.urlopen(spec['url'], timeout=300).read())
        self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), spec['sha256'])
        with zipfile.ZipFile(archive) as packed:
            packed.extractall(folder)
        return (folder / spec['executable']).parent

    def test_there_and_back(self):
        self.assertIsNone(shutil.which('git'), 'this machine still finds a Git')
        self.home = Path(tempfile.mkdtemp()).resolve() / 'Free Video 中文 (1)' / 'engine'
        self.home.mkdir(parents=True)
        began = time.monotonic()
        own, count, changed, took, used = self.run_as(NEW, PREPARE)
        print('a new installation: %s files in %s s (%.1f s with its Python)' % (count, took, time.monotonic() - began), flush=True)
        on_disk = sum(1 for p in (self.home / 'vendor' / own).rglob('*') if p.is_file())
        self.assertEqual((changed, used), ('[]', own))
        self.assertIn(on_disk - int(count), (0, 1))       # all that is listed, and at most the list itself
        self.assertEqual(self.run_as(NEW, FINDS)[2:], [own + '/src/__init__.py', own + '/diffusers/src/diffusers/__init__.py'])
        with self.assertRaises(AssertionError):
            self.run_as(Path(BEFORE), FINDS)            # without the copy the version before would stop here
        self.assertEqual(self.run_as(NEW, BACK, BEFORE), sorted([own, 'vdn']))
        there = ['vdn', 'True', 'vdn/src/__init__.py', 'vdn/diffusers/src/diffusers/__init__.py']
        self.assertEqual(self.run_as(Path(BEFORE), FINDS), there)
        print('gone back: the version before finds its model code', flush=True)
        git = self.git()
        self.run_as(Path(BEFORE), REPAIR, network=True, path=git)
        self.assertTrue((self.home / 'vendor/vdn/.git/HEAD').is_file())
        self.assertEqual(self.run_as(Path(BEFORE), FINDS), there)
        print('repaired there:', sorted(p.name for p in (self.home / 'vendor').iterdir()), flush=True)
        again = self.run_as(NEW, PREPARE)
        self.assertEqual((again[0], again[2], again[4]), (own, '[]', own))
        self.assertEqual(self.run_as(NEW, BACK, BEFORE), sorted(p.name for p in (self.home / 'vendor').iterdir() if p.is_dir()))
        self.assertTrue((self.home / 'vendor/vdn/.git/HEAD').is_file(), 'the checkout the repair made was replaced')
        print('forward again, and the checkout stays for the next time back', flush=True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
