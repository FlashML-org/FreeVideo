"""What is known of the code of a plugin that went wrong while a video was made (step_cache_plugin), beside its file (plugin_code).

Two videos in a row that it failed in, and that version is not used any more; its next version starts anew. And a process that it ended, or
that stood still in it and was ended: the next process, which goes on with the video after its last saved step, does not run it again."""
import json
import os
import threading
import time

IN_A_ROW = 2
STUCK_SECONDS = 60.     # one call of it takes thousandths of a second
STUCK_EXIT = 77
FILE = 'trouble.json'
_lock = threading.Lock()


def _path(name=FILE):
    from .long_paths import io_path
    from .plugin_code import root
    return io_path(root() / name)


def _read():
    try:
        value = json.loads(_path().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return {sha: count for sha, count in value.items() if type(count) is int and count > 0} if isinstance(value, dict) else {}


def given_up(sha256):
    return _read().get(sha256, 0) >= IN_A_ROW


def note(sha256, failed):
    """A video that it was asked in: it failed there, or the video is made and it did well in all of it (plugin_in_pass). Nothing is written where that changes nothing."""
    from .monitoring import save
    with _lock:
        known = _read()
        before = known.get(sha256, 0)
        now = min(before + 1, IN_A_ROW) if failed else 0
        if now == before:
            return
        known.pop(sha256, None)
        if now:
            known[sha256] = now
        try:
            save(_path(), known, plain_paths=False)
        except OSError:
            pass


def say(name, step, text):
    """What a plugin's code said as it failed, for its author: the last one, in plugin-code/said.txt. No report takes it."""
    try:
        _path().parent.mkdir(parents=True, exist_ok=True)
        _path('said.txt').write_text('%s\nstep %d\n%s\n' % (name, step, text[:4000]), encoding='utf-8', errors='replace')
    except OSError:
        pass


class Call:
    """Says on the disk that this process is in a plugin's code while it is: one byte of an open file, which stays when the process ends."""

    def __init__(self, sha256):
        self.file = None
        try:
            import psutil
            _path().parent.mkdir(parents=True, exist_ok=True)
            self.path = _path('call-%d.json' % os.getpid())
            self.file = open(self.path, 'wb', buffering=0)
            self.file.write(b'0' + json.dumps(dict(sha256=sha256, pid=os.getpid(), created=psutil.Process().create_time())).encode())
        except Exception:       # noqa: BLE001 - without it only the end of the whole process in the plugin is not known for one
            self.close()

    def _say(self, sign):
        if self.file is not None:
            try:
                self.file.seek(0)
                self.file.write(sign)
            except OSError:
                pass

    def __enter__(self):
        self._say(b'1')
        self.clock = threading.Timer(STUCK_SECONDS, self._stuck)
        self.clock.daemon = True
        self.clock.start()

    def __exit__(self, *error):
        self.clock.cancel()
        self._say(b'0')

    @staticmethod
    def _stuck():
        os.write(2, b'[FreeVideo] The code of a plugin did not come back; the video goes on without it in another process.\n')
        os._exit(STUCK_EXIT)

    def close(self):
        if self.file is not None:
            try:
                self.file.close()
                os.unlink(self.path)
            except OSError:
                pass
        self.file = None


def ended_in(sha256):
    """Whether a process that is gone was in that file's code; told once, and what such processes left is taken away."""
    from .resident_process import alive
    found = False
    try:
        names = [name for name in os.listdir(_path().parent) if name.startswith('call-') and name.endswith('.json')]
    except OSError:
        return False
    for name in names:
        path = _path(name)
        try:
            said = path.read_bytes()
            row = json.loads(said[1:])
            if alive(row['pid'], row['created']):
                continue
            if said[:1] == b'1' and time.time() - path.stat().st_mtime < 86400:
                if row['sha256'] != sha256:
                    continue            # for the one it belongs to
                found = True
        except (OSError, ValueError, KeyError, TypeError):
            pass
        try:
            path.unlink()
        except OSError:
            pass
    return found
