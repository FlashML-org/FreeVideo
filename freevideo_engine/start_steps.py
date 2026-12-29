"""How far the page service got before it answered, for the report of a start that never did.

Until it listens the service writes nothing, so a start that ran out left an empty log: whether Python ran at all, was still
loading or stood still somewhere could not be told. Now the first thing the new process does is to run this file, before
anything of FreeVideo is loaded. It notes the steps in the folder of the start (steps.txt), and once a minute where the
main thread stands. A thread of its own looks, while Python lets no other run: faulthandler's watcher looks at threads as
they run, and that ended a service that was only slow to load (Python 3.12). Where code of the system keeps Python for
itself no look comes, and the report says that. All of it ends when the service listens.

The launcher reads it (stopped_at) and adds what the system says of the process and the address. File names and lines of
code only: no folder, no words of the user's. Standard library only, and nothing here may stop a start.
"""
import os       # nothing slower up here: what the new process loads first is not noted yet
import sys
import time

ENV = 'FREEVIDEO_SERVICE_NOTE'      # service_note.ENV: the folder of this start
FILE = 'steps.txt'
EVERY_SECONDS = 60
LATE_SECONDS = 30           # a look this much overdue did not come
KEPT = '_freevideo_start_steps'     # in sys: this file runs once by itself, before it can be imported
LISTENS = 'listens'
GROUP = 'group_'            # one step for each group of routes (route_groups), noted by the main thread itself
FRAMES = 6
IDLE_SECONDS = 90          # a start that has not moved at all for this long is made once more (Still); None: never
IDLE_CPU_SECONDS = .1      # noting where the threads stand takes a little of both by itself
IDLE_FAULTS = 256          # pages, about 1 MB


def _place(folder):
    path = os.path.join(folder, FILE)
    if os.name == 'nt' and os.path.isabs(path) and not path.startswith('\\\\'):
        path = '\\\\?\\' + os.path.normpath(path)
    return path


# The page service --------------------------------------------------------------------------------------------------
def begin():
    folder = os.environ.get(ENV)
    if not folder or not os.path.isabs(folder) or getattr(sys, KEPT, None):
        return
    try:
        import _thread
        import threading
        stream = open(_place(folder), 'w', encoding='utf-8', errors='replace', buffering=1, newline='\n')
        over = threading.Event()
        since = time.monotonic()
        setattr(sys, KEPT, (stream, since, over))
        stream.write('began %d\n' % time.time())
        step('python')
        # Not threading.Thread: its start() waits for the new thread, for ever where another program lets none run.
        _thread.start_new_thread(_look, (stream, threading.get_ident(), over, since))
    except Exception:   # noqa: BLE001 - only the report of a failed start knows less
        pass


def _look(stream, thread, over, since):
    """Note where `thread` stands, until it is over. It imports nothing: the thread it looks at may hold that lock."""
    try:
        stream.write('threads\n')
        while not over.wait(EVERY_SECONDS):
            frame, rows = sys._current_frames().get(thread), []
            while frame is not None:
                rows.append('  File "%s", line %s in %s\n' % (frame.f_code.co_filename, frame.f_lineno or 0, frame.f_code.co_name))
                frame = frame.f_back
            stream.write('look %.1f\nTimeout (%s s)!\nThread 0x%x (most recent call first):\n%s' % (
                time.monotonic() - since, EVERY_SECONDS, thread, ''.join(rows)))
            stream.flush()
    except Exception:   # noqa: BLE001 - the service opened and closed the file meanwhile, or the disk is full
        pass


def step(name):
    """The service got this far; LISTENS is the last one."""
    kept = getattr(sys, KEPT, None)
    if not kept:
        return
    stream, since, over = kept
    try:
        stream.write('step %.1f %s\n' % (time.monotonic() - since, name))
        if name == LISTENS:
            over.set()
            setattr(sys, KEPT, None)
            stream.close()
    except Exception:   # noqa: BLE001
        pass


# The launcher ------------------------------------------------------------------------------------------------------
def written_by(source):
    """Whether the FreeVideo at `source` is a version that notes its steps: the launcher can be newer than it."""
    return os.path.isfile(os.path.join(str(source), 'freevideo_engine', 'start_steps.py'))


def first(code):
    """`code` of a `python -c` whose first argument is FreeVideo's folder, with this file run before anything of FreeVideo.
    Only what keeps the current folder off the search path stays ahead of it."""
    from .installed_entry import INSTALLED_ONLY
    return (INSTALLED_ONLY + "import os,runpy;runpy.run_path(os.path.join(sys.argv[1],'freevideo_engine','start_steps.py'),"
            "run_name='begin');" + code.removeprefix(INSTALLED_ONLY))


def _frames(dump):
    """The places of the main thread, which loads and opens the service, innermost first: 'file.py:12 name'."""
    import re
    threads = re.split(r'(?m)^(?=(?:Current thread|Thread) 0x)', dump)
    main = next((part for part in reversed(threads) if 'File "' in part), '')
    found = re.findall(r'(?m)^  File "([^"\n]*)", line (\d+) in ([^\n]*)', main)
    return ['%s:%s %s' % (re.split(r'[\\/]', name)[-1] or '?', line, what[:60]) for name, line, what in found
            if not name.startswith('<frozen')][:FRAMES]


def read(folder):
    """{'steps': [[seconds, name], …], 'places': [...], 'same': how many of the last looks found the very same places,
    'missed': for how many seconds no look came that should have, 'threads': whether a second thread ran at all},
    or None when the new process noted nothing."""
    import re
    try:
        with open(_place(str(folder)), 'rb') as stream:
            text = stream.read(1 << 20).decode('utf-8', 'replace').replace('\r\n', '\n')
    except OSError:
        return None
    steps = [[float(at), name] for at, name in re.findall(r'(?m)^step (\d+\.\d) (\w+)$', text)]
    looks = [places for places in map(_frames, re.split(r'(?m)^Timeout \([^\n]*\)!$', text)[1:]) if places]
    same = 0
    for places in reversed(looks):
        if places != looks[-1]:
            break
        same += 1
    began, last = re.search(r'(?m)^began (\d+)$', text), re.findall(r'(?m)^look (\d+\.\d)$', text)
    missed = time.time() - int(began[1]) - float(last[-1] if last else 0) if began and not any(name == LISTENS for _, name in steps) else 0
    return dict(steps=steps, places=looks[-1] if looks else [], same=same, missed=round(missed) if missed > EVERY_SECONDS + LATE_SECONDS else 0,
                threads=bool(re.search(r'(?m)^threads$', text)))


def address(host, port, timeout=4.):
    """Whether anything listens there. A closed port of this computer takes Windows about 2 s to refuse, longer than the
    launcher's checks wait, so both look the same to them."""
    import socket
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return 'a program listens and gives no answer'
    except ConnectionRefusedError:
        return 'nothing listens'
    except OSError as error:
        return 'no connection (%s)' % (getattr(error, 'winerror', None) or error.errno or type(error).__name__)


def used(process):
    """(seconds of processor time, processes) of the started service with all it started, or None. On Windows the new
    process may only start another Python, so its own time says nothing: the job that holds them all is asked."""
    try:
        job = getattr(process, 'job', None)
        if os.name == 'nt' and job is not None:
            return job.used()
        if sys.platform.startswith('linux'):
            ticks, waiting, seen = 0, [process.pid], set()     # the started process only watches the service, its child
            while waiting:
                pid = waiting.pop()
                if pid in seen:
                    continue
                try:
                    with open('/proc/%d/stat' % pid, encoding='ascii', errors='replace') as stream:
                        stat = stream.read()
                    with open('/proc/%d/task/%d/children' % (pid, pid), encoding='ascii') as stream:
                        waiting += map(int, stream.read().split())
                except OSError:
                    if not seen:
                        return None
                    continue    # it ended in between
                seen.add(pid)
                ticks += sum(map(int, stat[stat.rindex(')') + 2:].split()[11:15]))
            return ticks / os.sysconf('SC_CLK_TCK'), len(seen)
    except (OSError, ValueError, IndexError, TypeError):
        pass
    return None


class Still:
    """Whether a started service that is not loaded yet has stopped moving altogether: for IDLE_SECONDS on end it read
    nothing, fetched next to nothing of a library, started nothing and used next to no processor time, so it is held or
    blocked. One that loads slowly, from a slow or busy drive, goes on doing so and is left alone, however long it takes.
    Known on Windows only (the job counts it)."""
    def __init__(self, folder, process):
        self.folder, self.process, self.since, self.seen = folder, process, None, None

    def _progress(self):
        job = getattr(self.process, 'job', None)
        try:
            return job.progress() if os.name == 'nt' and job is not None else None
        except OSError:
            return None

    def too_long(self, now):
        if IDLE_SECONDS is None:
            return False
        seen = self._progress()
        if (seen is None or self.seen is None or seen[2] != self.seen[2] or seen[0] - self.seen[0] >= IDLE_CPU_SECONDS
                or seen[1] - self.seen[1] >= IDLE_FAULTS):
            self.since, self.seen = now, seen
            return False
        if now - self.since < IDLE_SECONDS:
            return False
        # Loaded: whatever it waits for then, it is past what a second try could help.
        return not any(name != 'python' for _, name in (read(self.folder) or {}).get('steps', ()))


class Working:
    """Whether a started service still does something: over the last WORK_SECONDS it, with all it started, used processor
    time or started a process. False where the system does not say (used() is None), so the usual limit stands there."""
    WORK_SECONDS, WORK_CPU_SECONDS = 60, 1.

    def __init__(self, process):
        self.process, self.moved, self.seen = process, None, None

    def look(self, now):
        seen = used(self.process)
        if seen is None:
            return False
        if self.seen is None or seen[1] != self.seen[1] or seen[0] - self.seen[0] >= self.WORK_CPU_SECONDS:
            self.moved, self.seen = now, seen
        return now - self.moved < self.WORK_SECONDS


def held(process):
    """What is known of the threads of a service that never answered, on Windows: a line or two, or None."""
    job = getattr(process, 'job', None)
    if os.name != 'nt' or job is None:
        return None
    try:
        from .win32 import held_threads
        found = [held_threads(pid) for pid in job.pids()]
    except OSError:
        return None
    if not found:
        return None
    line = 'Threads: %s (held / all, for each process)' % ', '.join('%d / %d' % (stuck, all) for all, stuck in found)
    if any(all and stuck == all for all, stuck in found):
        line += '\nThe whole process is suspended: another program on this computer stopped it from running'
    return line


def stopped_at(folder, process, host, port, *, noted=True, note=''):
    """What is known of a started service that never answered: a list of lines for the report, in plain words.
    noted: whether its version notes its steps; note: processes.start_note."""
    lines, seen = [], read(folder) if noted else None
    if seen and seen['steps']:
        # Of the groups only the one it stands in: the main thread notes them without a word from any other thread.
        steps = [row for n, row in enumerate(seen['steps']) if not row[1].startswith(GROUP) or n == len(seen['steps']) - 1]
        lines.append('Start: ' + ', '.join('%s %.1f s' % (name, at) for at, name in steps))
        if seen['places']:
            lines.append('Waits in: ' + ' < '.join(seen['places']) + (' (the same for %d min)' % seen['same'] if seen['same'] > 1 else ''))
        if seen['missed']:
            lines.append('No look for %d s: the process is held, or something in it lets no other thread run' % seen['missed'])
        if not seen['threads']:
            lines.append('Threads: no second thread of the new process ran')
    elif noted:
        lines.append('Start: the new process did not get as far as running Python')
    spent = used(process)
    if spent is not None:
        lines.append('Process: running, %.1f s of processor time, %d in all' % spent)
    threads = held(process)
    if threads:
        lines.append(threads)
    lines.append('Address: ' + address(host, port))
    if note:
        lines.append(note)
    return lines


if __name__ == 'begin':
    begin()
