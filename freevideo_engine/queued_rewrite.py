"""Prompt rewrites of queued videos, when their turn comes.

A request sent while the queue was busy carries its rewrite (the prompt as it was when Generate was pressed, and what
the rewrite reads) in the FreeVideoGenerate node's inputs under ENHANCE_KEY. When the first such request reaches the
head of the queue and no video is running (or a card has nothing on it), every waiting request that carries one is rewritten, one after another,
before any is run: the prompt model and the video model take the GPU in turn, and a queue of rewritten videos loads the
video model again only once. Each request then generates with its rewrite, or with the prompt as it was when its rewrite
could not be made, and says why on its own result.

Every queue does this: ComfyUI's own when its worker asks for the next request (install_native), and FreeVideo's own page service's engine
executor (one card or a card per run, tasks/engine_pool.py) before it starts or dispatches a run (install_engine). A
request that reaches the node with its rewrite still attached came by none; the node generates with the prompt as it
was and its result says so.
"""
import heapq
import logging
import re
import threading
import time
from types import SimpleNamespace

ENHANCE_KEY = 'freevideo_enhance'
RUNNING = ('submitting', 'running', 'cancelling', 'unconfirmed')
# How long a batch waits for the prompt model while something else (another window's rewrite) holds it.
WAIT_LIMIT = 600
# What a rewrite made beside running videos can fail with only because of them: it is made once they are done.
BESIDE = ('busy', 'ram_space')


# The definitions a prompt with characters opens with.
DEFINITIONS = re.compile(r'^\s*subject_definitions:(?:[\s\S]*?\n\s*\n(?=[a-z_]+:)|[\s\S]*?\n\s*\n|[\s\S]*$)')

# The people as the page defines them (web/cast_mention.js expandCast), before the places and objects.
WRITTEN = re.compile(r'subject_definitions: ([\s\S]*?(?:its appearance|its voice)\.)(?=\n\n| setting: | prop: )')
PERSON = re.compile(r'<Subject (\d+)> (is [\s\S]*?(?:its appearance|its voice)\.)(?= <Subject \d+> is |$)')
# A scene or a prop in the definitions: where each one starts, what the rewrite calls it, and the whole line as the page writes it.
TOLD = re.compile(r'(?<!\S)(?=(?:setting|prop): |<Subject \d+> is )')
THING = re.compile(r'(setting|prop): ([^:.<\n]+?)(?= \(also called |[:.<\n]|$)')
LINE = re.compile(r'(setting|prop): (.+?)(?: \(also called [^()\n]*\))?(?:: [^\n]*?)?\. <Picture (\d+)> shows the (?:place|object)\.')
OPENS = frozenset('A An The In At On By To From Near Inside Outside Behind Beside Around Across Through Along Under Over And But As When While Then With'.split())
# A person's line where the rewrite wrote their name its own way ("Chen Yi" for 陈姨).
SAID_AS = re.compile(r'<Subject (\d+)> is ([A-Z][\w\u2019\'-]*(?: [A-Z][\w\u2019\'-]*){0,3})(?= \(also called |: |\. |\.$)')
# Spoken lines and what stands in quotes: a name there is said, or written on something, and stays as it is.
KEPT = re.compile(r'<d>[\s\S]*?</d>|\u201c[^\u201d\n]*\u201d|"[^"\n]*"|「[^」\n]*」|『[^』\n]*』|《[^》\n]*》')
RETAINED = re.compile(r'(?m)^retention_analysis:[^\n]*(?:\n(?![a-z_]+:)[^\n]+)*')
OTHER_LETTERS = re.compile('[\u0370-\u1fff\u2e80-\ud7ff\uf900-\ufaff]')    # not written in Latin letters


def names_back(words, about, people, places):
    """`words` with what the rewrite calls each of those it was told of as they are known here. `people`: {number: (name, what to
    write)}, `places`: {(kind, picture): (name, what to write)}. Which is which is told by the number, or the kind and the picture,
    its definition (in `about`) gives, never by the order. One the words do not name at all is put into what stays as it was: its
    definition and its picture go with the name. The twin of web/cast_mention.js namesBack (tests/fixtures/rewrite_places.json)."""
    called = {}
    for part in TOLD.split(about):
        thing, person, pictures = THING.match(part), SAID_AS.match(part), set(re.findall(r'<Picture (\d+)>', part))
        known = places.get((thing.group(1), int(*pictures))) if thing and len(pictures) == 1 else None
        if person and OTHER_LETTERS.search(people.get(int(person.group(1)), ('',))[0]):
            thing, known = person, people[int(person.group(1))]
        if known:
            called.setdefault(thing.group(2).strip(), set()).add(known[1])
    for name, put in [*people.values(), *places.values()]:
        if OTHER_LETTERS.search(name):
            called.setdefault(name, set()).add(put)
    called = {written: found.pop() for written, found in called.items() if written and len(found) == 1}

    def put(found):
        name = found.group()
        if name not in called:
            return name             # what is kept
        before, after = words[:found.start()], words[found.end():]
        if OTHER_LETTERS.search(name):
            # One letter alone is a name only where it stands by itself: 雨 is not the one in 暴雨.
            return name if len(name) == 1 and (OTHER_LETTERS.search(before[-1:]) or OTHER_LETTERS.search(after[:1])) else called[name]
        # "Park" is not the one in "Park Street" or "Hyde Park".
        before = re.search(r'([A-Z]\w*) $', before)
        return name if re.match(r' [A-Z]', after) or before and before.group(1) not in OPENS else called[name]

    def whole(name):
        return re.escape(name) if OTHER_LETTERS.search(name) else r'(?<!\w)%s(?!\w)' % re.escape(name)
    if called:
        words = re.sub(r'%s|(?<!@)(?:%s)' % (KEPT.pattern, '|'.join(map(whole, sorted(called, key=len, reverse=True)))), put, words)
    everyone, rest, there = [put for _, put in [*people.values(), *places.values()]], words, set()
    for name in sorted(everyone, key=len, reverse=True):        # a name that only begins another is not named by it
        rest, times = re.subn(re.escape(name) + r'(?!(?<=[A-Za-z0-9_])\w)', ' ', rest)
        there.update([name] if times else ())
    left = [put for put in everyone if put not in there]
    kept = RETAINED.search(words) if left else None
    if kept:
        line = kept.group().rstrip()
        words = words[:kept.start()] + line + ('' if line[-1] in '.。' else '.') + ''.join(' %s: fully_preserved.' % put for put in left) + words[kept.end():]
    return words


def _places(subjects):
    """{(kind, picture): handle} of the entries of `subjects` that are scenes and props."""
    return {(row.get('place'), row.get('picture')): row.get('handle') for row in subjects or ()
            if isinstance(row, dict) and row.get('place') in ('setting', 'prop') and type(row.get('picture')) is int}


def restore_cast(text, subjects):
    """The rewrite as the page shows it (web/cast_mention.js restoreCast): each <Subject N> back to its @mention."""
    text = '' if text is None else str(text)
    rows = subjects if isinstance(subjects, list) else []
    handles = [(subject.get('handle') or subject.get('name')) if isinstance(subject, dict) else None
               for subject in rows if not (isinstance(subject, dict) and subject.get('place'))]
    numbers = [int(number) for number in re.findall(r'<Subject (\d+)>', text)]
    if not numbers or any(number < 1 or number > len(handles) or not handles[number - 1] for number in numbers):
        return text
    body = DEFINITIONS.sub('', text).strip()
    words = re.sub(r'<Subject (\d+)>', lambda match: '@' + handles[int(match.group(1)) - 1], body or text)
    # Their definitions went: without the names nothing says what their pictures are.
    if not body or body == text.strip():
        return words
    return names_back(words, DEFINITIONS.match(text).group(), {number: (name, '@' + name) for number, name in enumerate(handles, 1) if name},
                      {key: (name, '@' + name) for key, name in _places(rows).items()})


def with_definitions(text, shown, sent, subjects=None):
    """The rewrite as the engine reads it, word for word what the page sends for `shown` (restore_cast) in its box: the
    people it names numbered in the order they appear, and their definitions, as `sent` has them, in front. The scenes and
    props `shown` names (`subjects`: the entries with `place`) keep theirs too."""
    front, body, about = WRITTEN.match(sent or ''), DEFINITIONS.sub('', text).strip(), DEFINITIONS.match(text)
    people = dict(PERSON.findall(front.group(1))) if front else {}
    if shown == text or any(number not in people for number in re.findall(r'<Subject (\d+)>', body)):
        return shown
    places = _places(subjects)
    # As the page writes them: those the words still name, scenes before props, each in the order they are first named.
    found = {(line.group(1), int(line.group(3))): line for line in LINE.finditer(sent.partition('\n\n')[0])}
    if about:
        names = [row.get('handle') or row.get('name') for row in subjects or () if isinstance(row, dict) and not row.get('place')]
        body = names_back(body, about.group(), {int(number): (names[int(number) - 1], '<Subject %s>' % number) for number in people if int(number) <= len(names) and names[int(number) - 1]},
                          {key: (places.get(key) or line.group(2), line.group(2)) for key, line in found.items()})
    order = list(dict.fromkeys(re.findall(r'<Subject (\d+)>', body)))
    if not order:
        return shown
    said = ' '.join('<Subject %d> %s' % (place, people[number]) for place, number in enumerate(order, 1))
    from .agent.cast_mention import mention_ranges      # as the page finds them: the longest name at an @ is the one meant
    first = {}
    for start, _, name in mention_ranges(shown, [row.get('handle') for row in subjects or () if isinstance(row, dict) and row.get('handle')]):
        first.setdefault(name, start)
    named = sorted(((first[places[key]], line) for key, line in found.items() if places.get(key) in first),
                   key=lambda pair: (pair[1].group(1) == 'prop', pair[0]))
    body = re.sub(r'<Subject (\d+)>', lambda match: '<Subject %d>' % (order.index(match.group(1)) + 1), body)
    return 'subject_definitions: ' + ' '.join([said] + [line.group() for _, line in named]) + '\n\n' + body


def enhancement(row):
    """(node id, the request's rewrite) of a queued request that carries one, else None."""
    for node, value in (row.prompt or {}).items():
        if isinstance(value, dict) and value.get('class_type') == 'FreeVideoGenerate':
            request = (value.get('inputs') or {}).get(ENHANCE_KEY)
            if isinstance(request, dict) and isinstance(request.get('body'), dict):
                return node, request
    return None


class QueuedRewrites:
    """The batch of rewrites the control process makes before dispatching their videos."""

    def __init__(self, front, service=None, clock=time.monotonic, settle=None):
        self.front, self._service, self.clock, self._settle = front, service, clock, settle
        self.batch, self.index, self.job, self.waiting_since = [], 0, None, None
        self._stopping = None
        self._beside = self._refused = frozenset()   # the videos running when the rewrite started; when one found no room

    def service(self):
        return self._service if self._service is not None else getattr(self.front.server, '_freevideo_prompt_vlm', None)

    def holding(self):
        """True while dispatch waits for rewrites: a batch runs, or the head of the queue carries one and its turn
        comes only once the running videos are done. Starts the batch when that turn comes. Called off the event loop."""
        front = self.front
        # What the paused queue holds is neither rewritten nor in the others' way (tasks/queue_hold.py).
        paused_out = getattr(front, 'paused_out', None)
        aside = paused_out() if paused_out is not None else ()
        with front.lock:
            if not self.batch:
                pending = sorted((row for row in front.records.values() if row.state == 'pending'
                                  and row.task.id not in aside), key=lambda row: row.number)
                if not pending or enhancement(pending[0]) is None:
                    return False
                if front.paused or front.closed or (any(row.state in RUNNING for row in front.records.values())
                                                    and not self._card_for_it()):
                    return True
                self.batch = [row.task.id for row in pending if enhancement(row) is not None]
                self.index, self.job, self.waiting_since = 0, None, None
                self._beside = self._refused = frozenset()
                for position, identity in enumerate(self.batch, 1):
                    self._mark(front.records[identity], 'waiting', position=position, total=len(self.batch))
        front.updated()
        self._drive()
        return bool(self.batch)

    def _card_for_it(self):
        """Whether the prompt model can work beside the running videos: on a card of its own (engine_pool.borrow)."""
        return False

    def cancelled(self, identity):
        """The page cancelled or removed a request: its rewrite stops if it is the one being made."""
        if self.job is not None and self.index < len(self.batch) and self.batch[self.index] == identity:
            self._cancel(self.job)

    def close(self):
        """The control process is closing: the batch ends and a rewrite still being made stops."""
        with self.front.lock:
            job, self.batch, self.index, self.job, self.waiting_since = self.job, [], 0, None, None
        if job is not None:
            self._cancel(job)

    def _cancel(self, job):
        service = self.service()
        try:
            if service is not None:
                service.cancel(job)
        except ValueError:
            pass

    def _drive(self):
        front = self.front
        while self.index < len(self.batch):
            with front.lock:
                row = front.records.get(self.batch[self.index])
            if row is None or row.state != 'pending':
                # Cancelled or removed meanwhile: nothing to rewrite; a rewrite still running for it is stopped.
                if self.job is not None and self._finished(self._status()) is None:
                    if self._stopping != self.job:
                        self._stopping = self.job
                        self._cancel(self.job)
                    return
                self.job, self.index = None, self.index + 1
                continue
            service = self.service()
            if service is None:
                self._fall_back(row, 'unavailable')
                continue
            if self.job is None:
                if service.busy():
                    # Another window's rewrite, or a cancelled one still closing.
                    if self.waiting_since is None:
                        self.waiting_since = self.clock()
                    if self.clock() - self.waiting_since <= WAIT_LIMIT:
                        return
                    self._fall_back(row, 'busy')
                    continue
                self.waiting_since = None
                with front.lock:
                    running = frozenset(key for key, other in front.records.items() if other.state in RUNNING)
                if running and (running == self._refused or not self._card_for_it()):
                    return   # the card or the memory the one before had is gone: this one waits for the videos
                self._beside = running
                found = enhancement(row)
                try:
                    if self._settle is not None:
                        self._settle(service)
                    else:
                        from .prompt_vlm import assets
                        assets.settle(service.installation()[0])
                    from .prompt_vlm.skills import usable
                    body = dict(found[1]['body'])
                    if 'skills' in body:
                        body['skills'] = usable(body['skills'])     # a style that cannot be read costs the video no rewrite
                    self.job = service.start('rewrite', body)['job']
                except (ValueError, OSError) as error:
                    self._fall_back(row, str(error) if isinstance(error, ValueError) else 'rewrite_failed')
                    continue
                with front.lock:
                    # Cancelled while the rewrite was starting: cancelled() could not see the job yet.
                    gone = front.closed or front.records.get(row.task.id) is not row or row.state != 'pending'
                    if not gone:
                        self._mark(row, 'rewriting', position=self.index + 1, total=len(self.batch))
                if gone:
                    self._cancel(self.job)
                front.updated()
                return
            status = self._status()
            done = self._finished(status)
            if done is None:
                return
            if done == 'complete' and str(status.get('text') or '').strip():
                self._apply(row, status)
            elif done == 'failed' and self._beside and status.get('error') in BESIDE:
                # No room beside the videos after all. Tried again once one of them is done, not on every pass.
                with front.lock:
                    self.job, self._refused, self._beside = None, self._beside, frozenset()
                    self._mark(row, 'waiting', position=self.index + 1, total=len(self.batch))
                front.updated()
                return
            else:
                self._fall_back(row, status.get('error') or ('cancelled' if done == 'cancelled' else 'rewrite_failed'))
        with front.lock:
            self.batch, self.index, self.job = [], 0, None
        front.updated()

    def _status(self):
        try:
            return self.service().status(self.job)
        except (AttributeError, ValueError):
            return dict(phase='failed', error='rewrite_failed')

    @staticmethod
    def _finished(status):
        phase = status.get('phase')
        return phase if phase in ('complete', 'failed', 'cancelled') else None

    def _apply(self, row, status):
        front = self.front
        with front.lock:
            node, request = enhancement(row)
            # With 'shown', status['text'] is what the video model is sent, in its own format, and 'shown' what is read.
            shown = status.get('shown')
            shown = shown if isinstance(shown, str) and shown else None
            text = restore_cast(shown or status['text'], request.get('subjects'))
            inputs = row.prompt[node]['inputs']
            inputs.pop(ENHANCE_KEY, None)
            inputs['text'] = status['text'] if shown else with_definitions(str(status['text']), text, inputs.get('text'), request.get('subjects'))
            self._versions(row, node, request, rewritten=text, report=status.get('rewrite_report_id'), skills=status.get('skills'),
                           model=status['text'] if shown else None)
            self._mark(row, 'rewritten', rewritten=text, **({'skills': status['skills']} if status.get('skills') else {}))
            self.job, self.index = None, self.index + 1
        front.updated()

    def _fall_back(self, row, reason):
        front = self.front
        with front.lock:
            found = enhancement(row)
            if found is not None:
                node, request = found
                row.prompt[node]['inputs'].pop(ENHANCE_KEY, None)
                self._versions(row, node, request, rewritten=None, report=None)
            self._mark(row, 'original', reason=str(reason)[:64])
            self.job, self.index = None, self.index + 1
        front.updated()

    @staticmethod
    def _versions(row, node, request, *, rewritten, report, skills=None, model=None):
        """The node's saved prompt versions, which the result and the history read: both texts, the one used selected."""
        original = request.get('original') if isinstance(request.get('original'), str) else row.prompt[node]['inputs'].get('text', '')
        for extra in (row.extra, row.public_extra):
            workflow = ((extra or {}).get('extra_pnginfo') or {}).get('workflow') or {}
            for item in workflow.get('nodes') or []:
                if isinstance(item, dict) and str(item.get('id')) == str(node):
                    properties = item.setdefault('properties', {})
                    versions = dict(properties.get('freevideo_prompt_versions') or {}, enabled=True, original=original)
                    versions.pop('skills', None)      # those of an earlier rewrite
                    versions.pop('model', None)
                    if rewritten is not None:
                        versions.update(rewritten=rewritten, selected='rewritten', **({'skills': skills} if skills else {}))
                        if model is not None:
                            versions['model'] = model
                    else:
                        versions['selected'] = 'original'
                    properties['freevideo_prompt_versions'] = versions
                    if report:
                        properties['freevideo_prompt_report'] = report

    @staticmethod
    def _mark(row, state, **info):
        row.public_extra[ENHANCE_KEY] = dict(state=state, **info)


class NativeRow:
    """A request in ComfyUI's own queue, as QueuedRewrites reads one: its saved extra data is also what /queue shows."""

    def __init__(self, item):
        self.item, self.task, self.number, self.state = item, SimpleNamespace(id=item[1]), item[0], 'pending'
        self.prompt, self.extra, self.public_extra = item[2], item[3], item[3]


class NativeQueue:
    """ComfyUI's own PromptQueue (one card, no control process) in the shape QueuedRewrites reads a front."""

    def __init__(self, server, queue):
        self.server, self.queue, self.lock, self.closed, self._rows = server, queue, queue.mutex, False, {}

    @property
    def paused(self):
        return bool(getattr(getattr(self.server, '_freevideo_monitor', None), 'paused', False))

    @property
    def records(self):
        with self.lock:
            rows = {}
            for state, items in (('running', list(self.queue.currently_running.values())), ('pending', list(self.queue.queue))):
                for item in items:
                    row = self._rows.get(item[1])
                    if row is None or row.item is not item:
                        row = NativeRow(item)
                    row.state, rows[item[1]] = state, row
            self._rows = rows
            return rows

    def paused_out(self):
        from .tasks import queue_hold
        with self.lock:
            waiting = list(self.queue.queue)
        return queue_hold.held(self.server, waiting)

    def updated(self):
        self.server.queue_updated()


def install_native(server, *, poll=.5):
    """ComfyUI's worker takes its next request only once the rewrites of the waiting requests are made (QueuedRewrites)."""
    queue = getattr(server, 'prompt_queue', None)
    own = getattr(queue, 'own', None)
    if own is not None and hasattr(own, 'executor') and hasattr(own, 'rows'):
        return install_engine(server, own)   # FreeVideo's own page service (engine_prompt.HostQueue)
    if getattr(queue, '_freevideo_rewrites', None) is not None:
        return queue._freevideo_rewrites
    if not all(hasattr(queue, name) for name in ('mutex', 'queue', 'currently_running', 'get')):
        return None  # not ComfyUI's PromptQueue
    from .tasks import queue_hold
    queue_hold.install(queue, poll=poll)
    rewrites = QueuedRewrites(NativeQueue(server, queue))
    original, idle = queue.get, threading.Event()
    arrived = getattr(queue, 'not_empty', None)

    def left(deadline):
        return None if deadline is None else max(0., deadline - time.monotonic())

    def get(timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            # Wait here for a request, not inside ComfyUI's get, which would hand it over unchecked.
            if arrived is not None:
                with arrived:
                    while not queue.queue:
                        if deadline is not None and time.monotonic() >= deadline:
                            return None
                        arrived.wait(timeout=left(deadline) if deadline is not None else poll)
            try:
                holding = rewrites.holding()
            except Exception:
                # The request goes as it is; the node says it was not rewritten.
                logging.exception('[FreeVideo] Queued prompt rewrites stopped')
                holding = False
            if not holding:
                taken = original(left(deadline))
                if taken is None:
                    return None
                with queue.mutex:
                    # A request with a rewrite put ahead of the head meanwhile goes back for its batch.
                    late = isinstance(taken, tuple) and len(taken) == 2 and isinstance(taken[0], tuple) \
                        and len(taken[0]) > 2 and enhancement(NativeRow(taken[0])) is not None
                    if late:
                        queue.currently_running.pop(taken[1], None)
                        heapq.heappush(queue.queue, taken[0])
                if not late:
                    return taken
                server.queue_updated()
                continue
            if deadline is not None and time.monotonic() >= deadline:
                return None
            idle.wait(poll)

    queue.get = get
    queue._freevideo_rewrites = rewrites
    return rewrites


class EngineRow:
    """A run of the page service's engine executor, as QueuedRewrites reads one. A run queued through /prompt shares
    its graph and extra data with engine_prompt.PromptQueue's row, so /queue and /history show what the batch marks;
    another run (a canvas chain's part, an Agent's run) has no graph and never carries a rewrite."""

    def __init__(self, run_id, queued):
        self.task, self.queued, self.state, self.number = SimpleNamespace(id=run_id), queued, 'pending', 0
        self.prompt = queued['prompt'] if queued is not None else {}
        self.extra = self.public_extra = queued['extra'] if queued is not None else {}


class EngineQueue:
    """FreeVideo's own page service's queue (engine_prompt.PromptQueue over its engine executor) in the shape
    QueuedRewrites reads a front: every run of the executor, running ones first, the waiting ones in their turn."""

    def __init__(self, server, prompts):
        self.server, self.prompts, self.executor = server, prompts, prompts.executor
        # PromptQueue's lock: taken before the executor's, as HostQueue's mutex is (comfy_progress.cancel_request).
        self.lock, self.closed, self._rows = prompts.lock, False, {}

    @property
    def paused(self):
        return bool(getattr(getattr(self.server, '_freevideo_monitor', None), 'paused', False))

    @property
    def records(self):
        with self.lock:
            running, waiting = self.executor.snapshot()
            rows = {}
            for state, ids in (('running', running), ('pending', waiting)):
                for place, run_id in enumerate(ids):
                    queued = self.prompts.rows.get(run_id)
                    row = self._rows.get(run_id)
                    if row is None or row.queued is not queued:
                        row = EngineRow(run_id, queued)
                    row.state, row.number = state, place - len(ids) if state == 'running' else place
                    rows[run_id] = row
            self._rows = rows
            return rows

    def paused_out(self):
        return self.prompts.held_back(self.executor.snapshot()[1])

    def carries(self, run_id):
        """Whether this run still carries a rewrite no batch made. Read without a lock: the executor asks under its
        own, which is never held while PromptQueue's is taken (a rewrite made meanwhile is seen on the next pass)."""
        queued = self.prompts.rows.get(run_id)
        return queued is not None and enhancement(EngineRow(run_id, queued)) is not None

    def updated(self):
        self.prompts._status()   # the pages read /queue again, where each request's mark is


class EngineRewrites(QueuedRewrites):
    """QueuedRewrites over the page service's queue: a request rewritten (or left as it was) runs with its graph's
    inputs read again, as ComfyUI's node reads the graph when the request runs."""

    def holding(self):
        # Ending for a restart (kept_queue.py): the prompt model stops first, and a rewrite cut off by that is made after
        # the restart, not left out; nor does a video begin in these last seconds.
        keeper = self.front.prompts.keeper
        return True if keeper is not None and keeper.leaving() else super().holding()

    def carries(self, run_id):
        return self.front.carries(run_id)

    def _card_for_it(self):
        executor, service = self.front.executor, self.service()
        if service is None or not getattr(executor, 'pooled', False):
            return False
        try:
            return executor.could_borrow(service.ram_on)
        except (OSError, ValueError, AttributeError):
            return False

    def _apply(self, row, status):
        super()._apply(row, status)
        self._retake(row)

    def _fall_back(self, row, reason):
        super()._fall_back(row, reason)
        self._retake(row, str(reason)[:64])

    def _retake(self, row, reason=None):
        prompts = self.front.prompts
        with self.front.lock:
            queued = prompts.rows.get(row.task.id)
            if queued is None:
                return
            prompt, node = queued['prompt'], queued['node']
        from .tasks.engine_chain import graph_inputs
        try:
            values = graph_inputs(prompt, node, prompts.folders)
        except ValueError:
            # Read as at /prompt, so this does not happen; the run goes as it was queued and says it was not rewritten.
            logging.exception('[FreeVideo] A rewritten request could not be read again')
            return
        if reason:
            values['not_rewritten'] = reason   # its result says why
        self.front.executor.retake(row.task.id, values)
        prompts.keep()          # with the new words: a restart does not write them again


def install_engine(server, prompts):
    """The page service's engine executor starts (or, on several cards, dispatches) no run while a batch of rewrites
    runs or waits for its turn, nor a run that still carries one (EngineRewrites)."""
    executor = prompts.executor
    if getattr(executor, 'rewrites', None) is not None:
        return executor.rewrites
    rewrites = EngineRewrites(EngineQueue(server, prompts))

    def heard(record, event):
        # The page cancelled or removed a request: its rewrite stops if it is the one being made (Front.cancel).
        if event == 'ended' and record.get('state') == 'cancelled':
            rewrites.cancelled(record['id'])
    executor.listeners.append(heard)
    executor.rewrites = rewrites
    return rewrites


def request_left(prompt, node_id):
    """True when this node's request still carries a rewrite that no queue made: it generates with the prompt as it is."""
    node = (prompt or {}).get(str(node_id)) if isinstance(prompt, dict) else None
    return isinstance(node, dict) and isinstance((node.get('inputs') or {}).get(ENHANCE_KEY), dict)
