"""Host guards and optional release fixtures for path regression tests only."""
from contextlib import contextmanager, ExitStack
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch


# Fields the archived releases predate: LAN access, the launcher run given to ComfyUI, and the native-TLS and
# revocation fallback reports.
LAN_FIELDS = ('lan_access', 'lan_port', 'lan_status', 'selection', 'FREEVIDEO_PROXY_HOP_SECRET', 'FREEVIDEO_LAUNCHER_SESSION',
              'native_tls_fallback', 'revocation_best_effort', 'python_reinstall', 'foreign_checkout', 'git_url_rewrite')


def without_lan_additions(new, baseline):
    """Drop the LAN-access fields the compared baseline predates; everything else must still match."""
    if isinstance(new, dict) and isinstance(baseline, dict):
        return {k: without_lan_additions(v, baseline.get(k)) for k, v in new.items()
                if k in baseline or k not in LAN_FIELDS}
    if isinstance(new, (list, tuple)) and isinstance(baseline, (list, tuple)) and len(new) == len(baseline):
        return tuple(without_lan_additions(a, b) for a, b in zip(new, baseline)) if isinstance(new, tuple) \
            else [without_lan_additions(a, b) for a, b in zip(new, baseline)]
    return new


SIMULATION_REASON = (
    'Simulate Windows path limits on POSIX; native Windows is covered by '
    'tests/test_*_windows.py'
)
SIMULATION_MODULES = (
    'test_long_paths', 'test_long_paths_launcher', 'test_runtime_alias',
    'test_offline_packages', 'test_package_cleanup', 'test_version_cleanup',
)


def host_is_windows():
    # Mock this helper, never os.name itself: pathlib must retain its host type.
    return os.name == 'nt'


def posix_windows_simulation(target):
    target.__posix_windows_simulation__ = True
    return unittest.skipIf(host_is_windows(), SIMULATION_REASON)(target)


def baseline_source(repository, name, revision):
    try:
        return subprocess.check_output(
            ['git', 'show', revision + ':freevideo_engine/' + name + '.py'],
            cwd=repository, stderr=subprocess.PIPE)
    except (OSError, subprocess.CalledProcessError) as error:
        raise unittest.SkipTest(
            'Baseline %s unavailable: git show failed (%s); full private history is required'
            % (revision, type(error).__name__)) from error


@contextmanager
def baseline_tree(repository, revision='3ce2199e'):
    # Register cleanup before either external command. No checkout or Git
    # environment overrides; both exported and shallow trees may lack history.
    with tempfile.TemporaryDirectory(prefix='fv-release-') as folder:
        folder = Path(folder)
        tree = folder / 'tree'
        tree.mkdir()
        archive = folder / 'baseline.tar'
        for command in (
                ['git', 'archive', '--format=tar', '--output=' + str(archive), revision],
                ['tar', '-xf', str(archive), '-C', str(tree)]):
            try:
                subprocess.run(command, cwd=repository, check=True, capture_output=True)
            except (OSError, subprocess.CalledProcessError) as error:
                raise unittest.SkipTest(
                    'Baseline %s unavailable: %s failed (%s); release history, git and tar are required'
                    % (revision, command[0], type(error).__name__)) from error
        yield tree


def check_optional_baselines(case, repository):
    """Prove missing git, commits and tar are skips, without changing Git state."""
    for error in (FileNotFoundError('git'), subprocess.CalledProcessError(128, ['git', 'show'])):
        with patch.object(subprocess, 'check_output', side_effect=error):
            with case.assertRaisesRegex(unittest.SkipTest, 'Baseline .* git show failed'):
                baseline_source(repository, 'offline_packages', 'absent-fixture')
        with patch.object(subprocess, 'run', side_effect=error):
            with case.assertRaisesRegex(unittest.SkipTest, 'Baseline .* git failed'):
                with baseline_tree(repository):
                    case.fail('Unavailable baseline must not be yielded')
    def no_tar(command, **kwargs):
        if command[0] == 'tar':
            raise FileNotFoundError('tar')
        return subprocess.CompletedProcess(command, 0)
    with patch.object(subprocess, 'run', side_effect=no_tar):
        with case.assertRaisesRegex(unittest.SkipTest, 'Baseline .* tar failed'):
            with baseline_tree(repository):
                case.fail('Missing extractor must skip')


def check_windows_simulation_skips(case):
    """Re-evaluate the real decorators as nt, then run every marked test."""
    selected = []
    tests_dir = Path(__file__).resolve().parent
    with patch(__name__ + '.host_is_windows', return_value=True):
        for name in SIMULATION_MODULES:
            spec = importlib.util.spec_from_file_location('_nt_skip_' + name, tests_dir / (name + '.py'))
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            suite = unittest.defaultTestLoader.loadTestsFromModule(module)
            for group in suite:
                for test in group:
                    method = getattr(test, test._testMethodName)
                    if (getattr(type(test), '__posix_windows_simulation__', False)
                            or getattr(method, '__posix_windows_simulation__', False)):
                        case.assertTrue(getattr(type(test), '__unittest_skip__', False)
                                        or getattr(method, '__unittest_skip__', False), test.id())
                        selected.append(test)
    case.assertTrue(selected)
    # A skip must occur before setUp, temporary fixtures and patch startup.
    with patch('unittest.mock._patch.start', side_effect=AssertionError('Skipped test started a patch')), \
            patch.object(ExitStack, 'enter_context', side_effect=AssertionError('Skipped test entered a patch')), \
            patch.object(tempfile, 'TemporaryDirectory', side_effect=AssertionError('Skipped test made a fixture')):
        result = unittest.TestResult()
        unittest.TestSuite(selected).run(result)
        from tests.fake_long_paths import ExtendedFilesystem
        with patch(__name__ + '.host_is_windows', return_value=True), \
                patch.object(ExtendedFilesystem, '_install') as install:
            with case.assertRaises(unittest.SkipTest) as skipped:
                with ExtendedFilesystem(tests_dir):
                    case.fail('The backend itself must refuse native Windows')
            case.assertEqual(str(skipped.exception), SIMULATION_REASON)
            install.assert_not_called()
    case.assertEqual(result.testsRun, len(selected))
    case.assertEqual(len(result.skipped), len(selected))
    case.assertEqual(result.errors, [])
    case.assertEqual(result.failures, [])


def check_fake_failure_isolation(case):
    """An entry failure and a failing setUp must not poison the next TestCase."""
    if host_is_windows():
        return  # The virtual POSIX filesystem must never be installed on nt.
    import builtins
    import importlib
    import io
    import sqlite3
    from freevideo_engine import long_paths, runtime_alias
    from tests.fake_long_paths import ExtendedFilesystem
    from tests.test_runtime_alias import AliasFixture

    watched = [(builtins, 'open'), (io, 'open'), (sqlite3, 'connect')]
    watched += [(os, name) for name in ExtendedFilesystem.OS_FUNCTIONS if hasattr(os, name)]
    watched += [(long_paths, 'extended'), (long_paths, 'is_windows')]
    for name in ExtendedFilesystem.MODULES:
        module = importlib.import_module('freevideo_engine.' + name)
        if hasattr(module, 'plain'):
            watched.append((module, 'plain'))
    originals = [(owner, name, getattr(owner, name)) for owner, name in watched]
    backend = runtime_alias._backend
    reserve = runtime_alias.ALIAS_ROOT_RESERVE
    environment_alias = os.environ.get('FREEVIDEO_RUNTIME_ALIAS')

    def restored():
        for owner, name, original in originals:
            case.assertIs(getattr(owner, name), original, name)
        case.assertIs(runtime_alias._backend, backend)
        case.assertEqual(runtime_alias.ALIAS_ROOT_RESERVE, reserve)
        case.assertTrue(os.environ.get('FREEVIDEO_RUNTIME_ALIAS') == environment_alias)
        case.assertEqual(runtime_alias.system_long_paths.cache_info().currsize, 0)
        case.assertEqual(runtime_alias._manifest_longest.cache_info().currsize, 0)

    class BrokenEntry(ExtendedFilesystem):
        def _install(self):
            super()._install()
            # Same late AttributeError as the old statvfs failure, after all
            # global I/O patches; also exercises subclass entry rollback.
            self.stack.enter_context(patch.object(os, '_missing_long_path_fixture'))

    with tempfile.TemporaryDirectory() as folder:
        with case.assertRaises(AttributeError):
            with BrokenEntry(folder):
                case.fail('Broken entry must raise')
        restored()

    class FailingSetup(AliasFixture):
        def setUp(self):
            super().setUp()
            filesystem = self.enterContext(ExtendedFilesystem(self.root))
            (filesystem.io_path(self.root) / 'keep.txt').read_bytes()
            runtime_alias.system_long_paths()
            runtime_alias._manifest_longest(str(self.root / 'portable.json'), 0, 0)
            raise RuntimeError('intentional fake-backend setup failure')
        def runTest(self):
            case.fail('Failed setUp must not reach the body')

    class OrdinaryTest(unittest.TestCase):
        def runTest(self):
            restored()
            with tempfile.TemporaryDirectory() as folder:
                target = Path(folder) / 'ordinary.txt'
                target.write_bytes(b'ordinary after failure')
                case.assertEqual(target.read_bytes(), b'ordinary after failure')
                case.assertTrue(target.stat().st_size)
                case.assertEqual([p.name for p in Path(folder).iterdir()], ['ordinary.txt'])
                with sqlite3.connect(str(Path(folder) / 'ordinary.sqlite3')) as db:
                    case.assertEqual(db.execute('select 1').fetchone(), (1,))

    result = unittest.TestResult()
    unittest.TestSuite([FailingSetup(), OrdinaryTest()]).run(result)
    case.assertEqual(result.testsRun, 2)
    case.assertEqual(len(result.errors), 1, 'Only the intentional failure is allowed')
    case.assertEqual(result.errors[0][0].__class__, FailingSetup)
    case.assertIn('intentional fake-backend setup failure', result.errors[0][1])
    case.assertEqual(result.failures, [])
    case.assertEqual(result.skipped, [])
    restored()
