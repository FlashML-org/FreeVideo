"""Windows only: an offline package imported into a very deep folder, whatever the system's long-path setting."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile

from freevideo_engine import offline_packages as packs
from freevideo_engine.long_paths import PREFIX, extended, path_chars, plain
from freevideo_engine.runtime_alias import system_long_paths

# The longest path in the Environment package, 198 characters.
LONGEST = ('python/Lib/site-packages/torch-2.13.0+cu130.dist-info/licenses/third_party/kineto/libkineto/third_party/'
           'dynolog/third_party/prometheus-cpp/3rdparty/civetweb/src/third_party/duktape-1.5.2/LICENSE.txt')


def archive(folder, name, contents, config=None):
    rows = [dict(path=key, bytes=len(value), sha256=hashlib.sha256(value).hexdigest()) for key, value in contents.items()]
    if config is None:
        marker, value = 'offline-package.json', dict(schema_version=1, kind='models', variant='common', files=rows)
    else:
        marker, value = 'runtime.json', dict(schema_version=2, files=rows, configuration=config,
                                             dependency_id=packs.dependency_id(), runtime_id=packs.runtime_id())
    out = folder / name
    with zipfile.ZipFile(out, 'w') as z:
        for key, body in dict(contents, **{marker: json.dumps(value).encode()}).items():
            z.writestr(packs.PREFIX + key, body)
    return out


def leftovers(root):
    return [name for _, _, names in os.walk(extended(root)) for name in names if name.endswith('.importing')]


@unittest.skipUnless(os.name == 'nt', 'Native Windows path limits')
class DeepFolderImportTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='fv-lp-'))
        self.addCleanup(shutil.rmtree, extended(self.base), True)
        folder = self.base / '长路径实测 FreeVideo'
        while path_chars(folder) < 210:
            folder /= '很深的 文件夹'
        self.destination = folder / '离线安装'
        os.makedirs(extended(self.destination))
        print('system long paths:', system_long_paths(), '| chosen folder:', path_chars(self.destination), 'characters')

    def runtime(self):
        config = dict(python='python/python.exe', comfy='ComfyUI', vdn='engine/vendor/vdn',
                      model_root='models/base', encoder_root='models/encoder')
        return archive(self.base, '环境.zip', {
            'python/python.exe': b'not executable', 'ComfyUI/main.py': b'# fixture', 'ComfyUI/folder_paths.py': b'',
            'ComfyUI/comfy/sd.py': b'# encoder library', 'ComfyUI/utils/extra_config.py': b'# paths',
            'engine/vendor/vdn/config.py': b'', LONGEST: b'licence text'}, config)

    def models(self):
        return archive(self.base, '公用.zip', {'models/base/config.json': b'{}', 'models/encoder/weights.bin': b'encoder'})

    def test_runtime_and_models_import_into_a_deep_unicode_folder(self):
        for path, deep, body in ((self.runtime(), LONGEST, b'licence text'),
                                 (self.models(), 'models/encoder/weights.bin', b'encoder')):
            row = packs.import_archive(path, self.destination)
            self.assertNotIn(PREFIX, row['root'])
            target = Path(row['root']) / deep
            with open(extended(target), 'rb') as stream:
                self.assertEqual(stream.read(), body)
            self.assertEqual(leftovers(row['root']), [])
            if deep == LONGEST:
                self.assertGreater(path_chars(target), 400)  # Far beyond the limit, under the short folders too.
                if not system_long_paths():
                    # The system itself refuses this path to any other program.
                    other = subprocess.run([sys.executable, '-I', '-c', 'import sys; open(sys.argv[1])', plain(target)],
                                           capture_output=True, text=True, encoding='utf-8', errors='replace')
                    self.assertIn('FileNotFoundError', other.stderr)

    def test_an_import_the_release_left_unfinished_is_completed(self):
        if system_long_paths():
            self.skipTest('The system accepts long paths, so the released importer works here.')
        from tests.test_long_paths import baseline_module
        try:
            baseline = baseline_module('offline_packages')
        except Exception as error:
            self.skipTest('Released source unavailable: %r' % error)
        runtime = self.runtime()
        with self.assertRaises(OSError) as caught:
            baseline.import_archive(runtime, self.destination)
        print('released importer:', repr(caught.exception)[:300])
        row = packs.import_archive(runtime, self.destination)
        with open(extended(Path(row['root']) / LONGEST), 'rb') as stream:
            self.assertEqual(stream.read(), b'licence text')
        self.assertEqual(leftovers(row['root']), [])


@unittest.skipUnless(os.name == 'nt', 'Native Windows path limits')
class LongPathProcessTests(unittest.TestCase):
    """A process started from a runtime's short folder opens that runtime's real, long paths."""

    def test_a_marked_process_opens_makes_and_stores_under_a_long_ordinary_path(self):
        from freevideo_engine.long_paths import VIEW_ENV
        base = Path(os.path.realpath(tempfile.mkdtemp(prefix='fv-lpp-')))
        self.addCleanup(shutil.rmtree, extended(base), True)
        deep = base
        while path_chars(deep) < 300:
            deep /= '很深的 文件夹'
        os.makedirs(extended(deep))
        target = deep / 'value.txt'
        with open(extended(target), 'w') as stream:
            stream.write('7')
        # What the engine does under its real folder: read a setting, make a session folder as
        # pathlib does, keep a database, all with the ordinary spelling.
        code = ('import os, sqlite3, sys\n'
                'from pathlib import Path\n'
                'import freevideo_engine\n'
                'from freevideo_engine import long_paths, runtime_alias\n'
                'if sys.argv[2:]:\n'
                '    import ctypes\n'
                '    ntdll = ctypes.WinDLL("ntdll")\n'
                '    ntdll.RtlGetCurrentPeb.restype = ctypes.c_void_p\n'
                '    ctypes.c_ubyte.from_address(ntdll.RtlGetCurrentPeb() + 3).value &= 0x7f\n'
                'target = Path(sys.argv[1])\n'
                'print(target.read_text())\n'
                '(target.parent / "sessions" / ("interactive-" + "a" * 32)).mkdir(parents=True, mode=0o700)\n'
                'sqlite3.connect(str(target.parent / "sessions" / "history.sqlite")).execute("create table t(x)")\n'
                'print(len(os.listdir(target.parent)))\n'
                'print(long_paths.system_setting(), runtime_alias.system_long_paths())\n')
        root = Path(__file__).resolve().parents[1]

        def child(environment, *former):
            return subprocess.run([sys.executable, '-B', '-c', code, plain(target), *former], env=environment, cwd=root,
                                  capture_output=True, text=True, encoding='utf-8', errors='replace')
        ordinary = {name: value for name, value in os.environ.items() if name != VIEW_ENV}
        system = system_long_paths()
        marked = child(dict(ordinary, **{VIEW_ENV: 'C:\\fv-short|' + plain(base)}))
        self.assertEqual(marked.returncode, 0, marked.stderr[-800:])
        # The system's own answer is kept: whether a runtime needs its short folder does not change.
        self.assertEqual(marked.stdout.split(), ['7', '2', str(system), str(system)])
        shutil.rmtree(extended(deep / 'sessions'))
        unmarked = child(ordinary)      # every process accepts them, not only one that starts from a short folder
        self.assertEqual(unmarked.returncode, 0, unmarked.stderr[-800:])
        self.assertEqual(unmarked.stdout.split(), marked.stdout.split())
        if not system:
            shutil.rmtree(extended(deep / 'sessions'))
            former = child(ordinary, 'without what the import changes')
            self.assertNotEqual(former.returncode, 0, 'The limit is not in effect here: ' + former.stdout)
            self.assertIn('FileNotFoundError', former.stderr)
            print('refused without it, as it should be:', former.stderr.strip().splitlines()[-1][:120])

    def test_a_marked_process_loads_a_library_named_by_its_real_long_path(self):
        import subprocess
        import sys
        from freevideo_engine import runtime_alias
        from freevideo_engine.long_paths import VIEW_ENV
        base = Path(os.path.realpath(tempfile.mkdtemp(prefix='fv-lpl-')))
        self.addCleanup(shutil.rmtree, extended(base), True)
        real = base / 'real'
        while path_chars(real) < 300:
            real /= '很深的 文件夹'
        os.makedirs(extended(real))
        source = next(path for path in sorted((Path(sys.base_prefix) / 'DLLs').glob('*.pyd'))
                      if path.name.split('.')[0] not in sys.modules)
        shutil.copyfile(source, extended(real / source.name))
        short = base / 's'
        runtime_alias._backend.close(runtime_alias._backend.create(Path(plain(real)), short))
        self.addCleanup(os.rmdir, short)
        # What a package does that resolves its library before loading it.
        code = ('import ctypes, os, sys\n'
                'import freevideo_engine\n'
                'resolved = os.path.realpath(sys.argv[1])\n'
                'ctypes.CDLL(resolved)\n'
                'print(len(resolved))\n')
        root = Path(__file__).resolve().parents[1]
        done = subprocess.run([sys.executable, '-B', '-c', code, str(short / source.name)], cwd=root,
                              env=dict(os.environ, **{VIEW_ENV: '%s|%s' % (short, plain(real))}),
                              capture_output=True, text=True, encoding='utf-8', errors='replace')
        self.assertEqual(done.returncode, 0, done.stderr[-800:])
        self.assertGreater(int(done.stdout.split()[-1]), 300)
