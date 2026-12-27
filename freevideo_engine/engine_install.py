"""The first start of a new installation: the engine is installed in the background while the page is already in use.

`start(engine, python)` begins `setup --only engine` as a detached process of its own (closing the launcher that started it does
not stop it, `stop(engine)` does; one started again from the page goes on too on Windows, and ends with the page service on
Linux and a Mac, whose supervisor ends all below it) and `read(engine)` is what the page shows: {state: absent|installing|ready|failed, step, done, total, reason},
and `offline` while its downloads wait for the network,
in <engine>/launcher/engine-install.json. Only this module and the process it starts write that file.
"""
import json
import logging
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .long_paths import io_path
from .monitoring import save

STATES = ('absent', 'installing', 'ready', 'failed')
# A running install that has not touched its file for this long is taken for dead (its process id is checked first).
STALE_SECONDS = 15 * 60


def folder(engine):
    # io_path: a deep Windows folder is still written.
    return io_path(Path(engine) / 'launcher')


def log_path(engine):
    return folder(engine) / 'engine-install.log'


# Written to the log as each run begins: the log keeps every run, and only the last one says why the last one failed.
RUN_STARTED = '--- Engine install started ---'
FAILURE_LINES = 2000


SAID = 'Setup failed: '
# How the error that ends a program looks: "OSError: [Errno 28] ...", "ERROR: ...". An interruption is no cause.
_ERROR_LINE = re.compile(r'(?:ERROR|(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?:Error|Exception))(?::|$)')


def _last_run(engine):
    """(the lines of the last run in the log, where in them its last "Setup failed" line is or None)."""
    try:
        lines = log_path(engine).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return [], None
    begun = max((at for at, line in enumerate(lines) if line == RUN_STARTED), default=-1)
    lines = [line.rstrip() for line in lines[begun + 1:]]
    return lines, max((at for at, line in enumerate(lines) if line.startswith(SAID)), default=None)


def failure_text(engine):
    """What the last run said about its failure, '' when its log cannot be read.

    It begins at the run's "Setup failed" line: the failed step and its cause stand there, and the step's whole output
    follows them (a check prints a report of some hundred lines), so the end of the log alone leaves the cause out. A
    run that ended without that line is known by its last lines."""
    lines, said = _last_run(engine)
    if said is None:
        return '\n'.join(line for line in lines[-80:] if line)
    lines = lines[said:]
    lines[0] = re.sub(r'^Setup failed: (?:[\w.]+: (?=Failed step: ))?', '', lines[0])
    if len(lines) > FAILURE_LINES:
        lines = lines[:FAILURE_LINES // 2] + ['...'] + lines[-FAILURE_LINES // 2:]
    return '\n'.join(lines)


def says_why(engine):
    """Whether the last run's own output gives the error that ended it. A run that filled the disk, or may not write its
    folder, cannot write its record either: by the record alone it was cut off, and its output still says what was wrong."""
    lines, said = _last_run(engine)
    # An error with more output after it was got over.
    last = [line.strip() for line in lines if line.strip()][-5:]
    return (said is not None and not lines[said].startswith(SAID + 'KeyboardInterrupt')) or any(map(_ERROR_LINE.match, last))


def status_path(engine):
    return folder(engine) / 'engine-install.json'


def _alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == 'nt':
        import ctypes
        handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259    # STILL_ACTIVE
    # One this process started and that has ended stays in the process table until it is collected. _watch does that, for
    # its exit code: here it is only looked at.
    try:
        if hasattr(os, 'waitid'):
            if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None:
                return False
        else:                    # a Mac before Python 3.13
            import psutil
            if psutil.Process(pid).status() == psutil.STATUS_ZOMBIE:
                return False
    except Exception:  # noqa: BLE001 - not this process's child, gone, or psutil is missing: the look below tells
        pass
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# (pid, started) found true and until when that is believed: the page and the launcher ask often, and on a Mac the answer
# comes from a program (ps).
_known = (None, 0.)


def _running(value):
    """Whether the process that wrote the record still runs. After a power cut the system gives its number to another
    program, which was created at another time."""
    global _known
    pid, started = value.get('pid'), value.get('started')
    if not _alive(pid):
        return False
    if started is None:
        # Written by start() or by an earlier version: its process was there before the record.
        try:
            import psutil
            return psutil.Process(pid).create_time() <= value['at'] + 60
        except Exception:
            return True
    if _known[0] != (pid, started) or time.monotonic() >= _known[1]:
        from .processes import started_at
        if started_at(pid, shared=True) not in (started, None):   # None: it cannot be read
            return False
        _known = (pid, started), time.monotonic() + 10
    return True


def _watch(engine, child, record, run=None):
    """How the install's process ended is known here alone: one that was ended from outside, or that crashed, writes nothing
    itself. A child that ended before it wrote a record of its own leaves the one of this process, which lives on."""
    code = child.wait()
    row = _note_end(engine, run, exit_code=code, ended_at=time.time()) if type(code) is int else None
    try:
        if json.loads(status_path(engine).read_text(encoding='utf-8')) == record:
            save(status_path(engine), dict(record, state='failed', reason='stopped', pid=None))
    except (OSError, ValueError):
        pass
    if row and os.name == 'nt':
        from . import crash_event
        if crash_event.native(code):
            # Up to some seconds: Windows writes its entry a moment later. The child may be the small program of a virtual
            # environment, which passes on the code of the Python it starts: the record holds that one's id.
            found = crash_event.read(row['at'], pids={child.pid, (_record(engine) or {}).get('pid')})
            if found.get('module'):
                _note_end(engine, run, crash=crash_event.line(found))


def end_path(engine):
    return folder(engine) / 'engine-install-end.json'


# How many ended runs before the present one are kept: a run that is started again hides the one before it.
EARLIER_RUNS = 3


def _ends(engine):
    """What is known about the end of the last run {run, at, starter, held, asked, exit_code, ended_at, crash, earlier}, {}
    without any. `asked`: when the person cancelled it. `run` is in its record too: an earlier version writes none, and its run is not the one described here."""
    try:
        value = json.loads(end_path(engine).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) and type(value.get('at')) in (int, float) else {}


def _note_end(engine, run, **more):
    """Adds to the record of run `run`, None when another run has begun since or the disk does not take it."""
    if not run or _ends(engine).get('run') != run:
        return None         # looked at first: the lock below would make the folder again where it was deleted
    with _one_start(engine, 5):
        row = _ends(engine)
        if row.get('run') != run:
            return None
        row.update(more)
        return row if _save_end(engine, row) else None


def _save_end(engine, row):
    """False where the disk does not take it: only how the run ended is not told then."""
    try:
        save(end_path(engine), row)
        return True
    except OSError:
        return False


@contextmanager
def _one_start(engine, wait):
    """The launcher and the page service both start an install that ended: one after the other, so the second one reads
    what the first began. A lock not had in time is gone without: setup.lock still lets only one install, and both callers
    have a window or a page that must not stand still."""
    from .locking import runtime_lock
    held = runtime_lock(folder(engine) / 'engine-install-start.lock', inherit=False, wait_seconds=wait)
    try:
        held.__enter__()
    except (OSError, ValueError):
        held = None
    try:
        yield
    finally:
        if held is not None:
            held.__exit__(None, None, None)


# Windows ends the programs of a session that signs out or shuts down with this code (DBG_TERMINATE_PROCESS).
_SESSION_ENDED = 0x40010004


# exit_reading's words for a process that something else ended; an error of its own and a crash are not among them.
ENDED_FROM_OUTSIDE = ('interrupted', 'terminated_externally', 'killed_by_signal')


def _how(row):
    """One ended run in fixed words and numbers: its exit code and what that code stands for."""
    code = row.get('exit_code')
    if row.get('asked'):
        return 'ended by Cancel in FreeVideo after %d s' % max(0, row['asked'] - row['at'])
    if type(code) is not int:
        try:
            import psutil
            if psutil.boot_time() > row['at'] + 1:
                return 'no exit code, the computer was restarted since it began'
            from .processes import started_at
            pid, started = row.get('starter') or (None, None)
            if not _alive(pid) or started is not None and started_at(pid, shared=True) not in (started, None):
                return 'no exit code, the program that started it was closed too'
        except Exception:  # noqa: BLE001 - an unreadable detail must not hide the failure it belongs to
            pass
        return 'no exit code'
    from .exit_diagnostics import exit_reading
    reading = exit_reading(code)
    kind = 'session_ended' if os.name == 'nt' and code & 0xFFFFFFFF == _SESSION_ENDED else reading['exit_class']
    text = 'exit code %s (%s)' % ('0x%08X' % (code & 0xFFFFFFFF) if os.name == 'nt' else code, kind.replace('_', ' '))
    if type(row.get('ended_at')) in (int, float):
        text += ' after %d s' % max(0, row['ended_at'] - row['at'])
    # FreeVideo ends an install in one place, stop(), which says so (above).
    return text + (', not ended by FreeVideo' if kind in ENDED_FROM_OUTSIDE and not row.get('held') else '')


def ending(engine):
    """How the process of a run that ended without a word of its own ended, and the runs before it, as lines for the
    technical details. [] when the last run said itself why it failed."""
    row, record = _ends(engine), _record(engine)
    if not row or not record or record.get('run') != row.get('run') or read(engine)['reason'] != 'stopped':
        return []
    lines = ['Installation process: ' + _how(row)]
    if row.get('crash'):
        lines.append(str(row['crash']))
    if row.get('held'):
        lines.append('It could not be started apart from the program that started it, and may have ended with it.')
    # Numbers and fixed words alone: the card is chosen by the words of this text, and an earlier run's are not this one's.
    lines += ['Earlier installation process: ' + earlier for earlier in row.get('earlier') or [] if isinstance(earlier, str)]
    return lines


def _auto_path(engine):
    return folder(engine) / 'engine-install-auto.json'


def auto_used(engine):
    """Whether the page may not start a failed install by itself any more: it, or the launcher, did so already."""
    try:
        return json.loads(_auto_path(engine).read_text(encoding='utf-8')).get('used') is True
    except (OSError, ValueError, AttributeError):
        return False


def mark_auto(engine, used):
    try:
        if used:
            _auto_path(engine).write_text(json.dumps(dict(used=True, at=time.time())), encoding='utf-8')
        else:
            _auto_path(engine).unlink()
    except OSError:
        pass


def installed(engine):
    """True once an installation finished: machine.json says ready (any model state)."""
    try:
        value = json.loads((Path(engine) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get('ready') is True


def _record(engine):
    try:
        value = json.loads(status_path(engine).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read(engine):
    """What the page reads. A record whose process is gone is shown as failed, never as still running."""
    value = _record(engine)
    if value and value.get('state') == 'installing' and not _running(value):
        # It may have written its own end, and ended, between the two looks: its own word counts.
        value = _record(engine)
    if not value or value.get('state') not in STATES:
        return dict(state='ready' if installed(engine) else 'absent', step='', done=0, total=0, reason=None)
    if value['state'] in ('failed', 'absent') and installed(engine):
        # Installed another way since (offline packages, the full setup, Repair): only this module writes the record.
        value = dict(value, state='ready', reason=None)
    took_part = value['state'] == 'installing'      # its step is in the phase file until it writes its own end
    if took_part and not _running(value):
        value = dict(value, state='ready' if installed(engine) else 'failed',
                     reason=None if installed(engine) else (value.get('reason') or 'stopped'))
    if took_part:
        try:
            value = dict(value, **json.loads(phase_path(engine).read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            pass
    return dict(state=value['state'], step=str(value.get('step') or ''), done=int(value.get('done') or 0),
                total=int(value.get('total') or 0), reason=value.get('reason'),
                **dict(offline=True) if took_part and value['state'] == 'installing' and value.get('offline') is True else {})


def _installer(engine):
    """(pid, when it was created) of the install that runs, as it wrote them itself; None while only start() has written (the
    process id there is the launcher's or the page service's own) or where an earlier version wrote the record."""
    try:
        value = json.loads(status_path(engine).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict) or value.get('state') != 'installing' or not value.get('started'):
        return None
    return value.get('pid'), value['started']


def _end(pid, created):
    """Ends process `pid` if it is still the one created then. What it started ends with it: its steps (processes.popen), and
    a download's curl, which would go on writing to the file that the next install continues (run() on Windows, the process
    group elsewhere). False: it is not ours to end, or the system does not allow it."""
    from . import processes
    if pid in (os.getpid(), os.getppid()):
        return False
    if os.name == 'nt':
        from .win32 import end_process
        return end_process(pid, created)
    if processes.started_at(pid, shared=True) != created:
        return True   # the install ended, and its pid belongs to another program or to none
    try:
        # start() made it the first of a group of its own; the steps have others, and their supervisors end them.
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGKILL)
        else:
            os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        return False
    return True


def _released(engine, seconds):
    """Whether the install and every process it started have let go of the installation (setup.lock is the installer's,
    engine.lock its steps' too)."""
    from .locking import runtime_lock
    deadline = time.monotonic() + seconds
    try:
        for name in ('setup.lock', 'engine.lock'):
            with runtime_lock(Path(engine) / name, inherit=False, wait_seconds=max(0, deadline - time.monotonic())):
                pass
    except (OSError, ValueError):
        return False
    return True


def stop(engine, *, wait=15, release=15):
    """The person cancelled the install: its process and the steps it runs end, what was downloaded stays for the next start.
    The record then says 'absent', which nothing takes up by itself. False when it goes on: it could not be ended."""
    engine, deadline = Path(engine), time.monotonic() + wait
    while (found := _installer(engine)) is None:
        if read(engine)['state'] != 'installing':
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(.05)
    before = json.loads(status_path(engine).read_text(encoding='utf-8'))
    gone = dict(state='absent', step='', done=0, total=0, reason=None, pid=None, at=time.time())
    # First the record, then the process: a page that asks in between would read a dead install and start it again.
    # On a full drive nothing can be written: the install ends all the same, and its record goes after it.
    try:
        save(status_path(engine), gone)
        written = True
    except OSError:
        written = False
    _note_end(engine, before.get('run'), asked=time.time())
    if not _end(*found):
        _note_end(engine, before.get('run'), asked=None)
        if written:
            save(status_path(engine), before)
        return False
    if not _released(engine, release):
        logging.warning('[FreeVideo] The install was stopped, and a step of it still holds the folder after %s s.', release)
    after = _record(engine) or {}
    # It wrote its own end in that moment. A run begun since is another one's.
    if not written or read(engine)['state'] == 'failed' and after.get('run') == before.get('run'):
        try:
            save(status_path(engine), gone)
        except OSError:
            status_path(engine).unlink(missing_ok=True)
    return True


def stopped(engine):
    """Whether an install the person cancelled, or that went away without a word (the computer was restarted), left its
    files in this folder: the next one goes on from them."""
    if not status_path(engine).is_file():
        return False
    row = read(engine)
    return row['state'] == 'absent' or (row['state'], row['reason']) == ('failed', 'stopped')


def phase_path(engine):
    return folder(engine) / 'engine-install-phase.json'


# The run an install belongs to, given to its process: its record and _ends name the same one.
RUN_ENV = 'FREEVIDEO_INSTALL_RUN'


def _write(engine, state, *, pid=None, started=None, reason=None):
    try:
        phase = json.loads(phase_path(engine).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        phase = {}
    save(status_path(engine), dict(state=state, step=phase.get('step', ''), done=phase.get('done', 0),
                                   total=phase.get('total', 0), reason=reason, pid=pid, started=started, at=time.time(), run=os.environ.get(RUN_ENV)))


LAUNCH = ('import sys; sys.path.insert(0, sys.argv[1]); from freevideo_engine.engine_install import run; '
          'raise SystemExit(run(sys.argv[2], sys.argv[3:]))')


def start(engine, python=None, *, source=None, extra=()):
    """Begin the engine install when none is running and none is finished. Returns the state read afterwards.

    `python` runs the install (not the engine environment the install replaces); `source` is the engine code folder it
    imports from, since neither the launcher's folder nor that Python has it on its path."""
    engine = Path(engine)
    folder(engine).mkdir(parents=True, exist_ok=True)
    with _one_start(engine, .5):
        return _start(engine, python, source, extra)


def _start(engine, python, source, extra):
    current = read(engine)
    if current['state'] in ('installing', 'ready'):
        return current
    source = Path(source) if source else Path(__file__).resolve().parent.parent
    from . import processes
    before, run = _ends(engine), secrets.token_hex(8)
    if current['state'] != 'failed' and not before.get('asked'):
        before = {}
    earlier = before.get('earlier') or []
    if before:
        # Said now: later the computer has been restarted, whatever ended that run.
        try:
            phase = json.loads(phase_path(engine).read_text(encoding='utf-8'))
            where = ', at step %d of %d' % (phase['done'], phase['total'])
        except (OSError, ValueError, KeyError, TypeError):
            where = ''
        earlier = [_how(before) + where, *earlier][:EARLIER_RUNS]
    ends = dict(run=run, at=time.time(), starter=(os.getpid(), processes.started_at(os.getpid(), shared=True)), earlier=earlier)
    # Written first, under this process's id: the child replaces it with its own and may end it (failed/ready) before
    # this function returns, and nothing written afterwards could cover that.
    # It holds no `started`: only the install writes that, so a record without it is known as the starter's own process,
    # never as the install's. _running then goes by the time of the record.
    # The last run's phase ("Setup failed") must not title the new run until it reports its own.
    try:
        (folder(engine) / 'engine-install-phase.json').unlink()
    except OSError:
        pass
    record = dict(state='installing', step='', done=0, total=0, reason=None, pid=os.getpid(), at=time.time(), run=run)
    save(status_path(engine), record)
    _save_end(engine, ends)
    flags = {}
    if os.name == 'nt':
        # Out of the job: the page service is held in one by the launcher, and an install it starts again would end with it.
        flags['creationflags'] = processes.APART
    else:
        flags['start_new_session'] = True
    try:
        # The environment of every setup, without this computer's own Python settings (but the addresses it downloads from),
        # and a curl that stays when the launcher closes.
        from .comfy_environment import isolated_environment
        from .linux_bundle import lasting_curl
        from .network import own_addresses
        from .windows_ux import external_python
        environment = dict(lasting_curl(isolated_environment(engine, source), engine), **own_addresses(), FREEVIDEO_HOME=str(engine),
                           PYTHONUNBUFFERED='1', **{RUN_ENV: run}, FREEVIDEO_PHASE_FILE=str(Path(engine) / 'launcher' / 'engine-install-phase.json'))
        environment.pop('FREEVIDEO_UI_EVENTS', None)   # its log is for people, and _register_models reads a plan from the output
        command = [str(python or sys.executable), '-I', '-X', 'utf8', '-c', LAUNCH, str(source), str(engine), *extra]
        # external_python: the packaged launcher's own DLL folder must not be searched by the install and its steps.
        with open(log_path(engine), 'ab') as log, external_python():
            log.write(('\n' + RUN_STARTED + '\n').encode())
            log.flush()
            options = dict(stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=str(source))
            try:
                child = subprocess.Popen(command, **options, **flags)
            except OSError:
                if os.name != 'nt':
                    raise
                # A job that lets nothing out: the install runs inside it.
                flags['creationflags'] &= ~processes.OUT_OF_JOB
                child = subprocess.Popen(command, **options, **flags)
                _save_end(engine, dict(ends, held=True))
    except BaseException:
        try:
            save(status_path(engine), dict(state='failed', step='', done=0, total=0, reason='not_started', pid=None, at=time.time(), run=run))
        except OSError:          # a full disk: no record is better than one that says it runs
            status_path(engine).unlink(missing_ok=True)
        raise
    threading.Thread(target=_watch, args=(engine, child, record, run), name='freevideo-engine-install', daemon=True).start()
    return read(engine)


def _register_models(engine, extra=()):
    """Model files already in place (models linked or copied in before the first start) are recorded now, so the video
    model reads as installed without a second step. Only when the plan has nothing to download; otherwise the models
    page asks as before. Any trouble leaves the engine-only record as it is."""
    import contextlib, io
    from . import bootstrap
    base = ['--root', str(engine), '--yes', '--accept-model-license', '--no-launch', '--plain', *extra]
    try:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = bootstrap.main([*base, '--plan', '--json'])
        plan = json.loads(out.getvalue())
        plan = plan.get('plan', plan)
        if code not in (0, None) or plan.get('errors') or plan.get('model_download_bytes') != 0:
            return
        bootstrap.main(base)
    except (SystemExit, Exception):
        return


_own_job = None


def _hold_children():
    """On Windows a started program outlives this process, however it ends, unless a job holds both."""
    global _own_job
    if os.name != 'nt' or _own_job is not None:
        return
    from .win32 import Job, kernel32
    try:
        job = Job()
    except OSError as error:
        logging.warning('[FreeVideo] No job for the installation: %s', error)
        return
    try:
        job.assign(kernel32().GetCurrentProcess())
    except OSError as error:
        job.close()
        logging.warning('[FreeVideo] The installation is in no job of its own: %s', error)
        return
    _own_job = job      # never closed: that would end this process


def run(engine, extra=()):
    """The detached process: install, then record how it ended. Returns the exit code."""
    engine = Path(engine)
    _hold_children()
    from . import bootstrap, processes
    _write(engine, 'installing', pid=os.getpid(), started=processes.started_at(os.getpid(), shared=True))
    try:
        code = bootstrap.main(['--root', str(engine), '--only', 'engine', '--yes', '--accept-model-license',
                               '--no-launch', '--plain', *extra])
    except SystemExit as stop:
        code = stop.code if isinstance(stop.code, int) else 1
    except BaseException as error:
        _write(engine, 'failed', reason=type(error).__name__)
        raise
    if code in (0, None) and installed(engine):
        _register_models(engine, extra)
        _write(engine, 'ready')
        return 0
    _write(engine, 'failed', reason='setup_failed' if code in (0, None) else 'exit_%s' % code)
    return code if isinstance(code, int) and code else 1


if __name__ == '__main__':
    raise SystemExit(run(sys.argv[1], sys.argv[2:]))
