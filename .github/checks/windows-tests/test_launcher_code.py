"""After a small update the launcher's modules are compiled once, not at every opening (launcher_code)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
ONE, TWO = '0.9.4-' + '1' * 16, '0.9.5-' + '2' * 16
# The same as the entry of the program after activate(): the source is known and first, and nothing is written beside it.
START = '''
import json, sys, types
from pathlib import Path
tree, do = Path(sys.argv[1]), sys.argv[2]
compiled = []
sys.addaudithook(lambda event, given: compiled.append(str(given[1])) if event == 'compile' and str(given[1]).startswith(str(tree)) else None)
if do != 'checkout':
    sys.modules['freevideo_source_bootstrap'] = types.SimpleNamespace(ACTIVE=dict(source=tree))
sys.path.insert(0, str(tree)); sys.dont_write_bytecode = True
import freevideo_engine
from freevideo_engine import launcher_settings, launcher_copy, model_status
if do == 'save':
    from freevideo_engine import launcher_code; launcher_code.save()
if do == 'ahead':
    from freevideo_engine import launcher_code; launcher_code.ahead(sys.argv[3])
code = sys.modules.get('freevideo_engine.launcher_code')
print(json.dumps(dict(compiled=sorted(Path(name).stem for name in compiled), file=launcher_copy.ACTION_COPY.__class__.__name__,
                      where=launcher_copy.follow_language.__code__.co_filename, on=bool(code and code._tree))))
'''


class LauncherCodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.master = Path(cls.folder.name) / 'master'
        (cls.master / 'freevideo_engine').mkdir(parents=True)
        for path in (ROOT / 'freevideo_engine').glob('*.py'):
            shutil.copy(path, cls.master / 'freevideo_engine')
        for name in ('locales', 'assets'):
            if (ROOT / 'freevideo_engine' / name).is_dir():
                shutil.copytree(ROOT / 'freevideo_engine' / name, cls.master / 'freevideo_engine' / name)

    def setUp(self):
        self.home = Path(tempfile.mkdtemp(dir=self.folder.name))
        self.tree = self.version(ONE)

    def version(self, name):
        return Path(shutil.copytree(self.master, self.home / 'source-overlay' / name))

    def start(self, do='open', tree=None, *more):
        result = subprocess.run([sys.executable, '-c', START, str(tree or self.tree), do, *map(str, more)], capture_output=True, text=True,
                                env=dict(os.environ, FREEVIDEO_LAUNCHER_HOME=str(self.home), PYTHONPATH=''), timeout=60, cwd=self.home)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        return json.loads(result.stdout.splitlines()[-1])

    def kept(self, name=ONE):
        return self.home / 'source-compiled' / (name + '.bin')

    def test_the_second_opening_compiles_nothing_but_the_first_two(self):
        first = self.start('save')
        self.assertGreater(len(first['compiled']), 10)
        before = sorted(str(path.relative_to(self.tree)) for path in self.tree.rglob('*'))
        second = self.start()
        self.assertEqual(second['compiled'], ['__init__', 'launcher_code'])
        self.assertEqual(second['where'], first['where'])
        # The bootstrap takes no folder with a file the signed list does not have.
        self.assertEqual(before, sorted(str(path.relative_to(self.tree)) for path in self.tree.rglob('*')))
        self.assertFalse(list(self.tree.rglob('__pycache__')))

    def test_a_damaged_file_is_as_none_and_is_written_again(self):
        self.start('save')
        whole = self.kept().read_bytes()
        for data in (b'', whole[:-1000], whole[:900] + b'xxxx' + whole[904:], b'\0\0\0\0' + whole[4:]):
            with self.subTest(len(data)):
                self.kept().write_bytes(data)
                self.assertGreater(len(self.start('save')['compiled']), 10)
                self.assertEqual(self.start()['compiled'], ['__init__', 'launcher_code'])

    def test_one_version_never_reads_what_another_compiled(self):
        self.start('save')
        other = self.version(TWO)
        shutil.copy(self.kept(), self.kept(TWO))
        said = self.start(tree=other)
        self.assertGreater(len(said['compiled']), 10)
        self.assertIn(TWO, said['where'])

    def test_an_update_is_compiled_when_it_is_made_ready(self):
        other = self.version(TWO)
        with (other / 'freevideo_engine' / 'launcher_settings.py').open('a', encoding='utf-8') as stream:
            stream.write('\nNEW = 1\n')
        self.start('ahead', None, other)
        said = self.start(tree=other)
        self.assertEqual(said['compiled'], ['__init__', 'launcher_code'])
        self.assertIn(TWO, said['where'])

    def test_what_cannot_be_compiled_ahead_is_no_failed_update(self):
        other = self.version(TWO)
        (other / 'freevideo_engine' / 'launcher_settings.py').write_text('a b', encoding='utf-8')
        self.start('ahead', None, other)
        self.assertFalse(self.kept(TWO).exists())

    def test_only_the_last_versions_are_kept(self):
        folder = self.home / 'source-compiled'
        folder.mkdir()
        names = ['0.9.%d-%016d.bin' % (n, n) for n in range(5)]
        for n, name in enumerate(names):
            (folder / name).write_bytes(b'x')
            os.utime(folder / name, (1000 + n, 1000 + n))
        (folder / 'note.txt').write_text('mine', encoding='utf-8')
        self.start('save')
        self.assertEqual(sorted(path.name for path in folder.iterdir()), sorted([*names[-2:], ONE + '.bin', 'note.txt']))

    def test_a_checkout_and_a_whole_package_are_left_alone(self):
        said = self.start('checkout')
        self.assertFalse(said['on'])
        self.assertFalse((self.home / 'source-compiled').exists())


if __name__ == '__main__':
    unittest.main()
