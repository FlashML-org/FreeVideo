"""Transient progress snapshots for reopened ComfyUI tabs; no request inputs."""
from copy import deepcopy
from pathlib import Path, PureWindowsPath
import json
import logging
import os
import re
import threading
import time
import uuid

from . import shared_file
from .progress_timeline import Timeline

# Last parsed report index per path: (file key, tokens by video). Callers must not change the dict.
_TOKENS = {}


class ProgressState:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.stream_id = uuid.uuid4().hex
        self.sequence = 0
        self.rows = {}
        self.timelines = {}
        self.report_timelines = {}
        self.lock = threading.Lock()

    def _record_timeline(self, node, value, message, now, measured=None):
        timeline = self.timelines.get(node)
        try:
            token = message.get('report_id')
            if timeline is None or message.get('new_request'):
                # Node eviction must not reset a report that is still retained.
                timeline = (self.report_timelines.get(token)
                            if not message.get('new_request') and isinstance(token, str) else None)
                if timeline is None:
                    timeline = Timeline(self.clock)
                # Insertion order tracks the age of the node's current run.
                self.timelines.pop(node, None)
                self.timelines[node] = timeline
                while len(self.timelines) > 64:
                    # Bound reports own their receipt independently of this map.
                    self.timelines.pop(next(iter(self.timelines)))
            if timeline.report_id is None and isinstance(token, str) and token:
                timeline.report_id = token
                self.report_timelines[token] = timeline
                while len(self.report_timelines) > 64:
                    expired = self.report_timelines.pop(next(iter(self.report_timelines)))
                    # A node may still point to an old run; discard its receipt too.
                    expired.rows.clear()
                    expired.pending = None
                    expired.state.clear()
                    expired._last_count = None
            if timeline.report_id is not None and timeline.report_id not in self.report_timelines:
                return
            # publish decides when the row was measured (an overlay keeps the previous time).
            timeline.record(value, now, message=message, measured=now if measured is None else measured)
        except Exception:
            # This receipt must never interfere with progress delivery.
            if timeline is not None:
                timeline.errors += 1

    def timeline(self, report_id):
        with self.lock:
            timeline = self.report_timelines.get(report_id)
            if timeline is None:
                return None
            try:
                return timeline.snapshot()
            except Exception:
                timeline.errors += 1
                return None

    def publish(self, node, message):
        # Only presentation fields. In particular, do not retain the prompt,
        # workflow, paths or full resource forecast here.
        keys = ('label', 'detail', 'phase', 'stage', 'timing_phase', 'done', 'total', 'unit', 'low_memory', 'reference_trimmed',
                'sampling_plan', 'bytes_per_second', 'block', 'blocks', 'elapsed_seconds', 'step_elapsed_seconds',
                'estimated_step_seconds', 'remaining_seconds', 'display_fraction',
                'estimated', 'uniform_remaining_steps', 'overall', 'retry', 'warning', 'kernel_cache_note',
                'new_request', 'reset', 'result', 'report_id', 'inner', 'compatibility', 'memory_tight', 'references', 'chain',
                'frame_preview', 'waiting_task', 'route_note', 'pace', 'steps_kept', 'memory_stop')
        value = deepcopy({key: message[key] for key in keys if key in message})
        if message.get('task_id'):
            value.update({key: message[key] for key in ('task_id', 'prompt_id', 'executor_id', 'worker_prompt_id')
                          if key in message})
        if isinstance(message.get('prediction'), dict):
            # The UI only needs a history marker, not the resource forecast.
            value['prediction'] = deepcopy({key: message['prediction'][key]
                                            for key in ('key', 'stage') if key in message['prediction']})
        node = str(node)
        key = (str(message['task_id']), node) if message.get('task_id') else node
        with self.lock:
            now = self.clock()
            old = self.rows.get(key)
            metadata_only = ('compatibility' in value and not value.get('new_request')
                             and not any(key in value for key in ('phase', 'stage', 'timing_phase', 'label', 'reset')))
            # A heartbeat carries a newer estimate, not engine progress (the
            # bridge repeats the last message's fields with a fresh overall).
            heartbeat = isinstance(value.get('overall'), dict) and value['overall'].get('heartbeat') is True
            overall_measured = now
            if old and heartbeat:
                # Replace only overall: the row and its age keep describing the
                # last engine message, so a reopened page still sees a quiet engine.
                value = dict(old['message'], overall=value['overall'], **{key: value[key] for key in ('pace',) if key in value})
                value.pop('new_request', None)
                value.pop('reset', None)
                measured = old['measured']
            elif old and metadata_only:
                # A settings notice is not engine progress. Keep the current
                # activity and its timestamp, including in reopened snapshots.
                value = dict(old['message'], compatibility=value['compatibility'])
                value.pop('new_request', None)
                value.pop('reset', None)
                if isinstance(value.get('overall'), dict) and 'reset' in value['overall']:
                    value['overall'] = {key: item for key, item in value['overall'].items() if key != 'reset'}
                measured, overall_measured = old['measured'], old.get('overall_measured', old['measured'])
            elif old and value.get('warning'):
                # A memory warning must not replace the current sampling step.
                value = dict(old['message'], warning=value['warning'])
                measured, overall_measured = old['measured'], old.get('overall_measured', old['measured'])
            else:
                measured = now
                if message.get('task_id'):
                    age = message.get('age_seconds', 0.)
                    overall_age = message.get('overall_age_seconds', age)
                    if isinstance(age, (int, float)) and age >= 0:
                        measured = now - age
                    if isinstance(overall_age, (int, float)) and overall_age >= 0:
                        overall_measured = now - overall_age
                # The page starts a new request on these too and clears its notes.
                fresh = (value.get('new_request') or (value.get('overall') or {}).get('reset')
                         or (value.get('reset') and not value.get('phase')))
                if old and not fresh and old['message'].get('low_memory'):
                    value.setdefault('low_memory', old['message']['low_memory'])
                if old and not fresh and old['message'].get('compatibility'):
                    value.setdefault('compatibility', old['message']['compatibility'])
                # What sleep did, or a calculation that went wrong, is said until another retry says why it is one.
                note = old['message'].get('route_note') if old else None
                if note and not fresh and not (value.get('phase') == 'recovery' and note.startswith(('slept_', 'numbers_'))):
                    value.setdefault('route_note', note)
                if old and not fresh and 'references' in old['message']:
                    value.setdefault('references', old['message']['references'])
                # What a reopened page needs to tell the preview and the second
                # pass from a first pass, without repeating the whole plan.
                plan = message.get('sampling_plan')
                if isinstance(plan, dict):
                    value['plan_context'] = {key: deepcopy(plan[key]) for key in ('enabled', 'requested', 'preview', 'base_steps', 'refine_steps', 'second')
                                             if key in plan}
                elif old and not fresh and old['message'].get('plan_context'):
                    value.setdefault('plan_context', deepcopy(old['message']['plan_context']))
                if old and not value.get('new_request') and old['message'].get('retry'):
                    value.setdefault('retry', old['message']['retry'])
                if old and not value.get('new_request') and old['message'].get('report_id'):
                    value.setdefault('report_id', old['message']['report_id'])
                if old and not value.get('new_request') and old['message'].get('memory_tight'):
                    value.setdefault('memory_tight', old['message']['memory_tight'])
            tight = value.get('memory_tight')
            if isinstance(tight, dict):
                done, steps = value.get('done'), tight.get('first_pass_steps')
                # Model-loading snapshots have no sampling counters for a reopened page.
                if (value.get('stage') in ('latent_upscale', 'first_pass_reused')
                        or (value.get('retry') or {}).get('reuse_first_pass') is True
                        or value.get('phase') in ('decode', 'complete')
                        or (value.get('phase') == 'sampling' and isinstance(done, (int, float))
                            and isinstance(steps, (int, float)) and steps > 0 and done >= steps)):
                    value['memory_tight'] = dict(tight, first_pass_ended=True)
            self._record_timeline(key, value, message, now, measured)
            self.sequence += 1
            value.update(node=node, stream_id=self.stream_id, sequence=self.sequence)
            self.rows[key] = {'message': value, 'measured': measured, 'overall_measured': overall_measured}
            while len(self.rows) > 32:
                oldest = min(self.rows, key=lambda key: self.rows[key]['message']['sequence'])
                del self.rows[oldest]
            return self._aged(value, now, measured, overall_measured)

    @staticmethod
    def _aged(message, now, measured, overall_measured):
        # age_seconds: since the last engine message; overall_age_seconds: since
        # the estimate in `overall` (a heartbeat refreshes only that one).
        return dict(message, age_seconds=max(0., now - measured), overall_age_seconds=max(0., now - overall_measured))

    def snapshot(self, exists=None):
        """The last message of each node, aged. With `exists` (a saved video's path -> whether its file is still there),
        a finished run whose saved video is gone (its file deleted outside FreeVideo) is dropped first, so a reopened
        page is not handed a creation that no longer exists."""
        if exists is not None:
            with self.lock:
                named = {key: video for key, video in ((key, _saved_result(row['message'])) for key, row in self.rows.items()) if video}
            gone = {key for key, video in named.items() if not _exists(exists, video)}
            if gone:
                with self.lock:
                    for key in gone:
                        if key in self.rows and _saved_result(self.rows[key]['message']) == named[key]:
                            del self.rows[key]
        with self.lock:
            now = self.clock()
            return [self._aged(deepcopy(row['message']), now, row['measured'], row.get('overall_measured', row['measured']))
                    for row in self.rows.values()]

    def forget_runs(self, runs):
        """Creations deleted in FreeVideo: the finished run that made one of them leaves the snapshot (a reopened page
        would show it on the stage again until the engine restarts). Returns how many messages went."""
        runs = {run for run in runs if isinstance(run, str) and SAVED_RUN.fullmatch(run)}
        if not runs:
            return 0
        with self.lock:
            gone = [key for key, row in self.rows.items() if _run_of(_saved_result(row['message'])) in runs]
            for key in gone:
                del self.rows[key]
            return len(gone)


SAVED_VIDEO = re.compile(r'FreeVideo/\d{4}-\d{2}-\d{2}/([0-9a-f]{32})/video\.mp4')
SAVED_RUN = re.compile(r'[0-9a-f]{32}')


def _saved_result(message):
    """The saved creation a finished run's message names as its result (FreeVideo/<date>/<run>/video.mp4), or None."""
    result = message.get('result')
    video = result.get('video') if isinstance(result, dict) else None
    return video if isinstance(video, str) and SAVED_VIDEO.fullmatch(video) else None


def _run_of(video):
    return SAVED_VIDEO.fullmatch(video).group(1) if video else None


def _exists(exists, video):
    try:
        return bool(exists(video))
    except Exception:
        return True  # when it cannot be told, the message stays as it was


STATE = ProgressState()


class ReportDownloads:
    """Only server-registered runs are readable; clients never supply a path."""
    def __init__(self):
        self.runs = {}
        self.roots = set()
        self.dispatches = {}
        self.lock = threading.Lock()
        # One writer of report-ids.json at a time: a run being noted and a deleted work being forgotten.
        self.index_lock = threading.Lock()

    def register(self, output):
        token = uuid.uuid4().hex
        dispatch = None
        try:
            from . import host
            from .comfy_chain import execution_dispatch, deepcopy_dispatch
            context = execution_dispatch(host.server())
            if context is not None:
                dispatch = deepcopy_dispatch(context)
                dispatch['worker_prompt_id'] = host.server().last_prompt_id
        except (ImportError, AttributeError):
            pass
        with self.lock:
            self.runs[token] = Path(output)
            if dispatch is not None:
                self.dispatches[token] = dispatch
            while len(self.runs) > 64:
                expired = next(iter(self.runs))
                del self.runs[expired]
                self.dispatches.pop(expired, None)
        self._remember(token, Path(output))
        return token

    def number(self, output):
        """The number a finished run's report is read by, a new one when its own went out of the index (the newest 256 stay in
        it); None when the run left no record to make a report of, or the number cannot be kept. OSError while another program
        holds the index: it may well have a number. A new one goes to the index alone: ``runs`` is what this service ran, and
        its last is the latest generation (feedback.collect)."""
        output = Path(output)
        index = self._index(output)
        if index is None or not output.with_suffix('.request.json').is_file():
            return None
        root = index.parent.parent
        relative = output.relative_to(root).as_posix()
        self.roots.add(root)

        def kept():
            try:
                rows = json.loads(shared_file.read_text(index))
            except (FileNotFoundError, ValueError):
                return None
            return self._tokens(rows).get(relative)
        found = kept()
        if found is None:
            self._remember(uuid.uuid4().hex, output)
            found = kept()
        return found

    def _lookup(self, token):
        with self.lock:
            output = self.runs.get(token)
        if output is None and isinstance(token, str) and len(token) == 32 and token.isalnum():
            output = self._recall(token)
        return output

    @staticmethod
    def _index(output):
        # The run folder is <output>/FreeVideo/<date>/<run>; any other layout is not persisted.
        root = output.parent.parent.parent
        return (root / '.agent' / 'report-ids.json') if root.name == 'FreeVideo' else None

    def _remember(self, token, output):
        """Keep the token readable after the service restarts: a failed run's report is otherwise unreachable."""
        index = self._index(output)
        if index is None:
            return
        try:
            with self.index_lock:
                try:
                    rows = json.loads(shared_file.read_text(index))
                except (FileNotFoundError, ValueError):
                    rows = {}       # one that is there and cannot be read is not written over
                rows = {key: value for key, value in (rows if isinstance(rows, dict) else {}).items()
                        if isinstance(value, str)}
                self.roots.add(index.parent.parent)
                rows[token] = output.relative_to(index.parent.parent).as_posix()
                rows = self._newest(index.parent.parent, rows)
                index.parent.mkdir(parents=True, exist_ok=True)
                self._write_index(index, rows)
        except Exception:
            pass  # Reports stay readable in this process; the index is only a convenience.

    @staticmethod
    def _inside(relative):
        """Whether a row of the index names something below the works' folder: only then is it looked at on the disk.
        Read as Windows reads it, everywhere: '//host' and 'C:a' lead elsewhere there though they are not absolute."""
        if not isinstance(relative, str) or not relative:
            return False
        path = PureWindowsPath(relative)
        return not path.drive and not path.root and '..' not in path.parts

    @classmethod
    def _newest(cls, root, rows, newest=256, unmade=1024):
        """The numbers that stay: the ``newest`` ones, and of the older ones those of a run whose folder is there without a
        video. Such a run has nothing but its report, so videos made later never push it out; it goes with its folder
        (comfy_library.FAILED_KEEP), or past ``unmade`` of them."""
        if len(rows) <= newest:
            return rows

        def alone(relative):
            video = root / relative
            return cls._inside(relative) and not os.path.lexists(video) and video.parent.is_dir()
        tokens = list(rows)
        older = [token for token in tokens[:-newest] if alone(rows[token])]
        return {token: rows[token] for token in older[-unmade:] + tokens[-newest:]}

    @staticmethod
    def _write_index(index, rows):
        temporary = index.with_name('report-ids.%s.tmp' % uuid.uuid4().hex)
        temporary.write_text(json.dumps(rows), 'utf-8')
        shared_file.replace(temporary, index)

    def forget(self, root, runs=None, held=()):
        """A work deleted for good leaves no report number behind: drop the numbers of the given run folders (by
        name) from this process and from <root>/.agent/report-ids.json. With runs=None (at start-up), drop the rows
        whose run folder no longer exists, which deletions of an earlier version left, except those of the run names in
        ``held`` (Recently deleted, which may bring them back). A damaged index
        is removed: it is only a convenience, and what it holds can no longer be checked. One that another program holds stays."""
        root = Path(root)
        names = None if runs is None else {run for run in runs if isinstance(run, str) and run}
        if names is not None and not names:
            return
        with self.lock:
            for token in [token for token, output in self.runs.items() if names is not None and Path(output).parent.name in names]:
                del self.runs[token]
                self.dispatches.pop(token, None)
        index = root / '.agent' / 'report-ids.json'
        with self.index_lock:
            try:
                rows = json.loads(shared_file.read_text(index))
            except FileNotFoundError:
                return
            except ValueError:
                rows = None
            except OSError:
                logging.getLogger(__name__).warning('[FreeVideo] Could not read the report index after a deletion.')
                return
            try:
                if not isinstance(rows, dict):
                    index.unlink()
                    return

                def keep(relative):
                    if not self._inside(relative):
                        return False
                    path = Path(relative)
                    if names is not None:
                        return not names.intersection(path.parts[:-1])
                    return (root / path).parent.is_dir() or path.parent.name in held
                kept = {token: relative for token, relative in rows.items() if keep(relative)}
                if kept == rows:
                    return
                if kept:
                    self._write_index(index, kept)
                else:
                    index.unlink()
            except OSError:
                logging.getLogger(__name__).warning('[FreeVideo] Could not update the report index after a deletion.')

    @staticmethod
    def numbers(root):
        """{number: path below `root`} of the runs that can be read, in the order they began."""
        try:
            rows = json.loads(shared_file.read_text(Path(root) / '.agent' / 'report-ids.json'))
        except (OSError, ValueError):
            return {}
        return {token: relative for relative, token in ReportDownloads._tokens(rows).items() if ReportDownloads._inside(relative)}

    @staticmethod
    def tokens(output_directory):
        """Report token of each saved video, keyed by its path below <output>/FreeVideo; the newest run wins."""
        index = Path(output_directory) / 'FreeVideo' / '.agent' / 'report-ids.json'
        try:
            stat = index.stat()
            key = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
            kept = _TOKENS.get(index)
            if kept is not None and kept[0] == key:
                return kept[1]
            rows = json.loads(shared_file.read_text(index))
        except (OSError, ValueError):
            _TOKENS.pop(index, None)
            return {}
        found = ReportDownloads._tokens(rows)
        _TOKENS[index] = (key, found)
        return found

    @staticmethod
    def _tokens(rows):
        found = {}
        for token, relative in (rows.items() if isinstance(rows, dict) else ()):
            if isinstance(token, str) and len(token) == 32 and token.isalnum() and isinstance(relative, str):
                found[relative] = token
        return found

    def _recall(self, token):
        """The registered output of an earlier service, from the index beside its runs."""
        for root in self.roots:
            try:
                rows = json.loads((root / '.agent' / 'report-ids.json').read_text('utf-8'))
                relative = rows.get(token) if isinstance(rows, dict) else None
                if self._inside(relative):
                    return root / relative
            except (OSError, ValueError):
                continue
        return None

    def snapshot(self, token):
        with self.lock:
            restarted = token not in self.runs
        output = self._lookup(token)
        if output is None:
            raise KeyError('Unknown report')
        from .support_report import write
        from .diagnostics import is_link
        from .report_later import wait
        wait(output)
        target = output.with_suffix('.live.debug.json')
        if is_link(output.parent) or target.is_symlink() or target.exists() and is_link(target):
            raise KeyError('Report unavailable')
        from . import finished_records
        data = None if output.with_suffix('.debug.json').exists() else finished_records.report(output.parent)
        if data is None:
            path = write(output, live=True, restarted=restarted)
            if path is None:
                raise RuntimeError('Report not available yet')
            data = path.read_bytes()
            if finished_records.packed_away(output.parent):
                path.unlink(missing_ok=True)
        with self.lock:
            dispatch = deepcopy(self.dispatches.get(token))
        if dispatch is not None:
            import json
            report = json.loads(data)
            report['freevideo_dispatch'] = dispatch
            data = json.dumps(report, ensure_ascii=False).encode('utf-8')
        from .plugin_code import unnamed
        return unnamed(data)


    def goes_on(self, token):
        """Whether a registered run that stopped would be gone on with if its request were sent again now."""
        from .diagnostics import is_link
        from .stopped_run import goes_on
        output = self._lookup(token)
        if output is None or is_link(output.parent):
            return False
        # <output folder>/FreeVideo/<day>/<run>/video.mp4
        return goes_on(output.parents[3], output.parent)

    def preview(self, token):
        """The newest frame preview picture of a registered run, or KeyError."""
        from .frame_preview import FILE
        from .diagnostics import is_link
        output = self._lookup(token)
        if output is None:
            raise KeyError('Unknown run')
        path = output.parent / FILE
        if is_link(output.parent) or path.is_symlink() or not path.is_file():
            raise KeyError('No preview')
        with path.open('rb') as stream:
            data = stream.read(2 * 1024 * 1024 + 1)
        if not data or len(data) > 2 * 1024 * 1024:
            raise KeyError('No preview')
        return data


REPORTS = ReportDownloads()


def progress_timeline(output):
    """Resolve only registered outputs, without retaining paths in receipts."""
    output = Path(output)
    with REPORTS.lock:
        token = next((token for token, path in reversed(REPORTS.runs.items())
                      if path == output), None)
    return STATE.timeline(token) if token is not None else None


def publish(server, node, message):
    try:
        from .comfy_chain import execution_dispatch
        dispatch = execution_dispatch(server)
        if dispatch is not None:
            message = dict(message, task_id=dispatch['task_id'], prompt_id=server.last_prompt_id,
                           executor_id=dispatch['executor_id'])
    except (AttributeError, KeyError):
        pass
    try:
        from .comfy_chain import RUNNER
        chain = RUNNER.progress(node, message) if RUNNER is not None else None
        if chain is not None:
            message = dict(message, chain=chain)
    except Exception:
        pass  # Background scheduling must never interrupt ordinary progress.
    value = STATE.publish(node, message)
    if server is not None:
        # Progress belongs to the running node, not to the tab that queued it.
        server.send_sync('freevideo_progress', value)
    return value


def own_queue(server):
    """The page service's queue (engine_prompt.HostQueue), which cancels and moves runs itself; None before it is made."""
    queue = getattr(server, 'prompt_queue', None)
    return queue if hasattr(queue, 'cancel') and hasattr(queue, 'move_first') else None


def preview_style():
    """How the preview while generating is shown (see preview_style.py); the default auto when unreadable."""
    try:
        from .comfy_bridge import installation_root
        from .preview_style import read
        return read(installation_root())
    except Exception:
        return dict(style='auto', chosen=False)


def register():
    import asyncio
    from aiohttp import web
    from . import host
    server = host.server()
    if server is None or getattr(server, '_freevideo_progress', False):
        return
    # The async control entrypoint owns pool construction and shutdown.
    server._freevideo_progress = True
    try:
        from . import host
        folder_paths = host.folders()
        REPORTS.roots.add(Path(folder_paths.get_output_directory()).resolve() / 'FreeVideo')
    except Exception:
        pass  # Without it only runs of this process (and their index folders) are found.
    report_lock = asyncio.Lock()
    from .paths import data_root
    from .project_open import add_routes as project_file_routes
    project_file_routes(server.routes, data_root)
    from .report_file import add_routes as report_file_routes
    report_file_routes(server.routes, data_root)

    @server.routes.get('/freevideo/report/{report_id}')
    async def report(request):
        async with report_lock:
            try:
                data = await asyncio.to_thread(REPORTS.snapshot, request.match_info['report_id'])
            except KeyError:
                raise web.HTTPNotFound(text='Report unavailable') from None
            except (OSError, RuntimeError) as error:
                # The page says only that the report is not ready: why is kept in the log (no path, no text of the error's).
                logging.getLogger(__name__).warning('[FreeVideo] The diagnostic report could not be read (%s %s).',
                                                    type(error).__name__, getattr(error, 'errno', None) or '')
                raise web.HTTPServiceUnavailable(text='Report not ready; try again') from None
        return web.Response(body=data, content_type='application/json', headers={
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
            'Content-Disposition': 'attachment; filename="FreeVideo-report-%s.json"' % time.strftime('%Y%m%d-%H%M%S')})

    @server.routes.get('/freevideo/engine-log')
    async def engine_log_excerpt(request):
        # The log's lines for a report the page makes (engine_log): to a page on this computer only, as the launcher's export.
        from .agent import access
        from .agent.jobs import JobError
        try:
            access.check(request, local=True)
        except JobError:
            raise web.HTTPForbidden(text='') from None
        upto = request.query.get('upto', '')
        from . import engine_log
        value = await asyncio.to_thread(engine_log.excerpt, int(upto) if upto.isdigit() and len(upto) < 16 else None)
        if value is None:
            raise web.HTTPNotFound(text='')
        return web.json_response(value, headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    from . import run_log
    run_log.register(server, REPORTS)

    @server.routes.get('/freevideo/frame-preview/{report_id}')
    async def frame_preview(request):
        try:
            data = await asyncio.to_thread(REPORTS.preview, request.match_info['report_id'])
        except (KeyError, OSError):
            raise web.HTTPNotFound(text='') from None
        return web.Response(body=data, content_type='image/jpeg', headers={
            'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @server.routes.get('/freevideo/goes-on/{report_id}')
    async def goes_on(request):
        value = await asyncio.to_thread(REPORTS.goes_on, request.match_info['report_id'])
        return web.json_response(dict(goes_on=value), headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @server.routes.get('/freevideo/feedback-info')
    async def feedback_info(request):
        from . import feedback
        info = await asyncio.to_thread(feedback.collect, request.query.get('report_id'),
                                       request.query.get('failure') == '1', request.query.get('about') == 'run')
        return web.json_response(info, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/stems-support')
    async def stems_support(request):
        # The editor page asks once whether to offer sound separation; the agent feature list needs a token the page never holds.
        def offered():
            from .agent.editor_runtime import available
            from .agent.routes import stems_supported
            from .comfy_bridge import installation
            try:
                return bool(available() and stems_supported(installation()[1]))
            except (OSError, ValueError):
                return False
        # Separating runs on the page session, which only a page opened on this computer can hold. A page opened from
        # another address or device keeps the entries, and is told at the press where to open FreeVideo instead.
        from .agent import access
        from .agent.jobs import JobError
        answer = {'available': await asyncio.to_thread(offered)}
        try:
            access.check(request, local=True)
        except JobError as refused:
            # The refusal in its fixed words (local_only, or origin_forbidden with port, origin or name and the port FreeVideo
            # answers on), so the press says the same next step a refused page session would.
            answer.update(reason='not_local', refusal=dict(code=refused.code, details=refused.details.get('details') or []))
        return web.json_response(answer, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/progress')
    async def progress(request):
        # The phone page reads the preview style from the same poll that carries the pictures.
        style = preview_style()
        # Without a host (no output folder to look in) nothing is dropped: every message stays as it was.
        try:
            output = Path(host.folders().get_output_directory())
        except ImportError:
            output = None
        snapshot = await asyncio.to_thread(STATE.snapshot, None if output is None else lambda video: (output / video).is_file())
        return web.json_response({'progress': snapshot, 'preview_style': style['style'], 'preview_chosen': style['chosen']},
                                 headers={'Cache-Control': 'no-store'})

    # Videos cut off before this moment are listed as interrupted by the first read of the job list.
    started = time.time()

    @server.routes.get('/freevideo/jobs')
    async def jobs(request):
        from . import interrupted_runs, jobs_view, jobs_journal
        from . import host
        folder_paths = host.folders()
        from pathlib import Path
        def collect():
            queue = server.prompt_queue  # None only on the page service without its prompt routes: nothing waits
            running, pending = queue.get_current_queue() if queue is not None else ([], [])
            try:
                interrupted_runs.once(Path(folder_paths.get_output_directory()), started)
                finished = jobs_journal.read(root=Path(folder_paths.get_output_directory()))
            except Exception:
                finished = []
            return jobs_view.build(running, pending, STATE.snapshot(), finished)
        try:
            rows = await asyncio.to_thread(collect)
        except Exception:
            logging.getLogger(__name__).warning('The job list could not be built.', exc_info=True)
            rows = []
        return web.json_response({'stream_id': STATE.stream_id, 'sequence': STATE.sequence, 'jobs': rows},
                                 headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/preview-style')
    async def preview_style_route(request):
        return web.json_response(preview_style(), headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/output-settings')
    async def output_settings_route(request):
        try:
            from .comfy_bridge import installation_root
            from .output_settings import available, read
            value = dict(read(installation_root()), available=await asyncio.to_thread(available))
        except Exception:
            value = dict(ten_bit=False, image_copy=True, available=False)
        return web.json_response(value, headers={'Cache-Control': 'no-store'})

    @server.routes.post('/freevideo/cancel')
    async def cancel(request):
        value = await request.json()
        prompt_id, node_id = value.get('prompt_id'), value.get('node_id')
        if not isinstance(prompt_id, str) or not prompt_id or not isinstance(node_id, str):
            return web.json_response({'error': 'A request and node ID are required'}, status=400)
        queue = own_queue(server)
        return web.json_response({'status': queue.cancel(prompt_id, node_id) if queue is not None else 'finished'})

    @server.routes.post('/freevideo/queue/first')
    async def queue_first(request):
        value = await request.json()
        prompt_id, node_id = value.get('prompt_id'), value.get('node_id')
        if not isinstance(prompt_id, str) or not prompt_id or not isinstance(node_id, str):
            return web.json_response({'error': 'A request and node ID are required'}, status=400)
        from . import comfy_chain
        runner = comfy_chain.RUNNER
        queue = own_queue(server)
        if queue is None:
            return web.json_response({'status': 'finished'})
        return web.json_response({'status': queue.move_first(prompt_id, node_id,
            runner.owns if runner is not None else (lambda prompt_id: False))})
