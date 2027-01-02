"""How fast FreeVideo may download, and over how many connections it fetches one file: the two numbers a person may set.

Both lie in download-settings.json beside the chosen source, and a download under way looks there again and again. Without them
nothing here does anything, and every download runs as it would without this file.

The speed is for everything FreeVideo downloads at once, in whichever process. curl knows a limit for each transfer only, with
several in one command too, and cannot be given another once it runs. So while a limit is set, each download under way keeps
a small file in `download-shares`: how many connections it has. The speed is divided evenly among all of these, and each
download gives every connection its part. A download whose part has changed starts curl again from the bytes that are there.
Python's own downloads count what they read instead, and follow without starting anew.
"""
import json
import math
import os
from pathlib import Path
import threading
import time
import uuid
from collections import deque
from types import SimpleNamespace

from . import download_settings
from .long_paths import io_path

FOLDER = 'download-shares'
LOOK_SECONDS = .5
ALIVE_SECONDS = 1           # so often a download says that it is still there
GONE_SECONDS = 10           # one that has said nothing for so long was killed
# Files often follow one another within a moment. The part of one that ended is given to the others only after this, so that a row of
# small files does not make a large one start again with each of them.
SETTLE_SECONDS = 5
WORTH_MORE = 1.1            # for less than this, a larger part is no reason to start again; a smaller part always is
MOST_CONNECTIONS = 300      # an older curl takes no more at once, and says nothing when it is asked for more
BLOCK_BYTES = 2**17         # what may wait in buffers before it is in the file: nothing seems to arrive for as long as that takes
CHECKED_AGAIN_SECONDS = 10
UNUSED_SECONDS = 3          # with fewer parts left than connections, a part of the speed lies idle: so long is worth splitting them anew
NO_LIMIT = 2**62            # more than any line gives, and the largest round number curl can read


def settings_path(network):
    """`limits_path`: for a download that follows these numbers only, not the other choices in the same file. One whose plan names neither
    follows those of this installation: the limit is for all that FreeVideo downloads."""
    chosen = (network or {}).get('limits_path') or (network or {}).get('download_settings_path')
    if chosen:
        return chosen
    from .paths import data_root
    try:
        return str(data_root() / 'download-settings.json')
    except (OSError, ValueError, RuntimeError):
        return None


def asked(network):
    """What the person has set: the bytes a second of all downloads together, and the connections of one file; None: not set."""
    path = settings_path(network)
    value = download_settings.read(path) if path else {}
    speed = value.get('speed_limit')
    return SimpleNamespace(rate=None if speed is None else min(min(speed, NO_LIMIT) * 1e6, NO_LIMIT), connections=value.get('connections'))


def entries(path):
    """[(file, what it says)] of the downloads under way that follow the numbers in this settings file."""
    found = []
    try:
        for file in io_path(Path(path).parent / FOLDER).glob('*.json'):
            try:
                if abs(time.time() - file.stat().st_mtime) < GONE_SECONDS:       # also one of a clock that was ahead
                    found.append((file, json.loads(file.read_text(encoding='utf-8'))))
            except (OSError, ValueError):
                pass            # it ended just now, or is being written: the next look has it
    except OSError:
        pass
    return [(file, row) for file, row in found if isinstance(row, dict) and isinstance(row.get('connections'), int) and row['connections'] > 0]


def file_part(network, name):
    """The bytes a second this file may have now; None without a limit. For who watches a download that another process makes."""
    rate = asked(network).rate
    if rate is None:
        return None
    rows = [row for _, row in entries(settings_path(network))]
    mine, every = sum(row['connections'] for row in rows if row.get('file') == name), sum(row['connections'] for row in rows)
    return rate * mine / every if mine else rate


class Share:
    """What one download may use."""
    def __init__(self, network, file):
        self.network, self.file, self.path = network, file, settings_path(network)
        self.said, self.entry, self.told, self.looked, self.others = None, None, 0., None, deque()
        self.lock = threading.RLock()

    def asked(self):
        """download_limits.asked, looked up twice a second at most."""
        with self.lock:
            now = time.monotonic()
            if self.looked is None or now - self.looked[0] >= LOOK_SECONDS:
                self.looked = now, asked(self.network)
            return self.looked[1]

    def names(self):
        """Which of the two are set, by their names in the settings."""
        value = self.asked()
        return [name for name, given in (('speed_limit', value.rate), ('connections', value.connections)) if given is not None]

    def noted(self):
        """For the list of downloads in a report: the limit this one runs under, or nothing."""
        rate = self.asked().rate
        return {} if rate is None else dict(speed_limit=rate / 1e6)

    def without_effect(self, network, *names, **details):
        """Note, for the same list, which of the numbers that are set this download does not follow."""
        names = [name for name in self.names() if name in names]
        if names:
            from .network import event
            event(network, file=self.file, action='limits-without-effect', values=names, **details)

    def tell(self, connections):
        """Say for the others that this download is under way, and over how many connections; nothing where no limit is set."""
        with self.lock:
            if self.asked().rate is None:
                self.leave()
                return
            row = dict(file=self.file, connections=connections)
            now = time.monotonic()
            if row == self.said and now - self.told < ALIVE_SECONDS:
                return
            try:
                if self.entry is None:
                    folder = io_path(Path(self.path).parent / FOLDER)
                    folder.mkdir(parents=True, exist_ok=True)
                    self._clear(folder)
                    self.entry = folder / (uuid.uuid4().hex + '.json')
                if row == self.said and self.entry.exists():
                    os.utime(self.entry)
                else:
                    self.entry.write_text(json.dumps(row), encoding='utf-8')
                self.said, self.told = row, now
            except OSError:
                pass            # a folder that takes no file: each process then keeps to the limit by itself

    @staticmethod
    def _clear(folder):
        """Those of downloads that were killed go."""
        for file in folder.glob('*.json'):
            try:
                if abs(time.time() - file.stat().st_mtime) > 6 * GONE_SECONDS:
                    file.unlink(missing_ok=True)
            except OSError:
                pass

    def each(self, connections):
        """The bytes a second of each of this download's connections, after tell(); None without a limit."""
        with self.lock:
            value = self.asked()
            if value.rate is None:
                self.others.clear()
                return None
            now = time.monotonic()
            if not self.others or now - self.others[-1][0] >= LOOK_SECONDS:
                self.others.append((now, sum(row['connections'] for file, row in entries(self.path) if file != self.entry)))
            while self.others[0][0] < now - SETTLE_SECONDS:
                self.others.popleft()
            return max(1, int(value.rate / (connections + max(count for _, count in self.others))))

    def leave(self):
        with self.lock:
            entry, self.entry, self.said = self.entry, None, None
            if entry is not None:
                try:
                    entry.unlink(missing_ok=True)
                except OSError:
                    pass        # it counts for nobody once it is old


def another(before, now):
    """Whether a part that has changed from `before` to `now` is worth starting again for."""
    if before is None or now is None:
        return before is not now
    return now < before or now > before * WORTH_MORE


class Pace:
    """For what Python reads itself: waits after each block until the limit allows the next. All connections of the download share one."""
    def __init__(self, share, connections=lambda: 1):
        self.share, self.connections = share, connections
        self.owed, self.at, self.turn = 0., None, threading.Lock()

    def rate(self):
        count = max(1, self.connections())
        self.share.tell(count)
        each = self.share.each(count)
        return None if each is None else each * count

    def take(self, count, check=None):
        """These bytes were read: wait for as long as they may take."""
        with self.turn:
            self.owed += count
            while True:
                rate, now = self.rate(), time.monotonic()
                if rate is None:
                    self.owed = 0.
                else:       # a tenth of a second too long in one wait is made good in the next
                    self.owed = max(-rate / 10, self.owed - (now - (now if self.at is None else self.at)) * rate)
                self.at = now
                if self.owed <= 0:
                    return
                if check:
                    check()
                time.sleep(min(.1, self.owed / rate))

    def pieces(self, block):
        """The block in pieces of about a quarter of a second each, each given when its time has come; in one without a limit."""
        at = 0
        while at < len(block):
            rate = self.rate()
            count = len(block) - at if rate is None else min(len(block) - at, max(1024, int(rate / 4)))
            self.take(count)
            yield block[at:at + count]
            at += count
