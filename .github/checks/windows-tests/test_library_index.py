"""transformers reads the source of all its models once for an installation, and not again in each process (library_index)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from freevideo_engine import engine_bytecode, library_index, source_bytecode

ROOT = Path(library_index.__file__).resolve().parents[1]
SITE = 'envs/one/%s/site-packages' % ('Lib' if os.name == 'nt' else 'lib/python3.12')
LOOKS = '''
import os
def create_import_structure_from_path(path):
    path = str(path)
    path = os.path.dirname(path) if os.path.isfile(path) else path
    found = {}
    for name in sorted(os.listdir(path)):
        if name == '__pycache__':
            continue
        if os.path.isdir(os.path.join(path, name)):
            found[name] = create_import_structure_from_path(os.path.join(path, name))
        elif name != '__init__.py':
            with open(os.path.join(path, name)) as file:
                found.setdefault(frozenset({('torch',)}), {})[name] = {file.read().strip()}
    return found
'''
ASKS = '''
import json, sys
opened = []
sys.addaudithook(lambda what, about: opened.append(1) if what == 'open' and 'modeling_' in str(about[0]) and str(about[0]).endswith('.py') else None)
import freevideo_engine
import transformers.models
print(json.dumps([len(opened), repr(transformers.found), repr(transformers.models.found), transformers.found == transformers.models.found]))
'''


class ListTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.package = self.root / SITE / 'transformers'
        self.version('5.15.0')
        for name, text in {'utils/__init__.py': '', 'utils/import_utils.py': LOOKS, 'models/a/__init__.py': '', 'models/a/modeling_a.py': '"A"\n', 'models/b/modeling_b.py': '"B"\n',
                           'models/__init__.py': 'from ..utils.import_utils import create_import_structure_from_path as looks\nfound = looks(__file__)\n'}.items():
            self.write(name, text)

    def write(self, name, text):
        path = self.package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode())

    def version(self, name):
        self.write('__init__.py', '__version__ = "%s"\nfrom pathlib import Path\nfrom .utils.import_utils import create_import_structure_from_path as looks\n'
                   'found = looks(Path(__file__).parent / "models")\n' % name)

    def child(self, *command, root=None):
        env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT), str(self.root / SITE)]), CUDA_VISIBLE_DEVICES='')
        done = subprocess.run([sys.executable, '-B', *command], env=env, cwd=self.root, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def asked(self):
        """(how many models it opened itself, what it found)"""
        count, first, second, same = json.loads(self.child('-c', ASKS).splitlines()[-1])
        self.assertTrue(same, (first, second))
        return count, first

    def compiled(self):
        self.child('-m', 'freevideo_engine.engine_bytecode', str(self.root))

    def place(self):
        return source_bytecode.compiled(library_index._place(self.package / 'models'))

    def test_it_looks_once_and_every_process_after_it_finds_the_same(self):
        count, found = self.asked()
        self.assertEqual(count, 4, 'both models, twice')
        self.assertIn('modeling_b', found)
        self.assertFalse(self.place().exists(), 'a process that only loads writes nothing')
        self.compiled()
        self.assertEqual(self.asked(), (0, found))

    def test_another_version_or_a_damaged_list_is_as_none(self):
        self.compiled()
        written = self.place().read_bytes()
        for data in (written[:-3], b'', written[:40] + b'?' + written[41:]):
            self.place().write_bytes(data)
            self.assertEqual(self.asked()[0], 4)
        self.place().write_bytes(written)
        self.assertEqual(self.asked()[0], 0)
        self.version('5.16.0')
        os.utime(self.package / '__init__.py', (1_700_000_000,) * 2)        # of the same length: Python tells it from the old one by its time, in whole seconds
        self.write('models/c/modeling_c.py', '"C"\n')
        count, found = self.asked()
        self.assertEqual(count, 6)
        self.compiled()
        self.assertEqual(self.asked(), (0, found))

    def test_the_same_version_installed_anew_is_looked_through_again(self):
        record = self.package.with_name('transformers-5.15.0.dist-info')
        record.mkdir()
        self.compiled()
        self.assertEqual(self.asked()[0], 0)
        facts = self.package.joinpath('models/__init__.py').stat()
        shutil.rmtree(self.package / 'models/b')            # not all of it came this time
        count, found = self.asked()
        self.assertEqual((count, 'modeling_b' in found), (2, False))
        self.write('models/b/modeling_b.py', '"Another"\n')        # and now it did, with the same names, sizes and times of what is looked at first
        self.assertEqual((self.package.joinpath('models/__init__.py').stat().st_size, self.package.joinpath('models/__init__.py').stat().st_mtime_ns), (facts.st_size, facts.st_mtime_ns))
        self.assertEqual(self.asked()[0], 0, 'as it was written')
        os.utime(record, (1_700_000_000,) * 2)
        count, found = self.asked()
        self.assertEqual((count, 'Another' in found), (4, True))
        self.compiled()
        self.assertEqual(self.asked(), (0, found))

    def test_a_repair_deletes_it_and_the_next_start_works(self):
        self.compiled()
        engine_bytecode.remove(self.root)
        self.assertFalse(self.place().exists())
        self.assertEqual(self.asked()[0], 4)

    def test_only_the_installations_own(self):
        other = self.root / 'installation'
        other.mkdir()
        self.child('-m', 'freevideo_engine.engine_bytecode', str(other))
        self.assertFalse(self.place().exists())

    def test_a_transformers_that_has_no_such_way_is_left_alone(self):
        self.write('utils/import_utils.py', 'def other(path):\n    return 3\n')
        self.write('__init__.py', '__version__ = "9"\nfrom .utils.import_utils import other\nfound = other(0)\n')
        self.write('models/__init__.py', 'from ..utils.import_utils import other\nfound = other(0)\n')
        self.compiled()
        self.assertEqual(self.asked(), (0, '3'))
        self.assertFalse(self.place().exists())


if __name__ == '__main__':
    unittest.main()
