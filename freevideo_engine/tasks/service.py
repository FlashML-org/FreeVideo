"""The task interface in-process: submit, read, list, cancel, resume, frame preview, result file.

Every caller in this process (the page routes, the remote gateway, later the ComfyUI node) calls these
methods directly; nothing goes through an HTTP hop or ComfyUI's /prompt. The job store underneath
(agent/jobs.py) keeps every task on disk, runs them in order and takes turns on the GPU.

Owners: "page" is the person at this computer and sees every task, the Agent's included. "remote:<device>"
sees only the tasks that device submitted; any other id reads as not found.
"""
import asyncio
import hashlib
import json
import mimetypes
from pathlib import Path

from . import estimate as estimates, model
from .model import TaskError

PREVIEW_LIMIT = 2 * 1024 * 1024
OWN_STATUS = dict(not_movable=409)   # job store codes only the task interface raises
WARM_SECONDS = 600.      # a model used this long ago may have been let go: what follows is neither cold nor warm


def stopping(row):
    """A task told to stop that has not ended yet: its work stops when it says so (a picture, music or an analysis at
    work, or one still being handed over, keeps its status until then). The queue shows it as cancelling, and a cancel
    does not name it again: one rule for both."""
    return row.get('status') in model.ACTIVE and row.get('status') != 'cancelling' \
        and bool(row.get('_cancel') or row.get('cancel_requested'))


def canvas_of(row):
    """The canvas a task came from (a canvas run notes it in its request, spec.metadata.canvas), or None."""
    origin = ((row.get('spec') or {}).get('metadata') or {}).get('canvas')
    return origin.get('canvas') if isinstance(origin, dict) else None


def card_of(row):
    """The card a canvas run came from (spec.metadata.canvas.card), or None."""
    origin = ((row.get('spec') or {}).get('metadata') or {}).get('canvas')
    card = origin.get('card') if isinstance(origin, dict) else None
    return card if isinstance(card, str) else None


def comfy_prompt(row):
    """The ComfyUI prompt id of a run recorded from a ComfyUI graph (tasks/canvas.py), or None."""
    prompt = (row.get('comfy') or {}).get('prompt_id') if row.get('adopted') else None
    return prompt if isinstance(prompt, str) else None


def _job_error(error):
    from ..agent import errors
    status = errors.ERRORS.get(error.code, (None,))[0] or OWN_STATUS.get(error.code, 500)
    return TaskError(error.code, error.message, status=status)


# How far a job at work must have come before the engine's own time left is believed over what was expected of it.
ENGINE_TRUST = .1


class Tasks:
    def __init__(self, jobs, *, preview_reader=None):
        self.jobs = jobs
        # async preview_reader(report_id) -> JPEG bytes; KeyError when the run has none.
        self.preview_reader = preview_reader
        self._estimates = None
        self.born = jobs.clock()    # when this FreeVideo started: the first run of a kind after it loads everything
        # {job id: (estimate_range, wait_range)} from the last lineup: (low, high) seconds where a job has no runs of
        # its own to go by (tasks/estimate.py spread), and the waits those add up to; None where one number holds.
        self.ranges = {}
        # {job id} of the jobs that are, or will be when they start, among the first WARMING runs of their group since
        # this FreeVideo started (still loading and warming up), from the last lineup.
        self.warming = set()

    # Access --------------------------------------------------------------------------------------------
    def _row(self, identity, owner):
        try:
            row = self.jobs.get(identity)
        except KeyError:
            row = None
        if row is None or not self._visible(row, owner):
            raise TaskError('not_found', 'No task has this id', status=404)
        return row

    @staticmethod
    def _visible(row, owner):
        return owner == 'page' or row.get('client') == model.owner_client(owner)

    def _call(self, work):
        from ..agent.jobs import JobError
        from ..agent.spec import SpecError
        try:
            return work()
        except SpecError as error:
            first = error.errors[0] if error.errors else {}
            raise TaskError('invalid_request', first.get('message') or 'The request is not valid',
                            first.get('path'), reason=first.get('reason')) from None
        except JobError as error:
            raise _job_error(error) from None

    # Views ---------------------------------------------------------------------------------------------
    def _message(self, row):
        """The newest frame preview facts ({report_id, frame_preview}) of the run this task is in, or {}.

        Asked of the task's executor with the handle the job store gives for reading (Jobs.task_handle): a chain or
        a prompt on this computer, or another executor's run (a remote server may have none)."""
        try:
            handle = self.jobs.task_handle(row)
            if handle is None:
                return {}
            return self.jobs.executor_for(row).preview(handle) or {}
        except Exception:   # a preview is optional
            return {}

    def _picture(self, row):
        """The picture service's own row for a picture task at work, or None."""
        if row.get('kind') not in ('image',) or not row.get('_image') or row['status'] not in model.ACTIVE:
            return None
        try:
            return model.picture_state(self.jobs.port.image_status(row['_image']))
        except Exception:  # noqa: BLE001 - the picture service gone or the job unknown: nothing more to show
            return None

    def _line(self, row):
        """Which line a job waits in: GPU work takes turns on this computer's GPU; exports and joins share the CPU;
        a generation another executor runs (a remote server) waits in that executor's own line."""
        from ..agent.jobs import GPU_ACTIVITY
        if row.get('kind') == 'generate':
            executor = self.jobs.executor_for(row)
            if not executor.local_gpu:
                return 'executor:' + executor.name
        return 'gpu' if row.get('kind') in GPU_ACTIVITY else 'cpu'

    def _aside(self, row):
        """Whether a job is set aside: still waiting, and held until the person releases it (only while the queue
        feed is attached; without it the mark is not obeyed, see Jobs.holds)."""
        return row['status'] == 'waiting' and row.get('held') is True and getattr(self.jobs, 'holds', False)

    # Expected times ------------------------------------------------------------------------------------
    def _local(self, row):
        """Whether a job runs on this computer (not on another executor's server)."""
        try:
            return self.jobs.executor_for(row).local_gpu
        except Exception:  # noqa: BLE001 - a store without executors runs everything here
            return True

    def _estimator(self, rows=None):
        """This machine's finished runs, read again only when another job has finished. Runs another computer made
        say nothing about this one and are left out."""
        rows = self.jobs.rows() if rows is None else rows
        key = (len(rows), sum(1 for r in rows if r['status'] == 'succeeded'))
        if self._estimates is None or self._estimates[0] != key:
            self._estimates = (key, estimates.Estimator([r for r in rows if r.get('kind') != 'generate' or self._local(r)]))
        return self._estimates[1]

    def _planner(self, row):
        """The planner's own time for a video its timing table knows, or None."""
        spec = row.get('spec') or {}
        if row.get('kind') != 'generate' or spec.get('refine_from') or spec.get('video_model') or spec.get('upscale_from') or 'upscale_to' in spec:
            return None
        if row.get('_planner') is not None:
            return row['_planner']
        try:
            from ..agent.forecast import generation_estimate
            seconds = generation_estimate(self.jobs.port, spec)[0].get('seconds')
        except Exception:  # noqa: BLE001 - a forecast is a convenience
            seconds = None
        if seconds is not None:
            row['_planner'] = seconds  # in memory only; the planner's table does not change while it waits
        return seconds

    @staticmethod
    def _eta(row):
        value = row.get('eta')
        return value if isinstance(value, dict) else {}

    def estimate(self, row):
        """Seconds this job takes once it starts; None when not known."""
        return self.estimate_with_source(row)[0]

    def estimate_with_source(self, row, cold=None, estimator=None, warming=False):
        """(seconds, 'planner' | 'history' | None), from tasks/estimate.py: the planner's timing table for a
        video it knows, corrected by how this machine's recent videos compared with it; else the median of this
        machine's recent runs alike, for every kind of job. None when there is nothing to go on.

        cold: whether the job starts right after another kind of GPU work (None: not known). A job at work
        keeps what was expected when it started, so the time it has left does not jump."""
        if row.get('kind') == 'generate' and not self._local(row):
            return None, None   # runs on another computer: this machine's timings say nothing about it
        eta = self._eta(row)
        if row['status'] not in ('waiting', 'queued') and eta.get('ran') and model._number(eta.get('estimate')) is not None:
            return eta['estimate'], eta.get('source')
        estimator = estimator if estimator is not None else self._estimator()
        return estimator.estimate(row, planner=self._planner(row), cold=cold, warming=warming)

    def _left(self, row, estimate=None):
        """Seconds until a job at work is done (for one still waiting: how long it takes), or None."""
        estimate = self.estimate(row) if estimate is None else estimate[0]
        if row['status'] not in ('running', 'cancelling'):
            return estimate
        return self.time_left(row, estimate)

    def time_left(self, row, estimate, progress=None):
        """Seconds a job at work still takes (time_left_from)."""
        return self.time_left_from(row, estimate, progress)[0]

    def time_left_from(self, row, estimate, progress=None):
        """(seconds a job at work still takes, whether that is the engine's own figure). The engine's time left once
        it has made ENGINE_TRUST of its progress; before that, what was expected of the job less what has passed (at
        the start the engine's figure comes from its timing table: a 20 s video was given 62 s), unless the job has
        already run past what was expected; the engine's figure when nothing was expected."""
        if progress is None:
            try:
                progress = self.jobs.progress(row)
            except Exception:  # noqa: BLE001
                progress = {}
        remaining, fraction = model._number(progress.get('remaining_seconds')), model._number(progress.get('fraction'))
        if remaining is not None and remaining < 0:
            remaining = None
        started = row.get('started_at')
        ours = (max(0., estimate - (self.jobs.clock() - started))
                if model._number(estimate) is not None and type(started) in (int, float) else None)
        if remaining is not None and (ours is None or ours <= 0. or (fraction is not None and fraction >= ENGINE_TRUST)):
            return remaining, True
        return (ours, False) if ours is not None else (remaining, remaining is not None)

    def _warmth(self, rows):
        """For the GPU line: a function giving the kind of GPU work that ran just before a moment (None when
        nothing did recently, so nobody knows whether a model is still loaded)."""
        from ..agent.jobs import GPU_ACTIVITY
        # Work that failed or was stopped may never have loaded its model: only what finished or is at work counts.
        started = sorted((r for r in rows if r.get('kind') in GPU_ACTIVITY and type(r.get('started_at')) in (int, float)
                          and (r['status'] == 'succeeded' or r['status'] in model.ACTIVE)),
                         key=lambda r: r['started_at'])

        def before(moment, skip=None):
            for row in reversed(started):
                if row is skip or row['started_at'] > moment:
                    continue
                ended = row.get('finished_at') if row['status'] not in model.ACTIVE else None
                if type(ended) in (int, float) and moment - ended > WARM_SECONDS:
                    return None
                return GPU_ACTIVITY[row['kind']]
            return None
        return before

    def _earlier(self, row, rows):
        """(the job's group, how many succeeded runs of it began since this FreeVideo started and before the job).
        A job that never began (cancelled first) counts as starting now: all of them are before it."""
        group = estimates.shape(row)[0]
        started = row.get('started_at')
        if type(started) not in (int, float):
            started = float('inf')
        return group, sum(1 for other in rows
                          if other is not row and other['status'] == 'succeeded'
                          and type(other.get('started_at')) in (int, float)
                          and self.born <= other['started_at'] < started and estimates.shape(other)[0] == group)

    def _first(self, row, rows):
        """Whether a job that just started is one of the first runs of its group (tasks/estimate.py shape, warming())
        since this FreeVideo started: they load and warm up its model (a picture model took 85, 51, 35, then 21 s),
        so their times say little about the next ones."""
        group, earlier = self._earlier(row, rows)
        return earlier < estimates.warming(group)

    def _warmup(self, row, rows):
        """Its place among the first runs of its group since this FreeVideo started (1 for the very first), or 0."""
        group, earlier = self._earlier(row, rows)
        return earlier + 1 if earlier < estimates.warming(group) else 0

    def lineup(self):
        """Every unfinished job, by line, in the order it takes its turn, with its place and its wait:
        {'gpu': [(row, position, wait_seconds, (estimate_seconds, source))], 'cpu': [...], ...}.

        One pass over the queue, and the numbers view() gives each task: jobs at work first, then the waiting
        ones by tier and place, then the ones set aside (no place, no wait). While the queue is paused nobody
        knows when a waiting job starts, so its wait is None. What is expected of a job is written on it the
        first time it is worked out (row['eta']), and again when it starts."""
        from ..agent.jobs import GPU_ACTIVITY, turn_key
        every = self.jobs.rows()
        estimator = self._estimator(every)
        lines = dict(gpu=[], cpu=[])
        paused = getattr(self.jobs, 'paused', False)
        now = self.jobs.clock()
        notes = []
        for row in every:
            if row['status'] in model.ACTIVE:
                lines.setdefault(self._line(row), []).append(row)   # an executor elsewhere has a line of its own
        before = self._warmth(every)
        ranges = {}
        # Runs of each group since this FreeVideo started, counted on as the line goes (the ones ahead run first).
        ran = {}
        for other in every:
            if (other['status'] == 'succeeded' and type(other.get('started_at')) in (int, float)
                    and other['started_at'] >= self.born):
                group = estimates.shape(other)[0]
                ran[group] = ran.get(group, 0) + 1
        warming = set()

        def warm_up(row):
            """The job's place in its group's warm-up (1 for the first run since start; 0: not warming up, True:
            warming up, place not known); counts it in its group."""
            if row.get('kind') not in GPU_ACTIVITY or (row.get('kind') == 'generate' and not self._local(row)):
                return 0
            group = estimates.shape(row)[0]
            if self._eta(row).get('ran'):
                warm = self._eta(row).get('warmup') or bool(self._eta(row).get('first'))
            else:
                warm = ran.get(group, 0) + 1 if ran.get(group, 0) < estimates.warming(group) else 0
            if warm:
                warming.add(row['id'])
            ran[group] = ran.get(group, 0) + 1
            return warm

        def band(row, cold, estimate):
            if estimate[0] is None or (row.get('kind') == 'generate' and not self._local(row)):
                return None
            value = estimates.spread(estimator, row, planner=self._planner(row), cold=cold)
            return value if value and value[1] > value[0] else None
        for name, rows in lines.items():
            rows.sort(key=turn_key)
            standing = [r for r in rows if r['status'] in ('waiting', 'queued') and not self._aside(r)]
            moving = [r for r in rows if r['status'] not in ('waiting', 'queued')]
            # A waiting job counts everything at work plus what stands before it; a job at work has no place.
            total, known, out = 0., True, []
            low = high = 0.     # the wait as a range, while any job before has one
            spread_any = False
            for row in moving:
                eta = self._eta(row)
                warm = warm_up(row)
                if eta.get('ran'):
                    estimate = self.estimate_with_source(row, estimator=estimator)
                else:
                    # Its first reading at work: what is expected of it from here on, and how it started.
                    kind = GPU_ACTIVITY.get(row.get('kind')) if name == 'gpu' else None
                    earlier = before(row['started_at'], skip=row) if kind and type(row.get('started_at')) in (int, float) else None
                    cold = earlier != kind if earlier is not None else None
                    estimate = self.estimate_with_source(row, cold=cold, estimator=estimator, warming=warm)
                    notes.append((row, dict(ran=True, estimate=estimate[0], source=estimate[1], cold=cold,
                                            planner=row.get('_planner'), first=self._first(row, every),
                                            warmup=self._warmup(row, every))))
                left = self._left(row, estimate)
                known, total = known and left is not None, total + (left or 0.)
                # Its time left as a range: only when the engine gives none and the job has no runs of its own.
                own = band(row, self._eta(row).get('cold'), estimate) if left is not None else None
                lapsed = self.jobs.clock() - row['started_at'] if type(row.get('started_at')) in (int, float) else 0.
                # The engine's own figure, once believed (time_left_from), is one number: no range then.
                engine = own and row['status'] in ('running', 'cancelling') and self.time_left_from(row, estimate[0])[1]
                if own and not engine:
                    own = (max(0., own[0] - lapsed), max(0., own[1] - lapsed))
                    spread_any = True
                    low, high = low + own[0], high + own[1]
                    ranges[row['id']] = (own, None)
                else:
                    low, high = low + (left or 0.), high + (left or 0.)
                out.append((row, None, None, estimate))
            last = None
            if name == 'gpu':
                last = (GPU_ACTIVITY.get(max(moving, key=lambda r: r.get('started_at') or 0.)['kind']) if moving
                        else before(now))
            for index, row in enumerate(standing):
                kind = GPU_ACTIVITY.get(row.get('kind')) if name == 'gpu' else None
                cold = last != kind if last is not None and kind is not None else None
                estimate = self.estimate_with_source(row, cold=cold, estimator=estimator, warming=warm_up(row))
                # A pause holds back what has not been handed over yet; a queued task starts anyway.
                wait = total if known and not (paused and row['status'] == 'waiting') else None
                own = band(row, cold, estimate)
                ranges[row['id']] = (own, (low, high) if wait is not None and spread_any else None)
                if own:
                    spread_any = True
                low, high = low + (own[0] if own else estimate[0] or 0.), high + (own[1] if own else estimate[0] or 0.)
                out.append((row, len(moving) + index, wait, estimate))
                if 'at' not in self._eta(row):
                    notes.append((row, dict(at=now, position=len(moving) + index, wait=wait, estimate=estimate[0],
                                            source=estimate[1], planner=row.get('_planner'))))
                elif self._eta(row).get('ran'):
                    # Back in line after it had started (a picture the GPU had no room for, a restart): it runs
                    # again, and the wait it was first given says nothing any more.
                    notes.append((row, dict(ran=False, disturbed=True)))
                known, total = known and estimate[0] is not None, total + (estimate[0] or 0.)
                last = kind if name == 'gpu' else None
            out.extend((row, None, None, self.estimate_with_source(row, estimator=estimator))
                       for row in rows if self._aside(row))
            lines[name] = out
        self.ranges = ranges
        self.warming = warming
        if notes:
            # Rows change only under the queue's lock (another thread may be saving one).
            with self.jobs.lock:
                for row, note in notes:
                    row['eta'] = dict(self._eta(row), **note)
        return lines

    def placements(self):
        """{job id: (position, wait_seconds, (estimate_seconds, source))} for every unfinished job, from one lineup."""
        return {row['id']: (position, wait, estimate)
                for rows in self.lineup().values() for row, position, wait, estimate in rows}

    def disturb(self, line=None):
        """Something a person did changed when waiting jobs start (a move, a pause, one taken out): the waits
        first given to the jobs of a line (every line when None) no longer count in accuracy()."""
        with self.jobs.lock:
            for row in self.jobs.rows():
                if row['status'] == 'waiting' and 'at' in self._eta(row) and (line is None or self._line(row) == line):
                    row['eta']['disturbed'] = True

    def accuracy(self):
        """How far off this machine's recorded expectations were (tasks/estimate.py accuracy)."""
        return estimates.accuracy(self.jobs.rows())

    def view(self, row, placements=None):
        agent_view = self.jobs.view(row, detail=False)
        active = agent_view['status'] in model.ACTIVE
        if active:
            placements = self.placements() if placements is None else placements
            position, wait, (estimate, source) = placements.get(row['id'], (None, None, (None, None)))
        else:
            position, wait, estimate, source = None, None, None, None
        picture = self._picture(row) if active else None
        return model.view(row, agent_view, position=position,
                          preview=model.preview_state(self._message(row)) if active and not picture else None,
                          wait=wait, estimate=estimate, source=source, held=self._aside(row), picture=picture)

    # Operations ----------------------------------------------------------------------------------------
    def submit(self, document, *, owner):
        """(task, replay). replay is True when the same owner sent this client_id before: same task back."""
        body, client_id = model.to_job(document)
        model.no_local_files(body)
        client = model.owner_client(owner)
        rows, replay = self._call(lambda: self.jobs.submit_request(body, client=client, key=client_id,
                                                                    priority=model.priority(document)))
        return self.view(rows[0]), replay

    def get(self, identity, *, owner):
        return self.view(self._row(identity, owner))

    def list(self, *, owner, active=None, limit=50):
        """Newest first. active=True: unfinished only; False: finished only."""
        rows = sorted(self.jobs.rows(), key=lambda r: r['created_at'], reverse=True)
        rows = [r for r in rows if self._visible(r, owner) and model.task_kind(r) in model.KINDS
                and (active is None or (r['status'] in model.ACTIVE) == active)]
        rows = rows[:max(1, min(200, limit))]
        placements = self.placements() if any(r['status'] in model.ACTIVE for r in rows) else {}
        return [self.view(r, placements) for r in rows]

    def cancel(self, identity, *, owner):
        row = self._row(identity, owner)
        if row['status'] == 'waiting':
            self.disturb(self._line(row))
        return self.view(self._call(lambda: self.jobs.cancel(row['id'], by='user' if owner == 'page' else None)))

    def cancel_many(self, *, owner, canvas=None, ids=None):
        """Cancel every unfinished task this owner can see at once: those of one canvas (the canvas a canvas run
        came from, spec.metadata.canvas.canvas), or those with the given ids, or the whole queue when neither is
        given. -> {cancelled: [id], failed: [{id, code, message}]}.

        The waiting ones go first, all under the job store's lock, so none of them starts in the gap a cancelled
        task leaves (a start only to be stopped loads its model for nothing); then the work in hand, one by one."""
        from ..agent.jobs import JobError, turn_key
        wanted = None if ids is None else set(ids)
        by = 'user' if owner == 'page' else None

        def chosen(row):
            # A task already told to stop (it ends when its work says so) is not named again.
            if row['status'] not in model.ACTIVE or row['status'] == 'cancelling' or stopping(row) \
                    or not self._visible(row, owner):
                return False
            # Every kind the queue lists (music, voices, picture analysis… too), as a single cancel takes any.
            if wanted is not None and row['id'] not in wanted:
                return False
            return canvas is None or canvas_of(row) == canvas

        cancelled, failed = [], []

        def attempt(row):
            try:
                self.jobs.cancel(row['id'], by=by)
                cancelled.append(row['id'])
            except (JobError, KeyError) as error:
                failed.append(dict(id=row['id'], code=getattr(error, 'code', None) or 'not_found',
                                   message=str(getattr(error, 'message', None) or error)))

        with self.jobs.lock:
            rows = [row for row in self.jobs.rows() if chosen(row)]
            waiting = [row for row in rows if row['status'] == 'waiting' and not row.get('_dispatching')]
            for line in {self._line(row) for row in waiting}:
                self.disturb(line)
            for row in sorted(waiting, key=turn_key, reverse=True):   # the last in line first
                attempt(row)
        for row in rows:
            if row['id'] not in cancelled and not any(f['id'] == row['id'] for f in failed):
                attempt(row)
        return dict(cancelled=cancelled, failed=failed)

    def move(self, identity, *, owner, before=None, priority=None):
        """Change a waiting task's place: ahead of task `before` (one this owner can see, in the same line),
        or to the end of its tier, `priority` when given. A device moves only its own tasks."""
        row = self._row(identity, owner)
        if before is not None:
            self._row(before, owner)
        if priority is not None and priority not in model.PRIORITIES:
            raise TaskError('bad_request', 'priority is foreground, background or draft', 'priority')
        moved = self._call(lambda: self.jobs.move(row['id'], before=before, priority=priority, line=self._line))
        self.disturb(self._line(moved))
        return self.view(moved)

    def hold(self, identity, *, owner, held=True):
        """Set a waiting task aside (it keeps its place but takes no turn), or release it. Saved, so it holds
        across a restart. Only a task still waiting for its turn can be set aside; releasing is always allowed."""
        from ..agent.jobs import JobError
        row = self._row(identity, owner)

        def work():
            with self.jobs.lock:
                if held:
                    if row['status'] != 'waiting' or row.get('_dispatching'):
                        raise JobError('not_movable', 'Only a job still waiting for its turn can be set aside')
                    if row.get('held') is not True:
                        self.jobs.touch(row, held=True)
                elif row.get('held') is not None:
                    row.pop('held', None)
                    self.jobs.touch(row)
            return row
        held_row = self._call(work)
        self.disturb(self._line(held_row))
        return self.view(held_row)

    def resume(self, identity, *, owner):
        row = self._row(identity, owner)
        resumed = self._call(lambda: self.jobs.resume(row['id'], client=model.owner_client(owner)))
        return self.view(resumed)

    # Parts of a video made in parts ------------------------------------------------------------------------
    def _chain(self, row):
        runner = self.jobs.port.chain_runner()
        if runner is None or not isinstance(row.get('chain_id'), str):
            return None, None
        try:
            return runner, runner.get(row['chain_id'])
        except KeyError:
            return runner, None

    def parts(self, identity, *, owner):
        """The parts of a video task: [{index, state, text, frames, editable}], index from 1, text the part's own
        words. Empty until the task has started (the parts are planned then) or for a video made in one part."""
        row = self._row(identity, owner)
        _, chain = self._chain(row)
        if chain is None or len(chain['blocks']) < 2:
            return []
        own = chain.get('part_words') or [None] * len(chain['blocks'])
        writing = (chain.get('split') or {}).get('state') in ('pending', 'running')
        return [dict(index=number, state=block['state'], frames=block['inputs'].get('frames'),
                     text=own[number - 1] if own[number - 1] is not None else block['inputs'].get('text'),
                     editable=not writing and block['state'] == 'pending' and block.get('prompt_id') is None)
                for number, block in enumerate(chain['blocks'], 1)]

    def set_part_text(self, identity, number, text, *, owner):
        """Change the words of a part that has not started; the parts as they are now."""
        from ..chain_runner import ChainBusy
        row = self._row(identity, owner)
        runner, chain = self._chain(row)
        if chain is None or len(chain['blocks']) < 2:
            raise TaskError('no_parts', 'This task is not a video in parts, or has not started', status=409)
        if type(number) is not int or not 1 <= number <= len(chain['blocks']):
            raise TaskError('not_found', 'This video has no such part', 'part', status=404)
        try:
            runner.set_text(row['chain_id'], chain['blocks'][number - 1]['id'], text)
        except ChainBusy as error:
            raise TaskError('part_started', str(error), 'part', status=409) from None
        except ValueError as error:
            raise TaskError('bad_request', str(error), '/text') from None
        self.jobs.words_changed(row['chain_id'])
        return self.parts(identity, owner=owner)

    def _preview_report(self, identity, owner):
        row = self._row(identity, owner)
        report = self._message(row).get('report_id') if row['status'] in model.ACTIVE else None
        if not isinstance(report, str) or self.preview_reader is None:
            raise TaskError('not_found', 'This task has no frame preview now', status=404)
        return report

    def _picture_preview(self, identity, owner):
        """(serial, JPEG) of a picture task's newest step picture, None for a task that is not a picture at work."""
        row = self._row(identity, owner)
        if row.get('kind') != 'image' or not row.get('_image') or row['status'] not in model.ACTIVE:
            return None
        try:
            found = self.jobs.port.image.preview_image(row['_image'])
        except Exception:  # noqa: BLE001
            found = None
        if not found:
            raise TaskError('not_found', 'This task has no frame preview now', status=404)
        return found

    async def preview(self, identity, *, owner):
        """The newest frame preview picture (JPEG bytes) of a task being made; TaskError not_found without one."""
        picture = await asyncio.to_thread(self._picture_preview, identity, owner)
        if picture is not None:
            data = picture[1]
            if not data or len(data) > PREVIEW_LIMIT:
                raise TaskError('not_found', 'This task has no frame preview now', status=404)
            return data
        report = await asyncio.to_thread(self._preview_report, identity, owner)
        try:
            data = await self.preview_reader(report)
        except (KeyError, OSError, RuntimeError):
            data = None
        if not data or len(data) > PREVIEW_LIMIT:
            raise TaskError('not_found', 'This task has no frame preview now', status=404)
        return data

    def result(self, identity, *, owner):
        """(path, content type) of a finished task's file; TaskError not_found when it has none."""
        row = self._row(identity, owner)
        kind, result = model.task_kind(row), row.get('result') or {}
        if row['status'] != 'succeeded':
            raise TaskError('not_found', 'This task has no result yet', status=404)
        try:
            if kind in ('video', 'refine', 'upscale', 'export'):
                path = self.jobs.saved_video(result['video']['file'])
            elif kind == 'image':
                path = Path(self.jobs.port.input_path(result['file']))
                if not path.is_file():
                    raise ValueError
            else:
                raise ValueError
        except (KeyError, TypeError, ValueError, OSError):
            raise TaskError('not_found', 'This task has no result file', status=404) from None
        return path, mimetypes.guess_type(path.name)[0] or 'application/octet-stream'

    async def watch(self, identity, *, owner, last=None, interval=.5):
        """Yield (event id, task) each time the task changes, ending after its final state.

        The id is a digest of the task, so a client that reconnects with the last id it saw gets nothing
        until something changes, and never the same state twice."""
        row = await asyncio.to_thread(self._row, identity, owner)
        while True:
            task = await asyncio.to_thread(self.view, row)
            text = json.dumps(task, sort_keys=True, separators=(',', ':'))
            event = hashlib.sha256(text.encode()).hexdigest()[:16]
            if event != last:
                last = event
                yield event, task
            if task['state'] not in model.ACTIVE:
                return
            await asyncio.sleep(interval)
