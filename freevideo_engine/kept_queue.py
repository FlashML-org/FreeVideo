"""The videos of the page's own queue (engine_prompt), kept over a restart the person asked the launcher for.

Every other task is a stored row and comes back by itself (agent/restart.py). A video the Create page sends waits in the
memory of the page service only, and would go with it. So the queue is written to a small file beside the task store
whenever it changes, and read again at the next start when the launcher left its mark there: "Restart" was pressed. Written
all along and not as the restart is asked for, it is there also when FreeVideo no longer answers. The mark stays until the
queue is back, so a start that fails loses nothing: the next one that succeeds goes on, for a week. Nobody waits any more
for what was sent weeks ago, and it would keep the graphics card busy unasked. After Stop or Exit the file is gone. Where it
is there without a mark of that week, FreeVideo ended by itself (a crash, a power cut): those videos do not begin, the page
lists them and the person says which go on (later.after_a_crash).

    ask(root), withdraw(root)          the launcher: the videos are to be there again, or not after all
    give_up(root)                      the launcher: Stop or Exit was pressed before a restart had come to its end
    forget(root)                       the launcher, once it has ended the service: without a mark nothing is left lying
    started(app)                       the page service, before it answers anyone: put them back, and keep the file from now on
"""
import asyncio
import json
import logging
import threading
import time
from pathlib import Path

from .long_paths import io_path

FILE, MARK = 'queue-kept.json', 'queue-restart.json'      # queue.json there is whether the queue is paused (tasks/feed.py)
LOOPS = 'loops'             # what is made again and again until the person stops it (loops.py)
LINE = 'line'               # the folder of the pictures that wait (image_gen/kept_line.py)
VERSION = 1
MARK_SECONDS = 7 * 24 * 3600
LEAVING_SECONDS = 120       # the service is ended within some 20 s of the mark; one still here after this is not being restarted
_LOG = logging.getLogger(__name__)


def folder(output):
    """Where both files are, by the output folder: beside the task store, not in it."""
    return io_path(Path(output)) / 'FreeVideo' / '.agent'


def ask(root):
    """Leave the mark for the installation whose files are in `root`. Raises the system's own error when it cannot be
    written (a full disk): without it the videos would be lost, so nothing is to be stopped then."""
    from .monitoring import save
    save(folder(Path(root) / 'output') / MARK, dict(v=VERSION, at=time.time()))


def withdraw(root):
    """A plain stop: a mark left by a restart that did not come to its end is not for the start after this."""
    try:
        (folder(Path(root) / 'output') / MARK).unlink(missing_ok=True)
    except (OSError, TypeError):
        _LOG.warning('[FreeVideo] The mark of a restart could not be removed', exc_info=True)


def forget(root):
    """What was asked for in those videos does not stay on the disk when nobody goes on with them."""
    where = folder(Path(root) / 'output')
    from .shared_file import remove
    try:
        # And what could not be put in its place.
        paths = [] if asked(where) else [where / FILE, *where.glob(FILE + '.*.tmp'), *(where / LINE).glob('*')]
    except (OSError, TypeError):
        paths = []
        _LOG.warning('[FreeVideo] The queue of the page could not be looked for', exc_info=True)
    for path in paths:
        try:
            remove(path)
        except OSError:                 # the others go all the same
            _LOG.warning('[FreeVideo] The queue of the page could not be removed', exc_info=True)


def forget_loops(root):
    """The person pressed Stop: the loops that went on end as well. Those of an earlier start stay listed until the person says something of
    them, and after Exit all do: the next start lists them."""
    from .shared_file import patiently, remove
    try:
        paths = list((folder(Path(root) / 'output') / LOOPS).glob('*'))
    except (OSError, TypeError):
        paths = []
        _LOG.warning('[FreeVideo] The loops could not be looked for', exc_info=True)
    for path in paths:
        try:
            if path.suffix == '.tmp' or json.loads(patiently(lambda path=path: path.read_text(encoding='utf-8')))['row']['state'] in ('on', 'last'):
                remove(path)
        except (KeyError, TypeError, ValueError):
            pass                                # shown as it is
        except OSError:
            _LOG.warning('[FreeVideo] A loop could not be removed', exc_info=True)


def give_up(root):
    """The person ended a restart on its way: its videos do not begin by themselves at some later start. Nothing without a mark; returns
    whether there was one."""
    try:
        waiting = asked(folder(Path(root) / 'output'))
    except (OSError, TypeError):
        return False
    if waiting:
        withdraw(root)
        forget(root)
    return bool(waiting)


def asked(where):
    """Whether a restart was asked for, in the last week. A mark whose time cannot be read counts."""
    try:
        at = json.loads((where / MARK).read_text(encoding='utf-8'))['at']
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        return (where / MARK).is_file()
    return not isinstance(at, (int, float)) or time.time() - at < MARK_SECONDS


class Keeper:
    """Writes the queue of one page service. `rows()`: PromptQueue.kept."""

    def __init__(self, where, rows):
        self.where, self.rows, self.lock, self.empty = where, rows, threading.Lock(), False
        self.old_mark = False           # the mark of the restart that is over could not be removed

    def save(self):
        """Never raises: a queue that cannot be kept is made all the same."""
        from . import private_store
        from .monitoring import save
        from .private_refs import uses
        try:
            with self.lock:                 # what is written last is what is so last
                rows = self.rows()
                if not rows:
                    if not self.empty:
                        (self.where / FILE).unlink(missing_ok=True)
                        self.empty = True
                    return
                self.empty = False
                with private_store.LOCK:
                    save(self.where / FILE, dict(v=VERSION, rows=rows), plain_paths=False, durable=True)
                    private_store.claim(uses(json.dumps(rows)))
        except Exception:  # noqa: BLE001
            _LOG.warning('[FreeVideo] The queue could not be written down', exc_info=True)

    def leaving(self):
        """Whether this service is being ended for a restart: what fails now fails because of that. Not for good: a
        launcher that broke off after its mark leaves a service that goes on."""
        try:
            return not self.old_mark and abs(time.time() - (self.where / MARK).stat().st_mtime) < LEAVING_SECONDS
        except OSError:
            return False


def read(where):
    """What was kept, in turn order (PromptQueue.kept): empty when there is nothing, or nothing that can be read."""
    try:
        value = json.loads((where / FILE).read_text(encoding='utf-8'))
        return [row for row in value['rows'] if isinstance(row, dict) and (isinstance(row.get('ahead'), dict)
                or isinstance(row.get('prompt_id'), str) and row['prompt_id'] and isinstance(row.get('prompt'), dict)
                and isinstance(row.get('extra'), dict))]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        _LOG.warning('[FreeVideo] The kept queue could not be read', exc_info=True)
        return []


def _made(output, rows):
    """The ids of the kept videos that were finished in the moment of the restart, and are saved."""
    from . import interrupted_runs, jobs_journal
    interrupted_runs.once(output, time.time())          # lists what was cut off; one that was made and checked as done
    return {row['id'] for row in jobs_journal.read(root=output) if row.get('status') == 'done'} & {row['prompt_id'] for row in rows}


def begin(server, queue, output):
    """Put the kept videos back in line, in their order, what was at work first; then keep this service's own queue."""
    output = Path(output)
    where, jobs = folder(output), getattr(server, '_freevideo_agent', None)
    if jobs is not None and not jobs.owned:
        return                              # another FreeVideo runs this computer's tasks: the queue is that one's
    try:
        _put_back(queue, jobs, output, where)
    finally:
        if jobs is not None:
            jobs.settling = 0.              # the task store starts videos again
    queue.keeper = Keeper(where, queue.kept)
    queue.keeper.save()
    try:                                    # last: until here a start that ends has lost nothing
        (where / MARK).unlink(missing_ok=True)
    except OSError:
        _LOG.warning('[FreeVideo] The mark of a restart could not be removed', exc_info=True)
        queue.keeper.old_mark = True


def _put_back(queue, jobs, output, where):
    from . import jobs_journal
    if not asked(where):
        return
    line = read(where)
    rows = [row for row in line if 'prompt_id' in row]
    gone = _made(output, rows)
    if jobs is not None:
        gone |= jobs.stopped_by_person({row['prompt_id'] for row in rows})
    names = [row['prompt_id'] for row in rows if row['prompt_id'] not in gone]
    jobs_journal.withdraw(names, root=output)           # listed as cut off just now, and not so
    if jobs is not None:
        jobs.forget_adopted(names)
    others = []                                         # the task store's own videos so far in the line
    for row in line:
        if 'ahead' in row:
            other = jobs.cut_off(row['ahead']) if jobs is not None else None
            if other is not None and other not in others:
                others.append(other)
        elif row['prompt_id'] not in gone:
            queue.put_back(row, others, jobs.unfinished if jobs is not None else None)
    if jobs is not None:
        jobs.take_up_stopped([identity for identity, _ in others])      # they take their places among these (PromptQueue._placed)


async def started(app):
    """The page service's own, before it answers: a page that comes back finds its videos where they were."""
    from . import engine_prompt, host
    if not engine_prompt.QUEUE:
        return
    try:
        await asyncio.to_thread(begin, host.server(), engine_prompt.QUEUE[0], host.folders().get_output_directory())
    except Exception:  # noqa: BLE001 - FreeVideo opens without them
        _LOG.warning('[FreeVideo] The queue could not be put back', exc_info=True)
