"""The queue's end of a node that borrows the video model (plugin_video_pipe is the node's).

One Desk serves one run, in the queue's own thread: it reads what the node asks, checks every word of it, has the engine or a process with
the graphics card do it, and answers. FreeVideo has more than a plugin has, so nothing here is done on a plugin's word alone:

- a file is read only when it is one the run was given or lies in the run's own folder, and is an ordinary video there;
- a state is copied once into a folder of the engine's, then checked, and that copy is the one that is drawn from;
- the node's process never has the card, and a function of its own that does has no way to ask for the video model. So nothing
  waits for the card while it holds it;
- the card is let go only when that function's process and everything it started are gone;
- what goes to and fro inside the node's own files (a pickle) is not opened here.

Stopping the run, its process ending and this program ending take the same way out: the engine is told, the processes are ended, the run's
folder goes with the run.
"""
import json
import logging
import os
import queue as lines
import re
import shutil
import stat
import sys
import threading
import time
from pathlib import Path

from . import plugin_video_pipe as pipe
from .disk_space import ran_out
from .plugin_video_pipe import NAME, VideoError, finite
from .word_places import places

log = logging.getLogger(__name__)
ANSWER = 20        # seconds a node's process may leave an answer unread
STEP = 60          # seconds its function may look at one step
LOOK = .2          # seconds between two looks at whether the run was stopped
HEADER = 64 * 1024 # bytes of the list at the head of a state
BEGINS = .1        # of the bar: finding what was chosen, before the video is drawn
GONE = 20          # seconds what a function left behind is given to be gone, before the run ends without it
WORDS = re.compile(r'word\d{1,3}')
TEXT, PATH = 32 * 1024, 4096
MARK = 'FREEVIDEO_PLUGIN_CALL'
FIELDS = dict(about=(), card=('call',), follow=('source', 'shape', 'frame', 'points', 'into'), open=('source', 'first', 'count', 'seed', 'into'),
              generate=('source', 'first', 'count', 'seed', 'state', 'prompt', 'start', 'was', 'words', 'each', 'into'))
KEYS = re.compile(r'TOKEN|SECRET|PASSW|_KEY$|_LOCK_|RUNTIME_LOCK', re.I)


def engine():
    """The video model for a node, or None where this version has none."""
    try:
        from .plugin_video_engine import Engine
    except ImportError:
        return None
    return Engine()


def private():
    """Whether films are made privately now: nothing of one may be written down, and all of this is files."""
    server = sys.modules.get('server')
    folder = getattr(getattr(getattr(server, 'PromptServer', None), 'instance', None), '_freevideo_private', None)
    return bool(folder is not None and folder.on)


def abilities():
    """(what a node may ask of the video model on this computer now: 'words', 'was', 'each' or fewer; the most seconds it draws at once), or
    None where it does not answer."""
    try:
        here = None if private() else engine()
        said = here.about() if here is not None else {}
        return (set(said.get('has') or ()), said['limits']['frames'] / 24) if said.get('can') else None
    except Exception as error:      # noqa: BLE001
        log.warning('What the video model can do is not known (%s)', type(error).__name__)
        return None


def environment(folder, card=False, mark=None):
    """A node's environment without what FreeVideo's own processes hand each other (its hold on the card, its page's keys). `card` False: it
    sees no graphics card. A plugin can undo that, so the engine plans by the memory it finds free, as ever."""
    from .plugin_environment import for_plugin
    env = {name: value for name, value in for_plugin(folder).items() if not (name.upper().startswith('FREEVIDEO_') and KEYS.search(name))}
    if not card:
        env.update(CUDA_VISIBLE_DEVICES='-1', HIP_VISIBLE_DEVICES='-1')
    if mark:
        env[MARK] = mark
    return env


def left(mark):
    """The processes that still run with `mark` in their environment: what a function started, wherever it went since. Linux; elsewhere the
    owner of the process tells (processes)."""
    if not sys.platform.startswith('linux'):
        return []
    found, wanted = [], ('%s=%s' % (MARK, mark)).encode()
    for one in os.listdir('/proc'):
        if one.isdigit():
            try:
                with open('/proc/%s/environ' % one, 'rb') as file:
                    if wanted not in file.read().split(b'\0'):
                        continue
                with open('/proc/%s/stat' % one, encoding='ascii', errors='replace') as file:
                    row = file.read()
                if row[row.rindex(')') + 2] not in 'ZX':
                    found.append(int(one))
            except (OSError, ValueError, IndexError):
                pass
    return found


def ended(process, mark, seconds=GONE):
    """Ends a process with all it started; True once every one of them is gone, however the first one ended."""
    import signal
    import subprocess
    from . import processes
    if os.name == 'nt':
        process.job.kill()      # everything in it; read before the job is closed, which waiting for the process does
        until = time.monotonic() + seconds
        while (process.job.used() or (0, 0))[1]:
            if time.monotonic() > until:
                return False
            time.sleep(.01)
        process.wait(timeout=seconds)
        return True
    until = time.monotonic() + seconds
    while True:
        if process.poll() is None:
            try:
                processes.stop(process, grace=3)
            except (OSError, RuntimeError, subprocess.SubprocessError):
                pass
        others = left(mark)
        if process.poll() is not None and not others:
            return True
        for pid in others:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        if time.monotonic() > until:
            return False
        time.sleep(.05)


class Broken(Exception):
    """A node's process says something that is no question, or does not read its answers: its run ends."""


def _known(path, first, count):
    """What was opened: the file itself and not its name, for one that is moved is the same and one that was written again is not."""
    found = os.stat(path)
    return found.st_dev, found.st_ino, found.st_size, found.st_mtime_ns, first, count


def _whole(path):
    """The shape of the picture in a state the engine wrote: [time, height, width, channels]."""
    from safetensors import safe_open
    with safe_open(str(path), framework='numpy') as arrays:
        return tuple(arrays.get_slice('signal').get_shape())


def shapes(whole, words=()):
    """{name: (type, shape)} of everything a state may hold where the picture is `whole`."""
    import numpy
    cells = whole[:3]
    return dict(signal=(numpy.float32, whole), noise=(numpy.float32, whole), picture=(numpy.float32, whole), area=(numpy.bool_, cells),
                redraw=(numpy.float32, cells), **{name: (numpy.bool_, cells) for name in words})


def checked(source, target, whole, *, must, may=(), words=()):
    """Copies the arrays at `source` to `target`, once, and checks the copy: exactly the names there may be, each of its type and size, every
    number a number. {name: array}. VideoError bad_state says which one is wrong and what it should be."""
    import numpy
    from safetensors.numpy import load, save_file
    allowed = shapes(whole, words)
    most = 8 + HEADER + sum(int(numpy.prod(shape)) * numpy.dtype(kind).itemsize for name, (kind, shape) in allowed.items() if name in must or name in may or name in words)
    try:
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        with os.fdopen(os.open(source, flags), 'rb') as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise VideoError('bad_state', why='not a file')
            raw = file.read(most + 1)
    except OSError as error:
        if ran_out(error):
            raise
        raise VideoError('bad_state', why='no file of arrays') from None
    if len(raw) > most or len(raw) < 8 or int.from_bytes(raw[:8], 'little') > HEADER:
        raise VideoError('bad_state', why='larger than arrays of this video are')
    try:
        found = load(raw)
    except Exception:   # noqa: BLE001 - whatever its reader says of a damaged file
        raise VideoError('bad_state', why='not a file of arrays') from None
    missing = [name for name in (*must, *words) if name not in found]
    unknown = [name for name in found if name not in must and name not in may and name not in words]
    if missing or unknown:
        raise VideoError('bad_state', array=str((missing or unknown)[0])[:40], why='missing' if missing else 'not known')
    for name, array in found.items():
        kind, shape = allowed[name]
        if name == 'redraw' and array.dtype == numpy.bool_ and array.shape == shape:
            continue
        if array.dtype != kind or array.shape != shape:
            raise VideoError('bad_state', array=name, given='%s %s' % (array.dtype, list(array.shape)), wanted='%s %s' % (numpy.dtype(kind), list(shape)))
        if array.dtype == numpy.float32 and not numpy.isfinite(array).all():
            raise VideoError('bad_state', array=name, why='has numbers that are none')
    if 'redraw' in found and found['redraw'].dtype == numpy.float32 and not ((found['redraw'] >= 0) & (found['redraw'] <= 1)).all():
        raise VideoError('bad_state', array='redraw', why='goes from 0 to 1')
    save_file(found, str(target))
    return found


class Desk:
    """`run`: the folder of the run, with `out` the node writes to in it. `files`: the real paths of what it was given. `lease()`: the
    graphics card, held until its close(); None when the run was stopped as it waited. `start(folder, mark)`: (the process that runs the function
    in that folder with the card, why(code): the code a run that left no answer ended with, or None). `follow(folder, mark)`: the same for
    FreeVideo's own following of a chosen thing (plugin_follow_run)."""

    def __init__(self, run, files, *, engine=None, stopped, lease=None, start=None, follow=None, progress=None):
        self.run, self.out = Path(run), Path(run) / 'out'
        self.shared, self.own = self.out / pipe.SHARED, Path(run) / 'engine'
        self.files = {os.path.realpath(one) for one in files}
        self.engine, self._stop, self.lease, self.start, self.follow = engine, stopped, lease, start, follow
        self._progress = progress or (lambda fraction: None)
        self.grids, self.drawn, self.followed, self.process, self.broken, self.settings = {}, 0, 0, None, None, None
        self.inbox, self.outbox = lines.Queue(maxsize=4), lines.Queue(maxsize=4)

    # --- the two ends of the pipe, each in a thread of its own ------------------------------------------------------------

    def attach(self, process):
        """`process`: the node's, started with both ends as pipes."""
        self.process = process
        for work in (self._reads, self._writes):
            threading.Thread(target=work, daemon=True, name='plugin-video').start()

    def _reads(self):
        while True:
            try:
                value = pipe.read(self.process.stdout)
            except ValueError as error:
                value = self.broken = error      # nothing more is read of it: where the next line begins is not known
            except OSError:
                value = None
            self.inbox.put(value)
            if not isinstance(value, dict):
                return

    def _writes(self):
        while True:
            text, done = self.outbox.get()
            if text is None:
                break
            try:
                self.process.stdin.write(text)
                self.process.stdin.flush()
            except (OSError, ValueError):
                pass      # it ended: seen where its process is looked at
            done.set()

    def _say(self, value):
        done = threading.Event()
        try:
            self.outbox.put((pipe.line(value), done), timeout=ANSWER)
        except lines.Full:
            raise self._silent() from None
        until = time.monotonic() + ANSWER
        while not done.wait(LOOK):
            if self.stopped():
                return
            if time.monotonic() > until:
                raise self._silent()

    def _silent(self):
        self.broken = Broken('it does not read what it is told')
        return self.broken

    def stopped(self):
        return self._stop() or self.process is not None and self.process.poll() is not None

    def close(self):
        """The run is over, its process gone."""
        try:
            self.outbox.put_nowait((None, None))
        except lines.Full:
            pass
        for end in (self.process.stdin, self.process.stdout) if self.process is not None else ():
            try:
                end.close()
            except (OSError, ValueError):
                pass
        shutil.rmtree(self.own, ignore_errors=True)

    # --- one question ---------------------------------------------------------------------------------------------------

    def turn(self, seconds):
        """Waits up to `seconds` for a question and answers it. False: the node says no more. Broken: what it said is not a question."""
        if self.broken is not None:
            raise Broken(str(self.broken))
        try:
            asked = self.inbox.get(timeout=seconds)
        except lines.Empty:
            return True
        if asked is None:
            return False
        if isinstance(asked, ValueError):
            raise Broken(str(asked))
        if 'step' in asked:
            return True      # an answer that came after its time was up
        number, do = asked.pop('id', None), asked.pop('do', None)
        if type(number) is not int or not isinstance(do, str) or do not in FIELDS:
            raise Broken('no such question')
        try:
            if set(asked) != set(FIELDS[do]):
                raise VideoError('bad_request', why='not the fields of ' + do)
            if self.stopped():
                raise pipe.Stopped
            answer = dict(id=number, ok=getattr(self, 'do_' + do)(number, **asked))
        except VideoError as error:
            answer = dict(id=number, error=error.code, more=_told(error.more))
        except MemoryError:
            answer = dict(id=number, error='ram_pressure')
        except Broken:
            raise
        except Exception as error:   # noqa: BLE001 - FreeVideo's own fault, said as such; the node may still end in order
            log.exception('A plugin asked for the video model')
            answer = dict(id=number, error='no_space' if ran_out(error) else 'engine_failed')
        self._say(answer)
        return True

    def do_about(self, number):
        if self.engine is None:
            return dict(can=False, why='video_model_not_here')
        return dict(can=False, why='not_here') if private() else self.engine.about()

    def _ready(self):
        if self.engine is None:
            raise VideoError('video_model_not_here')
        if private():      # it can be turned on while a node runs
            raise VideoError('private_on')

    def _source(self, value, first, count, seed):
        """The file a node named, once it is known to be one it may have read: its real path."""
        from .plugin_node_run import _network_path
        if not isinstance(value, str) or not 0 < len(value) <= PATH or '\0' in value or '://' in value or _network_path(value, (self.run, self.run.resolve())):
            raise VideoError('bad_request', why='source is not a file of this run')
        if type(first) is not int or first < 0 or count is not None and (type(count) is not int or count < 1) or type(seed) is not int or not 0 <= seed < 1 << 64:
            raise VideoError('bad_request', why='first, count and seed are whole numbers')
        path = os.path.realpath(value)
        inside = Path(path).is_relative_to(os.path.realpath(self.out))
        try:
            if path not in self.files and not inside or not stat.S_ISREG(os.stat(path).st_mode):
                raise VideoError('bad_request', why='source is not a file of this run')
        except OSError:
            raise VideoError('bad_request', why='source is not a file of this run') from None
        return path

    def _video(self, path):
        """That it is a video in one file, not a list of others; or the arrays of one."""
        if path.endswith('.safetensors'):
            import numpy
            from safetensors import safe_open
            try:
                with open(path, 'rb') as file:
                    if int.from_bytes(file.read(8), 'little') > HEADER:
                        raise ValueError
                with safe_open(path, framework='numpy') as arrays:
                    if list(arrays.keys()) != ['frames']:
                        raise ValueError
                    one = arrays.get_slice('frames')
                    shape = one.get_shape()
                    if one.get_dtype() != 'U8' or len(shape) != 4 or shape[3] != 3 or not numpy.prod(shape):
                        raise ValueError
            except Exception:   # noqa: BLE001
                raise VideoError('bad_state', array='frames', wanted='uint8 [frames, height, width, 3]') from None
            return
        from .plugin_upright import open_media
        try:
            with open_media(path) as found:
                if not found.streams.video:
                    raise VideoError('bad_request', why='source is not a video')
        except VideoError:
            raise
        except Exception:   # noqa: BLE001
            raise VideoError('bad_request', why='source is not a video') from None

    def _name(self, value, taken=False):
        if not isinstance(value, str) or not NAME.fullmatch(value):
            raise VideoError('bad_request', why='not the name of a file')
        path = self.shared / value
        if taken and os.path.lexists(path):
            raise VideoError('bad_request', why='that name is taken')
        return path

    def _room(self, needs):
        self.own.mkdir(exist_ok=True)
        if shutil.disk_usage(self.own).free < needs:
            raise VideoError('no_space')

    def _say_progress(self, number):
        last = [0.]

        def say(fraction):
            if not finite(fraction) or time.monotonic() - last[0] < .5:
                return
            last[0] = time.monotonic()
            self._progress(fraction)
            self._say(dict(id=number, at=round(max(0., min(1., float(fraction))), 4)))
        return say

    def do_open(self, number, source, first, count, seed, into):
        self._ready()
        path = self._source(source, first, count, seed)
        key = _known(path, first, count)
        self._video(path)
        target = self._name(into, taken=True)
        self._room(1 << 26)
        made = self.own / 'open.safetensors'
        try:
            grid = self.engine.open(path, first=first, count=count, seed=seed, into=made, stopped=self.stopped, progress=self._say_progress(number))
            self.grids[key] = _whole(made)
            os.replace(made, target)
        finally:
            made.unlink(missing_ok=True)
        return grid

    def do_generate(self, number, source, first, count, seed, state, prompt, start, was, words, each, into):
        self._ready()
        path = self._source(source, first, count, seed)
        whole = self.grids.get(_known(path, first, count))
        if whole is None:
            raise VideoError('bad_request', why='open the video first; one that changed since is another')
        if not isinstance(prompt, str) or len(prompt) > TEXT or was is not None and (not isinstance(was, str) or not was.strip()) \
                or type(each) is not bool or not finite(start) or not 0 < start <= 1:
            raise VideoError('bad_request', why='prompt and was are text, start is above 0 and at most 1')
        words = _words(words, prompt)
        given, target = self._name(state), self._name(into, taken=True)
        self._room(1 << 28)
        self.drawn += 1
        folder = self.own / ('draw-%d' % self.drawn)
        folder.mkdir()
        try:
            areas = tuple(dict.fromkeys(row['area'] for row in words if row['area']))
            arrays = checked(given, folder / 'state.safetensors', whole, must=('signal', 'area'), may=('noise', 'redraw'), words=areas)
            given.unlink(missing_ok=True)      # what is drawn from is the engine's copy from here on
            if not arrays['area'].any():
                raise VideoError('no_area')
            if was is not None and ('noise' in arrays or 'redraw' in arrays):
                raise VideoError('bad_request', why='was goes without noise and redraw')
            del arrays
            made = folder / 'made'
            made.mkdir()
            answer = self.engine.generate(path, folder / 'state.safetensors', first=first, count=count, seed=seed, prompt=prompt, start=float(start), was=was,
                                          words=words, each=self._each(number, whole, folder) if each else None, into=made, stopped=self.stopped,
                                          progress=self._say_progress(number))
            os.replace(made, target)
            # It can be gone on from: the whole video with that part changed, or, of a video given as pictures, those pictures.
            film, now = target / 'film.mp4', _whole(target / 'state.safetensors')
            self.grids[_known(film, *((0, None) if path.endswith('.safetensors') else (first, count)))] = now
            steps = (answer.get('settings') or {}).get('steps')
            self.settings = dict(seed=seed, **(dict(steps=steps) if type(steps) is int else {}))
            return answer
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def _each(self, number, whole, folder):
        """each(left, path) for the engine: asks the node, and gives the checked copy of what it changed, or None."""
        count = [0]

        def look(left_over, path):
            count[0] += 1
            here, name = count[0], 'step-%d.safetensors' % count[0]
            shutil.copyfile(path, self.shared / name)
            self._say(dict(id=number, step=here, left=float(left_over), state=name))
            until = time.monotonic() + STEP
            try:
                while True:
                    if self.stopped():
                        raise pipe.Stopped if self._stop() else VideoError('step_lost')
                    if time.monotonic() > until:
                        raise VideoError('step_too_long', seconds=STEP)
                    try:
                        told = self.inbox.get(timeout=LOOK)
                    except lines.Empty:
                        continue
                    if told is None:
                        raise VideoError('step_lost')
                    if isinstance(told, ValueError):
                        raise Broken(str(told))
                    if told.get('id') == number and told.get('step') == here:
                        break
                    if 'do' in told:
                        raise Broken('a question while a step is looked at')
                if told.get('failed') is True:
                    raise VideoError('step_failed')
                if set(told) != {'id', 'step', 'state'}:
                    raise VideoError('bad_request', why='not the fields of a step')
                if told['state'] is None:
                    return None
                given, kept = self._name(told['state']), folder / ('looked-%d.safetensors' % here)
                checked(given, kept, whole, must=('picture',), may=('noise', 'area'))
                given.unlink(missing_ok=True)
                return kept
            finally:
                (self.shared / name).unlink(missing_ok=True)
        return look

    # --- the plugin's own function with the card -------------------------------------------------------------------------

    def do_card(self, number, call):
        folder = self._name(call)
        if folder.is_symlink() or not folder.is_dir():
            raise VideoError('bad_request', why='no such call')
        why = self._on_card(number, self.start, folder)
        if not (folder / 'answer').is_file():
            raise VideoError(why or 'card_failed')

    def _on_card(self, number, start, folder, look=None):
        """Runs `start(folder, mark)` with the graphics card, until it and all it started are gone: why it ended without what it was asked for,
        or None. `look()` is called as long as it runs."""
        lease = self.lease(self.stopped)
        if lease is None:
            raise pipe.Stopped
        mark, process, gone = '%s-%d' % (self.run.name, number), None, True
        try:
            if self.stopped():
                raise pipe.Stopped
            process, why = start(folder, mark)
            gone = False
            while not self.stopped() and not _over(process, LOOK):
                if look is not None:
                    look()
            code = process.returncode
            gone = ended(process, mark)
            if self.stopped():
                raise pipe.Stopped
            if not gone:
                raise VideoError('engine_failed')
            return why(code)
        finally:
            if gone:
                lease.close()
            else:      # something of it goes on with the card in its hands: nobody is given it until that ends
                log.warning('What a plugin started on the graphics card does not end; the card stays taken until it does')
                threading.Thread(target=_release, args=(lease, process, mark), daemon=True, name='plugin-card').start()


    def do_follow(self, number, source, shape, frame, points, into):
        """Where what a person clicked is in every picture of the raw ones the run laid down: True, or False where the model for it is not here."""
        from .plugin_edit import SHAPES
        from .plugin_follow_run import record
        whole = lambda value, least, most: type(value) is int and least <= value < most      # noqa: E731
        if not isinstance(shape, list) or len(shape) != 3 or not all(whole(one, 1, 1 << 24) for one in shape) or not whole(frame, 0, shape[0]) \
                or not isinstance(points, list) or not 0 < len(points) <= SHAPES \
                or not all(isinstance(one, list) and len(one) == 3 and finite(one[0]) and finite(one[1]) and type(one[2]) is int for one in points) \
                or not all(one[2] in (0, 1) for one in points[2 if [one[2] for one in points[:2]] == [2, 3] else 0:]):      # a box is its two corners, 2 and 3, and comes first
            raise VideoError('bad_request', why='not places in pictures')
        path, (count, height, width) = self._source(source, 0, None, 0), shape
        if not Path(path).is_relative_to(os.path.realpath(self.out)) or os.path.getsize(path) != count * height * width * 3:
            raise VideoError('bad_request', why='source is not the pictures')
        target, size = self._name(into, taken=True), count * record(height, width)
        self._room(size + (1 << 26))
        self.followed += 1
        folder = self.own / ('follow-%d' % self.followed)
        folder.mkdir()
        say = self._say_progress(number)

        def look():
            try:
                say(BEGINS * os.path.getsize(folder / 'masks.part') / size)
            except OSError:
                pass      # it has not begun
        try:
            (folder / 'ask.json').write_text(json.dumps(dict(source=path, shape=shape, frame=frame, points=points)), encoding='utf-8')
            why = self._on_card(number, self.follow, folder, look)
            if (folder / 'missing').is_file():
                return False
            if not (folder / 'masks').is_file():
                raise VideoError(why or ('no_space' if shutil.disk_usage(self.own).free < 1 << 26 else 'engine_failed'))
            os.replace(folder / 'masks', target)
            return True
        finally:
            shutil.rmtree(folder, ignore_errors=True)


def _over(process, seconds):
    """Whether a process has ended, waited for that long. On Windows the job that holds what it started is still open then (ended)."""
    import subprocess
    try:
        subprocess.Popen.wait(process, seconds)
        return True
    except subprocess.TimeoutExpired:
        return False


def _release(lease, process, mark):
    while True:
        try:
            if ended(process, mark):
                break
        except Exception as error:      # noqa: BLE001 - it could not be told this time: asked again, or the card would never be free
            log.warning('Whether a plugin has left the graphics card is not known yet (%s)', type(error).__name__)
        time.sleep(1)
    lease.close()


def _told(more):
    """What of an error is written to the node: a few short words and numbers."""
    return {str(name)[:20]: value if finite(value) or value is None else str(value)[:200] for name, value in list(more.items())[:6] if name not in ('code', 'self')}


def _words(rows, prompt):
    """The words a node wants looked at more or less: [{text, strength, area, until}], `area` the name of an array of the state or None,
    `until` the noise left at which it ends, 0 where it does not."""
    if not isinstance(rows, list):
        raise VideoError('bad_request', why='words is a list')
    out = []
    for row in rows:
        if not isinstance(row, dict) or not {'text', 'strength'} <= set(row) <= {'text', 'strength', 'area', 'until'}:
            raise VideoError('bad_request', why='a word has text and strength, and may have area and until')
        text, strength, area, until = row['text'], row['strength'], row.get('area'), row.get('until')
        if not isinstance(text, str) or not text.strip() or not finite(strength) or strength < 0 or until is not None and (not finite(until) or not 0 <= until <= 1) \
                or area is not None and (not isinstance(area, str) or not WORDS.fullmatch(area)):
            raise VideoError('bad_request', why='strength is 0 or more, until from 0 to 1')
        if not places(text, prompt):
            raise VideoError('word_not_in_prompt', word=text)
        out.append(dict(text=text, strength=float(strength), area=area, until=0. if until is None else float(until)))
    return out
