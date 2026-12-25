"""Windows, with the real uv that setup pins: environments are made in folders with unusual names, and one that a program still
uses is moved out of the way and made again. No package is downloaded; uv itself is, unless FREEVIDEO_TEST_UV names it.
"""
import base64
import csv
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile

import freevideo_engine
from freevideo_engine import environments

PYTHON = 'Scripts/python.exe' if os.name == 'nt' else 'bin/python'
ODD = ('测试 Ⅰ', '①', '２', 'H²', 'Ⅰ/FreeVideo ①')
ORDINARY = ('测试 一二三', 'my videos', 'FreeVideo')
ASK = "print('up', flush=True); input()"
# Opened as most programs open a file they write: nobody else may delete or rename it.
HOLD = "import sys; stream = open(sys.argv[1], 'rb'); print('up', flush=True); input()"
FETCHED = tempfile.TemporaryDirectory()


def tool():
    """The uv of this source, checked against its hash."""
    if os.environ.get('FREEVIDEO_TEST_UV'):
        return os.environ['FREEVIDEO_TEST_UV']
    if not tool.path:
        versions = json.loads((Path(freevideo_engine.__file__).parent / 'bootstrap_versions.json').read_text(encoding='utf-8'))
        row = environments.bootstrap_versions(versions)['uv']
        for left in (2, 1, 0):
            try:
                with urllib.request.urlopen(row['url'], timeout=120) as answer:
                    data = answer.read()
                break
            except (OSError, EOFError, http.client.HTTPException) as error:
                print('  uv was not downloaded: %r' % error, flush=True)
                if not left:
                    raise
                time.sleep(10)
        assert hashlib.sha256(data).hexdigest() == row['sha256'], 'uv is not the pinned file'
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            name, = [name for name in archive.namelist() if name.rpartition('/')[2] == 'uv.exe']
            path = Path(FETCHED.name).resolve() / 'uv.exe'
            path.write_bytes(archive.read(name))
        tool.path = str(path)
    return tool.path


tool.path = ''


def wheel(folder):
    files = {'folder_demo/__init__.py': b'VERSION = 1\n',
             'folder_demo-1.0.dist-info/METADATA': b'Metadata-Version: 2.1\nName: folder_demo\nVersion: 1.0\n',
             'folder_demo-1.0.dist-info/WHEEL': b'Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n'}
    record = io.StringIO()
    rows = csv.writer(record, lineterminator='\n')
    for name, data in files.items():
        rows.writerow([name, 'sha256=' + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode(), len(data)])
    rows.writerow(['folder_demo-1.0.dist-info/RECORD', '', ''])
    with zipfile.ZipFile(folder / 'folder_demo-1.0-py3-none-any.whl', 'w') as archive:
        for name, data in {**files, 'folder_demo-1.0.dist-info/RECORD': record.getvalue()}.items():
            archive.writestr(name, data)


class RealEnvironments(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.env = dict(os.environ, UV_CACHE_DIR=str(self.base / 'cache'), UV_NO_CONFIG='1', UV_PYTHON_DOWNLOADS='never', UV_OFFLINE='1')

    def uv(self, *command, near=False):
        command, cwd = [tool(), *(str(item) for item in command)], None
        if near:
            command, cwd = environments.uv_file_arguments(command)
        result = subprocess.run(command, cwd=cwd, env=self.env, capture_output=True, encoding='utf-8', errors='replace', timeout=120)
        return result.returncode, result.stdout + result.stderr

    def works(self, folder):
        said = subprocess.run([str(folder / PYTHON), '-I', '-X', 'utf8', '-c', 'import sys; print(sys.prefix)'],
                              capture_output=True, encoding='utf-8', timeout=60)
        self.assertEqual(said.stdout.strip(), str(folder), said.stderr)

    def start(self, *command, **more):
        child = subprocess.Popen([str(item) for item in command], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, **more)

        def end():
            if child.poll() is None:
                child.kill()
            child.communicate()
        self.addCleanup(end)
        self.assertEqual(child.stdout.readline().strip(), 'up')
        return child, end

    def refused(self, folder):
        """What uv says when it may not delete the environment: the words setup looks for."""
        from freevideo_engine.environment_aside import not_cleared
        code, said = self.uv('venv', '--python', sys.executable, '--clear', folder)
        print('  uv: exit code %d\n    %s' % (code, said.strip().replace(str(self.base), '...').replace('\n', '\n    ')), flush=True)
        self.assertNotEqual(code, 0, 'this system deletes a file in use')
        self.assertTrue(not_cleared(said), said)

    def test_folders_with_unusual_names(self):
        """The whole path of a Python in such a folder ends uv 0.9.0 with exit code 101; the way setup names it does not."""
        for name in (*ODD, *ORDINARY):
            with self.subTest(name=name):
                root = self.base / name / 'FreeVideo-engine'
                (root / 'wheels').mkdir(parents=True)
                wheel(root / 'wheels')
                (root / 'pins.txt').write_text('folder_demo==1.0\n', encoding='utf-8')
                python = root / 'envs/unified' / PYTHON
                self.assertEqual(self.uv('venv', '--python', sys.executable, root / 'envs/unified', near=True)[0], 0)
                plain = self.uv('pip', 'freeze', '--python', python)
                self.assertEqual(plain[0], 101 if name in ODD else 0, plain[1][-600:])
                for command in (['pip', 'install', '--python', python, '--no-index', '--find-links', root / 'wheels', 'folder_demo', '-c', root / 'pins.txt'],
                                ['pip', 'check', '--python', python], ['venv', '--python', python, root / 'envs/page']):
                    code, said = self.uv(*command, near=True)
                    self.assertEqual(code, 0, said[-1500:])
                self.assertIn('folder-demo==1.0', self.uv('pip', 'freeze', '--python', python, near=True)[1])
                self.works(root / 'envs/unified')
                self.works(root / 'envs/page')

    @unittest.skipUnless(os.name == 'nt', 'only Windows keeps a file that is in use')
    def test_an_environment_whose_python_still_runs_is_made_again(self):
        from freevideo_engine import environment_aside, version_cleanup
        folder = self.base / 'envs' / 'unified'
        self.assertEqual(self.uv('venv', '--python', sys.executable, folder)[0], 0)
        running, end = self.start(folder / PYTHON, '-I', '-c', ASK)
        self.refused(folder)
        environment_aside.set_aside(folder)
        self.assertFalse((folder / PYTHON).exists())
        code, said = self.uv('venv', '--python', sys.executable, '--allow-existing' if folder.exists() else '--clear', folder)
        self.assertEqual(code, 0, said)
        self.works(folder)
        self.assertIsNone(running.poll(), 'the program that still ran was stopped')
        self.assertEqual(len(list(folder.parent.iterdir())), 2, 'what is still held waits beside it')
        end()
        for _ in range(40):         # Windows lets go of a program's file a moment after its end; setup looks again at each start
            version_cleanup.finish_retired(folder.parent, self.base, environment_aside.NAMES)
            if len(list(folder.parent.iterdir())) == 1:
                break
            time.sleep(.5)
        self.assertEqual([path.name for path in folder.parent.iterdir()], ['unified'])
        self.works(folder)

    @unittest.skipUnless(os.name == 'nt', 'only Windows keeps a folder that is in use')
    def test_a_folder_that_is_open_itself_stays_empty_and_is_used_again(self):
        from freevideo_engine import environment_aside
        folder = self.base / 'envs' / 'unified'
        self.assertEqual(self.uv('venv', '--python', sys.executable, folder)[0], 0)
        self.start(sys.executable, '-I', '-c', ASK, cwd=str(folder / 'Scripts'))        # as a terminal opened there
        self.refused(folder)
        environment_aside.set_aside(folder)
        self.assertEqual([path.name for path in folder.rglob('*')], ['Scripts'])
        code, said = self.uv('venv', '--python', sys.executable, '--allow-existing', folder)
        self.assertEqual(code, 0, said)
        self.works(folder)

    @unittest.skipUnless(os.name == 'nt', 'only Windows keeps a file that is in use')
    def test_a_file_another_program_has_open_is_named_with_that_program(self):
        from freevideo_engine import environment_aside
        from freevideo_engine.file_holders import held_by
        from freevideo_engine.long_paths import plain
        folder = self.base / 'envs' / 'unified'
        self.assertEqual(self.uv('venv', '--python', sys.executable, folder)[0], 0)
        other, end = self.start(sys.executable, '-I', '-c', HOLD, folder / 'pyvenv.cfg')
        with self.assertRaises(OSError) as caught:
            environment_aside.set_aside(folder)
        self.assertEqual(Path(caught.exception.filename).name, 'pyvenv.cfg')
        said = held_by([plain(caught.exception.filename)])
        print('  held_by: %s' % said, flush=True)
        self.assertIn('(pid %d)' % other.pid, said)
        end()
        environment_aside.set_aside(folder)
        self.assertFalse(folder.exists())


if __name__ == '__main__':
    unittest.main()
