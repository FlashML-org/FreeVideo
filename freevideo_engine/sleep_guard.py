"""How each system is asked not to sleep on its own, and what it says about its power.

Windows holds a power request (windows_power), Linux the desktop's and logind's sleep inhibitors, macOS its own power
assertion (macos_power). An explicit sleep, a closed lid and the display turning off keep their normal meaning. When a
hold is taken, for what and whether the person wants it is keep_awake's part.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time


def on_battery():
    """True only when the machine reports running on battery; unknown counts as plugged in."""
    try:
        if sys.platform == 'win32':
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [('ACLineStatus', ctypes.c_ubyte), ('BatteryFlag', ctypes.c_ubyte), ('BatteryLifePercent', ctypes.c_ubyte),
                            ('SystemStatusFlag', ctypes.c_ubyte), ('BatteryLifeTime', ctypes.c_uint32), ('BatteryFullLifeTime', ctypes.c_uint32)]
            status = Status()
            return bool(ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(status))) and status.ACLineStatus == 0
        if sys.platform.startswith('linux'):
            supplies = list(Path('/sys/class/power_supply').iterdir())
            kinds = {path: (path / 'type').read_text().strip() for path in supplies if (path / 'type').is_file()}
            mains = [path for path, kind in kinds.items() if kind in ('Mains', 'USB')]
            if not any(kind == 'Battery' for kind in kinds.values()) or not mains:
                return False
            return not any((path / 'online').read_text().strip() == '1' for path in mains if (path / 'online').is_file())
    except (OSError, ValueError):
        pass
    return False


WHY = 'FreeVideo is working on your videos'


def _start(command):
    """The helper while it holds its inhibitor, or None when it ended at once (refused or unavailable)."""
    try:
        # Its own process group, so the release ends the helper and the command it waits on together.
        return subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return None


def _holding(processes, seconds=.3):
    """The helpers still running after a short wait; one that is refused exits at once."""
    deadline = time.monotonic() + seconds
    for process in processes:
        try:
            process.wait(timeout=max(0., deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            continue
    return [process for process in processes if process.poll() is None]


def _linux_inhibitors():
    """Helpers that each hold one sleep inhibitor while they run; every hold also ends with this process.

    A desktop suspends an idle computer through logind as the same user, and logind lets that request past
    the user's own inhibitors, so the desktop's own list is held too: gnome-session (suspend only, so the
    screen still blanks and locks) and KDE's power management. logind's hold covers its own idle action and
    a computer without a desktop; where blocking sleep is not allowed (a remote session), the idle hold alone
    is kept.
    """
    if not shutil.which('tail'):
        return []
    wait = ['tail', f'--pid={os.getpid()}', '-f', '/dev/null']
    commands = []
    tool = shutil.which('gnome-session-inhibit')
    if tool:
        commands.append([tool, '--app-id', 'FreeVideo', '--reason', WHY, '--inhibit', 'suspend', *wait])
    tool = shutil.which('kde-inhibit')
    if tool:
        commands.append([tool, '--power', *wait])
    logind = shutil.which('systemd-inhibit')

    def hold(what):
        return [logind, f'--what={what}', '--who=FreeVideo', f'--why={WHY}', '--mode=block', *wait]
    if logind:
        commands.append(hold('sleep:idle'))
    started = [(command, _start(command)) for command in commands]
    held = _holding([process for _, process in started if process is not None])
    if logind and not any(process in held for command, process in started if command[0] == logind):
        held += _holding([process for process in [_start(hold('idle'))] if process is not None])
    return held


def _release(processes):
    for process in processes:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except OSError:
            process.terminate()
    for process in processes:
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                process.kill()
            process.wait()


class Helpers:
    """The Linux inhibitors: gone when the last of the helper processes that hold them has ended."""
    method, refused = 'inhibitor', None

    def __init__(self, processes):
        self.processes = processes

    def alive(self):
        self.processes = [process for process in self.processes if process.poll() is None]
        return bool(self.processes)

    def release(self):
        _release(self.processes)


class Assertion:
    """The Mac's power assertion (macos_power)."""
    method, refused = 'assertion', None

    def __init__(self, guard):
        self.guard = guard

    def alive(self):
        return True

    def release(self):
        self.guard.__exit__(None, None, None)


def hold():
    """Ask this system to stay awake: something with alive(), release(), method and refused; None where it offers no way.
    Taken and released on one thread."""
    if sys.platform == 'win32':
        from . import windows_power
        return windows_power.hold(WHY)
    if sys.platform == 'darwin':
        from .macos_power import awake as mac_awake
        guard = mac_awake()
        return Assertion(guard) if guard.__enter__() else None
    if sys.platform.startswith('linux'):
        processes = _linux_inhibitors()
        return Helpers(processes) if processes else None
    return None


def supported():
    """Whether the setting means something here: not on a Linux server without a desktop."""
    if sys.platform.startswith('linux'):
        return bool((os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')) and shutil.which('tail')
                    and any(shutil.which(tool) for tool in ('gnome-session-inhibit', 'kde-inhibit', 'systemd-inhibit')))
    return sys.platform in ('win32', 'darwin')


def _linux_battery():
    """The charge of the computer's own battery, not of a mouse or a headset beside it."""
    for path in Path('/sys/class/power_supply').iterdir():
        try:
            if (path / 'type').read_text().strip() != 'Battery':
                continue
            if (path / 'scope').is_file() and (path / 'scope').read_text().strip() == 'Device':
                continue
            return max(0, min(100, int((path / 'capacity').read_text())))
        except (OSError, ValueError):
            continue
    return None


def _mac_battery():
    text = subprocess.run(['/usr/bin/pmset', '-g', 'batt'], capture_output=True, text=True, timeout=5).stdout
    charge = re.search(r'InternalBattery[^\n]*?(\d{1,3})%', text)
    return ("'Battery Power'" in text if charge else False), int(charge[1]) if charge else None


POWER_SECONDS = 5.
_power = (None, None)


def power():
    """What the page's hints rest on; None where the system does not say.

    battery: running on battery. percent: its charge. may_sleep: on battery now, this computer sleeps in the end although
    it is asked not to (Windows with Modern Standby; only where Windows says so). sleep_after: seconds without use after
    which it sleeps on battery; 0: never, so it does not sleep either way."""
    global _power
    read_at, value = _power
    if read_at is not None and time.monotonic() - read_at < POWER_SECONDS:
        return dict(value)
    value = dict(battery=None, percent=None, may_sleep=False, sleep_after=None)
    try:
        if sys.platform == 'win32':
            from . import windows_power
            value['battery'], value['percent'] = windows_power.battery()
            if value['battery'] and value['percent'] is not None:
                value['sleep_after'] = windows_power.sleep_after_on_battery()
                value['may_sleep'] = value['sleep_after'] != 0 and windows_power.modern_standby() is True
        elif sys.platform == 'darwin':
            value['battery'], value['percent'] = _mac_battery()
        else:
            value['battery'], value['percent'] = on_battery(), _linux_battery()
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        pass
    _power = (time.monotonic(), value)
    return dict(value)


@contextmanager
def awake():
    """Keep the computer awake for the duration of a video; yields whether it is held."""
    from .keep_awake import work
    with work('video') as held:
        yield held
