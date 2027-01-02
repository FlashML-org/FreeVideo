"""The pictures of the picture page that are in the line or under way, one small file each beside the task store.

The line itself is in the memory of the page service. These files are what is left of it when FreeVideo ends by itself or for a
restart; the next start puts them on the list of what waits (later.after_a_crash). Each goes as its picture ends. A picture an
agent, a character card or an edit asked for has no file: what asked for it asks again, or says that it was not made."""
import json
import logging
import threading
import time

from .. import kept_queue
from ..long_paths import io_path

VERSION = 1
_LOG = logging.getLogger(__name__)


def folder(output):
    return kept_queue.folder(output) / kept_queue.LINE


class Line:
    """`owned()`: whether this service makes what is asked for on this output folder; a second one there would write into its line.

    `lock` is for the memory and held for a moment only: the service holds its own around add and end."""

    def __init__(self, output, owned=lambda: True):
        self.folder, self.owned = io_path(folder(output)), owned
        self.lock, self.here = threading.Lock(), {}         # job -> its name, and what is to be written: None once that was begun

    def add(self, job, action, value, device=False):
        """In memory, before its picture can end."""
        from ..later import NAME
        name = value.get('request')
        if value.get('remember') is True and isinstance(name, str) and NAME.fullmatch(name) and self.owned():
            with self.lock:
                self.here[job] = name, dict(id=name, kind='compose' if action == 'compose' else 'image', body=value, at=time.time(),
                                            job=job, **(dict(device=True) if device else {}))

    def write(self, job):
        """Never raises: a picture that cannot be kept is made all the same."""
        from .. import private_store
        from ..monitoring import on_disk, save
        from ..private_refs import uses
        with self.lock:
            name, row = self.here.get(job) or (None, None)
            if row is None:
                return                          # not kept, there already, or its picture has ended
            self.here[job] = name, None
        path = self.folder / (name + '.json')
        try:
            with private_store.LOCK:
                save(path, dict(v=VERSION, row=row), plain_paths=False)
                private_store.claim(uses(json.dumps(row)))
            on_disk(path)
        except FileNotFoundError:
            pass                                # ended meanwhile
        except Exception:  # noqa: BLE001
            _LOG.warning('[FreeVideo] A picture in the line could not be written down', exc_info=True)
            for left in self.folder.glob(path.name + '.*.tmp'):         # it holds what the person wrote
                _unlink(left)
        if not self._in_line(name):
            _unlink(path)                       # it ended before the file was there

    def _in_line(self, name):
        with self.lock:
            return any(other == name for other, _ in self.here.values())

    def end(self, job):
        with self.lock:
            name, _ = self.here.pop(job, (None, None))
        if name is not None and not self._in_line(name):
            path = self.folder / (name + '.json')
            try:
                path.unlink(missing_ok=True)
            except OSError:                     # Windows, while another program reads it: not waited for here
                threading.Thread(target=_unlink, args=(path,), name='freevideo-line', daemon=True).start()


def _unlink(path):
    from ..shared_file import remove
    try:
        remove(path)
    except OSError:
        _LOG.warning('[FreeVideo] A picture that ended could not be taken off the line on the disk', exc_info=True)


def read(output):
    """What an earlier start left, in the order it was asked for."""
    from ..shared_file import patiently
    rows = []
    for path in io_path(folder(output)).glob('*.json'):
        try:
            row = json.loads(patiently(lambda: path.read_text(encoding='utf-8')))['row']
            if row['id'] == path.stem and row['kind'] in ('image', 'compose') and isinstance(row['body'], dict) and type(row['at']) in (int, float) \
                    and isinstance(row['job'], str):
                rows.append(row)
                continue
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass
        _LOG.warning('[FreeVideo] A picture in the line could not be read')
    return sorted(rows, key=lambda row: row['at'])


def forget(output):
    for path in io_path(folder(output)).glob('*'):
        _unlink(path)
