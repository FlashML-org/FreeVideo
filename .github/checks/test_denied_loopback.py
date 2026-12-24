"""Windows refuses the launcher every connection to this computer's own addresses (10013), and FreeVideo opens all the same.

    FV_SOURCE=<source of the new version> python test_denied_loopback.py

A filter of the Windows Filtering Platform blocks this very program's connections to loopback addresses, as security software
does; it belongs to this process and goes with it. The page service runs as another program (a copy of python.exe beside it),
which stays free, as the browser does. Needs an administrator, so it runs on a machine that is thrown away afterwards.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import patch
from urllib.request import ProxyHandler, Request, build_opener

SOURCE = Path(os.environ['FV_SOURCE']).resolve()
sys.path.insert(0, str(SOURCE))
from freevideo_engine import comfy_launcher_runtime as launcher, service_note  # noqa: E402
from freevideo_engine.page_check import PageCheck  # noqa: E402

if os.name == 'nt' and not os.environ.get('GITHUB_ACTIONS'):
    raise SystemExit('only on a machine that is thrown away')


def block(program):
    """Block `program`'s connections to loopback addresses until the returned function is called, or this process ends."""
    import ctypes as c
    from ctypes import wintypes as w

    class Guid(c.Structure):
        _fields_ = [('data', c.c_ubyte * 16)]

        def __init__(self, text=None):
            super().__init__()
            if text:
                self.data[:] = uuid.UUID(text).bytes_le

    class Display(c.Structure):
        _fields_ = [('name', w.LPCWSTR), ('description', w.LPCWSTR)]

    class Blob(c.Structure):
        _fields_ = [('size', w.DWORD), ('data', c.c_void_p)]

    class Session(c.Structure):
        _fields_ = [('key', Guid), ('display', Display), ('flags', w.DWORD), ('wait', w.DWORD), ('process', w.DWORD),
                    ('sid', c.c_void_p), ('user', w.LPWSTR), ('kernel', w.BOOL)]

    class Union(c.Union):
        _fields_ = [('number', c.c_uint32), ('pointer', c.c_void_p), ('wide', c.c_uint64)]

    class Value(c.Structure):
        _fields_ = [('type', c.c_int), ('value', Union)]

    class Condition(c.Structure):
        _fields_ = [('field', Guid), ('match', c.c_int), ('value', Value)]

    class Action(c.Structure):
        _fields_ = [('type', w.DWORD), ('filter', Guid)]

    class Context(c.Union):
        _fields_ = [('raw', c.c_uint64), ('key', Guid)]

    class Filter(c.Structure):
        _fields_ = [('key', Guid), ('display', Display), ('flags', w.DWORD), ('provider', c.c_void_p), ('data', Blob), ('layer', Guid),
                    ('sublayer', Guid), ('weight', Value), ('count', w.DWORD), ('conditions', c.POINTER(Condition)), ('action', Action),
                    ('context', Context), ('reserved', c.c_void_p), ('id', c.c_uint64), ('effective', Value)]
    api = c.WinDLL('fwpuclnt')
    handle = w.HANDLE()

    def good(code, what):
        if code:
            raise OSError('%s: 0x%08x' % (what, code & 0xffffffff))
    api.FwpmEngineOpen0.argtypes = [w.LPCWSTR, w.DWORD, c.c_void_p, c.POINTER(Session), c.POINTER(w.HANDLE)]
    api.FwpmGetAppIdFromFileName0.argtypes = [w.LPCWSTR, c.POINTER(c.POINTER(Blob))]
    api.FwpmFilterAdd0.argtypes = [w.HANDLE, c.POINTER(Filter), c.c_void_p, c.POINTER(c.c_uint64)]
    api.FwpmEngineClose0.argtypes = [w.HANDLE]
    for name in ('FwpmEngineOpen0', 'FwpmGetAppIdFromFileName0', 'FwpmFilterAdd0', 'FwpmEngineClose0'):
        getattr(api, name).restype = w.DWORD
    DYNAMIC, WINNT, EQUAL, FLAGS_ALL_SET, UINT32, BYTE_BLOB, BLOCK, LOOPBACK = 1, 10, 0, 6, 3, 12, 0x1001, 1
    session = Session(flags=DYNAMIC, display=Display('FreeVideo check', None))
    good(api.FwpmEngineOpen0(None, WINNT, None, c.byref(session), c.byref(handle)), 'open')
    app = c.POINTER(Blob)()
    good(api.FwpmGetAppIdFromFileName0(str(program), c.byref(app)), 'program')
    conditions = (Condition * 2)()
    conditions[0] = Condition(Guid('d78e1e87-8644-4ea5-9437-d809ecefc971'), EQUAL, Value(BYTE_BLOB, Union(pointer=c.cast(app, c.c_void_p).value)))
    conditions[1] = Condition(Guid('632ce23b-5167-435c-86d7-e903684aa80c'), FLAGS_ALL_SET, Value(UINT32, Union(number=LOOPBACK)))
    for layer in ('c38d57d1-05a7-4c33-904f-7fbceee60e82', '4a72393b-319f-44bc-84c3-ba54dcb3b6b4'):   # connect, IPv4 and IPv6
        rule = Filter(display=Display('FreeVideo check', None), layer=Guid(layer), count=2, conditions=conditions, action=Action(type=BLOCK))
        good(api.FwpmFilterAdd0(handle, c.byref(rule), None, None), 'filter')
    return lambda: api.FwpmEngineClose0(handle)


class DeniedTests(unittest.TestCase):
    def test_freevideo_opens_where_the_launcher_may_not_connect(self):
        windows = os.name == 'nt'
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            folder = Path(folder)
            run = folder / 'run'
            run.mkdir()
            program = Path(sys.executable)
            other = program.with_name('freevideo-service-check.exe') if windows else program
            if windows:
                shutil.copyfile(program, other)
            with socket.socket() as free:
                free.bind(('127.0.0.1', 0))
                port = free.getsockname()[1]
            url = 'http://127.0.0.1:%d' % port
            env = dict(os.environ, PYTHONPATH=str(SOURCE), PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', FREEVIDEO_START_TOKEN='one',
                       FREEVIDEO_HOME=str(folder / 'home'))
            env[service_note.ENV] = str(run)
            (folder / 'home').mkdir()
            with (run / 'log').open('wb') as log:
                server = subprocess.Popen([str(other), '-m', 'freevideo_engine.page_service', '--base', str(folder / 'base'), '--port', str(port)],
                                          cwd=SOURCE, env=env, stdout=log, stderr=log)
            undo = lambda: None
            try:
                if windows:
                    undo = block(program)
                    with self.assertRaises(OSError) as refused:
                        socket.create_connection(('127.0.0.1', port), timeout=5)
                    print('this program:', refused.exception, flush=True)
                    self.assertEqual(refused.exception.winerror, 10013, 'CANNOT TELL: the system did not refuse as it does there')
                    where = patch.object(launcher, 'WRONG_ANSWER_SECONDS', launcher.WRONG_ANSWER_SECONDS)
                else:
                    denied = PermissionError(13, 'refused')
                    where = patch.object(launcher, 'get_json', side_effect=denied)
                with where:
                    began = time.monotonic()
                    self.assertTrue(launcher.cannot_reach(launcher.server_info(url)))       # nothing said so yet
                    note = service_note.started(run, 'one', port, lambda: server.poll() is None)
                    while launcher.server_info(url)['status'] != 'freevideo' and time.monotonic() - began < 90 and server.poll() is None:
                        time.sleep(.2)
                    info = launcher.server_info(url)
                    self.assertEqual(info['status'], 'freevideo', (run / 'log').read_text(encoding='utf-8', errors='replace')[-3000:])
                    print('known to be open after %.1f s' % (time.monotonic() - began), flush=True)
                    self.assertTrue(launcher.matches_server(info, info['comfy_root'], info['engine_root'], SOURCE))
                    self.assertEqual((launcher.queue_state(url), launcher.queue_busy(url)), ('idle', False))
                    # Another program, as the browser is, gets there; its page says that it is ready, and the launcher learns it.
                    said = subprocess.run([str(other), '-I', '-c', TELL, url], capture_output=True, text=True, timeout=60)
                    self.assertEqual((said.returncode, said.stdout.strip()), (0, '200'), said.stderr[-1500:])
                    check = PageCheck()
                    check.poll(url)
                    check.thread.join(20)
                    self.assertEqual(check.report.get('state'), 'ready')
                    self.assertTrue(note.ask('stopping', reason='update'))
                    # One whose service says nothing there is not taken for idle.
                    service_note._STARTED = None
                    self.assertEqual((launcher.queue_state(url), launcher.queue_busy(url)), ('unknown', True))
                    server.terminate()
                    server.wait(30)
                    self.assertEqual((launcher.queue_state(url), launcher.queue_busy(url)), ('idle', False))
                    # Nor is one that is open to the network: Windows gives 127.0.0.1 to a second program all the same.
                    server = subprocess.Popen([str(other), '-I', '-c', OPEN, str(port)], stdout=subprocess.PIPE, text=True)
                    self.assertEqual(server.stdout.readline().strip(), 'open')
                    try:
                        with socket.socket() as second:
                            second.bind(('127.0.0.1', port))
                        print('127.0.0.1 is given to a second program', flush=True)
                    except OSError as error:
                        print('127.0.0.1 is not given to a second program:', error, flush=True)
                    self.assertEqual((launcher.queue_state(url), launcher.queue_busy(url)), ('unknown', True))
            finally:
                undo()
                if server.poll() is None:
                    server.kill()
                    server.wait(30)


TELL = '''import sys
from urllib.request import ProxyHandler, Request, build_opener
request = Request(sys.argv[1] + '/freevideo/launcher/ui', data=b'{"state": "ready"}', headers={'Content-Type': 'application/json'})
print(build_opener(ProxyHandler({})).open(request, timeout=20).status)
'''

OPEN = '''import socket, sys, time
with socket.socket() as every:
    if sys.platform != 'win32':     # there it would let two programs share the port
        every.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    every.bind(('0.0.0.0', int(sys.argv[1])))
    every.listen()
    print('open', flush=True)
    time.sleep(120)
'''


if __name__ == '__main__':
    unittest.main()
