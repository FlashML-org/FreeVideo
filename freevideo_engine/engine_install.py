"""The first start of a new installation: the engine is installed in the background while the page is already in use.

`start(engine, python)` begins `setup --only engine` as a detached process of its own (closing the launcher or the page does
not stop it) and `read(engine)` is what the page shows: {state: absent|installing|ready|failed, step, done, total, reason}
in <engine>/launcher/engine-install.json. Only this module and the process it starts write that file.
"""
import json
import os
import re
import subprocess
import sys
import time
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


def failure_text(engine):
    """What the last run said about its failure, '' when its log cannot be read.

    It begins at the run's "Setup failed" line: the failed step and its cause stand there, and the step's whole output
    follows them (a check prints a report of some hundred lines), so the end of the log alone leaves the cause out. A
    run that ended without that line is known by its last lines."""
    try:
        lines = log_path(engine).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return ''
    begun = max((at for at, line in enumerate(lines) if line == RUN_STARTED), default=-1)
    lines = [line.rstrip() for line in lines[begun + 1:]]
    said = max((at for at, line in enumerate(lines) if line.startswith('Setup failed: ')), default=None)
    if said is None:
        return '\n'.join(line for line in lines[-80:] if line)
    lines = lines[said:]
    lines[0] = re.sub(r'^Setup failed: (?:[\w.]+: (?=Failed step: ))?', '', lines[0])
    if len(lines) > FAILURE_LINES:
        lines = lines[:FAILURE_LINES // 2] + ['...'] + lines[-FAILURE_LINES // 2:]
    return '\n'.join(lines)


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
    try:
        # One this process started and that was killed stays in the process table until it is collected here.
        if os.waitpid(pid, os.WNOHANG)[0] == pid:
            return False
    except OSError:
        pass   # not this process's child, or collected already
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def installed(engine):
    """True once an installation finished: machine.json says ready (any model state)."""
    try:
        value = json.loads((Path(engine) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get('ready') is True


def read(engine):
    """What the page reads. A record whose process is gone is shown as failed, never as still running."""
    try:
        value = json.loads(status_path(engine).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        value = None
    if not isinstance(value, dict) or value.get('state') not in STATES:
        return dict(state='ready' if installed(engine) else 'absent', step='', done=0, total=0, reason=None)
    if value['state'] == 'failed' and installed(engine):
        # Installed another way since (offline packages, the full setup, Repair): only this module writes the record.
        value = dict(value, state='ready', reason=None)
    if value['state'] == 'installing' and not _alive(value.get('pid')):
        value = dict(value, state='ready' if installed(engine) else 'failed',
                     reason=None if installed(engine) else (value.get('reason') or 'stopped'))
    if value['state'] == 'installing':
        try:
            value = dict(value, **json.loads(phase_path(engine).read_text(encoding='utf-8')))
        except (OSError, ValueError, TypeError):
            pass
    return dict(state=value['state'], step=str(value.get('step') or ''), done=int(value.get('done') or 0),
                total=int(value.get('total') or 0), reason=value.get('reason'))


def phase_path(engine):
    return folder(engine) / 'engine-install-phase.json'


def _write(engine, state, *, pid=None, reason=None):
    try:
        phase = json.loads(phase_path(engine).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        phase = {}
    save(status_path(engine), dict(state=state, step=phase.get('step', ''), done=phase.get('done', 0),
                                   total=phase.get('total', 0), reason=reason, pid=pid, at=time.time()))


LAUNCH = ('import sys; sys.path.insert(0, sys.argv[1]); from freevideo_engine.engine_install import run; '
          'raise SystemExit(run(sys.argv[2], sys.argv[3:]))')


def start(engine, python=None, *, source=None, extra=()):
    """Begin the engine install when none is running and none is finished. Returns the state read afterwards.

    `python` runs the install (not the engine environment the install replaces); `source` is the engine code folder it
    imports from, since neither the launcher's folder nor that Python has it on its path."""
    engine = Path(engine)
    current = read(engine)
    if current['state'] in ('installing', 'ready'):
        return current
    source = Path(source) if source else Path(__file__).resolve().parent.parent
    folder(engine).mkdir(parents=True, exist_ok=True)
    # Written first, under this process's id: the child replaces it with its own and may end it (failed/ready) before
    # this function returns, and nothing written afterwards could cover that.
    # The last run's phase ("Setup failed") must not title the new run until it reports its own.
    try:
        (folder(engine) / 'engine-install-phase.json').unlink()
    except OSError:
        pass
    save(status_path(engine), dict(state='installing', step='', done=0, total=0, reason=None, pid=os.getpid(), at=time.time()))
    log = open(log_path(engine), 'ab')
    log.write(('\n' + RUN_STARTED + '\n').encode())
    log.flush()
    # The launcher itself starts this too: with the environment its children get, and a curl that stays when it closes.
    from .linux_bundle import child_environment, lasting_curl
    environment = dict(lasting_curl(child_environment(), engine), FREEVIDEO_HOME=str(engine), PYTHONUNBUFFERED='1',
                       FREEVIDEO_PHASE_FILE=str(Path(engine) / 'launcher' / 'engine-install-phase.json'))
    flags = {}
    if os.name == 'nt':
        flags['creationflags'] = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED_PROCESS | NEW_PROCESS_GROUP | NO_WINDOW
    else:
        flags['start_new_session'] = True
    try:
        subprocess.Popen([str(python or sys.executable), '-I', '-X', 'utf8', '-c', LAUNCH, str(source), str(engine), *extra],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=environment, cwd=str(source), **flags)
    except BaseException:
        save(status_path(engine), dict(state='failed', step='', done=0, total=0, reason='not_started', pid=None, at=time.time()))
        raise
    finally:
        log.close()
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


def run(engine, extra=()):
    """The detached process: install, then record how it ended. Returns the exit code."""
    engine = Path(engine)
    _write(engine, 'installing', pid=os.getpid())
    from . import bootstrap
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
