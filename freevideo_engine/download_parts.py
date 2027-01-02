"""A large file over several connections at once, for network.download_here.

One curl fetches the file in parts of 16 or 32 MiB, four at a time (`--parallel`). The unfinished file itself stays what it is with one
connection: `<name>.partial` holds the beginning of the file without a gap, and grows by each part whose turn has come; the parts
that are ahead lie beside it as `<name>.partial.at<where it starts, in hex>`. So every earlier version, and one connection,
can go on from it at any time. The parts ahead are gone when the download ends or is stopped, so that nobody else has to know of
them; those of a process that was killed are gone on with by the next one. While it lasts nothing takes them away: one connection
goes around them (`Parts` with one connection), and where a part is so slow that AHEAD_BYTES lie beyond it, the gaps before them
come first.

A source that does not give parts, or not several at once (HTTP 429, 403), and a curl that cannot do it, are asked in the
usual way: `Parts.refused`.
"""
import os
import re
import shutil
import threading

from .long_paths import io_path, is_windows, plain
from .shared_file import patiently

FROM_BYTES = 100 * 10**6        # smaller files are over before several connections help
PART_BYTES = 16 * 2**20
# Every part asks the site for the file anew, and a site counts that for each address on the internet (one gives 3000 in five minutes).
# With twice the size for larger files, all that FreeVideo can fetch asks half as often as that. Larger still, and a pause would lose
# more: the parts that are ahead come again.
LARGE_BYTES = 256 * 2**20
AHEAD_BYTES = 512 * 2**20       # no more than this lies ahead: it is what a pause or a stop would lose
ALONE_PARTS = 4                 # so much comes over one connection before several are tried once more
SMALLEST_BYTES = 2**20           # of a part, where a person asks for more connections than the file has parts
CONNECTIONS, SIDE_BY_SIDE = 4, 2        # of one file; of each of several files that are fetched at once
WINDOWS_PATH = 260
_running, _mutex = set(), threading.Lock()       # the unfinished files this process fetches in parts now
NAMES = re.compile(r'\.at([0-9a-f]+)$')
GLOBAL = ('--silent', '--show-error', '--config', '-')
# curl's codes for a request it or the source will not do in this way: an unknown option, an address it cannot take apart, a range that is
# not honoured (more bytes than asked for), a range that is refused.
NOT_THIS_WAY = (2, 3, 26, 33, 63)
TOO_MANY = ('403', '416', '429', '501', '503')
# The address or the proxy's was not found: that is the network, however many connections there were.
NOT_FOUND = (5, 6)
NOT_CONNECTED = (7, 28)
BUSY = ('403', '429', '503')         # of these, what a site says that counts connections: those just ended may count for a moment yet
LET_GO_SECONDS = 2


def pieces(partial):
    """[(where it starts, bytes, path)] of the parts beside this unfinished file."""
    found = []
    try:
        for path in io_path(partial.parent).iterdir():
            at = NAMES.search(path.name)
            if at and path.name[:at.start()] == partial.name:
                try:
                    found.append((int(at[1], 16), path.stat().st_size, path))
                except OSError:
                    pass
    except OSError:
        pass
    return sorted(found)


def forget(partial):
    """Delete the parts beside an unfinished file, with it or because it is fetched in the usual way from here on."""
    for _, _, path in pieces(partial):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass            # open in another program: the next look at this folder takes it


def join(partial, coming=None):
    """Put on the end of the unfinished file every part whose turn has come; the bytes the file then has. `coming`: how long the
    parts will be that curl still writes, which wait until they are. A part goes only after the file with its bytes is on the disk."""
    have = partial.stat().st_size if partial.exists() else 0
    for start, count, path in pieces(partial):
        if start > have or coming and count != coming.get(start, count):
            break
        if start + count > have:
            # Each part was written a moment ago: an antivirus that looks at it, or at the file it goes into, may refuse both for
            # as long. There are a thousand parts in a large model, and one refusal would end the whole download.
            with patiently(lambda: path.open('rb')) as source, patiently(lambda: partial.open('ab')) as output:
                source.seek(have - start)
                shutil.copyfileobj(source, output, 4 * 2**20)
                output.flush()
                os.fsync(output.fileno())
            have = partial.stat().st_size
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass            # curl has it open for a moment more (Windows); its bytes are in the file, so it says nothing any more
    return have


def missing(partial, size, chosen=None):
    """[(first byte, how many)] of what is neither in the unfinished file nor in a part beside it, part by part. `chosen`: so many
    connections are each to have a part of their own."""
    at, rows = partial.stat().st_size if partial.exists() else 0, []
    most = PART_BYTES * (2 if size >= LARGE_BYTES else 1)
    if chosen:
        most = min(most, max(SMALLEST_BYTES, (size - at) // chosen + 1))
    for start, count, _ in [*pieces(partial), (size, 0, None)]:
        while at < start:
            rows.append((at, min(most, start - at)))
            at += rows[-1][1]
        at = max(at, start + count)
    return rows


def folder(partial):
    """Where curl is started, for the parts are named without their folder. Windows starts nothing in a folder written with the
    prefix of long paths."""
    return plain(partial.parent)


def wanted(partial, size, network, chosen=None):
    """How many connections this file is worth: 1 is the usual way. `chosen`: the number the person asked for, for a file that is worth more."""
    if not size or size < FROM_BYTES or not partial.name.isascii():
        return 1
    if is_windows() and len(folder(partial)) + len(partial.name) > WINDOWS_PATH - 20:
        return 1            # Windows starts no program in a folder with a longer name, and curl opens no file there by its name alone
    have = partial.stat().st_size if partial.exists() else 0
    if size - have <= PART_BYTES and not pieces(partial):
        return 1
    if chosen:
        return chosen
    with _mutex:
        others = _running - {str(partial)}
    return SIDE_BY_SIDE if others or network.get('side_by_side') else CONNECTIONS


class Parts:
    """The several connections of one try of one source, or one that fetches part after part around what lies ahead; `few`: only the
    next parts, to see whether one connection does better; `chosen`: missing()."""
    def __init__(self, partial, size, connections, few=False, chosen=None):
        self.partial, self.connections = partial, connections
        self.joined = join(partial)
        self.rows = missing(partial, size, chosen)
        # Many connections that a person asked for are far apart from the first: only what is more than that is a slow part's doing.
        self.far = max(AHEAD_BYTES, 2 * connections * max((count for _, count in self.rows), default=0)) if chosen else AHEAD_BYTES
        beyond = [(start, count) for start, count, _ in pieces(partial) if count]
        self.gaps = connections > 1 and sum(count for _, count in beyond) >= self.far // 2
        if self.gaps:
            last = max(start for start, _ in beyond)
            self.rows = [row for row in self.rows if row[0] < last]
        elif few:
            self.rows = self.rows[:ALONE_PARTS]
        self.due, self.whole_answers = dict(self.rows), False
        self.began = self.held()
        with _mutex:
            _running.add(str(partial))

    def command(self, usual):
        """The command for all parts and what goes with each, made of the usual one: curl forgets its options from one address to
        the next, so they are given with every part."""
        rest = [word for word in usual[1:] if word not in GLOBAL]
        for name in ('--output', '--write-out', '--max-filesize', '--continue-at', '--speed-limit', '--speed-time'):
            if name in rest:
                at = rest.index(name)
                del rest[at:at + 2]
        self.options, index = [], 0
        while index < len(rest):
            value = rest[index + 1] if index + 1 < len(rest) and not rest[index + 1].startswith('--') else None
            self.options.append((rest[index][2:], value))
            index += 1 if value is None else 2
        together = ['--parallel', '--parallel-max', str(self.connections)] if self.connections > 1 else []
        return [usual[0], '--silent', '--show-error', *together, '--fail-early', '--config', '-']

    def plain(self):
        """Whether curl reads all of it as it is meant: on Windows it takes a file with its options for text of another kind."""
        return all(value is None or value.isascii() for _, value in self.options)

    def config(self, source, *, slowest, stall_seconds):
        """`source`: network.curl_config of the address and its headers. `slowest`: bytes a second of all connections together."""
        text = []
        for start, count in self.rows:
            text.append(source)
            for name, value in [*self.options, ('http1.1', None), ('range', '%d-%d' % (start, start + count - 1)), ('output', self._name(start)),
                                ('max-filesize', str(max(count, 2**20))), ('write-out', '%{http_code}\\n'),
                                ('speed-limit', str(max(1, slowest // self.connections))), ('speed-time', str(max(1, int(stall_seconds))))]:
                text.append((name if value is None else name + ' = "' + (value if name == 'write-out' else value.replace('\\', '\\\\').replace('"', '\\"')) + '"').encode() + b'\n')
            text.append(b'next\n')
        return b''.join(text[:-1])

    def _name(self, start):
        return self.partial.name + '.at%x' % start

    def held(self):
        """The bytes that are here, in the file and ahead of it. What is whole and next is put into the file on the way."""
        self.joined = join(self.partial, self.due)
        self.ahead = sum(max(0, start + count - max(start, self.joined)) for start, count, _ in pieces(self.partial))
        return self.joined + self.ahead

    def too_far(self):
        """Whether so much lies beyond a slow part that the gaps are to come first, over new connections."""
        return self.connections > 1 and not self.gaps and self.ahead > self.far

    def left(self):
        """How many of the parts asked for are not whole yet."""
        there = {start: count for start, count, _ in pieces(self.partial)}
        return sum(start + count > self.joined and there.get(start, 0) < count for start, count in self.due.items())

    def ended(self, status):
        """The same once curl writes no more; `status`: what it said of each part it has finished."""
        with _mutex:
            _running.discard(str(self.partial))
        self.whole_answers = '200' in status.split()        # not the part that was asked for: the whole file, or some page
        for start, count, path in pieces(self.partial):
            wanted = self.due.get(start)
            if wanted is not None and (count > wanted or self.whole_answers and count < wanted):
                path.unlink(missing_ok=True)
        self.due = {}
        return self.held()

    def got_on(self):
        """Whether this try brought enough for the next one to be made in the same way."""
        return self.held() - self.began >= PART_BYTES

    def away(self, code, status, no_better=False):
        """Whether nobody was there at all, which says nothing against several connections. One that was turned away or never
        answered may also be a source that takes only one: not where parts lie ahead, for several have worked, nor where one
        connection did `no_better`."""
        if self.held() > self.began or any(line.strip() not in ('', '000') for line in status.splitlines()):
            return False
        return code in NOT_FOUND or code in NOT_CONNECTED and (self.connections == 1 or no_better or bool(pieces(self.partial)))

    def no_parts(self, code, status):
        """curl has ended: whether this source, or this curl, does not do it in parts at all."""
        return self.whole_answers or code in NOT_THIS_WAY or self.said(status) == '416'

    def refused(self, code, status):
        """The same, or whether this source wants one connection only."""
        return self.no_parts(code, status) or self.said(status) in TOO_MANY

    def lets_go(self, status):
        """How long to leave the source alone before one connection asks it, in seconds."""
        return LET_GO_SECONDS if self.said(status) in BUSY else 0

    @staticmethod
    def said(status):
        """The HTTP status that counts of one line for each part: that of the part that failed, which is the first (`--fail-early`)."""
        lines = [line.strip() for line in status.splitlines()]
        return next((line for line in lines if line not in ('000', '200', '206')), lines[0] if lines else '')
