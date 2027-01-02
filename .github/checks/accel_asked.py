"""The acceleration page is opened in FreeVideo.exe itself, which asks the installation what computer this is; then its window is closed (Windows).

    python accel_asked.py <engine source> <folder of whole_install.py> <new work folder> <FreeVideo.exe>

The program is the packaged one, in folders of its own, and the installation is a real one (whole_install.py). Its pages are opened with the
mouse. Twice, each time with what was remembered of the computer put aside:
  read     "Models" and "Speed" are opened. The program starts the question, the installation's own Python answers it, and the answer is
           written down with the graphics card in it. The page says nothing of a computer that could not be read. The window is closed.
  reading  "Speed" is opened and the window closed while the question is still asked. The program that was asked ends too.
Each time the window is closed the way its X does it, "Exit" is pressed where the launcher asks, and FreeVideo.exe ends with exit code 0.

Before that the installation gets the launcher's own record of it (launcher/installation.json), which the launcher writes at the end of every
installation and the setup command alone does not: without it nothing is known of the videos made here, and the answer is not kept. The
question is then asked once without a window, before the record and with it, and both answers are in the log.

What stands in: there is no graphics card here, so its reading (hardware.detect) in the installation's own Python answers with one that is not
there, as in chosen_accel.py. The question itself, and everything FreeVideo.exe does for it, is real. The page names no graphics card, so it is
read from what the program writes down; the pictures show the page.
Needs: a Windows runner that is thrown away, a desktop, psutil; chosen_accel.py, closed_install.py and window.ps1 beside this file.
Pictures are in <work folder>/screens. The last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

if os.name == 'nt' and (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
    raise SystemExit('only on a machine that is thrown away')

HERE = Path(__file__).resolve().parent
ASKED = 'freevideo_engine.accel_facts'
OPENS, ANSWERS, ENDS = 180, 240, 60         # seconds; the first answer loads PyTorch


class Asked(threading.Thread):
    """Every program that is asked what computer this is, and whether FreeVideo.exe started it."""

    def __init__(self, launcher):
        super().__init__(daemon=True)
        self.launcher, self.rows, self.over = launcher, {}, threading.Event()

    def run(self):
        import psutil
        known = set()
        while not self.over.wait(.1):
            for process in psutil.process_iter():
                try:
                    key = process.pid, process.create_time()
                    if key in known:
                        continue
                    known.add(key)
                    if any(ASKED in part for part in process.cmdline()):
                        self.rows[key] = any(os.path.samefile(parent.exe(), self.launcher.file) for parent in process.parents()[:3])
                except (psutil.Error, OSError, ValueError):
                    pass

    def alive(self):
        import psutil
        found = []
        for pid, started in list(self.rows):
            try:
                if psutil.Process(pid).create_time() == started:
                    found.append(pid)
            except psutil.Error:
                pass
        return found


def windows_of(ids):
    """The windows of these processes that are in sight."""
    import ctypes
    from ctypes import wintypes
    user, found = ctypes.WinDLL('user32', use_last_error=True), []
    kind = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes, user.GetWindowThreadProcessId.argtypes = (kind, wintypes.LPARAM), (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user.IsWindowVisible.argtypes, user.GetWindowTextLengthW.argtypes = (wintypes.HWND,), (wintypes.HWND,)

    @kind
    def one(window, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(window, ctypes.byref(owner))
        if owner.value in ids and user.IsWindowVisible(window) and user.GetWindowTextLengthW(window):
            found.append(window)
        return True
    user.EnumWindows(one, 0)
    return found


def close(window):
    import ctypes
    from ctypes import wintypes
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.PostMessageW.argtypes = wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
    return bool(user.PostMessageW(window, 0x112, 0xF060, 0))       # WM_SYSCOMMAND, SC_CLOSE: what a click on the X sends


class Window:
    """FreeVideo.exe on the installation, as a person has it open."""

    def __init__(self, tools, exe, engine, work, name, screens):
        from freevideo_engine import installed_files
        from freevideo_engine.launcher_settings import Store
        self.tools, self.name, self.step = tools, name, 0
        self.halt, self.opener = threading.Event(), None
        self.one, self.screens = tools.Launcher(exe, work / name, screens), screens
        machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
        store = Store(self.one.home, documents=self.one.documents)
        store.write(dict(destination=str(engine.parent)), 'en', dict(root=str(installed_files.chosen(str(engine.parent))[0]), engine=str(engine), source=machine['source'],
                                                                   python=machine['python'], url='http://127.0.0.1:%d' % free_port()))
        store.save_auto_update(on=False, asked=True)
        self.watch = Asked(self.one)
        self.watch.start()
        self.process = subprocess.Popen([str(self.one.file)], cwd=str(self.one.base), env=self.one.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def pages(self, *names, seconds=60, has='Speed'):
        """window.ps1's answer: these pages are opened with the mouse."""
        self.step += 1
        ids = ','.join(str(process.pid) for process in self.one.processes())
        if not ids:
            return dict(done=False, why='FreeVideo.exe does not run', names=[])
        out, picture = self.one.base / ('answer %02d.json' % self.step), self.screens / ('%s %02d.png' % (self.name, self.step))
        env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH'}
        program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(HERE / 'window.ps1'), '-Ids', ids, '-Has', has,
                                   *(['-Press', ','.join(names)] if names else []), '-Picture', str(picture), '-Result', str(out), '-Seconds', str(seconds)],
                                  env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=seconds + 120)
            row = json.loads(out.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            return dict(done=False, why='window.ps1 left no answer: ' + type(error).__name__, names=[])
        return dict(row, done=done.returncode == 0 and row.get('done') is True)

    def opened(self, *names):
        """The first page takes a while, and its keys can only be pressed once the installation was looked at."""
        until, row = time.monotonic() + OPENS, {}
        while time.monotonic() < until and self.process.poll() is None and not self.halt.is_set():
            row = self.pages(*names)
            if row['done']:
                break
            self.halt.wait(2)
        return row

    def open_meanwhile(self, *names):
        self.opener = threading.Thread(target=self.opened, args=names, daemon=True)
        self.opener.start()

    def closed(self, tools):
        found, until = windows_of({process.pid for process in self.one.processes()}), time.monotonic() + 10
        while not found and time.monotonic() < until:       # seen once: a window that is there and is not listed at that moment
            time.sleep(.5)
            found = windows_of({process.pid for process in self.one.processes()})
        if len(found) != 1:
            print('   its programs at that moment: %s' % [(process.pid, process.name()) for process in self.one.processes() if process.is_running()], flush=True)
        tools.check('%s: there is one window to close' % self.name, len(found) == 1, found)
        for window in found:
            close(window)
        try:
            code = self.process.wait(15)
        except subprocess.TimeoutExpired:
            if self.opener is not None:         # one hand on the mouse, and one answer at a time
                self.halt.set()
                self.opener.join(200)
            row = self.pages('Exit', seconds=10, has='Exit')       # the window is gone after it, so that `done` says nothing here
            print('   it asked what to do, and "Exit" was pressed: %s' % (row.get('why') or 'done'), flush=True)
            try:
                code = self.process.wait(ENDS)
            except subprocess.TimeoutExpired:
                code = None
        tools.check('%s: closed with its X, FreeVideo.exe ends with exit code 0' % self.name, code == 0, 'it did not end' if code is None else 'exit code %d (0x%08X)' % (code, code & 0xffffffff))
        print('   EXIT CODE %s: %s' % (self.name, code), flush=True)
        left = tools.until(lambda: not self.watch.alive(), 30, 1)
        tools.check('%s: nobody is asked any more' % self.name, left, self.watch.alive())

    def end(self):
        self.halt.set()
        self.watch.over.set()
        self.one.end()


def free_port():
    import socket
    with socket.create_server(('127.0.0.1', 0)) as held:
        return held.getsockname()[1]


def facts(engine):
    from freevideo_engine.accel_sets import FACTS, Sets
    return Sets(engine).path.with_name(FACTS)


def remembered(engine):
    try:
        return json.loads(facts(engine).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def aside(engine, name):
    """What is remembered of the computer goes out of the way, so that what is there afterwards was read anew."""
    path = facts(engine)
    if path.is_file():
        path.replace(path.with_name('before %s %s' % (name, path.name)))


def card(engine):
    """The graphics card that stands in: chosen_accel.py may have put it there already."""
    from chosen_accel import CARD, PLACE, inside
    packages = Path(inside(json.loads((engine / 'machine.json').read_text(encoding='utf-8'))['python'], PLACE))
    (packages / 'card_that_is_not_there.py').write_text(CARD, encoding='utf-8')
    (packages / 'card_that_is_not_there.pth').write_text('import card_that_is_not_there\n', encoding='utf-8')


def noted(engine):
    """The launcher's own record of this installation, as it writes it when it has installed one."""
    from freevideo_engine import installed_files
    if installed_files.recorded(engine) is None:
        files = Path(installed_files.chosen(str(engine.parent))[0])
        files.mkdir(parents=True, exist_ok=True)
        installed_files.record(files, json.loads((engine / 'machine.json').read_text(encoding='utf-8'))['source'], engine)
    return installed_files.recorded(engine) is not None


def answers(engine, when):
    """{machine, estimate}: the question as the launcher asks it, without its window. What comes, and what goes to the other stream, is in the log."""
    from freevideo_engine import processes
    from freevideo_engine.model_downloader import installed_python
    python, source, environ = installed_python(engine)
    environ = dict(environ, FREEVIDEO_HOME=str(engine), PYTHONIOENCODING='utf-8')
    environ.pop('CUDA_VISIBLE_DEVICES', None)
    began = time.monotonic()
    done = subprocess.run(processes.module_command(ASKED, python=python, source=source), stdin=subprocess.DEVNULL, capture_output=True, encoding='utf-8', errors='replace',
                          env=environ, cwd=str(engine), timeout=ANSWERS)
    print('   ASKED %s: exit code %d after %.0f s' % (when, done.returncode, time.monotonic() - began), flush=True)
    said = {}
    for line in done.stdout.splitlines():
        print('      ' + line[:700], flush=True)
        try:
            said.update(json.loads(line))
        except ValueError:
            pass
    for line in done.stderr.splitlines()[-12:]:
        print('      other stream: ' + line[:300], flush=True)
    return said


def walk(tools, exe, engine, work, screens):
    card(engine)
    before = answers(engine, 'without the record of the launcher')
    tools.must('the launcher\'s record of the installation is there', noted(engine))
    said = answers(engine, 'with it')
    tools.check('asked without a window, both are answered: the computer, and what a time is worked out from', said.get('machine') and said.get('estimate'), before, said)
    aside(engine, 'read')
    window = Window(tools, exe, engine, work, 'read', screens)
    try:
        row = window.opened('Models', 'Speed')
        tools.must('read: "Models" and "Speed" open in the window of FreeVideo.exe', row.get('done'), row)
        began = time.monotonic()
        said = tools.until(lambda: remembered(engine).get('machine'), ANSWERS, .5)
        machine = said or {}
        tools.check('read: the answer is written down, with the graphics card', machine.get('vendor') == 'nvidia' and machine.get('arch') == 'ada' and isinstance(machine.get('kernels'), list),
                    remembered(engine), window.watch.rows)
        print('   ANSWER after %.0f s: %s' % (time.monotonic() - began, json.dumps(machine)), flush=True)
        print('   KEPT in', [str(path.relative_to(engine.parent)) for path in engine.parent.rglob('*' + facts(engine).name)], 'and looked for in', facts(engine).relative_to(engine.parent), flush=True)
        tools.check('read: FreeVideo.exe itself asked', any(window.watch.rows.values()), window.watch.rows)
        row = window.pages()
        tools.check('read: the page is there, and says nothing of a computer that could not be read',
                    row['done'] and not any(name.startswith(('No time estimate yet', 'GPU information could not be read', 'Not for this graphics card')) for name in row['names']), row)
        print('   NAMES', row['names'], flush=True)
        window.closed(tools)
    finally:
        window.end()
    aside(engine, 'reading')
    window = Window(tools, exe, engine, work, 'reading', screens)
    try:
        # The launcher may ask by itself once it is idle, before the page is opened: the window is closed as soon as somebody is asked.
        shown = tools.until(lambda: windows_of({process.pid for process in window.one.processes()}), OPENS, .2)
        tools.must('reading: the window is there', shown)
        window.open_meanwhile('Speed')
        asked = tools.until(window.watch.alive, OPENS, .05)
        if not asked:
            raise tools.CannotTell('nobody was asked while the window was open')
        if not window.watch.alive():
            raise tools.CannotTell('the question was over before the window could be closed')
        print('   closed while it is asked', flush=True)
        window.closed(tools)
    finally:
        window.end()


def main():
    source, base, work, exe = (Path(one).resolve() for one in sys.argv[1:5])
    sys.path.insert(0, str(source))
    import closed_install as tools
    screens = work / 'screens'
    screens.mkdir(parents=True)
    engines = [path.parent for path in base.glob('*/FreeVideo/FreeVideo-engine/machine.json')]
    try:
        if len(engines) != 1:
            raise tools.CannotTell('one installation is needed, here are %d' % len(engines))
        walk(tools, exe, engines[0], work, screens)
    except tools.Red:
        pass
    except tools.CannotTell as error:
        print('VERDICT: CANNOT TELL,', error, flush=True)
        return 2
    except Exception as error:      # noqa: BLE001 - the log must say that the check did not finish
        tools.bad.append('the check does not run to its end: %s %s' % (type(error).__name__, error))
    print('VERDICT:', 'FAIL' if tools.bad or not tools.told else 'PASS', '; '.join(tools.bad), flush=True)
    return 1 if tools.bad or not tools.told else 0


if __name__ == '__main__':
    code = main()
    sys.stdout.flush()
    os._exit(code)
