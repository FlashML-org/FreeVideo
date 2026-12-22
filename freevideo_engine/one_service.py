"""One FreeVideo page service per installation: what the launcher looks at before it starts one.

Two on the same folders would share one task store, which only the first may run (chain_lock): the second page answers
every task with "elsewhere". So the launcher first asks who holds that store, one launcher at a time (alone). This
installation's own FreeVideo is opened when it is this version, closed when it is another that says it has nothing to do
(other_service.close, the only code that ends one), and otherwise left alone and the person is told. A process that is
not known to be this installation's service is not touched, and the page opens as ever.
"""
from contextlib import contextmanager
import json
from pathlib import Path
import time

from . import chain_lock
from .long_paths import io_path

# A task that is not finished (agent.jobs.ACTIVE, which the launcher does not import).
ACTIVE = ('waiting', 'queued', 'running', 'cancelling')
ANSWER_SECONDS = 15    # for one that was running already
START_SECONDS = 120    # for one that was started a moment ago: it takes the store before it answers
CPU_SECONDS = 2
FILE_BYTES = 2**18     # read and written in that time: a download, an export. One that hangs writes a line of its log at most


def tasks_folder(root):
    return io_path(root) / 'output' / 'FreeVideo' / '.agent' / 'jobs'


def owner(root):
    """What the lock on this installation's tasks says of the process that holds it now ({pid, started}; {} when it cannot
    be read), or None when nothing does."""
    path = chain_lock.lock_path(tasks_folder(root))
    try:
        with open(path, 'r+', encoding='utf-8') as stream:
            try:
                chain_lock._take(stream)
                return None   # free, and given back as the file closes
            except OSError:
                pass
        value = json.loads(path.read_text(encoding='utf-8') or '{}')
        return value if isinstance(value, dict) else {}
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {}


def find(root, engine):
    """(what the lock says, its process, its address) of this installation's page service that runs its tasks, or None."""
    from .other_service import find as known
    held = owner(root)
    found = known(held, base=root, home=engine) if held else None
    return (held, *found) if found else None


@contextmanager
def alone(engine, *, wait, stopped):
    """One launcher at a time looks for the service, closes and starts it: two opened together would close each other's or
    start two. The second waits here (until it is told to stop) and then finds the first one's."""
    from .locking import runtime_lock
    path, taken = Path(engine) / 'launcher' / 'start.lock', None
    while taken is None:
        stopped()
        try:
            taken = runtime_lock(path, inherit=False, wait_seconds=.5)
            taken.__enter__()
        except BlockingIOError:
            taken = None
            wait(.1)
        except OSError:
            break   # a folder that takes no lock: the start says what is wrong with it
    try:
        yield
    finally:
        if taken is not None:
            taken.__exit__(None, None, None)


def answer(process, url, *, wait, stopped=lambda: None, clock=time.monotonic, now=time.time):
    """What it answers, given time to: one just started takes a while, a busy computer delays any."""
    from .comfy_launcher_runtime import server_info
    begun, age = clock(), max(0, now() - process.create_time())
    while True:
        stopped()
        info = server_info(url)
        # Nothing listens yet (refused): it may still be starting. One that listens and says nothing is not.
        limit = max(ANSWER_SECONDS, START_SECONDS - age) if info.get('reason') == 'refused' else ANSWER_SECONDS
        if info['status'] == 'freevideo' or clock() - begun >= limit or not running(process):
            return info
        wait(.5)


def running(process):
    from .other_service import _running
    return _running(process)


def unfinished(root):
    """Whether the stored tasks hold one that is not finished; True as well when they cannot all be read."""
    folder, rows = tasks_folder(root), {}

    def keep(row):
        previous = rows.get(row['id'])
        if previous is None or row.get('_receipt_revision', 0) >= previous.get('_receipt_revision', 0):
            rows[row['id']] = row
    try:
        # As Jobs.load reads them: a batch's first rows, then each task's own record, then writes not yet in place.
        for pattern in ('b*.json', 'j*.json', 'j*.pending'):
            for path in sorted(folder.glob(pattern)):
                try:
                    value = json.loads(path.read_text(encoding='utf-8'))
                    for row in value['jobs'] if pattern == 'b*.json' else [value]:
                        keep(row)
                except FileNotFoundError:
                    continue
                except ValueError:
                    if pattern != 'j*.pending':   # a write that was cut short is no record
                        return True
        return any(row.get('status') in ACTIVE for row in rows.values())
    except (OSError, KeyError, TypeError, AttributeError):
        return True


def making(root, process):
    """Whether a video or picture of this process is being made, by the record in its run folder (interrupted_runs): one made
    from the page is in no stored task, and a computer short of memory hardly uses its processor for it. Any record that says
    so and was written since the process started counts, and any that names it or a process it started; True as well when one
    cannot be read. A record left by a restart is older and names neither."""
    import psutil
    from .interrupted_runs import READ_BYTES, RECORD, UNFINISHED
    folder = tasks_folder(root).parents[1]
    try:
        begun, own = process.create_time(), {process.pid, *(child.pid for child in process.children(recursive=True))}
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True
    try:
        for path in folder.glob('*/*/' + RECORD):   # <day>/<video>, and .image-runs/<picture>
            try:
                written = path.stat().st_mtime
                if written < begun - 24 * 3600:
                    continue   # a day's room for a clock that was set in between
                try:
                    with open(path, 'rb') as stream:
                        state = json.loads(stream.read(READ_BYTES))
                    going, pid = state.get('status') in UNFINISHED, state.get('pid')
                except (ValueError, AttributeError):
                    going, pid = True, None
                if going and (written >= begun - 1 or pid in own):
                    return True
            except FileNotFoundError:
                continue   # a picture that ended takes its folder away
    except OSError:
        return True
    return False


def computing(process, seconds=CPU_SECONDS):
    """Whether it or a process it started uses the processor, or reads and writes files, whatever for: what no record tells of."""
    import psutil

    def used():
        total, moved = 0, 0
        for member in [process, *process.children(recursive=True)]:
            try:
                times = member.cpu_times()
                total += times.user + times.system
                files = member.io_counters() if hasattr(member, 'io_counters') else None   # not on a Mac
                if files:
                    moved += getattr(files, 'read_chars', files.read_bytes) + getattr(files, 'write_chars', files.write_bytes)
            except psutil.NoSuchProcess:
                pass
        return total, moved
    try:
        before = used()
        time.sleep(seconds)
        now = used()
        return now[0] - before[0] > .3 * seconds or now[1] - before[1] > FILE_BYTES
    except psutil.NoSuchProcess:
        return False
    except psutil.Error:
        return True


def close(held, root, engine):
    """Close it (other_service.close): None when it is gone, else why it was left."""
    from . import engine_install, other_service

    def work(process):
        return unfinished(root) or making(root, process) or engine_install.read(engine)['state'] == 'installing' or computing(process)
    return other_service.close(held, root, released=lambda: owner(root) is None, home=engine, unfinished=work)
