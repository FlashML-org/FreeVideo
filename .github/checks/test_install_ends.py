"""The first installation is a process of its own: it outlives the page service that started it, and how it ended is kept.

Real processes. A stand-in for the installer writes its record as the installer does; a stand-in for the page service is started the way the
launcher starts the real one (processes.popen) and begins the installation.   python unit_check.py <source> test_install_ends.Ends"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

import psutil

from freevideo_engine import engine_install as ei, processes

SOURCE = Path(ei.__file__).resolve().parents[1]
# argv: source, engine
INSTALLER = '''import os, sys, time; sys.path.insert(0, sys.argv[1]); from freevideo_engine import engine_install as ei, processes
ei._hold_children()
print("> Preparing installation", flush=True)
ei._write(sys.argv[2], "installing", pid=os.getpid(), started=processes.started_at(os.getpid(), shared=True))
%s'''
STARTER = '''import sys, time; sys.path.insert(0, sys.argv[1]); from freevideo_engine import engine_install as ei
ei.LAUNCH = sys.argv[3]
ei.start(sys.argv[2], sys.executable, source=sys.argv[1])
print("started", flush=True); time.sleep(120)'''


class Ends(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='install ends ')
        self.addCleanup(temporary.cleanup)
        self.engine = Path(temporary.name) / 'engine'

    def until(self, found, seconds=60):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            value = found()
            if value:
                return value
            time.sleep(.05)
        log = ei.log_path(self.engine)
        self.fail('not within %s s: %s / %s / %s' % (seconds, ei.read(self.engine), ei._ends(self.engine),
                                                    log.read_text(errors='replace')[-2000:] if log.is_file() else 'no log'))

    def install(self, last):
        """Begins an installation from this process."""
        launch, ei.LAUNCH = ei.LAUNCH, INSTALLER % last
        try:
            ei.start(self.engine, sys.executable, source=SOURCE)
        finally:
            ei.LAUNCH = launch

    def ended(self, last, code):
        self.install(last)
        self.until(lambda: 'exit_code' in ei._ends(self.engine))
        self.assertEqual(ei._ends(self.engine)['exit_code'] & 0xFFFFFFFF, code & 0xFFFFFFFF)
        self.assertEqual((ei.read(self.engine)['state'], ei.read(self.engine)['reason']), ('failed', 'stopped'))
        lines = ei.ending(self.engine)
        print('\n'.join(lines))
        return lines

    def test_an_installation_that_leaves_without_a_word(self):
        self.assertIn('(error exit)', self.ended('os._exit(77)', 77)[0])

    @unittest.skipUnless(os.name == 'nt', 'Windows')
    def test_an_installation_another_program_ends(self):
        self.install('time.sleep(120)')
        pid, _ = self.until(lambda: ei._installer(self.engine))
        import ctypes
        lib = ctypes.WinDLL('kernel32', use_last_error=True)
        lib.OpenProcess.restype = ctypes.c_void_p
        handle = lib.OpenProcess(0x1, False, pid)
        self.assertTrue(handle)
        self.assertTrue(lib.TerminateProcess(ctypes.c_void_p(handle), ctypes.c_uint(0xFFFFFFFF)))
        lib.CloseHandle(ctypes.c_void_p(handle))
        self.until(lambda: 'exit_code' in ei._ends(self.engine))
        self.assertIn('exit code 0xFFFFFFFF (terminated externally)', ei.ending(self.engine)[0])

    @unittest.skipUnless(os.name == 'nt', 'Windows')
    def test_an_installation_that_crashes(self):
        # In a thread of its own: ctypes turns a fault below one of its own calls into a Python error. strlen(NULL) reads address 0.
        crash = ("import ctypes; k = ctypes.windll.kernel32; k.CreateThread.argtypes = [ctypes.c_void_p] * 6; "
                 "k.CreateThread(None, None, ctypes.cast(ctypes.cdll.msvcrt.strlen, ctypes.c_void_p), None, None, None); "
                 "time.sleep(60); os._exit(5)")
        self.assertIn('(native crash)', self.ended(crash, 0xC0000005)[0])
        # What Windows wrote down about it: a runner may keep no such record, so this is only shown.
        end = time.monotonic() + 15
        while not ei._ends(self.engine).get('crash') and time.monotonic() < end:
            time.sleep(.2)
        print(ei._ends(self.engine).get('crash') or 'Windows has no record of the crash')

    def test_an_installation_the_page_began_when_the_page_is_ended(self):
        page = processes.popen([sys.executable, '-c', STARTER, str(SOURCE), str(self.engine), INSTALLER % 'time.sleep(120)'],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, supervise=True)
        self.addCleanup(processes.stop, page, 3)
        pid, created = self.until(lambda: ei._installer(self.engine))
        processes.stop(page, 3)
        if hasattr(page, 'job'):
            page.job.close()        # as when the launcher's process is gone: Windows ends everything that is still in it
        time.sleep(3)
        lives = psutil.pid_exists(pid) and processes.started_at(pid, shared=True) == created
        print('page ended, the installation', 'goes on' if lives else 'ended with it:', ei.ending(self.engine))
        if os.name == 'nt':
            self.assertTrue(lives)
            self.assertEqual(ei.read(self.engine)['state'], 'installing')
            self.assertFalse(ei._ends(self.engine).get('held'))
            self.assertTrue(ei.stop(self.engine))
            self.assertEqual(ei.read(self.engine)['state'], 'absent')
        else:                       # its supervisor ends all it started; the launcher goes on with it
            self.assertFalse(lives)
            self.assertIn('the program that started it was closed too', ei.ending(self.engine)[0])


if __name__ == '__main__':
    unittest.main()
