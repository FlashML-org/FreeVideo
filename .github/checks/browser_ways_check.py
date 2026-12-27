"""The launcher opens FreeVideo's page when the computer's default browser does not: its own session, waits and all, with the
browsers of this computer. Only the page service is a small one, that says a page ran when one did.

On Windows the default browser is broken as a removed one leaves it: its open command does nothing, and Windows reports no error.
On other systems small programs stand in for the browsers, to try this file itself.
FV_SOURCE: the FreeVideo to check.
On Windows only on a computer that is thrown away afterwards: it changes which program opens pages in this account and closes every
Edge, and it stops at once anywhere but on GitHub's."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

if os.name == 'nt' and (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
    raise SystemExit('Only on a computer that is thrown away afterwards.')
SOURCE = Path(os.environ.get('FV_SOURCE') or os.getcwd()).resolve()
sys.path.insert(0, str(SOURCE))
from freevideo_engine import page_check, windows_ux   # noqa: E402
from freevideo_engine.launcher_session import Session   # noqa: E402
from freevideo_engine.launcher_settings import Store   # noqa: E402

WINDOWS = os.name == 'nt'
PAGE = b"<!doctype html><title>FreeVideo</title><script>fetch('/ran' + location.search, {method: 'POST'})</script>"
CLASSES, PATHS = r'Software\Classes\MSEdgeHTM\shell\open\command', r'Software\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe'
# Stands for a browser that starts and shows nothing, unless it is asked for a window with a profile of its own.
HANGS = '''using System; using System.Diagnostics;
public static class Hangs { public static void Main(string[] args) {
  if (!Environment.CommandLine.Contains("--app=")) return;
  var start = new ProcessStartInfo(@"%s"); start.UseShellExecute = false;
  foreach (var each in args) start.Arguments += "\\"" + each + "\\" ";
  Process.Start(start); } }'''


class Page(BaseHTTPRequestHandler):
    ran = []

    def log_message(self, *args):
        pass

    def answer(self, data, kind='application/json'):
        self.send_response(200)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.partition('?')[0]
        if path == '/freevideo/launcher/ui':
            self.answer(json.dumps(dict(state='ready', problems=[]) if self.ran else {}).encode())
        elif path == '/freevideo/updates':
            self.answer(json.dumps(dict(clients=len(self.ran))).encode())
        elif path == '/favicon.ico':
            self.send_error(404)
        else:
            self.answer(PAGE, 'text/html')

    def do_POST(self):
        self.ran.append(self.path)
        self.answer(b'{}')


def registry(path, value=None):
    """Set this user's own value, which stands before the computer's; None takes it away."""
    import winreg
    if value is None:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)
        except FileNotFoundError:
            pass
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, path) as key:
        winreg.SetValueEx(key, '', 0, winreg.REG_SZ, value)


class BrowserWaysTests(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp(prefix='FreeVideo ways ' if WINDOWS else 'FreeVideo-ways-'))
        self.folder = folder
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.addCleanup(self.close_browsers)
        Page.ran = []
        server = ThreadingHTTPServer(('127.0.0.1', 0), Page)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.url = 'http://127.0.0.1:%d' % server.server_port
        values = dict(FREEVIDEO_HOME='', FREEVIDEO_LAUNCHER_HOME=str(folder / 'launcher'))
        if not WINDOWS:
            values.update(self.stand_ins())
        changed = mock.patch.dict(os.environ, values)
        changed.start()
        self.addCleanup(changed.stop)
        controller = mock.Mock(state=dict(status='open', url=self.url), busy=False, selection=None, section=None)
        controller.restore.return_value = False
        controller.terminal_sources.return_value = []
        self.session = Session(SOURCE, controller=controller, store=Store(folder / 'settings', documents=folder / 'documents'), smoke=True)
        self.session.language, self.session.smoke = 'en', False
        self.ways, real = [], getattr(windows_ux, 'open_route', None)
        if real:
            def noted(name, *rest):
                self.ways.append(name)
                return real(name, *rest)
            noting = mock.patch.object(windows_ux, 'open_route', noted)
            noting.start()
            self.addCleanup(noting.stop)

    def stand_ins(self):
        """A default browser and a Chrome, as scripts; `state` says which of them opens the page."""
        programs = self.folder / 'bin'
        programs.mkdir()
        (self.folder / 'state').write_text('default browser window')
        for name, words in (('default', 'default'), ('google-chrome', '')):
            script = programs / name
            script.write_text('#!%s\nimport sys, urllib.request\nway = %r or ("window" if "--app=" in " ".join(sys.argv) else "browser")\n'
                              'if way in open(%r).read().split():\n    at = next(a for a in sys.argv[1:] if "http" in a).replace("--app=", "")\n'
                              '    urllib.request.urlopen(urllib.request.Request(at, data=b""))\n' % (sys.executable, words, str(self.folder / 'state')))
            script.chmod(0o755)
        import webbrowser
        webbrowser._browsers.clear()   # it reads BROWSER once, and cuts it at spaces
        webbrowser._tryorder = None
        return dict(PATH=str(programs), BROWSER=str(programs / 'default') + ' %s')

    def close_browsers(self):
        if WINDOWS:
            subprocess.run(['taskkill', '/F', '/IM', 'msedge.exe', '/T'], capture_output=True)
            time.sleep(1)

    def only(self, *working):
        """The ways that open a page from now on: default, browser, window. The others start a program that shows nothing."""
        if not WINDOWS:
            (self.folder / 'state').write_text(' '.join(working))
            return
        nothing = os.path.join(os.environ['SystemRoot'], 'System32', 'where.exe')
        self.addCleanup(registry, CLASSES)
        self.addCleanup(registry, PATHS)
        if 'default' not in working:
            registry(CLASSES, '"%s\\System32\\cmd.exe" /c exit 0 "%%1"' % os.environ['SystemRoot'])
        if 'browser' not in working:
            program = nothing
            if 'window' in working:
                edge, program = windows_ux.browser_program('msedge.exe'), str(self.folder / 'msedge.exe')
                (self.folder / 'hangs.cs').write_text(HANGS % edge, encoding='utf-8')
                made = subprocess.run([os.path.join(os.environ['SystemRoot'], r'Microsoft.NET\Framework64\v4.0.30319\csc.exe'), '/nologo',
                                       '/target:winexe', '/out:' + program, str(self.folder / 'hangs.cs')], capture_output=True, text=True)
                self.assertEqual(made.returncode, 0, made.stdout)
            registry(PATHS, program)

    def open(self, seconds, *, until_it_ran=True):
        """Press Open FreeVideo, then what the launcher's own clock does, for at most `seconds`."""
        began = time.monotonic()
        self.session.open_browser()
        while time.monotonic() - began < seconds and not (until_it_ran and Page.ran):
            self.session._tick_page_check(self.session.controller.state)
            time.sleep(.25)
        print('%s: %d page(s) after %.1f s; other ways %s; %r' % (self._testMethodName, len(Page.ran), time.monotonic() - began, self.ways,
              self.session.browser_error or self.session.page_error), flush=True)

    def settle(self, seconds):
        """No further window comes up afterwards."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.session._tick_page_check(self.session.controller.state)
            time.sleep(.25)

    def test_a_default_browser_that_works_is_the_only_one_opened(self):
        self.open(35)
        self.assertEqual((len(Page.ran), self.ways), (1, []))
        with mock.patch.object(page_check, 'DIRECT_AFTER', 5):
            self.settle(10)
        self.assertEqual((len(Page.ran), self.ways, self.session.browser_error, self.session.page_error), (1, [], '', ''))

    def test_a_broken_default_browser_is_followed_by_a_known_one(self):
        self.only('browser', 'window')
        self.open(80)   # the real wait of 40 s, and a browser's start
        self.assertEqual((len(Page.ran), self.ways), (1, ['browser']))
        self.assertIn('freevideo_lang=en', Page.ran[0])
        with mock.patch.object(page_check, 'DIRECT_AFTER', 5):
            self.settle(10)
        self.assertEqual((len(Page.ran), self.ways, self.session.browser_error, self.session.page_error), (1, ['browser'], '', ''))

    def test_a_browser_that_shows_nothing_is_followed_by_a_window_of_its_own(self):
        self.only('window')
        with mock.patch.object(page_check, 'DIRECT_AFTER', 10):
            self.open(60)
        self.assertEqual((len(Page.ran), self.ways, self.session.page_error), (1, ['browser', 'window'], ''))
        if WINDOWS:
            self.assertTrue(any((self.folder / 'launcher/browser-window').iterdir()), 'the window has no profile of its own')

    def test_when_no_way_opens_it_the_launcher_says_so_once_the_last_had_its_time(self):
        self.only()
        with mock.patch.object(page_check, 'DIRECT_AFTER', 5), mock.patch.object(page_check, 'SILENT_AFTER', 10):
            self.open(17)
            self.assertEqual((Page.ran, self.ways, self.session.page_error), ([], ['browser', 'window'], ''))
            self.settle(6)
        self.assertIn('The browser has not opened FreeVideo yet', self.session.page_error)
        self.assertEqual(self.ways, ['browser', 'window'])


if __name__ == '__main__':
    unittest.main()
