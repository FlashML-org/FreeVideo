"""Durable chains, submitting ordinary host prompts by dependency."""
from copy import deepcopy
import hashlib
import json
import logging
import math
from pathlib import Path, PurePosixPath
import random
import re
import _thread
import threading
import time
import uuid

from . import chain_leads, chain_plan, slept
from .chain_errors import BLOCK_FIELDS, OUTPUT_FIELDS, block_failure, join_failure
from .run_still import TOLD
from . import chain_store as store

STUCK_SECONDS = 120.     # one chain's own work failing on every look for so long, and so often, ends it with the reason
STUCK_LOOKS = 10
JOIN_STILL_SECONDS = 600.   # joining that gives no sign (it asks at every frame) for so long is given up; the parts stay
JOIN_LEFT_SECONDS = 20.     # and for so long once it was cancelled or the program ends
REPORT_ID = re.compile(r'[a-f0-9]{32}')
# The run folder a part's engine run named (comfy_bridge's progress), kept so the part can go on from it.
RUN_FOLDER = re.compile(r'FreeVideo/[0-9]{4}-[0-9]{2}-[0-9]{2}/[0-9a-f]{32}/video\.mp4')


class JoinLeft(RuntimeError):
    """Joining that stood still and is no longer waited for."""


def voice_part(blocks, block):
    """What a part does with the chain's voice reference when the first part speaks no line.

    The reference belongs to the first part that speaks. Given to a first part without a line, it made that part
    speak words nobody wrote, and the parts after it took that part's opening sound as the voice. 'waits': the part
    comes before the first spoken line and leaves the reference out. 'speaks': the part has a line and takes the
    reference itself. None: as always, for a chain whose first part speaks, follows footage or names the sound
    (<Audio 1>, other than as a person's voice), for one that speaks nowhere, and for a later part without a line.
    """
    from .generate import dialogue_reason
    texts = [str(row['inputs'].get('text') or '') for row in blocks]
    if (len(blocks) < 2 or blocks[0].get('after') or blocks[0].get('before')
            or dialogue_reason(texts[0]) != 'no_lines'
            or re.search(r'(?i)<\s*audio\s*\d+\s*>', store.VOICE_TAG.sub('', texts[0]))):
        return None
    first = next((i for i, text in enumerate(texts) if dialogue_reason(text) is None), None)
    if first is None:
        return None
    index = next(i for i, row in enumerate(blocks) if row is block or row['id'] == block['id'])
    return 'waits' if index < first else 'speaks' if dialogue_reason(texts[index]) is None else None


def _split_value(record, text):
    """What the prompt model sorts into parts: the whole description and each part's new seconds."""
    first = next(row for row in record['blocks'] if row['index'] == 0)
    return dict(text=text, continued=first['after'] is not None,
                seconds=[row['new_frames'] / chain_plan.FPS for row in record['blocks']])


# The prompt model writes all parts in one answer of at most 3400 tokens (prompt_vlm). At 24 parts each still has about
# 140, a sentence or two; with more the answer ends before the last part, and it was asked twice for nothing.
MODEL_SPLIT_PARTS = 24


def _ordered_texts(record, value, around=None):
    """Part texts when the description could not be split: its sentences in order, with the LoRA trigger
    words every part carries, or None for a description without sentences."""
    from .lora_triggers import apply_chain_triggers
    from .prompt_vlm.rules import order_split
    if not isinstance(value['text'], str):
        return None
    try:
        texts = order_split(value)
        probe = dict(snapshot=deepcopy(record['snapshot']), node=record['node'],
                     blocks=[dict(inputs=dict(text=text)) for text in (around(texts) if around is not None else texts)])
        apply_chain_triggers(probe)
    except Exception:
        return None
    return [row['inputs']['text'] for row in probe['blocks']]

def _counted(asked):
    """The answer of a count that asks for others on the way: each generator yields the count it needs next. A video made
    of hundreds of works, each going on from the one before, is counted without a call inside a call for each."""
    waiting, answer, error = [asked], None, None
    while waiting:
        try:
            asked = waiting[-1].throw(error) if error is not None else waiting[-1].send(answer)
        except StopIteration as done:
            waiting.pop()
            answer, error = done.value, None
        except Exception as raised:  # noqa: BLE001 - given to the count that asked, which may know an answer without it
            waiting.pop()
            answer, error = None, raised
        else:
            waiting.append(asked)
            answer, error = None, None
    if error is not None:
        raise error
    return answer


class ChainBusy(ValueError):
    pass


class RedoRequestChanged(ValueError):
    """A redo came with the name of another one that had other parameters."""


REQUEST_ID = re.compile(r'[A-Za-z0-9-]{1,64}')


def _redo_request(request_id, chain_id, block_id, text):
    """What a redone chain keeps of the page's request: its name and a digest of what was asked. None without a
    usable name. It stays in the record: no reply, report or log carries it."""
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        return None
    asked = json.dumps([chain_id, block_id, text], ensure_ascii=True)
    return dict(id=request_id, asked=hashlib.sha256(asked.encode('ascii')).hexdigest())


def _is_redo_request(value):
    # A record without one, or with anything else in its place, reads as one that has none.
    return (isinstance(value, dict) and set(value) == {'id', 'asked'} and isinstance(value['id'], str)
            and REQUEST_ID.fullmatch(value['id']) is not None and isinstance(value['asked'], str)
            and re.fullmatch(r'[0-9a-f]{64}', value['asked']) is not None)


class ChainTooLong(ValueError):
    """A chain that would continue a video through more parts than a video may have."""
    code = 'chain_too_long'

    def __init__(self, parts, limit):
        super().__init__('One continuous shot can have up to %d parts. Make it shorter.' % limit)
        self.parts, self.limit = parts, limit
        self.message_zh = '一个连续镜头最多 %d 段，请缩短。' % limit


class ChainPartTooShort(ValueError):
    """A continuing part shorter than a continued video may have."""
    code = 'chain_part_too_short'

    def __init__(self, seconds, limit):
        super().__init__('A part followed by another part must be at least %d seconds. Make it longer.' % limit)
        self.seconds, self.limit = seconds, limit
        self.message_zh = '后面还接着其他段时，这一段至少 %d 秒，请加长这一段。' % limit


class PartGone(ValueError):
    """A part that is taken as it is, or (`number` 0) the video this one goes on from, has no file any more. Said before
    anything is made: what is made after it could not be joined, and trying again would end the same way."""
    code = 'part_gone'

    def __init__(self, number):
        from .chain_errors import part_gone
        english, self.message_zh = part_gone(number)
        super().__init__(english)
        self.number = number


def _work_key(path):
    return PurePosixPath(str(path).replace('\\', '/')).as_posix()


def _number(value):
    try:
        return value if type(value) in (int, float) and math.isfinite(value) and value >= 0 else None
    except OverflowError:
        return None


def node_prompt(prompt, node):
    """Copy one node and its upstream inputs, leaving validation to the host."""
    pending, selected = [node], set()
    while pending:
        current = pending.pop()
        if current in selected:
            continue
        selected.add(current)
        row = prompt[current]
        inputs = row.get('inputs') if isinstance(row, dict) else None
        if not isinstance(inputs, dict):
            continue
        for value in inputs.values():
            if (isinstance(value, list) and len(value) == 2 and type(value[0]) in (str, int)
                    and value[0] in prompt and type(value[1]) is int):
                pending.append(value[0])
    return deepcopy({key: row for key, row in prompt.items() if key in selected})


class ChainRunner:
    def __init__(self, store_dir, host, clock=time.monotonic, wall=time.time, estimate=None, poll=0.5, inputs=None,
                 max_parts=None, min_part_frames=None, seeds=None, full_part_frames=None, hold=None):
        self.store_dir, self.host = store_dir, host
        # Whether the queue is paused, for the chains a page made (record 'page'); the job store holds its own
        # back before it makes their chains.
        self.hold = hold
        self.seeds = seeds or random.SystemRandom()
        self.max_parts = max_parts or store.MAX_PARTS
        self.min_part_frames = chain_plan.MIN_PART_FRAMES if min_part_frames is None else min_part_frames
        # Continuing parts below this are short, which is kept with the video for the ones that go on from it. A runner given a lower
        # shortest part (a test host) lowers this with it unless it is given too.
        self.full_part_frames = (full_part_frames if full_part_frames is not None else chain_plan.FULL_PART_FRAMES
                                 if min_part_frames is None else min(min_part_frames, chain_plan.FULL_PART_FRAMES))
        self.clock, self.wall, self.estimate, self.poll = clock, wall, estimate, poll
        self.inputs = inputs or host.inputs
        self.lock = threading.RLock()
        self.step_lock = threading.Lock()
        self.wake = threading.Event()
        self.closed = threading.Event()
        # The listed records stay bounded; which receipt made a saved video is indexed on first use, over every receipt on disk.
        self.work_receipts = None
        # The old ones count as forgotten from here on, all of them; their files are written over a few at a time (forget_more).
        self.old_left = store.old(store_dir, wall())
        self.records = {row['id']: row for row in store.load_all(store_dir) if row['id'] not in self.old_left}
        chain_leads.prune(store_dir, self.records)
        self.forgotten = {**store.load_forgotten(store_dir),
                          **{identity: dict(output=row['output'], segments=row['segments']) for identity, row in self.old_left.items()}}
        self.forget_more()
        self.starts, self.success, self.cancel_sent, self.progress_values = {}, {}, set(), {}
        # Prompts whose block finished and whose seam record is still being checked, and those whose
        # block is made again once, because the engine did not leave the record.
        self.checking, self.redo_lead = set(), set()
        self.progress_messages = {}
        self.recorded = set()   # chains already written to the finished-job record by this process
        self.previews = {}
        # While a chain's parts are joined: the part being written (0 before the first) and how many there are.
        self.joins = {}
        # What failed on the last look, by chain: how long it has (awake), how often, and when it was last written to the log.
        self.failing = {}
        self.unsaved, self.save_again = set(), 0.   # ended chains whose last state is not on the disk yet
        self.estimates, self.queue, self.active = {}, [], None
        self.concurrent = bool(getattr(host, 'concurrent', False))
        if self.concurrent:
            self.active = set()
        self.recover = set()
        self.cut = set()     # stopped by this start alone, nobody having cancelled them: the request sent again goes on with it (_asked)
        for record in sorted(self.records.values(), key=lambda row: row['created']):
            if (record['state'] == 'queued' and record['output_state'] != 'joining' and self._held(record)
                    and all(block['state'] in ('pending', 'done') for block in record['blocks'])):
                # Held back by a pause and nothing of it under way: it keeps waiting.
                self.queue.append(record['id'])
                continue
            if record['state'] in store.ACTIVE:
                if record['state'] != 'cancelling':
                    self.cut.add(record['id'])
                record['state'] = 'interrupted'
                if record['output_state'] == 'joining':
                    record['output_state'] = 'done' if record['output'] else 'pending'
                for block in record['blocks']:
                    if block['state'] in ('queued', 'running'):
                        block['state'] = 'interrupted'
                self._save(record)
            if record['state'] == 'interrupted' and record['join'] and record['output_state'] != 'failed':
                self.recover.add(record['id'])
        self.thread = threading.Thread(target=self._work, name='FreeVideo chain', daemon=True)
        self.thread.start()

    def _held(self, record):
        """Truthy while it may not begin: One of setup_under_way.HELD for an installation that has to end first, True for a paused queue."""
        return self.hold() if record.get('page') and self.hold is not None else False

    def _save(self, record):
        record['updated'] = self.wall()
        try:
            store.save(self.store_dir, record)
        except OSError:
            self.unsaved.add(record['id'])
            raise
        self.unsaved.discard(record['id'])
        self._index_receipt(record, latest=True)
        if record['state'] in ('done', 'failed', 'cancelled', 'interrupted') and record['id'] not in self.recorded:
            from . import job_record
            # Once per chain while this process runs: the finished-job record keeps the time it first ended.
            if record['state'] != 'done' or record['output_state'] not in ('pending', 'joining'):
                self.recorded.add(record['id'])
                job_record.chain(record, self.store_dir)

    def _receipts(self):
        if self.work_receipts is None:
            self.work_receipts = {}
            store.load_all(self.store_dir, visitor=self._index_receipt)  # newest first: an older receipt never replaces one
        return self.work_receipts

    def _index_receipt(self, record, latest=False):
        if self.work_receipts is None or record['id'] in self.forgotten:
            return  # the first lookup reads every receipt, this one included; one that is forgotten is not looked at
        output = record.get('output')
        if output:
            target = self.work_receipts.__setitem__ if latest else self.work_receipts.setdefault
            target(_work_key(output), (record['id'], 'output'))
        for block in record.get('blocks', ()):
            if block.get('output'):
                target = self.work_receipts.__setitem__ if latest else self.work_receipts.setdefault
                target(_work_key(block['output']), (record['id'], 'block'))

    def _current(self, record):
        executing = next((row for row in record['blocks'] if row['state'] in ('queued', 'running')), None)
        if executing is not None:
            return executing
        done = {row['id'] for row in record['blocks'] if row['state'] == 'done'}
        return next((row for row in record['blocks'] if row['state'] == 'pending'
                     and all(not isinstance(row[key], str) or row[key] in done
                             for key in ('after', 'before'))), None)

    def _sources(self, record, block):
        sources = {}
        for key in ('after', 'before'):
            value = block[key]
            if isinstance(value, str):
                source = next(row for row in record['blocks'] if row['id'] == value)
                sources[key] = dict(block=value, output=source['output'])
            elif isinstance(value, dict) and 'chain' in value:
                source = self._referenced_block(value)
                sources[key] = dict(work=source['output'], output=source['output'])
            elif value is not None:
                sources[key] = dict(work=value['work'], output=value['work'])
            else:
                sources[key] = None
        return sources

    def _referenced_block(self, value):
        source = self.records.get(value['chain'])
        if source is None:
            # A recent dependent may outlive the list's bounded startup window.
            try:
                self.load(value['chain'])
            except KeyError:
                raise ValueError('Referenced chain does not exist') from None
            source = self.records[value['chain']]
        block = next((row for row in source['blocks'] if row['id'] == value['block']), None)
        if block is None:
            raise ValueError('Referenced chain block does not exist')
        return block

    def _dependency_state(self, record):
        waiting = False
        for block in record['blocks']:
            for key in ('after', 'before'):
                value = block[key]
                if not isinstance(value, dict) or 'chain' not in value:
                    continue
                try:
                    source = self._referenced_block(value)
                except ValueError:
                    return 'interrupted'
                parent = self.records[value['chain']]
                if parent['state'] in ('cancelling', 'cancelled', 'failed', 'interrupted'):
                    return 'interrupted'
                if parent['state'] == 'done':
                    if source['state'] != 'done' or not source['output']:
                        return 'interrupted'
                else:
                    waiting = True
        return 'queued' if waiting else 'ready'

    def _interrupt_dependants(self):
        # Repeat so a stopped ancestor reaches descendants in any receipt order.
        changed = True
        while changed:
            changed = False
            for waiting in list(self.records.values()):
                def look(waiting=waiting):
                    nonlocal changed
                    if waiting['state'] == 'queued' and self._dependency_state(waiting) == 'interrupted':
                        waiting['state'] = 'interrupted'
                        changed = True
                        self._save(waiting)
                self._look(waiting['id'], 'dependency', look)

    def _elapsed(self, block):
        start = self.starts.get(block['prompt_id'])
        return max(0., self.clock() - start) if start is not None else 0.

    def _view(self, record, detailed=True, client_id=None):
        value = store.detail(record) if detailed else store.summary(record)
        block = self._current(record)
        elapsed = value['elapsed_seconds']
        if block is not None and block['state'] == 'running':
            elapsed += self._elapsed(block)
        remembered = self.progress_values.get(record['id'], {})
        value['progress'] = deepcopy(remembered | self.progress_messages.get(record['id'], {}))
        if record['state'] == 'done' and record['output_state'] in ('done', 'none'):
            # The running fraction stops short of the end until the parts are joined; a finished chain is whole.
            value['progress'].update(fraction=1., remaining_seconds=0.)
        value['last_heartbeat_at'] = record.get('last_heartbeat_at')
        value['elapsed_seconds'] = max(elapsed, remembered.get('elapsed_seconds', 0.))
        value['joining'] = record['output_state'] == 'joining'
        joined = self.joins.get(record['id']) if value['joining'] else None
        if joined is not None:
            value['joining_part'] = dict(joined)
        if client_id is not None:
            # The owner's ID stays in the record: a page only learns whether a chain is its own.
            value['mine'] = record['client_id'] == client_id
        if record['state'] in store.ACTIVE and block is not None:
            value['current'] = block['id']
        waiting = self._waiting(record)
        if waiting is not None:
            value['waiting'] = waiting
        held = self._held(record) if record['state'] == 'queued' and record['id'] not in self.active_ids() else None
        value['waiting_for'] = held if isinstance(held, str) else 'queue_paused' if held else None
        return value

    def _waiting(self, record):
        """What a chain that has not started waits for: how many chains are ahead and, for a single
        one, the time it has left (None while that is unknown)."""
        if record['state'] != 'queued' or record['id'] in self.active_ids() or record['id'] not in self.queue:
            return None
        ahead = self.active_ids()
        for identity in self.queue[:self.queue.index(record['id'])]:
            row = self.records.get(identity)
            if row is not None and row['state'] == 'queued' and identity not in ahead and not self._held(row):
                ahead.append(identity)
        if not ahead:
            return None
        remaining = _number(self.progress_values.get(ahead[0], {}).get('remaining_seconds')) if len(ahead) == 1 and ahead[0] in self.active_ids() else None
        return {'ahead': len(ahead), 'remaining_seconds': None if remaining is None or remaining < 0 else remaining}

    def _depths(self, record, seen=()):
        """Parts each block of `record` continues through, itself included (a block with no source is the
        first part). A source that is an existing video counts the parts that video was made of, as far
        as this runner's records know them; one they do not know counts as one part."""
        return {name: parts for name, (parts, _) in self._lineage(record, seen).items()}

    def _lineage(self, record, seen=()):
        """For each block of `record`: its parts as `_depths` counts them, and whether any continuing part
        among them is short."""
        return _counted(self._count_lineage(record, seen))

    def _count_lineage(self, record, seen):
        rows = {row['id']: row for row in record['blocks']}
        lineage, pending = {}, list(rows)
        while pending:
            rest = []
            for identity in pending:
                row = rows[identity]
                sources = [row[key] for key in ('after', 'before') if row[key] is not None]
                if any(isinstance(value, str) and value not in lineage for value in sources):
                    rest.append(identity)
                    continue
                found = []
                for value in sources:
                    found.append(lineage[value] if isinstance(value, str)
                                 else (yield self._count_source(value, seen + (record['id'],))))
                short = bool(sources) and row['inputs']['frames'] < self.full_part_frames
                lineage[identity] = (1 + sum(parts for parts, _ in found), short or any(flag for _, flag in found))
            if len(rest) == len(pending):
                raise ValueError('Block references cannot contain a cycle or self reference')
            pending = rest
        return lineage

    def _count_source(self, value, seen):
        if 'chain' not in value:
            return (yield self._count_work(value['work'], seen))
        self._referenced_block(value)
        if value['chain'] in seen:
            raise ValueError('Chain references cannot contain a cycle')
        return (yield self._count_lineage(self.records[value['chain']], seen))[value['block']]

    def _work_parts(self, work, seen):
        return self._work_lineage(work, seen)[0]

    def _work_lineage(self, work, seen):
        return _counted(self._count_work(work, seen))

    def _count_work(self, work, seen):
        key = _work_key(work)
        receipt = self._receipts().get(key)
        if receipt and receipt[0] not in seen:
            identity, kind = receipt
            record = self.records.get(identity)
            outside = record is None
            if outside:
                # A receipt older than the listed ones is only read, never listed or protected as a recent chain.
                rows = store.load_all(self.store_dir, identity=identity)
                if not rows:
                    return 1, False
                record = rows[0]
            if kind == 'output' and record.get('output') and _work_key(record['output']) == key:
                if 'output_parts' in record and 'output_short' in record:
                    return record['output_parts'], record['output_short']
                names = [row['id'] for row in store.leading_blocks(record)[:record.get('output_blocks') or None]]
            else:
                names = [row['id'] for row in record['blocks'] if row.get('output') and _work_key(row['output']) == key]
            if names:
                try:
                    lineage = yield self._count_lineage(record, seen)
                except (KeyError, ValueError):
                    if not outside:
                        raise
                    return 1, False  # its own sources are older still and cannot be read: counted as before
                return max(lineage[name][0] for name in names), any(lineage[name][1] for name in names)
        return 1, False

    def work_lineage(self, work):
        """Return (parts, short, known) for an output-relative saved work path."""
        if not isinstance(work, str) or not work or '\x00' in work:
            raise ValueError('A work path is required')
        key = _work_key(work)
        with self.lock:
            if key not in self._receipts():
                return 1, False, False
            parts, short = self._work_lineage(work, ())
            return parts, short, True

    def check_files(self, chain_id, block_id=None):
        """Raises PartGone when a part that stays as it is has no file any more: of a video made again from `block_id`, or
        (None) of one that goes on from where it stopped."""
        with self.lock:
            record = self.records[chain_id]
            blocks = record['blocks']
            start = next((row['index'] for row in blocks if (row['state'] != 'done' if block_id is None else row['id'] == block_id)),
                         len(blocks))
            kept = blocks[:start]
            missing = getattr(self.host, 'work_missing', None)
            if missing is None:
                return
            first = blocks[start] if start < len(blocks) else None
            # Joined, every part is in the video; else only the one the next part goes on from is needed.
            needed = kept if record['join'] else [row for row in kept if first is not None and row['id'] in (first['after'], first['before'])]
            for row in needed:
                if row['output'] and missing(row['output']):
                    raise PartGone(row['index'] + 1)
            if first is not None:
                for source in self._sources(record, first).values():
                    if source is not None and 'work' in source and source['work'] and missing(source['work']):
                        raise PartGone(0)

    def _check_parts(self, record):
        """Refuses, before anything is written or queued, a chain with a continuing part too short or a video
        continued through too many parts."""
        # The last part of a video, one no other block continues, may be shorter than the parts before it.
        followed = {row['after'] for row in record['blocks'] if isinstance(row['after'], str)}
        short = [row['inputs']['frames'] for row in record['blocks']
                 if (row['after'] is not None or row['before'] is not None)
                 and row['inputs']['frames'] < (min(self.min_part_frames, chain_plan.MIN_TAIL_FRAMES)
                                                if row['before'] is None and row['id'] not in followed
                                                else self.min_part_frames)]
        if short:
            raise ChainPartTooShort(min(short) / chain_plan.FPS, chain_plan.MIN_PART_SECONDS)
        parts = max(parts for parts, _ in self._lineage(record).values())
        if parts > self.max_parts:
            raise ChainTooLong(parts, self.max_parts)

    def _asked(self, name, client_id, page, retry):
        """The chain the request `name` already made, as its answer: that was lost with the connection, and the page sent the
        request again. One that FreeVideo's own restart stopped goes on; with `retry`, pressed by the person, any that
        stopped without its video."""
        had = next((row for row in self.records.values() if row.get('request_id') == name), None) if name else None
        if had is not None and had['output_state'] != 'joining' and (
                had['state'] in ('failed', 'cancelled', 'interrupted') if retry else had['state'] == 'interrupted' and had['id'] in self.cut):
            return self.resume(had['id'], client_id, page)
        return self._view(had) if had is not None else None

    def create(self, payload, page=False):
        from .lora_triggers import apply_chain_triggers
        record, name, retry = store.validate(payload), payload.get('request_id'), payload.get('retry') is True
        if not isinstance(name, str) or not REQUEST_ID.fullmatch(name):
            name = None
        with self.lock:
            had = self._asked(name, record['client_id'], page, retry)
            if had is not None:
                return had
        apply_chain_triggers(record)
        begin = getattr(self.host, 'begin', None)
        if begin is not None:
            begin(record)
        with self.lock:
            had = self._asked(name, record['client_id'], page, retry)     # the same request sent twice at once
            if had is not None:
                return had
            # Before anything is written or queued: a refused chain leaves every record and file as it was.
            self._check_parts(record)
            record['created'] = self.wall()
            if name:
                record['request_id'] = name
            if page:
                record['page'] = True  # before it can be picked
            self._save(record)
            self.records[record['id']] = record
            self.queue.append(record['id'])
            self.wake.set()
            return self._view(record)

    def cancel(self, chain_id):
        with self.lock:
            record = self.records[chain_id]
            if record['state'] in store.ACTIVE and record['state'] != 'cancelling':
                record['state'] = 'cancelling'
                self._save(record)
                self._interrupt_dependants()
                self.wake.set()
            return self._view(record)

    def set_text(self, chain_id, block_id, text):
        """The description of a part that has not started; the user's own words, used as written."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError('Text must be a nonempty string')
        with self.lock:
            record = self.records[chain_id]
            block = next((row for row in record['blocks'] if row['id'] == block_id), None)
            if block is None:
                raise KeyError(block_id)
            if (record.get('split') or {}).get('state') in ('pending', 'running'):
                raise ChainBusy('The descriptions of the parts are not written yet')
            if block['state'] != 'pending' or block['prompt_id'] is not None:
                raise ChainBusy('This part has already started')
            previous = block['inputs']['text']
            block['inputs']['text'] = text
            block.pop('run_folder', None)   # new words: a new request, not the same one going on
            try:
                from .lora_triggers import apply_chain_triggers
                apply_chain_triggers(record)
            except Exception:
                block['inputs']['text'] = previous
                raise ValueError('The LoRA trigger words could not be added to this text') from None
            self._save(record)
            return self._view(record)

    def resume(self, chain_id, client_id=None, page=False):
        with self.lock:
            record = self.records[chain_id]
            if record['state'] in store.ACTIVE or record['output_state'] == 'joining':
                raise ChainBusy('This chain is already active')
            if (record['state'] not in ('cancelled', 'failed', 'interrupted')
                    and not (record['state'] == 'done' and record['output_state'] == 'failed')):
                raise ValueError('This chain cannot be resumed')
            if client_id is not None and not isinstance(client_id, str):
                raise ValueError('Client ID must be a string')
            self.check_files(chain_id)
            for block in record['blocks']:
                if block['state'] != 'done':
                    self.starts.pop(block['prompt_id'], None)
                    self.success.pop(block['prompt_id'], None)
                    self.cancel_sent.discard(block['prompt_id'])
                    block.update(state='pending', prompt_id=None, started=None, finished=None,
                                 seconds=None, output=None, report_id=None, error=None,
                                 fraction=0., remaining_seconds=None, continuation=None,
                                 skip_frames=0, skip_audio_samples=0)
                    for key in BLOCK_FIELDS:
                        block.pop(key, None)
            split = record.get('split')
            whole = record['snapshot']['prompt'][record['node']]['inputs'].get('text')
            if (split is not None and split['state'] == 'failed' and split['reason'] in ('busy', 'memory')
                    and all(row['state'] != 'done' for row in record['blocks'])
                    and [row['inputs']['text'] for row in record['blocks']] in (
                        [whole] * len(record['blocks']), _ordered_texts(record, _split_value(record, whole)))):
                # Busy and memory pass; nothing has started and no part was rewritten, so split again.
                for row in record['blocks']:
                    row['inputs']['text'] = whole
                split.update(state='pending', reason=None)
            self.recorded.discard(chain_id)         # it ends once more, and that is the end to be listed
            if page and not str(record.get('client_id') or '').startswith('agent:'):
                record['page'] = True
            if client_id is not None:
                record['client_id'] = client_id
            record['state'] = 'queued'
            if record['join']:
                record['output_error'] = None
                for key in OUTPUT_FIELDS:
                    record.pop(key, None)
                if all(row['state'] == 'done' for row in record['blocks']):
                    self._finish_blocks(record)
                elif record['output'] is None:
                    record.update(output_blocks=0, output_state='pending')
            self.recover.discard(chain_id)
            self.progress_messages.pop(chain_id, None)
            self.previews.pop(chain_id, None)
            self.queue = [identity for identity in self.queue if identity != chain_id]
            self.queue.append(chain_id)
            self._save(record)
            self.wake.set()
            return self._view(record)

    def redo(self, chain_id, block_id, text=None, client_id=None, request_id=None, page=False):
        """A new chain that keeps the parts before `block_id` and makes that part and every later one
        again with new seeds. Later parts continue the part before them, so redoing one part alone would
        break the next seam. The original chain, its parts and its joined video stay as they are.
        `request_id` names one press of the page: the same one again (its reply was lost) returns the chain it
        made, and one that comes with other parameters is refused. The look-up, the new chain and its file are
        under one lock, so two presses with one name at the same moment make one chain."""
        if text is not None and (not isinstance(text, str) or not text.strip()):
            raise ValueError('Text must be a nonempty string')
        if client_id is not None and not isinstance(client_id, str):
            raise ValueError('Client ID must be a string')
        from .lora_triggers import apply_chain_triggers
        with self.lock:
            request = _redo_request(request_id, chain_id, block_id, text)
            if request is not None:
                for row in self.records.values():
                    made = row.get('redo_request')
                    if _is_redo_request(made) and made['id'] == request['id']:
                        if made != request:
                            raise RedoRequestChanged('This request was already used for another redo')
                        return self._view(row)
            source = self.records[chain_id]
            start = next((row for row in source['blocks'] if row['id'] == block_id), None)
            if start is None:
                raise KeyError(block_id)
            if source['state'] in store.ACTIVE or source['output_state'] == 'joining':
                raise ChainBusy('This chain is already active')
            kept = [row for row in source['blocks'] if row['index'] < start['index']]
            if any(row['state'] != 'done' or not row['output'] for row in kept):
                raise ValueError('The parts before this one are not finished')
            names = {row['id'] for row in kept}
            if any(isinstance(row[key], str) and row[key] not in names for row in kept for key in ('after', 'before')):
                raise ValueError('A kept part depends on a part that is made again')
            self.check_files(chain_id, block_id)
            record = deepcopy(source)
            identity = source['id']
            while identity in self.records or (Path(self.store_dir) / (identity + '.json')).exists():
                identity = 'c-' + uuid.uuid4().hex[:12]
            for key in ('last_report_id', 'last_heartbeat_at', 'output_seams', 'output_unrepaired', 'join_final_state',
                        'redo_request', 'request_id', *OUTPUT_FIELDS):
                record.pop(key, None)
            now = self.wall()
            if request is not None:
                record['redo_request'] = request
            if page:
                record['page'] = True
            record.update(id=identity, created=now, state='queued', redo_of=dict(chain=chain_id, block=block_id),
                          output=None, output_state='pending' if record['join'] else 'none',
                          output_error=None, output_blocks=0)
            if client_id is not None:
                record['client_id'] = client_id
            if record.get('split') is not None and record['split']['state'] == 'running':
                record['split']['state'] = 'pending'
            for block in record['blocks'][start['index']:]:
                seed = block['inputs']['seed']
                while seed == block['inputs']['seed']:
                    seed = self.seeds.randrange(2 ** 31)
                block['inputs']['seed'] = seed
                block.update(state='pending', prompt_id=None, attempts=0, started=None, finished=None,
                             seconds=None, output=None, report_id=None, error=None,
                             fraction=0., remaining_seconds=None, continuation=None,
                             skip_frames=0, skip_audio_samples=0)
                for key in BLOCK_FIELDS:
                    block.pop(key, None)
                block.pop('run_folder', None)   # made again with a new seed: never from the earlier run's folder
            if text is not None:
                # Only the new words take the LoRA triggers; the other parts keep their texts as written.
                probe = dict(node=record['node'], snapshot=deepcopy(record['snapshot']),
                             blocks=[dict(inputs=dict(text=text))])
                try:
                    apply_chain_triggers(probe)
                except Exception:
                    raise ValueError('The LoRA trigger words could not be added to this text') from None
                record['blocks'][start['index']]['inputs']['text'] = probe['blocks'][0]['inputs']['text']
            self._check_parts(record)
            # The kept seams are repaired with the sound the original chain kept for them. Copies left by
            # a failed save have no record, so the next start prunes them.
            try:
                for row in kept[1:]:
                    chain_leads.copy(self.store_dir, chain_id, identity, row['index'])
                self._save(record)
            except OSError:
                raise ValueError('The kept parts could not be copied') from None
            self.records[identity] = record
            self.queue.append(identity)
            self.wake.set()
            return self._view(record)

    def working(self):
        """Whether a video in parts is being made or is about to be: its parts, what comes before the first one and
        between them, and the join, none of which need show in the host's queue. Every record counts, an Agent's and
        those the list leaves out included; one that waits for a paused queue, or for another that does, does not."""
        with self.lock:
            return any(row['output_state'] == 'joining' or row['state'] in ('running', 'cancelling')
                       or row['state'] == 'queued' and not self._held(row) and self._dependency_state(row) == 'ready'
                       for row in self.records.values())

    def list(self, client_id=None):
        with self.lock:
            records = [row for row in self.records.values()
                       if not (row.get('client_id') or '').startswith('agent:')
                       or client_id is not None and row.get('client_id') == client_id]
            records = sorted(records, key=lambda row: row['created'], reverse=True)[:50]
            return [self._view(row, detailed=False, client_id=client_id) for row in records]

    def get(self, chain_id, client_id=None):
        """A chain by its id, or by the name of the request that asked for it."""
        with self.lock:
            record = self.records.get(chain_id) or next(
                (row for row in self.records.values() if row.get('request_id') == chain_id), None)
            if record is None:
                raise KeyError(chain_id)
            return self._view(record, client_id=client_id)

    def load(self, chain_id):
        """Restore one referenced receipt through the store's normal validation."""
        with self.lock:
            if chain_id not in self.records:
                rows = store.load_all(self.store_dir, identity=chain_id) if chain_id not in self.forgotten else ()
                if not rows:
                    raise KeyError(chain_id)
                record = rows[0]
                # As at startup, an old active receipt cannot replay submitted work.
                if record['state'] in store.ACTIVE:
                    record['state'] = 'interrupted'
                    if record['output_state'] == 'joining':
                        record['output_state'] = 'done' if record['output'] else 'pending'
                    for block in record['blocks']:
                        if block['state'] in ('queued', 'running'):
                            block['state'] = 'interrupted'
                    self._save(record)
                self.records[chain_id] = record
                if record['state'] == 'interrupted' and record['join'] and record['output_state'] != 'failed':
                    self.recover.add(chain_id)
            return self._view(self.records[chain_id])

    def segments_of(self, outputs):
        """The hidden part videos that the given joined videos were made from."""
        outputs = set(outputs)
        with self.lock:
            found = set()
            for record in self.records.values():
                if record['join'] and record['output'] in outputs and record['output_state'] == 'done':
                    found.update(row['output'] for row in record['blocks'][:record['output_blocks']]
                                 if row['output'] is not None and row['output'] != record['output'])
            for row in self.forgotten.values():
                if row['output'] in outputs:
                    found.update(name for name in row['segments'] if name != row['output'])
            return found

    @staticmethod
    def _being_made(record):
        return record['state'] in store.ACTIVE or record['output_state'] == 'joining'

    def parts_kept(self, leaving, exists):
        """The part videos that stay when the joined videos `leaving` go: those of a joined video that is still there, is
        being made, or stopped before it had a video and can be tried again (one the person cancelled is not waited for).
        A chain redone from one part has the parts before it from the chain it was redone from."""
        leaving = set(leaving)
        def stays(output):
            return output is not None and output not in leaving and exists(output)
        def unfinished(record):
            return record['join'] and record['output'] is None and record['state'] != 'cancelled'
        with self.lock:
            kept = {row['output'] for record in self.records.values()
                    if self._being_made(record) or unfinished(record) or stays(record['output'])
                    for row in record['blocks'] if row['output'] is not None}
            return kept.union(*(row['segments'] for row in self.forgotten.values() if stays(row['output'])))

    def needs(self, output):
        """Whether a chain that runs, waits or is being joined still needs this video: as a part of its own, as what a part
        not made yet goes on from, or as the earlier video the join takes the place of."""
        key = _work_key(output)
        def same(value):
            return isinstance(value, str) and _work_key(value) == key
        with self.lock:
            for record in list(self.records.values()):
                if not self._being_made(record):
                    continue
                if (record['join'] and any(same(row['output']) for row in record['blocks'])
                        or record['output_state'] == 'joining' and same(record['output'])):
                    return True
                for block in record['blocks']:
                    if block['state'] == 'done':
                        continue
                    try:
                        sources = self._sources(record, block)
                    except ValueError:      # it goes on from a chain that is gone
                        continue
                    if any(source is not None and same(source['output']) for source in sources.values()):
                        return True
        return False

    def first_part_of(self, output):
        """The video the given joined video begins with, or None for any other video."""
        with self.lock:
            for record in self.records.values():
                if record['join'] and record['output'] == output and record['output_state'] == 'done':
                    first = record['blocks'][0]['output']
                    if first and first != output:
                        return first
            for row in self.forgotten.values():
                if row['output'] == output and row['segments'] and row['segments'][0] != output:
                    return row['segments'][0]
        return None

    def parts_of(self, output):
        """The videos the given joined video was put together from, in order."""
        with self.lock:
            for record in self.records.values():
                if record['join'] and record['output'] == output and record['output_state'] == 'done':
                    return [row['output'] for row in record['blocks'][:record['output_blocks']] if row['output'] not in (None, output)]
            for row in self.forgotten.values():
                if row['output'] == output:
                    return [name for name in row['segments'] if name != output]
        return []

    def description_of(self, output):
        """The one description the given joined video was divided from, as it was sent: '' once its chain is forgotten,
        None when its parts were described one by one."""
        with self.lock:
            for record in self.records.values():
                if record['join'] and record['output'] == output and record['output_state'] == 'done':
                    if (record.get('split') or {}).get('state') not in ('done', 'failed'):
                        return None
                    text = record['snapshot']['prompt'][record['node']]['inputs'].get('text')
                    return text if isinstance(text, str) else ''
            if any(row['output'] == output for row in self.forgotten.values()):
                return ''
        return None

    def discard_for(self, runs):
        """After works are gone for good: the records and seam sound of the chains that made them."""
        runs = {run for run in runs if isinstance(run, str) and run}
        if not runs:
            return []
        with self.lock:
            gone = [identity for identity, record in self.records.items()
                    if record['state'] not in store.ACTIVE and isinstance(record['output'], str)
                    and any(('/' + run + '/') in record['output'] for run in runs)]
            gone += [identity for identity, row in self.forgotten.items()
                     if isinstance(row['output'], str) and any(('/' + run + '/') in row['output'] for run in runs)]
            for identity in gone:
                self.records.pop(identity, None)
                self.forgotten.pop(identity, None)
                store.discard(self.store_dir, identity)
        return gone

    def hidden(self, exists=None):
        with self.lock:
            kept = {name for row in self.forgotten.values() if row['output'] is not None for name in row['segments']
                    if name != row['output'] and (exists is None or exists(row['output'])) and (exists is None or exists(name))}
            def joined(record):
                return (record['join'] and record['output_state'] == 'done'
                        and (record['output_blocks'] > 1 or record.get('original_audio') is not None)
                        and record['output'] not in {block['output'] for block in record['blocks']})
            # A part that is also the finished video of another record (a preview or first pass shown on its own) stays visible.
            alone = {record['output'] for record in self.records.values()
                    if record['output'] is not None and record['output_state'] == 'done' and not joined(record)}
            return kept | {row['output'] for record in self.records.values()
                    if joined(record) and (exists is None or exists(record['output']))
                    for row in record['blocks'][:record['output_blocks']]
                    if row['output'] is not None and row['output'] not in alone}

    def active_ids(self):
        """Stable chain order for both the legacy turn and the concurrent host."""
        if self.concurrent:
            return [identity for identity in self.records if identity in self.active]
        return [self.active] if self.active is not None else []

    def _release_active(self, identity):
        if self.concurrent:
            self.active.discard(identity)
        elif self.active == identity:
            self.active = None

    def _find(self, prompt_id, node):
        for identity in self.active_ids():
            record = self.records.get(identity)
            if record is not None and record['node'] == str(node) and record['state'] in store.ACTIVE:
                block = next((row for row in record['blocks'] if row['prompt_id'] == prompt_id
                              and row['state'] in ('queued', 'running')), None)
                if block is not None:
                    return record, block
        return None, None

    def part_of(self, prompt_id):
        """True when a chain block submitted this host request, in any state: the chain is the job, not the part."""
        with self.lock:
            return any(row.get('prompt_id') == prompt_id for record in self.records.values() for row in record['blocks'])

    def owns(self, prompt_id):
        """True while a chain block submitted this host request; its order is the chain's."""
        with self.lock:
            return any(row['prompt_id'] == prompt_id and row['state'] in ('queued', 'running')
                       for record in self.records.values() for row in record['blocks'])

    def _start(self, block):
        if block['started'] is None:
            block['started'] = self.wall()
            self.starts[block['prompt_id']] = self.clock()
        block['state'] = 'running'

    def context(self, prompt_id, node):
        with self.lock:
            record, block = self._find(prompt_id, node)
            if block is None:
                return None
            record['last_heartbeat_at'] = self.wall()
            if block['state'] != 'running':
                self._start(block)
                try:
                    self._save(record)
                except OSError:         # the part runs all the same; its next change writes it
                    logging.warning('[FreeVideo] The start of a part could not be recorded', exc_info=True)
            value = dict(id=record['id'], block=block['id'], part=block['part'], index=block['index'],
                         count=len(record['blocks']), after=deepcopy(block['after']), before=deepcopy(block['before']),
                         context=block['context'], sources=self._sources(record, block))
            if block.get('run_folder'):
                # An earlier attempt of this part stopped in this folder (a restart, a crash): the engine goes on from
                # what it left there when the request is the same, and starts again otherwise.
                value['resume_run'] = block['run_folder']
            return value

    def finished(self, prompt_id, node, output, report_id, continuation=None):
        with self.lock:
            record, block = self._find(prompt_id, node)
            if block is None:
                return
            record['last_heartbeat_at'] = self.wall()
            try:
                valid = continuation is None or type(continuation) is dict and store.json_value(continuation)
            except (ValueError, TypeError, RecursionError, OverflowError):
                valid = False
            if not valid:
                logging.warning('[FreeVideo] Discarding non-JSON chain continuation')
                continuation = None
            saved = deepcopy(continuation)
            # The engine trims the repeated opening itself. A skip applies only
            # when its receipt names one.
            skips = {}
            for key in ('skip_frames', 'skip_audio_samples'):
                value = (saved or {}).get(key)
                skips[key] = value if type(value) is int and value >= 0 else 0
            skips.update(store.redrawn_from(record))
            block.update(output=output, report_id=report_id)
            block.update(continuation=saved, **skips)
            block.pop('run_folder', None)   # made: making it again (redo) starts afresh
            if report_id is not None:
                record['last_report_id'] = report_id
            previous = self._sources(record, block)['after']
            # A kept original soundtrack replaces every seam's sound, so there is no lead to save.
            keep = (record['id'], block['index'], output, previous['output'] if previous is not None else None,
                    bool(saved) and record.get('original_audio') is None)
            # The scheduler must not complete this block before the check below says whether it stays.
            self.checking.add(prompt_id)
        try:
            reason = self._lead_failure(*keep)
        except BaseException:
            with self.lock:
                self.checking.discard(prompt_id)
            raise
        with self.lock:
            self.checking.discard(prompt_id)
            # A block that continues and whose engine left no readable record is made again, once.
            if (reason in ('no_record', 'unreadable_record') and keep[4] and isinstance(keep[3], str)
                    and block['attempts'] < 2):
                self.redo_lead.add(prompt_id)
            self.success[prompt_id] = (self.clock(), self.wall())
            self._save(record)
            self.wake.set()

    def _keep_lead(self, identity, index, output, previous, continues):
        """Copy the block's seam sound out of the shared store before newer records push it out."""
        return self._lead_failure(identity, index, output, previous, continues) is None

    def _lead_failure(self, identity, index, output, previous, continues):
        """None once the seam sound is kept, else the short reason it was not (never a path or a text)."""
        reader = getattr(self.host, 'lead', None)
        if not continues or not isinstance(output, str) or not isinstance(previous, str):
            return 'not_adjacent'
        if reader is None or not getattr(self.host, 'repairs_seams', True):
            return 'no_reader'
        try:
            check = getattr(self.host, 'lead_check', None)
            lead, reason = check(output, previous) if check is not None else (reader(output, previous), 'not_read')
            if lead is not None:
                chain_leads.save(self.store_dir, identity, index, lead, previous, output)
                return None
        except Exception as error:
            reason = 'save_failed:' + type(error).__name__
        logging.warning('[FreeVideo] A chain block\'s seam sound could not be kept: %s', identity)
        return reason

    @staticmethod
    def _continues(row):
        """A block generated from the one before it: its seam must be repaired, whatever its receipt promised."""
        return isinstance(row['after'], str) and bool(row['continuation'])

    def _seams_kept(self, snapshot, reasons=None):
        """(indexes of the seams that must be repaired, how many of them have their sound), keeping
        late any a shared record still has. A seam is the pair of neighbours in the joined video, so a
        block that continues from a block other than its neighbour cannot be repaired and counts as lost."""
        identity, blocks = snapshot['id'], store.leading_blocks(snapshot)
        wanted, kept = set(), 0
        if snapshot.get('original_audio') is not None:
            # The original selection replaces every block's sound, so no seam sound needs repair.
            return wanted, kept
        for position, row in enumerate(blocks[1:] if getattr(self.host, 'repairs_seams', True) else (), 1):
            if not self._continues(row):
                continue
            wanted.add(row['index'])
            neighbour = blocks[position - 1]
            if row['after'] != neighbour['id']:
                if reasons is not None:
                    reasons.append((row['index'], 'not_adjacent'))
                continue
            if chain_leads.load(self.store_dir, identity, row['index'], neighbour['output'], row['output']) is not None:
                kept += 1
            else:
                reason = self._lead_failure(identity, row['index'], row['output'], neighbour['output'], True)
                told = row['continuation'].get('record_not_kept') if isinstance(row['continuation'], dict) else None
                if reason == 'no_record' and isinstance(told, str):
                    # The engine already said when the block finished that it could not keep this record.
                    reason = 'not_saved:' + told[:64]
                if reason is None:
                    kept += 1
                elif reasons is not None:
                    reasons.append((row['index'], reason))
        return wanted, kept

    @staticmethod
    def _unrepaired(reasons, notes, wanted):
        """[{index, reason}] sorted by index: the seams joined without sound smoothing, by block index. `reasons`
        are (index, code) rows from the check before the join, `notes` the seam notes the join itself made.
        A seam nobody asked to repair (not in `wanted`) is not listed: it has no sound to smooth."""
        found = {}
        for index, reason in reasons:
            found.setdefault(index, str(reason)[:64])
        for note in notes:
            if (not isinstance(note, dict) or note.get('step') == 'not_joined' or type(note.get('seam')) is not int
                    or note['seam'] not in wanted):
                continue
            reason = str(note.get('step'))
            if note.get('exception'):
                reason += ':' + str(note['exception'])
            found.setdefault(note['seam'], reason[:64])
        return [dict(index=index, reason=found[index]) for index in sorted(found)]

    @staticmethod
    def _kept_reasons(reasons):
        """' (seam 2: no_record; seam 3: no_reader; and 1 more)' for the seams whose sound was not kept, at most three named."""
        if not reasons:
            return ''
        named = ['seam %d: %s' % row for row in reasons[:3]]
        if len(reasons) > 3:
            named.append('and %d more' % (len(reasons) - 3))
        return ' (' + '; '.join(named) + ')'

    def _finish_blocks(self, record, final_state='done'):
        if not record['join']:
            return final_state
        blocks = store.leading_blocks(record)
        for key in OUTPUT_FIELDS:  # each path below clears output_error or keeps a done output, which has none
            record.pop(key, None)
        if not blocks:
            record.update(output=None, output_blocks=0, output_state='pending', output_error=None)
            return final_state
        if len(blocks) == 1 and record.get('original_audio') is None:
            output = blocks[0]['output']
            parts, short = self._lineage(record)[blocks[0]['id']]
            record.update(output=output, output_blocks=1 if output else 0, output_state='done', output_error=None,
                          output_parts=parts, output_short=short)
            return final_state
        if record['output_state'] == 'done' and record['output_blocks'] == len(blocks):
            return final_state
        record.update(output_state='joining', output_error=None, join_final_state=final_state)
        return 'cancelling' if final_state == 'cancelled' else 'running'

    def _complete(self, record, block, status):
        state = status['state']
        prompt_id = block['prompt_id']
        if prompt_id in self.checking:
            return  # finished() is still checking the seam record; the next pass completes the block
        if prompt_id in self.success and prompt_id in self.redo_lead and record['state'] != 'cancelling':
            self.redo_lead.discard(prompt_id)
            block.update(state='pending', prompt_id=None, started=None, finished=None, seconds=None, output=None,
                         report_id=None, error=None, fraction=0., remaining_seconds=None, continuation=None,
                         skip_frames=0, skip_audio_samples=0)
            for key in BLOCK_FIELDS:
                block.pop(key, None)
            record['state'] = 'running'
            self.starts.pop(prompt_id, None)
            self.success.pop(prompt_id, None)
            self.cancel_sent.discard(prompt_id)
            self._save(record)
            logging.warning('[FreeVideo] A chain block left no seam record; making that block again once')
            return
        self.redo_lead.discard(prompt_id)
        ended, finished = self.success.get(prompt_id, (self.clock(), self.wall()))
        block['finished'] = finished
        start = self.starts.get(prompt_id)
        block['seconds'] = max(0., ended - start) if start is not None else 0.
        if prompt_id in self.success or state == 'success':
            block['state'] = 'done'
            block.update(fraction=1., remaining_seconds=0.)
            if block['output'] is None:
                block['output'] = deepcopy(status.get('output'))
            next_state = 'running' if self._current(record) is not None else (
                'cancelled' if record['state'] == 'cancelling' else self._finish_blocks(record))
        elif state in ('missing', 'interrupted'):
            block['state'], next_state = 'cancelled', 'cancelled'
        else:
            block['state'], next_state = 'failed', 'failed'
            block['error'] = status.get('error') or 'Prompt execution failed'
            # The original text stays in `error` for the technical details and the report; these say it plainly.
            block.update(block_failure(dict(status, error=block['error'])))
        next_state = 'cancelled' if record['state'] == 'cancelling' else next_state
        record['state'] = self._finish_blocks(record, next_state) if next_state in ('cancelled', 'failed') else next_state
        if record['state'] not in store.ACTIVE:
            self._release_active(record['id'])
        self.starts.pop(prompt_id, None)
        self.success.pop(prompt_id, None)
        self.cancel_sent.discard(prompt_id)
        self._save(record)
        if record['state'] in ('cancelled', 'failed', 'interrupted'):
            self._interrupt_dependants()

    def step(self):
        """Run one scheduler pass; tests can drive the same loop without sleeping."""
        with self.step_lock:
            with self.lock:
                self._save_ended()
                recovering = []
                def recover(identity):
                    record = self.records[identity]
                    self._finish_blocks(record, 'interrupted')
                    self._save(record)
                    self.recover.discard(identity)
                    if record['output_state'] == 'joining':
                        recovering.append((identity, deepcopy(record)))
                for identity in list(self.recover):
                    if not self._look(identity, 'recover', lambda: recover(identity)):
                        self.recover.discard(identity)
                # Cancelling a waiting chain never interrupts the active chain.
                for record in self.records.values():
                    if record['state'] == 'cancelling' and record['output_state'] != 'joining' and not any(
                            row['state'] in ('queued', 'running') for row in record['blocks']):
                        def end(record=record):
                            record['state'] = self._finish_blocks(record, 'cancelled')
                            self._save(record)
                        self._look(record['id'], 'cancel', end)
                for active_id in self.active_ids():
                    if self.records[active_id]['state'] not in store.ACTIVE:
                        self._release_active(active_id)
                self._interrupt_dependants()
                for queued_id in list(self.queue):
                    self._look(queued_id, 'begin', lambda: self._begin(queued_id))
                identities = self.active_ids()
            for recovering_id, snapshot in recovering:
                if not self.closed.is_set():
                    self._look(recovering_id, 'join', lambda: self._join(recovering_id, snapshot))
            for identity in identities:
                if not self.closed.is_set():
                    self._look(identity, 'step', lambda: self._step_chain(identity))

    def _begin(self, identity):
        waiting = self.records[identity]
        if waiting['state'] not in store.ACTIVE:
            self.queue.remove(identity)
        elif (self.concurrent or self.active is None) and (waiting['state'] == 'queued'
                and self._dependency_state(waiting) == 'ready' and not self._held(waiting)
                or waiting['state'] == 'cancelling' and waiting['output_state'] == 'joining'):
            self.queue.remove(identity)
            if self.concurrent:
                self.active.add(identity)
            else:
                self.active = identity

    def _look(self, identity, work, act):
        """One chain's own work on this look. What fails is kept to that chain, so that the others go on, and is tried again
        on the next look; failing on every look for minutes (a full disk, a receipt nobody can write), it ends the chain
        with the reason instead of leaving it at its last percent for good. False when it was given up."""
        key = (identity, work)
        try:
            act()
        except Exception as error:
            row = self.failing.setdefault(key, dict(awake=slept.Awake(), looks=0, said=None))
            seconds, row['looks'] = row['awake'](), row['looks'] + 1
            if row['said'] is None or seconds - row['said'] >= 60:
                row['said'] = seconds
                logging.warning('[FreeVideo] Chain %s: %s failed %d times in %.0f s', identity, work, row['looks'], seconds,
                                exc_info=row['looks'] == 1)
            if seconds < STUCK_SECONDS or row['looks'] < STUCK_LOOKS:
                return True
            self._give_up(identity, error)   # not forgotten: what comes after it (joining what there is) fails at once
            return False
        self.failing.pop(key, None)
        return True

    def _give_up(self, identity, error):
        with self.lock:
            record = self.records.get(identity)
            # One read back at the start has ended already, but what there is of it may be about to be joined.
            if record is None or record['state'] not in store.ACTIVE and record['output_state'] != 'joining':
                return
            # The text of another error may quote the description.
            text = str(error)[:300] if isinstance(error, OSError) else type(error).__name__
            # Read here, not by the ways that may be what fails: the part being made, else the first not made yet.
            block = next((row for state in (('queued', 'running'), ('pending',)) for row in record['blocks'] if row['state'] in state), None)
            ended = 'cancelled' if record['state'] == 'cancelling' else 'failed'
            prompt_id = block['prompt_id'] if block is not None and block['state'] in ('queued', 'running') else None
            if record['output_state'] == 'joining':
                record.update(state='cancelled' if ended == 'cancelled' else record.get('join_final_state', 'done'),
                              output_state='failed', output_error=text, **join_failure(error))
            else:
                if block is not None:
                    # A part that never got as far as the engine has a number and a try too, or its receipt is not read back.
                    block.update(state=ended, prompt_id=block['prompt_id'] or str(uuid.uuid4()),
                                 attempts=max(1, block['attempts']), finished=self.wall(), **({} if ended == 'cancelled' else
                                 dict(error=text, **block_failure(error))))
                record['state'] = self._finish_blocks(record, ended)
            if record['state'] not in store.ACTIVE:
                self._release_active(identity)
            node = record['node']
        logging.warning('[FreeVideo] Chain %s was ended: its work failed on every look', identity)
        if prompt_id is not None:
            try:
                self.host.cancel(prompt_id, node)
            except Exception:
                logging.warning('[FreeVideo] Chain cancellation could not reach the host')
        with self.lock:
            try:
                self._save(record)
            except Exception:
                logging.warning('[FreeVideo] Chain %s is ended but not saved yet', identity)

    def _save_ended(self):
        """An ended chain whose state could not be written is written once it can be."""
        if not self.unsaved or time.monotonic() < self.save_again:
            return
        self.save_again = time.monotonic() + 10
        for identity in list(self.unsaved):
            record = self.records.get(identity)
            if record is None:
                self.unsaved.discard(identity)
            elif record['state'] not in store.ACTIVE:
                try:
                    self._save(record)
                except Exception:
                    pass

    def _step_chain(self, identity):
        with self.lock:
            record = self.records[identity]
            if record['state'] not in store.ACTIVE:
                return
            block = self._current(record)
            if record['output_state'] == 'joining':
                if record['state'] == 'cancelling':
                    record['join_final_state'] = 'cancelled'
                self._save(record)
                snapshot = deepcopy(record)
                action = 'join'
            elif block is None or record['state'] == 'cancelling' and block['prompt_id'] is None:
                record['state'] = self._finish_blocks(record, 'cancelled' if record['state'] == 'cancelling' else 'done')
                self._save(record)
                return
            else:
                prompt_id, node = block['prompt_id'], record['node']
                action = 'status'
            split = record.get('split')
            if action == 'join':
                pass
            elif (prompt_id is None and split is not None and split['state'] == 'pending'
                  and record['state'] != 'cancelling' and block['index'] == 0):
                # Before the first part: one description per part, so later parts carry on instead of replaying.
                was = record['state']
                split['state'] = 'running'
                record['state'] = 'running'
                try:
                    self._save(record)
                except OSError:
                    split['state'], record['state'] = 'pending', was       # not begun: the next look begins it
                    raise
                value = _split_value(record, block['inputs']['text'])
                action = 'split'
            elif prompt_id is None:
                self.progress_messages.pop(identity, None)
                self.previews.pop(identity, None)
                self.progress_values.get(identity, {}).pop('remaining_seconds', None)
                prompt_id, was, before = str(uuid.uuid4()), record['state'], {key: block[key] for key in ('prompt_id', 'state', 'attempts')}
                block.update(prompt_id=prompt_id, state='queued', attempts=block['attempts'] + 1)
                record['state'] = 'running'
                # Receipt first: a crash after submission cannot replay this prompt.
                try:
                    self._save(record)
                except OSError:
                    # Not submitted: kept, the number would name a prompt that never ran, which reads as cancelled.
                    block.update(before)
                    record['state'] = was
                    raise
                prompt = deepcopy(record['snapshot']['prompt'])
                block_inputs = dict(block['inputs'])
                block_inputs.update(index=block['index'], count=len(record['blocks']),
                                    original_audio=block.get('original_audio') is not None)
                voice = None if record.get('original_audio') is not None else voice_part(record['blocks'], block)
                sources = self._sources(record, block)
                extra = deepcopy(record['snapshot']['extra_data'])
                if record['client_id'] is not None:
                    extra['client_id'] = record['client_id']
                extra['freevideo_chain'] = dict(id=identity, block=block['id'], part=block['part'], index=block['index'],
                    count=len(record['blocks']), after=deepcopy(block['after']), before=deepcopy(block['before']))
                if self.concurrent:
                    extra['freevideo_chain']['node'] = node
                action = 'submit'
            elif record['state'] == 'cancelling' and prompt_id not in self.cancel_sent:
                action = 'cancel'
                self.cancel_sent.add(prompt_id)
            else:
                action = 'status'
        # Host IO must not hold the lock used by routes or node callbacks.
        if action == 'join':
            self._join(identity, snapshot)
            return
        if action == 'split':
            self._split(record, value)
            if record['split']['state'] != 'pending':
                self._step_chain(identity)  # The first part starts in the same pass.
            return
        if action == 'submit':
            try:
                for key, source in sources.items():
                    if source is not None:
                        if source['output'] is None and not getattr(self.host, 'fake', False):
                            raise ValueError('Referenced block has no output: %s' % source['block'])
                        if 'work' in source and not self.host.work_exists(source['work']):
                            raise ValueError('Referenced work video does not exist: %s' % source['work'])
                    block_inputs[key] = (source['output'] or '') if source is not None else ''
                for name in getattr(self.host, 'continuation_inputs', ()):
                    prompt[node]['inputs'].pop(name, None)
                prompt[node]['inputs'].update(self.inputs(block_inputs))
                from .continuation import references_supported
                parted = hasattr(self.host, 'part_media') and references_supported()
                if parted:
                    final = block['index'] == len(record['blocks']) - 1
                    before = sum(row['new_frames'] for row in record['blocks'] if row['index'] < block['index'])
                    self.host.part_media(prompt, node, before / chain_plan.FPS, block['new_frames'] / chain_plan.FPS,
                                         final=final, hidden=(record.get('plan') or {}).get('hide_frames', 0) if final else 0)
                # A part that continues footage takes no first frame of its own: it starts from the footage.
                # The host's media inputs name what only a part that starts fresh keeps, but for a last frame (part_media).
                if any(source is not None for source in sources.values()):
                    for name in getattr(self.host, 'media_inputs', ()):
                        if not (parted and name == 'last'):
                            prompt[node]['inputs'].pop(name, None)
                    if hasattr(self.host, 'continued'):
                        # The description a split part's words come from, as it was written.
                        whole = (record['snapshot']['prompt'][node]['inputs'].get('text')
                                 if split is not None and split['state'] in ('done', 'failed') else None)
                        self.host.continued(prompt, node, **({'voice': True} if voice == 'speaks' else {}),
                                            # The film it goes on from was made without the sounds given here.
                                            **({'foreign': True} if record['blocks'][0].get('after') is not None
                                               and references_supported() else {}),
                                            **({'whole': whole} if isinstance(whole, str) else {}))
                if voice == 'waits' and hasattr(self.host, 'voice_waits'):
                    self.host.voice_waits(prompt, node)
                if record.get('original_audio') is not None:
                    from .original_audio_chain import block_prompt
                    block_prompt(prompt, node, record['original_audio'], block['original_audio'])
                self.host.submit(prompt_id, node_prompt(prompt, node), extra)
            except Exception as error:
                # A response may be lost after the host has accepted the prompt.
                try:
                    status = self.host.status(prompt_id)
                except Exception:
                    status = dict(state='missing')
                with self.lock:
                    if prompt_id in self.success or status['state'] == 'success':
                        self._complete(record, block, status)
                    elif status['state'] == 'running':
                        record['last_heartbeat_at'] = self.wall()
                        self._start(block)
                        self._save(record)
                    elif status['state'] != 'pending':
                        self._complete(record, block, dict(state='error', error=str(error), **block_failure(error)))
            return
        if action == 'cancel':
            try:
                self.host.cancel(prompt_id, node)
            except Exception:
                logging.warning('[FreeVideo] Chain cancellation could not reach the host')
        with self.lock:
            succeeded = prompt_id in self.success
        if succeeded:
            status = dict(state='success')
        else:
            try:
                status = self.host.status(prompt_id)
            except Exception:
                logging.warning('[FreeVideo] Chain status could not reach the host')
                return
        with self.lock:
            state = status['state']
            if prompt_id in self.success or state in ('success', 'error', 'interrupted', 'missing'):
                if state != 'missing' or prompt_id in self.success:
                    record['last_heartbeat_at'] = self.wall()
                self._complete(record, block, status)
            elif state in ('pending', 'running'):
                desired = 'queued' if state == 'pending' else 'running'
                if block['state'] != desired:
                    if desired == 'running':
                        record['last_heartbeat_at'] = self.wall()
                        self._start(block)
                    else:
                        block['state'] = desired
                    self._save(record)

    def _split(self, record, value):
        def cancelled():
            return record['state'] == 'cancelling' or self.closed.is_set()
        split = getattr(self.host, 'split_texts', None)
        parts, reason, written, around = None, 'unavailable', value, None
        if isinstance(value['text'], str):
            # Times written in the description say which part each moment belongs to: nothing is left to the prompt model.
            from .prompt_vlm.rules import by_sections, timed_split
            try:
                value, around = by_sections(value)      # of the six sections only the description is sorted
            except Exception:
                logging.exception('[FreeVideo] Reading the sections of the description failed')
            try:
                parts = timed_split(value)
            except Exception:
                logging.exception('[FreeVideo] Splitting the description by its times failed')
        if parts is None and len(record['blocks']) > MODEL_SPLIT_PARTS:
            reason = 'unusable'     # more parts than one answer holds: the sentences go to them in order
        elif parts is None and split is not None:
            try:
                parts, reason = split(value, cancelled)
            except Exception:
                logging.exception('[FreeVideo] Splitting the description failed')
                parts, reason = None, 'failed'
        if around is not None and parts is not None and all(isinstance(part, str) and part.strip() for part in parts):
            try:
                parts = around(parts)
            except Exception:
                logging.exception('[FreeVideo] Putting the sections around the parts failed')
                parts, value, around = None, written, None
        with self.lock:
            record['split'].pop('note', None)
            if parts is None and cancelled():
                record['split']['state'] = 'pending'  # Split again when resumed.
            elif parts is not None and len(parts) == len(record['blocks']) and all(
                    isinstance(part, str) and part.strip() for part in parts):
                for row, part in zip(record['blocks'], parts):
                    row['inputs']['text'] = part
                try:
                    from .lora_triggers import apply_chain_triggers
                    apply_chain_triggers(record)
                    record['split'].update(state='done', reason=None)
                    if reason == 'spread':
                        record['split']['note'] = 'spread'
                except Exception:
                    for row in record['blocks']:
                        row['inputs']['text'] = written['text']
                    record['split'].update(state='failed', reason='failed')
            else:
                # Without the prompt model the sentences go to the parts in order, so no part plays the whole
                # story again; the page says why. A description without sentences goes to every part.
                if parts is not None:
                    reason = 'unusable'
                texts = _ordered_texts(record, value, around)
                for row, text in zip(record['blocks'], texts or [written['text']] * len(record['blocks'])):
                    row['inputs']['text'] = text
                record['split'].update(state='failed', reason=reason if reason in store.SPLIT_REASONS else 'failed')
                if reason == 'too_long':
                    record['split']['note'] = 'too_long'
            self._save(record)

    def _watch_join(self, identity, work, sign, left, stopping):
        """Joining on a thread of its own: a read or write that never comes back (a drive that went away) would else hold every
        chain, and cancelling it too. Left alone, it stops by itself at its next sign and writes nothing more. Joining
        that goes on is waited for when the video is cancelled too: what is made is kept as one video either way."""
        result, ended = {}, threading.Event()
        def run():
            try:
                result['output'] = work()
            except BaseException as error:  # noqa: BLE001 - raised again below, on the chain's own thread
                result['error'] = error
            finally:
                ended.set()
        _thread.start_new_thread(run, ())   # never waited for when the program ends
        seen, quiet, asked = None, slept.Awake(), None
        while not ended.wait(1.):
            if sign[0] is not seen:
                seen, quiet = sign[0], slept.Awake()
                with self.lock:     # what a page sees of it: joining goes on (run_still says it of an engine)
                    self.progress_values.setdefault(identity, {})['said_at'] = self.wall()
            if asked is None and (stopping() or self.closed.is_set()):
                asked = slept.Awake()
            if asked is not None and min(asked(), quiet()) > JOIN_LEFT_SECONDS or quiet() > JOIN_STILL_SECONDS:
                left.set()
                logging.warning('[FreeVideo] Chain joining gave no sign and is no longer waited for: %s', identity)
                raise JoinLeft('Joining gave no sign of going on')
        if 'error' in result:
            raise result['error']
        return result['output']

    def _join(self, identity, snapshot):
        final_state = snapshot.get('join_final_state', 'done')
        def stopping():     # cancelled meanwhile: this joining is its last work, not begun again from the start
            with self.lock:
                return final_state != 'cancelled' and self.records[identity]['state'] == 'cancelling'
        index_by_output = {row['output']: row['index'] for row in snapshot['blocks'] if row['output']}
        with self.lock:
            self.joins[identity] = dict(part=0, count=len(store.leading_blocks(snapshot)))
        sign, left = [None], threading.Event()   # a new one at every sign of the work; set when it is no longer waited for
        def watched():
            sign[0] = object()
            return left.is_set() or self.closed.is_set()
        def join_progress(part, count):
            sign[0] = object()
            with self.lock:
                if identity in self.joins and not left.is_set():
                    self.joins[identity].update(part=part, count=count)
        wanted = set()
        def lead_reader(following, previous):
            # Only a seam that must be repaired gets a sound; another seam is never counted for it.
            index = index_by_output.get(following)
            if index is None or index not in wanted:
                return None
            return chain_leads.load(self.store_dir, identity, index, previous, following)
        texts = [row['inputs']['text'] for row in snapshot['blocks']]
        texts += [row['inputs'].get('text') for row in snapshot['snapshot']['prompt'].values()
                  if isinstance(row, dict) and isinstance(row.get('inputs'), dict)]
        failure, failure_fields = None, None
        promised = kept = 0
        reasons, join_result = [], {}
        try:
            found, kept = self._seams_kept(snapshot, reasons)
            wanted.update(found)
            promised = len(wanted)
            # A seam without its sound record is joined the ordinary way and named in `output_unrepaired`.
            snapshot = dict(snapshot, lead_reader=lead_reader, expected_seams=promised, join_progress=join_progress,
                            allow_unrepaired=True, join_result=join_result)
            if kept < promised:
                logging.warning('[FreeVideo] Chain seams joined without sound smoothing: %s%s', identity,
                                self._kept_reasons(reasons))
            output = self._watch_join(identity, lambda: self.host.join(snapshot, watched), sign, left, stopping)
            if not isinstance(output, str) or not output:
                raise ValueError('Joining did not return a video path')
        except Exception as error:
            message = str(error)
            failure, failure_fields = message[:300], join_failure(error)
            if 'workflow' in message.lower() or any(isinstance(value, str) and value and any(
                    part in message for part in (value, repr(value)[1:-1], json.dumps(value)[1:-1])) for value in texts):
                failure = 'Joining failed'
        with self.lock:
            self.joins.pop(identity, None)
            record = self.records[identity]
            if self.closed.is_set():
                return
            if stopping():
                final_state = 'cancelled'
            if failure is not None:
                record.update(state=final_state, output_state='failed', output_error=failure, **failure_fields)
                logging.warning('[FreeVideo] Chain joining failed: %s', identity)
            else:
                # Only the blocks the joined video is made of count, as `_work_lineage` counts them for a record without these fields.
                lineage, leading = self._lineage(snapshot), store.leading_blocks(snapshot)
                output_parts = max((lineage[row['id']][0] for row in leading), default=1)
                output_short = any(lineage[row['id']][1] for row in leading)
                for key in OUTPUT_FIELDS:
                    record.pop(key, None)
                record.update(state=final_state, output=output, output_blocks=len(leading),
                              output_state='done', output_error=None, output_seams=dict(expected=promised, kept=kept),
                              output_parts=output_parts, output_short=output_short)
                unrepaired = self._unrepaired(reasons, join_result.get('notes', ()), wanted)
                if unrepaired:
                    record['output_unrepaired'] = unrepaired
                    # `output_seams.kept` counts the records present when the join began; `output_unrepaired` is the
                    # final word on what was smoothed, and also names a seam whose record was there but the join rejected.
                else:
                    record.pop('output_unrepaired', None)
            if record['state'] not in store.ACTIVE:
                self._release_active(identity)
            self._save(record)

    def _estimate(self, record, block):
        """The estimator receives live records once per block and must not modify them."""
        if self.estimate is None:
            return None
        key = record['id'], block['id']
        if key not in self.estimates:
            try:
                self.estimates[key] = _number(self.estimate(record, block))
            except Exception:
                logging.warning('[FreeVideo] Chain estimate is unavailable')
                self.estimates[key] = None
        return self.estimates[key]

    def preview(self, chain_id):
        """{report_id, frame_preview} of the part being made, from its newest progress message; {} without.

        Read without the runner's lock: every value of `previews` is replaced as a whole, never changed in place, so a
        read sees one whole value or none; and a reader (the canvas card) must not wait behind a receipt being written."""
        return deepcopy(self.previews.get(chain_id, {}))

    def progress(self, node, message, prompt_id=None):
        with self.lock:
            if self.concurrent:
                record, _ = self._find(prompt_id, node)
            else:
                record = self.records.get(self.active)
            if record is None or record['node'] != str(node) or record['state'] not in store.ACTIVE:
                return None
            block = self._current(record)
            if block is None or block['state'] != 'running':
                return None
            token = message.get('report_id')
            if isinstance(token, str) and REPORT_ID.fullmatch(token) and block['report_id'] != token:
                # A restart ends this block before `finished` stores its report, and the
                # report of the interrupted run is the one a failure needs.
                block['report_id'] = record['last_report_id'] = token
                self._save(record)
            folder = message.get('run_folder')
            if isinstance(folder, str) and RUN_FOLDER.fullmatch(folder) and block.get('run_folder') != folder:
                block['run_folder'] = folder   # with the receipt: an attempt after a restart goes on from it
                self._save(record)
            overall = message.get('overall') or {}
            used = _number(overall.get('elapsed_seconds'))
            used = self._elapsed(block) if used is None else used
            remaining = _number(overall.get('remaining_seconds'))
            done = [row for row in record['blocks'] if row['state'] == 'done']
            rates = [row['seconds'] / row['inputs']['frames'] for row in done
                     if _number(row['seconds']) is not None and row['seconds'] > 0]
            rate = sum(rates) / len(rates) if rates else None
            fallback = ((used + remaining) / block['inputs']['frames']
                        if remaining is not None and used + remaining > 0 else None)
            estimates = []
            for row in record['blocks']:
                if row['state'] == 'done':
                    value = row['seconds'] or 0.
                elif rate is not None:
                    value = rate * row['inputs']['frames']
                else:
                    value = self._estimate(record, row)
                    if value is None and fallback is not None:
                        value = fallback * row['inputs']['frames']
                estimates.append(value)
            current_estimate = estimates[block['index']]
            fraction = _number(overall.get('fraction'))
            if overall.get('status') == 'complete' or message.get('phase') == 'complete':
                fraction = 1.
                remaining = 0.
            own_fraction = block['fraction'] if fraction is None else max(block['fraction'], min(1., fraction))
            # Kept in memory only: several messages arrive per second, and a
            # restart resets an unfinished block anyway.
            block.update(fraction=own_fraction, remaining_seconds=remaining)
            if fraction is None:
                fraction = min(.95, used / current_estimate) if current_estimate else 0.
            fraction = max(own_fraction, min(1., fraction))
            if remaining is None and current_estimate is not None:
                remaining = max(0., current_estimate - used)
            later = [estimates[row['index']] for row in record['blocks']
                     if row is not block and row['state'] != 'done']
            remaining = remaining + sum(later) if remaining is not None and all(e is not None for e in later) else None
            completed_seconds = sum(row['seconds'] or 0. for row in done)
            if len(done) + 1 == len(record['blocks']) and fraction == 1.:
                total_fraction = 1.
            elif all(e is not None for e in estimates) and sum(estimates) > 0:
                total_fraction = (completed_seconds + current_estimate * fraction) / sum(estimates)
            else:
                total_fraction = (len(done) + fraction) / len(record['blocks'])
            previous = self.progress_values.get(record['id'], {})
            value = dict(fraction=max(previous.get('fraction', 0.), total_fraction), remaining_seconds=remaining,
                         elapsed_seconds=max(previous.get('elapsed_seconds', 0.), completed_seconds + used),
                         # A later part goes on from the one before it: that is not "from the beginning", whatever it kept itself.
                         **{key: overall[key] for key in TOLD if key in overall and (key != 'afresh' or block['index'] == 0)})
            self.progress_messages[record['id']] = {key: deepcopy(message[key]) for key in
                          ('phase', 'timing_phase', 'label', 'detail', 'done', 'total', 'unit') if key in message}
            # Kept apart from the views: what the task interface needs to serve the newest frame preview.
            self.previews[record['id']] = {key: deepcopy(message[key]) for key in ('report_id', 'frame_preview')
                                           if key in message}
            record['last_heartbeat_at'] = self.wall()
            if record['join'] and len(record['blocks']) > 1:
                value['fraction'] = min(.99, value['fraction'])
            self.progress_values[record['id']] = value
            view = record['snapshot']['extra_data'].get('freevideo_view')
            return dict(id=record['id'], block=block['id'], part=block['part'], index=block['index'], count=len(record['blocks']),
                        after=deepcopy(block['after']), before=deepcopy(block['before']), overall=deepcopy(value),
                        **({'view': view} if view else {}))

    def forget_more(self):
        """Cut down the files of the next few old chains."""
        with self.lock:
            for identity in list(self.old_left)[:store.FORGET_AT_ONCE]:
                kept = self.old_left.pop(identity)
                if identity in self.forgotten:      # else deleted meanwhile, and its file with it
                    store.forget(self.store_dir, kept)

    def _work(self):
        again = time.monotonic() + store.FORGET_AGAIN_SECONDS
        while not self.closed.is_set():
            self.wake.clear()
            try:
                self.step()
                if self.old_left and time.monotonic() >= again:
                    again = time.monotonic() + store.FORGET_AGAIN_SECONDS
                    self.forget_more()
            except Exception:
                logging.exception('[FreeVideo] Chain scheduler pass failed')
            self.wake.wait(self.poll)

    def close(self):
        self.closed.set()
        self.wake.set()
        if self.thread is not threading.current_thread():
            self.thread.join(timeout=31.)
        close = getattr(self.host, 'close', None)
        if close is not None:
            close()
