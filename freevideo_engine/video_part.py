"""A video made by a model of its own: a process started from the model's folder, told what to make a line at a time.

The process stays after a video, with its model read, until other work needs the card (Steward), it has been idle for
the time a person chose (idle_release), or IDLE_SECONDS, or this program ends: the end of its input is its word to go. Everything of the model, its Python environment,
how it is placed in memory and what it does when that runs short, is the process's own.

To the process, on its input, a JSON object a line:
    {do: make, id, events, out, prompt, width, height, frames, fps, steps, seed, media: [{use, path}], options}
    {do: cancel, id}      it stops where it can and stays
    {do: quit}
From the process, added to the file `events` of the video, a JSON object a line:
    {event: stage, stage}                         one of STAGES
    {event: step, done, total}
    {event: note, ...}                            numbers for the report; while it decodes, decoded: [pieces done, all of them], shown like the steps
    {event: made, width, height, frames, fps}     the file is written
    {event: failed, kind, text}                   kind: one of KINDS
`frames` counts the ones the model makes beyond the video as well (video_models, `tail`): it leaves those out of the file. What
it prints goes to one log of the installation, as it may outlive the folder of the video it was started for; run.log in a video's
folder is the part of it that belongs to that video."""
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

from . import disk_traffic, processes, video_models
from .input_error import InputError
from .long_paths import is_windows, plain
from .monitoring import save

STAGES = dict(load='Loading the model', encode='Reading the description', sample='Sampling', decode='Decoding the video', save='Saving the video')
KINDS = ('gpu_oom', 'ram', 'disk', 'file', 'cancelled', 'other')
CANCEL_SECONDS, QUIT_SECONDS, IDLE_SECONDS, POLL = 10., 10., 600., .1
READ_SECONDS = 1.        # how often what a step has read is said
FOUND_SECONDS = 10.      # and how long the processes found for it are read again
SAY_SECONDS = 5.         # a run that has nothing new is still said this often
LEAST_READ = 5e9         # a step with less than this to read is not followed by its reading
WATCH_SECONDS = 1.       # how often a waiting process is looked at: whether another program or another model needs the room
NOTE_KEYS, LOG_BYTES = 200, 256 * 1024


class PartFailed(RuntimeError):
    """What the card of a failed video says is found by these first words: for a shortage the ones the built-in model has, else a
    sentence that names the model. `kind`: as the process said it, or `start` where it ended before it said anything."""
    WORDS = dict(gpu_oom='CUDA out of memory.', ram="DefaultCPUAllocator: can't allocate memory.", disk='No space left on device.',
                 file='The files of %s are incomplete or damaged.', start='%s could not start.', other='%s could not make this video.')

    def __init__(self, label, kind='other', detail='', *, stage=None, notes=None, stages=None, times=()):
        words = self.WORDS.get(kind, self.WORDS['other'])
        super().__init__(' '.join(filter(None, (words % label if '%s' in words else words, str(detail)[:4000]))))
        self.kind, self.stage, self.notes, self.stages, self.times = kind, stage, notes, stages or {}, times


class Part:
    """The one process of a model that is not the engine's own: at most one, whichever model it is."""

    def __init__(self):
        self.lock = threading.RLock()       # starting, ending and the idle clock
        self.process = self.model = self.key = self.timer = self.log = None
        self.active = False
        self.found = None       # (pid, when, its processes) as disk() last found them
        self.kept_gb = None     # what the last step of the last video kept of the model in memory, as the process said

    def start(self, model, command, cwd, environment, log):
        """The process for this model, the one that is there or a new one. Returns whether it was there already."""
        key = (model['id'], tuple(command), str(cwd), environment.get('FREEVIDEO_PART_WEIGHTS'))        # the files are in another place: it knows only the one it began with
        with self.lock:
            self._still()
            if self.process is not None and self.process.poll() is None and self.key == key:
                return True
            self.quit()
            self.kept_gb = None
            self.log = Path(log)
            self.log.parent.mkdir(parents=True, exist_ok=True)
            with open(log, 'wb') as said:
                self.process = processes.popen(command, cwd=str(cwd), env=environment, stdin=subprocess.PIPE, stdout=said,
                                               stderr=subprocess.STDOUT, start_new_session=True, supervise=True)
            self.model, self.key = model['id'], key
            return False

    def said(self):
        """How much it has printed."""
        try:
            return self.log.stat().st_size
        except (OSError, AttributeError):
            return 0

    def keep_said(self, start, path):
        """The last of what it printed since `start`, into a file of the video's own."""
        try:
            with open(self.log, 'rb') as log:
                log.seek(max(start, self.said() - LOG_BYTES))
                Path(path).write_bytes(log.read(LOG_BYTES))
        except (OSError, TypeError):
            pass

    def disk(self, age=0.):
        """(bytes read from the disk, bytes written to it) by the process and what it started, or None where that cannot be read.
        `age`: processes found up to so long ago are read again, as finding them looks at every process of the computer."""
        try:
            import psutil
            pid, found = self.process.pid, self.found
            if found is None or found[0] != pid or time.monotonic() - found[1] >= age:
                process = psutil.Process(pid)
                found = self.found = pid, time.monotonic(), (process, *process.children(recursive=True))
            rows = [one.io_counters() for one in found[2]]
            return sum(row.read_bytes for row in rows), sum(row.write_bytes for row in rows)
        except Exception:       # noqa: BLE001 - it ended, or this system does not say: the video is made all the same
            self.found = None   # one of them may have ended: they are found again next time
            return None

    def tell(self, value):
        try:
            self.process.stdin.write((json.dumps(value) + '\n').encode())
            self.process.stdin.flush()
        except (OSError, ValueError):
            pass        # it ended: that is found by poll

    def quit(self, grace=QUIT_SECONDS):
        """Ask it to go, and end it with everything it started when it does not. Returns whether there was one."""
        with self.lock:
            self._still()
            process, self.process, self.model, self.key = self.process, None, None, None
            if process is None:
                return False
            if process.poll() is None:
                try:
                    process.stdin.write(b'{"do": "quit"}\n')
                    process.stdin.close()
                    process.wait(timeout=grace)
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    pass
            try:
                processes.stop(process, grace=2)       # nothing where it ended
            finally:
                if process.stdin is not None and not process.stdin.closed:
                    try:
                        process.stdin.close()
                    except OSError:
                        pass
            return True

    def release_idle(self):
        """Other work needs the card. A video under way is left alone."""
        with self.lock:
            return False if self.active else self.quit()

    def alive(self):
        return self.process is not None and self.process.poll() is None

    def rest(self, seconds, wanted=lambda: None):
        """Kept for the next video: until the time is over, or `wanted` names a reason why it should go now."""
        with self.lock:
            self._still()
            self.timer = still = threading.Event()
        until = time.monotonic() + seconds

        def watch():
            while not still.wait(min(WATCH_SECONDS, max(.01, until - time.monotonic()))):
                reason = 'idle' if time.monotonic() >= until else wanted()
                if not reason:
                    continue
                with self.lock:
                    if still.is_set() or self.timer is not still:
                        return
                    if self.release_idle():
                        logging.info('[FreeVideo] The process of the video model ended: %s', reason)
                return
        threading.Thread(target=watch, name='freevideo-video-part-idle', daemon=True).start()

    def _still(self):
        if self.timer is not None:
            self.timer.set()
            self.timer = None


PART = Part()


def wanted_by_others(gpu, root):
    """Asked while the process waits for the next video: why it should go at once, or None. It keeps the card nearly full, so
    another program shows by taking half of what was left; or a person chose another model."""
    from .resident_process import OTHER_GPU_GROWTH, gpu_memory, pressure
    before, choice = gpu_memory(gpu), video_models.chosen(root)
    least = max(1, min(OTHER_GPU_GROWTH, (before[1] - before[0]) // 2)) if before and len(before) > 1 and before[1] else None

    def ask():
        if video_models.chosen(root) != choice:
            return 'another_model'
        now = gpu_memory(gpu) if before else None
        if least is not None and now and now[0] - before[0] >= least:
            return 'other_program_gpu'
        return pressure(gpu, None)
    return ask


class Events:
    """The lines added to the file since the last look; a line that is not whole yet waits."""
    def __init__(self, path):
        self.path, self.at, self.left = path, 0, b''

    def read(self):
        try:
            with open(self.path, 'rb') as stream:
                stream.seek(self.at)
                data = stream.read()
        except OSError:
            return []
        self.at += len(data)
        *lines, self.left = (self.left + data).split(b'\n')
        found = []
        for line in lines:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and isinstance(value.get('event'), str):
                found.append(value)
        return found


def refused(model, inputs):
    """Why this request cannot be made with the model (what it asks for that is not connected), or None. Size, length and steps
    are not judged by what the computer has: that is found when it is made."""
    does, label = model['does'], model['label']
    given = lambda key: str(inputs.get(key) or '').strip()
    for name, asked, words in (
            ('extend', given('continue_from'), 'extend a video'), ('redraw', given('region_edit'), 'redraw an area'),
            ('lora', bool(inputs.get('loras')), 'use these LoRAs'), ('preview', inputs.get('preview') is True or given('refine_from'), 'preview first')):
        if asked and not does[name]:
            return '%s cannot %s in FreeVideo yet.' % (label, words)
    media = inputs.get('media') or {}
    if inputs.get('conditioning') is not None or media.get('_connected'):
        return '%s cannot use this input in FreeVideo yet.' % label
    for name, words in (('first', 'a first frame'), ('last', 'a last frame'), ('middle', 'middle frames'), ('references', 'reference media')):
        value = media.get(name) or inputs.get(name)
        count = 0 if not value else len(value) if isinstance(value, (list, tuple)) else 1
        if count > model['takes'][name]:
            return '%s cannot use %s in FreeVideo yet.' % (label, words)
    return refused_references(model, media.get('references') or ())


SOUND, KINDS_SAID = 'audio', dict(image='pictures', video='videos', audio='sounds')
ONLY_BUILT_IN = ('depth', 'lines', 'guide', 'keep_source_audio', 'early_steps')         # ways to follow a reference video
SLACK = .1          # a file says a little more or less than it holds


def reference_kind(row):
    """What the model gets: a video of which only the sound is used is a sound."""
    return SOUND if row.get('voice_only') else row['kind']


def refused_references(model, rows):
    label, held = model['label'], {}
    for row in rows:
        if any(row.get(key) for key in ONLY_BUILT_IN):
            return '%s cannot follow a video this way in FreeVideo yet. Use it as a plain reference.' % label
        if row.get('use') == 'original':
            return '%s cannot use a sound as is in FreeVideo yet. Use it as a reference.' % label
        held.setdefault(reference_kind(row), []).append(row)
    for kind, those in held.items():
        limit, name = model['references'].get(kind), KINDS_SAID[kind]
        if limit is None:
            return '%s cannot use reference %s in FreeVideo yet.' % (label, name)
        if len(those) > limit['most']:
            return '%s takes at most %d reference %s.' % (label, limit['most'], name)
        if 'most_seconds' not in limit:
            continue
        lengths = [length for length in (reference_seconds(row) for row in those) if length is not None]
        if any(length < limit['least_seconds'] - SLACK for length in lengths):
            return '%s needs reference %s of at least %g seconds.' % (label, name, limit['least_seconds'])
        # Of a longer one the model reads the first part, from where it is set to begin.
        if sum(min(length, limit['most_seconds']) for length in lengths) > limit['all_seconds'] + SLACK * len(lengths):
            return '%s takes at most %g seconds of reference %s in all.' % (label, limit['all_seconds'], name)
    return None


def reference_seconds(row):
    """How long a reference is from where it is set to begin; None where the file does not say, which is found when it is read."""
    import av
    try:
        with av.open(str(row['path'])) as file:
            streams = file.streams.audio if reference_kind(row) == SOUND else file.streams.video
            stream = streams[0] if streams else None
            length = float(stream.duration * stream.time_base) if stream is not None and stream.duration and stream.time_base else \
                file.duration / 1e6 if file.duration else None
    except (av.error.FFmpegError, OSError, ValueError):
        return None
    return None if length is None else max(0., length - (row.get('start') or 0))


def check(name, inputs):
    """The canvas of a request for a model of its own; raises InputError where it is no request for it."""
    from .comfy_bridge import installation_root
    model = video_models.row(name)
    text, seed = inputs.get('text'), inputs.get('seed')
    if not isinstance(text, str) or not (text.strip() or inputs.get('allow_empty_prompt') is True):
        raise InputError('text', 'Enter a prompt describing the video and its audio.')
    if type(seed) is not int or not 0 <= seed <= 2**53 - 1:
        raise InputError('seed', 'Seed must be an integer between 0 and 9007199254740991.')
    count = steps(model, inputs)
    why = refused(video_models.usable(installation_root(), model), inputs)
    if why:
        raise InputError('video_model', why)
    if (away := video_models.away(installation_root(), model)) and not away['missing']:
        raise InputError('video_model', '%s is on the disk %s, which is not connected.' % (model['label'], away['name']))
    if not video_models.installed(installation_root(), model):
        raise InputError('video_model', '%s is not installed.' % model['label'])
    return video_models.canvas(model, inputs.get('width'), inputs.get('height'), inputs.get('seconds'), inputs.get('fps') or None, count)


def steps(model, inputs):
    value, said = inputs.get('base_steps') or model['steps']['usual'], model['steps']
    if type(value) is not int or value < said['least'] or said['most'] is not None and value > said['most']:
        raise InputError('base_steps', 'Steps must be a whole number, at least %d.' % said['least'])
    return value


def media(model, inputs):
    given, own = inputs.get('media') or {}, (model['references'].get('video') or {}).get('sound', True)
    found = [dict(use=name, path=str(given[name])) for name in ('first', 'last') if given.get(name)]
    found += [dict(use='middle', path=str(one['path']), seconds=one['seconds']) for one in given.get('middle') or ()]
    for one in given.get('references') or ():
        kind = reference_kind(one)
        found.append(dict(use='reference', path=str(one['path']), kind=kind, **({'start': one['start']} if one.get('start') else {}),
                          **({'sound': own is not None and bool(one.get('sound', own))} if kind == 'video' else {})))
    return found


SILENT_SECONDS, BEFORE_VOICE, VOICE_LEAST = .5, .2, 2.


def begin_at_voice(row, spans, length):
    """Where a reference sound is used from: shortly before its first word, when what comes before it is long enough to be heard again at
    the start of the video. Only the start is moved, never before where it was set to begin, and VOICE_LEAST seconds stay. One without a voice
    (music, a place's own sound) is used as it is."""
    begin = row.get('start') or 0
    first = next((max(start, begin) for start, end in spans if end > begin), None)
    if first is None or first - begin <= SILENT_SECONDS:
        return row
    moved = round(max(begin, min(first - BEFORE_VOICE, length - VOICE_LEAST)), 3)
    return dict(row, start=moved) if moved > begin else row


def from_the_voice(model, assets, output_root, cancelled=None):
    """The same media, each reference sound from its first word on; as it is where that cannot be told, as without the small model that
    hears voices. A reference video keeps its pictures from where it begins: `sound_from` says from where on its own sound is heard, what is
    before it is silent."""
    def heard(row):
        return row['use'] == 'reference' and (row['kind'] == SOUND or row['kind'] == 'video' and row['sound'])
    if not (model['references'].get(SOUND) or {}).get('from_voice') or not any(heard(row) for row in assets):
        return assets
    from . import comfy_bridge
    from .speech import speech_spans
    hears, cache, found = video_models.hears(comfy_bridge.installation_root(), model, comfy_bridge.engine_model_root()), Path(output_root) / 'FreeVideo' / '.editor' / 'speech', []
    for row in assets:
        if hears and heard(row):
            try:
                length = reference_seconds(dict(row, start=0))
                if length is not None:
                    later = begin_at_voice(row, speech_spans(row['path'], hears, cache, cancelled), length)
                    if later is not row:
                        row = later if row['kind'] == SOUND else dict(row, sound_from=later['start'])
            except Exception as error:  # noqa: BLE001 - whatever goes wrong with it, the video is made with the sound as it was given
                print('[FreeVideo] Where the voice of a reference sound begins was not found: %s' % type(error).__name__, flush=True)
        found.append(row)
    return found


TAG = re.compile(r'( ?)<(Picture|Video|Audio) (\d+)>')


def named(text, assets):
    """The description with each reference under the name the model's process gives it: ref_1, ref_2, ... in the order they are sent.
    Pages number them by kind (<Picture 2>), and the first frame after the reference pictures. The number of one that is
    not sent (a last frame this model does not take) is left out: it would stand for nothing."""
    names = dict(Picture=[], Video=[], Audio=[])
    for at, row in enumerate((row for row in assets if row['use'] == 'reference'), 1):
        names[dict(image='Picture', video='Video', audio='Audio')[row['kind']]].append('ref_%d' % at)
    names['Picture'] += ['the first frame' for row in assets if row['use'] == 'first']

    def name(found):
        these, number = names[found[2]], int(found[3])
        return found[1] + these[number - 1] if 0 < number <= len(these) else ''
    return TAG.sub(name, text)


def looked_at(path, made, label):
    """What the file really holds. A file that does not open or has no picture is no finished video; one without sound is."""
    import av
    try:
        with av.open(str(path)) as file:
            video = file.streams.video[0]
            count = sum(packet.size > 0 for packet in file.demux(video))
            found = dict(width=video.codec_context.width, height=video.codec_context.height, frames=count,
                         fps=float(video.average_rate), sound=bool(file.streams.audio))
    except Exception as error:      # noqa: BLE001 - whatever the reader says, it is not a video
        raise PartFailed(label, 'other', 'The video file that was written cannot be read (%s).' % type(error).__name__) from error
    if not count:
        raise PartFailed(label, 'other', 'The video file that was written has no picture.')
    if type(made.get('frames')) is int and made['frames'] != count:
        raise PartFailed(label, 'other', 'The video file that was written has %d frames instead of %d.' % (count, made['frames']))
    return found


def _command(model, root, machine, environment):
    """(command, folder, environment) of the model's process."""
    said, home = video_models.part(root, model), video_models.folder(root, model)
    from . import comfy_bridge
    weights = str(video_models.files(root, model, comfy_bridge.engine_model_root()))
    known = {'{python}': machine['comfy_python'], '{weights}': weights}         # the installation's own Python, for a part without one
    words = [known.get(word) or (str(home / word) if (home / word).exists() else word) for word in said['command']]
    # Its own environment: nothing of the engine's packages is put in its way, and it may import what lies beside its program.
    environment = {key: value for key, value in environment.items() if key not in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSAFEPATH')}
    folder = home if home.is_dir() else Path(root)
    # Triton on Windows cannot read the name of its folder there when it is not in plain letters, and ends (triton_compat.activate does it for the
    # engine's own processes). Seen from the folder this process starts in, the name is plain wherever FreeVideo is installed.
    kernels = plain(environment.get('TRITON_CACHE_DIR') or '')
    if is_windows() and not kernels.isascii() and Path(plain(root)) in Path(kernels).parents:
        try:
            seen = os.path.relpath(kernels, plain(folder))
        except ValueError:          # no way from one to the other: it stays as it was
            seen = ''
        if seen.isascii():
            environment['TRITON_CACHE_DIR'] = seen or environment['TRITON_CACHE_DIR']
    program = next((at for at, word in enumerate(words) if at and word.endswith('.py')), None)
    if is_windows() and program is not None:        # first what every process of the engine does there, then the program (video_part_start)
        words.insert(program, str(Path(__file__).with_name('video_part_start.py')))
    # FREEVIDEO_ROOM: the one account of the card, which its program keeps as well (room/).
    return words, folder, dict(environment, FREEVIDEO_PART_WEIGHTS=weights, FREEVIDEO_ROOM=plain(Path(__file__).with_name('room')))


def steps_file(root, model):
    """Where a model's process writes down the steps that are done: the same request goes on after them when its video stopped. One file for a model, of the
    last video only; it is gone once that is made."""
    return Path(root) / 'cache' / 'part-steps' / (model['id'] + '.safetensors')


def steps_kept(notes):
    """The step after which the same request goes on, as its program said it: steps it wrote down, or began after. 0: none."""
    said = [notes.get(name) for name in ('steps_kept', 'resumed')] if isinstance(notes, dict) else []
    return max((one for one in said if type(one) is int and one > 0), default=0)


def steps_begun(notes):
    """How many steps of this video were there before it began."""
    begun = notes.get('resumed') if isinstance(notes, dict) else None
    return begun if type(begun) is int and begun > 0 else 0


def kept_of(notes, step):
    row = notes.get('step_%d' % step)
    value = row.get('kept_gb') if isinstance(row, dict) else None
    return value if isinstance(value, (int, float)) and value >= 0 else None


class StepRead:
    """What the step under way has read of what it has to read, by the process's own counter. Nothing where either is not known."""

    def __init__(self, part, first_gb, kept):
        self.part, self.first, self.kept, self.mark, self.step, self.most = part, first_gb, kept, None, 0, 0

    def begin(self, step):
        """The step after the first `step` of them starts here."""
        read = self.part.disk(FOUND_SECONDS) if self.first else None
        self.mark, self.step, self.most = read[0] if read else None, step, 0

    def inner(self, notes):
        if self.mark is None:
            return None
        if self.step:
            kept = kept_of(notes, self.step)
            total = None if kept is None else (self.first - kept) * 1e9
        elif not self.kept:
            total = self.first * 1e9
        else:       # a later video of the same process starts with what the one before left in memory
            total = None if self.part.kept_gb is None else (self.first - self.part.kept_gb) * 1.15e9
        if total is None or total < LEAST_READ:
            return None
        read = self.part.disk(FOUND_SECONDS)
        if read is None:
            return None
        self.most = max(self.most, min(read[0] - self.mark, int(total * .98)))
        return dict(what='read', done=self.most, total=int(total), unit='bytes')


def pace_of(notes):
    """What its program says of being slower than it was where memory is not the reason: (whether it is, seconds left at this pace or None)."""
    said = notes.get('pace') if isinstance(notes, dict) else None
    if not isinstance(said, dict) or said.get('slow') is not True:
        return False, None
    left = said.get('remaining_seconds')
    return True, float(left) if type(left) in (int, float) and 0 <= left < 1e7 else None


def memory_stop(error, count):
    """Where a video stopped for want of the card's memory, as its page says it; None for every other end.
    `again`: it went on after the steps of an earlier one and did not finish a single step more."""
    at = dict(load='prompt', encode='prompt', sample='sample', decode='decode', save='decode').get(error.stage)
    if error.kind != 'gpu_oom' or at is None:
        return None
    begun = steps_begun(error.notes)
    found = dict(at=at, kept=steps_kept(error.notes), again=begun > 0 and not error.times)
    if at == 'sample':
        found.update(step=min(count, begun + len(error.times) + 1), total=count)
    return found


class Shown:
    """What the page is told while a video is made: each stage and step, and between them what still moves."""

    def __init__(self, publish, count, report_id, told, started, stood=lambda: None, clock=time.monotonic):
        self.publish, self.count, self.report_id, self.told, self.started = publish, count, report_id, told, started
        self.stood, self.clock, self.reading = stood, clock, None
        self.fraction, self.message, self.inner, self.times = 0., None, None, ()
        self.left, self.left_at, self.stepped, self.looked, self.sent, self.began = None, 0., 0., 0., 0., 0.
        self.waits, self.told_waits = None, False       # where it is, while it waits for room on the card: {at, step, total}
        self.frame = None       # the newest small picture of what is being made (sampling_preview)
        self.pace, self.pace_at, self.slow = (False, None), 0., False      # what its program said of its pace last, when, and what the page was told

    def say(self, fraction):
        now = self.sent = self.clock()
        self.fraction = max(self.fraction, fraction)
        # Counted down from when it was worked out: a message said again must not put the time left back.
        left = None if self.left is None else max(0., self.left - (now - self.left_at))
        slow, rest = self.pace
        self.slow = slow
        pace = dict(pace=dict(slow=True, remaining_seconds=None if rest is None else max(0., rest - (now - self.pace_at)))) if slow else {}
        overall = dict(status='running', estimated=True, fraction=self.fraction, remaining_seconds=left, elapsed_seconds=now - self.started)
        if self.waits:
            pace = {}
            overall.update(card_wait=self.waits, remaining_seconds=None)
        self.publish(self.told.on(dict(self.message, overall=overall, **pace, **({'inner': self.inner} if self.inner else {}),
                                      **({'frame_preview': self.frame} if self.frame else {}))))

    def picture(self, event):
        """Its program wrote a new small picture, or took the last one away."""
        from .comfy_bridge import preview_update
        self.frame = preview_update(self.frame, event)
        if self.message is not None and self.message['phase'] == 'sampling':
            self.say(self.fraction)

    def waiting(self, at):
        """There is no room on the card: what is done stays, and it goes on by itself."""
        self.waits, self.pace = at, (False, None)
        if self.message is not None and self.clock() - self.sent >= (SAY_SECONDS if self.told_waits else 0.):
            self.told_waits = True
            self.say(self.fraction)

    def tell(self, stage, done, total, times):
        now, self.waits, self.told_waits = self.clock(), None, False
        if stage != 'sample':
            self.frame = None
        if stage == 'decode' and done is not None:
            return self.decoding(done, total)
        if stage == 'sample':
            done, total = done or 0, total or self.count
            self.reading.begin(done if times else 0)        # the first one reads the model, also where it goes on after the steps of another video
        self.times, self.stepped = times, now
        self.left, self.left_at, self.began = left_after(times, done, total), now, now
        self.message = dict(label=STAGES[stage], phase=dict(load='load', encode='encoding', sample='sampling', decode='decode', save='decode')[stage],
                            report_id=self.report_id, **(dict(done=done, total=total, detail='%d / %d' % (done, total)) if done is not None else {}))
        self.inner = None
        self.told.heard(self.message)
        # The steps are most of the work and the only part that is counted; the rest has no estimate of its own yet.
        self.say(.05 if stage in ('load', 'encode') else .9 if stage in ('decode', 'save') else .1 + .8 * done / total)

    def decoding(self, done, total):
        """So many pieces of the picture are decoded. They take about the same time each."""
        now, self.waits = self.clock(), None
        self.left, self.left_at = (now - self.began) / done * (total - done), now
        self.message = dict(self.message, done=done, total=total, detail='%d / %d' % (done, total))
        self.told.heard(self.message)
        self.say(.9 + .09 * done / total)

    def tick(self, notes):
        now = self.clock()
        if now - self.looked < READ_SECONDS:
            return
        self.looked = now
        self.told.look()
        self.stood()
        if (pace := pace_of(notes)) != self.pace:
            self.pace, self.pace_at = pace, now
        if self.message is None:
            return
        done, total = self.message.get('done'), self.message.get('total')
        sampling = self.message['phase'] == 'sampling' and done is not None and done < total
        inner = self.reading.inner(notes) if sampling else None
        share = inner['done'] / inner['total'] if inner else None
        recent = self.times[1:][-3:]        # the first step also reads the model: no measure of the others
        if share is None and sampling and recent:
            share = min(.9, (now - self.stepped) * len(recent) / sum(recent)) if sum(recent) > 0 else None
        fraction = self.fraction if share is None else .1 + .8 * (done + share) / total
        # Said again every few seconds with nothing new, too: that a step is long is only said with a message.
        if inner != self.inner or self.pace[0] != self.slow or fraction > self.fraction + .001 or now - self.sent >= SAY_SECONDS:
            self.inner = inner
            self.say(fraction)


def wait_for(run_events, identity, *, label, part, tell, interrupted, cancelled, tick=None, picture=None):
    """Reads what the process says until the video is made; returns (made, notes, steps' seconds, seconds of each stage)."""
    notes, times, stages, stage, since, stepped = {}, [], {}, None, time.monotonic(), None
    asked = None
    while True:
        process = part.process
        alive = process is not None and process.poll() is None        # before the read: its last lines are not missed
        for row in run_events.read():
            now, name = time.monotonic(), row['event']
            if name == 'stage' and row.get('stage') in STAGES:
                if stage:
                    stages[stage] = stages.get(stage, 0.) + now - since
                stage, since, stepped = row['stage'], now, now
                tell(stage, None, None, times)
            elif name == 'step' and type(row.get('done')) is int and type(row.get('total')) is int and 0 < row['done'] <= row['total']:
                times.append(row['seconds'] if isinstance(row.get('seconds'), (int, float)) else now - (stepped or since))
                stepped = now
                tell('sample', row['done'], row['total'], times)
            elif name == 'note':
                notes.update({key: value for key, value in list(row.items())[:NOTE_KEYS] if key != 'event'})
                if stage == 'sample' and type(row.get('resumed')) is int and row['resumed'] > 0:       # it goes on after the steps of a video that stopped
                    tell('sample', row['resumed'], None, times)
                if stage == 'decode' and (pieces := decoded(row)):
                    tell('decode', *pieces, times)
            elif name in ('frame_preview', 'frame_preview_clear'):
                if picture is not None:
                    picture(row)
            elif name in ('made', 'failed'):
                if stage:
                    stages[stage] = stages.get(stage, 0.) + now - since
                if name == 'made':
                    return row, notes, times, stages
                if asked is None:
                    raise PartFailed(label, row['kind'] if row.get('kind') in KINDS else 'other', row.get('text') or '', stage=stage, notes=notes, stages=stages, times=times)
                interrupted()       # it was cancelled: this raises
        if asked is None and cancelled():
            asked = time.monotonic()
            part.tell(dict(do='cancel', id=identity))
        if asked is not None and (not alive or time.monotonic() - asked > CANCEL_SECONDS):
            part.quit(grace=1.)
            interrupted()
        if tick is not None and alive:
            tick(notes)
        if not alive:
            # Ended from outside while nobody here asked for it: that is how Linux makes room when the memory runs out.
            kind = 'ram' if process is not None and process.poll() == -9 else 'other' if stage else 'start'
            raise PartFailed(label, kind, 'Its program ended before the video was made.', stage=stage, notes=notes, stages=stages, times=times)
        time.sleep(POLL)


def moved(before):
    """What the model's process read from and wrote to the disk since then; nothing where that is not known."""
    now = PART.disk() if before else None
    return disk_traffic.said(max(0, now[0] - before[0]), max(0, now[1] - before[1])) if now else {}


def decoded(row):
    """(pieces of the picture that are decoded, all of them) in a note of the model's process, or None."""
    said = row.get('decoded')
    return tuple(said) if isinstance(said, list) and len(said) == 2 and all(type(n) is int for n in said) and 0 < said[0] <= said[1] else None


def left_after(times, done, total):
    """Seconds the other steps still take, by the last ones. The first also reads the model where it is not in memory yet, which can be many
    times a step: it is no measure of the others, and nothing is said until there is a second one."""
    recent = times[1:][-3:]
    if done is None or not times or done < total and not recent:
        return None
    return sum(recent) / len(recent) * (total - done) if recent else 0.


def run(inputs, host):
    """generation.run for a model of its own: the same inputs, host and answer."""
    from . import comfy_bridge, interrupted_runs
    from .comfy_assets import output_summary
    from .comfy_progress import REPORTS
    from . import frame_preview, sampling_preview
    from .wait_log import current as waited
    model = video_models.row(inputs['video_model'])
    canvas, count = check(model['id'], inputs), steps(video_models.row(model['id']), inputs)
    tail = video_models.rate(model, canvas['fps'])['tail']
    root, machine = comfy_bridge.installation()
    output_root = Path(host.output_root()).resolve()
    host.publish({'label': 'Preparing video', 'new_request': True})
    host.make_room(None, 'part')
    host.hand_over()
    from .video_part_pack import bring_program
    from .video_part_setup import go_back, not_refused, settled
    bring_program(root, model, stopped=host.cancel_requested)
    source = comfy_bridge.source_root()
    environment = comfy_bridge.engine_environment(root, source)
    environment.update(FREEVIDEO_HOME=str(root), PYTHONPATH=str(source), PYTHONUNBUFFERED='1', PYTHONUTF8='1', PYTHONIOENCODING='utf-8', NO_COLOR='1')
    for key in ('FREEVIDEO_RUNTIME_LOCK_FD', 'FREEVIDEO_RUNTIME_LOCK_HANDLE'):
        environment.pop(key, None)
    identity = uuid.uuid4().hex
    folder = output_root / 'FreeVideo' / time.strftime('%Y-%m-%d', time.gmtime()) / identity
    folder.mkdir(parents=True, exist_ok=False)
    output, printed, disk, started = folder / 'video.mp4', 0, None, time.monotonic()
    small = folder / frame_preview.FILE         # what it looks like so far, written by its program after a step
    (folder / 'prompt.txt').write_text(inputs['text'], encoding='utf-8')
    metadata, _, _ = host.request_metadata(None)
    used = dict(id=model['id'], version=(video_models.part(root, model) or {}).get('version'), weights=(video_models.part(root, model) or {}).get('weights'))
    state = dict(status='starting', **({'waited': row} if (row := waited()) else {}), geometry=canvas, seed=inputs['seed'], installation=str(root),
                 output=str(output), source=str(source), video_model=used, steps=count)
    if (prompt_id := comfy_bridge._request_id()) is not None:
        state['comfy_prompt_id'] = prompt_id
    report_id = REPORTS.register(output)
    interrupted_runs.note(state, report_id)
    save(folder / 'comfy-request.json', state)
    assets = from_the_voice(model, media(video_models.usable(root, model), inputs), output_root, host.cancel_requested)
    save(folder / 'request.json', dict(prompt=inputs['text'], seed=inputs['seed'], video_model=model['id'], steps=count, geometry=canvas,
                                       media=[dict(row, path=Path(row['path']).name) for row in assets], metadata=metadata))

    from .run_still import Card, Told
    card = Card(machine.get('gpu_uuid'))
    # Whether anything of the model's process still moves, for a step that says nothing for minutes.
    told = Told(lambda: [PART.process.pid] if PART.process is not None else [], card)

    def stood():
        row = told.record()
        if row:
            state['stood_still'] = row
            try:
                save(folder / 'comfy-request.json', state)
            except OSError:     # only for the report
                pass
    given, shown = environment, Shown(host.publish, count, report_id, told, started, stood)
    from .locking import runtime_lock, wait_for_own_holders
    from .card_wait import AGAIN, CANCELLED, Wait
    waiting, tries, earlier, spent = Wait(machine.get('gpu_uuid'), 'part'), 0, [], {}

    def made_once():
        """One try, which goes on after the steps that are kept: (made, notes, steps' seconds, seconds of each stage, whether the model was there)."""
        nonlocal printed, disk
        environment = dict(given)
        wait_for_own_holders(said=lambda task: host.publish(dict(label='Waiting for another FreeVideo task', waiting_task=task, report_id=report_id)),
                             stopped=host.cancel_requested)
        host.interrupted()
        with comfy_bridge._device_generation_lease(environment) as held, \
                runtime_lock(Path(root) / 'engine.lock', inherit=False, wait_seconds=10) if not held else _nothing():
            PART.active = True
            command, cwd, environment = _command(model, root, machine, environment)
            try:
                kept = PART.start(model, command, cwd, environment, Path(root) / 'logs' / 'video-part.log')
            except OSError as error:        # its program or its Python is not there, or may not be run
                raise PartFailed(model['label'], 'start', str(error)) from error
            if not tries or not kept:
                printed, disk = PART.said() if kept else 0, (PART.disk() or (0, 0)) if kept else (0, 0)
            shown.reading = StepRead(PART, video_models.first_read(root, model), kept)
            state.update(status='running', pid=PART.process.pid, kept=kept, started_at=round(time.time(), 3), log_from=printed)
            save(folder / 'comfy-request.json', state)
            events = Events(folder / ('events-%d.jsonl' % (tries + 1) if tries else 'events.jsonl'))
            steps_done = steps_file(root, model)
            try:
                steps_done.parent.mkdir(parents=True, exist_ok=True)
            except OSError:             # only that it could not go on after a stop
                pass
            PART.tell(dict(do='make', id=identity, keep=str(steps_done), events=str(events.path), out=str(output), prompt=named(inputs['text'], assets), width=canvas['width'],
                           height=canvas['height'], frames=canvas['frames'] + tail, fps=canvas['fps'], steps=count, seed=inputs['seed'], media=assets,
                           options=inputs.get('video_options') or {}, **({} if sampling_preview.disabled() else {'preview': str(small)})))
            return *wait_for(events, identity, label=model['label'], part=PART, tell=shown.tell, interrupted=host.interrupted, cancelled=host.cancel_requested, tick=shown.tick, picture=shown.picture), kept

    def room_again(error):
        """After a stop for want of the card's memory: whether there is room now, which is waited for, and the same video goes on."""
        nonlocal started
        stop = error.stop = memory_stop(error, count)
        if stop is None or model['card_bytes'] is None:
            return False
        # Its process has let the card go and keeps the model in memory. Meanwhile it may be ended for other work of ours, and nothing is locked.
        PART.active = False
        at, held = dict(at=stop['at']), []
        if stop['at'] == 'sample':
            at.update(step=min(count, stop['kept'] + 1), total=count)        # the one it goes on with

        def said(seconds):
            if not held:
                held.append(True)
                state['waiting_card'] = True
                try:
                    save(folder / 'comfy-request.json', state)
                except OSError:     # only for the report
                    pass
            shown.waiting(at)
        began = time.monotonic()
        try:
            ended = waiting.again(stop['at'], stop['kept'], need=model['card_bytes'], stopped=host.cancel_requested, said=said)
        finally:
            state.pop('waiting_card', None)
            state['waited_for_card'] = waiting.record()
            stood_still = time.monotonic() - began
            started, shown.started = started + stood_still, shown.started + stood_still       # no part of how long it took to make
        if ended == CANCELLED:
            host.interrupted()
        return ended == AGAIN
    try:
        while True:
            try:
                made, notes, times, stages, kept = made_once()
            except PartFailed as error:
                if error.kind == 'start' and go_back(root, model):          # the newer program an update brought: this video is made with the one before
                    used.update(version=video_models.part(root, model)['version'], went_back=True)
                    tries += 1
                    continue
                if error.kind == 'start' and used.get('went_back'):
                    not_refused(root, model)
                again = room_again(error)
                error.times, error.stages = [*earlier, *error.times], {key: spent.get(key, 0.) + error.stages.get(key, 0.) for key in {**spent, **error.stages}}
                if not again:
                    raise
                earlier, spent, tries = error.times, error.stages, tries + 1
                host.make_room(None, 'part')
                continue
            PART.kept_gb = kept_of(notes, len(times) + steps_begun(notes))
            times, stages = [*earlier, *times], {key: spent.get(key, 0.) + stages.get(key, 0.) for key in {**spent, **stages}}
            traffic = moved(disk)
            settled(root, model)
            break
        found = looked_at(output, made, model['label'])
        seconds = time.monotonic() - started
        canvas = dict(canvas, width=found['width'], height=found['height'], frames=found['frames'], fps=found['fps'], seconds=found['frames'] / found['fps'])
        report = dict(success=True, geometry=canvas, request_seconds=seconds, output_frames=found['frames'], seed=inputs['seed'], video_model=used,
                      steps=count, sound=found['sound'], kept_model=kept, stage_seconds={key: round(value, 3) for key, value in stages.items()},
                      step_seconds=[round(value, 3) for value in times], part=notes, **traffic, **({'waited_for_card': row} if (row := waiting.record()) else {}),
                      video=dict(sample_seconds=round(stages.get('sample', 0.), 3), torch_peak_reserved_bytes=notes.get('gpu_peak_bytes')))
        save(output.with_suffix('.request.json'), report)
        state.update(status='complete', output_saved=True, geometry=canvas, request_seconds=seconds, stage_seconds=report['stage_seconds'], **traffic)
    except BaseException as error:
        cancelled = isinstance(error, KeyboardInterrupt) or type(error).__name__ in ('InterruptProcessingException', 'CancelledError')
        state.update(status='cancelled' if cancelled else 'failed', error=repr(error), stage=getattr(error, 'stage', None), part=getattr(error, 'notes', None),
                     stage_seconds={key: round(value, 3) for key, value in getattr(error, 'stages', {}).items()},
                     step_seconds=[round(value, 3) for value in getattr(error, 'times', ())], **moved(disk))
        if isinstance(error, PartFailed):
            state['error_code'] = error.kind
            if kept_steps := steps_kept(error.notes):
                state['steps_kept'] = kept_steps
            if stopped := getattr(error, 'stop', None):
                state['memory_stop'] = stopped
        phase = 'cancelled' if cancelled else 'failed'
        host.publish({'label': 'Generation cancelled' if cancelled else 'Generation stopped', 'phase': phase, 'report_id': report_id, 'overall': {'status': phase}, **{key: state[key] for key in ('steps_kept', 'memory_stop') if key in state}})
        raise
    finally:
        card.close()
        PART.active = False
        PART.keep_said(printed, folder / 'run.log')
        sampling_preview.take_away(small)       # its program does, except where it was ended or failed
        if not getattr(host, 'keeps_part', True):
            PART.quit()
        if not PART.alive():        # what one that was ended had written of the video
            try:
                output.with_name(output.name + '.part').unlink(missing_ok=True)
            except OSError:
                pass
        else:
            from .idle_release import limit
            PART.rest(limit(root) * 60 or IDLE_SECONDS, wanted_by_others(machine.get('gpu_uuid'), root))
        state['bridge_seconds'] = time.monotonic() - started
        save(folder / 'comfy-request.json', state)
        try:
            from .support_report import write as write_debug
            write_debug(output, bridge=state)
        except Exception:       # noqa: BLE001 - a report that cannot be written changes nothing of the video
            logging.warning('[FreeVideo] The diagnostic report could not be written.', exc_info=True)
    relative = output.relative_to(output_root)
    summary = output_summary(report, relative)
    summary.update(report_id=report_id)
    host.publish({'label': 'Video saved', 'phase': 'complete', 'report_id': report_id, 'overall': {'status': 'complete', 'fraction': 1.}, 'result': summary})
    from .comfy_library import thumbnail_later
    thumbnail_later(output_root, relative)
    host.chain_finished(inputs.get('chain'), relative.as_posix(), report_id, None)
    return dict(output=output, report=json.dumps(report), measured=report, summary=summary, relative=relative, output_root=output_root, reused=False)


class _nothing:
    def __enter__(self):
        return None

    def __exit__(self, *_):
        return None
