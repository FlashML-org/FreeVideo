"""The page service loads while the launcher's window is open and nobody has pressed Launch yet; pressed, it opens at once.

Most of the time between the key and the page goes into starting Python and loading the service's modules. That needs nothing of what
the key decides: so it is done as soon as the window is there. The process is started with the very command a start uses. It only loads.
It takes no port, reads no model, asks no graphics card, writes no file and changes nothing of the launcher's state; then it waits for one
line on its input, {env, log}. With that line it goes on as the page service of this start. Without one (the launcher was closed, or ended
in any other way) its input ends, and so does it.

What it was started with has to be what the start would use now: the same command, source and environment. Anything else, and a process
that has ended, is no failure: the service is started as ever. The launcher ends it before it changes anything of the installation."""
import json
import os
import subprocess
import sys
import threading

ENV = 'FREEVIDEO_SERVICE_WAITS'
OWN = 'loopback', 'page_native', 'kept_queue', 'later', 'startup_work', 'service_note'        # what page_service.main loads beside the groups


# The new process ---------------------------------------------------------------------------------------------------
def wait():
    """Called by the page service first of all: load what it will need, and go on when the launcher says so."""
    import importlib
    from . import route_groups, start_steps
    for name in (*OWN, *(name for name, _ in route_groups.GROUPS)):
        try:
            importlib.import_module('%s.%s' % (__package__, name))
        except Exception:       # noqa: BLE001 - said when the service itself needs it
            pass
    line = sys.stdin.buffer.readline()
    if not line.endswith(b'\n'):
        raise SystemExit(0)
    told = json.loads(line)
    os.environ.update(told['env'])
    binary = getattr(os, 'O_BINARY', 0)          # Windows ends the lines a second time otherwise: an empty one after each
    for path, flags, numbers in ((os.devnull, os.O_RDONLY, (0,)), (told['log'], os.O_WRONLY | os.O_APPEND | os.O_CREAT, (1, 2))):
        opened = os.open(path, flags | binary)
        for number in numbers:          # what it starts later inherits these
            os.dup2(opened, number)
        os.close(opened)
    start_steps.begin()


# The launcher ------------------------------------------------------------------------------------------------------
def written_by(source):
    """Whether the FreeVideo at `source` has this: the launcher can be newer than it."""
    from .long_paths import io_path
    return (io_path(source) / 'freevideo_engine' / os.path.basename(__file__)).is_file()


def _written(source):
    """When the source at this place was written: another window can put another one there while this one is open."""
    from .long_paths import io_path
    found = []
    for name in ('launcher-source.json', 'freevideo_engine/__init__.py'):
        try:
            state = (io_path(source) / name).stat()
            found.append((state.st_mtime_ns, state.st_size))
        except OSError:
            found.append(None)
    return found


class Ready:
    """One that loads or waits. `command`, `cwd` and `env` are compared when it is taken."""

    def __init__(self, command, cwd, env):
        from . import processes
        self.what, self.lock = (list(command), str(cwd), dict(env), _written(cwd)), threading.Lock()       # before it reads the first module
        self.process = processes.popen(command, cwd=cwd, env=dict(env, **{ENV: '1'}), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, start_new_session=True, supervise=True)

    def take(self, command, cwd, env, *, more, log):
        """The process, which is the page service from now on; None when it is not the one this start needs, and it is gone then."""
        with self.lock:
            process, self.process = self.process, None
        if process is None:
            return None
        if (list(command), str(cwd), dict(env), _written(cwd)) == self.what and process.poll() is None:
            try:
                process.stdin.write(json.dumps(dict(env=more, log=str(log))).encode('utf-8') + b'\n')
                process.stdin.close()
                return process
            except (OSError, ValueError):       # it ended just now
                pass
        _end(process)
        return None

    def end(self):
        with self.lock:
            process, self.process = self.process, None
        if process is not None:
            _end(process)


def _end(process):
    """Its input ends and so does it; one that still loads is not waited for."""
    from . import processes
    try:
        process.stdin.close()
    except (OSError, ValueError):
        pass
    processes.stop(process, grace=0, at_work=False)          # it has nothing to put away
