"""The queue a plugin's media or graphics-card node runs in.

A node that takes a picture, a video or sound, or that uses the graphics card, does not run on the request: the page
queues it here and asks how it is going.

- submit(plugin, node, inputs, source=None) -> a job id. `inputs` is {port: value}; a media port's value is a reference
  to a work in the library (``work:<date>/<id>`` a saved video, ``image:<name>`` a saved picture), resolved here to the
  file; a value port's value is the value. `source` is the work the card was made from, kept with the new work.
- get(job) -> {state: queued|running|done|failed|stopped, progress: 0..1|None, position, outputs, error}; `outputs`
  is {port: value}, a media output as ``work:<id>`` (a new work: the file is moved into the library with the plugin's
  id and the source work noted beside it) or, for a kind the library has no place for (sound, an animated picture),
  ``file:<path under the output folder>``.
- held() -> [{job, held}]: what the page that queued a job said it was for (which work, which card), so that any browser
  opened later shows it and can stop it. take(job) is true once, for the one page that then puts what was made in place.
- stop(job). A job from before an engine restart is answered failed with `interrupted`; one that finished is still answered.

One job runs at a time, in order, so graphics-card nodes never run together; before a node that uses the card the queue
takes the engine's lease (engine.lock), the one a video and a picture take, and waits for it while the job stays
queued. The models the node declares (plugin_models) are fetched before that, so nothing waits for a download. The node runs in a process of its own (plugin_node_run), so a plugin that crashes or runs out of memory leaves
the queue and the engine alone: the job fails with one answer and the next one starts.

A node that borrows the video model (video_model) runs without the card, and asks for what needs it over a pipe (plugin_video_desk): the
card is taken for one drawing, or one function of its own, at a time.
"""
import contextlib
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

from . import plugin_environment, plugin_host as host, processes
from .disk_space import ran_out
from .engine_exit import code_text, oom_kills, out_of_memory
from .exit_diagnostics import exit_reading, stderr_kinds
from .file_ops import in_use
from .keep_awake import awake_for
from .plugin_node_inputs import Refused, gather
from .plugin_refuse import CAUSE, CODE as REFUSED, NEXT, shown

JOB = re.compile(r'p-[0-9a-f]{32}')
WORK = re.compile(r'\d{4}-\d{2}-\d{2}/[0-9a-f]{32}')
IMAGE = re.compile(r'(?:freevideo-image/)?[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.(?:png|jpg|jpeg)')
KEPT = 50           # finished jobs the queue still answers for
WAITING = 20        # jobs waiting at once
HELD = 65536        # bytes of what a page says its job is for, in UTF-8: the page counts three for a letter
HELD_DAY = 86400    # seconds it is told to a page opened later
NO_ROOM = 1 << 20      # bytes free, under which a disk is full
SAID = 4000       # of what a failed run printed, its last bytes that go in the log
log = logging.getLogger(__name__)
TITLE = 200         # letters of a new work's name
NAME = re.compile(r'[A-Za-z0-9_-]{1,64}')
FILES = 'plugin-files'
LISTEN = 5      # seconds between two looks at whether a running node said how far it is
HELD_MOVE, HELD_COPY = 3, 30      # seconds in all a run's files are waited for while another program has one open: to move it, then to copy it
QUIET = 10      # minutes without progress after which a run is said to stand still
ERRORS = ('plugin_failed', 'host_failed', 'out_of_memory', 'ram_pressure', 'bad_value', 'not_found', 'stopped', 'plugin_off', 'plugin_paused', 'plugin_withdrawn', 'plugin_gone', 'plugin_here_only', 'plugin_use_here_first', 'plugin_model_here_first', 'no_sound', 'not_media',
          'missing_input', 'no_area', 'find_none', 'find_several', 'find_unanswered', 'find_no_model', 'agent_off', 'agent_away', 'agent_busy', 'agent_late', 'agent_declined', 'wrong_kind', 'mask_size', 'too_many', 'too_many_pixels', REFUSED,
          'no_space', 'download_failed', 'packages_offline', 'not_here', 'plugin_model_missing', 'plugin_packages')   # host_failed: the engine's own problem, not the plugin's
PICTURES = ('.png', '.jpg', '.jpeg')
ANIMATED = ('.gif', '.webp')      # a picture of the library too: it plays there


class Busy(Exception):
    """The queue holds as many jobs as it takes."""


class Off(Exception):
    """The plugin does not run, so trying again does nothing; its one argument says why (plugin_host.why_not)."""


class _Stopped(Exception):
    """The person stopped the run while what it made was being put in place."""


def _output_root():
    from .editor_export import _output_root as root
    return root()


def _lease_path():
    try:
        from .image_gen.service import get_service
        root, _ = get_service().installation()
        return Path(root) / 'engine.lock'
    except Exception:   # noqa: BLE001 - without an image service the engine's own default is the same file
        return None


def _takes(port_type, path):
    """Whether a port of `port_type` takes the file at `path`: one of its own kind, and for sound also a video, whose sound
    track the run takes out (plugin_node_run)."""
    from .canvas_objects import INPUT_KINDS
    kind = INPUT_KINDS.get(path.suffix.lower()[1:])
    return kind == port_type or (port_type == 'audio' and kind == 'video') or (port_type == 'mask' and kind == 'image')


def _resolve(port, value):
    """The file a media port's reference names. ValueError('wrong_kind') for a file of another kind, ValueError('bad_value')
    for anything else."""
    if not isinstance(value, str) or ':' not in value:
        raise ValueError('bad_value')
    kind, _, name = value.partition(':')
    try:
        if kind == 'work' and WORK.fullmatch(name):
            from .comfy_library import _video
            path = _video(_output_root(), name)
        elif kind == 'image' and IMAGE.fullmatch(name):
            from .image_gen.service import get_service
            path = Path(get_service().media_path(name if '/' in name else 'freevideo-image/' + name))
        elif kind == 'input':
            # A video, a picture or a sound the person brought onto the canvas (or cropped there): in the input folder, by
            # the same rules as a picked file.
            from .canvas_objects import INPUT_KINDS
            path = Path(_resolve_input(value, dict(accept=['.' + suffix for suffix in INPUT_KINDS])))
        else:
            raise ValueError('bad_value')
    except (OSError, ValueError, AttributeError, KeyError):
        raise ValueError('bad_value') from None
    if path is None or not path.is_file():
        raise ValueError('bad_value')
    if not _takes(port['type'], path):
        raise ValueError('wrong_kind')
    return str(path)


def _part(value):
    """The file of a part in the edit view, which names it as it does for a redraw (comfy_continuation.resolve_continue_from)."""
    from .comfy_continuation import resolve_continue_from
    from .image_gen.service import get_service
    return resolve_continue_from(value, _output_root(), get_service().input_directory())


def _resolve_input(value, port):
    """The file a file port's `input:<path>` names: one the person picked, uploaded to the input folder. Nothing else is
    taken as a path (a path typed or sent by a page could name any file of this computer)."""
    if not isinstance(value, str) or not value.startswith('input:') or '\x00' in value:
        raise ValueError('bad_value')
    relative = value[6:]
    try:
        from .image_gen.service import get_service
        directory = Path(get_service().input_directory()).resolve()
        path = directory / relative
        parts = Path(relative).parts
        if not relative or Path(relative).is_absolute() or '..' in parts or '\\' in relative or ':' in relative \
                or path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(directory):
            raise ValueError('bad_value')
    except (OSError, ValueError, AttributeError):
        raise ValueError('bad_value') from None
    if path.suffix.lower() not in port.get('accept', ()):
        raise ValueError('bad_value')
    return str(path)


def file_mark(value):
    """What the file an `input:<path>` names is by its size and when it was written, or None: another one put in its place, under
    the same name, has another."""
    try:
        found = os.stat(_resolve_input(value, dict(accept=(Path(value).suffix.lower(),))))
    except (OSError, ValueError, TypeError):
        return None
    return '%d.%d' % (found.st_size, found.st_mtime_ns)


def _opens(path):
    """Whether this is a picture the library can show, whatever its name says."""
    from .picture_open import open_stored
    try:
        with open_stored(path) as image:
            image.load()
            return image.format in ('PNG', 'JPEG', 'GIF', 'WEBP')
    except Exception:   # noqa: BLE001 - a file it cannot read, or one far too large
        return False


def _probe(path):
    from .plugin_upright import open_media
    with open_media(path) as container:
        stream = container.streams.video[0]
        rate = float(stream.average_rate or 24)
        seconds = float(container.duration) / 1e6 if container.duration else float(stream.frames or 0) / rate
        frames = int(stream.frames or round(seconds * rate))
        return dict(width=stream.width, height=stream.height, frames=frames, fps=round(rate, 3), seconds=round(seconds, 3))


def _while_held(job, seconds, act, source, target):
    """`act` on a file a node made, tried again while a scanner or an indexer on Windows has it open. The seconds are counted for the whole
    run, which may hold the graphics card meanwhile; Stop ends the wait."""
    pause = .1
    while True:
        try:
            return act(source, target)
        except OSError as error:
            if not in_use(error) or job.get('waited', 0) >= seconds:
                raise
        if job['stop'].wait(pause):
            raise _Stopped
        job['waited'] = job.get('waited', 0) + pause
        pause = min(1, pause * 2)


def _move(job, source, target):
    """Out of the run folder to where it stays. One that cannot be renamed (in use, or another disk) is copied; the copy is what counts, a
    source that cannot be deleted yet goes with its run folder."""
    try:
        _while_held(job, HELD_MOVE, os.rename, source, target)
    except OSError:
        _while_held(job, HELD_COPY, shutil.copyfile, source, target)
        with contextlib.suppress(OSError):
            os.unlink(source)


def _write_json(path, value):
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(value), encoding='utf-8')
    os.replace(temporary, path)


def _told(row, names=None):
    """What of a failure is kept and told to the page: the input's name, the item's place, the bound passed, the two sizes
    of a mask that does not fit its picture, and what the node itself says is wrong (plugin_refuse). A run's own
    result file is the plugin's to write, so nothing else passes; `names` are the node's inputs."""
    row = row if isinstance(row, dict) else {}
    out = {key: row[key] for key in ('index', 'limit') if type(row.get(key)) in (int, float) and 0 <= row[key] < float('inf')}
    for key in ('mask', 'image'):
        pair = row.get(key)
        if isinstance(pair, list) and len(pair) == 2 and all(type(side) is int and 0 <= side < 1 << 31 for side in pair):
            out[key] = pair
    from .plugin_finds import boxes
    places = boxes(row.get('boxes'))
    if places and type(row.get('at')) in (int, float) and 0 <= row['at'] < float('inf'):      # of several things, where each is and when
        out.update(at=row['at'], boxes=places)
    port = row.get('port')
    if isinstance(port, str) and (NAME.fullmatch(port) if names is None else port in names):
        out['port'] = port
    for key, most in (('said', CAUSE), ('said_next', NEXT)):
        words = shown(row.get(key), most)
        if words:
            out[key] = words
    return out or None


def _found(rows):
    """Places found by words, as they were kept in the file of the jobs."""
    from .plugin_finds import boxes
    rows = rows if isinstance(rows, dict) else {}
    return {name: dict(at=row['at'], boxes=boxes(row.get('boxes'))) for name, row in rows.items()
            if NAME.fullmatch(name) and isinstance(row, dict) and type(row.get('at')) in (int, float) and boxes(row.get('boxes'))} or None


def _end_process(process):
    """Ends a run's process and all it started, without waiting for it: killing the process alone would end only the one that
    watches over the plugin's."""
    if os.name == 'nt':
        process.kill()      # its whole job
    else:
        threading.Thread(target=processes.stop, args=(process,), daemon=True, name='plugin-node-stop').start()


def _no_room(folder):
    """Whether a run that left no answer had no room to write one."""
    try:
        return shutil.disk_usage(folder).free < NO_ROOM
    except OSError:
        return False


GIVEN = 65536       # bytes of what an edit was asked with, kept in its work's record: it can be set up once more from there
AGAIN = 999


def _given(inputs):
    """What an edit was asked with, as the page sent it; None where it is too long to keep or no plain data."""
    try:
        text = json.dumps(inputs, ensure_ascii=False, allow_nan=False)
        return json.loads(text) if len(text.encode('utf-8', 'surrogatepass')) <= GIVEN else None
    except (TypeError, ValueError):
        return None


def moved_on(node, values, again):
    """The values of a run that makes the same thing another way: its seed moved on, round within what the input allows."""
    port = next((row for row in node['inputs'] if row['name'] == 'seed' and row['type'] == 'number'), None)
    seed = values.get('seed', (port or {}).get('default'))
    if not again or port is None or type(seed) not in (int, float) or seed != int(seed):
        return values
    least, most = int(port.get('min', 0)), int(port.get('max', 2 ** 31 - 1))
    return dict(values, seed=least + (int(seed) - least + again) % max(1, most - least + 1))


class Queue:
    def __init__(self, *, root=None, python=None, clock=time.monotonic):
        self.root = root            # the output folder; the engine's when None
        self.python = python         # the interpreter a node runs in; the engine's own unified environment when None
        self.clock = clock
        self.lock = threading.Lock()
        self.jobs = {}
        self.pending = []
        self.worker = None
        self.loaded = False
        self.fetching = set()       # the jobs whose models are being fetched just now

    # --- the page's calls -------------------------------------------------------------------------------------------

    # A job is kept in memory and in a small file beside the outputs, so that after the engine restarts the page still
    # gets an answer for it: a job that was waiting or running is answered `interrupted` (the page says "interrupted, try again").

    def _file(self):
        return Path(_output_root() if self.root is None else self.root) / FILES / '.jobs.json'

    def _load(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            rows = json.loads(self._file().read_text(encoding='utf-8'))
        except (OSError, ValueError):
            rows = {}
        from .plugin_ask import OWN, answers
        for identity, row in (rows.items() if isinstance(rows, dict) else ()):
            if not (JOB.fullmatch(identity) and isinstance(row, dict) and row.get('state') in ('queued', 'running', 'done', 'failed', 'stopped')):
                continue
            state = row['state']
            self.jobs[identity] = dict(id=identity, state='failed' if state in ('queued', 'running') else state,
                                       outputs=row.get('outputs'),
                                       error='interrupted' if state in ('queued', 'running') else row.get('error'),
                                       told=_told(row.get('told')), found=_found(row.get('found')), answer=answers(row.get('answer'), OWN), stop=threading.Event(), process=None, folder=None, plugin='', node='', gpu=False,
                                       held=row['held'] if isinstance(row.get('held'), dict) else None,
                                       at=row['at'] if isinstance(row.get('at'), (int, float)) else 0)
        shutil.rmtree(self._file().parent / '.running', ignore_errors=True)

    def _save(self):
        rows = {key: dict(state=job['state'], outputs=job['outputs'], error=job['error'],
                          **(dict(told=job['told']) if job.get('told') else {}), **(dict(answer=job['answer']) if job.get('answer') else {}), **(dict(found=job['found']) if job.get('found') else {}),
                          **(dict(held=job['held'], at=job['at']) if job.get('held') else {}))
                for key, job in self.jobs.items() if job['state'] in ('queued', 'running', 'done', 'failed', 'stopped')}
        try:
            self._file().parent.mkdir(parents=True, exist_ok=True)
            _write_json(self._file(), rows)
        except OSError:
            pass

    def submit(self, plugin_id, node_name, inputs, source=None, title=None, held=None, canvas=False, person=False, away=None, fetch=True, again=0, answer=None, agent=None):
        """`title`: what the page calls the new work ("<the original's name> · <the node's>", in its language). `held`: what the
        job is for, as the page says it back to itself (held()); one too long to keep is not kept, and the job runs. `canvas`:
        it runs for a canvas card (agent/plugin_jobs alone says so), so its sounds are kept where the canvas plays them.
        `person`: the person asked for it on this computer; once it is made, this version has run here (plugin_host.ran_here).
        `away`: another device asked for it, with {input: file_mark} of the files it was let run with: asked again as it starts.
        `fetch` False: a run an assistant or another device asked for, which ends instead of downloading a model or installing packages.
        `again`: how often the person asked for another way of the same thing, for a node that says it has one.
        `answer`: the last run's answer with the person's own description in it (node `described`), in the first of two; nothing is asked then.
        `agent`: {canvas, id, title} of the card the person's own agent is linked to: it is asked what the run asks (agent_ask)."""
        with self.lock:
            self._load()
        plugin_id = host.plugin_id(plugin_id)
        node = self._node(plugin_id, node_name)
        if node is None:
            why = host.why_not(plugin_id)
            raise Off(why) if why else LookupError(node_name)
        if source is not None and not (isinstance(source, str) and source.startswith(('work:', 'image:'))):
            raise ValueError('bad_value')
        if title is not None and not isinstance(title, str):
            raise ValueError('bad_value')
        if held is not None and not isinstance(held, dict):
            raise ValueError('bad_value')
        if held is not None and len(json.dumps(held, ensure_ascii=False).encode('utf-8', 'surrogatepass')) > HELD:
            held = None
        if type(again) is not int or not 0 <= again <= AGAIN or again and not node.get('again'):
            raise ValueError('bad_value')
        if answer is not None:
            from . import plugin_ask
            answer = plugin_ask.own_answer(answer, node['described']) if node.get('described') else None
            if answer is None:
                raise ValueError('bad_value')
        files = moved_on(node, gather(node, inputs, agent is not None), again)
        identity = 'p-' + uuid.uuid4().hex
        job = dict(id=identity, plugin=plugin_id, node=node_name, values=files, source=source, title=(title or '').strip()[:TITLE] or None, gpu=bool(node['gpu']),
                   state='queued', outputs=None, error=None, stop=threading.Event(), process=None, folder=None,
                   created=self.clock(), held=held or None, at=time.time(), canvas=bool(canvas), person=bool(person), fetch=bool(fetch), again=again, answer=answer, own=answer is not None, described=bool(node.get('described')),
                   agent=agent, given=_given(inputs) if node.get('kind') == 'video-edit' else None,
                   films={files[port['name']]: inputs[port['name']][5:] for port in node['inputs'] if port['type'] == 'video' and isinstance(files.get(port['name']), str)
                          and str(inputs.get(port['name'])).startswith('work:')} if node.get('video_model') is not None or node.get('ask') else {},
                   away=None if away is None else {name: (inputs.get(name), mark) for name, mark in away.items()})
        with self.lock:
            if len(self.pending) >= WAITING:
                raise Busy()
            self.jobs[identity] = job
            self.pending.append(identity)
            self._trim()
            self._save()
            if self.worker is None or not self.worker.is_alive():
                self.worker = threading.Thread(target=awake_for('plugin', self._run), name='freevideo-plugin-nodes', daemon=True)
                self.worker.start()
        return identity

    def get(self, identity):
        if not isinstance(identity, str) or not JOB.fullmatch(identity):
            raise LookupError(identity)
        with self.lock:
            self._load()
            job = self.jobs.get(identity)
            if job is None:
                raise LookupError(identity)
            view = dict(state=job['state'], progress=None)
            if job.get('found'):
                view['found'] = job['found']     # {input: {at, boxes}}: what the words were found to mean
            if job['state'] == 'queued':
                # the running job is the first of the line: a waiting one is the place after it
                view['position'] = self.pending.index(identity) + (0 if self._running() else 1)
                if job.get('agent_asked'):
                    view['agent'] = dict(job['agent_asked'])       # {name, state}: waiting, or working
                if job.get('finding'):
                    view['stage'] = 'find'       # the place to change, by what was written
                elif job.get('asking'):
                    view['stage'] = 'words'      # its words are being put into English: a question of its own, before its turn on the card
            elif job['state'] == 'running':
                view['progress'] = self._progress(job)
                if job.get('take', 1) > 1:
                    from .plugin_look import TAKES
                    view.update(take=job['take'], takes=TAKES)   # made another way, as the assistant found the one before wanting
                quiet = self._quiet(job)
                if quiet:
                    view['quiet'] = quiet        # minutes without a sign of progress: the page says so, beside Stop
                if job.get('agent_asked'):
                    view['agent'] = dict(job['agent_asked'])
                if job.get('looking') or job.get('asking'):      # at what was made, or for a further take
                    view.update(stage='look' if job.get('looking') else 'words', progress=None)
                elif job.get('preparing'):
                    view['stage'] = 'packages'   # its packages may be installing (first use); the card is not taken yet
                else:
                    stage = self._stage(job)
                    if stage:
                        view['stage'] = stage    # "model": it is fetching its model (first use), and the tile says so; "given": a video is being made ready for it
            elif job['state'] == 'done':
                view.update(progress=1.0, outputs=job['outputs'])
                if job.get('looked'):
                    view['looked'] = dict(job['looked'])     # {good, takes}: what the assistant said to the one that is kept
                if job.get('question') or job.get('answer'):
                    view['asked'] = dict(question=job.get('question'), answer=job.get('answer'))
                if job.get('unasked'):
                    view['unasked'] = True       # its question had nobody to answer it: no assistant, and no prompt model here
                if job.get('as_written'):
                    view['as_written'] = dict(job['as_written'])     # {input: why it is not in English}
                files = self._files(job['outputs'])
                if files:
                    view['files'] = files
            else:
                view['error'] = job['error']
                view.update(job.get('told') or {})
            return view

    def holder(self):
        """{run, plugin, node} (and quiet, _quiet) of the run that is working on the graphics card, else None: stopping one that still
        waits for its own turn would not let anything start sooner."""
        with self.lock:
            key, job = next(((key, job) for key, job in self.jobs.items() if job.get('card') and job['state'] == 'running'), (None, None))
            if key is None:
                return None
            quiet = self._quiet(job)
            return dict(run=key, plugin=job['plugin'], node=job['node'], **(dict(quiet=quiet) if quiet else {}))

    def on_card(self):
        """Whether a run has the graphics card or waits for the engine to let go of it. FreeVideo's own tasks take no turn
        then: a video waits for the engine's lease half a minute only, and a node can take longer."""
        with self.lock:
            return any(job.get('card') and job['state'] in ('queued', 'running') for job in self.jobs.values())

    def held(self):
        """The jobs a page said something of and none has taken, within a day, in the order they were asked for."""
        with self.lock:
            self._load()
            return [dict(job=key, held=job['held']) for key, job in self.jobs.items()
                    if job.get('held') and abs(time.time() - job['at']) < HELD_DAY]

    def take(self, identity):
        """True for the first page that asks once the job has ended: that one puts what it made in place."""
        if not isinstance(identity, str) or not JOB.fullmatch(identity):
            raise LookupError(identity)
        with self.lock:
            self._load()
            job = self.jobs.get(identity)
            if job is None:
                raise LookupError(identity)
            if not job.get('held') or job['state'] in ('queued', 'running'):
                return False
            job['held'] = None
            self._save()
            return True

    def stop(self, identity, why=None):
        """`why`: the code it ends with where nobody asked for it to stop (its plugin was taken back)."""
        if not isinstance(identity, str) or not JOB.fullmatch(identity):
            raise LookupError(identity)
        with self.lock:
            self._load()
            job = self.jobs.get(identity)
            if job is None:
                raise LookupError(identity)
            if job['state'] in ('done', 'failed', 'stopped'):
                return
            job['why'] = why
            job['stop'].set()
            if job['state'] == 'queued':
                self.pending.remove(identity)
                job['state'], job['error'] = ('failed', why) if why else ('stopped', 'stopped')
                self._save()
            process = job['process']
        if process is not None and process.poll() is None:
            _end_process(process)

    def stop_plugins(self, stopped):
        """Stops every waiting and running job of a plugin `stopped(id)` names (plugin_stop.enforce)."""
        with self.lock:
            found = [(key, job['plugin']) for key, job in self.jobs.items() if job['state'] in ('queued', 'running')]
        for identity, plugin_id in found:
            if stopped(plugin_id):
                self.stop(identity, why=host.why_not(plugin_id) if host.why_not(plugin_id) == 'plugin_withdrawn' else 'plugin_paused')

    def stop_fetching(self, plugin_id):
        """Its plugin is being uninstalled: whether one of its jobs was fetching its models, which is stopped."""
        with self.lock:
            found = [key for key in self.fetching if self.jobs[key]['plugin'] == plugin_id]
        for identity in found:
            self.stop(identity)
        return bool(found)

    # --- inside ---------------------------------------------------------------------------------------------------

    def _files(self, outputs):
        """{port: {path, name, type, bytes}} for the outputs the library has no place for (`file:` values): the page shows the
        file, opens its folder and saves a copy. type: animation (gif, webp), audio, image or video, by the file's ending."""
        base = Path(_output_root() if self.root is None else self.root)
        rows = {}
        for port, value in (outputs or {}).items():
            if isinstance(value, str) and value.startswith('image:freevideo-image/') and value.endswith(ANIMATED):      # in the library, and still told
                from .image_gen.service import get_service
                path = Path(get_service().input_directory()) / 'freevideo-image' / Path(value).name
                if path.is_file():
                    rows[port] = dict(path=str(path), name=path.name, type='animation', bytes=path.stat().st_size)
                continue
            if isinstance(value, str) and value.startswith('file:' + FILES + '/'):
                path = (base / value[5:]).resolve()
                if not path.is_relative_to((base / FILES).resolve()):
                    continue
                kind = {'.gif': 'animation', '.webp': 'animation', '.wav': 'audio', '.mp3': 'audio', '.m4a': 'audio',
                        '.flac': 'audio', '.ogg': 'audio', '.png': 'image', '.jpg': 'image', '.mp4': 'video'}.get(path.suffix.lower(), 'file')
                try:
                    size = path.stat().st_size
                except OSError:
                    continue
                rows[port] = dict(path=str(path), name=path.name, type=kind, bytes=size)
        return rows

    @staticmethod
    def _node(plugin_id, name):
        loaded = host._loaded.get(plugin_id)
        return loaded.api.nodes.get(name) if loaded is not None else None

    def _running(self):
        return any(job['state'] == 'running' for job in self.jobs.values())

    def _trim(self):
        done = [key for key, job in self.jobs.items() if job['state'] in ('done', 'failed', 'stopped')]
        for job in map(self.jobs.get, done):      # a run folder still there had a file in use as the run ended
            if job['folder']:
                shutil.rmtree(job['folder'], ignore_errors=True)
                job['folder'] = job['folder'] if os.path.isdir(job['folder']) else None
        for key in done[:max(0, len(done) - KEPT)]:
            self.jobs.pop(key)

    @staticmethod
    def _progress(job):
        try:
            value = json.loads((Path(job['folder']) / 'out' / 'progress.json').read_text(encoding='utf-8'))
            if isinstance(value.get('fraction'), (int, float)):
                return max(0.0, min(1.0, float(value['fraction'])))
            if isinstance(value.get('total'), (int, float)) and value['total'] > 0:
                return max(0.0, min(1.0, float(value.get('done', 0)) / float(value['total'])))
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        return None

    @staticmethod
    def _quiet(job):
        """Whole minutes a node that runs has not said how far it is, once they are QUIET; else None. One that never said it, or that
        fetches its model or packages, is not said to stand still: nobody knows."""
        minutes = int(job.get('still', 0) // 60)
        return minutes if minutes >= QUIET else None

    @staticmethod
    def _listen(job, out):
        """Every LISTEN seconds of a node's run. Counted here, not read off a clock: a computer that slept, or whose clock was set, did
        not wait that long."""
        said = out / 'out' / 'progress.json'
        try:
            mark = said.stat().st_mtime_ns
            works = json.loads(said.read_text(encoding='utf-8')).get('stage') == 'plugin_node'
        except (OSError, ValueError, AttributeError):
            mark, works = None, False
        job['still'] = job.get('still', 0) + LISTEN if works and mark == job.get('heard') else 0
        job['heard'] = mark

    @staticmethod
    def _stage(job):
        try:
            value = json.loads((Path(job['folder']) / 'out' / 'progress.json').read_text(encoding='utf-8'))
            return dict(plugin_download='model', plugin_given='given').get(value.get('stage'))
        except (OSError, ValueError, AttributeError, TypeError):
            return None

    def _run(self):
        while True:
            with self.lock:
                if not self.pending:
                    self.worker = None
                    return
                job = self.jobs[self.pending[0]]
            try:
                self._one(job)
            except Exception as error:   # noqa: BLE001 - whatever went wrong here is this job's, never the queue's
                self._end(job, 'failed', error='no_space' if ran_out(error) else 'plugin_failed')
            with self.lock:
                if job['id'] in self.pending:
                    self.pending.remove(job['id'])

    def _end(self, job, state, *, outputs=None, error=None, told=None):
        best = job.pop('best', None)
        if best is not None and state != 'done':      # a further take failed or was stopped: the one that is made stays
            return self._finish(job, best)
        if state == 'stopped' and job.get('why'):
            state, error = 'failed', job['why']
        with self.lock:
            job.update(state=state, outputs=outputs, error=error, told=told)
            if job['id'] in self.pending:
                self.pending.remove(job['id'])
            self._save()
        if job['folder'] and state != 'done':
            shutil.rmtree(job['folder'], ignore_errors=True)

    def _one(self, job):
        lease = None
        try:
            if self._not_away(job) or not self._models(job):
                return
            self._english(job)
            # One that borrows the video model may use the card later on (context.on_card): what it needs is there before.
            node = self._node(job['plugin'], job['node']) or {}
            if (job['gpu'] or node.get('video_model') is not None) and not self._packages(job):
                return
            if not self._find(job):
                return
            while True:
                self._ask(job)      # the model has answered and is gone before the card is taken
                if job['gpu']:
                    lease = self._lease(job)
                    if lease is None:
                        return self._over(job)       # stopped while it waited
                if self._not_away(job):              # updated, turned off or a file changed meanwhile
                    return
                with self.lock:
                    stopped = job['stop'].is_set()
                    if not stopped:
                        job.update(state='running', began=job['began'] if job.get('take', 1) > 1 else self.clock())
                        self._save()
                if stopped:
                    return self._over(job)
                take = self._execute(job)
                if lease is not None:
                    lease.close()                    # nobody needs the card while it is looked at
                    lease = None
                    job['card'] = False
                if take is None or not self._another(job, take):
                    return
        finally:
            if lease is not None:
                lease.close()

    def _over(self, job):
        """Stopped before its process began: one that waited has ended already (stop), one between two takes ends here."""
        if job['state'] == 'running':
            self._end(job, 'stopped', error='stopped')

    def _looks(self, job, node):
        return bool(job.get('agent') is not None and node and node.get('look') and not job.get('own'))      # words the person wrote are made as they are

    def _another(self, job, take):
        """What was made, looked at by the assistant (plugin_look): True when it is to be made another way, else it has ended."""
        from . import plugin_look
        said = None
        with self.lock:
            job['looking'] = True
        try:
            agent = self._asker(job)
            if job.get('agent_asked'):       # it, and never the model on this computer: that one is not good enough at this
                from .image_gen.service import get_service
                said = plugin_look.judged(take['out'], agent, get_service().input_directory(), job['id'])
                if said is None and getattr(agent, 'why', None):
                    log.info('What plugin %s made was not looked at: the agent did not answer (%s)', job['plugin'], agent.why)
            else:
                log.info('What plugin %s made was not looked at: no agent is connected', job['plugin'])
        except Exception as error:   # noqa: BLE001 - not looked at, or the question taken back: the film is made
            log.info('What plugin %s made was not looked at (%s)', job['plugin'], type(error).__name__)
        finally:
            with self.lock:
                job.update(looking=False, agent_asked=None)
        number = job.get('take', 1)
        if said is None:        # nobody can say: the last one was made the way the one before called for
            job.pop('best', None)
            self._finish(job, take)
            return False
        take['looked'], best = dict(said, takes=number), job.get('best')
        if best is None or said['good'] or said['score'] > best['looked']['score']:
            best = take
        best['looked']['takes'] = number
        if said['good'] or number >= plugin_look.TAKES or job['stop'].is_set():
            job.pop('best', None)
            self._finish(job, best)
            return False
        node = take['node']
        with self.lock:
            job.update(best=best, take=number + 1, again=job.get('again', 0) + 1, values=moved_on(node, job['values'], 1),
                       answer=None, question=None)
        return True

    @staticmethod
    def _not_here(job, code):
        """What a run that may download nothing ends with: another device hears what has to be done here first."""
        return code if job.get('away') is None else dict(plugin_model_missing='plugin_model_here_first', plugin_packages='plugin_use_here_first').get(code, code)

    def _not_away(self, job):
        """Ends a job another device asked for and may not run any more; True when it did."""
        if job.get('away') is None or job['stop'].is_set():      # a stopped one ends as stopped
            return False
        from .canvas_nodes import away_refuses
        why = away_refuses(job['plugin'], job['node'])
        if why is None and any(file_mark(value) != mark for value, mark in job['away'].values()):
            why = 'plugin_use_here_first'
        if why:
            self._end(job, 'failed', error=why)
        return bool(why)

    def _models(self, job):
        """Fetches what the node's declared models still lack, the job running as "model" meanwhile; False when it ended here."""
        from . import follow_model, plugin_download, plugin_models as models, plugin_row_actions
        loaded = host._loaded.get(job['plugin'])
        wanted = models.for_node(loaded.api.models, job['node']) if loaded is not None else []
        own = models.own(job['plugin'], job['node'])
        # What FreeVideo keeps itself: (what a run would download, what fetches it).
        kept = [(lambda: models.own_about(job['plugin'], job['node']), own)] if own is not None else []
        if follow_model.wanted((self._node(job['plugin'], job['node']) or {}).get('inputs') or (), job['values'], job.get('agent') is not None):
            kept.append((follow_model.about, follow_model.ensure))
        if not wanted and not kept:
            return True
        folder = Path(_output_root() if self.root is None else self.root) / FILES / '.running' / job['id']
        target = folder / 'out' / 'progress.json'
        told = [0.]

        def progress(done, total, speed):
            if self.clock() - told[0] < .25:
                return
            told[0] = self.clock()
            with self.lock:      # only now: files that are here and checked need no word about them
                if job['state'] == 'queued' and not job['stop'].is_set():
                    job.update(state='running', began=self.clock(), folder=str(folder))
                    self._save()
            target.parent.mkdir(parents=True, exist_ok=True)
            plugin_download.say(target, done, total, speed)
        with self.lock:
            self.fetching.add(job['id'])
        try:
            models.ensure(job['plugin'], wanted, progress=progress, stopped=job['stop'].is_set, **({} if job.get('fetch', True) else dict(fetch=False)))
            for about, ensure in kept:
                if not job.get('fetch', True):
                    told_of = about()
                    if told_of is None or models.would_fetch(told_of):       # not known is not here
                        raise plugin_download.NotAllowed(models.would_fetch(told_of))
                ensure(progress, job['stop'].is_set)
        except models.Stopped:
            self._end(job, 'stopped', error='stopped')
            return False
        except plugin_download.NotAllowed as error:
            self._end(job, 'failed', error=self._not_here(job, 'plugin_model_missing'), told=dict(needed=error.needed) if error.needed else None)
            return False
        except models.NoSpace as error:
            self._end(job, 'failed', error='no_space', told=dict(needed=error.needed, free=error.free))
            return False
        except models.NotHere:
            self._end(job, 'failed', error='not_here')
            return False
        except models.Refused as error:
            log.warning('Plugin %s: %s', job['plugin'], error)
            self._end(job, 'failed', error='plugin_failed')
            return False
        except (RuntimeError, OSError, ValueError) as error:
            log.warning('Plugin %s: its model could not be fetched: %r', job['plugin'], error.__cause__ or error)
            self._end(job, 'failed', error='download_failed')
            return False
        finally:
            with self.lock:
                self.fetching.discard(job['id'])
            # Uninstalled meanwhile: what came after its models were deleted would stay, with nothing here that asks for it.
            if wanted and not host.folder_of(job['plugin']).is_dir():
                plugin_row_actions._let_go(job['plugin'], wanted)
        with self.lock:      # the page reads that file under it: Windows deletes none that is open
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            # A stop that came as this ended (checking or copying looks at nothing) found a running job and no process.
            late = job['stop'].is_set()
            if not late and job['state'] == 'running':
                job['state'] = 'queued'      # and now for the graphics card
        if late:
            self._end(job, 'stopped', error='stopped')
        return not late

    @staticmethod
    def _english(job):
        """The words of inputs that say `english`, put into English for the run; the job keeps those the person wrote."""
        from . import plugin_english
        node = Queue._node(job['plugin'], job['node'])
        if node is None or not plugin_english.ports(node):
            return
        job['asking'] = True
        try:
            job['english'], job['as_written'] = plugin_english.for_run(node, job['values'], job['plugin'], job['stop'].is_set)
        finally:
            job['asking'] = False

    def _asker(self, job):
        """What answers the questions of a run: the person's own agent where one is linked to its card and connected, else the prompt model
        on this computer. None without either. Both are asked alike: ask(text, pictures, schema=, max_tokens=)."""
        from . import plugin_english
        if job.get('agent') is not None:
            from . import agent_ask
            about = agent_ask.connected()

            def said(state):
                job['agent_asked'] = dict(name=about['name'], state=state)
            ask = agent_ask.ask(job['agent'], job['stop'].is_set, said=said) if about else None
            if ask is not None:
                said('waiting')
                return ask
        return plugin_english.local_ask(job['plugin'], job['stop'].is_set)

    def _find(self, job):
        """What nobody pointed at on the video, found by the words (plugin_finds); False when the run ends here."""
        from . import plugin_finds
        from .agent.builtin_director import QuestionCancelled
        node, agent = self._node(job['plugin'], job['node']), job.get('agent') is not None
        if node is None or job['stop'].is_set() or not plugin_finds.ports(node, job['values'], agent):
            return True
        job['finding'] = True
        try:
            from .image_gen.service import get_service
            ask = self._asker(job)
            agents = bool(job.get('agent_asked'))
            # An agent that is linked and not there: the model here looks only where the author's input says so.
            ask = ask if agents or plugin_finds.ports(node, job['values']) else None
            found, given, code, told = plugin_finds.look(node, job['values'], ask, get_service().input_directory(), job['id'], agent=agents or agent and ask is None)
            if agents and code:
                told = dict(told, agent=job['agent_asked']['name'])
        except QuestionCancelled:
            if not job['stop'].is_set():
                self._end(job, 'stopped', error='stopped')
            return False
        finally:
            job.update(finding=False, agent_asked=None)
        with self.lock:
            job.update(found=found, values={**job['values'], **given})
        if code and not job['stop'].is_set():
            self._end(job, 'failed', error=code, told=told)
        return not code

    def _ask(self, job):
        """The node's one question to the prompt model on this computer (plugin_ask); whatever goes wrong, the run goes on without."""
        from . import plugin_ask
        node = self._node(job['plugin'], job['node'])
        if node is None or not node.get('ask') or job.get('answer') or job['stop'].is_set():
            return
        job['asking'], out = True, self._run_folder(job) / 'ask'
        try:
            model = self._asker(job)
            if model is None:       # not installed: not fetched for this; what is made says so
                job['unasked'] = True
                return
            out.mkdir(exist_ok=True)
            from .plugin_node_run import PROMPTS
            (out / 'inputs.json').write_text(json.dumps(job['values']), encoding='utf-8')
            (out / PROMPTS).write_text(json.dumps(self._prompts(job)), encoding='utf-8')
            (out / plugin_ask.REPLY).write_text(json.dumps(dict(again=job.get('again', 0))), encoding='utf-8')
            python, folder = self._interpreter()
            self._node_process(job, python, folder, out, '--inputs', str(out / 'inputs.json'), '--ask', *self._own())
            question = plugin_ask.read(out / 'out')
            if question is None or job['stop'].is_set():
                return
            from .image_gen.service import get_service
            job['question'] = [one['text'] for one in question] if isinstance(question, list) else question['text']
            job['answer'] = plugin_ask.put(question, out / 'out', model, get_service().input_directory(), job['id'])
        except Exception as error:   # noqa: BLE001 - the node runs without an answer
            log.warning('Plugin %s: its question could not be asked (%s)', job['plugin'], type(error).__name__)
        finally:
            job.update(asking=False, agent_asked=None, process=None)
            shutil.rmtree(job['folder'] if job['stop'].is_set() and not job.get('best') else out, ignore_errors=True)

    def _lease(self, job, stopped=lambda: False):
        """The engine's lease for a node that uses the card, waited for while the job stays queued; None when it was stopped, or
        when `stopped()` says that nobody waits for it any more."""
        from .locking import runtime_lock
        from contextlib import ExitStack
        job['card'] = True      # it has the card's next turn from here on (on_card)
        try:
            from .image_gen.service import get_service
            get_service().stop_for_generation(only_idle=True)    # a picture worker only waiting for its idle exit lets go
        except Exception:   # noqa: BLE001
            pass
        path = _lease_path()
        while not job['stop'].is_set() and not stopped():
            stack = ExitStack()
            try:
                stack.enter_context(runtime_lock(path, inherit=False))
                return stack
            except BlockingIOError:
                stack.close()
                job['stop'].wait(1.0)
        return None

    def _interpreter(self):
        """(python, the folder holding freevideo_engine) a node runs with. In the product the page's server runs in a small
        environment of its own (no torch); a node runs in the engine's unified one, the environment a generation runs in,
        with the same FreeVideo source. A test or a machine without one runs with this process's own python."""
        folder = Path(__file__).resolve().parent.parent
        if self.python:
            return self.python, folder
        try:
            from .image_gen.service import get_service
            from .comfy_bridge import source_root
            _, machine = get_service().installation()
            python = machine.get('comfy_python')
            if python and Path(python).is_file():
                return str(python), Path(source_root())
        except Exception:   # noqa: BLE001
            pass
        return sys.executable, folder

    def _execute(self, job):
        python, folder = self._interpreter()
        # What the node gives, as it is now: a plugin turned off, updated or uninstalled meanwhile keeps what this run makes.
        loaded = host._loaded.get(job['plugin'])
        node, interface = self._node(job['plugin'], job['node']), loaded.api.interface if loaded is not None else 1
        out, started = self._run_folder(job), host.as_it_is(job['plugin'])
        (out / 'inputs.json').write_text(json.dumps({**job['values'], **job.get('english', {})}), encoding='utf-8')
        looks = self._looks(job, node)
        if job.get('answer') is not None or job.get('again') or looks:
            from .plugin_ask import REPLY
            (out / REPLY).write_text(json.dumps(dict(answer=job.get('answer'), again=job.get('again', 0), **(dict(own=True) if job.get('own') else {}),
                                                     **(dict(look=True) if looks else {}))), encoding='utf-8')
        if node and node.get('video_model') is not None:
            from .plugin_node_run import PROMPTS
            (out / PROMPTS).write_text(json.dumps(self._prompts(job)), encoding='utf-8')
            process, kills = self._video_process(job, python, folder, out, '--inputs', str(out / 'inputs.json'), '--video', *self._own())
        else:
            process, kills = self._node_process(job, python, folder, out, '--inputs', str(out / 'inputs.json'), *self._own())
        if job['stop'].is_set():
            return self._end(job, 'stopped', error='stopped')
        result = self._result(out)
        if 'outputs' not in result or process.returncode != 0:
            return self._failed(job, result, process.returncode, kills, out)
        take = dict(outputs=result['outputs'], out=out / 'out', node=node, interface=interface, started=started,
                    told={key: job.get(key) for key in ('again', 'answer', 'question', 'drawn', 'values')})
        if not looks:
            return self._finish(job, take)
        # Out of the way of a further take, which is made in the same place.
        aside, media = out / ('take-%d' % job.get('take', 1)), {port['name'] for port in node['outputs'] if port['type'] in host.MEDIA_TYPES}

        def moved(path):
            return str(aside / Path(path).resolve().relative_to((out / 'out').resolve()))
        try:
            outputs = {name: value if name not in media or value is None else list(map(moved, value)) if isinstance(value, list) else moved(value)
                       for name, value in result['outputs'].items()}
            _while_held(job, HELD_MOVE, os.rename, out / 'out', aside)
        except (OSError, ValueError, _Stopped):      # a scanner holds it: this one stays, not looked at
            return self._finish(job, take)
        take.update(out=aside, outputs=outputs)
        return take

    def _finish(self, job, take):
        """What a run made goes where it stays, and the job is done."""
        job.update(take['told'], looked=take.get('looked'))
        if job['stop'].is_set():      # the person wants no more of it made; what is made they have
            job['stop'], job['why'] = threading.Event(), None
        out = Path(job['folder'])
        try:
            outputs = self._keep(job, take['outputs'], take['out'], take['node'], take['interface'])
        except _Stopped:
            return self._end(job, 'stopped', error='stopped')
        except Exception as error:   # noqa: BLE001 - _end comes here too: what is not caught would end the queue's thread, not the job
            return self._end(job, 'failed', error='no_space' if ran_out(error) else 'plugin_failed')
        shutil.rmtree(out, ignore_errors=True)
        job['folder'] = str(out) if out.exists() else None      # tried again (_trim)
        self._end(job, 'done', outputs=outputs)
        if job.get('person'):
            host.ran_here(job['plugin'], job['node'], take['started'])

    def _prompts(self, job):
        """{file: the words it was made from} of the films of the library this run was given; one that nobody knows is left out."""
        from .comfy_library import prompt_text
        found = {}
        for path, identity in (job.get('films') or {}).items():
            try:
                found[str(path)] = prompt_text(_output_root() if self.root is None else self.root, identity) or ''
            except Exception as error:   # noqa: BLE001 - a run goes on without
                log.info('The words of a video are not known (%s)', type(error).__name__)
        return found

    def _own(self):
        """--own for FreeVideo's output and input folders, as they are written and as they resolve: what lies in them a node may be given
        also where FreeVideo is on a network drive (plugin_node_run._network_path)."""
        def inputs():
            from .image_gen.service import get_service
            return get_service().input_directory()
        places = {}
        for place in (lambda: _output_root() if self.root is None else self.root, inputs):
            with contextlib.suppress(Exception):      # one that is not known holds nothing a node may be given
                folder = Path(place())
                places.update({str(folder): None, str(folder.resolve()): None})
        return [one for folder in places for one in ('--own', folder)]

    def _run_folder(self, job):
        out = Path(_output_root() if self.root is None else self.root) / FILES / '.running' / job['id']
        out.mkdir(parents=True, exist_ok=True)
        job['folder'] = str(out)
        return out

    def _node_process(self, job, python, folder, out, *arguments):
        """(the node's process once it has ended, the system's count of out-of-memory kills before it)"""
        environment = plugin_environment.for_plugin(folder)
        if not job.get('fetch', True):
            from .plugin_download import NO_FETCH
            environment[NO_FETCH] = '1'
        if '--prepare' in arguments or '--ask' in arguments:     # no lease is held: a video may have the card, so the import sees none
            environment.update(CUDA_VISIBLE_DEVICES='-1', HIP_VISIBLE_DEVICES='-1')
        command = [python, '-m', 'freevideo_engine.plugin_node_run', '--plugin', job['plugin'], '--node', job['node'],
                   *arguments, '--out', str(out / 'out')]
        kills = oom_kills()
        with open(out / 'said.txt', 'wb') as said:      # what it printed: a failure is told by it (_tell)
            # Owned as the engine's other workers are: it goes, with all it started, when this program does, however that ends.
            process = processes.popen(command, cwd=str(folder), env=environment, stdin=subprocess.DEVNULL,
                                      stdout=said, stderr=subprocess.STDOUT, supervise=True, start_new_session=True)
        with self.lock:
            job['process'] = process
            late = job['stop'].is_set()   # stopped while it was being started: stop() had no process to end yet
        if late:
            _end_process(process)
        while True:
            try:
                process.wait(LISTEN)
                break
            except subprocess.TimeoutExpired:
                self._listen(job, out)
        job.pop('still', None)
        return process, kills

    def _video_process(self, job, python, folder, out, *arguments):
        """_node_process for a node that borrows the video model: what it asks for is done here, in between."""
        from . import plugin_video_desk as desks
        from .plugin_node_run import _progress_writer

        def begin(command, env, said, **ends):
            if not job.get('fetch', True):
                from .plugin_download import NO_FETCH
                env[NO_FETCH] = '1'
            return processes.popen(command, cwd=str(folder), env=env, supervise=True, start_new_session=True, **ends)

        def lease(stopped):
            held = self._lease(job, stopped)
            if held is None:
                job['card'] = False
            else:
                held.callback(job.update, card=False)      # FreeVideo's own tasks take their turns again
            return held

        def with_card(call, mark, module, *more):
            before = oom_kills()
            with open(out / 'said.txt', 'ab') as said:
                process = begin([python, '-m', 'freevideo_engine.' + module, '--call', str(call), *more],
                                desks.environment(folder, card=True, mark=mark), said, stdin=subprocess.DEVNULL, stdout=said, stderr=subprocess.STDOUT)
            return process, lambda code: self._memory(code, before, out / 'said.txt')

        def start(call, mark):
            return with_card(call, mark, 'plugin_card_run', '--plugin', job['plugin'], '--out', str(out / 'out'))

        def follow(call, mark):      # FreeVideo's own code alone: nothing of the plugin is read in it
            return with_card(call, mark, 'plugin_follow_run')
        files = [one for value in job['values'].values() for one in (value if isinstance(value, list) else [value]) if isinstance(one, str) and os.path.isabs(one)]
        desk = desks.Desk(out, files, engine=desks.engine(), stopped=job['stop'].is_set, lease=lease, start=start, follow=follow,
                          progress=_progress_writer(out / 'out', stage='plugin_video'))
        kills = oom_kills()
        with open(out / 'said.txt', 'ab') as said:      # at its end, always: a function on the card writes there too
            process = begin([python, '-m', 'freevideo_engine.plugin_node_run', '--plugin', job['plugin'], '--node', job['node'], *arguments, '--out', str(out / 'out')],
                            desks.environment(folder), said, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=said)
        with self.lock:
            job['process'] = process
            late = job['stop'].is_set()
        if late:
            _end_process(process)
        desk.attach(process)
        try:
            while desk.turn(LISTEN):
                self._listen(job, out)
        except desks.Broken as error:
            log.warning('Plugin %s: %s', job['plugin'], error)
            _end_process(process)
        finally:
            while True:      # it says no more; its result is still being written, or it is being ended
                try:
                    process.wait(LISTEN)
                    break
                except subprocess.TimeoutExpired:
                    self._listen(job, out)
            desk.close()
        job.pop('still', None)
        job['drawn'] = desk.settings      # what the video model was asked last: said of the video this run gives (_add)
        return process, kills

    @staticmethod
    def _result(out):
        try:
            result = json.loads((out / 'out' / 'result.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            result = {}
        return result if isinstance(result, dict) else {}

    def _failed(self, job, result, returned, kills, out):
        code = result.get('error')
        if code is None:
            code = self._memory(returned, kills, out / 'said.txt') or ('no_space' if _no_room(out) else None)
        self._tell(job, code, returned, out / 'said.txt')
        if code in ('not_found', 'stopped'):
            code = host.why_not(job['plugin']) or code      # turned off, or uninstalled, while it waited
        node = self._node(job['plugin'], job['node'])
        told = _told(result, {port['name'] for port in node['inputs']} if node else set())
        if code == 'plugin_model_missing' and type(result.get('needed')) is int and 0 < result['needed'] < 1 << 50:
            told = dict(told or {}, needed=result['needed'])
        code = self._not_here(job, code)
        if code == REFUSED and not (told or {}).get('said'):
            log.warning('Plugin %s: it refused what it was given without a sentence in English', job['plugin'])
            code, told = 'plugin_failed', None
        return self._end(job, 'failed', error=code if code in ERRORS else 'plugin_failed', told=told)

    def _packages(self, job):
        """A plugin from elsewhere may have packages to install the first time its node is imported: done in a process of its
        own before the node takes the graphics card, so that nothing waits on the card while pip does. False: the job ended."""
        folder = host.folder_of(job['plugin'])
        try:
            if folder is None or folder.parent == host.official_root() or (folder / host.DEPS).is_dir():
                return True
            from .plugin_requirements import file_of
            named = file_of(folder)
            if named is None:
                return True
            wanted = hashlib.sha256(named.read_bytes()).hexdigest()
        except OSError:
            return True      # it names no packages
        entry = host.read_state().get(job['plugin'])
        if isinstance(entry, dict) and entry.get('prepared') == wanted:
            return True      # the engine's own packages were enough, also before a restart
        if not job.get('fetch', True):
            self._end(job, 'failed', error=self._not_here(job, 'plugin_packages'))
            return False
        python, source = self._interpreter()
        with self.lock:
            if job['stop'].is_set():
                return False
            job.update(state='running', began=self.clock(), preparing=True)
            self._save()
        out = self._run_folder(job)
        process, kills = self._node_process(job, python, source, out, '--prepare')
        job.pop('preparing', None)
        if job['stop'].is_set():
            self._end(job, 'stopped', error='stopped')
            return False
        if process.returncode != 0:
            self._failed(job, self._result(out), process.returncode, kills, out)
            return False
        with host.changing() as state:
            host._entry(state, job['plugin'])['prepared'] = wanted
        with self.lock:
            late = job['stop'].is_set()
            if not late:
                job.update(state='queued', process=None)      # and now for the graphics card
        if late:
            self._end(job, 'stopped', error='stopped')
        return not late

    @staticmethod
    def _memory(returned, kills, said):
        """'ram_pressure' or 'out_of_memory' when a run that ended without an answer ended for want of memory: the system says
        so by how it ended, or its own last words do. Else None. A Mac keeps no count of the programs it ended for memory: there a
        kill that was not asked for here (a stopped run does not get here) is one."""
        now = oom_kills()
        reading = dict(exit_reading(returned), code_text=code_text(returned),
                       oom_kills_since_start=now - kills if now is not None and kills is not None else None)
        mac = sys.platform == 'darwin'
        if out_of_memory(reading) or mac and reading['code_text'] == 'SIGKILL':
            return 'ram_pressure'
        try:
            with open(said, 'rb') as file:
                file.seek(max(0, said.stat().st_size - SAID))
                kinds = stderr_kinds(file.read().decode('utf-8', 'replace'))
        except OSError:
            return None
        full = {'cuda_out_of_memory', 'allocator_out_of_memory'} & set(kinds)
        return ('out_of_memory' if full and not mac else 'ram_pressure' if full or {'memory_error', 'commit_limit'} & set(kinds) else None)

    @staticmethod
    def _tell(job, code, returned, said):
        """Why a run failed, in FreeVideo's log: the end of what its process printed, this computer's paths replaced. One that
        ended without an answer (a crash) is the plugin's last error too: nothing else says anything of it."""
        try:
            with open(said, 'rb') as file:
                file.seek(max(0, said.stat().st_size - SAID))
                text = host._redactor().text(file.read().decode('utf-8', 'replace').strip())
        except OSError:
            text = ''
        log.warning('[FreeVideo] A plugin run failed: %s, node %s, %s, exit code %s%s', job['plugin'], job['node'], code or 'no answer', returned, '\n' + text if text else '')
        folder = host.folder_of(job['plugin'])
        if code is None and folder is not None:
            try:
                last = text.splitlines()[-1] if text else ''
                host.record_error(job['plugin'], 'run', RuntimeError('ended with exit code %s%s' % (returned, ': ' + last if last else '')), folder, host.read_manifest(folder)['version'])
            except (OSError, ValueError):
                pass

    # --- the outputs go in the library ---------------------------------------------------------------------------------

    def _keep(self, job, outputs, out, node, interface):
        """What a run made, stored; all of it or, when one cannot be, none. `node` and `interface`: as the run began."""
        # An older plugin's own page and the library's file rows read its sound as a file; a canvas card plays only an input.
        playable = bool(job.get('canvas')) or interface >= 2
        kept, made, pictures = {}, [], []
        try:
            for port in node['outputs']:
                value = outputs.get(port['name'])
                if port['type'] not in host.MEDIA_TYPES:
                    kept[port['name']] = value
                    continue
                stored = [self._add(job, port, Path(one), out, playable, made, pictures) for one in (value if 'many' in port else [value])]
                kept[port['name']] = stored if 'many' in port else stored[0]
        except BaseException:
            for path in made:
                with contextlib.suppress(OSError):
                    shutil.rmtree(path, ignore_errors=True) if path.is_dir() else path.unlink(missing_ok=True)
            raise
        if pictures:      # copied into the person's own folder only once everything is stored
            from .image_gen.service import get_service
            for target in pictures:
                get_service().copy_to_output(target)
        return kept

    def _record(self, job):
        return dict(plugin=job['plugin'], node=job['node'], source=job['source'])

    def _keep_input(self, job, path, name, suffix, made):
        """Into the input folder under our own name, not the plugin's: kept while anything names it, as an upload is."""
        from . import private_store
        from .image_gen.service import get_service
        folder = Path(get_service().input_directory()) / 'freevideo' / uuid.uuid4().hex
        folder.mkdir(parents=True)
        made.append(folder)
        _move(job, path, folder / (name + suffix))
        relative = 'freevideo/%s/%s%s' % (folder.name, name, suffix)
        private_store.uploaded(private_store.classify(relative))
        return 'input:' + relative

    def _add(self, job, port, path, out, playable=False, made=None, pictures=None):
        """A media output into the library: a video as a new work, a picture as a new picture, a `playable` sound
        and a guide into the input folder (where the canvas's sounds are), anything else as a file. `made` gets what was created, `pictures`
        the new pictures still to be copied into the output folder."""
        try:
            path.resolve().relative_to(out.resolve())
        except ValueError:
            raise ValueError('media') from None
        suffix = path.suffix.lower()
        made = [] if made is None else made
        pictures = [] if pictures is None else pictures
        base = Path(_output_root() if self.root is None else self.root)
        # Its card, or an older plugin's page, shows and saves the file itself; an older plugin's animation was always given as a file.
        stays = port['type'] == 'file' and (bool(job.get('canvas')) or not playable) or not playable and port['type'] in ('image', 'mask') and suffix in ANIMATED
        if 'guide' in port and (suffix == '.mp4' and _probe(path) if port['type'] == 'video' else suffix in PICTURES and _opens(path)):
            return self._keep_input(job, path, 'guide-' + port['guide'], suffix, made)      # no work of the library; its name says what it is
        geometry = None
        if suffix == '.mp4' and port['type'] == 'video':
            geometry = _probe(path)
        elif suffix == '.mp4' and port['type'] == 'file' and not stays:
            try:
                geometry = _probe(path)
            except Exception:   # noqa: BLE001 - one the library cannot show is kept as the file it is
                pass
        if geometry is not None:
            identity = '%s/%s' % (time.strftime('%Y-%m-%d'), uuid.uuid4().hex)
            folder = base / 'FreeVideo' / identity
            folder.mkdir(parents=True)
            made.append(folder)
            _move(job, path, folder / 'video.mp4')
            from .monitoring import save
            save(folder / 'video.request.json', dict(
                success=True, geometry=geometry, request_seconds=round(max(0.0, self.clock() - job['began']), 3),   # how long it took, not how long it is
                video={}, **(dict(settings=job['drawn']) if job.get('drawn') else {}), plugin_node=dict(
                    self._record(job), **({'title': job['title']} if job.get('title') else {}),
                    **(dict(given=job['given'], **(dict(again=job['again']) if job.get('again') else {}),
                            **(dict(answer=job['answer'], **(dict(own=True) if job.get('own') else {})) if job.get('described') and job.get('answer') else {}))
                       if job.get('given') else {}))), plain_paths=False)
            return 'work:' + identity
        if port['type'] in ('image', 'mask') and suffix in PICTURES or port['type'] in ('image', 'mask', 'file') and suffix in (*PICTURES, *ANIMATED) and _opens(path):
            from .image_gen.service import get_service
            service = get_service()
            target = Path(service.output_path(named=True, suffix='.jpg' if suffix == '.jpeg' else suffix))
            made.append(target)
            _while_held(job, HELD_COPY, shutil.copyfile, path, target) if stays else _move(job, path, target)
            service.note_record(target, dict(origin='plugin', **{k: v for k, v in dict(self._record(job), title=job.get('title')).items() if v}))
            pictures.append(target)
            if not stays:
                return 'image:freevideo-image/' + target.name
        from .canvas_objects import INPUT_KINDS
        if playable and port['type'] == 'audio' and INPUT_KINDS.get(suffix[1:]) == 'audio':
            return self._keep_input(job, path, 'sound', suffix, made)
        day = time.strftime('%Y-%m-%d')
        folder = base / FILES / day / uuid.uuid4().hex
        folder.mkdir(parents=True)
        made.append(folder)
        _move(job, path, folder / path.name)
        return 'file:%s/%s/%s/%s' % (FILES, day, folder.name, path.name)


SHOWN = {'.gif': 'image/gif', '.webp': 'image/webp', '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
         '.mp4': 'video/mp4', '.wav': 'audio/wav', '.mp3': 'audio/mpeg', '.m4a': 'audio/mp4', '.flac': 'audio/flac',
         '.ogg': 'audio/ogg'}     # what a page may show or play; any other kind is only ever downloaded


def kept_file(relative, root=None):
    """The file a `file:` output names, from its path under the output folder (plugin-files/<day>/<id>/<name>), or None: only
    what this queue kept, no hidden part, no link, nothing outside plugin-files."""
    if not isinstance(relative, str) or '\x00' in relative or '\\' in relative or ':' in relative:
        return None
    parts = Path(relative).parts
    if len(parts) != 4 or parts[0] != FILES or any(part in ('', '.', '..') or part.startswith('.') for part in parts):
        return None
    try:
        base = (Path(_output_root() if root is None else root) / FILES).resolve()
        path = Path(_output_root() if root is None else root) / relative
        if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(base):
            return None
    except (OSError, ValueError):
        return None
    return path


QUEUE = Queue()
