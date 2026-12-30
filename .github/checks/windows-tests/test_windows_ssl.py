"""A Windows root certificate that OpenSSL cannot parse must not stop FreeVideo's processes, or ComfyUI, from importing aiohttp."""
import ast
import base64
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from freevideo_engine import comfy_launcher_runtime as launcher

SOURCE = Path(__file__).resolve().parents[1]
FIX = SOURCE / 'freevideo_engine' / 'windows_ssl.py'
VALID = ssl.PEM_cert_to_DER_cert('''-----BEGIN CERTIFICATE-----
MIIBkjCCATmgAwIBAgIUSyZIikUmaWzYYwzp3xeGtEhmaowwCgYIKoZIzj0EAwIw
HjEcMBoGA1UEAwwTRnJlZVZpZGVvIHRlc3Qgcm9vdDAgFw0yNjEwMjgxMjE5MTda
GA8yMTI2MTAwNDEyMTkxN1owHjEcMBoGA1UEAwwTRnJlZVZpZGVvIHRlc3Qgcm9v
dDBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABHy8xLgJjc8dz3owIRX7c0lrmyVw
wrgAhdoFN5nqF3ONwFuXEx/wNZvBH+C0TMc52k4LHHpn/DnKW00gfNgqnvSjUzBR
MB0GA1UdDgQWBBQABlSWR4wogjvP6JHdvbpJ1j7pcDAfBgNVHSMEGDAWgBQABlSW
R4wogjvP6JHdvbpJ1j7pcDAPBgNVHRMBAf8EBTADAQH/MAoGCCqGSM49BAMCA0cA
MEQCIBROFLFI3mR3TwXe8hNGw+9G/e3mZZHQOnfOS1uWPhHeAiBS5ylCrIrPZMxB
Gmx0RpwdvIHM8I4vb0F5solfvY9I+g==
-----END CERTIFICATE-----
''')
# A well-formed outer SEQUENCE around a broken inner element: OpenSSL reports "nested asn1 error".
BAD = b'\x30\x82\x00\x10\x02\x01' + b'\xff' * 14


def cpython_load(self, storename, purpose):
    """CPython's SSLContext._load_windows_store_certs: every certificate of the store in one block."""
    certs = bytearray()
    try:
        for cert, encoding, trust in ssl.enum_certificates(storename):
            if encoding == 'x509_asn' and (trust is True or purpose.oid in trust):
                certs.extend(cert)
    except PermissionError:
        return
    if certs:
        self.load_verify_locations(cadata=certs)


class WindowsStore(unittest.TestCase):
    def setUp(self):
        self.store = []
        for patcher in (mock.patch.object(sys, 'platform', 'win32'),
                        mock.patch.object(ssl.SSLContext, '_load_windows_store_certs', cpython_load, create=True),
                        mock.patch.object(ssl, 'enum_certificates', lambda name: list(self.store), create=True),
                        mock.patch.object(ssl.SSLContext, '_windows_cert_stores', ('ROOT',), create=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def apply(self):
        spec = importlib.util.spec_from_file_location('freevideo_windows_ssl_under_test', FIX)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def default_context_certificates(self):
        with mock.patch.object(ssl.SSLContext, 'set_default_verify_paths', lambda self: None):
            return len(ssl.create_default_context().get_ca_certs())

    def test_precondition_one_unreadable_certificate_fails_the_whole_store(self):
        self.store = [(VALID, 'x509_asn', True), (BAD, 'x509_asn', True)]
        with self.assertRaisesRegex(ssl.SSLError, 'ASN1'):
            self.default_context_certificates()

    def test_readable_certificates_stay_trusted_when_one_is_unreadable(self):
        self.store = [(BAD, 'x509_asn', True), (VALID, 'x509_asn', True), (BAD, 'x509_asn', True)]
        self.apply()
        self.assertEqual(self.default_context_certificates(), 1)
        self.assertEqual(self.default_context_certificates(), 1)

    def test_store_without_a_bad_certificate_takes_the_original_path(self):
        self.store = [(VALID, 'x509_asn', True)]
        self.apply()
        loads, original = [], ssl.SSLContext.load_verify_locations

        def counting(context, *args, **kwargs):
            loads.append(kwargs)
            return original(context, *args, **kwargs)
        with mock.patch.object(ssl.SSLContext, 'load_verify_locations', counting):
            self.assertEqual(self.default_context_certificates(), 1)
        self.assertEqual(len(loads), 1)

    def test_empty_store_takes_the_original_path_without_loading_certificates(self):
        self.apply()
        with mock.patch.object(ssl.SSLContext, 'load_verify_locations') as load:
            self.assertEqual(self.default_context_certificates(), 0)
        load.assert_not_called()

    def test_bad_certificates_do_not_disable_tls_verification(self):
        self.store = [(BAD, 'x509_asn', True), (VALID, 'x509_asn', True)]
        self.apply()
        with mock.patch.object(ssl.SSLContext, 'set_default_verify_paths', lambda self: None):
            context = ssl.create_default_context()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_fallback_preserves_matching_purpose_and_ignores_other_encodings(self):
        for encoding, expected in (('x509_asn', 1), ('pkcs_7_asn', 0)):
            with self.subTest(encoding=encoding):
                # Use a parseable certificate for both encodings, so accidentally
                # accepting a non-X509 entry cannot pass by failing its DER parse.
                self.store = [(BAD, 'x509_asn', True),
                              (VALID, encoding, frozenset({ssl.Purpose.SERVER_AUTH.oid}))]
                with mock.patch.object(ssl.SSLContext, '_load_windows_store_certs', cpython_load):
                    self.apply()
                    self.assertEqual(self.default_context_certificates(), expected)

    def test_fallback_cache_is_separate_for_each_store_and_purpose(self):
        self.apply()

        def certificates(name):
            return [(BAD, 'x509_asn', True)] + ([(VALID, 'x509_asn', frozenset({ssl.Purpose.SERVER_AUTH.oid}))]
                                               if name == 'ROOT' else [])
        with mock.patch.object(ssl, 'enum_certificates', certificates):
            for store, purpose, expected in (('ROOT', ssl.Purpose.SERVER_AUTH, 1),
                                             ('CA', ssl.Purpose.SERVER_AUTH, 0),
                                             ('ROOT', ssl.Purpose.CLIENT_AUTH, 0)):
                with self.subTest(store=store, purpose=purpose):
                    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                    context._load_windows_store_certs(store, purpose)
                    self.assertEqual(len(context.get_ca_certs()), expected)

    def test_new_context_does_not_trust_a_root_removed_from_the_windows_store(self):
        self.store = [(BAD, 'x509_asn', True), (VALID, 'x509_asn', True)]
        self.apply()
        self.assertEqual(self.default_context_certificates(), 1)
        # An administrator removes a root while this process is still running.
        # Each new default context must respect the current Windows trust store.
        self.store = [(BAD, 'x509_asn', True)]
        self.assertEqual(self.default_context_certificates(), 0)

    def test_non_ssl_errors_are_not_silently_swallowed(self):
        self.apply()
        with mock.patch.object(ssl, 'enum_certificates', side_effect=OSError('store unavailable')):
            with self.assertRaisesRegex(OSError, 'store unavailable'):
                self.default_context_certificates()

    def test_permission_denied_during_fallback_leaves_an_empty_store(self):
        self.apply()
        with mock.patch.object(ssl, 'enum_certificates',
                               side_effect=[[(BAD, 'x509_asn', True)], PermissionError('store')]):
            self.assertEqual(self.default_context_certificates(), 0)

    def test_windows_without_the_private_ssl_hook_is_unchanged(self):
        module = self.apply()
        with mock.patch.object(ssl.SSLContext, '_load_windows_store_certs', None):
            self.assertFalse(module.tolerate_unreadable_store_certificates())

    def test_macos_does_not_install_the_windows_hook(self):
        module = self.apply()
        with mock.patch.object(sys, 'platform', 'darwin'), \
                mock.patch.object(ssl.SSLContext, '_load_windows_store_certs', cpython_load):
            self.assertFalse(module.tolerate_unreadable_store_certificates())
            self.assertIs(ssl.SSLContext._load_windows_store_certs, cpython_load)

    def test_returns_the_loaded_certificates_like_the_original(self):
        self.store = [(BAD, 'x509_asn', True), (VALID, 'x509_asn', True)]
        self.apply()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(bytes(context._load_windows_store_certs('ROOT', ssl.Purpose.SERVER_AUTH)), VALID)

    def test_a_store_that_cannot_be_read_while_falling_back_warns_like_the_original(self):
        reads = []

        def denied_on_second_read(name):
            reads.append(name)
            if len(reads) > 1:
                raise PermissionError('store')
            return [(BAD, 'x509_asn', True)]
        self.apply()
        with mock.patch.object(ssl, 'enum_certificates', denied_on_second_read), self.assertWarns(UserWarning):
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)._load_windows_store_certs('ROOT', ssl.Purpose.SERVER_AUTH)

    def test_only_unreadable_certificates_leave_an_empty_store_without_an_error(self):
        self.store = [(BAD, 'x509_asn', True)]
        self.apply()
        self.assertEqual(self.default_context_certificates(), 0)

    def test_certificates_not_trusted_for_the_purpose_stay_out(self):
        self.store = [(BAD, 'x509_asn', True), (VALID, 'x509_asn', frozenset({'1.3.6.1.5.5.7.3.4'}))]
        self.apply()
        self.assertEqual(self.default_context_certificates(), 0)

    def test_store_that_cannot_be_read_is_not_an_error(self):
        def denied(name):
            raise PermissionError('store')
        self.store = [(BAD, 'x509_asn', True)]
        self.apply()
        with mock.patch.object(ssl, 'enum_certificates', denied):
            self.assertEqual(self.default_context_certificates(), 0)

    def test_applied_once_and_never_on_other_systems(self):
        module = self.apply()
        self.assertFalse(module.tolerate_unreadable_store_certificates())
        with mock.patch.object(sys, 'platform', 'linux'):
            original = ssl.SSLContext._load_windows_store_certs
            ssl.SSLContext._load_windows_store_certs = cpython_load
            self.assertFalse(module.tolerate_unreadable_store_certificates())
            self.assertIs(ssl.SSLContext._load_windows_store_certs, cpython_load)
            ssl.SSLContext._load_windows_store_certs = original


class Loader(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp(prefix='fv-ssl-'))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.source, self.target, self.engine = folder / 'source', folder / 'custom_nodes/FreeVideo', folder / 'engine'
        (self.source / 'freevideo_engine').mkdir(parents=True)
        self.target.mkdir(parents=True)
        shutil.copy(FIX, self.source / 'freevideo_engine/windows_ssl.py')
        (self.target / 'freevideo-launcher.json').write_text(json.dumps(dict(source=str(self.source))), encoding='utf-8')

    def test_loader_runs_the_fix_from_the_source_and_is_rewritten_only_when_it_changes(self):
        launcher.install_prestartup(self.target, self.engine)
        loader = self.target / 'prestartup_script.py'
        self.assertTrue(loader.read_text(encoding='utf-8').startswith(launcher.PRESTARTUP_MARK))
        stamp = loader.stat().st_mtime_ns
        launcher.install_prestartup(self.target, self.engine)
        self.assertEqual(loader.stat().st_mtime_ns, stamp)
        called = []
        with mock.patch.object(sys, 'platform', 'win32'), \
                mock.patch.object(ssl.SSLContext, '_load_windows_store_certs', lambda *a: called.append(a), create=True):
            before = ssl.SSLContext._load_windows_store_certs
            exec(compile(loader.read_text(encoding='utf-8'), str(loader), 'exec'), dict(__file__=str(loader)))
            self.assertIsNot(ssl.SSLContext._load_windows_store_certs, before)

    def test_loader_is_silent_while_the_source_has_no_fix_yet(self):
        (self.source / 'freevideo_engine/windows_ssl.py').unlink()
        launcher.install_prestartup(self.target, self.engine)
        loader = self.target / 'prestartup_script.py'
        exec(compile(loader.read_text(encoding='utf-8'), str(loader), 'exec'), dict(__file__=str(loader)))

    def test_a_prestartup_script_that_is_not_the_launchers_stays(self):
        own = self.target / 'prestartup_script.py'
        own.write_text('# a plugin\n', encoding='utf-8')
        launcher.install_prestartup(self.target, self.engine)
        self.assertEqual(own.read_text(encoding='utf-8'), '# a plugin\n')

    def run_loader(self):
        loader = self.target / 'prestartup_script.py'
        exec(compile(loader.read_text(encoding='utf-8'), str(loader), 'exec'), dict(__file__=str(loader)))

    def test_loader_follows_a_changed_source_receipt(self):
        other = self.source.with_name('source with spaces 中文')
        (other / 'freevideo_engine').mkdir(parents=True)
        (other / 'freevideo_engine/windows_ssl.py').write_text(
            "from pathlib import Path\nPath(__file__).with_suffix('.ran').write_text('new source')\n", encoding='utf-8')
        launcher.install_prestartup(self.target, self.engine)
        (self.target / 'freevideo-launcher.json').write_text(json.dumps(dict(source=str(other))), encoding='utf-8')
        self.run_loader()
        self.assertEqual((self.target / 'prestartup_script.ran').read_text(), 'new source')

    def test_loader_reads_the_source_through_the_runtime_view(self):
        from freevideo_engine import launch_view
        short = self.engine.with_name('short')
        (short / 'source/freevideo_engine').mkdir(parents=True)
        (short / 'source/freevideo_engine/windows_ssl.py').write_text(
            "from pathlib import Path\nPath(__file__).with_suffix('.ran').write_text('short source')\n", encoding='utf-8')
        (self.target / 'freevideo-launcher.json').write_text(
            json.dumps(dict(source=str(self.engine / 'source'))), encoding='utf-8')
        view = launch_view.View(self.engine, short)
        with mock.patch.object(launch_view, 'for_engine', return_value=view):
            launcher.install_prestartup(self.target, self.engine)
        with mock.patch.dict(os.environ, {launch_view.VIEW_ENV: '%s|%s' % (short, self.engine)}):
            self.run_loader()
        self.assertEqual((self.target / 'prestartup_script.ran').read_text(), 'short source')

    def test_replacing_an_older_managed_loader_runs_the_new_source(self):
        loader = self.target / 'prestartup_script.py'
        loader.write_text(launcher.PRESTARTUP_MARK + "raise RuntimeError('old loader')\n", encoding='utf-8')
        launcher.install_prestartup(self.target, self.engine)
        self.run_loader()
        self.assertNotIn('old loader', loader.read_text(encoding='utf-8'))

    def test_user_additions_to_a_managed_loader_are_preserved_or_backed_up(self):
        launcher.install_prestartup(self.target, self.engine)
        loader = self.target / 'prestartup_script.py'
        addition = b'\n# User prestartup configuration\nUSER_CUSTOM_SETTING = True\n'
        loader.write_bytes(loader.read_bytes() + addition)
        launcher.install_prestartup(self.target, self.engine)
        backup_folder = self.engine / 'launcher/backups'
        retained = [loader] + (list(backup_folder.rglob('*')) if backup_folder.exists() else [])
        self.assertTrue(any(path.is_file() and addition in path.read_bytes() for path in retained),
                        'User additions were overwritten without a backup')

    def test_deploy_installs_a_loader_that_runs_the_packaged_source(self):
        root = self.target.parents[1]
        template = self.source / 'example_workflows' / launcher.TEMPLATE
        template.parent.mkdir()
        template.write_text('{}', encoding='utf-8')
        (self.source / 'freevideo_engine/windows_ssl.py').write_text(
            "from pathlib import Path\nPath(__file__).with_suffix('.ran').write_text('deployed')\n", encoding='utf-8')
        result = launcher.deploy(root, self.source, self.engine)
        self.assertEqual(Path(result['node']), self.target)
        self.run_loader()
        self.assertEqual((self.target / 'prestartup_script.ran').read_text(), 'deployed')


# A process of FreeVideo on Windows: its package is imported, then aiohttp, which makes a TLS context at once. The parts of
# the package's start that ask Windows itself are stood in for; the store holds a certificate nobody can read, first of all.
PROCESS = """
import asyncio, base64, ssl, sys, types
sys.path.insert(0, sys.argv[1])
store = [(base64.b64decode(item), 'x509_asn', True) for item in sys.argv[3:]]
def whole(self, storename, purpose):
    self.load_verify_locations(cadata=b''.join(item[0] for item in store))
def named(name, **values):
    sys.modules['freevideo_engine.' + name] = types.SimpleNamespace(**values)
nothing = lambda *args: None
if sys.argv[2] == 'win32':
    import aiohttp      # what it needs of this system's Python is loaded before the name of the system changes; it itself again below
    for name in [name for name in sys.modules if name.split('.')[0] == 'aiohttp']:
        del sys.modules[name]
    ssl.SSLContext._load_windows_store_certs, ssl.SSLContext._windows_cert_stores = whole, ('ROOT',)
    ssl.enum_certificates = lambda name: list(store)
    named('long_paths', io_path=lambda path: path, start_process=nothing)
    named('windows_answers', install=nothing), named('triton_compat', own_temporary_environment=nothing), named('library_path', isolate=nothing)
    sys.platform = 'win32'
import freevideo_engine
if sys.argv[2] == 'win32':
    import aiohttp
    print('opened', len(ssl.create_default_context().get_ca_certs()) > 0)
else:
    print('freevideo_engine.windows_ssl' in sys.modules)
"""


def is_code(text):
    try:
        return any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.parse(text).body)
    except (SyntaxError, ValueError):
        return False


class EveryProcess(unittest.TestCase):
    def start(self, platform, *certificates):
        return subprocess.run([sys.executable, '-c', PROCESS, str(SOURCE), platform, *(base64.b64encode(item).decode() for item in certificates)],
                              capture_output=True, text=True, timeout=120)

    @unittest.skipIf(sys.platform == 'win32', 'the parts stood in for are the real ones there')
    def test_a_process_that_imports_aiohttp_starts_with_an_unreadable_certificate(self):
        # First in the store it reads "not enough data: cadata does not contain a certificate", after a good one "nested asn1 error".
        for store in ([BAD, VALID], [VALID, BAD]):
            with self.subTest(first='unreadable' if store[0] is BAD else 'readable'):
                done = self.start('win32', *store)
                self.assertEqual((done.returncode, done.stdout.strip()), (0, 'opened True'), done.stderr[-2000:])

    def test_no_code_handed_to_a_child_goes_to_the_network_without_the_package(self):
        # Every process FreeVideo starts imports freevideo_engine first (-m, or code that does): only that installs it.
        network = re.compile(r'\b(?:import|from)\s+[\w., ]*\b(?:aiohttp|urllib|ssl|requests|httpx|http\.client)\b')
        elsewhere = {'freevideo_engine/agent/guide.py'}     # an example for the assistant a person uses: its own Python runs it
        found = []
        for path in sorted([*(SOURCE / 'freevideo_engine').rglob('*.py'), *SOURCE.glob('*.py')]):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and network.search(node.value) and is_code(node.value):
                    found.append(path.relative_to(SOURCE).as_posix())
        self.assertEqual([name for name in found if name not in elsewhere], [], 'import freevideo_engine first in this code: ' + ', '.join(found))
        self.assertTrue(is_code('import sys;import urllib.request') and not is_code('Ask from the same complete requests'))

    @unittest.skipIf(sys.platform == 'win32', 'only there is it installed')
    def test_other_systems_do_not_load_it(self):
        done = self.start('')
        self.assertEqual((done.returncode, done.stdout.strip()), (0, 'False'), done.stderr[-2000:])

    @unittest.skipUnless(sys.platform == 'win32', 'the real Windows store')
    def test_the_real_store_with_one_unreadable_certificate_added(self):
        code = ("import ssl, sys; sys.path.insert(0, sys.argv[1]); real = ssl.enum_certificates\n"
                "ssl.enum_certificates = lambda name: [(bytes.fromhex(sys.argv[2]), 'x509_asn', True), *real(name)]\n"
                "import freevideo_engine, aiohttp; print('opened', len(ssl.create_default_context().get_ca_certs()) > 0)")
        done = subprocess.run([sys.executable, '-c', code, str(SOURCE), BAD.hex()], capture_output=True, text=True, timeout=120)
        self.assertEqual((done.returncode, done.stdout.strip()), (0, 'opened True'), done.stderr[-2000:])


if __name__ == '__main__':
    unittest.main()
