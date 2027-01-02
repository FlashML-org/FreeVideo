"""Reads a text aloud in the voice of a recording: the editor's text to speech, and the canvas's "Read aloud" card
(official_plugins/dubbing-cosyvoice3).

A dubbing job fits a line to the time a mouth moves (align.fit); here the text decides how long it takes. It is read
sentence by sentence, a long one from comma to comma, each trimmed and put after the last with a pause, so a long text
neither runs away nor is cut.
What the recording says is not asked for: the model then takes the voice from it and not its words.
"""
import re
from pathlib import Path

from .numbers_said import said

SENTENCE = 0.3          # seconds of quiet after a sentence, and after a paragraph
PARAGRAPH = 0.6
CLAUSE = 0.12           # and inside a sentence too long to be read in one go
LONG = 160              # that is one of more characters than this (a wide one counts as two)
MOST = 2 * LONG         # and the most that is read in one go where there is no comma: a longer reading runs away
WORD = re.compile(r'[^\W_]')       # something to say: a line of dashes or underscores holds nothing
SHORT = 8               # a sentence of fewer characters (a wide one counts as two) is read with the one next to it
COMMA = re.compile(r'[，、；：]|[,;:](?=\s)|(?<=[\u3040-\u30ff\u3400-\u9fff])\s+(?=[\u3040-\u30ff\u3400-\u9fff])')      # a space there stands for one
JOINED = re.compile(r'[^\W\u3040-\u30ff\u3400-\u9fff]|[.,:\'’-]')      # of a word written in letters, or a number
END = re.compile(r'(?:[。！？!?…]+|\.)["”’」』）)]*')
TITLE = re.compile(r'(?:\b\w|\b(?:Mr|Mrs|Ms|Dr|Prof|St|Jr|Sr|Sra|Fr|vs|No))\.$')      # a full stop that ends no sentence: "Mr. Li", "J. R."
NEXT = re.compile(r'(\s*)(\S?)')
WIDE = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff]')
CLOSE = re.compile(r'[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff]')      # written without spaces
DRAG = 2.5              # seconds of quiet inside what was read in one go: the model did not find its end, and it is read again
TRIES = 3
QUIET = 1e-3            # a recording whose loudest 5 ms are below this (-60 dB) holds no voice


class NoVoice(ValueError):
    pass


class Silent(RuntimeError):
    """The model made no sound for a part of the text, however often it was asked."""


class TooShort(ValueError):
    """`seconds`: how long the recording is, or (`voice`) the part of it from its first voice to its last."""

    def __init__(self, seconds, voice=False):
        super().__init__('short')
        self.seconds, self.voice = seconds, voice


def ensure(progress, stopped):
    """The dubbing model and its libraries, fetched and checked if they are not here: before the card takes the graphics card.
    The errors are those of a plugin's declared model (plugin_models), so the card says them in the same words."""
    import time
    from .. import disk_space, plugin_models
    from ..comfy_bridge import installation_root
    from ..locking import runtime_lock
    from . import pack
    root = installation_root()
    if pack.settle(root):
        return
    if not pack.status(root)['supported']:
        raise plugin_models.NotHere('the dubbing model does not run on this computer')
    seen = dict(at=time.monotonic(), done=None, speed=0.)

    def moved(row):
        done, now = row.get('done', 0), time.monotonic()
        if seen['done'] is None:
            seen.update(at=now, done=done)
        elif now - seen['at'] >= 1:
            seen.update(speed=max(0., (done - seen['done']) / (now - seen['at'])), at=now, done=done)
        progress(done, row.get('total', 0), seen['speed'])

    def check():
        if stopped():
            raise InterruptedError('stopped')      # the one error the download passes on as it is
    while True:
        try:
            check()
            with runtime_lock(root / 'dubbing-install.lock', inherit=False):      # the dubbing page may be fetching it
                pack.install(root, moved, check)
            return
        except InterruptedError as error:
            raise plugin_models.Stopped() from error
        except BlockingIOError:
            time.sleep(1)
        except pack.PackError as error:
            if error.reason == 'disk_space':
                raise plugin_models.NoSpace(pack.missing_bytes(root) + pack.RESERVE, disk_space.free_bytes(root)) from error
            raise RuntimeError('the dubbing model could not be downloaded') from error


def about():
    """What the page says of the card before it runs, as plugin_models.about does of a declared model; {unsupported} where the model does not run on
    this computer, so that nothing is fetched for it."""
    from ..comfy_bridge import installation_root
    from . import pack
    now = pack.status(installation_root())
    if not now['supported'] and not now['ready']:
        return dict(unsupported=True)
    return dict(bytes=now['total'], missing_bytes=0 if now['ready'] else now['bytes'], at_most=0 if now['ready'] else now['bytes'], unreviewed=[],
                licences=[dict(name=now['license'], restricted=False)] if now['license'] else [])


def _length(text):
    return len(text) + len(WIDE.findall(text))


def _split(paragraph):
    at = 0
    for end in END.finditer(paragraph):
        # Only what stands next to it is looked at: a whole book may be one paragraph.
        space, letter = NEXT.match(paragraph, end.end()).groups()
        if end[0][0] == '.' and (not space or letter.islower() or TITLE.search(paragraph[max(0, end.start() - 9):end.start() + 1])):
            continue
        yield paragraph[at:end.end()]
        at = end.end()
    yield paragraph[at:]


def _parted(text, ends, most):
    """`text` in parts of at most `most` characters, each cut at one of `ends`; what has none within reach stays whole."""
    parts, at, before = [], 0, 0
    for end in (*ends, len(text)):
        if before > at and _length(text[at:end]) > most:
            parts.append(text[at:before])
            at = before
        before = end
    return [*parts, text[at:]]


def _clauses(sentence):
    """A sentence in parts of at most LONG characters, each ending at a comma; a stretch of more than MOST without one is cut at a
    space, then between two characters, inside a word or a number only where there is nothing else."""
    parts = [sentence]
    for most, ends in ((LONG, lambda one: [end.end() for end in COMMA.finditer(one)]),
                       (MOST, lambda one: [end.end() for end in re.finditer(r'\s+', one)]),
                       (MOST, lambda one: [i for i in range(1, len(one)) if not (JOINED.match(one[i - 1]) and JOINED.match(one[i]))]),
                       (MOST, lambda one: range(1, len(one)))):
        parts = [part for one in parts for part in (_parted(one, ends(one), LONG) if _length(one) > most else [one])]
    if len(parts) > 1 and _length(parts[-1].strip()) < SHORT:       # two or three words alone are read badly: they stay with what is before them
        parts[-2:] = [parts[-2] + parts[-1]]
    return [part.strip() for part in parts if WORD.search(part)]


def sentences(text):
    """[(what is read in one go, seconds of quiet after it)]; the last has none."""
    rows = []
    for paragraph in re.split(r'[\r\n]+', text):
        here = []
        for one in _split(paragraph):
            one = one.strip()
            if not WORD.search(one):
                continue
            if here and (_length(here[-1][:SHORT]) < SHORT or _length(one) < SHORT):
                here[-1] += ('' if CLOSE.search(here[-1][-6:]) else ' ') + one
            else:
                here.append(one)
        for one in here:
            rows += [[part, CLAUSE] for part in _clauses(one)]
            rows[-1][1] = SENTENCE
        if here:
            rows[-1][1] = PARAGRAPH
    if rows:
        rows[-1][1] = 0.
    return [tuple(row) for row in rows]


def reference(source, folder, start=0., end=None):
    """The recording (from `start` to `end` seconds of it) as the model takes it: from where its voice starts, no longer than it
    accepts, not too quiet."""
    import numpy as np
    from . import align, backends, wavio
    from .reference import extract
    from .worker import leveled
    target = str(folder / 'reference.wav')
    most = 2 * backends.MAX_REFERENCE_SECONDS
    try:
        extract(source, target, start=start, seconds=most if end is None else min(most, end - start))
    except ValueError as error:
        if str(error) == 'reference_short':
            raise TooShort(error.seconds) from error
        raise
    data, rate = wavio.read(target)
    data = data[:, 0]
    span = align.voiced_span(data, rate)
    if span is None or float(np.abs(data).max()) < QUIET:
        raise NoVoice('silence')
    first = max(0, span[0] - rate // 10)
    data = data[first:min(len(data), span[1] + rate // 5)][:int(backends.MAX_REFERENCE_SECONDS * rate)]
    if len(data) < rate:
        if span[1] - span[0] < rate / 10:       # a click, not a voice
            raise NoVoice('voice')
        raise TooShort((span[1] - span[0]) / rate, voice=True)      # without the silence kept around it
    wavio.write(target, leveled(data, rate)[0], rate)
    return target


def once(frontend):
    """The recording is looked at once, not again for every sentence."""
    for name in ('_extract_speech_feat', '_extract_speech_token', '_extract_spk_embedding'):
        def kept(path, look=getattr(frontend, name), found={}):      # noqa: B006 - one table for each
            if path not in found:
                found[path] = look(path)
            return found[path]
        setattr(frontend, name, kept)


def longest_quiet(samples, rate):
    """Seconds of the longest quiet inside one reading, its own ends left out."""
    import numpy as np
    from . import align
    kept, frame = align.trim_silence(samples, rate), max(1, rate // 20)
    count = len(kept) // frame
    if count < 2:
        return 0.
    level = np.sqrt((kept[:count * frame].reshape(count, frame) ** 2).mean(axis=1))
    longest = run = 0
    for quiet in level < .05 * level.max():
        run = run + 1 if quiet else 0
        longest = max(longest, run)
    return longest * frame / rate


def _say(backend, text, voice, speed, tone, seeds):
    """One reading. Now and then the model goes on after the last word, seconds of near silence with a stray sound at the
    end: it is read again then, and the one with the least of it is kept."""
    import numpy as np
    best = None
    for seed in seeds:
        _seed(seed)
        samples, rate = backend.say(text, voice, speed, tone)
        heard = len(samples) and float(np.abs(samples).max()) >= QUIET
        quiet = longest_quiet(samples, rate) * speed if heard else float('inf')
        if best is None or quiet < best[0]:
            best = quiet, samples, rate
        if quiet <= DRAG:
            break
    if best[0] == float('inf'):
        raise Silent('no sound was made')
    return best[1:]


class Reading:
    """The readings of a text put together in the folder `out` as they are made, each followed by its quiet: hours of it are never
    in memory at once."""
    BLOCK = 1 << 20

    def __init__(self, out):
        self.target, self.part, self.length, self.peak = Path(out) / 'reading.wav', Path(out) / 'reading.part', 0, 0.
        self.file = open(self.part, 'wb')

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.file.close()
        self.part.unlink(missing_ok=True)

    def add(self, samples, quiet, rate):
        import numpy as np
        from . import align
        samples = np.asarray(align.trim_silence(samples, rate), np.float32)
        self.peak = max(self.peak, float(np.abs(samples).max()) if len(samples) else 0.)
        for piece in (samples, np.zeros(int(quiet * rate), np.float32)):
            self.file.write(piece.tobytes())
            self.length += len(piece)

    def write(self, rate):
        """The sound, no louder than .95 at its loudest; the path of the wav."""
        import numpy as np
        from . import wavio
        self.file.close()

        def blocks():
            with open(self.part, 'rb') as file:
                while raw := file.read(4 * self.BLOCK):
                    samples = np.frombuffer(raw, np.float32)
                    yield samples * np.float32(.95 / self.peak) if self.peak > .95 else samples
        wavio.write_blocks(self.target, blocks(), rate)
        return str(self.target)


def read(text, voice, out, *, backend, tone='', speed=1., progress=lambda index, count: None, seed=None):
    """`text` read in the voice of `voice` (what `reference` made), written into the folder `out`; (path of the wav, its samples,
    their rate). `progress` is told before each part which one it is, and of how many."""
    import secrets
    rows = sentences(said(text))
    seed = secrets.randbelow(2 ** 31 - TRIES * len(rows)) if seed is None else seed      # each press reads it a little differently
    rate = backend.sample_rate
    with Reading(out) as reading:
        for index, (one, quiet) in enumerate(rows):
            progress(index, len(rows))
            samples, rate = _say(backend, one, voice, speed, tone, range(seed + index, seed + TRIES * len(rows), len(rows)))
            reading.add(samples, quiet, rate)
        return reading.write(rate), reading.length, rate


def read_aloud(text, source, out, *, tone='', speed=1., progress=lambda fraction: None, seed=None, backend=None):
    """What the canvas's card runs: `text` in the voice of the recording `source`, written into the folder `out`; the path of the
    wav. `progress` is told how much of it is done, 0 to 1."""
    from . import backends, pack
    try:
        voice = reference(source, out)
    except (NoVoice, TooShort):
        raise
    except ValueError as error:      # no sound in the file
        raise NoVoice(str(error)) from error
    def aloud(backend):
        try:
            return read(text, voice, out, backend=backend, tone=tone, speed=speed, seed=seed,
                        progress=lambda index, count: progress(.25 + .75 * index / count))[0]
        finally:
            backend.close()
    if backend is None:
        from .. import room
        from ..card_again import KEEP
        from ..comfy_bridge import installation_root
        root = installation_root()
        pack.activate(pack.runtime_path(root))
        device = backends.compute_device()
        with room.limited(device, keep=KEEP), room.pace.guard(device=device):
            backend = backends.CosyVoice3Backend(str(pack.directory(root)), device=device)
            once(backend.model.frontend)
            made = aloud(backend)
    else:
        made = aloud(backend)
    progress(1.)
    return made


def _seed(value):
    from .cosyvoice3.utils.common import set_all_random_seed
    set_all_random_seed(value)
