"""One active image and a line of waiting ones, with a worker leased until idle or video work."""
import atexit
import contextlib
from datetime import datetime, timezone
import asyncio
from collections import OrderedDict, deque
from copy import deepcopy
import itertools
import json
import logging
import math
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
import uuid

from . import LINE_LIMIT, expand, image_download, image_model, image_pack, keep, progress_model, reference_fit
from .. import model_repair, server_mode, slept
from ..log_tail import last_error, tail as log_tail
from ..disk_space import file_reason, ran_out
from ..system import windows
from .loras import ERRORS as LORA_ERRORS, NEEDS, resolve_selection


from .. import shared_file
from ..download_settings import observed_speed
from ..exit_diagnostics import clean_reading
from ..monitoring import save
from .failure import (Context, classify_exception, HOST_MESSAGE, host_memory_shortage, ERRORS, FailureError, KINDS, LASTING, MESSAGE_ZH, MESSAGES, NO_REPORT, STAGES, UNIFIED_MESSAGES,
                      classify_exception)
from ..picture_open import open_picture, shown_size

def messages(code):
    """A failure's sentence in English and Chinese, as message_en and message_zh; nothing for a code without one."""
    return dict(zip(('message_en', 'message_zh'), MESSAGES[code])) if code in MESSAGES else {}


def write_refused(error):
    """Whether an OSError says a folder or file cannot be written (no permission, read-only volume, in use)."""
    import errno
    return isinstance(error, PermissionError) or getattr(error, 'errno', None) in (errno.EACCES, errno.EPERM, errno.EROFS)


BODY_LIMIT = 1024 * 1024
CANCEL_GRACE = 5.
# A step longer than that ends by itself: up to this long is waited for it, less than loading the model again takes.
CANCEL_STEP_WAIT = 20.
# A worker loading its model hears no stop. The picture ends at once and the load goes on for the next one, unless the
# worker says nothing for this long.
LOAD_SILENT = 180.
MAX_IMAGES = 5      # of six things in six pictures one was missing from the picture made, of eight only one was there
# Reference pictures H3 Image takes, each one labelled "Picture N" in upload order.
H3_MAX_IMAGES = 16
H3_GROUP = 'h3-image:' + image_pack.default_tier()
# Settings offers Delete for a model whose own files free at least this much: the row shows sizes to a tenth of a GiB,
# so anything smaller would read as 0.0 there while the confirmation names a size.
REMOVE_LEAST = 2 ** 30 // 10
MOSS_GROUP = image_pack.MOSS_GROUP
REPORT_LIMIT = 16
# How many of the page's request ids are kept to give a request sent again its first job (admit).
REQUESTS_KEPT = 4096
# A point selection's picture stays this long after its last use, and at most this many at once.
SEGMENT_KEEP = 900.
SEGMENT_INPUTS = 8
# A page's picture that no job here holds is taken for one of an ended job after this long.
LATER_SECONDS = 60.          # by then what waits for a model has been read (later.py), or it is not there
PAGE_UPLOAD_KEEP = 24 * 3600.
WARM_LEVELS = ('light', 'full')
# How long after registration a server starts loading its models (ComfyUI finishes starting meanwhile).
START_DELAY_SECONDS = 5.
# How often the host memory of a picture worker waiting between jobs is read.
HOST_READ_SECONDS = 5.
# A full warm-up counts as under way at most this long: one that failed or was dropped is never reported done.
LOADING_AHEAD_SECONDS = 600.
# How long a step of a server-mode session (a trim of the video worker, an encoder placement) waits for the lease.
LEASE_WAIT_SECONDS = 30.
# A worker ended from outside (the system under memory pressure) or by running out of memory once the picture was
# being denoised or decoded gets one fresh worker, with the card to the picture alone, the decode in tiles and the
# weights left in pageable memory (``lean``). An end before denoising is the start-up retry's (WorkerEarlyExit).
LATE_STAGES = ('denoise', 'decode')
# exit_diagnostics.exit_reading classes of an end that came from outside: TerminateProcess(-1), the system's commit
# limit or memory statuses, SIGKILL or SIGTERM.
OUTSIDE_EXITS = frozenset(('terminated_externally', 'system_commit_limit', 'system_no_memory', 'killed_by_signal'))
# exit_diagnostics.stderr_kinds words that name running out of memory.
MEMORY_COMPLAINTS = frozenset(('cuda_out_of_memory', 'allocator_out_of_memory', 'memory_error', 'commit_limit'))
WARM_MODES = ('eager', 'conservative')
HISTORY_NAME = re.compile(r'image-\d{8}-\d{6}-\d{2}\.(?:png|jpg|gif|webp)')     # gif, webp: what a plugin exported, never a model's input (WORK_SOURCE)
# Which model made each history picture; a picture from before this record has no entry.
MODELS_FILE = 'image-models.json'
LEGACY_NAME = re.compile(r'[0-9a-f]{32}\.png')
# The pictures a page sends with one request: a random name in FreeVideo's own folder, which ComfyUI's Load Image list
# does not show (it lists only the input folder itself). Earlier pages put them in the input folder under the
# second form. The service removes them when the job ends; nothing else in the input folder is ever removed.
PAGE_FOLDER = 'freevideo-image-ref'
# Earlier versions wrote the pictures made for a card that is not saved yet (purpose "cast-draft") here; they are works
# of the library now, and this folder is only cleaned of what older versions left (a day at most).
DRAFT_FOLDER = 'freevideo-draft'
DRAFT_NAME = re.compile(r'freevideo-draft/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(?:jpg|png)')
# What a picture is for, and the source its record keeps: a card's view, or a picture made inside the image editor.
PURPOSES = ('cast-draft', 'edit')
PURPOSE_ORIGIN = {'cast-draft': 'cast', 'edit': 'edit'}
PAGE_UPLOAD = re.compile(r'freevideo-image-ref/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.(?:png|jpg|webp)'
                         r'|freevideo-image-(?:reference|mask)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.png')
HISTORY_PAGE = 200  # default page of the history
# Where a picture came from (editor saves, and generations that name a source), beside image-models.json.
RECORDS_FILE = 'image-records.json'
# The run's report of each picture, beside the pictures: <picture's name>.<report id>.json, gone with its picture.
REPORTS_FOLDER = '.reports'
REPORT_NAME = re.compile(r'(.+)\.([0-9a-f]{32})\.json')
# A failed one has no picture to stay with: <report id>.json in this folder of the installation's logs, the newest ones, for a month.
# Not beside the pictures: that folder may be what cannot be written.
FAILED_FOLDER = 'image-failure-reports'
FAILED_NAME = re.compile(r'[0-9a-f]{32}\.(?:json|part)')
FAILED_KEPT, FAILED_SECONDS = 50, 30 * 24 * 3600
# The longest prompt a picture's record keeps: more than any picture model reads (MOSS-Image, 11664 tokens: moss_layout), so
# "Use prompt" brings back all of it.
RECORD_PROMPT_CHARS = 80000
# How old a staging copy of the records must be to count as left by a write that failed (drop_staging).
STAGING_LEFT = 10
WORK_SOURCE = re.compile(r'freevideo-image/image-\d{8}-\d{6}-\d{2}\.(?:png|jpg)|[0-9a-f]{64}')
CONTENT_ID = re.compile(r'[0-9a-f]{64}')
SAVE_LIMIT = 256 * 1024 ** 2
# Deleted pictures wait in freevideo-image/.deleted this long, so a click can bring them back. A delete that asks to
# keep them (the new page's Recently deleted) holds them KEEP_DAYS instead, over restarts, in a folder of their own:
# FreeVideo 0.6, which someone may go back to, deletes everything it finds in .deleted when it starts.
TRASH = '.deleted'
KEPT = '.recently-deleted'
TRASH_BATCH = re.compile(r'[0-9]{1,20}-[0-9a-f]{6}')
UNDO_SECONDS = 10
UNDO_GRACE = 3
KEEP_DAYS = 30
# The 高清 size is offered from this much card memory; smaller cards keep one size.
HIGH_SIZE_MIN_TOTAL = 6 * 1024 ** 3
# Held back from a card's total where the driver does not say what it keeps (an 8 GB card: about 250 MiB).
UNREAD_RESERVE = int(0.4 * 2**30)
INFERENCE_TIMEOUT = 600.
# A Qwen picture's decode reports every tile, a few seconds each. Silent this long, the card's memory is being moved back
# and forth and the picture would not end: it is made once more with the card to itself (run_inference), and given up
# when that decode stands still too.
DECODE_STALL = 180.
# The same for the try held to no limit of ours (card_room.lift): slow, and left alone while anything of it moves.
SLOW_DECODE_STALL = 600.
# A Qwen picture of up to so many pixels is made at the size asked for before a smaller one is tried: being smaller frees
# little (its words need the same, its decode nearly). A larger one goes to this size in one step.
KEPT_SIZE = 1536 * 1536
# A picture made only by that last try: the next one like it begins there, for so long and while no more than so much more of
# the card is free. After that it is tried from the first again.
ROOM_AGAIN, WORKED_FOR = 2**30, 600.
H3_INFERENCE_TIMEOUT = 1800.
MOSS_INFERENCE_TIMEOUT = 1800.
QUEUE_POLL = .1
# A picture that found the card held by something else is back at the head of the line, and the card is looked at this often.
CARD_POLL = 1.
# Held by no task of this program (another FreeVideo, a process left behind), it ends with the reason after so many looks.
CARD_LOOKS = 60
# A picture batch is named by the page (an id, the picture's place in it, the size of the batch).
BATCH_ID = re.compile(r'[A-Za-z0-9_-]{8,64}')
# The first pictures of a batch that fail for one lasting reason (failure.LASTING) stop the rest; after any other the batch goes on.
BATCH_PROBE = 2
INVALID_ERRORS = frozenset(('invalid_request', 'invalid_prompt', 'invalid_dimensions', 'invalid_seed',
                            'invalid_media', 'invalid_points', 'too_many_images',
                            'invalid_layout')) | LORA_ERRORS


class AnyOf:
    """A stop for code that only asks ``is_set()``: set once any of its checks is true."""

    def __init__(self, *checks):
        self.checks = checks

    def is_set(self):
        return any(check() for check in self.checks)

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if deadline is not None and time.monotonic() >= deadline:
                return False
            time.sleep(.05)
        return True


class MemoryRanOut(RuntimeError):
    """A picture tried beyond its estimate was stopped because the computer itself ran short (MemoryWatch)."""


class CardShort(Exception):
    """A picture that has no room on the card although it takes the least it can: it waits in the line until there is room."""


class MemoryWatch:
    """The computer's own memory while a Mac makes a picture that is estimated not to fit. The kernel says itself when it is
    critical (kern.memorystatus_vm_pressure_level 4); held for SECONDS, the picture is stopped before the Mac stalls."""
    SECONDS, EVERY, CRITICAL = 3., .5, 4

    def __init__(self, level=None, clock=time.monotonic):
        self.level, self.clock = level or self.pressure, clock
        self.next = self.since = None

    @staticmethod
    def pressure():
        from ..macos_memory import paging_counters
        return paging_counters()['pressure_level']

    def short(self):
        now = self.clock()
        if self.next is not None and now < self.next:
            return False
        self.next = now + self.EVERY
        try:
            critical = (self.level() or 0) >= self.CRITICAL
        except (OSError, RuntimeError, AttributeError):
            critical = False
        self.since = (now if self.since is None else self.since) if critical else None
        return critical and now - self.since >= self.SECONDS


class WorkerIdleExit(RuntimeError):
    """The worker closed itself after its idle timeout before it answered anything."""


FAILURE_KINDS = tuple((name, re.compile(pattern, re.I)) for name, pattern in (
    ('panic', r'\bpanick?ed\b'), ('CUDA error', r'\bcuda\b[^\n]{0,40}\berror\b|\bcublas\w*_status|\bcudnn\w*_status'),
    ('out of memory', r'out of memory|\bOOM\b'), ('MemoryError', r'\bMemoryError\b'),
    ('access violation', r'access violation|segmentation fault|\bSIGSEGV\b'),
    ('DLL load failed', r'DLL load failed|cannot open shared object'), ('ImportError', r'\b(Import|ModuleNotFound)Error\b')))


class WorkerEarlyExit(WorkerIdleExit):
    """The worker process ended with an error before it answered anything: nothing ran."""


class Worker:
    """One reader owns each pipe; stderr is drained without retaining user text."""
    def __init__(self, process):
        self.process = process
        self.rows = queue.Queue()
        self.writer_mutex = threading.Lock()
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.error_reader = threading.Thread(target=self.read_errors, daemon=True)
        self.tail = ''
        # The pictures stopped while the model was loading that the worker has not answered yet: the file each would make.
        # ``heard_at``: when the worker last spoke; ``loads``: the model it is loading for them.
        self.owed, self.clock = [], slept.Awake()
        self.heard_at, self.loads = self.clock(), None
        self.reader.start()
        self.error_reader.start()

    def read(self):
        try:
            for line in self.process.stdout:
                if len(line) > LINE_LIMIT:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    self.rows.put(row)
        finally:
            self.rows.put(None)

    def settle(self, row):
        """Hears one row while an answer is owed; True when it was the answer to a stopped picture."""
        if row.get('phase') != 'card':
            self.heard_at = self.clock()
        if row.get('phase') not in ('result', 'error') or not self.owed:
            return False
        try:
            # Stopped too late to stop: nobody asked for this picture any more.
            Path(self.owed.pop(0)).unlink(missing_ok=True)
        except OSError:
            pass
        return True

    def silent(self):
        """Whether a worker that owes an answer has said nothing for too long."""
        return bool(self.owed) and self.clock() - self.heard_at > LOAD_SILENT

    def read_errors(self):
        # Only the last words are kept, for the report of a worker that ended abnormally.
        for chunk in iter(lambda: self.process.stderr.read(1024), ''):
            self.tail = log_tail(self.tail + chunk, 1500)

    def send(self, **row):
        with self.writer_mutex:
            self.process.stdin.write(json.dumps(row, ensure_ascii=True) + '\n')
            self.process.stdin.flush()

    def close(self):
        self.reader.join(timeout=5)
        self.error_reader.join(timeout=5)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if not stream.closed:
                try:
                    stream.close()
                except OSError:
                    # A row that could not reach a worker that already left is still buffered; closing flushes it
                    # again into the closed pipe. The worker is gone either way.
                    pass
        crash_file = getattr(self.process, 'crash_file', None)
        if crash_file:
            try:
                os.remove(crash_file)
            except OSError:
                pass


class MemorySampler:
    """Daemon thread sampling memory during an image request (every ~2 seconds).

    Swallows all exceptions so sampling never interferes with inference.
    """
    def __init__(self, context, interval=2.0, clock=time.monotonic):
        self.session = None
        self.context = context
        self.interval = interval
        self.clock = clock
        self.started_at = self.clock()
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.thread = None
        self.min_physical = None
        self.min_physical_stage = None
        self.min_commit = None
        self.min_commit_stage = None
        self.peak_worker_private_commit = None
        self.peak_worker_private_commit_stage = None
        self.peak_worker_working_set = None
        self.peak_worker_working_set_stage = None
        self.last_worker_reading = None
        self.samples = deque(maxlen=5)

    def start(self, session):
        """Sample the given worker session; a retry on a fresh worker keeps the readings of the first try."""
        self.session = session
        self.stop_event = threading.Event()
        try:
            self.thread = threading.Thread(target=self._run, name='freevideo-image-memory-sampler', daemon=True)
            self.thread.start()
        except Exception:
            pass
        return self

    def stop(self):
        self.stop_event.set()
        try:
            if self.thread is not None and self.thread.is_alive():
                self.thread.join(timeout=2.0)
        except Exception:
            pass

    def is_alive(self):
        try:
            return self.thread is not None and self.thread.is_alive()
        except Exception:
            return False

    @staticmethod
    def _linux_tree_resident(root_pid, limit=64):
        """Resident bytes of a process and its descendants: the worker runs under a supervising host process."""
        try:
            page = os.sysconf('SC_PAGE_SIZE')
        except Exception:
            return None
        total, seen, pending = None, set(), [root_pid]
        while pending and len(seen) < limit:
            pid = pending.pop()
            if pid in seen:
                continue
            seen.add(pid)
            try:
                with open('/proc/%d/statm' % pid, encoding='ascii') as stream:
                    pages = int(stream.read().split()[1])
                total = (total or 0) + pages * page
            except Exception:
                continue
            try:
                for task in os.listdir('/proc/%d/task' % pid):
                    with open('/proc/%d/task/%s/children' % (pid, task), encoding='ascii') as stream:
                        pending.extend(int(child) for child in stream.read().split())
            except Exception:
                pass
        return total

    def _read_worker_memory(self, pid):
        if not pid or not isinstance(pid, int):
            return None, None
        try:
            from ..system import windows
            if windows():
                try:
                    from ..win32 import ProcessMemory
                    tree = ProcessMemory().sample(pid)
                    if tree and tree.get('processes', 0) > 0:
                        rss = tree.get('rss_bytes')
                        private = tree.get('private_commit_bytes')
                        count_rss = rss if type(rss) is int and rss >= 0 else None
                        count_priv = private if type(private) is int and private >= 0 else None
                        return count_priv, count_rss
                except Exception:
                    return None, None
            else:
                return None, self._linux_tree_resident(pid)
        except Exception:
            return None, None
        return None, None

    def sample_once(self):
        try:
            now = self.clock()
            elapsed = max(0.0, now - self.started_at)
            seconds = round(elapsed, 1)

            stage = getattr(getattr(self.context, 'timing', None), 'stage', 'start')
            if stage not in STAGES:
                stage = 'start'

            from ..exit_diagnostics import memory_sample
            sys_mem = memory_sample()
            phys = sys_mem.get('physical_available_bytes')
            phys = phys if type(phys) is int and phys >= 0 else None
            commit = sys_mem.get('commit_available_bytes')
            commit = commit if type(commit) is int and commit >= 0 else None

            pid = None
            if self.session is not None:
                process = getattr(self.session, 'process', None)
                pid = getattr(process, 'pid', None) if process is not None else getattr(self.session, 'pid', None)
                if pid is None and isinstance(self.session, int):
                    pid = self.session

            worker_private, worker_ws = self._read_worker_memory(pid)

            with self.lock:
                sample = dict(seconds=seconds, stage=stage)
                if phys is not None:
                    sample['physical_available_bytes'] = phys
                    if self.min_physical is None or phys < self.min_physical:
                        self.min_physical = phys
                        self.min_physical_stage = stage
                if commit is not None:
                    sample['commit_available_bytes'] = commit
                    if self.min_commit is None or commit < self.min_commit:
                        self.min_commit = commit
                        self.min_commit_stage = stage
                if worker_private is not None:
                    sample['worker_private_commit_bytes'] = worker_private
                    if self.peak_worker_private_commit is None or worker_private > self.peak_worker_private_commit:
                        self.peak_worker_private_commit = worker_private
                        self.peak_worker_private_commit_stage = stage
                if worker_ws is not None:
                    sample['worker_working_set_bytes'] = worker_ws
                    if self.peak_worker_working_set is None or worker_ws > self.peak_worker_working_set:
                        self.peak_worker_working_set = worker_ws
                        self.peak_worker_working_set_stage = stage

                if worker_private is not None or worker_ws is not None:
                    worker_reading = dict(seconds=seconds, stage=stage)
                    if worker_private is not None:
                        worker_reading['worker_private_commit_bytes'] = worker_private
                    if worker_ws is not None:
                        worker_reading['worker_working_set_bytes'] = worker_ws
                    self.last_worker_reading = worker_reading

                self.samples.append(sample)
        except Exception:
            pass

    def _run(self):
        while not self.stop_event.is_set():
            try:
                self.sample_once()
            except Exception:
                pass
            if self.stop_event.wait(self.interval):
                break

    def summary(self, is_failure=False):
        with self.lock:
            result = {}
            if self.min_physical is not None:
                result['min_physical_available_bytes'] = self.min_physical
                if self.min_physical_stage in STAGES:
                    result['min_physical_available_stage'] = self.min_physical_stage
            if self.min_commit is not None:
                result['min_commit_available_bytes'] = self.min_commit
                if self.min_commit_stage in STAGES:
                    result['min_commit_available_stage'] = self.min_commit_stage
            if self.peak_worker_private_commit is not None:
                result['peak_worker_private_commit_bytes'] = self.peak_worker_private_commit
                if self.peak_worker_private_commit_stage in STAGES:
                    result['peak_worker_private_commit_stage'] = self.peak_worker_private_commit_stage
            if self.peak_worker_working_set is not None:
                result['peak_worker_working_set_bytes'] = self.peak_worker_working_set
                if self.peak_worker_working_set_stage in STAGES:
                    result['peak_worker_working_set_stage'] = self.peak_worker_working_set_stage

            if is_failure and self.last_worker_reading:
                result['last_worker_reading'] = dict(self.last_worker_reading)

            if self.samples:
                result['samples'] = list(self.samples)

            return result


class Service:
    def __init__(self, installation, input_directory, *, video_busy=None, idle_seconds=45., folders=None, paused=None):
        self.installation = installation
        self.input_directory = input_directory
        self.folders = folders
        self.video_busy = video_busy or self._video_busy
        # Whether the queue is paused: the picture page's own pictures then wait in the line (held_back).
        self.paused = paused or (lambda: False)
        self.idle_seconds = idle_seconds
        self.mutex = threading.RLock()
        self.stop = threading.Event()
        self.session_stop = threading.Event()
        self.requests = queue.Queue()
        self.thread = None
        self.process = None
        self.worker = None
        # Who held the lease the last refused picture wanted, as the log was told.
        self.lease_told = None
        self.key = None
        self.state = {}
        self.preview = None  # {'serial', 'jpeg'}: the running job's newest step picture
        self._busy = False
        self.uploads = OrderedDict()
        self.batch_of = {}
        self.batches = {}
        # The page's own id of each request it sent, to its job: a request sent again after the connection dropped
        # (the page did not hear the first answer) gets the same job instead of a second one. The newest REQUESTS_KEPT.
        self.request_jobs = OrderedDict()
        self.held_elsewhere = set       # the uploads that wait for a model to come (later.py); it returns None while that is not known yet
        self.line = None                # what is in the line, on the disk for the next start (kept_line.py)
        self.closed = False
        self.yielding = False
        self.worked = {}    # what was asked for: how it was made after tries that ran short (as_it_worked)
        # Yielding only because nothing is made (stop_for_generation(only_idle=True)): no video is coming.
        self.yielding_idle = False
        self.reports = OrderedDict()
        self.context = None
        self.last_machine = {}
        # The last H3 encoder placement for the page (state, reason, seconds), read by measurements and tests.
        self.warm_placement = None
        # The model the image worker holds or is loading (a picture or a full warm-up), for a conservative warm-up.
        self.loaded_model = None
        # Server mode: the worker's last report of a full warm-up, and why the last session ended.
        self.warm_facts = None
        self.warm_full = threading.Event()
        self.end_reason = None
        # Server mode: the worker takes the GPU lease for each picture and model load, and the session holds none
        # between them (a video starts beside the kept picture model). ``placing``: the session holds it to place the
        # encoder.
        self.per_request = False
        self.placing = False
        # A full warm-up asked for and not reported done: the worker may be loading the model under its lease.
        self.loading_full = False
        self.loading_asked = 0.
        # A picture worker that was told to end and had not when its session closed: the next one waits for it.
        self.leaving = None
        # The worker's answer to make_room, and the last question's number.
        self.room_answered, self.room_answer, self.room_asked = threading.Event(), None, 0
        self.worker_restarts = 0
        # The last memory_budget reading of each calling thread, for the report.
        self.budget_reading = threading.local()
        self.worker_started = False
        self.pending = []
        # The request under way as the page sent it: it goes back into the line when the card is held (back_in_line).
        self.asked = None
        self.line_peak = 0
        self.habit_root = None
        self.queue_thread = None
        self.queue_wake = threading.Event()
        self.finished = OrderedDict()
        self.off_by_person = deque(maxlen=1000)     # the keys cancel() ended
        self.pack_installer = None
        self.h3_installer = None
        self.moss_installer = None
        self.removers = {}  # model id -> image_pack.Installer running or done with 'remove' (settings › image models)
        self.idle_sign = image_download.IdleSign()
        self.lease_root = None  # the engine folder of the worker's engine.lock, and of the failed downloads' reports
        self.segment_installer = None
        self.segment_worker = None
        self.segmenting = False
        self.segment_stop = threading.Event()
        self.segment_done = threading.Event()
        self.segment_done.set()
        # The picture each point selection reads, by name, with when it was last used: the page sends one layer
        # once for as long as it looks the same, so it stays a while and then goes.
        self.segment_inputs = OrderedDict()
        self.trash_mutex = threading.RLock()
        self.on_works_deleted = None
        # names -> {name: [card names]} for pictures a character card keeps; the server sets it.
        self.works_in_use = None
        atexit.register(self.close)

    @staticmethod
    def _video_busy():
        from ..resident_process import OWNER
        return OWNER.active

    def video_ahead(self, begun=True):
        """Whether a picture gives way to a video: not to one that only waits for what other programs hold of the card. `begun`: False
        for one that would begin now (card_wait.aside)."""
        from ..card_wait import aside
        return not aside(begun) and self.video_busy()

    def busy(self):
        return self._busy or self.segmenting

    def lease_holder(self):
        """What holds engine.lock in this process, for a model download deciding whether to wait: 'picture' while a
        picture is made, 'idle' while the image worker only keeps or warms its model (its session holds the lock
        for its whole life), None when this process's image worker does not hold it."""
        with self.mutex:
            worker = self.worker
            if self.per_request or worker is None or worker.process.poll() is not None:
                return None
            return 'picture' if self._busy else 'idle'

    def show_idle(self):
        """Tell the downloader process, which only sees engine.lock held, whether the worker makes a picture (mutex held)."""
        if self.lease_root is not None:
            self.idle_sign.show(self.lease_root, self.lease_holder() == 'idle')

    @staticmethod
    def pack_checked(call, *args, **kwargs):
        """(value, problem): a model folder that cannot be read safely (a link leading nowhere) marks that model as
        failed with the reason and the next step, instead of failing the whole page."""
        try:
            return call(*args, **kwargs), None
        except image_pack.PackError as error:
            from ..failure_details import image_pack_error_code, image_pack_failure, image_pack_write_details
            code = image_pack_error_code(error)
            write = image_pack_write_details(error)
            return None, dict(state='failed', done=0, total=0, bytes_per_second=0, reason=code,
                              message_en=image_pack_failure(code, write=write)['detail'],
                              message_zh=image_pack_failure(code, zh=True, write=write)['detail'])

    def info(self):
        engine_root, machine = self.installation()
        spec = image_pack.catalog()
        root = machine['model_root']
        with self.mutex:
            self.lease_root = engine_root
            self.show_idle()
            # Every model's row of the table, also one whose download the launcher started.
            for model in image_model.MODELS:
                self._pack_installer(model, root, engine_root)
        ready, problem = self.pack_checked(image_pack.ready, root)
        ready = bool(ready)
        downloading = not ready and not problem and bool(self.pack_checked(image_pack.downloading, root, engine_root)[0])
        models = self.model_rows(machine, ready, downloading, problem)
        self.mark_reused(models, engine_root)
        blocked = self.remove_blocked(root, engine_root, downloading=downloading)
        for row in models:
            if row.get('available'):
                row['remove'] = self.removal_row(row['id'], root, blocked)
        return dict(ready=ready, model=spec['repo'], models=models,
                    checking=not ready and image_pack.checking(root),
                    downloading=downloading,
                    bytes=sum(row['bytes'] for row in spec['groups']['image']), busy=self.busy(),
                    max_images=MAX_IMAGES, sizes=self.size_tiers(machine), install=self.pack_state(ready, problem),
                    face_box=True,
                    segment=dict(ready=bool(self.pack_checked(image_pack.ready, root, group='segment')[0]),
                                 max_points=16, device='cpu', bytes=sum(row['bytes'] for row in image_pack.rows(group='segment')),
                                 install=self.segment_installer.state() if self.segment_installer else None),
                    disk_free_bytes=self.disk_free(machine['model_root']),
                    bytes_per_second=None if ready else observed_speed(engine_root), history_trash=True, history_save=True,
                    purposes=list(PURPOSES),
                    **({'unified_memory': True} if machine.get('device_backend') == 'mps' else {}))

    def mark_reused(self, models, engine_root):
        """A model whose files came from a folder the user keeps says so (and from where): it cannot be deleted here."""
        from .. import model_store
        try:
            kept = model_store.Store(engine_root).read()['rows']
        except OSError:
            return
        own = {image_model.QWEN: ('image-qwen',), image_model.MOSS: ('image-moss',),
               image_model.H3: tuple('image-' + tier for tier in image_pack.H3_TIERS)}
        for row in models:
            sources = sorted({path for key in own.get(row['id'], ()) for path in (kept.get(key, {}).get('reused') or ())})
            if sources and row.get('ready'):
                row['reused'] = True
                row['reused_from'] = sources

    def forget_stale_shared_failure(self, root):
        """A failure 'a file the video install shares differs' stays in memory until something replaces the installer.
        Repair runs in the launcher and may fix the file while this service keeps running (a ComfyUI the launcher did
        not start is not restarted), and the page has no button then: so the failure goes once the file is no longer the
        one it was recorded for: it is gone, or its identity (size, times, inode) differs from the record the check left.
        No record with the file still there (a link, an unreadable record) keeps the failure. No hashing here; the next
        download then checks the file for real and either finishes or reports it again."""
        installer = self.h3_installer
        if installer is None or getattr(installer, 'busy', False):
            return
        state = installer.state()
        if not isinstance(state, dict) or state.get('state') != 'failed' or state.get('reason') != 'shared_mismatch':
            return
        try:
            records = model_repair.read(image_pack.base(root))
            for row in image_pack.rows(group=H3_GROUP):
                if row.get('shared'):
                    path = image_pack.target(row, root)
                    record = records.get(str(path))
                    if os.path.lexists(path) and (record is None or model_repair.same_identity(model_repair.identity(path), record)):
                        return                      # still the file that failed (or no way to tell: a link, no record)
        except (OSError, ValueError):
            return
        installer.forget()

    def model_rows(self, machine, qwen_ready, qwen_downloading, qwen_problem=None):
        """Both picture models for the page: installed, or being fetched with the bytes still to download."""
        root = machine['model_root']
        mac = sys.platform == 'darwin'
        if not mac:
            self.forget_stale_shared_failure(root)
        # Read before the installers' own states: a model whose turn comes meanwhile then says queued once more, not missing.
        with self.mutex:
            waiting = self._waiting_packs()
            active = self._active_pack()
        h3_ready, h3_problem = False, None
        if not mac:
            h3_ready, h3_problem = self.pack_checked(image_pack.ready, root, group=H3_GROUP)
            h3_ready = bool(h3_ready)
        h3_status = {} if h3_ready or mac or h3_problem else image_pack.status(root, group=H3_GROUP)
        installer = self.h3_installer
        h3_state = None if h3_ready or installer is None else installer.state()
        h3_active = h3_state is not None and h3_state['state'] in ('running', 'paused_for_generation')
        h3_outside = (None if h3_active or h3_ready or mac or h3_problem or self._active_pack() is not None
                      else self.outside_download(root, h3_status))
        qwen_state = None if qwen_ready else self.pack_state(False, qwen_problem)
        qwen_status = {} if qwen_ready or qwen_problem else image_pack.status(root)
        h3_rows = image_pack.rows(group=H3_GROUP)
        queued = dict(state='queued', done=0, total=0, bytes_per_second=0)
        rows = [dict(id=image_model.H3, label='MiniMax H3 Image', available=not mac, ready=h3_ready,
                     downloading=h3_active, sizes=['standard', 'high'], max_images=H3_MAX_IMAGES,
                     bytes_total=sum(r['bytes'] for r in h3_rows) if mac else h3_status.get('total_bytes', 0),
                     bytes=h3_status.get('bytes', 0), bytes_done=(h3_outside or h3_state or {}).get('done', 0),
                     bytes_needed=h3_status.get('remaining_bytes', 0),
                     checking=bool(h3_status.get('checking')),
                     shared_bytes=sum(r['bytes'] for r in h3_rows if r.get('shared')),
                     blocked_by=active if active == image_model.QWEN and not h3_ready else None,
                     install=None if mac else queued if image_model.H3 in waiting else h3_outside or self.pack_row(self.h3_installer, h3_ready, h3_problem))]
        if mac:
            rows[0]['unavailable_reason'] = 'platform'
        rows.append(dict(id=image_model.QWEN, label='Qwen-Image 2.1', available=True, ready=qwen_ready, max_images=MAX_IMAGES,
                         downloading=qwen_downloading and active in (None, image_model.QWEN) and image_model.QWEN not in waiting,
                         bytes_total=sum(row['bytes'] for row in image_pack.catalog()['groups']['image']),
                         bytes_done=(qwen_state or {}).get('done', 0), bytes_needed=qwen_status.get('remaining_bytes', 0),
                         checking=bool(qwen_status.get('checking')),
                         shared_bytes=0,
                         blocked_by=active if active == image_model.H3 and not qwen_ready else None,
                         install=queued if image_model.QWEN in waiting else qwen_state))
        moss_ready, moss_problem = self.pack_checked(image_pack.ready, root, group=MOSS_GROUP)
        moss_ready = bool(moss_ready)
        moss_status = {} if moss_ready or moss_problem else image_pack.status(root, group=MOSS_GROUP)
        moss_state = None if moss_ready or self.moss_installer is None else self.moss_installer.state()
        moss_active = moss_state is not None and moss_state['state'] in ('running', 'paused_for_generation')
        moss_rows = image_pack.rows(group=MOSS_GROUP)
        rows.append(dict(id=image_model.MOSS, label='MOSS-Image', available=not mac, ready=moss_ready,
                         downloading=moss_active, sizes=['standard', 'high'], max_images=0,
                         bytes_total=moss_status.get('total_bytes', sum(r['bytes'] for r in moss_rows)),
                         bytes=moss_status.get('bytes', 0), bytes_done=(moss_state or {}).get('done', 0),
                         bytes_needed=moss_status.get('remaining_bytes', 0), shared_bytes=0,
                         blocked_by=active if active not in (None, image_model.MOSS) and not moss_ready else None,
                         install=None if moss_ready else queued if image_model.MOSS in waiting
                         else self.pack_row(self.moss_installer, moss_ready, moss_problem)))
        if mac:
            rows[-1]['unavailable_reason'] = 'platform'
        return rows

    @staticmethod
    def outside_download(root, status):
        """The row of a download another process makes (the launcher's first install): the bytes already on the disk,
        read from the files, as it holds the pack's lease. The lease is the whole pack's, so it counts only while this
        service has no download of its own."""
        done, total = status.get('downloaded_bytes', 0), status.get('total_bytes', 0)
        if not 0 < done < total or not image_pack.downloading(root):
            return None
        return dict(state='running', done=done, total=total, bytes_per_second=0, outside=True)

    def _active_pack(self):
        """The image model this engine is downloading now (running or waiting for a video), or None."""
        return next(iter(self._packs_in('running', 'paused_for_generation')), None)

    def _waiting_packs(self):
        """The image models whose download waits for another model's to end."""
        return self._packs_in('queued')

    def _packs_in(self, *states):
        return [model for model, installer in ((image_model.H3, self.h3_installer), (image_model.QWEN, self.pack_installer),
                                               (image_model.MOSS, self.moss_installer))
                if installer is not None and installer.state()['state'] in states]

    @staticmethod
    def disk_free(root):
        """Free bytes on the volume that holds the models, read from the nearest existing folder; None if unknown."""
        path = Path(root)
        try:
            while not path.exists() and path != path.parent:
                path = path.parent
            return int(shutil.disk_usage(path).free)
        except (OSError, ValueError):
            return None

    @staticmethod
    def unified_total(machine):
        """Total memory of a Mac whose Apple GPU shares it; None for a separate card."""
        if machine.get('device_backend') != 'mps':
            return None
        from ..system import system_memory
        try:
            return int(system_memory()['total_bytes'])
        except (OSError, KeyError, TypeError, ValueError):
            return None

    def size_tiers(self, machine):
        """The sizes this card offers: the standard one always, the high one only with enough card memory."""
        unified = self.unified_total(machine)
        if unified is not None:
            from .image_policy import unified_budget
            total = unified_budget(unified)
        else:
            total = self.card_total(machine)
        return ['standard', 'high'] if total and total >= HIGH_SIZE_MIN_TOTAL else ['standard']

    def card_total(self, machine, *, for_programs=False):
        """All the memory of the separate card pictures are made on, or None when it cannot be read.

        ``for_programs`` leaves out what the driver keeps for itself, as the engine's own total does.
        """
        if machine.get('device_backend', 'cuda') != 'cuda':
            return None
        from ..background_room import Gpu
        from ..gpu_budget import open_bounded

        def read():
            gpu = Gpu(machine.get('gpu_uuid'))
            try:
                memory = gpu.memory()
                if not memory:
                    return None
                if not for_programs:
                    return memory[1]
                reserved = gpu.reserved()
                return memory[1] - (UNREAD_RESERVE if reserved is None else reserved)
            finally:
                gpu.close()
        try:
            return open_bounded(read, .5)
        except (OSError, RuntimeError, AttributeError, ValueError):
            return None

    def reference_room(self, value):
        """How many of the reference pictures this computer can use in one H3 picture: never fewer than given.

        ``max`` None and ``more`` true: the page keeps the model's own limit. What a card really has room for shows only
        when the picture is made, which reads the references smaller, or makes it smaller, before it gives up.

        The pictures are ``images`` (names) or, before they are uploaded, ``sizes``: [width, height] as seen upright.
        """
        def pixels(size):
            return (isinstance(size, (list, tuple)) and len(size) == 2
                    and all(type(side) is int and 1 <= side <= 65535 for side in size))
        sizes, names = value.get('sizes'), value.get('images')
        given = names if sizes is None else sizes
        if (not isinstance(given, list) or len(given) > H3_MAX_IMAGES or not pixels((value.get('width'), value.get('height')))
                or sizes is not None and not all(map(pixels, sizes))):
            raise ValueError('invalid_request')
        for name in names if given is names else ():
            self.media_path(name)
        return dict(max=None, more=True)

    def pack_state(self, ready, problem=None):
        """Progress of the Qwen-Image download this page started, in both languages for a failure."""
        return self.pack_row(self.pack_installer, ready, problem)

    @staticmethod
    def pack_row(installer, ready, problem=None):
        """Progress of one picture-model download; a failure carries both languages and the report id. A model
        folder that cannot be read safely shows as that failure unless a download of it is under way."""
        if ready:
            return None
        value = installer.state() if installer is not None else dict(state='idle')
        # Done, and the files are not there: they were removed since, so nothing of it is left to go on with.
        if value['state'] in ('idle', 'done') or problem and value['state'] not in ('running', 'paused_for_generation', 'failed'):
            return problem
        from ..failure_details import image_pack_failure, image_pack_unexpected
        row = dict(state=value['state'], done=value.get('done', 0), total=value.get('total', 0),
                   bytes_per_second=round(value.get('bytes_per_second', 0)), **({'offline': True} if value.get('offline') else {}),
                   **({'phase': 'verify', 'verify_done': value.get('verify_done'), 'verify_total': value.get('verify_total')}
                      if value.get('phase') == 'verify' else {}))
        if value['state'] == 'paused_for_generation':
            # What it waits for, in the page's own words: a video, a picture, or another task on the card.
            row['reason'] = value.get('reason') or 'busy_engine'
        if value['state'] == 'failed':
            said = {name: value.get(name) for name in ('write', 'stage', 'error')}
            row.update(reason=value.get('reason'), message_en=image_pack_failure(value.get('reason'), **said)['detail'],
                       message_zh=image_pack_failure(value.get('reason'), zh=True, **said)['detail'])
            unexpected = image_pack_unexpected(value.get('reason'), said['stage'], said['error'])
            if unexpected:      # the same sentence as the language files hold it, with the name apart
                row['message_key'] = dict(zip(('en', 'zh', 'error'), unexpected))
            if value.get('report_id'):
                row['report_id'] = value['report_id']
        return row

    def _pack_installer(self, model, root, engine_root):
        attribute = {image_model.H3: 'h3_installer', image_model.MOSS: 'moss_installer'}.get(model, 'pack_installer')
        installer = getattr(self, attribute)
        if installer is None or installer.root != root or installer.engine_root != engine_root:
            installer = image_download.Download(root, engine_root=engine_root, group=self.model_group(model) or 'image',
                                                busy=self.video_busy, holder=self.lease_holder)
            setattr(self, attribute, installer)
        return installer

    def pack_stands(self, model):
        """How the download of a picture model stands: 'here', 'running', 'failed', 'missing' or 'stopped' by the person; None while another
        program downloads, for which model it does not say; 'here' too for a model this computer does not run, which the request itself says."""
        if model not in image_model.MODELS or model != image_model.QWEN and sys.platform == 'darwin':
            return 'here'
        engine_root, machine = self.installation()
        with self.mutex:
            state = self._pack_installer(model, machine['model_root'], engine_root).state()['state']
        if state in ('running', 'queued', 'paused_for_generation'):
            return 'running'
        if self._pack_ready(model, machine['model_root']):
            return 'here'
        with self.mutex:
            own = self._active_pack() is not None or self._waiting_packs()
        if not own and self.pack_checked(image_pack.downloading, machine['model_root'], engine_root)[0]:
            return None
        return {'failed': 'failed', 'cancelled': 'stopped'}.get(state, 'missing')

    def hands_over(self):
        """Whether a request would be turned down at this moment, and taken in a while (admit)."""
        with self.mutex:
            return bool(self.segmenting or self.yielding and not self.yielding_idle)

    def cancelled_pack(self, model=None):
        """The model whose download 'cancel' stops."""
        return model or self._active_pack() or next(iter(self._waiting_packs()), image_model.QWEN)

    def _pack_ready(self, model, root):
        """Not ready when its folder cannot be read safely either: the download then stops with the reason."""
        group = self.model_group(model)
        return bool(self.pack_checked(image_pack.ready, root, **({'group': group} if group else {}))[0])

    @staticmethod
    def model_group(model):
        """The installer group of a picture model; None for Qwen-Image, whose files are the default group."""
        return {image_model.H3: H3_GROUP, image_model.MOSS: MOSS_GROUP}.get(model)

    def remove_blocked(self, root, engine_root, downloading=None):
        """Why a picture model cannot be removed now, or None: the first of 'generating' (a picture or a video made or
        waiting), 'downloading' (a model downloaded or checked), 'installing' (an installation or update) and 'other'
        (another task holds the card: the prompt model, dubbing, stems, the background compile, another removal).
        An idle picture worker is no reason: removal hands it back first. downloading: what info() already knows of a
        download by another process (it probes the pack lease only for a pack that is not ready); None probes it here,
        as removing does."""
        with self.mutex:
            if self.busy() or self.pending or self.video_busy():
                return 'generating'
            installer = self.segment_installer
            if (self._active_pack() is not None or self._waiting_packs()
                    or installer is not None and installer.state()['state'] in ('running', 'paused_for_generation')):
                return 'downloading'
            removing = any(remover.state()['state'] == 'running' for remover in self.removers.values())
            idle_worker = self.lease_holder() == 'idle'
        if downloading is None:
            downloading = bool(self.pack_checked(image_pack.downloading, root, engine_root)[0])
        if downloading or image_pack.checking(root):
            return 'downloading'
        # Only a lock file that exists can be held; asking about one never creates it (or its folder).
        if engine_root is not None and any((Path(engine_root) / name).is_file() and image_pack._lease_held(Path(engine_root) / name)
                                           for name in ('setup.lock', 'launcher/host-setup.lock')):
            return 'installing'
        if removing or (not idle_worker and image_pack.engine_state(engine_root) == 'running'):
            return 'other'
        return None

    def removal_row(self, model, root, blocked):
        """What removing a picture model would do, for its row in Settings: the bytes it frees (only files FreeVideo
        downloaded and nobody changed), the files kept (named from the model folder, at most five) and why it waits;
        with the last removal of this model, its state and result. None when nothing of it can be removed."""
        group = self.model_group(model)
        plan, problem = self.pack_checked(image_pack.removal_plan, root, **({'group': group} if group else {}))
        remover = self.removers.get(model)
        state = remover.state() if remover is not None else None
        # Delete is offered when it frees something worth it: a weight of its own, or at least REMOVE_LEAST bytes (a
        # stopped download keeps what it fetched in .partial files, which Delete clears). The few bytes of records that
        # resume a download alone are not worth a Delete.
        kinds = image_pack._kinds(group or 'image')
        weights = plan is not None and any(kinds.get(entry['file']) == 'weight' for entry in plan['files'])
        if not (weights or plan is not None and plan['bytes'] >= REMOVE_LEAST) and state is None:
            return None
        kept = list((plan or {}).get('skipped') or [])
        row = dict(bytes=(plan or {}).get('bytes', 0), kept=len(kept), kept_files=kept[:5], blocked=blocked)
        if state is not None:
            row['state'] = state['state']
            if state['state'] == 'done':
                result = state.get('result') or {}
                row['result'] = dict(released_bytes=result.get('released_bytes', 0),
                                     kept=len(result.get('skipped') or []), kept_files=(result.get('skipped') or [])[:5],
                                     in_use=len(result.get('in_use') or []), in_use_files=(result.get('in_use') or [])[:5])
            elif state['state'] == 'failed':
                from ..failure_details import image_pack_failure, image_pack_unexpected
                reason, said = state.get('reason'), {name: state.get(name) for name in ('write', 'stage', 'error')}
                unexpected = image_pack_unexpected(reason, said['stage'], said['error'])
                row['failure'] = dict(reason=reason, report_id=state.get('report_id'),
                                      message_en=image_pack_failure(reason, **said)['detail'],
                                      message_zh=image_pack_failure(reason, zh=True, **said)['detail'],
                                      **(dict(message_key=dict(zip(('en', 'zh', 'error'), unexpected))) if unexpected else {}))
        return row

    def remove_model(self, model):
        """Remove a picture model's own files from Settings, without closing FreeVideo: unless something is under way
        (remove_blocked), an idle picture worker hands the card back first, then image_pack.remove runs in the
        background. Returns info()."""
        if model not in image_model.MODELS or (model != image_model.QWEN and sys.platform == 'darwin'):
            raise ValueError('invalid_request')
        engine_root, machine = self.installation()
        root = machine['model_root']
        if self.remove_blocked(root, engine_root) is None:
            # The same hand-back the prompt model uses: a picture being made is never cut off.
            self.stop_for_generation(only_idle=True, reason='model_removed')
            with self.mutex:
                if self.remove_blocked(root, engine_root) is None:
                    group = self.model_group(model)
                    self._pack_installer(model, root, engine_root).forget()
                    remover = image_pack.Installer(root, engine_root=engine_root, **({'group': group} if group else {}))
                    self.removers[model] = remover
                    remover.start('remove')
        return self.info()

    def pack_action(self, action, *, group='image', model=None):
        """Start or cancel an image model download from the page; it yields to a running video.

        `model` names the H3 Image pack (Qwen-Image is the default). The model table (image_download.Download) fetches one
        at a time: asking for the second while the first downloads queues it, and it starts when the first ends."""
        engine_root, machine = self.installation()
        root = machine['model_root']
        if model is not None and model not in image_model.MODELS:
            raise ValueError('invalid_request')
        if model == image_model.H3:
            if sys.platform == 'darwin':
                raise ValueError('invalid_request')
            group = H3_GROUP
        if model == image_model.MOSS:
            if sys.platform == 'darwin':
                raise ValueError('invalid_request')
            group = MOSS_GROUP
        with self.mutex:
            if group == 'segment':
                installer = self.segment_installer
                if action == 'cancel':
                    if installer is not None:
                        installer.cancel()
                elif installer is not None and installer.state()['state'] == 'paused_for_generation':
                    installer.continue_anyway()
                elif (not self.pack_checked(image_pack.ready, root, group=group)[0]
                      and not self.pack_checked(image_pack.downloading, root, engine_root)[0]):
                    if installer is None or installer.root != root or installer.engine_root != engine_root:
                        installer = image_pack.Installer(root, engine_root=engine_root, busy=self.video_busy, holder=self.lease_holder, group=group)
                        self.segment_installer = installer
                    installer.start('install', background=True)
                return self.info()
            target = {H3_GROUP: image_model.H3, MOSS_GROUP: image_model.MOSS}.get(group, image_model.QWEN)
            if action == 'cancel':
                if model is None:
                    target = self.cancelled_pack()
                self._pack_installer(target, root, engine_root).cancel()
            elif self._pack_installer(target, root, engine_root).state()['state'] == 'paused_for_generation':
                # Asked again while it waits for the card: the user wants the download now, beside whatever runs.
                self._pack_installer(target, root, engine_root).continue_anyway()
            elif not self._pack_ready(target, root):
                self._pack_installer(target, root, engine_root).start('install', background=True)
        return self.info()

    def media_path(self, name):
        """Shared input-name and symlink policy for generation and point selection."""
        directory = Path(self.input_directory()).resolve()
        folder, _, leaf = name.rpartition('/') if isinstance(name, str) else ('', '', '')
        if (not isinstance(name, str) or not leaf or name.startswith('/') or leaf in ('.', '..')
                or folder not in ('', 'freevideo-image', PAGE_FOLDER, DRAFT_FOLDER)
                or any(char in name for char in ('\\', ':', '\0'))):
            raise ValueError('invalid_media')
        parent = directory / folder if folder else directory
        path = parent / leaf
        if (parent.is_symlink() or path.is_symlink() or parent.resolve() != parent
                or path.resolve().parent != parent or not path.is_file()):
            raise ValueError('invalid_media')
        return str(path)

    def output_directory(self):
        directory = Path(self.input_directory()).resolve()
        output = directory / 'freevideo-image'
        if output.is_symlink() or output.resolve().parent != directory:
            raise ValueError('invalid_media')
        try:
            # A file where the folder goes (left by a copy, a sync tool or an old version) is moved aside, kept under
            # another name, and the folder made: the person is not asked to find it.
            if output.exists() and not output.is_dir():
                aside = output.with_name('freevideo-image.' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6] + '.moved')
                output.rename(aside)
                logging.getLogger(__name__).warning('image folder: a file was in its place, moved to %s', aside.name)
            output.mkdir(parents=True, exist_ok=True)
        except OSError as error:
            # A full disk is its own answer; a read-only folder is not a wrong setting.
            raise ValueError('disk_full' if ran_out(error) else 'output_unwritable') from None
        return output

    def output_path(self, named=False, suffix='.jpg'):
        """A new picture's path. Generated pictures get a readable name that the history lists: its second, and 01 to 99 in it. A plugin
        may make more than that at once: they go on in the seconds after it."""
        output = self.output_directory()
        if not named:
            return str(output / (uuid.uuid4().hex + '.png'))
        taken = lambda base: any(os.path.lexists(output / (base + other)) for other in ('.jpg', '.png', '.gif', '.webp'))
        for later in itertools.count():
            stamp = time.strftime('image-%Y%m%d-%H%M%S', time.localtime(time.time() + later))
            if taken(stamp + '-99'):
                continue
            for number in range(1, 100):
                base = '%s-%02d' % (stamp, number)
                if not taken(base):
                    return str(output / (base + suffix))

    def copy_directory(self):
        """Where the copy of a finished picture goes: the output folder of ComfyUI, in a folder named like the one the
        pictures are kept in. None when the user switched the copy off or no output folder is known."""
        try:
            from ..comfy_bridge import installation_root
            from ..output_settings import read
            if not read(installation_root())['image_copy']:
                return None
            output = Path(self.folders.get_output_directory()).resolve()
        except Exception:
            return None
        directory = output / 'freevideo-image'
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            return None
        return directory

    def copy_to_output(self, path):
        """Copy a finished picture into the output folder, as a file of its own (a link would let an edit there change
        the picture the library keeps). It belongs to the picture: works_deleted removes it. A copy that fails never
        fails the picture."""
        try:
            directory = self.copy_directory()
            if directory is None:
                return
            source = Path(path)
            target = directory / source.name
            if source.is_symlink() or not source.is_file() or target.is_symlink():
                return
            directory.mkdir(parents=True, exist_ok=True)
            temporary = directory / ('.%s.%s.partial' % (source.name, uuid.uuid4().hex[:8]))
            try:
                shutil.copyfile(source, temporary)
                shared_file.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        except Exception:
            logging.warning('[FreeVideo] Could not copy a picture into the output folder.', exc_info=True)

    def forget_copies(self, names):
        """Remove the copies in the output folder of pictures deleted for good; only the plain file of that name."""
        try:
            directory = self.copy_directory_any()
            if directory is None:
                return
            for name in names:
                target = directory / name.rpartition('/')[2]
                try:
                    if target.parent == directory and not target.is_symlink() and target.is_file():
                        target.unlink()
                except OSError:
                    logging.warning('[FreeVideo] Could not remove a picture copy in the output folder.', exc_info=True)
        except Exception:
            logging.warning('[FreeVideo] Could not remove the picture copies of deleted pictures.', exc_info=True)

    def copy_directory_any(self):
        """The copy folder whether or not copying is on now: a picture copied earlier is removed all the same."""
        try:
            output = Path(self.folders.get_output_directory()).resolve()
        except Exception:
            return None
        directory = output / 'freevideo-image'
        if directory.is_symlink() or not directory.is_dir():
            return None
        return directory

    @staticmethod
    def work_record(value, origin):
        """What a new picture keeps about where it came from: a picture of the history or a content id, the content ids
        of its prompt and references, and the prompt itself. Never a file name the user chose.

        The prompt is kept as text since 12-20 (#1548): a person reopening the library sees the words each picture was
        made from, as a video keeps its prompt.txt. It lives only in this record on this computer, goes out only to this
        computer's page (history()), and goes with the picture: the final delete drops the whole row."""
        record = dict(origin=origin)
        name = value.get('cast_name')
        if name is not None:
            if origin != 'cast' or not isinstance(name, str) or '\0' in name:
                raise ValueError('invalid_request')
            if name.strip():
                record['cast_name'] = name.strip()
        source = value.get('source')
        if source is not None:
            if not isinstance(source, str) or not WORK_SOURCE.fullmatch(source):
                raise ValueError('invalid_request')
            record['source'] = source
        prompt = value.get('prompt')
        if isinstance(prompt, str) and prompt.strip():
            # The keyed hash stays beside the text: when the last picture made with this prompt goes, the pages drop it
            # from their history of prompts too.
            from .. import private_store
            record['prompt_hash'] = private_store.name('prompt', prompt.strip())
            record['prompt'] = prompt.strip()[:RECORD_PROMPT_CHARS]
        prompt_ref = value.get('prompt_ref')
        if prompt_ref is not None:
            if not isinstance(prompt_ref, str) or not CONTENT_ID.fullmatch(prompt_ref):
                raise ValueError('invalid_request')
            record['prompt_ref'] = prompt_ref
        refs = value.get('reference_refs')
        if refs is not None:
            if (not isinstance(refs, list) or len(refs) > H3_MAX_IMAGES
                    or not all(isinstance(ref, str) and CONTENT_ID.fullmatch(ref) for ref in refs)):
                raise ValueError('invalid_request')
            record['reference_refs'] = list(refs)
        return record

    def keep_words(self, record):
        """A picture made larger outwards without words of its own goes on under the words of the one it was made from."""
        if not record or record['origin'] != 'expand' or 'prompt' in record or not record.get('source'):
            return
        source = self.records().get(record['source'].rsplit('/', 1)[-1], {})
        record.update({key: source[key] for key in ('prompt', 'prompt_hash') if isinstance(source.get(key), str)})

    @staticmethod
    def rows_of(path, strict):
        """What a history file holds. With ``strict``, for a file that is written back: one that is there and cannot be
        read is an error, never no rows, which would then be written over all of them."""
        try:
            return json.loads(shared_file.read_text(path, tries=shared_file.TRIES if strict else 1))
        except (FileNotFoundError, ValueError):
            return {}
        except OSError:
            if strict:
                raise
            return {}

    def records(self, output=None, strict=False):
        rows = self.rows_of((output or self.output_directory()) / RECORDS_FILE, strict)
        return {name: row for name, row in rows.items() if isinstance(row, dict)} if isinstance(rows, dict) else {}

    def note_record(self, path, record):
        """Keep a picture's record beside the model record; records of pictures that are gone are dropped."""
        if not record or set(record) == {'origin'} and record['origin'] == 'generate':
            return
        try:
            output = self.output_directory()
            rows = self.records(output, strict=True)
            rows[Path(path).name] = record
            # A picture waiting in the trash keeps its record: undo needs it, and the final delete forgets its prompt by it.
            present = {entry.name for entry in output.iterdir()} | self.trashed_names(output)
            save(output / RECORDS_FILE, {name: row for name, row in rows.items() if name in present}, durable=True)
        except (OSError, ValueError):
            pass

    @staticmethod
    def kept_reports(output):
        """Picture name -> the id of the report kept for it. The names alone say it: no file is read."""
        try:
            found = [REPORT_NAME.fullmatch(name) for name in os.listdir(output / REPORTS_FOLDER)]
        except OSError:
            return {}
        return {match[1]: match[2] for match in found if match}

    def keep_picture_report(self, path, report_id, report):
        """A picture's report stays as long as the picture, as a video's does. One that cannot be written costs only itself."""
        try:
            folder = self.output_directory() / REPORTS_FOLDER
            folder.mkdir(exist_ok=True)
            save(folder / ('%s.%s.json' % (Path(path).name, report_id)), report)
        except (OSError, TypeError, ValueError):
            logging.warning('[FreeVideo] Could not keep the report of a picture.', exc_info=True)

    def read_picture_report(self, report_id):
        try:
            output = self.output_directory()
            for name, kept in self.kept_reports(output).items():
                if kept == report_id:
                    value = json.loads((output / REPORTS_FOLDER / ('%s.%s.json' % (name, kept))).read_text(encoding='utf-8'))
                    return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            pass
        return None

    def failed_folder(self):
        return Path(self.installation()[0]) / 'logs' / FAILED_FOLDER

    def keep_failed_report(self, report_id, report):
        """The same report the page downloads, there after FreeVideo starts again and after more pictures than memory holds the
        reports of. Whatever goes wrong here costs only itself: what the person is told of the failure is made already."""
        try:
            folder = self.failed_folder()
            folder.mkdir(parents=True, exist_ok=True)
            partial = folder / (report_id + '.part')
            partial.write_text(json.dumps(report), encoding='utf-8')
            shared_file.replace(partial, folder / (report_id + '.json'), tries=3)     # the line may be waiting: a moment, not seconds
            self.drop_failed_reports(keep=report_id)
        except Exception:  # noqa: BLE001 - see above
            logging.warning('[FreeVideo] Could not keep the report of a failed picture.', exc_info=True)

    def read_failed_report(self, report_id):
        try:
            value = json.loads(shared_file.read_text(self.failed_folder() / (report_id + '.json'), tries=1))
        except Exception:  # noqa: BLE001 - not there, damaged, or no installation to look in: it is not kept
            return None
        return value if isinstance(value, dict) else None

    def drop_failed_reports(self, *, keep=None, gone=()):
        """Remove the ones past FAILED_KEPT or FAILED_SECONDS, and the ones that name a picture of ``gone``. ``keep``: the id
        just written, which a clock set back would make the oldest."""
        rows, now = [], time.time()
        try:
            folder = self.failed_folder()
            names = [name for name in os.listdir(folder) if FAILED_NAME.fullmatch(name)]
        except Exception:  # noqa: BLE001 - none kept yet
            return
        for name in names:
            path = folder / name
            try:
                if name[:32] != keep:
                    rows.append((path.stat().st_mtime, path))
            except OSError:
                pass
        rows.sort(key=lambda row: row[0], reverse=True)
        for index, (written, path) in enumerate(rows):
            try:
                drop = index >= FAILED_KEPT - (keep is not None) or now - written > FAILED_SECONDS
                if not drop and path.suffix == '.part':
                    drop = now - written > STAGING_LEFT       # a write that never ended
                if not drop and gone:
                    text = path.read_text(encoding='utf-8')
                    drop = any(json.dumps(leaf)[1:-1] in text for leaf in gone)
                if drop:
                    path.unlink(missing_ok=True)
            except (OSError, ValueError):
                pass  # still open on Windows: the next failure or look at the works removes it

    @classmethod
    def drop_reports(cls, output, gone):
        """Remove the reports of the pictures ``gone`` says are no longer there."""
        for name, report_id in cls.kept_reports(output).items():
            if gone(name):
                try:
                    (output / REPORTS_FOLDER / ('%s.%s.json' % (name, report_id))).unlink(missing_ok=True)
                except OSError:
                    pass  # still open on Windows: the next look at the works removes it

    def history_save(self, value):
        """Save the image editor's picture as a new work: the page uploads it to the request folder, it is written
        under the history's own name (PNG when it has transparency or is too long for JPEG, else JPEG) and the upload goes at once."""
        if not isinstance(value, dict):
            raise ValueError('invalid_request')
        name = value.get('image')
        if not isinstance(name, str) or not name.startswith(PAGE_FOLDER + '/') or not PAGE_UPLOAD.fullmatch(name):
            raise ValueError('invalid_media')
        try:
            record = self.work_record(value, 'editor')
            path = Path(self.media_path(name))
            if path.stat().st_size > SAVE_LIMIT:
                raise ValueError('too_large')
            from PIL import Image
            try:
                with open_picture(path) as image:
                    image.load()
                    clear = image.convert('RGBA') if image.mode in ('RGBA', 'LA', 'PA') or 'transparency' in image.info else None
                    transparent = clear is not None and clear.getchannel('A').getextrema()[0] < 255
                    # JPEG holds at most 65500 pixels a side; a longer picture is kept as PNG.
                    png = transparent or max(image.size) > 65500
                    target = Path(self.output_path(named=True, suffix='.png' if png else '.jpg'))
                    temporary = target.with_name('.%s.%s.partial' % (target.name, uuid.uuid4().hex[:8]))
                    try:
                        if png:
                            (clear if transparent else image.convert('RGB')).save(temporary, 'PNG')
                        else:
                            image.convert('RGB').save(temporary, 'JPEG', quality=95)
                        from ..file_ops import publish
                        publish(temporary, target)
                    finally:
                        temporary.unlink(missing_ok=True)
            except (OSError, Image.DecompressionBombError, SyntaxError) as error:
                # A full disk or a folder that cannot be written is not a wrong picture: each has its own answer.
                if isinstance(error, OSError) and ran_out(error):
                    raise ValueError('disk_full') from None
                if isinstance(error, OSError) and write_refused(error):
                    raise ValueError('output_unwritable') from None
                raise ValueError('invalid_media') from None
            self.note_record(target, record)
            self.copy_to_output(target)
        finally:
            self.remove_uploads([name])
        return dict(file='freevideo-image/' + target.name, name=target.name)

    def legacy_picture(self, path):
        """A picture from before generated names: a bare random name whose PNG is colour, since masks are grey."""
        if not LEGACY_NAME.fullmatch(path.name) or path.is_symlink() or not path.is_file():
            return False
        try:
            with path.open('rb') as handle:
                head = handle.read(26)
        except OSError:
            return False
        return head[:8] == b'\x89PNG\r\n\x1a\n' and head[25] in (2, 6)

    def history(self, offset=0, limit=None):
        """The pictures generated here, newest first, a page at a time (`more` says whether older ones remain); the
        folder is the record, so it outlives sessions. `origin`, `cast_name` and `prompt` come from the picture's
        record (this computer's page only, as every image-gen action); `report_id` is there when its run's report is kept."""
        if type(offset) is not int or offset < 0 or limit is not None and (type(limit) is not int or not 1 <= limit <= 1000):
            raise ValueError('invalid_request')
        limit = HISTORY_PAGE if limit is None else limit
        output = self.output_directory()
        named, older = [], []
        for entry in output.iterdir():
            if HISTORY_NAME.fullmatch(entry.name) and entry.is_file() and not entry.is_symlink():
                named.append(entry.name)
            elif self.legacy_picture(entry):
                try:
                    older.append((entry.stat().st_mtime, entry.name))
                except OSError:
                    pass
        names = sorted(named, reverse=True) + [name for _, name in sorted(older, reverse=True)]
        # A picture removed some other way (by hand, by a cleanup) takes its small copy for the grids with it now.
        from ..work_thumbnails import prune_pictures
        prune_pictures(self.input_directory(), present=set(names))
        # So does its report; one waiting in the trash keeps it, for when it is put back.
        # Looked at while nothing moves in or out of the trash: a picture on its way there is in neither place.
        listed = set(names)
        with self.trash_mutex:
            waiting = self.trashed_names(output)
            self.drop_reports(output, lambda name: name not in listed and name not in waiting and not (output / name).exists())
        self.drop_failed_reports()
        made, records, reports = self.made_by(output), self.records(output), self.kept_reports(output)

        def item(name):
            row = dict(file='freevideo-image/' + name, name=name)
            if name in made:
                row['model'] = made[name]
            kept = records.get(name, {})
            for key in ('origin', 'cast_name', 'prompt'):
                if isinstance(kept.get(key), str):
                    row[key] = kept[key]
            if name in reports:
                row['report_id'] = reports[name]
            if kept.get('origin') == 'plugin' and isinstance(kept.get('plugin'), str):
                # A picture a plugin's node made: which plugin and node, the work it was made from, and what the page called it.
                row['plugin_node'] = {key: kept[key][:120] for key in ('plugin', 'node', 'source', 'title') if isinstance(kept.get(key), str)}
            return row
        page = names[offset:offset + limit]
        return dict(items=[item(name) for name in page], more=offset + limit < len(names), total=len(names))

    @staticmethod
    def trashed_names(output):
        """The names of the pictures waiting in the trash."""
        entries = []
        for name in (TRASH, KEPT):
            try:
                entries += os.listdir(output / name)
            except OSError:
                pass
        return {found.group(1) for found in (re.fullmatch(r'%s-(.+)' % TRASH_BATCH.pattern, entry) for entry in entries) if found}

    @classmethod
    def made_by(cls, output, strict=False):
        """File name -> model id for the pictures that have a record; an unreadable file counts as no record."""
        rows = cls.rows_of(output / MODELS_FILE, strict)
        if not isinstance(rows, dict):
            return {}
        return {name: model for name, model in rows.items() if isinstance(model, str) and model in image_model.MODELS}

    def note_model(self, path, model):
        """Record the model that made a picture, and drop the records of pictures that are gone. A failed write only loses the label."""
        if model not in image_model.MODELS:
            return
        try:
            output = self.output_directory()
            rows = self.made_by(output, strict=True)
            rows[Path(path).name] = model
            present = {entry.name for entry in output.iterdir()} | self.trashed_names(output)
            save(output / MODELS_FILE, {name: value for name, value in rows.items() if name in present}, durable=True)
        except (OSError, ValueError):
            pass

    def history_path(self, name):
        """The picture a history name stands for; ValueError when it is none of ours, missing when it is already gone."""
        leaf = name.rpartition('/')[2] if isinstance(name, str) else ''
        if not (HISTORY_NAME.fullmatch(leaf) or LEGACY_NAME.fullmatch(leaf)) or name != 'freevideo-image/' + leaf:
            raise ValueError('invalid_media')
        path = self.output_directory() / leaf
        if path.is_symlink() or (path.exists() and not path.is_file()) or (
                LEGACY_NAME.fullmatch(leaf) and path.is_file() and not self.legacy_picture(path)):
            raise ValueError('invalid_media')
        return path

    def used_by_cards(self, names):
        """The cards that keep each of these pictures: a picture a card uses is not deleted from the library (the card
        holds no copy), so no picture stays behind in a card after it was deleted."""
        hook = getattr(self, 'works_in_use', None)
        if hook is None:
            return {}
        try:
            return {name: list(cards) for name, cards in hook(list(names)).items() if cards}
        except Exception:
            logging.warning('[FreeVideo] Could not tell which cards keep a picture.', exc_info=True)
            return {}

    def history_delete(self, name):
        path = self.history_path(name)
        if not path.is_file():
            raise ValueError('invalid_media')
        if self.used_by_cards([name]):
            raise ValueError('picture_in_use')
        path.unlink()
        self.works_deleted([name])
        return self.history()

    @staticmethod
    def video_prompts():
        """The prompt hashes the library's videos still use: a prompt a video keeps stays in the history."""
        try:
            from .. import comfy_library, host
            return comfy_library._kept_facts(Path(host.folders().get_output_directory()) / 'FreeVideo')[1]
        except Exception:
            return set()

    def works_deleted(self, names):
        """What only a deleted picture had goes with it: its model record, the files and caches it held, and (through
        the hook the server sets) its library card and ComfyUI's record of the request."""
        from .. import private_store
        names = [name for name in names if isinstance(name, str)]
        if not names:
            return
        self.forget_copies(names)
        try:
            output = self.output_directory()
            rows = self.made_by(output)
            gone = {name.rpartition('/')[2] for name in names}
            if gone & set(rows):
                save(output / MODELS_FILE, {name: model for name, model in rows.items() if name not in gone}, durable=True)
            records = self.records(output)
            if gone & set(records):
                kept = {name: row for name, row in records.items() if name not in gone}
                save(output / RECORDS_FILE, kept, durable=True)
                kept_prompts = {row.get('prompt_hash') for row in kept.values()} | self.video_prompts()
                private_store.forget_prompts({row.get('prompt_hash') for name, row in records.items() if name in gone}
                                             - kept_prompts - {None})
            # A write that could not replace its file (Windows: a reader held it) leaves its staging copy, which would
            # still hold a gone picture's prompt: the records' and the trash batches' copies go with the picture.
            self.drop_staging(output, RECORDS_FILE + '.')
            self.drop_reports(output, gone.__contains__)
            self.drop_staging(output / REPORTS_FOLDER, '')
            self.drop_failed_reports(gone=gone)
            with self.trash_mutex:
                for trash in self.trash_folders():
                    self.drop_staging(trash, '.pending-')
        except (OSError, ValueError):
            pass
        try:
            from .. import private_refs
            input_root = self.input_directory()
            from .. import work_thumbnails
            for name in names:
                # What the engine made of the picture (its small copy for the grids) goes with what it held.
                work_thumbnails.release('image:' + name.rpartition('/')[2], input_root)
            private_refs.release_owner(['image:' + name.rpartition('/')[2] for name in names], input_root=input_root)
        except (OSError, ValueError):
            logging.warning('[FreeVideo] Could not release what a deleted picture held.', exc_info=True)
        from .. import work_tags
        work_tags.forget('image:' + name for name in names)
        # The failure reports kept in memory for the page drop the ones about these pictures.
        leaves = [name.rpartition('/')[2] for name in names]
        with self.mutex:
            for report_id in [key for key, report in self.reports.items()
                              if (text := json.dumps(report, default=str)) and any(leaf in text for leaf in leaves)]:
                self.reports.pop(report_id, None)
        hook = getattr(self, 'on_works_deleted', None)
        if hook is not None:
            try:
                hook(names)
            except Exception:
                logging.warning('[FreeVideo] Could not remove what a deleted picture left elsewhere.', exc_info=True)

    # Deleting from the page: the pictures move to freevideo-image/.deleted at once and go for good UNDO_SECONDS
    # later, also when the page is closed meanwhile; a restart finishes what an earlier run left. Those kept for
    # Recently deleted move to freevideo-image/.recently-deleted.
    def trash_directory(self, name=TRASH):
        trash = self.output_directory() / name
        if trash.is_symlink() or (trash.exists() and not trash.is_dir()):
            raise ValueError('invalid_media')
        trash.mkdir(exist_ok=True)
        return trash

    @staticmethod
    def drop_staging(folder, prefix, now=None):
        """Remove the staging copies monitoring.save left in ``folder`` for files named ``prefix``…: plain files only,
        and only one STAGING_LEFT seconds old (a write in progress takes milliseconds; one that old failed)."""
        now = time.time() if now is None else now
        try:
            entries = os.listdir(folder)
        except OSError:
            return
        for entry in entries:
            path = Path(folder) / entry
            if not (entry.startswith(prefix) and entry.endswith('.tmp')):
                continue
            try:
                if path.is_symlink() or not path.is_file() or now - path.stat().st_mtime < STAGING_LEFT:
                    continue
                path.unlink()
            except OSError:
                logging.warning('[FreeVideo] A staging copy of the picture records could not be removed yet.')

    def trash_folders(self):
        """The trash folders there are: Recently deleted's and the ten-second undo's."""
        output = self.output_directory()
        return [output / name for name in (KEPT, TRASH)
                if (output / name).is_dir() and not (output / name).is_symlink()]

    def batch_record(self, token):
        """The record of a batch, in whichever trash folder has it."""
        name = '.pending-%s.json' % token
        for trash in self.trash_folders():
            if (trash / name).exists():
                return trash / name
        return self.trash_directory() / name

    # What the history says about a picture (its record and model) travels in a kept batch's record: 0.6 drops the
    # entries of pictures it cannot see.
    def notes_of(self, value, leaves):
        """The ``records`` and ``models`` of a batch record that belong to ``leaves``."""
        notes = {}
        for key in ('records', 'models'):
            noted = value.get(key)
            if isinstance(noted, dict):
                notes[key] = {leaf: noted[leaf] for leaf in leaves if leaf in noted}
        return notes

    def current_notes(self, leaves):
        output = self.output_directory()
        return self.notes_of(dict(records=self.records(output), models=self.made_by(output)), leaves)

    def put_back_notes(self, value, leaves):
        """Write down again what a batch record knows about ``leaves`` and the history no longer does."""
        output = self.output_directory()
        notes = self.notes_of(value, leaves)
        for key, filename, read in (('records', RECORDS_FILE, self.records), ('models', MODELS_FILE, self.made_by)):
            if not notes.get(key):
                continue
            try:
                rows = read(output, strict=True)
                missing = {leaf: noted for leaf, noted in notes[key].items() if leaf not in rows}
                if missing:
                    save(output / filename, {**rows, **missing})
            except (OSError, ValueError):
                logging.warning('[FreeVideo] Could not write back what a restored picture was made with.', exc_info=True)

    def history_trash(self, names, keep=False):
        if not isinstance(names, list) or not names:
            raise ValueError('invalid_request')
        with self.trash_mutex:
            trash = self.trash_directory(KEPT if keep else TRASH)
            token = '%d-%s' % (time.time_ns(), secrets.token_hex(3))
            moved, failed = [], []
            kept = self.used_by_cards([name for name in names if isinstance(name, str)])
            manifest = trash / ('.pending-%s.json' % token)
            record = dict(due=time.time() + UNDO_SECONDS + UNDO_GRACE)
            if keep:
                record = dict(due=time.time() + KEEP_DAYS * 86400, deleted=time.time(), keep=True)
                # Named before they move: a stop half way leaves them in Recently deleted, not taken for left-overs.
                planned = [name.rpartition('/')[2] for name in names if isinstance(name, str)]
                planned = [leaf for leaf in dict.fromkeys(planned)
                           if HISTORY_NAME.fullmatch(leaf) or LEGACY_NAME.fullmatch(leaf)]
                record.update(self.current_notes(planned))
                save(manifest, dict(record, items=planned))
            for name in dict.fromkeys(names):
                try:
                    path = self.history_path(name)
                except ValueError:
                    failed.append(dict(file=name if isinstance(name, str) else '', reason='invalid'))
                    continue
                if name in kept:
                    failed.append(dict(file=name, reason='card', cards=kept[name]))
                    continue
                target = trash / ('%s-%s' % (token, path.name))
                try:
                    path.rename(target)
                except FileNotFoundError:
                    failed.append(dict(file=name, reason='missing'))
                    continue
                except OSError as error:
                    # In use, no permission or a full disk: each is something else for the user to do.
                    failed.append(dict(file=name, reason=file_reason(error, write=True)))
                    continue
                moved.append(path.name)
            if moved:
                # A kept batch's record has to outlive a power cut as long as the pictures it names.
                save(manifest, dict(record, items=moved, **self.notes_of(record, moved)), durable=keep)
                if not keep:
                    timer = threading.Timer(UNDO_SECONDS + UNDO_GRACE + 1, self.finish_trash)
                    timer.daemon = True
                    timer.start()
            else:
                manifest.unlink(missing_ok=True)
        return dict(self.history(), batch=token if moved else None, undo_seconds=UNDO_SECONDS,
                    deleted=['freevideo-image/' + leaf for leaf in moved], failed=failed,
                    **({'keep_days': KEEP_DAYS} if keep else {}))

    def history_undo(self, token):
        if not isinstance(token, str) or not TRASH_BATCH.fullmatch(token):
            raise ValueError('invalid_request')
        with self.trash_mutex:
            manifest = self.batch_record(token)
            trash = manifest.parent
            try:
                value = json.loads(shared_file.read_text(manifest))
            except (OSError, ValueError):
                raise ValueError('undo_expired') from None
            output = self.output_directory()
            kept, back = [], []
            for leaf in value.get('items', []):
                if not isinstance(leaf, str) or not (HISTORY_NAME.fullmatch(leaf) or LEGACY_NAME.fullmatch(leaf)):
                    continue
                source, target = trash / ('%s-%s' % (token, leaf)), output / leaf
                try:
                    if not os.path.lexists(target):
                        source.rename(target)
                        back.append(leaf)
                        continue
                except OSError:
                    pass
                kept.append(leaf)
            self.put_back_notes(value, back)
            if kept:
                # Undo never deletes: it stays in Recently deleted, to be restored another time.
                if not value.get('keep'):
                    value.update(due=time.time() + KEEP_DAYS * 86400, deleted=time.time(), keep=True)
                save(manifest, dict(value, items=kept, **self.notes_of(value, kept)), durable=True)
            else:
                manifest.unlink(missing_ok=True)
        return self.history()

    def finish_trash(self, *, everything=False):
        """Delete for good the batches whose undo time is over (with ``everything``, also those of an earlier run that
        are not kept for Recently deleted), and pictures a stopped deletion moved without a record. Returns the names
        deleted."""
        with self.trash_mutex:
            try:
                self.move_kept()
                folders = self.trash_folders()
            except (OSError, ValueError):
                return []
            return [name for trash in folders for name in self.finish_trash_folder(trash, everything)]

    def move_kept(self):
        """Take the pictures Recently deleted holds out of .deleted, where an earlier 0.7 put them. The record is
        written in the new folder before anything moves, and each side's record then names what is there: a move that
        fails or stops half way leaves every picture listed, and the next call goes on. The caller holds the trash
        mutex."""
        old = self.output_directory() / TRASH
        if old.is_symlink() or not old.is_dir():
            return
        for entry in sorted(os.listdir(old)):
            found = re.fullmatch(r'\.pending-(%s)\.json' % TRASH_BATCH.pattern, entry)
            if not found:
                continue
            try:
                value = json.loads((old / entry).read_text(encoding='utf-8'))
                if not value.get('keep') or time.time() >= float(value['due']):
                    continue
                leaves = [leaf for leaf in value['items']
                          if isinstance(leaf, str) and (HISTORY_NAME.fullmatch(leaf) or LEGACY_NAME.fullmatch(leaf))]
                new = self.trash_directory(KEPT)
                try:
                    there = json.loads((new / entry).read_text(encoding='utf-8'))
                except FileNotFoundError:
                    there = dict(items=[])
                there_leaves = [leaf for leaf in there['items'] if leaf not in leaves]
                notes = self.current_notes(leaves)
                for source in (there, value):
                    for key, noted in self.notes_of(source, there_leaves + leaves).items():
                        notes.setdefault(key, {}).update(noted)

                def record(names):
                    return dict(value, items=names, **self.notes_of(notes, names))

                save(new / entry, record(there_leaves + leaves), durable=True)
                files = {leaf: '%s-%s' % (found.group(1), leaf) for leaf in leaves}
                for leaf in leaves:
                    try:
                        if os.path.lexists(old / files[leaf]) and not os.path.lexists(new / files[leaf]):
                            os.rename(old / files[leaf], new / files[leaf])
                    except OSError:
                        logging.warning('[FreeVideo] Could not move a picture of Recently deleted yet.')
                left = [leaf for leaf in leaves if os.path.lexists(old / files[leaf])]
                held = there_leaves + [leaf for leaf in leaves if os.path.lexists(new / files[leaf])]
                if held:
                    save(new / entry, record(held), durable=True)
                else:
                    (new / entry).unlink()
                if left:
                    save(old / entry, record(left), durable=True)
                else:
                    (old / entry).unlink()
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                logging.warning('[FreeVideo] Could not move a batch of Recently deleted yet.', exc_info=True)

    def finish_trash_folder(self, trash, everything):
        """One trash folder's part of ``finish_trash``; the caller holds the trash mutex."""
        try:
            entries = sorted(os.listdir(trash))
        except OSError:
            return []
        held, due = set(), []
        for entry in entries:
            found = re.fullmatch(r'\.pending-(%s)\.json' % TRASH_BATCH.pattern, entry)
            if not found:
                continue
            try:
                value = json.loads((trash / entry).read_text(encoding='utf-8'))
                leaves = [leaf for leaf in value.get('items', []) if isinstance(leaf, str)]
                late = (everything and not value.get('keep')) or time.time() >= float(value.get('due', 0))
            except (OSError, ValueError, TypeError, AttributeError):
                # A record that cannot be read removes nothing while its batch may still be kept (``KEEP_DAYS``
                # from when it was written); the files carry the batch in their names.
                try:
                    late = time.time() >= (trash / entry).stat().st_mtime + KEEP_DAYS * 86400
                except OSError:
                    late = False
                if not late:
                    held.update(name for name in entries if name.startswith(found.group(1) + '-'))
                leaves = []
            # A picture that never left, or is back, is not being deleted, whatever an old record says.
            pairs = [(found.group(1), leaf) for leaf in leaves
                     if os.path.lexists(trash / ('%s-%s' % (found.group(1), leaf)))
                     or not os.path.lexists(trash.parent / leaf)]
            if late:
                # Its prompt is forgotten by the picture's record, which 0.6 may have dropped meanwhile.
                if leaves:
                    self.put_back_notes(value, [leaf for _, leaf in pairs])
                due += pairs
                (trash / entry).unlink(missing_ok=True)
            else:
                held.update('%s-%s' % pair for pair in pairs)
        for entry in entries:
            found = re.fullmatch(r'(%s)-(.+)' % TRASH_BATCH.pattern, entry)
            if found and entry not in held and (found.group(1), found.group(2)) not in due:
                due.append((found.group(1), found.group(2)))
        return self.purge_trash(due, trash.name)

    def purge_trash(self, pairs, folder=TRASH):
        from .. import private_store
        deleted = []
        input_root = self.input_directory()
        for token, leaf in pairs:
            if not (HISTORY_NAME.fullmatch(leaf) or LEGACY_NAME.fullmatch(leaf)):
                continue
            relative = 'freevideo-image/%s/%s-%s' % (folder, token, leaf)
            status, _ = private_store.safe_remove(input_root, relative, patterns=[re.compile(re.escape(relative))], folders=0)
            if status in ('removed', 'gone'):
                deleted.append('freevideo-image/' + leaf)
        self.works_deleted(deleted)
        return deleted

    # Recently deleted: what the kept batches hold, one picture at a time.
    def kept_pictures(self):
        """(manifest, record, leaf) of each picture Recently deleted holds; the caller holds the trash mutex."""
        for trash, entry in [(trash, entry) for trash in self.trash_folders() for entry in sorted(os.listdir(trash))]:
            found = re.fullmatch(r'\.pending-(%s)\.json' % TRASH_BATCH.pattern, entry)
            if not found:
                continue
            try:
                value = json.loads((trash / entry).read_text(encoding='utf-8'))
                if not value.get('keep'):
                    continue
                leaves = list(value['items'])
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue
            for leaf in leaves:
                if (isinstance(leaf, str) and (HISTORY_NAME.fullmatch(leaf) or LEGACY_NAME.fullmatch(leaf))
                        and os.path.lexists(trash / ('%s-%s' % (found.group(1), leaf)))):
                    yield trash / entry, value, leaf

    def history_trashed(self):
        """What Recently deleted holds, newest first: each picture with its batch, when it went, when it goes for good
        and its bytes."""
        self.finish_trash()
        rows = {}
        with self.trash_mutex:
            for manifest, value, leaf in self.kept_pictures():
                token = manifest.name[len('.pending-'):-len('.json')]
                try:
                    size = os.lstat(manifest.parent / ('%s-%s' % (token, leaf))).st_size
                    expires = float(value['due'])
                    deleted = float(value.get('deleted', expires - KEEP_DAYS * 86400))
                except (OSError, KeyError, TypeError, ValueError):
                    continue
                rows[leaf] = dict(file='freevideo-image/' + leaf, batch=token, deleted_at=deleted, expires_at=expires,
                                  bytes=size)
        items = sorted(rows.values(), key=lambda row: (row['deleted_at'], row['file']), reverse=True)
        return dict(keep_days=KEEP_DAYS, items=items, bytes=sum(row['bytes'] for row in items))

    def split_kept(self, names, **changes):
        """Give the chosen pictures of each kept batch a record of their own with ``changes``; returns (batch names,
        chosen names found). The new record is written first, so a stop in between names a picture twice, never not
        at all."""
        if (not isinstance(names, list)
                or not all(isinstance(name, str) and name.startswith('freevideo-image/')
                           and (HISTORY_NAME.fullmatch(name[16:]) or LEGACY_NAME.fullmatch(name[16:])) for name in names)):
            raise ValueError('invalid_request')
        chosen = {name[16:] for name in names}
        tokens, found = [], []
        with self.trash_mutex:
            batches = {}
            for manifest, value, leaf in self.kept_pictures():
                if leaf in chosen:
                    batches.setdefault(manifest, (value, []))[1].append(leaf)
            for manifest, (value, leaves) in batches.items():
                trash = manifest.parent
                old = manifest.name[len('.pending-'):-len('.json')]
                token = '%d-%s' % (time.time_ns(), secrets.token_hex(3))
                save(trash / ('.pending-%s.json' % token),
                     dict(value, items=leaves, **self.notes_of(value, leaves), **changes))
                # The files carry their batch in their names. One that cannot be renamed stays with the old record.
                moved = []
                for leaf in leaves:
                    try:
                        (trash / ('%s-%s' % (old, leaf))).rename(trash / ('%s-%s' % (token, leaf)))
                        moved.append(leaf)
                    except OSError:
                        pass
                left = [leaf for leaf in value['items'] if leaf not in moved]
                if left:
                    save(manifest, dict(value, items=left, **self.notes_of(value, left)))
                else:
                    manifest.unlink(missing_ok=True)
                tokens.append(token)
                found += ['freevideo-image/' + leaf for leaf in moved]
        return tokens, found

    def history_restore(self, names):
        tokens, found = self.split_kept(names)
        for token in tokens:
            self.history_undo(token)
        output = self.output_directory()
        restored = sorted(name for name in found if (output / name[16:]).is_file())
        return dict(self.history(), restored=restored)

    def history_purge(self, names):
        """Delete these pictures of Recently deleted for good now."""
        found = self.split_kept(names, due=0)[1]
        self.finish_trash()
        return dict(self.history(), removed=sorted(found))

    def history_delete_many(self, names):
        """Delete each picture on its own; the ones that stay are listed with why (busy, missing, invalid)."""
        if not isinstance(names, list):
            raise ValueError('invalid_request')
        failed, deleted = [], []
        kept = self.used_by_cards([name for name in names if isinstance(name, str)])
        for name in dict.fromkeys(names):
            try:
                path = self.history_path(name)
            except ValueError:
                failed.append(dict(file=name if isinstance(name, str) else '', reason='invalid'))
                continue
            if name in kept:
                failed.append(dict(file=name, reason='card', cards=kept[name]))
                continue
            try:
                path.unlink()
            except FileNotFoundError:
                failed.append(dict(file=name, reason='missing'))
            except OSError:
                failed.append(dict(file=name, reason='busy'))
            else:
                deleted.append(name)
        self.works_deleted(deleted)
        return dict(self.history(), failed=failed)

    def history_open(self, name=None):
        """Show the folder in the file manager of this machine; with a picture's name, that picture in it (selected
        where the file manager can be asked to: Windows)."""
        if name is not None:
            picture = self.history_path(name)
            if not picture.is_file():
                return dict(opened=False, missing=True)
            from ..editor_export import reveal_file
            return dict(opened=True) if reveal_file(picture) else dict(opened=False, folder=str(picture.parent))
        folder = str(self.output_directory())
        if os.name == 'nt':
            # The shell can block for good without a desktop session (SSH, service); never wait on it here.
            failure = []

            def show():
                try:
                    os.startfile(folder)
                except OSError as error:
                    failure.append(error)
            thread = threading.Thread(target=show, name='history-open', daemon=True)
            thread.start()
            thread.join(2)
            if failure:
                raise failure[0]
        else:
            from ..windows_ux import open_folder
            if not open_folder(folder):
                return dict(opened=False, folder=folder)  # the page tells the user where the images are
        return dict(opened=True)

    def close_segment_worker(self):
        from .. import processes
        with self.mutex:
            session, self.segment_worker = self.segment_worker, None
        if session is not None:
            processes.stop(session.process, grace=1)
            session.process.wait()
            session.close()

    def spawn_segment_worker(self, root, machine):
        from .. import processes
        row = image_pack.rows(group='segment')[0]
        command = processes.module_command('freevideo_engine.image_gen.segment_worker',
                    image_pack.target(row, machine['model_root']), '--idle-seconds', 45.)
        command[0] = machine['comfy_python']
        env = dict(self.environment(root), CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='',
                   OMP_NUM_THREADS='4', MKL_NUM_THREADS='4', OPENBLAS_NUM_THREADS='4')
        return Worker(processes.popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                      stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                      supervise=True, start_new_session=True))

    def held_tokens(self):
        """The private_store tokens of the pictures a queued or running job, or a recent point selection, still reads."""
        from .. import private_store
        with self.mutex:
            names = [name for kept in self.uploads.values() for name in kept] + list(self.segment_inputs) + list(self.held_elsewhere() or ())
        return {found for found in map(private_store.classify, names) if found}

    def note_segment_input(self, name, now=None):
        """Keep the picture a point selection read for SEGMENT_KEEP seconds after its last use; older ones go."""
        now = time.monotonic() if now is None else now
        stale = []
        with self.mutex:
            if isinstance(name, str) and PAGE_UPLOAD.fullmatch(name):
                self.segment_inputs.pop(name, None)
                self.segment_inputs[name] = now
            while self.segment_inputs and (len(self.segment_inputs) > SEGMENT_INPUTS
                                           or now - next(iter(self.segment_inputs.values())) > SEGMENT_KEEP):
                stale.append(self.segment_inputs.popitem(last=False)[0])
            held = {held for kept in self.uploads.values() for held in kept}
        self.remove_uploads([old for old in stale if old not in held and old != name])

    def clean_page_uploads(self, *, older=PAGE_UPLOAD_KEEP, now=None):
        """Remove the pictures of jobs that ended without this process seeing them end (a restart, a closed
        program), when no job here holds them. Only the page's own temporary names; returns how many went."""
        from .. import private_store
        now = time.time() if now is None else now
        try:
            root = Path(self.input_directory())
        except (OSError, ValueError):
            return 0
        names = []
        for folder, prefix in ((root / PAGE_FOLDER, PAGE_FOLDER + '/'), (root, ''), (root / DRAFT_FOLDER, DRAFT_FOLDER + '/')):
            try:
                if folder.is_symlink() or not folder.is_dir():
                    continue
                names += [prefix + leaf for leaf in os.listdir(folder)
                          if PAGE_UPLOAD.fullmatch(prefix + leaf) or DRAFT_NAME.fullmatch(prefix + leaf)]
            except OSError:
                continue
        elsewhere = self.held_elsewhere()
        if elsewhere is None:
            return 0
        with self.mutex:
            held = {name for kept in self.uploads.values() for name in kept} | set(self.segment_inputs) | elsewhere
        removed = 0
        for name in names:
            try:
                if name in held or now - os.lstat(root / name).st_mtime < older:
                    continue
            except OSError:
                continue
            removed += private_store.safe_remove(root, name)[0] == 'removed'
        return removed

    def segment(self, value):
        """Immediate admission, no waiting queue. The HTTP caller runs this off its event loop."""
        from .segment import validate_points
        from ..locking import runtime_lock
        if not isinstance(value, dict):
            raise ValueError('invalid_request')
        validate_points(value.get('points'))
        path = self.media_path(value.get('image'))
        self.note_segment_input(value.get('image'))
        with self.mutex:
            if self.closed:
                raise ValueError('closed')
            if self.yielding and not self.yielding_idle or self.video_ahead(False):
                raise ValueError('busy_video')
            if self.yielding or self.busy() or self.line_waits():
                raise ValueError('busy')
            try:
                root, machine = self.installation()
            except (OSError, ValueError):
                raise ValueError('segment_not_installed') from None
            try:
                if not image_pack.ready(machine['model_root'], group='segment'):
                    raise ValueError('segment_not_installed')
            except (OSError, image_pack.PackError):
                raise ValueError('segment_not_installed') from None
            self.segmenting = True
            self.segment_stop.clear()
            self.segment_done.clear()
            # Reap the idle Qwen worker before taking its runtime lease.
            self.session_stop.set()
            thread = self.thread
        try:
            if thread is not None:
                thread.join()
            output = self.output_path()
            with runtime_lock(Path(root) / 'engine.lock', inherit=False):
                from ..steward import STEWARD
                try:   # the small model's room: the idle compile and the video warm-up let go of the card
                    STEWARD.make_room('upscale')
                except Exception:  # noqa: BLE001 - only frees memory early
                    pass
                for attempt in range(2):
                    with self.mutex:
                        if self.closed or self.segment_stop.is_set() or self.yielding or self.video_ahead():
                            raise ValueError('busy_video')
                        session = self.segment_worker
                        if session is not None and session.process.poll() is not None:
                            self.close_segment_worker()
                            session = None
                        if session is None:
                            session = self.segment_worker = self.spawn_segment_worker(root, machine)
                    accepted = False
                    deadline = time.monotonic() + INFERENCE_TIMEOUT
                    try:
                        session.send(action='generate', image=path, points=value['points'], path=output)
                        while True:
                            if self.closed or self.segment_stop.is_set() or self.yielding or self.video_ahead():
                                raise ValueError('busy_video')
                            if time.monotonic() >= deadline:
                                raise ValueError('timeout')
                            try:
                                row = session.rows.get(timeout=.1)
                            except queue.Empty:
                                continue
                            if row is None:
                                raise WorkerIdleExit()
                            if row.get('phase') == 'accepted':
                                accepted = True
                            elif row.get('phase') == 'result':
                                if row.get('path') != output or not Path(output).is_file():
                                    raise ValueError('worker_exit')
                                return dict(mask='freevideo-image/' + Path(output).name)
                            elif row.get('phase') == 'error':
                                raise ValueError(row['code'] if row.get('code') in ERRORS else 'generation_failed')
                    except (BrokenPipeError, WorkerIdleExit):
                        self.close_segment_worker()
                        if accepted or attempt:
                            raise ValueError('worker_exit') from None
        except BlockingIOError:
            raise ValueError('busy') from None
        except Exception:
            self.close_segment_worker()
            if self.segment_stop.is_set():
                raise ValueError('busy_video') from None
            raise
        finally:
            with self.mutex:
                self.segmenting = False
                self.segment_done.set()
                self.queue_wake.set()

    def face_box(self, value):
        """The faces in an uploaded picture, found on the CPU at once: no queue, no graphics card, and the upload stays."""
        if not isinstance(value, dict):
            raise ValueError('invalid_request')
        path = self.media_path(value.get('image'))
        from .. import engine_helper
        from .face_box import WeightsError
        try:
            return engine_helper.call('faces', str(path))
        except WeightsError:
            logging.warning('[FreeVideo] The face detector weights are missing or changed; faces are not looked for.')
            raise ValueError('model_unreadable') from None

    def expanded(self, value):
        """A request to paint more around a picture (expand.py), as the request for the picture the model paints: the words, the
        size and the one picture. What to show around it may be left out."""
        images = value.get('images')
        if (not isinstance(images, list) or len(images) != 1 or value.get('model') not in (None, image_model.QWEN)
                or any(value.get(name) is not None for name in ('mask', 'cast_view', 'layout'))
                or not isinstance(value.get('prompt', ''), str)):
            raise ValueError('invalid_request')
        path = self.media_path(images[0])
        self.readable(path)
        try:
            size = shown_size(path)
        except OSError:
            raise ValueError('invalid_media') from None
        frame = expand.frame_for(value['expand'], size)
        width, height = expand.canvas((frame['width'], frame['height']), expand.MOST_PAINTED)
        return dict(value, prompt=expand.words(value.get('prompt')), width=width, height=height, model=image_model.QWEN, expand=frame)

    def request(self, value):
        if not isinstance(value, dict):
            raise ValueError('invalid_request')
        if value.get('expand') is not None:
            value = self.expanded(value)
        prompt = value.get('prompt')
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError('invalid_prompt')
        # A picture is asked for: a generation started (the creation panel's first-run examples stop, first_generation.py).
        from .. import first_generation
        first_generation.mark()
        model = value.get('model')
        if model is not None and model not in image_model.MODELS:
            raise ValueError('invalid_request')
        if model == image_model.H3 and value.get('cast_view') == 'back':
            # A character's back is looked at and drawn again for Qwen-Image only (back_view.py): H3 Image makes it once.
            value = {name: item for name, item in value.items() if name != 'cast_view'}
        loras = []
        if 'loras' in value and model != image_model.H3:
            # A LoRA works with the model it was made for; a request that names none is Qwen-Image's.
            loras, needed = resolve_selection(value['loras'], folders=self.folders)
            if needed and (model or image_model.QWEN) != needed:
                raise ValueError(NEEDS[needed])
            if needed == image_model.MOSS and any(value.get(name) for name in ('images', 'mask', 'cast_view')):
                raise ValueError('lora_words_only')
        asked = [value.get(name) for name in ('width', 'height')]
        dimensions, smaller = list(asked), False
        if model == image_model.H3:
            # A shape under 4 MP is asked for again at 4 MP in the same proportion.
            if any(type(size) is not int or size < 256 for size in dimensions):
                raise ValueError('invalid_dimensions')
            dimensions = list(image_model.at_least_four_megapixels(model, *dimensions))
            smaller = dimensions[0] * dimensions[1] > image_model.MOST_PIXELS[model] or max(dimensions) > image_model.MOST_SIDE
            if any(value.get(name) is not None for name in ('mask', 'cast_view', 'loras')):
                raise ValueError('invalid_request')
        else:
            if any(type(size) is not int or size < 256 for size in dimensions):
                raise ValueError('invalid_dimensions')
            if model == image_model.MOSS and (value.get('images')
                    or any(value.get(name) is not None for name in ('mask', 'cast_view'))):
                raise ValueError('invalid_request')
            smaller = dimensions[0] * dimensions[1] > image_model.most_pixels(model, bool(value.get('images')), dimensions[0] / dimensions[1])
        if smaller:
            # Larger than this model can make: the same shape at its largest, and the job says both sizes.
            dimensions = list(image_model.within_most(model, *dimensions, bool(value.get('images'))))
        seed = value.get('seed')
        if seed is not None and (type(seed) is not int or not -2**63 <= seed < 2**64):
            raise ValueError('invalid_seed')
        images = value.get('images')
        if images is None:
            images = []
        if not isinstance(images, list):
            raise ValueError('invalid_media')
        if len(images) > (H3_MAX_IMAGES if model == image_model.H3 else MAX_IMAGES):
            raise ValueError('too_many_images')
        paths = [self.media_path(name) for name in images]
        for path in paths:
            self.readable(path)
        mask = value.get('mask')
        mask_path = None
        if mask is not None:
            # The region to change: a mask drawn on the picture being edited, the first one.
            if not paths:
                raise ValueError('invalid_media')
            mask_path = self.media_path(mask)
            # A mask of another size is not refused: the worker scales it to the picture (nearest, so it stays a mask).
            self.readable(mask_path)
            try:
                across, down = shown_size(paths[0])
            except OSError:
                raise ValueError('invalid_media') from None
            # What is made is laid over that picture: in another shape it would be stretched there. A side may be off by
            # the 32 pixels it is rounded to.
            width, height, ratio = *dimensions, across / down
            if min(abs(width - height * ratio), abs(height - width / ratio)) >= 32:
                dimensions = list(image_model.size_for(model or image_model.QWEN, ratio, width * height))
        cast_view = value.get('cast_view')
        if cast_view is not None and (cast_view != 'back' or len(paths) != 1 or mask_path is not None):
            raise ValueError('invalid_request')
        if loras:
            from ..lora_triggers import apply_triggers
            prompt = apply_triggers(prompt, loras, folders=self.folders)
        purpose = value.get('purpose')
        if purpose is not None and purpose not in PURPOSES:
            raise ValueError('invalid_request')
        # Cut to whole steps, an H3 Image size can fall under 4 MP again (2060 x 2040).
        dimensions = list(image_model.at_least_four_megapixels(model, *(size // 32 * 32 for size in dimensions)))
        layout = value.get('layout')
        if layout is not None:
            # Boxes drawn on the picture (MOSS only): written against the size actually made, so each box covers the
            # same part of the picture as on the page. The prompt is the caption of the whole picture.
            if model != image_model.MOSS:
                raise ValueError('invalid_request')
            from .moss_layout import LayoutError, compile_layout
            try:
                prompt = compile_layout(prompt, layout, *dimensions)
            except LayoutError as error:
                raise ValueError(error.code) from None
        result = dict(prompt=prompt, width=dimensions[0], height=dimensions[1],
                      steps=image_model.STEPS[model or image_model.QWEN], seed=seed, images=paths, **(dict(mask=mask_path) if mask_path else {}),
                      **(dict(cast_view='back') if cast_view == 'back' else {}),
                      # The picture that was made larger stays as it is in the file too: no JPEG.
                      path=self.output_path(named=True, **(dict(suffix='.png') if value.get('expand') else {})),
                      **(dict(expand=value['expand']) if value.get('expand') else {}),
                      **(dict(loras=loras) if loras else {}), **(dict(model=model) if model else {}))
        if smaller:
            result['fitted'] = dict(width=dimensions[0], height=dimensions[1], reason='model',
                                    requested=dict(width=asked[0], height=asked[1]))
        # Leave room for action, kind and the small size-fit record added at dispatch.
        if loras and len(json.dumps(result, ensure_ascii=True).encode('utf-8')) > LINE_LIMIT - 1024:
            raise ValueError('invalid_loras')
        return result

    def start(self, action, value, page=False):
        """``page``: a page waits for this picture by itself; the task list asks again for the ones it sends."""
        try:
            return self.admit(action, value, page)
        except BaseException:
            # A request turned away at the door leaves no job to clean up after it.
            images = value.get('images') if isinstance(value, dict) else None
            if isinstance(images, list):
                self.remove_uploads([*images[:REPORT_LIMIT], value.get('mask')])
            raise

    def admit(self, action, value, page=False):
        taken = self.take_in(action, value, page)
        if self.line is not None:
            self.line.write(taken['job'])
        return taken

    def off_the_line(self, key):
        """Called with the lock held as a picture ends. What ends because FreeVideo is closing stays for the next start."""
        if self.line is not None and not self.closed:
            self.line.end(key)

    def take_in(self, action, value, page):
        if action not in ('generate', 'compose'):
            raise ValueError('invalid_request')
        request = value.get('request') if isinstance(value, dict) else None
        request = request if isinstance(request, str) and 0 < len(request) <= 64 else None
        if request is not None:
            with self.mutex:
                if request in self.request_jobs:
                    return dict(job=self.request_jobs[request])
        context = Context(action, value)
        context.work_record = (self.work_record(value, 'expand' if value.get('expand') is not None
                                                else PURPOSE_ORIGIN.get(value.get('purpose'), 'generate'))
                               if isinstance(value, dict) else None)
        self.keep_words(context.work_record)
        context.note_start()
        with self.mutex:
            if self.closed:
                raise ValueError('closed')
            if request is not None and request in self.request_jobs:
                return dict(job=self.request_jobs[request])     # sent twice at once, by the page and by what waited for the model
            if self.segmenting:
                raise ValueError('busy')
            # A worker that leaves only because it was idle: the picture waits in the line until it is gone.
            if self.yielding and not self.yielding_idle:
                context.set_machine(self.last_machine)
                raise FailureError(self.failed('busy_video', context, video_busy=True))
            video = self.video_ahead(False)
            raw = deepcopy(value)
            paused = self.paused()
            held = paused and self.held_back(raw)
            waiting = (video or self.yielding or self.busy() or held or self.line_waits(paused)
                       or self.thread is not None and self.thread.is_alive() and self.session_stop.is_set())
            batch = self.batch_value(raw)
            root, machine, prepared = self.prepare(action, raw, context, waiting=waiting)
            if raw.get('remember') is True:
                # Only the picture page asks for this; the Agent's own choice leaves the page's menu alone.
                image_model.remember(machine['model_root'], raw.get('model'))
            key = secrets.token_urlsafe(24)
            self.uploads[key] = [name for name in [*(raw.get('images') or []), raw.get('mask')] if isinstance(name, str)]
            if batch is not None:
                self.batch_of[key] = batch
            if self.line is not None:
                from ..canvas_origin import DEVICE
                self.line.add(key, action, raw, bool(DEVICE.get()))
            # A job that ended and was never read keeps its entry: past REPORT_LIMIT of those, the oldest one's
            # pictures go. A waiting or running job keeps its own however long the line is.
            live = {key, *(waiting_job['key'] for waiting_job in self.pending), self.key if self.busy() else key}
            ended = [name for name in self.uploads if name not in live]
            for old in ended[:max(0, len(self.uploads) - REPORT_LIMIT)]:
                self.drop_uploads(old)
            if waiting:
                self.pending.append(dict(key=key, action=action, value=raw, context=context, page=page,
                                         state=dict(phase='queued', queued_behind='video' if video else 'image',
                                                    queue_position=len(self.pending) + 1, **(dict(held=True) if held else {}))))
                self.line_peak = max(self.line_peak, len(self.pending))
                self.watch_line(self.pending[-1])
            else:
                self.begin(key, root, machine, prepared, context, dict(key=key, action=action, value=raw, context=context, page=page))
            if request is not None:
                self.request_jobs[request] = key
                if len(self.request_jobs) > REQUESTS_KEPT:
                    for old in [name for name, job in self.request_jobs.items() if job not in live][:len(self.request_jobs) - REQUESTS_KEPT]:
                        del self.request_jobs[old]
            return dict(job=key)

    def prepare(self, action, value, context, *, waiting=False):
        """Validate at admission and again at dispatch, against the original request."""
        try:
            root, machine = self.installation()
        except (OSError, ValueError) as error:
            raise FailureError(self.failed('pack_missing', context, error=error)) from None
        context.set_machine(machine)
        self.last_machine = machine
        try:
            model = value.get('model') if isinstance(value, dict) else None
            h3 = model == image_model.H3
            # A model this computer does not run (H3 Image on a Mac) is said so; its files are not looked for.
            if h3 and sys.platform == 'darwin':
                raise ValueError('model_unavailable')
            moss = model == image_model.MOSS
            if not image_pack.ready(machine['model_root'], group=self.model_group(model) or 'image'):
                raise ValueError('pack_missing')
            if (h3 or moss) and action != 'generate':
                raise ValueError('invalid_request')
            requested = {name: value.get(name) for name in ('width', 'height')} if isinstance(value, dict) else {}
            if action == 'compose':
                from . import compose
                value = compose.build(value, self.input_directory())
            value = self.request(value)
            value['kind'] = context.kind
            if h3:
                # What the worker needs to run the video text encoder for this prompt and to plan against the card.
                value['h3'] = dict(encoder=machine.get('encoder'), comfy_root=machine.get('comfy_root'),
                                   comfy_python=machine.get('comfy_python'), model_paths=machine.get('model_paths'),
                                   resident_endpoint=self.resident_endpoint())
            context.update_request(value)
            # H3 Image plans its own residency in the worker; the Qwen plan below does not describe it.
            context.plan = None if h3 or moss else self.preflight(machine, value, fit=not waiting, reading=context.gpu_reading)
            # Live free memory while another job owns the GPU is advisory. Keep
            # the original request for dispatch, when the owner has released it.
            # A card estimated to be too full is tried all the same, at the least size (preflight): only a real shortage
            # ends a picture. An Apple GPU has the computer's own memory, which must not run out: it is watched (MemoryWatch).
            if 'fitted' in value:
                value['fitted']['requested'] = requested
                context.update_request(value)
            return root, machine, value
        except ValueError as error:
            if str(error) in INVALID_ERRORS:
                raise
            code = str(error) if str(error) in ERRORS else classify_exception(error)
            raise FailureError(self.failed(code, context, error=error)) from None
        except Exception as error:
            raise FailureError(self.failed(classify_exception(error), context, error=error)) from None

    def warm(self, value):
        """Get ready for the picture the page is setting up ({model, level, mode}); no prompt or picture is sent.

        ``level`` 'light' (the default: the page was opened or touched) reads the model files ahead and, for H3
        Image, puts the shared text encoder on the card. 'full' (a picture is likely next) also loads the model as a
        picture leaves it. ``mode`` 'eager' (the default) may start a model that is not loaded; 'conservative' only
        keeps ready a model this worker already holds. Never a job and never in the way of one: skipped while video
        or a picture is running or queued, while the card is being given to video, or when the plan says the model
        does not fit. Nothing about a warm-up shows on the page until a picture is asked for.

        ``beside`` (the view was opened, nothing more): a full warm-up only into room that is free; where loading
        the model would give back the video models the resident worker keeps, it reads the files ahead instead."""
        if (not isinstance(value, dict) or value.get('model') not in image_model.MODELS
                or value.get('level', 'light') not in WARM_LEVELS or value.get('mode', 'eager') not in WARM_MODES
                or not isinstance(value.get('beside', False), bool)):
            raise ValueError('invalid_request')
        model, level = value['model'], value.get('level', 'light')
        h3 = model == image_model.H3
        if level == 'full' and value.get('beside'):
            # Read before the mutex: it may ask the resident worker what it holds.
            try:
                if self.takes_video_room(self.installation()[1], model):
                    level = 'light'
            except (OSError, ValueError, RuntimeError):
                level = 'light'

        def skipped(reason):
            return dict(warm='skipped', reason=reason)

        with self.mutex:
            if self.closed:
                return skipped('closed')
            if self.segmenting or self._busy or self.line_waits():
                return skipped('busy')
            if self.thread is not None and self.thread.is_alive() and self.session_stop.is_set():
                return skipped('busy')
            try:
                video = self.yielding or self.video_busy()
            except Exception:
                video = True
            if video:
                return skipped('video_busy')
            from ..oom_guard import foreground_busy
            if foreground_busy():
                return skipped('busy')
            alive = self.thread is not None and self.thread.is_alive()
            if alive and self.worker is not None and self.worker.owed:
                # Still loading for a stopped picture: it would drop this row.
                return dict(warm='loading', level=level) if self.worker.loads == model else skipped('busy')
            from ..idle_release import let_go
            if (value.get('mode') == 'conservative' or let_go()) and not (alive and self.loaded_model == model):
                return skipped('not_loaded')
            try:
                root, machine = self.installation()
            except (OSError, ValueError):
                return skipped('pack_missing')
            if not image_pack.ready(machine['model_root'], group=self.model_group(model) or 'image'):
                return skipped('pack_missing')
            from .image_policy import UNIFIED_MIN_TOTAL
            unified = self.unified_total(machine)
            if unified is not None and unified < UNIFIED_MIN_TOTAL:
                return skipped('memory')
            row = dict(action='warm', model=model, level=level, keep_seconds=keep.keep_seconds(keep.path(root)))
            if h3:
                row['files'] = self.warm_files(machine)
                row['place_encoder'] = self.h3_resident(machine)
            elif level == 'light':
                row['files'] = self.model_files(machine, model)
            elif model == image_model.MOSS:
                pass    # a MOSS picture is not planned like Qwen's (no preflight): its warm-up is not either
            else:
                try:
                    plan = self.preflight(machine, dict(images=[], width=1024, height=1024))
                except Exception:
                    return skipped('memory')
                if plan is not None and not plan['feasible']:
                    return skipped('memory')
            # The same model already held: the row still goes, to keep it and the encoder ready for longer.
            ready = alive and self.loaded_model == model
            if level == 'full':
                self.loaded_model = model
                self.warm_full.clear()
                self.loading_full = True
                self.loading_asked = time.monotonic()
            if not alive:
                self.session_stop = threading.Event()
                self.end_reason = None
                self.requests = queue.Queue()
                self.thread = threading.Thread(target=self.work, args=(root, machine),
                                               name='freevideo-image-gen', daemon=True)
            self.requests.put(row)
            if not alive:
                try:
                    self.thread.start()
                except Exception:   # the system gives no new thread just now: nothing was loaded
                    self.thread = self.loaded_model = None
                    self.loading_full = False
                    return skipped('memory')
            return dict(warm='ready' if ready else 'loading', level=level)

    def unwarm(self):
        """The page left the picture view: the worker goes back to the wait a picture would have left."""
        with self.mutex:
            if self.thread is not None and self.thread.is_alive() and not self.session_stop.is_set():
                self.requests.put(dict(action='unwarm', keep_seconds=keep.keep_seconds(keep.path(self.habit_root))))
        return dict(warm='cancelled')

    def drain_warm(self, session):
        """Read the rows a worker without a job sends about a warm-up; nothing else arrives between jobs."""
        while True:
            try:
                row = session.rows.get_nowait()
            except queue.Empty:
                return
            if row is None:
                # The end of the pipe stays for whoever reads next.
                session.rows.put(None)
                return
            if session.owed and session.settle(row):
                continue
            if isinstance(row, dict) and row.get('phase') == 'room':
                self.room_answer = row
                self.room_answered.set()
            if isinstance(row, dict) and row.get('phase') == 'warmed':
                self.warm_facts = row
                if row.get('level') == 'full':
                    self.warm_full.set()
                    with self.mutex:
                        self.loading_full = False

    def wait_warm(self, timeout):
        """Wait until the worker reports a full warm-up done, the session ends, or ``timeout`` seconds pass; True
        when it reported."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.warm_full.wait(.25):
                return True
            with self.mutex:
                if self.thread is None or not self.thread.is_alive():
                    return False
        return False

    def worker_alive(self):
        """True while a picture worker process runs."""
        with self.mutex:
            process = self.process
        return process is not None and process.poll() is None

    def installed_models(self):
        """The picture models whose files are installed."""
        _, machine = self.installation()
        return [model for model, group in ((image_model.H3, H3_GROUP), (image_model.QWEN, 'image'))
                if image_pack.ready(machine['model_root'], group=group)]

    def place_encoder(self, root, machine, env, descriptor, stop=None):
        """Put H3 Image's text encoder on the card in the resident worker, as it idles after a video, and wait for it.
        ``stop`` (default: the session's) ends it: the warm-up passes one that is also set by a picture asked for
        meanwhile, which loads the encoder itself (a speculative placement can be slower than that load). A video
        or another user of the lease stops the session and with it the placement, so they wait only for the worker
        to yield. Returns the worker's report."""
        from .. import resident_process
        from ..comfy_bridge import source_root
        from ..hardware import detect
        from ..idle_encoder import place_now
        from ..policy import choose
        endpoint = self.resident_endpoint()
        if endpoint is None:
            return dict(state='skipped', reason='no resident worker')
        hardware = detect()
        # Without the kernel checks, as encode.run plans a picture's prompt: they are of the video model's kernels.
        policy = choose(hardware, allow_capacity_trial=True)
        directory = Path(endpoint).parent
        environment = dict(env, PYTHONPATH=str(source_root()))
        environment.pop(resident_process.ENV, None)
        return place_now(endpoint, dict(encoder=machine.get('encoder'), comfy_root=machine.get('comfy_root'),
                                        model_paths=machine.get('model_paths')),
                         descriptor=descriptor, environment=environment, directory=directory,
                         gpu_budget_bytes=policy.gpu_budget_bytes, ram_budget_bytes=policy.ram_budget_bytes,
                         allocator=policy.allocator_config, limits=dict(system=hardware.system),
                         stop=stop or self.session_stop)

    @staticmethod
    def group_files(machine, group):
        try:
            rows = [image_pack.target(row, machine['model_root']) for row in image_pack.rows(group=group)]
        except Exception:
            return []
        return [str(item) for item in rows if Path(item).is_file()]

    @classmethod
    def qwen_files(cls, machine):
        """The picture model's files to read ahead for a light warm-up of the default model."""
        return cls.group_files(machine, 'image')

    @classmethod
    def model_files(cls, machine, model):
        """The files to read ahead for a picture model: each model's own, from one table."""
        if model == image_model.H3:
            return cls.warm_files(machine)
        if model == image_model.MOSS:
            return cls.group_files(machine, MOSS_GROUP)
        return cls.qwen_files(machine)

    @staticmethod
    def warm_files(machine):
        """H3 Image's picture model files to read ahead into the OS file cache, in the order a picture reads them.
        The encoder is not among them: placing it reads it, and a second copy in the file cache would only crowd it."""
        from .h3_runner import files
        rows = []
        try:
            found = files(Path(image_pack.base(machine['model_root'])).parent)
            rows += [Path(found['dit']), Path(found['vae'])]
        except Exception:
            pass
        return [str(item) for item in rows if item.is_file()]

    def remember(self, key, state):
        self.finished[key] = deepcopy(state)
        # Any number of pictures may wait: as many states more are kept as the longest line held, so a page that reads
        # late still finds the ones that ran or were cancelled meanwhile.
        while len(self.finished) > REPORT_LIMIT + max(0, self.line_peak - 1):
            old, _ = self.finished.popitem(last=False)
            info = self.batch_of.pop(old, None)
            if info is not None and not any(other[0] == info[0] for other in self.batch_of.values()):
                self.batches.pop(info[0], None)

    @staticmethod
    def batch_value(value):
        """The batch a picture belongs to, as (id, place, size); none when the request names none."""
        batch = value.pop('batch', None) if isinstance(value, dict) else None
        if batch is None:
            return None
        if (not isinstance(batch, dict) or set(batch) != {'id', 'index', 'total'}
                or not isinstance(batch['id'], str) or not BATCH_ID.fullmatch(batch['id'])
                or any(type(batch[name]) is not int for name in ('index', 'total'))
                or batch['total'] < 2 or not 0 <= batch['index'] < batch['total']):
            raise ValueError('invalid_request')
        return (batch['id'], batch['index'], batch['total'])

    def batch_ended(self, key, state):
        """One picture of a batch ended. When the first two failed for the same reason, one every other picture would meet
        too, the rest of the batch is not run: the page shows the reason once. Called with the lock held."""
        info = self.batch_of.get(key)
        if info is None or not isinstance(state, dict) or state.get('phase') != 'failed':
            return
        name, index, _ = info
        record = self.batches.setdefault(name, {})
        if index < BATCH_PROBE:
            record[index] = state.get('error')
        code = record.get(0)
        if code not in LASTING or any(record.get(place) != code for place in range(BATCH_PROBE)) or record.get('halted'):
            return
        record['halted'] = True
        for waiting in [w for w in self.pending if self.batch_of.get(w['key'], (None,))[0] == name]:
            self.discard_queued(dict(phase='cancelled', halted=code), waiting)

    def watch_line(self, row):
        """Has the line read (mutex held); ``row``, new in it, ends when the system gives no thread for that."""
        if self.queue_thread is not None and self.queue_thread.is_alive():
            return
        self.queue_thread = threading.Thread(target=self.wait_queued, name='freevideo-image-queue', daemon=True)
        try:
            self.queue_thread.start()
        except Exception as error:   # none just now: nothing would start it later
            self.queue_thread = None
            self.discard_queued(self.failed('worker_exit', row['context'], error=error), row)

    def begin(self, key, root, machine, value, context, asked=None):
        if self.key is not None:
            self.remember(self.key, self.state)
        self.key = key
        self.started_at = time.time()
        self.stop.clear()
        self.state = dict(phase='starting', stage='start')
        self.preview = None
        if 'fitted' in value:
            self.state['fitted'] = deepcopy(value['fitted'])
        self.context = context
        self.asked = asked
        self._busy = True
        self.show_idle()
        if self.thread is None or not self.thread.is_alive():
            self.session_stop = threading.Event()
            self.end_reason = None
            self.requests = queue.Queue()
            self.thread = threading.Thread(target=self.work, args=(root, machine),
                                           name='freevideo-image-gen', daemon=True)
            self.requests.put(value)
            try:
                self.thread.start()
            except Exception as error:   # the system gives no new thread just now
                self.thread = None
                self.end_unmade('worker_exit', error)
        else:
            self.requests.put(value)

    def end_unmade(self, failure, error=None):
        """The picture under way ends without a result and the next one may start. Called with the lock held."""
        context = self.context or Context('generate', {})
        fitted = self.state.get('fitted')
        self.state = (dict(phase='cancelled') if self.stop.is_set()
                      else self.failed(failure, context, error=error, video_busy=failure == 'busy_video'))
        if fitted is not None:
            self.state['fitted'] = fitted
        self.preview = None
        self._busy = False
        self.context = None
        from .. import job_record
        job_record.image(self.key, self.state, started_at=getattr(self, 'started_at', None))
        self.off_the_line(self.key)
        self.batch_ended(self.key, self.state)
        # No worker has the job, so nothing reads its pictures any more.
        self.drop_uploads(self.key)

    def discard_queued(self, state, pending=None):
        """Drop one waiting request (the first unless named) and move the ones behind it up."""
        pending = pending or self.pending[0]
        self.drop_uploads(pending['key'])
        self.remember(pending['key'], state)
        # Every way a waiting picture ends without running comes here: cancelled, failed, timed out, or closed.
        from .. import job_record
        job_record.image(pending['key'], state)
        self.off_the_line(pending['key'])
        self.pending.remove(pending)
        for place, other in enumerate(self.pending, 1):
            other['state']['queue_position'] = place
        self.batch_ended(pending['key'], state)
        self.queue_wake.set()

    @staticmethod
    def held_back(value):
        """Whether a paused queue keeps this picture in the line: the ones the picture page asked for, where the pause is
        shown and can be ended. A cast view, an edit or an Agent's picture is waited for on its own page and goes on."""
        return isinstance(value, dict) and value.get('remember') is True

    def line_waits(self, paused=None):
        """Whether a picture in the line is to be made next; one the paused queue holds is in nobody's way (mutex held)."""
        if not self.pending:
            return False
        paused = self.paused() if paused is None else paused
        return any(not row.get('short') and not (paused and self.held_back(row['value'])) for row in self.pending)

    def wait_queued(self):
        from ..locking import sound_on_card
        while True:
            with self.mutex:
                if not self.pending:
                    # Clearing under the lock lets a new admission start a reader.
                    self.queue_thread = None
                    return
                if self.closed:
                    self.discard_queued(dict(phase='cancelled'))
                    continue
                paused = self.paused()
                # The next one that may start: one the paused queue holds, or one that waits for room on the card, keeps its
                # place and lets the others pass.
                pending = next((row for row in self.pending if not row.get('short') and not (paused and self.held_back(row['value']))), None)
                try:
                    video = self.yielding or self.video_ahead(False)
                except Exception as error:
                    pending = pending or self.pending[0]
                    self.discard_queued(self.failed(classify_exception(error), pending['context'], error=error), pending)
                    continue
                # Behind work for a film's sound every one of the line waits for that, not for a picture.
                behind = 'video' if video and not self.yielding_idle else sound_on_card() or 'image'
                for place, other in enumerate(self.pending, 1):
                    other['state']['queued_behind'] = 'card' if other.get('short') else behind
                    other['state']['queue_position'] = place
                    if paused and self.held_back(other['value']):
                        other['state']['held'] = True
                    else:
                        other['state'].pop('held', None)
                # Behind a video a picture waits for as long as the video takes, as it does in the task list; the
                # person can cancel it.
                if not video and pending is not None:
                    stopping = (self.thread is not None and self.thread.is_alive()
                                and self.session_stop.is_set())
                    if pending.get('lock') and self.thread is not None and self.thread.is_alive() and not stopping:
                        pending.pop('lock')     # this service's own worker holds the card by now: it makes the picture
                    if not self.busy() and not stopping and not pending.get('lock'):
                        try:
                            root, machine, value = self.prepare(pending['action'], pending['value'],
                                                                pending['context'])
                        except FailureError as error:
                            self.discard_queued(error.status, pending)
                        except Exception as error:
                            # A previously valid reference may disappear while waiting; that keeps its
                            # own reason. Other settings were already checked, so a change there is a fault.
                            code = (str(error) if str(error) == 'invalid_media'
                                    else 'generation_failed' if str(error) in INVALID_ERRORS
                                    else classify_exception(error))
                            self.discard_queued(self.failed(code, pending['context'], error=error), pending)
                        else:
                            self.pending.remove(pending)
                            for place, other in enumerate(self.pending, 1):
                                other['state']['queue_position'] = place
                            self.begin(pending['key'], root, machine, value, pending['context'], pending)
                        continue
                self.queue_wake.clear()
            held = pending is not None and not video and pending.get('lock')
            if held:
                self.look_at_card(pending)
            self.queue_wake.wait(QUEUE_POLL)

    def look_at_card(self, row):
        """Lets a picture that found the card held try again once it is free, or once it was held too long by a program that
        is not this one: it then ends with the reason. A task of this program ends by itself and is waited for."""
        from ..locking import own_holders, runtime_lock
        if time.monotonic() < row['look_at']:
            return
        row['look_at'] = time.monotonic() + CARD_POLL
        try:
            with runtime_lock(row['lock'], inherit=False):
                pass
        except BlockingIOError:
            row['looks'] = 0 if own_holders() else row.get('looks', 0) + 1
            if row['looks'] < CARD_LOOKS:
                return
        except Exception:  # noqa: BLE001 - starting it says what is wrong
            pass
        row.pop('lock', None)

    def back_in_line(self, root):
        """Whether the picture under way, which found the card held before anything of it was made, waits at the head of
        the line again (mutex held). It used to fail, and with the first two of a batch the rest of it was not made."""
        from ..locking import sound_on_card
        row, self.asked = self.asked, None
        if (row is None or not row.get('page') or self.stop.is_set() or self.closed
                or max(row.get('looks', 0), row.get('tries', 0)) >= CARD_LOOKS):
            return False
        row.update(lock=Path(root) / 'engine.lock', look_at=time.monotonic() + CARD_POLL, tries=row.get('tries', 0) + 1,
                   state=dict(phase='queued', queued_behind=sound_on_card() or 'image', queue_position=1))
        self.first_in_line(row)
        return True

    def first_in_line(self, row):
        """The picture under way goes back to the head of the line (mutex held)."""
        self.pending.insert(0, row)
        self.line_peak = max(self.line_peak, len(self.pending))
        for place, other in enumerate(self.pending, 1):
            other['state']['queue_position'] = place
        self.key = self.preview = self.context = None
        self.state, self._busy = {}, False
        self.watch_line(row)

    def waits_for_room(self, short):
        """Whether the picture under way, which ended for want of room on the card, waits for it in the line (mutex held). Its
        worker has ended and the card is let go: what comes after it in the line, and a video, may use it meanwhile. It begins
        again by itself, at the size asked for; the person can cancel it like any other in the line."""
        row, self.asked = self.asked, None
        if row is None or self.stop.is_set() or self.closed:
            return False
        from ..card_wait import Wait
        context = row['context']
        row.setdefault('wait', Wait((context.machine or {}).get('gpu_uuid'), 'image'))
        row.update(short=True, state=dict(phase='queued', queued_behind='card', queue_position=1))
        self.first_in_line(row)
        thread = threading.Thread(target=self.look_for_room, args=(row, *short.args), name='freevideo-image-room', daemon=True)
        try:
            thread.start()
        except Exception:  # noqa: BLE001 - the system gives no new thread just now: it is tried at once
            row.pop('short', None)
        return True

    def look_for_room(self, row, need):
        from ..card_wait import AGAIN, CANCELLED
        try:
            ended = row['wait'].again(need=need, stopped=lambda: self.closed or row not in self.pending)
        except Exception:  # noqa: BLE001 - starting it says what is wrong
            logging.getLogger(__name__).warning('The card could not be watched for room', exc_info=True)
            ended = None
        if ended == CANCELLED:
            return
        with self.mutex:
            row['context'].card_wait = row['wait'].record()
            # Waiting is no help any more: this time it may be made smaller, and what then fails is said.
            row['gives_way'] = ended != AGAIN
            row.pop('short', None)
            self.queue_wake.set()

    @staticmethod
    def others_hold(device, free=None):
        """Whether another program, or other work of ours under way, holds so much of the card that waiting for it may help.
        With the card to ourselves it would not: the picture takes less then, at once. ``free``: what the worker found free,
        its own memory included, for a driver that does not say what each process holds."""
        from ..card_wait import DESKTOP_BYTES
        from ..steward import STEWARD
        try:
            room = STEWARD.room('image', device)[0]
            if room.unknown:
                return type(free) is int and room.total - free >= DESKTOP_BYTES
            return (room.others + sum(row['bytes'] for row in room.held if not row['idle'] and row['name'] != 'image')) >= DESKTOP_BYTES
        except Exception:  # noqa: BLE001 - no reading: nothing is known that waiting would help
            return False

    def short_of_card(self, value, row):
        """Ends this try for a wait in the line: a real shortage of the card, that waiting may help. Not on a Mac, whose card is
        the computer's memory, and not where the computer's own memory ran out."""
        asked = self.asked
        context = self.context
        if (row.get('code') != 'no_memory' or row.get('memory') in ('host', 'ram') or asked is None or asked.get('gives_way')
                or self.stop.is_set() or self.session_stop.is_set()
                or (getattr(context, 'machine', None) or {}).get('device_backend') == 'mps'
                or not self.others_hold((context.machine or {}).get('gpu_uuid'), row.get('free_bytes'))):
            return
        plan = getattr(context, 'plan', None)
        raise CardShort(plan.get('need_bytes') if isinstance(plan, dict) else None)

    def memory_budget(self, machine):
        """Bound the driver query, without importing Torch or starting a worker."""
        unified = self.unified_total(machine)
        if unified is not None:
            from .image_policy import unified_budget
            return unified_budget(unified)
        if machine.get('device_backend', 'cuda') != 'cuda':
            return None
        from ..background_room import Gpu, family
        from ..background_compile import COMPILE
        from ..gpu_budget import open_bounded
        from ..resident_process import OWNER
        seen = {}

        def read():
            gpu = Gpu(machine.get('gpu_uuid'))
            try:
                memory = gpu.memory()
                if memory is None:
                    return None
                used, total = memory
                if not total or not 0 <= used <= total:
                    return None
                seen.update(total_bytes=total, used_bytes=used)
                # work() releases idle video/compile models; the image worker
                # reuses its own allocator. Never credit an unrelated process.
                owned = set()
                for process in (self.process, None if OWNER.active else OWNER.process, COMPILE.process):
                    if process is not None and process.poll() is None:
                        owned.update(family(process.pid))
                rows = gpu.processes() if owned else {}
                if owned and (rows is None or not owned.intersection(rows)
                              or any(rows.get(pid) is None for pid in owned if pid in rows)):
                    # An unreported owned pool must not cause a false refusal.
                    # The worker still checks live capacity before inference.
                    seen.update(owned_unreported=True, budget_bytes=total)
                    return total
                credit = sum(size for pid, size in rows.items() if pid in owned)
                budget = min(total, total - used + credit)
                seen.update(owned_credit_bytes=credit, budget_bytes=budget)
                return budget
            finally:
                gpu.close()

        try:
            budget = open_bounded(read, .5)
        except (OSError, RuntimeError, AttributeError, ValueError):
            return None
        # What the plan was made from, for the report: a refusal at 0 s otherwise says
        # only that the budget was small, not how much of the card was in use.
        if budget is not None:
            seen['card_room'] = self.note_card_room(machine.get('gpu_uuid'), budget)
        self.budget_reading.value = dict(seen) if budget is not None else None
        return budget

    def note_card_room(self, device, budget):
        """The one reading for every kind of work (card_room.py) beside the figure a picture was planned from: a dictionary
        that is filled when the card has answered. It is asked after that figure, on a thread of its own: it decides
        nothing, and a slow driver or a long list of processes must not cost the picture its plan."""
        found = {}

        def note():
            try:
                from ..card_room import beside
                from ..steward import STEWARD
                found.update(beside(STEWARD.room('image', device)[0], 'image', budget, whole=True))
            except Exception:  # noqa: BLE001
                logging.debug('[FreeVideo] Could not read the card for the picture', exc_info=True)
        threading.Thread(target=note, name='freevideo-card-room', daemon=True).start()
        return found

    def preflight(self, machine, value, *, fit=True, reading=None):
        self.budget_reading.value = None
        budget = self.memory_budget(machine)
        if reading is not None:
            reading.update(self.budget_reading.value or {})
        if budget is None:
            return
        from .image_policy import FLOOR_MARGIN, plan_image, windows_decode_margin
        # An Apple GPU plans against half the machine's memory and keeps the full margin there.
        unified = self.unified_total(machine) is not None
        floor = None if unified else FLOOR_MARGIN
        reference_pixels = 0
        for path in value['images'] if not value.get('expand') else ():
            with open_picture(path) as image:
                scale = (1024**2 / (image.width * image.height)) ** .5
                reference_pixels += round(image.width * scale) * round(image.height * scale)
        if value.get('expand'):     # the whole frame is shown to the model, at the size it paints
            reference_pixels = value['width'] * value['height']
        decode_margin = windows_decode_margin()
        plan = plan_image(gpu_budget_bytes=budget, width=value['width'], height=value['height'],
                          reference_pixels=reference_pixels, floor_margin_bytes=floor, untiled_decode_margin_bytes=decode_margin)
        least = None
        # On a graphics card an estimate makes no picture smaller than KEPT_SIZE: that is tried, and gives way only to a
        # real shortage (run_inference).
        if fit and not plan.feasible:
            kept = not unified and self.keeps_size(value)
            width, height = value['width'], value['height']
            landscape = width >= height
            long, short = max(width, height), min(width, height)
            # Round the proportional short side to its nearest 32-pixel grid point. A picture whose short
            # side is under 512 already shrinks down to the least side instead.
            least_side = 512 if short >= 512 else 256
            for side in range(long - 32, 511, -32):
                other = (short * side + long * 16) // (long * 32) * 32
                if other < least_side:
                    if least_side == 512:
                        break
                    other = 256
                fitted_width, fitted_height = (side, other) if landscape else (other, side)
                candidate = plan_image(gpu_budget_bytes=budget, width=fitted_width, height=fitted_height,
                                       reference_pixels=reference_pixels, floor_margin_bytes=floor,
                                       untiled_decode_margin_bytes=decode_margin)
                if least is None or candidate.need_bytes < least.need_bytes:
                    least, tried = candidate, (fitted_width, fitted_height)
                stop = not unified and not kept and self.keeps_size(dict(width=fitted_width, height=fitted_height))
                if stop or candidate.feasible and not kept:
                    value.update(width=fitted_width, height=fitted_height,
                                 fitted=dict(width=fitted_width, height=fitted_height,
                                             requested=dict(width=width, height=height)))
                    if candidate.feasible:
                        return candidate.to_dict()
                    kept, plan = True, candidate    # the smaller ones are read for what the least of them needs
            if not kept and least is not None and least.need_bytes < plan.need_bytes:
                # No size is estimated to fit: of those that need the least, the largest is tried.
                value.update(width=tried[0], height=tried[1],
                             fitted=dict(width=tried[0], height=tried[1], requested=dict(width=width, height=height)))
        plan = plan.to_dict()
        if least is not None:
            # No size fits: what the least size needs is what would help, not the requested size's need.
            plan['need_bytes'] = min(plan['need_bytes'], least.need_bytes)
        return plan

    def failed(self, code, context, *, row=None, error=None, video_busy=None, keep=True):
        """One safe failure status, used by admission, worker, HTTP and Agent callers. ``keep``: its report is written down too."""
        code = code if isinstance(code, str) and code in ERRORS else 'generation_failed'
        if code == 'cancelled':
            return dict(phase='cancelled')
        stage = row.get('stage') if isinstance(row, dict) else None
        stage = stage if stage in STAGES else context.timing.stage
        result = dict(phase='failed', error=code, report_id=None, stage=stage)
        if code in MESSAGES:
            pair = MESSAGES[code]
            if context.machine.get('device_backend') == 'mps' and code in UNIFIED_MESSAGES:
                pair = UNIFIED_MESSAGES[code]
            if code == 'no_memory' and (isinstance(row, dict) and row.get('memory') == 'host'
                                        or error is not None and host_memory_shortage(error)):
                result['memory'], pair = 'host', HOST_MESSAGE
            elif code == 'no_memory' and isinstance(row, dict) and row.get('memory') == 'ram':
                result['memory'], pair = 'ram', UNIFIED_MESSAGES[code]
            result.update(message_en=pair[0], message_zh=pair[1])
        # An Apple GPU plans against half the machine's memory: that is not a free figure, so it gives none.
        if code == 'no_memory' and 'memory' not in result and context.machine.get('device_backend') != 'mps':
            from .failure import memory_need
            need = memory_need(context)
            references = (getattr(context, 'request', None) or {}).get('references')
            if need:
                result['need'] = need
            elif stage == 'denoise' and type(references) is int and references > 0:
                result['need'] = dict(references=references)
        if code in ('no_memory', 'small_memory'):
            from .failure import append_other_usage
            append_other_usage(result, context.machine)
        if code not in NO_REPORT:
            if video_busy is None:
                try:
                    video_busy = self.yielding or self.video_ahead()
                except Exception:
                    video_busy = False
            if context.pack is None and context.machine.get('model_root'):
                try:
                    # The files of the model that was asked for, not always the default one's.
                    asked = context.request.get('model')
                    context.pack = image_pack.status(context.machine['model_root'], group=H3_GROUP) if asked == image_model.H3 else image_pack.status(context.machine['model_root'])
                except Exception:
                    # A missing/broken pack must not prevent reporting the original error.
                    pass
            report = context.report(code, row=row, error=error, video_busy=video_busy,
                                    worker_restarts=self.worker_restarts)
            with self.mutex:
                report_id = getattr(context, 'report_id', None) or uuid.uuid4().hex
                self.reports[report_id] = report
                self.reports.move_to_end(report_id)
                while len(self.reports) > REPORT_LIMIT:
                    self.reports.popitem(last=False)
            if keep:
                self.keep_failed_report(report_id, report)
            result['report_id'] = report_id
        self.record_failure(result, context, error, video_busy)
        return result

    def record_failure(self, result, context, error, video_busy):
        """One line per failed image request in logs/image-failures.jsonl (a short history), so the reason can be read after the
        page is gone. Fixed words and numbers only: no prompt, no picture, no path."""
        try:
            exit_code = getattr(error, 'exit_code', None)
            if type(exit_code) is not int:
                exit_code = (clean_reading(getattr(error, 'exit_reading', None)) or {}).get('exit_code')
            row = dict(time=datetime.now(timezone.utc).isoformat(timespec='seconds'), kind=getattr(context, 'kind', None),
                       error=result.get('error'), stage=result.get('stage'), report_id=result.get('report_id'),
                       worker_exit_code=exit_code if type(exit_code) is int else None,
                       video_busy=bool(video_busy), worker_restarts=self.worker_restarts)
            logs = Path(self.installation()[0]) / 'logs'
            logs.mkdir(parents=True, exist_ok=True)
            file = logs / 'image-failures.jsonl'
            lines = file.read_text(encoding='utf-8').splitlines()[-199:] if file.is_file() else []
            temporary = logs / 'image-failures.jsonl.tmp'
            temporary.write_text('\n'.join([*lines, json.dumps(row, ensure_ascii=False)]) + '\n', encoding='utf-8')
            os.replace(temporary, file)
        except Exception:
            pass  # a log that cannot be written must never change the failure the user sees

    def report(self, report_id):
        if (not isinstance(report_id, str) or len(report_id) != 32
                or any(char not in '0123456789abcdef' for char in report_id)):
            return None
        with self.mutex:
            report = (self.reports.get(report_id) or self.read_picture_report(report_id) or self.read_failed_report(report_id)
                      or image_download.read_report(self.lease_root, report_id))
            context = self.context
            if report is None and context is not None and getattr(context, 'report_id', None) == report_id and self._busy:
                report = self.progress_report(context)
            if report is None:
                # A picture that an earlier FreeVideo process was making when it was cut off (a restart, a power loss).
                root = self.output_root()
                if root is not None:
                    from .. import interrupted_runs
                    report = interrupted_runs.image_report(root, report_id)
            # Callers cannot mutate a retained report through an in-process reference.
            return json.loads(json.dumps(report, allow_nan=False)) if report is not None else None

    def forecast_facts(self, context):
        forecast = getattr(context, 'forecast', None)
        if forecast is None:
            return None
        return dict(basis=forecast.kind, typical_seconds=round(sum(forecast.predicted.values()), 1),
                    predicted={stage: round(seconds, 1) for stage, seconds in forecast.predicted.items()})

    def progress_report(self, context):
        """The report of a request that is still running: what has happened so far."""
        return context.report('running', outcome='running', worker_restarts=self.worker_restarts,
                              forecast=self.forecast_facts(context))

    def start_forecast(self, context, value, habit):
        """The stage-time forecast of this request: this machine's earlier runs of the same size, else priors."""
        try:
            images = value.get('images') or []
            key = progress_model.key_for(value.get('model') or '', value['width'], value['height'], len(images))
            history = progress_model.History(Path(habit).with_name('image-stage-times.json'))
            predicted, kind = history.predict(key, bool(images))
            context.forecast = progress_model.Forecast(predicted, kind,
                                                       order=progress_model.order_for(value.get('model')))
            if context.forecast.stages[0] == 'load':
                context.forecast.update('load', 0.)
            context.forecast_key, context.forecast_history = key, history
            context.asleep_before = slept.total()
        except (KeyError, TypeError, ValueError, OSError):
            context.forecast = None

    def keep_forecast(self, context):
        if getattr(context, 'forecast', None) is None:
            return
        if slept.in_clock(getattr(context, 'asleep_before', None)) is not None:
            return    # its stage times hold the computer's sleep: they say nothing about the next picture
        seconds = {row['stage']: row['seconds'] for row in context.timing.snapshot()}
        context.forecast_history.record(context.forecast_key, seconds)

    def keep_preview(self, row):
        """Keep the worker's newest step picture; the status row says which one it is, and `preview_image` returns it."""
        from ..sampling_preview import LIMIT
        step, total, width, height, data = (row.get(name) for name in ('step', 'total', 'width', 'height', 'jpeg'))
        if not (type(step) is int and type(total) is int and 1 <= step <= total <= 64
                and type(width) is int and type(height) is int and 1 <= width <= 1024 and 1 <= height <= 1024
                and isinstance(data, str) and len(data) <= LIMIT):
            return
        import base64
        try:
            jpeg = base64.b64decode(data, validate=True)
        except ValueError:
            return
        if not jpeg.startswith(b'\xff\xd8'):
            return
        with self.mutex:
            if self.state.get('phase') not in ('starting', 'progress', 'cancelling'):
                return
            serial = (self.preview or {}).get('serial', 0) + 1
            self.preview = dict(serial=serial, jpeg=jpeg)
            self.state['preview'] = dict(step=step, total=total, serial=serial, width=width, height=height)

    def preview_image(self, key):
        """(serial, JPEG bytes) of the running job's newest step picture, or None."""
        with self.mutex:
            if (isinstance(key, str) and self.key is not None and self.preview is not None
                    and secrets.compare_digest(key.encode('utf-8'), self.key.encode('utf-8'))):
                return self.preview['serial'], self.preview['jpeg']
        return None

    def job_of(self, request):
        """The job made for a request of this name, or None."""
        with self.mutex:
            return dict(job=self.request_jobs.get(request) if isinstance(request, str) else None)

    def status(self, key):
        with self.mutex:
            row = self.status_row(key)
            info = self.batch_of.get(key) if isinstance(key, str) else None
            if info is not None and isinstance(row, dict):
                row['batch'] = dict(id=info[0], index=info[1], total=info[2])
            return row

    def status_row(self, key):
        with self.mutex:
            if isinstance(key, str):
                def matches(candidate):
                    return candidate is not None and secrets.compare_digest(key.encode('utf-8'), candidate.encode('utf-8'))
                if matches(self.key):
                    row = deepcopy(self.state)
                    forecast = getattr(self.context, 'forecast', None)
                    if forecast is not None and row.get('phase') in ('progress', 'cancelling'):
                        row.update(forecast.view())
                    if row.get('phase') in ('progress', 'cancelling') and getattr(self.context, 'report_id', None):
                        row['report_id'] = self.context.report_id
                    if row.get('phase') in ('complete', 'failed', 'cancelled'):
                        self.drop_uploads(self.key)
                    return row
                for waiting in self.pending:
                    if matches(waiting['key']):
                        return deepcopy(waiting['state'])
                for candidate, state in self.finished.items():
                    if matches(candidate):
                        self.drop_uploads(candidate)
                        return deepcopy(state)
            raise ValueError('unknown_job')

    def drop_uploads(self, key):
        """Remove the reference pictures and mask the page uploaded for a finished job; nothing else is touched."""
        self.remove_uploads(self.uploads.pop(key, []))

    def discard_uploads(self, names):
        """Remove page uploads that never became a job: the page turned the request away or was stopped before
        it was sent. A name that a job holds stays until that job ends."""
        if not isinstance(names, list) or len(names) > H3_MAX_IMAGES + 1:
            raise ValueError('invalid_request')
        with self.mutex:
            elsewhere = self.held_elsewhere()
            held = {name for kept in self.uploads.values() for name in kept} | (set(names) if elsewhere is None else elsewhere)
            self.remove_uploads([name for name in names if name not in held])
            drafts = [name for name in names if isinstance(name, str) and DRAFT_NAME.fullmatch(name) and name not in held]
        from .. import private_store
        for name in drafts:
            private_store.safe_remove(self.input_directory(), name)
        return dict(discarded=True)

    def remove_uploads(self, names):
        from .. import private_store
        try:
            directory = self.input_directory()
        except (OSError, ValueError):
            return
        held = self.held_elsewhere()
        if held is None:
            return              # the cleaning after a start takes them
        for name in names:
            if isinstance(name, str) and PAGE_UPLOAD.fullmatch(name) and name not in held:
                private_store.safe_remove(directory, name)

    def at_work(self):
        """Whether a picture is being made or is the next to be."""
        with self.mutex:
            return self.busy() or self.line_waits()

    def called_off(self, key):
        """Whether the person ended this one, not a video that needed the card."""
        with self.mutex:
            return key in self.off_by_person

    def cancel(self, key):
        with self.mutex:
            row = self.status(key)
            if row['phase'] == 'queued' or key == self.key and self.busy():
                self.off_by_person.append(key)
            if row['phase'] == 'queued':
                mine = next(w for w in self.pending if secrets.compare_digest(key.encode('utf-8'), w['key'].encode('utf-8')))
                self.discard_queued(dict(phase='cancelled'), mine)
                return dict(phase='cancelled')
            if key != self.key or not self.busy():
                return row
            self.stop.set()
            self.state['phase'] = 'cancelling'
            self.off_the_line(key)          # the worker hears of it between two steps: it does not come back if FreeVideo ends before
            return dict(phase='cancelling')

    # How long other work waits for the idle worker to take its model off the card. Ending the worker takes about as long.
    ROOM_SECONDS = 3.

    def ask_room(self, card=0, slim=False):
        """Ask the idle worker to take ``card`` bytes of its model off the card and keep the
        weights in host memory, or with ``slim`` to leave its model as far as it can be loaded again. True when it did and is still there. Never called under the mutex: the session's own
        loop reads the answer."""
        with self.mutex:
            if not self.keeps_through_video():
                return False
            session = self.worker
            self.room_asked += 1
            asked = self.room_asked
            self.room_answered.clear()
            self.room_answer = None
            try:
                session.send(action='make_room', id=asked, card=card, **({'slim': True} if slim else {}))
            except (OSError, ValueError):
                return False
        if not self.room_answered.wait(self.ROOM_SECONDS):
            return False
        answer = self.room_answer or {}
        return answer.get('id') == asked and answer.get('stays') is True and session.process.poll() is None

    def stays_beside(self, card, host):
        """Whether the idle worker may stay while other work of this installation runs: ``card`` and ``host`` bytes are
        free beside it, after it gave back the part of the card that is missing."""
        from ..background_room import available_memory
        from ..resident_process import gpu_memory
        with self.mutex:
            if not self.keeps_through_video():
                return False
        try:
            uuid = self.installation()[1].get('gpu_uuid')
            def short():
                memory = gpu_memory(uuid)
                return None if not memory else max(0, card - (memory[1] - memory[0]))
            missing = short()
            if missing is None or available_memory() < host:
                return False
            if missing and not (self.ask_room(missing) and short() == 0):
                return False
        except Exception:  # an unreadable card keeps the earlier behaviour: the worker goes
            logging.warning('[FreeVideo] Could not read the room beside the picture model', exc_info=True)
            return False
        with self.mutex:
            return self.keeps_through_video()

    def slim_for(self, video):
        """Before a video that is not planned the same beside the whole waiting model: the model goes and the worker stays
        to be judged again. A worker whose process, card context and decoder fit beside the video is not started anew
        for the picture after it."""
        with self.mutex:
            if not self.keeps_through_video() or self.video_fits(video):
                return
        self.ask_room(slim=True)

    def stop_for_generation(self, only_idle=False, video=None, room=None, reason=None):
        """Reap even an in-flight spawn before video acquires the runtime lease.

        ``only_idle`` is for other users of the lease (the prompt model): they get it
        back from an idle worker but never cut off an image that is being made.
        ``video`` (width, height, seconds, steps, two_pass, refine, step_cache, upscale of a text-to-video request)
        lets an idle picture worker stay when the planner places that video the same beside it, as it is or without its
        model (``slim_for``). Otherwise it goes whole and at once: weights left in host memory take the room the video's own files are cached in, so its models load
        from the disk again, and the smaller host budget changes the finished video. It comes back afterwards (``rewarm``).
        ``room`` (card, host bytes; with ``only_idle``) lets it stay when that much is free beside it, without its
        card memory if need be. ``reason`` is recorded with the release in place of the usual one.
        """
        if only_idle and room is not None and self.stays_beside(*room):
            server_mode.note_keep('image', True, reason='other_work')
            return False
        if not only_idle and video is not None:
            self.slim_for(video)
        with self.mutex:
            if only_idle and (self.busy() or (self.segment_worker is None and
                    (self.thread is None or not self.thread.is_alive()))):
                return False
            if not only_idle and self.keeps_through_video() and self.video_fits(video):
                # The worker holds no lease and no job: the video takes the lease and the picture model stays.
                server_mode.note_keep('image', True, reason='video_start')
                return False
            # Asked for the lease (the prompt model), something does come next, and the line would lose the race for it.
            self.yielding, self.yielding_idle = True, only_idle and reason not in (None, 'lease_needed')
            if self.thread is not None and self.thread.is_alive():
                # Only a session that is running ends for this; with none, a reason left here would be given to the
                # next session's end, whatever ended it.
                self.end_reason = reason or ('video_start' if not only_idle else 'lease_needed')
            self.segment_stop.set()
            self.stop.set()
            self.session_stop.set()
            for waiting in self.pending if not only_idle else ():
                waiting['state']['queued_behind'] = 'video'
            thread = self.thread
        try:
            self.close_segment_worker()
            self.segment_done.wait()
            if thread is not None and thread is not threading.current_thread():
                thread.join()
            # What comes next is planned by what the card and the host have free then.
            from ..resident_process import RETURN_WAIT
            deadline = time.monotonic() + RETURN_WAIT
            while self.still_leaving() and time.monotonic() < deadline:
                time.sleep(.05)
        finally:
            with self.mutex:
                self.yielding = self.yielding_idle = False
                self.queue_wake.set()
        return True

    def loaded(self):
        """Whether a worker is there that may hold a model."""
        with self.mutex:
            return self.segment_worker is not None or self.thread is not None and self.thread.is_alive()

    def loading_ahead(self):
        """Whether a model is being loaded for a picture nobody asked for yet."""
        return self.placing or self.loading_full and time.monotonic() - self.loading_asked < LOADING_AHEAD_SECONDS

    def keeps_through_video(self):
        """With co-residency (server_mode.coresident), whether the picture worker stays while a video runs: it is
        between jobs (no picture, no placement, no model load asked for or under way), so it holds no lease. Called
        under the mutex."""
        return (self.per_request and server_mode.coresident() and not self._busy and not self.placing
                and not self.segmenting and self.segment_worker is None and not self.line_waits()
                and self.thread is not None and self.thread.is_alive() and not self.session_stop.is_set()
                and self.worker is not None and not self.worker.owed and self.requests.empty()
                and not self.loading_full)

    def video_fits(self, video):
        """Whether the video is planned the same beside the idle picture worker (its card and host memory held) as
        without it. Server mode keeps the worker without a request to plan (the start of the server). Called under
        the mutex."""
        if video is None:
            return server_mode.enabled()
        try:
            from ..background_room import family
            pids = family(self.process.pid)
        except Exception:  # no worker to plan beside: it goes, as before
            logging.warning('[FreeVideo] Could not plan the video beside the picture model', exc_info=True)
            return False
        from ..steward import STEWARD
        return STEWARD.keeps('image', 'video', pids=pids, video=video)

    @staticmethod
    def lease(path, descriptor):
        """The GPU lease for one step of a session: the session's own on the desktop, else taken for this step."""
        if descriptor is not None:
            return contextlib.nullcontext(descriptor)
        from ..locking import runtime_lock
        return runtime_lock(path, inherit=False, wait_seconds=LEASE_WAIT_SECONDS)

    def close(self):
        with self.mutex:
            self.closed = True
            while self.pending:
                self.discard_queued(dict(phase='cancelled'))
            queue_thread = self.queue_thread
        self.stop_for_generation()
        if queue_thread is not None and queue_thread is not threading.current_thread():
            queue_thread.join()
        with self.mutex:
            names, self.segment_inputs = list(self.segment_inputs), OrderedDict()
        self.remove_uploads(names)

    def resident_endpoint(self):
        """The video worker's endpoint when it is alive, so the image worker's text encoding can reuse its resident encoder."""
        from .. import resident_process
        owner = resident_process.OWNER
        if owner.process is not None and owner.process.poll() is None and owner.endpoint:
            return str(owner.endpoint)
        return None

    def environment(self, root):
        from ..comfy_bridge import source_root
        from ..comfy_environment import isolated_environment, native_allocator
        from .. import processes, resident_process
        env = isolated_environment(root, source_root())
        for name in ('FREEVIDEO_RUNTIME_LOCK_FD', processes.HANDLE_ENV, resident_process.ENV,
                     'FREEVIDEO_PROMPT_PRESTART_WORKER'):
            env.pop(name, None)
        return native_allocator(env)

    def takes_video_room(self, machine, model):
        """Whether loading ``model`` now would give back what the kept video worker holds, as a picture session does
        when it starts: the worker holds more than H3 Image's shared text encoder (or the model is not H3 Image)
        and the card has no room for both."""
        from .. import resident_process
        owner = resident_process.OWNER
        if owner.active or owner.process is None or owner.process.poll() is not None or not owner.endpoint:
            return bool(owner.active)
        if model == image_model.H3 and self.h3_resident(machine):
            held = resident_process.status({resident_process.ENV: str(owner.endpoint)})
            if isinstance(held, dict) and all(row.get('role') == 'encoder' for row in held.get('models') or []):
                return False
        return not self.server_keeps_video(machine)

    def server_keeps_video(self, machine):
        """With co-residency, whether the video models in the resident worker stay while the picture is made: the
        card has room for the picture model's files and the picture's reserve beside everything on it now. Where it
        has not (a 24 GB card), they go as before."""
        if not server_mode.coresident():
            return False
        # Which picture model comes is not known yet when the session starts: the larger installed one counts.
        sizes = []
        for files in (self.model_files(machine, model) for model in image_model.MODELS):
            try:
                sizes.append(sum(os.path.getsize(item) for item in files))
            except OSError:
                return False
        from ..steward import STEWARD
        return STEWARD.keeps('video', 'image', machine=machine, files=max(sizes))

    @staticmethod
    def h3_resident(machine):
        """Whether H3 Image is installed on a card whose encoder the resident worker can hold."""
        from ..comfy_bridge import source_root
        if not (sys.platform != 'darwin' and machine.get('device_backend', 'cuda') == 'cuda'
                and image_pack.ready(machine['model_root'], group=H3_GROUP)
                and (Path(source_root())/'freevideo_engine'/'resident_worker.py').is_file()):
            return False
        # On a card that can never hold it beside a picture, the worker would only take the picture's room.
        from ..resident_process import gpu_memory
        from .reference_fit import holds_resident_encoder
        memory = gpu_memory(machine.get('gpu_uuid'))
        return holds_resident_encoder(memory[1] if memory else None)

    @staticmethod
    def start_resident(root, machine, env):
        """Start (or reuse) the resident worker for the picture session; it encodes text and needs no video weights."""
        from ..comfy_bridge import source_root
        from .. import resident_process
        return resident_process.OWNER.start(root, source_root(), machine['comfy_python'], env)

    def spawn(self, root, machine, env, descriptor):
        from .. import processes
        command = processes.module_command('freevideo_engine.image_gen.worker', image_pack.base(machine['model_root']),
                                           '--device', machine.get('device_backend', 'cuda'),
                                           '--idle-seconds', self.idle_seconds)
        if server_mode.coresident():
            # The worker stays until this installation stops or a program outside it needs the card or host memory;
            # its own processes (the video worker) are not "another program" that makes it leave.
            command += ['--server-root', str(os.getpid())]
        command[0] = machine['comfy_python']
        from ..exit_diagnostics import CRASH_FILE_ENV, new_crash_file
        crash_file = None
        try:
            crash_file = new_crash_file()
        except OSError:
            pass
        if descriptor is None:
            # Co-residency: the worker takes the lease itself for each picture and model load.
            command += ['--lock-path', str(Path(root) / 'engine.lock')]
        else:
            env = dict(env, FREEVIDEO_RUNTIME_LOCK_FD=str(descriptor))
        if crash_file:
            env[CRASH_FILE_ENV] = crash_file
        process = processes.popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                                  pass_fds=() if descriptor is None else (descriptor,), supervise=True,
                                  start_new_session=True)
        process.crash_file = crash_file
        return process

    @staticmethod
    def worker_tree(process):
        """(pid, start time) of a worker's processes. On Windows it runs under a small host process, whose end says nothing
        about its own; on Linux and a Mac the one started ends last."""
        import psutil
        try:
            first = psutil.Process(process.pid)
            tree = [first, *first.children(recursive=True)]
        except (psutil.Error, OSError):
            return []
        found = []
        for each in tree:
            try:
                found.append((each.pid, each.create_time()))
            except (psutil.Error, OSError):
                pass
        return found

    def end_worker(self, session, grace):
        """Stop a picture worker. One that is told to end and takes longer to go (Windows, with a large part of the card's
        memory held) is remembered: the next worker is started only once it has gone (wait_gone)."""
        from .. import processes, resident_process
        session.tree = self.worker_tree(session.process)
        try:
            processes.stop(session.process, grace=grace)
        except subprocess.TimeoutExpired:
            pass
        if session.process.poll() is None or any(resident_process.alive(*row) for row in session.tree):
            self.leaving = session

    def still_leaving(self):
        """Whether the worker that was told to end is still there."""
        from .. import resident_process
        session = self.leaving
        if session is None:
            return False
        if session.process.poll() is None or any(resident_process.alive(*row) for row in session.tree):
            return True
        for row in session.tree:
            resident_process._given_back(*row)
        self.leaving = None
        session.close()
        return False

    def wait_gone(self):
        """Wait until the worker that was told to end has gone. Beside it a new one would find the card and the host's
        memory taken. False when the picture was stopped meanwhile."""
        from .. import resident_process
        deadline = time.monotonic() + resident_process.EXIT_WAIT
        while self.still_leaving():
            if self.stop.is_set() or self.session_stop.is_set():
                return False
            if time.monotonic() > deadline:
                raise resident_process.WorkerStillRunning('The previous picture process did not close')
            time.sleep(.05)
        return True

    def lease_kept(self, error):
        """Who holds the lease a picture was refused, when it is no video: the names of this program's own tasks, else
        ['other']. None when a video does (or that cannot be read). The log says which process it is."""
        from .. import locking
        details = getattr(error, 'busy_lock', None)
        if details is None:
            return None
        try:
            if self.video_busy():
                return None
            held = locking.own_holders() or ['other']
            if held != self.lease_told:    # a waiting picture asks again and again
                self.lease_told = held
                logging.warning('[FreeVideo] A picture waits for %s, held by %s; %s', details.get('lock'), ', '.join(held),
                                '; '.join(locking.busy_lock_details(error).get('holders') or ['no process found']))
            return held
        except Exception:  # noqa: BLE001 - the picture waits as before
            return None

    def work(self, root, machine):
        from ..locking import runtime_lock
        from .. import processes, resident_process
        self.habit_root = root
        session = None
        started_resident = False
        # The most host memory the worker tree took while it waited between jobs, for bringing it back (rewarm).
        host_seen, host_read_at = 0, 0.
        failure = 'worker_exit'
        failure_error = kept_by = None
        try:
            self.close_segment_worker()
            if not self.wait_gone():
                return
            from ..steward import STEWARD
            # Stops the idle compile and the warm-ups; refuses while a video runs.
            STEWARD.make_room('image', video_busy=self.video_ahead, busy='busy_video')
            per_request = server_mode.coresident()
            lock_path = Path(root) / 'engine.lock'
            with (contextlib.nullcontext(None) if per_request else runtime_lock(lock_path, inherit=False)) as descriptor:
                with self.mutex:
                    self.per_request, self.lease_root, self.lease_told = per_request, root, None
                try:
                    if self.session_stop.is_set():
                        return
                    env = self.environment(root)
                    owner = resident_process.OWNER
                    # H3 Image encodes in the resident worker, which then keeps the text encoder between pictures.
                    keep_encoder = self.h3_resident(machine)
                    if owner.process is not None and owner.process.poll() is None and owner.endpoint:
                        env[resident_process.ENV] = str(owner.endpoint)
                        held = resident_process.status(env) if keep_encoder else None
                        # While the card holds only the encoder nothing is given back, so a picture finds it ready.
                        # Video models in the worker compete with the picture for the card, so those go.
                        foreign = not isinstance(held, dict) or any(
                            row.get('role') != 'encoder' for row in held.get('models') or [])
                        try:
                            if (not keep_encoder or foreign) and not self.server_keeps_video(machine):
                                with self.lease(lock_path, descriptor) as held:
                                    try:
                                        resident_process.release_idle_cache(env, held, keep=('encoder',) if keep_encoder else ())
                                    except resident_process.MissingCapability:
                                        if not keep_encoder:
                                            raise
                                        # A worker from before partial release: give everything back as before.
                                        resident_process.release_idle_cache(env, held)
                                resident_process.OWNER.record(action='trimmed' if keep_encoder else 'released', reason='image_model')
                        except resident_process.SessionRestarted:
                            pass
                        env.pop(resident_process.ENV, None)
                    if keep_encoder:
                        env[resident_process.ENV] = self.start_resident(root, machine, env)
                        started_resident = True
                    if self.session_stop.is_set():
                        return
                    if self.video_ahead():
                        raise BlockingIOError('busy_video')
                    def respawn():
                        nonlocal session
                        if self.leaving is session and not self.wait_gone():
                            raise RuntimeError('worker_exit')
                        session.process.wait()
                        session.close()
                        session = Worker(self.spawn(root, machine, env, descriptor))
                        with self.mutex:
                            self.worker = session
                            self.process = session.process
                            self.worker_restarts += 1

                    def attempt(value):
                        try:
                            self.infer(session, value)
                        except WorkerIdleExit as error:
                            # The request reached a worker that was already unloading after
                            # its idle timeout and was never read. Nothing ran: send it to a
                            # fresh worker once; a second exit is reported as a failure.
                            if self.stop.is_set() or self.session_stop.is_set():
                                raise
                            respawn()
                            try:
                                self.infer(session, value)
                            except RuntimeError as second:
                                combined = self.second_exit(error, second)
                                if combined is second:
                                    raise
                                raise combined from None

                    session = Worker(self.spawn(root, machine, env, descriptor))
                    with self.mutex:
                        self.worker = session
                        self.process = session.process
                        self.worker_restarts += int(self.worker_started)
                        self.worker_started = True
                        self.show_idle()
                    while not self.session_stop.is_set():
                        try:
                            value = self.requests.get(timeout=.05)
                        except queue.Empty:
                            self.drain_warm(session)
                            if time.monotonic() - host_read_at >= HOST_READ_SECONDS:
                                host_read_at = time.monotonic()
                                host_seen = max(host_seen, resident_process.worker_memory(
                                    session.process.pid).get('worker_rss_bytes') or 0)
                            with self.mutex:
                                if (session.process.poll() is not None or session.silent()) and self.requests.empty():
                                    self.session_stop.set()
                                    break
                            continue
                        if session.process.poll() == 0:
                            respawn()
                        if value.get('action') in ('warm', 'unwarm'):
                            place = value.pop('place_encoder', False)
                            # H3 Image loads its picture model only once the encoder is placed: the room left on the
                            # card beside the encoder decides how much of it stays there.
                            later = value.get('level') == 'full' and value.get('model') == image_model.H3
                            try:
                                session.send(**(dict(value, level='light') if later else value))
                            except OSError:
                                pass
                            if place and not self.session_stop.is_set() and not self._busy:
                                from ..resident_process import placed_encoder_bytes
                                # The placement is speculative: whatever goes wrong in it, the session and a picture
                                # that arrived meanwhile carry on (the picture places the encoder itself).
                                try:
                                    endpoint = self.resident_endpoint()
                                    if endpoint is not None and placed_encoder_bytes(endpoint) > 0:
                                        placed = dict(state='kept', reason='The encoder is already on the card')
                                    else:
                                        with self.mutex:
                                            self.placing = True
                                        try:
                                            with self.lease(lock_path, descriptor) as held:
                                                placed = self.place_encoder(root, machine, env, held, stop=AnyOf(
                                                    self.session_stop.is_set, lambda: self._busy))
                                        finally:
                                            with self.mutex:
                                                self.placing = False
                                        if self._busy and placed.get('state') != 'ready':
                                            placed = dict(placed, state='stopped', reason='A picture was asked for')
                                except Exception as error:  # noqa: BLE001
                                    from ..failure_details import raised_at
                                    logging.warning('[FreeVideo] Encoder placement for the warm-up failed: %s at %s',
                                                    type(error).__name__, raised_at(error))
                                    placed = dict(state='failed', reason='Encoder placement failed')
                                with self.mutex:
                                    self.warm_placement = {k: placed.get(k) for k in ('state', 'reason', 'elapsed_seconds')}
                            # A picture asked for meanwhile loads its model itself.
                            if later and not self.session_stop.is_set() and not self._busy:
                                if session.process.poll() == 0:
                                    # The worker left at its idle limit while the encoder was placed.
                                    respawn()
                                try:
                                    session.send(**dict(value, files=[], h3=dict(resident_endpoint=self.resident_endpoint())))
                                except OSError:
                                    pass
                            continue
                        self.loaded_model = value.get('model') or image_model.QWEN
                        with self.mutex:
                            # A picture loads the model itself; a warm-up it overtook is not reported.
                            self.loading_full = False
                        try:
                            attempt(value)
                        except RuntimeError as error:
                            # The system ended the worker (or it ran out of memory) while it denoised or decoded, or its
                            # decode stood still: once more in a fresh worker, with the card to the picture alone (ended_late).
                            if not getattr(error, 'ended_late', False) or not self.room_after_end(value):
                                raise
                            respawn()
                            try:
                                attempt(value)
                            except RuntimeError as second:
                                combined = self.second_exit(error, second)
                                if combined is second:
                                    raise
                                raise combined from None
                            with self.mutex:
                                made = self.state.get('phase') == 'complete'
                            if made:
                                from ..oom_guard import record
                                record('image', 'picture', 'worker_ended')
                finally:
                    # Keep the parent's lease until the whole owned process tree exits.
                    if session is not None:
                        # A worker without a job (idle, or warming for the page) has nothing to finish: it is
                        # not waited for, so video starts as soon as it would without it.
                        self.drain_warm(session)
                        with self.mutex:
                            grace = 5 if self._busy else 0
                        try:
                            if session.process.poll() is None:
                                session.send(action='close')
                                session.process.wait(timeout=grace or .2)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
                        self.end_worker(session, 5 if grace else .5)
                        if self.leaving is not session:
                            session.process.wait()
                            session.close()
                    # Every end of the picture worker is recorded with its reason, for the running status: 'crowded'
                    # when it left because another program needed the card or host memory, 'idle' after an idle
                    # time (no model held, or where it does not keep one with no time limit).
                    reason = self.end_reason or ('closed' if self.closed else ('crowded' if keep.CROWDED_LINE in session.tail else 'idle')
                                                 if session is not None and session.process.poll() == 0 else 'worker_exit')
                    self.end_reason = None
                    # The model it held comes back when the release only made room (rewarm).
                    server_mode.released('image', dict(action='released', reason=reason, held=self.loaded_model,
                                                       worker_rss_bytes=host_seen or None))
                    if started_resident and not resident_process.OWNER.active and not server_mode.coresident():
                        # The picture session started this worker only to hold the encoder between pictures
                        # (with co-residency it stays: it is the video worker too).
                        resident_process.OWNER.release('image_session_end')
        except BlockingIOError as error:
            failure = 'busy_video'
            failure_error = error
            kept_by = self.lease_kept(error)
        except resident_process.WorkerStillRunning as error:
            failure = 'worker_stuck'
            failure_error = error
        except TimeoutError as error:
            failure = 'timeout'
            failure_error = error
        except CardShort as error:
            failure = 'no_memory'
            failure_error = error
        except MemoryRanOut as error:
            failure = 'no_memory'
            failure_error = error
        except Exception as error:
            failure = 'timeout' if getattr(error, 'stalled', False) else 'worker_exit'
            failure_error = error
        finally:
            with self.mutex:
                self.process = self.worker = None
                self.show_idle()
                self.loaded_model = None
                self.per_request = False
                self.loading_full = False
                self.session_stop.set()
                if self._busy:
                    if not (failure == 'busy_video' and self.state.get('phase') == 'starting' and self.back_in_line(root)
                            or isinstance(failure_error, CardShort) and self.waits_for_room(failure_error)):
                        self.end_unmade(failure, failure_error)
                        if kept_by is not None and self.state.get('phase') == 'failed':
                            self.state['lease_held_by'] = kept_by
                elif failure_error is not None:
                    # Without a job (a warm-up for the page) nothing shows on the page; the run log keeps why.
                    logging.warning('[FreeVideo] Picture worker stopped without a job (%s): %s', failure, failure_error)
                self.queue_wake.set()

    def alone_again(self, session, value):
        """After a memory error: everything idle on the card is let go (the picture and the video models kept beside
        each other included) and the request is sent to the same worker again. False while a video holds the card."""
        if self.stop.is_set() or self.session_stop.is_set():
            return False
        from ..steward import STEWARD
        try:
            STEWARD.give_card('image')
            if isinstance(value.get('h3'), dict):
                value['h3']['resident_endpoint'] = self.resident_endpoint()  # the worker went with the rest
            session.send(action='generate', **value)
        except (BlockingIOError, OSError):
            return False
        with self.mutex:
            self.state.update(phase='progress', stage='start', fraction=0)
        return True

    def room_after_end(self, value):
        """After the system ended the worker (or it ran out of memory) while it denoised or decoded: everything idle on
        the card is let go, as for a memory error (alone_again), and the request is marked for a fresh worker to make it
        with the decode in tiles and the weights in pageable memory. False when the job was stopped meanwhile or a
        video holds the card: the end is then reported as it was."""
        if self.stop.is_set() or self.session_stop.is_set():
            return False
        from ..steward import STEWARD
        try:
            STEWARD.give_card('image')
        except BlockingIOError:
            return False
        except Exception:
            logging.getLogger(__name__).warning('Freeing the card before the picture\'s second try failed', exc_info=True)
        if self.stop.is_set() or self.session_stop.is_set():
            return False
        try:
            # What the ended worker may have begun writing: the name is this job's own, and the worker creates it anew.
            Path(value['path']).unlink(missing_ok=True)
        except OSError:
            try:
                value['path'] = self.output_path(named=True, suffix=Path(value['path']).suffix)
            except ValueError:
                return False
        value['lean'] = True
        with self.mutex:
            # The page shows the picture starting over, as after a memory error (alone_again).
            self.state.update(phase='progress', stage='start', fraction=0)
        return True

    @staticmethod
    def ended_from_outside(error):
        """True for a worker end the system caused or that ran out of memory: an exit code of an end from outside
        (OUTSIDE_EXITS, or -1 as some Windows readers give TerminateProcess(-1)), or memory named in its last words.
        Never for a clean exit, a stop this program asked for, or an end whose code is unknown."""
        code = getattr(error, 'exit_code', None)
        if type(code) is not int or code == 0 or isinstance(error, WorkerIdleExit):
            return False
        reading = getattr(error, 'exit_reading', None)
        reading = reading if isinstance(reading, dict) else {}
        if reading.get('exit_class') == 'stopped_by_us':
            return False
        if code == -1 or reading.get('exit_class') in OUTSIDE_EXITS:
            return True
        kinds = getattr(error, 'stderr_kinds', None) or reading.get('stderr_kinds') or ()
        return bool(MEMORY_COMPLAINTS & set(kinds)) or bool(re.search(r', (out of memory|MemoryError)\)$', str(error)))

    @staticmethod
    def second_exit(error, second):
        """The error a second try's worker exit is reported with: both exit codes when both tries ended the worker,
        otherwise the second try's own error."""
        earlier = str(error)
        if earlier.startswith('worker_exit (') and str(second).startswith('worker_exit'):
            combined = RuntimeError('%s; first try: %s' % (second, earlier[len('worker_exit '):]))
            combined.stalled = getattr(second, 'stalled', False)
            reading = getattr(second, 'exit_reading', None)
            if isinstance(reading, dict):
                combined.exit_reading = dict(reading, earlier_exit_code=getattr(error, 'exit_code', None))
            return combined
        return second

    def shrink(self, value, row, context):
        """After a memory error while working on the picture, step the size down for one more try.

        The ladder is the one start-up fitting uses (32-pixel grid, 512 pixels at the least);
        the step grows with the size so a big canvas needs few tries. H3 Image goes no lower than the 4 MP it
        starts at. False at the smallest size.
        """
        # Read at a smaller size, references need less both where they are encoded and beside the picture.
        smaller = (value.get('model') == image_model.H3 and bool(value.get('images')) and isinstance(value.get('h3'), dict)
                   and (value['h3'].get('reference_edge') or reference_fit.EDGES[0]) > reference_fit.EDGES[-1])
        spare = self.can_spare(value, row, context)
        if (value.get('model') == image_model.MOSS or row.get('code') != 'no_memory'
                or row.get('stage') == 'text' or row.get('stage') == 'load' and not spare or row.get('stage') == 'encode' and not smaller
                or self.stop.is_set() or self.session_stop.is_set()):
            return False
        width, height = value['width'], value['height']
        if value.get('model') == image_model.H3:
            if spare:
                # The same picture once more, held to the least it can be made in, before anything of it gets smaller.
                return self.least_way(value, row, context)
            if smaller:
                # The picture stays the size asked for: nothing is said of another one.
                value['h3']['reference_edge'] = reference_fit.EDGES[-1]
                with self.mutex:
                    self.state.update(phase='progress', stage='start', fraction=0)
                return True
            # Its weights are read again for every try, so the steps are big.
            size = image_model.smaller_h3(width, height, width * height * .6)
            return size is not None and self.step_down(value, *size, context)
        long, short = max(width, height), min(width, height)
        if not self.keeps_size(value) and self.our_limit(value, row):
            side = int(long * math.sqrt(KEPT_SIZE / (width * height))) // 32 * 32
        else:
            # A worker that had to load the model again costs seconds per try; take bigger steps then.
            side = long - max(32, long // (8 if row.get('reloaded') else 16) // 32 * 32)

        least = 512 if short >= 512 else 256

        def fitted(length):
            other = (short * length + long * 16) // (long * 32) * 32
            return other if least == 512 else max(least, other)

        if side < 512 or fitted(side) < least:
            # The step would jump past the least size: try that size itself before giving up.
            side = next((n for n in range(512, long, 32) if fitted(n) >= least), None)
            if side is None:
                return False
        other = fitted(side)
        return self.step_down(value, *((side, other) if width >= height else (other, side)), context)

    @staticmethod
    def can_spare(value, row, context):
        """Whether H3 Image has not yet tried this picture in the least room it can be made in.

        It puts its words' layers on the card and runs them before the first step: a card that is short there is short in
        the stage 'load', and the least way needs a gigabyte and a half less of it."""
        return (row.get('code') == 'no_memory' and value.get('model') == image_model.H3 and row.get('stage') not in ('text', 'encode')
                and isinstance(value.get('h3'), dict) and not value['h3'].get('sparing')
                and (getattr(context, 'h3_plan', None) or {}).get('sparing') is not True
                and not (row.get('stage') == 'load' and row.get('memory') in ('host', 'ram')))

    def least_way(self, value, row, context):
        """The same picture once more, held to the least it can be made in; False when that was tried or is no help."""
        if not self.can_spare(value, row, context) or self.stop.is_set() or self.session_stop.is_set():
            return False
        value['h3']['sparing'] = True
        with self.mutex:
            self.state.update(phase='progress', stage='start', fraction=0)
        return True

    @staticmethod
    def nothing_smaller(value):
        """Whether ``shrink`` has no step for this request: MOSS makes one size, H3 none under the 4 MP it starts at."""
        if value.get('model') == image_model.MOSS:
            return True
        width, height = value['width'], value['height']
        return (value.get('model') == image_model.H3 and not value.get('images')
                and image_model.smaller_h3(width, height, width * height * .6) is None)

    @staticmethod
    def keeps_size(value):
        """Whether this picture is tried past our limit before it is made smaller (KEPT_SIZE)."""
        return (value.get('model') or image_model.QWEN) == image_model.QWEN and value['width'] * value['height'] <= KEPT_SIZE * 1.04    # sides are whole steps

    @staticmethod
    def our_limit(value, row):
        """Whether it was our own limit that this try ran into."""
        return (row.get('code') == 'no_memory' and row.get('memory') not in ('host', 'ram') and type(row.get('limit_bytes')) is int
                and not value.get('without_limit'))

    def past_the_limit(self, value, row):
        """The same picture held to no limit of ours, once: at the size asked for, or where nothing smaller is left. False when it
        was not our limit, or this was that try, and on Windows always: what is over the limit there goes into the computer's
        memory, which no work of ours may do."""
        if windows() or not self.our_limit(value, row) or self.stop.is_set() or self.session_stop.is_set():
            return False
        value['without_limit'] = True
        with self.mutex:
            self.state.update(phase='progress', stage='start', fraction=0, slow=True)
        return True

    @staticmethod
    def asked_for(value):
        return (value.get('model') or image_model.QWEN, value['width'], value['height'], len(value.get('images') or ()),
                bool(value.get('mask')), bool(value.get('loras')))

    def card_free(self, context):
        from ..resident_process import gpu_memory
        memory = gpu_memory((getattr(context, 'machine', None) or {}).get('gpu_uuid'))
        return memory[1] - memory[0] if memory else None

    def as_it_worked(self, asked, value, free, context):
        """A picture like one that only the last try made begins with that try, for a while and until there is clearly more
        room on the card. A smaller size alone is not kept: the shortage may have passed."""
        worked = self.worked.get(asked)
        if worked is None:
            return
        if (time.monotonic() - worked['at'] > WORKED_FOR
                or free is not None and worked['free'] is not None and free > worked['free'] + ROOM_AGAIN):
            del self.worked[asked]
            return
        if worked['reference_edge'] is not None and isinstance(value.get('h3'), dict):
            value['h3']['reference_edge'] = worked['reference_edge']
        if worked['sparing'] and isinstance(value.get('h3'), dict):
            value['h3']['sparing'] = True
        if worked['size'] != (value['width'], value['height']):
            self.step_down(value, *worked['size'], context)
        value['without_limit'] = True
        with self.mutex:
            self.state['slow'] = True

    def step_down(self, value, to_width, to_height, context):
        """The next try's size, and what the page says about it; True."""
        width, height = value['width'], value['height']
        value['width'], value['height'] = to_width, to_height
        with self.mutex:
            fitted = self.state.get('fitted') or {}
            requested = fitted.get('requested') or dict(width=width, height=height)
            self.state['fitted'] = dict(width=value['width'], height=value['height'], requested=requested)
            self.state.update(phase='progress', stage='start', fraction=0)
        context.update_request(value)
        return True

    @staticmethod
    def readable(path):
        """Only the start of the file is read: a picture in a format that is not read here (HEIC), a broken one or one
        with more pixels than Pillow opens is refused by name now, not as a failed generation later."""
        from PIL import Image
        try:
            with open_picture(path):
                pass
        except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
            raise ValueError('invalid_media') from None

    @staticmethod
    def result_size(value):
        """The size of the picture the worker writes: the requested one, except for a region edit, which is made at the
        requested (or memory-fitted) size and blended over the picture it edits, so it keeps that picture's size, and a
        picture made larger, which has the frame's size whatever size it was painted at."""
        if value.get('expand'):
            return value['expand']['width'], value['expand']['height']
        if value.get('mask') and value.get('images'):
            from PIL import Image
            try:
                return shown_size(value['images'][0])
            except (OSError, Image.DecompressionBombError):
                pass
        return value['width'], value['height']

    @staticmethod
    def worker_gone(session, heard, requested_stop=False, loading=False):
        """The error for a worker pipe that ended; it carries the exit code for the report.

        ``loading`` is true while the worker has reported nothing beyond loading its weights.
        """
        error = Service.worker_gone_error(session, heard, loading=loading, requested_stop=requested_stop)
        code = getattr(error, 'exit_code', None)
        if code is not None:
            # The worker cannot report its memory once it is gone: read this process's view now.
            from ..exit_diagnostics import exit_reading, memory_sample, read_crash_stack
            reading = dict(exit_reading(code, requested_stop=requested_stop), memory=memory_sample())
            kinds = getattr(error, 'stderr_kinds', None)
            if kinds:
                reading['stderr_kinds'] = kinds
            if reading.get('exit_class') in ('native_crash', 'abort'):
                stack = read_crash_stack(getattr(session.process, 'crash_file', None))
                if stack:
                    reading['native_stack'] = stack
            error.exit_reading = reading
        return error

    @staticmethod
    def worker_gone_error(session, heard, loading=False, requested_stop=False):
        try:
            code = session.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            code = None
        if code == 0 and not heard:
            idle = WorkerIdleExit('worker_exit (exit code 0, before any answer)')
            idle.exit_code = 0
            return idle
        if code is None:
            return RuntimeError('worker_exit')
        session.error_reader.join(timeout=1)
        # What the worker wrote can hold a prompt or a user's folder: only a fixed word for
        # the kind of failure leaves this function, never any of the text.
        # Its last error only: an earlier picture's, or one it made up for, is not why it ended.
        words, _ = last_error(session.tail)
        kind = next((name for name, pattern in FAILURE_KINDS if pattern.search(words)), '')
        from ..exit_diagnostics import stderr_kinds
        kinds = stderr_kinds(words)
        session.tail = ''
        message = 'worker_exit (exit code %d%s)' % (code, ', ' + kind if kind else '')
        # A worker that ended with an error before answering never ran the request; one
        # fresh worker gets it, and a second exit is reported with its own last words.
        # A native crash while the weights were still loading ran nothing of the request either.
        from ..exit_diagnostics import exit_reading
        crashed_loading = (loading and code != 0 and not requested_stop
                           and exit_reading(code).get('exit_class') == 'native_crash')
        error = (WorkerEarlyExit if (not heard and code > 0) or crashed_loading else RuntimeError)(message)
        error.exit_code = code
        error.stderr_kinds = kinds
        return error

    def card_taken(self):
        """Where the worker takes the card for each picture: a sound under way is seen before the worker waits for it."""
        from ..locking import sound_on_card
        if self.per_request and sound_on_card() is not None:
            raise BlockingIOError('busy_video')

    def infer(self, session, value):
        # The readings taken while the worker runs are what a report needs when the system ends it.
        context = self.context
        sampler = None
        self.card_taken()
        if context is not None:
            try:
                sampler = context.memory_sampler or MemorySampler(context)
                context.memory_sampler = sampler
                sampler.start(session)
            except Exception:
                sampler = None
        try:
            return self.run_inference(session, value)
        finally:
            if sampler is not None:
                sampler.stop()
            self.close_run_record()

    def output_root(self):
        try:
            return Path(self.folders.get_output_directory())
        except Exception:
            return None

    def open_run_record(self, context, session):
        """Write what a restart or a power loss would leave: the picture's record, its report so far, and the card's
        samples. Neither can stop the picture."""
        self.run_record = None
        self.run_monitor = None
        try:
            root = self.output_root()
            if root is None or self.key is None:
                return
            from .. import interrupted_runs
            folder = interrupted_runs.image_start(root, self.key, context.report_id, self.progress_report(context))
            self.run_record = folder
            self.run_stage = None
            machine = getattr(context, 'machine', None) or {}
            if folder is not None and machine.get('device_backend', 'cuda') == 'cuda':
                from ..monitoring import Monitor
                process = getattr(session, 'process', None)
                self.run_monitor = Monitor(folder / interrupted_runs.IMAGE_SAMPLES, interval=.5,
                                           device=machine.get('gpu_uuid'), pid=getattr(process, 'pid', None)).start()
        except Exception:
            logging.getLogger(__name__).debug('The picture\'s record could not be started.', exc_info=True)

    def update_run_record(self, context, stage):
        folder = getattr(self, 'run_record', None)
        if folder is None or stage == getattr(self, 'run_stage', None):
            return
        self.run_stage = stage
        from .. import interrupted_runs
        interrupted_runs.image_update(folder, self.key, context.report_id, self.progress_report(context))

    def close_run_record(self):
        monitor, folder = getattr(self, 'run_monitor', None), getattr(self, 'run_record', None)
        self.run_monitor = self.run_record = None
        try:
            if monitor is not None:
                monitor.stop()
        except Exception:
            pass
        from .. import interrupted_runs
        interrupted_runs.image_end(folder)

    def run_inference(self, session, value):
        context = self.context or Context('generate', value)
        heard = False
        habit = keep.path(self.habit_root)
        if 'keep_seconds' not in value:
            keep.note('image', habit)
        # How long the worker may wait for the next picture; it applies that only with the whole model on the card.
        value['keep_seconds'] = keep.keep_seconds(habit)
        context.report_id = uuid.uuid4().hex
        self.start_forecast(context, value, habit)
        self.open_run_record(context, session)
        if isinstance(value.get('h3'), dict):
            # The picture session may have started the resident worker after this request was prepared.
            value['h3']['resident_endpoint'] = self.resident_endpoint()
        if context.asked is None:
            context.asked = self.asked_for(value), self.card_free(context)
            self.as_it_worked(context.asked[0], value, context.asked[1], context)
        loading = True
        # The worker has reported a step of this picture, or its decode.
        begun = False
        # The worker has reported denoising or decoding this picture.
        late = False
        limit = {image_model.H3: H3_INFERENCE_TIMEOUT, image_model.MOSS: MOSS_INFERENCE_TIMEOUT}.get(value.get('model'), INFERENCE_TIMEOUT)
        model = value.get('model') or image_model.QWEN
        if session.owed and (session.loads != model or session.silent()):
            # It loads another model, or stands still: a fresh worker makes this one (attempt).
            self.end_worker(session, .5)
            session.owed.clear()
            raise WorkerEarlyExit('worker_exit (it was loading for a stopped picture)')
        # The worker takes one picture at a time: what it says until it answered the stopped ones is this one's load.
        waits = bool(session.owed)
        try:
            if not waits:
                session.send(action='generate', **value)
        except OSError:
            raise self.worker_gone(session, heard, self.stop.is_set())
        cancelled_at, grace = None, CANCEL_GRACE
        step_at = last = longest = None    # the last denoising report, and how long the step before it and the slowest so far took
        exclusive_done = False
        plan = getattr(context, 'plan', None)
        watch = MemoryWatch() if self.unified_total(getattr(context, 'machine', None) or {}) is not None \
            and isinstance(plan, dict) and plan.get('feasible') is False else None
        clock = slept.Awake()
        deadline = clock() + limit
        # Until when the decode may say nothing; None in every other stage and on a Mac.
        silent_until = None
        watched = sys.platform != 'darwin' and (value.get('model') or image_model.QWEN) == image_model.QWEN
        while True:
            # An Apple GPU short of memory is watched while a picture loads (MemoryWatch): not without one.
            if self.stop.is_set() and cancelled_at is None and (waits or not begun and watch is None):
                # Nothing of the picture is drawn yet: its words or its model are being read, in an order of each model's own.
                # Ending the worker would throw the load away, and one asked for next would begin it again: stopped again
                # and again, none would ever be made.
                if not waits:
                    session.send(action='cancel')
                    session.owed.append(value['path'])
                    session.loads = model
                with self.mutex:
                    self.end_unmade('cancelled')
                    self.show_idle()
                    self.queue_wake.set()
                return
            if self.stop.is_set() and cancelled_at is None:
                session.send(action='cancel')
                cancelled_at, grace = clock(), CANCEL_GRACE
                if step_at is not None and self.state.get('stage') == 'denoise':
                    # Models look at a stop between two steps only. On a small card one step takes twice as long as
                    # the next, and the first, which nothing was timed before, longer than most.
                    if longest is None:
                        grace = CANCEL_GRACE * 3
                    elif step_at + last * 1.2 + 1. - cancelled_at <= CANCEL_STEP_WAIT:
                        grace = min(CANCEL_STEP_WAIT, max(CANCEL_GRACE, step_at + longest * 2 + 1. - cancelled_at))
            if cancelled_at is not None and clock() - cancelled_at > grace:
                raise TimeoutError('cancelled')
            if self.session_stop.is_set():
                return
            if watch is not None and cancelled_at is None and watch.short():
                stage = self.state.get('stage')
                self.end_worker(session, 1)
                error = MemoryRanOut('The picture was stopped: the computer is out of memory')
                # Once more, in a fresh worker (room_after_end), and only once: at the least size the picture can be made.
                error.ended_late = not value.get('lean')
                while error.ended_late and self.shrink(value, dict(code='no_memory', stage=stage, reloaded=True), context):
                    pass
                raise error
            try:
                row = session.rows.get(timeout=.05)
            except queue.Empty:
                # Judged once all that the worker has said is read.
                if waits and session.silent():
                    self.end_worker(session, .5)
                    session.owed.clear()
                    raise WorkerEarlyExit('worker_exit (its load stood still)')
                if silent_until is not None and cancelled_at is None and clock() > silent_until:
                    self.end_worker(session, .5)
                    error = RuntimeError('worker_exit (decode stalled)')
                    error.stalled = error.ended_late = True
                    raise error
                if clock() > deadline:
                    raise TimeoutError('timeout')
                continue
            if row is None:
                error = self.worker_gone(session, heard, self.stop.is_set(), loading=loading)
                # Not a value the page gave: the request the worker had was made once already (``lean``).
                if late and not value.get('lean') and not self.stop.is_set() and self.ended_from_outside(error):
                    error.ended_late = True
                raise error
            if row.get('phase') == 'card':
                # Read beside the work: it says nothing of whether the work goes on.
                context.note_card(row)
                continue
            session.heard_at = session.clock()
            if waits and session.settle(row):
                if not session.owed:
                    waits = False
                    try:
                        session.send(action='generate', **value)
                    except OSError:
                        raise self.worker_gone(session, heard, self.stop.is_set())
                    deadline = clock() + limit
                continue
            if waits and (row.get('phase') != 'progress' or row.get('stage') in LATE_STAGES):
                # Of the stopped picture only the load is this one's too: a step it began before it heard the stop is not.
                continue
            phase = row.get('phase')
            # The end of a warm-up sent before this picture is no answer to it: a worker that leaves at its idle limit
            # right after one never read the picture, which then goes to a fresh worker.
            heard = heard or not waits and phase not in ('warmed', 'room')
            if phase == 'progress':
                stage, fraction = row.get('stage'), row.get('fraction')
                loading = loading and stage in ('start', 'load', 'text_load')
                begun = begun or stage in ('denoise', 'decode')
                late = late or stage in LATE_STAGES
                if stage == 'text_load':
                    # The text encoder is loading, inside the text stage: the page says the model is loading, while
                    # the stage times, the time estimate and failure reports stay with the text.
                    deadline = clock() + limit
                    with self.mutex:
                        context.note_encoder_load(True)
                        self.state.update(phase='cancelling' if self.stop.is_set() else 'progress',
                                          stage='load', fraction=0)
                elif (stage in STAGES and type(fraction) in (int, float)
                        and math.isfinite(fraction) and 0 <= fraction <= 1):
                    # The limit is for a worker that stops reporting, not for a slow first load.
                    deadline = clock() + limit
                    silent_until = clock() + (SLOW_DECODE_STALL if value.get('without_limit') else DECODE_STALL) if watched and stage == 'decode' else None

                    if stage == 'denoise':
                        now = clock()
                        if step_at is not None:
                            last = now - step_at
                            longest = max(longest or 0., last)
                        step_at = now
                    else:
                        step_at = last = longest = None
                    with self.mutex:
                        if self.state.get('stage') == stage and type(self.state.get('fraction')) in (int, float):
                            fraction = max(fraction, self.state['fraction'])
                        context.note_encoder_load(False)
                        context.timing.enter(stage)
                        context.note_progress(stage, fraction)
                        if getattr(context, 'forecast', None) is not None:
                            context.forecast.update(stage, float(fraction))
                        self.state.update(phase='cancelling' if self.stop.is_set() else 'progress',
                                          stage=stage, fraction=fraction)
                        self.update_run_record(context, stage)
            elif phase in ('warmed', 'room'):
                # The end of a warm-up the queue sent before this picture, or an answer to other work that came first;
                # the picture's own rows follow.
                pass
            elif phase == 'preview':
                self.keep_preview(row)
            elif phase == 'plan':
                context.note_plan(row.get('plan'))
            elif phase in ('result', 'error'):
                if phase == 'error' and row.get('code') == 'no_memory':
                    context.note_shortage(value, row)
                # Where there is no smaller size to try, the try with the card to itself is also made in the least room, or,
                # after that, held to no limit of ours.
                last = (phase == 'error' and not exclusive_done and self.nothing_smaller(value)
                        and (self.least_way(value, row, context) or self.past_the_limit(value, row)))
                if self.stop.is_set() or row.get('code') == 'cancelled':
                    result = dict(phase='cancelled')
                elif phase == 'error' and row.get('code') == 'no_memory' and not exclusive_done \
                        and self.alone_again(session, value):
                    # The same picture once more with the card to itself, before it is made smaller.
                    exclusive_done = True
                    deadline, silent_until = clock() + limit, None
                    continue
                elif phase == 'error' and (last or self.keeps_size(value) and self.past_the_limit(value, row)
                                           or self.least_way(value, row, context) or self.short_of_card(value, row)
                                           or self.shrink(value, row, context) or self.past_the_limit(value, row)):
                    # The same worker once more: past our limit, or the next size down.
                    session.send(action='generate', **value)
                    deadline, silent_until = clock() + limit, None
                    continue
                elif phase == 'error':
                    code = row.get('code')
                    self.worked.pop(context.asked[0], None)
                    result = self.failed(code, context, row=row)
                else:
                    path = Path(value['path'])
                    if row.get('path') != str(path) or path.is_symlink() or not path.is_file():
                        raise RuntimeError('worker_exit')
                    with open_picture(path) as image:
                        if image.format != ('JPEG' if path.suffix == '.jpg' else 'PNG') or image.size != self.result_size(value):
                            raise RuntimeError('worker_exit')
                        image.verify()
                    seconds = row.get('seconds')
                    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
                        raise RuntimeError('worker_exit')
                    if exclusive_done:
                        from ..oom_guard import record
                        record('image', 'picture', 'no_memory')
                    if value.get('without_limit') and context.shortages:
                        h3 = value['h3'] if isinstance(value.get('h3'), dict) else {}
                        self.worked[context.asked[0]] = dict(
                            size=(value['width'], value['height']), reference_edge=h3.get('reference_edge'),
                            sparing=h3.get('sparing') is True, free=context.asked[1], at=time.monotonic())
                    self.keep_forecast(context)
                    self.note_model(path, value.get('model') or image_model.QWEN)
                    # How long this computer took to make it, kept with the picture: its card says it wherever it is put.
                    record = getattr(context, 'work_record', None)
                    if isinstance(record, dict):
                        record = dict(record, seconds=round(seconds, 1))
                        edge = row.get('reference_edge')
                        if edge in reference_fit.ALL_EDGES[1:]:
                            record['reference_edge'] = edge
                    self.note_record(path, record)
                    self.copy_to_output(path)
                    receipts = row.get('receipts')
                    from ..private_refs import hold
                    hold('image:' + path.name, value.get('images') or (), input_root=self.input_directory(),
                         receipts=[r for r in receipts if isinstance(r, str)] if isinstance(receipts, list) else ())
                    report_id = getattr(context, 'report_id', None)
                    if report_id:
                        done = context.report('succeeded', row=row, outcome='succeeded', worker_restarts=self.worker_restarts,
                                              forecast=self.forecast_facts(context))
                        with self.mutex:
                            self.reports[report_id] = done
                            self.reports.move_to_end(report_id)
                            while len(self.reports) > REPORT_LIMIT:
                                self.reports.popitem(last=False)
                        self.keep_picture_report(path, report_id, done)
                    result = dict(phase='complete', file='freevideo-image/' + path.name,
                                  seconds=seconds, plan=row.get('plan'), report_id=report_id)
                    if isinstance(row.get('attention'), dict):
                        result['attention'] = row['attention']
                    # The model read only part of the description: the page says so on the picture.
                    cut = row['plan'].get('prompt_cut') if isinstance(row.get('plan'), dict) else None
                    if isinstance(cut, dict):
                        result['prompt_cut'] = cut
                    # The seed the picture was made with, also when the request named none.
                    seed = row['plan'].get('seed') if isinstance(row.get('plan'), dict) else None
                    seed = value.get('seed') if type(seed) is not int else seed
                    if type(seed) is int:
                        result['seed'] = seed
                with self.mutex:
                    if 'fitted' in self.state:
                        result['fitted'] = self.state['fitted']
                    self.state = result
                    self.preview = None
                    self._busy = False
                    self.show_idle()
                    from .. import job_record
                    job_record.image(self.key, result, started_at=getattr(self, 'started_at', None))
                    if self.line is not None:
                        self.line.end(self.key)             # it is made, also as FreeVideo closes
                    self.batch_ended(self.key, result)
                    self.context = None
                    # Remove the job's uploads now, not when the page next asks: a page that was stopped,
                    # closed or reloaded never asks again.
                    self.drop_uploads(self.key)
                    self.queue_wake.set()
                return


def stop_prestart_for_generation(server, video=None):
    """Before a video: the picture worker stops, or stays when the planner places ``video`` the same beside it.
    False when it stayed; None without a picture service."""
    service = getattr(server, '_freevideo_image_gen', None)
    if service is not None:
        return service.stop_for_generation(video=video)
    return None


def refusal(error):
    """What a page is told of a request that is not taken, `error` a ValueError of Service.admit."""
    if isinstance(error, FailureError):
        return error.status
    code = str(error) if str(error) in ERRORS or str(error) == 'closed' else 'invalid_request'
    return dict(messages(code), phase='failed', error=code, report_id=None, stage='start')


def get_service(server=None):
    """The image service of this server, for callers in the same process (the Agent).

    They call ``start('generate', {...})``, ``status(job)``, ``cancel(job)`` and
    ``info()`` directly with the same arguments, results and error codes as the
    HTTP routes; only the page token is not needed. None before ``register()``.
    """
    if server is None:
        from .. import host
        server = host.server()
    return getattr(server, '_freevideo_image_gen', None)


def release_idle_worker(server, room=None):
    """Hand engine.lock back from a worker that is only waiting for its idle exit. ``room`` (card, host bytes) is what
    the work needs: a worker that holds no lease stays where that much is free beside it."""
    service = getattr(server, '_freevideo_image_gen', None)
    if service is not None:
        service.stop_for_generation(only_idle=True, **(dict(room=room) if room is not None else {}))


def load_at_start():
    """Models load as FreeVideo starts, once ComfyUI has finished starting (its queue answers): all of them on a server, the
    kinds used lately on a desktop. Somebody sits before a desktop: the page first, then the engine and the models."""
    time.sleep(START_DELAY_SECONDS)
    if not server_mode.enabled():
        from ..encoder_prewarm import ASIDE
        ASIDE.settle()
    logging.info('[FreeVideo] Loading the models at start: %s', server_mode.warm_at_start())


def register():
    from aiohttp import web
    from .. import host
    folder_paths = host.folders()
    from ..comfy_bridge import installation
    server = host.server()
    if server is None or getattr(server, '_freevideo_image_gen', None) is not None:
        return

    def video_busy():
        from ..steward import STEWARD
        return STEWARD.video_busy(server) or Service._video_busy()

    def paused():
        try:
            from ..tasks import page_chain
            return page_chain.paused(server)
        except Exception:  # noqa: BLE001 - a pause that cannot be read stops nothing (tasks/queue_hold.held)
            logging.warning('[FreeVideo] Could not ask whether the queue is paused', exc_info=True)
            return False

    service = Service(installation, folder_paths.get_input_directory, video_busy=video_busy, folders=folder_paths, paused=paused)
    server._freevideo_image_gen = service

    def works_deleted(names):
        # A deleted picture's library card goes with it, whichever page deleted it and even if that page is closed;
        # an Agent job that made it keeps no prompt or pictures of it.
        jobs = getattr(server, '_freevideo_agent', None)
        if jobs is not None and hasattr(jobs, 'forget_works'):
            try:
                jobs.forget_works(list(names))
            except Exception:
                logging.warning('[FreeVideo] Could not update the Agent jobs of a deleted picture.', exc_info=True)
        cast = getattr(jobs, 'cast', None)
        if cast is None:
            return
        wanted = set(names)
        with cast.changed:
            cards = [record['card']['id'] for record in list(cast.records.values())
                     if record['card'].get('kind') == 'image' and record['card'].get('description') in wanted]
        for card in cards:
            try:
                cast.delete(card, by='user', keep=False)        # it was only the picture, which is gone
            except Exception:
                logging.warning('[FreeVideo] Could not remove the library card of a deleted picture.', exc_info=True)
    service.on_works_deleted = works_deleted

    def cards_showing(names):
        """{picture: [{id, kind, name}]}: the characters, scenes and props each of these is shown by."""
        cast = getattr(getattr(server, '_freevideo_agent', None), 'cast', None)
        if cast is None:
            return {}
        wanted, found = set(names), {}
        with cast.changed:
            for record in list(cast.records.values()):
                card = record['card']
                if card.get('kind') == 'image' or card.get('tombstone'):
                    continue
                for key in ('images', 'candidates'):
                    for row in card.get(key) or []:
                        file = row.get('media', {}).get('file') if isinstance(row, dict) and isinstance(row.get('media'), dict) else None
                        if file in wanted and not any(each['id'] == card.get('id') for each in found.setdefault(file, [])):
                            found[file].append(dict(id=card.get('id'), kind=card.get('kind'), name=card.get('name') or ''))
        return found
    service.cards_showing = cards_showing

    def works_in_use(names):
        return {file: list(dict.fromkeys(row['name'] for row in rows)) for file, rows in cards_showing(names).items()}
    service.works_in_use = works_in_use

    opened = time.monotonic()

    def held_elsewhere():
        """What later.py keeps, which reads its list as FreeVideo opens. A start without it says so once it had the time to be there."""
        waits = getattr(server, '_freevideo_later', None)
        return waits.held() if waits is not None else set() if time.monotonic() - opened > LATER_SECONDS else None
    service.held_elsewhere = held_elsewhere
    from .kept_line import Line
    service.line = Line(folder_paths.get_output_directory(), lambda: getattr(getattr(server, '_freevideo_agent', None), 'owned', True))

    def clean_page_uploads():
        while not service.closed and held_elsewhere() is None and time.monotonic() - opened < 2 * LATER_SECONDS:
            time.sleep(1)
        # A deletion an earlier run did not finish; then pictures of jobs that ended while no one here saw them end,
        # again every few hours.
        try:
            service.finish_trash(everything=True)
        except Exception:
            logging.warning('[FreeVideo] Could not finish deleting pictures.', exc_info=True)
        while not service.closed:
            try:
                removed = service.clean_page_uploads()
                if removed:
                    logging.info('[FreeVideo] Removed %d pictures left by image requests that had ended.', removed)
            except Exception:
                logging.warning('[FreeVideo] Could not remove pictures left by ended image requests.', exc_info=True)
            try:
                # Small copies of pictures that went while the engine was stopped do not stay (a listing also does this).
                from ..work_thumbnails import prune_pictures
                prune_pictures(service.input_directory())
            except Exception:
                logging.warning('[FreeVideo] Could not remove the small copies of removed pictures.', exc_info=True)
            time.sleep(6 * 3600)
    threading.Thread(target=clean_page_uploads, name='freevideo-image-page-uploads', daemon=True).start()
    from .. import video_warm
    from ..oom_guard import foreground_busy
    videos = video_warm.warmer(installation, busy=lambda: video_busy() or service.busy() or foreground_busy())
    token = secrets.token_urlsafe(24)
    if server_mode.enabled() or server_mode.keeps_idle():
        threading.Thread(target=load_at_start, name='freevideo-server-start', daemon=True).start()

    @server.routes.get('/freevideo/image-gen')
    async def info(request):
        try:
            # Off the event loop: reading the model folders takes a while, and the page's other requests (its works,
            # its pictures, every other FreeVideo route on this server) go on meanwhile.
            return web.json_response(dict(await asyncio.to_thread(service.info), token=token))
        except (OSError, ValueError):
            return web.json_response(dict(error='setup_required'), status=400)
        except image_pack.PackError as error:
            # Never an empty 500: the reason and the next step, in both languages.
            from ..failure_details import image_pack_error_code, image_pack_failure, image_pack_write_details
            code = image_pack_error_code(error)
            write = image_pack_write_details(error)
            return web.json_response(dict(error=code, message_en=image_pack_failure(code, write=write)['detail'],
                                          message_zh=image_pack_failure(code, zh=True, write=write)['detail']), status=409)
        except Exception:
            # A damaged model folder or pack record must not turn into a plain-text 500 that blocks every later action.
            logging.getLogger(__name__).exception('image info failed')
            return web.json_response(dict(error='model_unreadable', **messages('model_unreadable')), status=500)

    @server.routes.get('/freevideo/image-gen/line')
    async def line(request):
        # Asked every few seconds by the launcher: counts only, no model folder is read and nothing is waited for.
        waiting = list(service.pending)
        held = sum(service.held_back(row['value']) for row in waiting) if waiting and service.paused() else 0
        return web.json_response(dict(making=service._busy, waiting=len(waiting), held=held), headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/image-gen/report/{report_id}')
    async def report(request):
        value = service.report(request.match_info['report_id'])
        headers = {'Cache-Control': 'no-store'}
        if value is None:
            return web.json_response(dict(error='unknown_report'), status=404, headers=headers)
        from datetime import datetime, timezone
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        headers['Content-Disposition'] = 'attachment; filename="FreeVideo-report-%s.json"' % stamp
        return web.json_response(value, headers=headers)

    @server.routes.post('/freevideo/video/{action}')
    async def video_action(request):
        """The creation panel's warm-up: {level, mode} only. The panel asks through ComfyUI's own request helper,
        as for its other /freevideo calls, without the image view's page token: the request carries nothing but
        the level and the mode, and the worst it can do is read the video model ahead."""
        try:
            if request.content_length and request.content_length > 1024:
                raise ValueError('invalid_request')
            value = json.loads(await request.content.read(1025) or b'{}')
            name = request.match_info['action']
            if name == 'warm':
                result = await asyncio.to_thread(videos.warm, value)
            elif name == 'warm-cancel':
                result = await asyncio.to_thread(videos.cancel)
            elif name == 'in-use':
                from ..encoder_prewarm import ASIDE
                result = ASIDE.step()
            else:
                return web.json_response(dict(error='unknown_action'), status=404)
        except (ValueError, TypeError):
            return web.json_response(dict(error='invalid_request'), status=400)
        return web.json_response(result, headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/image-gen/{action}')
    async def action(request):
        header = request.headers.get('X-FreeVideo-Image', '')
        if not secrets.compare_digest(header.encode('utf-8'), token.encode('utf-8')):
            return web.json_response(dict(error='reload'), status=403)
        value = None
        try:
            if request.content_length and request.content_length > BODY_LIMIT:
                raise ValueError('invalid_request')
            body = bytearray()
            while True:
                chunk = await request.content.read(min(8192, BODY_LIMIT + 1 - len(body)))
                if not chunk:
                    break
                body.extend(chunk)
                if len(body) > BODY_LIMIT:
                    raise ValueError('invalid_request')
            value = json.loads(body)
            if not isinstance(value, dict):
                raise ValueError('invalid_request')
            name = request.match_info['action']
            if name == 'cast-views':
                from .cast_views import page_views
                result = page_views(value.get('description'), value.get('kind', 'character'), value.get('subject'))
            elif name == 'status':
                # By the page's own name for a request: whether one whose answer was lost was taken. It asks only.
                result = service.job_of(value['request']) if 'request' in value else service.status(value.get('job'))
            elif name == 'preview':
                found = service.preview_image(value.get('job'))
                if found is None:
                    return web.json_response(dict(error='no_preview'), status=404, headers={'Cache-Control': 'no-store'})
                return web.Response(body=found[1], content_type='image/jpeg',
                                    headers={'Cache-Control': 'no-store', 'X-FreeVideo-Preview-Serial': str(found[0])})
            elif name == 'cancel':
                result = service.cancel(value.get('job'))
            elif name == 'warm':
                result = await asyncio.to_thread(service.warm, value)
            elif name == 'warm-cancel':
                result = service.unwarm()
            elif name == 'discard-uploads':
                result = service.discard_uploads(value.get('images'))
            elif name in ('pack-install', 'pack-cancel'):
                stopped = service.cancelled_pack(value.get('model')) if name == 'pack-cancel' else None
                result = service.pack_action(name.split('-')[1], model=value.get('model'))
                waits = getattr(server, '_freevideo_later', None)
                if stopped is not None and waits is not None:
                    await asyncio.to_thread(waits.let_go, ('image', stopped))       # the pictures that were to follow this download
            elif name == 'pack-remove':
                # Handing back an idle picture worker waits for it to end: off the event loop.
                result = await asyncio.to_thread(service.remove_model, value.get('model'))
            elif name in ('segment-install', 'segment-cancel'):
                result = service.pack_action(name.split('-')[1], group='segment')
            elif name == 'segment':
                result = await asyncio.to_thread(service.segment, value)
            elif name == 'face-box':
                result = await asyncio.to_thread(service.face_box, value)
            elif name == 'reference-room':
                result = await asyncio.to_thread(service.reference_room, value)
            elif name == 'history':
                result = service.history(value.get('offset', 0), value.get('limit'))
            elif name == 'history-delete':
                result = await asyncio.to_thread(service.history_delete, value.get('file'))
            elif name == 'history-delete-many':
                result = await asyncio.to_thread(service.history_delete_many, value.get('files'))
            elif name == 'history-save':
                result = await asyncio.to_thread(service.history_save, value)
            elif name == 'history-trash':
                result = await asyncio.to_thread(service.history_trash, value.get('files'),
                                                 **({'keep': True} if value.get('keep') is True else {}))
            elif name == 'history-trashed':
                result = await asyncio.to_thread(service.history_trashed)
            elif name == 'history-restore':
                result = await asyncio.to_thread(service.history_restore, value.get('files'))
            elif name == 'history-purge':
                result = await asyncio.to_thread(service.history_purge, value.get('files'))
            elif name == 'history-undo':
                result = await asyncio.to_thread(service.history_undo, value.get('batch'))
            elif name == 'history-open':
                # It opens a window on this computer: not for another device, also not through the LAN access proxy.
                from ..comfy_monitor import from_this_machine
                if not from_this_machine(request):
                    raise ValueError('invalid_request')
                picture = [value['file']] if value.get('file') is not None else []
                result = await asyncio.to_thread(service.history_open, *picture)
            else:
                from .. import canvas_origin
                with canvas_origin.asked_by(request):
                    result = await asyncio.to_thread(service.start, name, value, page=True)
            return web.json_response(result)
        except FailureError as error:
            return web.json_response(error.status, status=400)
        except (ValueError, OSError) as error:
            code = str(error)
            if code in ('unknown_job', 'closed'):
                result = dict(error=code)
            elif isinstance(error, ValueError):
                code = code if code in ERRORS else 'invalid_request'
                result = dict(phase='failed', error=code, report_id=None, stage='start')
                result.update(messages(code))
            else:
                # An OSError is not one of the request checks: a disk, a folder or a file went wrong, or something unexpected did.
                # It says what it is and carries a report, instead of being called a wrong setting.
                logging.getLogger(__name__).exception('image action failed')
                if isinstance(error, OSError) and ran_out(error):
                    reason = 'disk_full'
                elif isinstance(error, OSError) and write_refused(error):
                    reason = 'output_unwritable'
                else:
                    reason = classify_exception(error)
                try:
                    # The page asks for the works and the state again and again: only a picture's failure is written down.
                    action = request.match_info.get('action', '')
                    context = Context(action, value if isinstance(value, dict) else {})
                    result = service.failed(reason, context, error=error, keep=action in KINDS)
                    result.setdefault('error', reason)
                    result = dict(messages(result['error']), **result)
                except Exception:
                    result = dict(phase='failed', error=reason, report_id=None, stage='start')
                    result.update(messages(reason))
                return web.json_response(result, status=500)
            return web.json_response(result, status=400)
        except Exception as error:
            # Any other fault still answers in JSON with a reason code, the stage and a report, so the page can show
            # why it failed instead of failing to read a plain-text 500.
            logging.getLogger(__name__).exception('image action failed')
            try:
                action = request.match_info.get('action', '')
                context = Context(action, value if isinstance(value, dict) else {})
                result = service.failed(classify_exception(error), context, error=error, keep=action in KINDS)
            except Exception:
                result = dict(phase='failed', error='generation_failed', report_id=None, stage='start')
            result.setdefault('error', 'generation_failed')
            result = dict(messages(result['error']), **result)
            return web.json_response(result, status=500)
