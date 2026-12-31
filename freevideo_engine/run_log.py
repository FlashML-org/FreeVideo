"""The log of one generation as the page shows it, copies it and saves it: what its own processes wrote into its run folder, put
together in the order it was written, without the prompt, folders, names and keys (the diagnostic report's own rules).

A generation is named by the number of its report or by its work in the library, never by a path. A finished video's logs are kept
inside its report once the next one is made (finished_records); a picture has no log, so its report is shown, which says step by step what it
did. Nothing of the service's own log is shown here: that one is about every generation.
"""
import json
import math
import os
from pathlib import Path
import re
import time

from .long_paths import io_path

LIMIT = 2**20                   # of the whole log; what is before that is left out
RECORD_LIMIT = 2 * 2**20
OURS = re.compile(r'(?:generate|video)(?:\.[a-z0-9-]+){0,4}\.log')
MOST = 50                       # rows of the list, at most
LOOKED_AT = 400                 # generations read for it, at most
ENDS = dict(complete='done', reused='done', failed='failed', cancelled='cancelled', starting='running', running='running')
ERROR_CHARS = 8000
LINE_HEAD, LINE_END = 1500, 300  # of a longer line: a whole record printed on one line is in the report, not for reading here
TITLE_CHARS = 80


def _read(path, damaged=None):
    """The object in one of a run's records; {} when it is not there, `damaged` (or {}) when it is there and cannot be read."""
    from .diagnostics import is_link, read_bounded
    if not os.path.lexists(io_path(path)):
        return {}
    damaged = {} if damaged is None else damaged
    if is_link(path):
        return damaged
    try:
        data, cut = read_bounded(path, RECORD_LIMIT)
        value = None if cut else json.loads(data)
    except (OSError, ValueError, RecursionError):
        return damaged
    return value if isinstance(value, dict) else damaged


def files(folder):
    """The logs of a run, the earliest written first: also those of tries that were made up for."""
    from .diagnostics import is_link
    folder, found = io_path(folder), []
    tries = folder / 'video.artifacts' / 'attempts'
    for where in (folder, *(sorted(tries.glob('*')) if not is_link(tries.parent) and not is_link(tries) else ())):
        if is_link(where) or not where.is_dir():
            continue
        for path in where.iterdir():
            if OURS.fullmatch(path.name) and not is_link(path) and path.is_file():
                info = path.stat()
                if info.st_size:
                    found.append((info.st_mtime_ns, path.name, info.st_size, path))
    return [(path, size) for _, _, size, path in sorted(found, key=lambda row: row[:2])]


def _as_shown(text):
    """The lines as a terminal leaves them: a progress line that was written over and over shows its last state."""
    return '\n'.join(line.rstrip('\r').rsplit('\r', 1)[-1].rstrip() for line in text.replace('\r\n', '\n').split('\n'))


def ended(output, state, ours=lambda output: False):
    """How the run ended, 'running' while it is made; None when its record does not say. A record that a power loss or a forced end left
    at 'running' is of an interrupted one: neither this service (`ours`) nor another process makes it."""
    end = ENDS.get(state['status']) if isinstance(state.get('status'), str) else None
    if end == 'running' and not ours(output):
        from .interrupted_runs import _made, _owner_alive
        try:
            written = io_path(output.parent / 'comfy-request.json').stat().st_mtime
        except OSError:
            return None
        if not _owner_alive(state, written):
            return 'done' if _made(output.parent, state) else 'interrupted'
    return end


def _short_lines(text):
    return '\n'.join(line if len(line) <= LINE_HEAD + LINE_END + 40 else
                     '%s … (%d) … %s' % (line[:LINE_HEAD], len(line) - LINE_HEAD - LINE_END, line[-LINE_END:]) for line in text.split('\n'))


def _end(path, size, limit):
    """The last `limit` bytes of a log, begun at a line, and whether something before them is left out."""
    from . import log_tail
    start = max(0, size - limit - log_tail.WINDOW)
    with path.open('rb') as stream:
        stream.seek(start)
        data = stream.read(size - start)
    kept = log_tail.end_of(data, limit, from_middle=start > 0)
    cut = len(kept) < size and (start > 0 or size > limit)
    text = kept.decode('utf-8', errors='replace')
    return (text.split('\n', 1)[1] if cut and '\n' in text else text), cut


def _folder(output, limit):
    """(text, left out) of the logs in one run folder; None without any. OSError when what the person wrote or named for this run is there
    and cannot be read: it could stand in them."""
    from .support_report import learned
    parts, room, cut = [], limit, False
    for path, size in reversed(files(output.parent)):
        if room <= 0:
            cut = True
            break
        text, short = _end(path, size, room)
        room -= size
        cut = cut or short
        if parts and text == parts[-1][1]:       # Windows: a try's log that stayed open is there twice
            continue
        parts.append((path.name, text, short))
    if not parts:
        return None
    request, bridge = _known(output.with_suffix('.request.json')), _known(output.parent / 'comfy-request.json')
    before = request.get('upscaled_preview')
    before = before.get('output') if isinstance(before, dict) else None
    redactor, allowed = learned(output, request, bridge, Path(before) if isinstance(before, str) and Path(before).name else None)
    if not allowed:
        raise OSError('What was written for this video could not be read, so its log is not shown')
    # A prompt of several lines is looked for as it was stored and as it is shown here: it may be printed with other line ends or blanks.
    redactor.prompts.update([_as_shown(prompt).strip() for prompt in redactor.prompts])
    texts = [(name, redactor.begun_inside(_as_shown(text)) if short else _as_shown(text)) for name, text, short in reversed(parts)]
    whole = '\n\n'.join('== %s ==\n%s' % (name, text.strip('\n')) for name, text in texts)
    return _short_lines(redactor.text(whole, engine=True)), cut


def _known(path):
    value = _read(path, damaged=False)
    if value is False:
        raise OSError('A record of this video could not be read, so its log is not shown')
    return value


def _kept(output):
    """The same of a finished video, from its report: the end of each log, cleaned when the report was made."""
    from . import finished_records
    from .diagnostics import read_bounded
    data = finished_records.report(output.parent)
    if data is None:
        try:
            data, cut = read_bounded(output.with_suffix('.debug.json'), finished_records.MOST)
        except (OSError, ValueError):
            return None
    try:
        tails = json.loads(data).get('log_tails')
    except (ValueError, AttributeError):
        return None
    rows = [(name, text) for name, text in (tails or {}).items() if isinstance(text, str) and text.strip()] if isinstance(tails, dict) else []
    names = {'.encoding.log': 0, '.lora.log': 1, '.engine.log': 2}
    rows.sort(key=lambda row: names.get(row[0], 3))
    whole = '\n\n'.join('== %s ==\n%s' % ('video' + name if name.startswith('.') else name, _as_shown(text).strip('\n')) for name, text in rows)
    return (whole, True) if rows else None


def of_video(output, parts=(), limit=LIMIT, ours=lambda output: False, seen=None):
    """What the page shows for the run whose video is (or would have been) `output`; `parts`: of a long video, the videos it was joined from.
    `seen`: the size the page has; while the video is made and nothing was written since, the answer has no text."""
    from . import finished_records
    output = Path(output)
    running = ended(output, _read(output.parent / 'comfy-request.json'), ours) == 'running'
    size = sum(size for _, size in files(output.parent))
    if running and size and seen == size:
        return dict(state='running', truncated=False, size=size)

    def of_one(output, limit):
        made, kept = _folder(output, limit), _kept(output) if finished_records.packed_away(output.parent) or not files(output.parent) else None
        # Of a work whose records were made small only the logs of tries that failed are still in its folder.
        return (made[0] + '\n\n' + kept[0], True) if made and kept else made or kept
    found = of_one(output, limit)
    if found is None and parts:
        several = [(number, of_one(part, limit // len(parts))) for number, part in enumerate(parts, 1)]
        several = [(number, each) for number, each in several if each is not None]
        if several:
            found = '\n\n'.join('==== %d / %d ====\n%s' % (number, len(parts), text) for number, (text, _) in several), any(cut for _, (_, cut) in several)
    if found is not None:
        return dict(state='running' if running else 'text', text=found[0], truncated=found[1], size=size)
    if running:
        return dict(state='running', text='', truncated=False, size=0)
    if not io_path(output.parent).is_dir():
        raise KeyError('Unknown run')
    return dict(state='cleaned' if finished_records.packed_away(output.parent) else 'none')


def of_picture(report):
    """A picture's report as its log: it has the steps, what they took and how it ended."""
    from .diagnostics import Redactor
    text = Redactor().data(json.dumps(report, ensure_ascii=False).encode('utf-8'), '.json').decode('utf-8')
    return dict(state='running' if report.get('outcome') == 'running' else 'text', text=text[-LIMIT:], truncated=len(text) > LIMIT, size=len(text))


def rows(root, tokens, title=lambda identity: None, *, limit=20, unfinished=False, ours=lambda output: False, hidden=(), away=False):
    """The newest generations, newest first. `tokens`: {report number: path below `root`} as it was written, the newest last; `title(identity)`:
    what the library calls one. `hidden`: the works that are the finished parts of a long video, which has a row of its own. `away`: for
    another device, which is told the words of what the library shows it only."""
    found, seen = [], set()
    for token, relative in list(reversed(list(tokens.items())))[:LOOKED_AT]:
        if relative in seen:
            continue
        seen.add(relative)
        output = Path(root) / relative
        state = _read(output.parent / 'comfy-request.json')
        try:
            end = ended(output, state, ours)
        except (OSError, ValueError, TypeError):        # a damaged record: its row alone is missing
            continue
        if end is None or unfinished and end not in ('failed', 'interrupted') or end == 'done' and relative in hidden:
            continue
        try:
            at = io_path(output.parent / 'comfy-request.json').stat().st_mtime
        except OSError:
            continue
        identity = relative[:-len('/video.mp4')] if relative.endswith('/video.mp4') else None
        seconds = state.get('bridge_wall_seconds', state.get('bridge_seconds'))
        row = dict(report=token, work=identity if end == 'done' else None, kind='video', title=_title(title, identity) if end == 'done' or not away else None, end=end,
                   at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at)),
                   seconds=round(seconds, 1) if type(seconds) in (int, float) and math.isfinite(seconds) and seconds >= 0 else None)
        if end == 'failed':
            row['error'] = _error(output, state)
        found.append((at, row))
        if len(found) >= limit:
            break
    return found


def _below(names):
    return {str(name).replace('\\', '/').removeprefix('FreeVideo/') for name in names}


def _title(title, identity):
    try:
        text = title(identity) if identity else None
    except (OSError, ValueError):
        return None
    return ' '.join(text.split())[:TITLE_CHARS] or None if isinstance(text, str) else None


def _error(output, state):
    from .support_report import learned
    text = state.get('error')
    if not isinstance(text, str):
        return ''
    request = _read(output.with_suffix('.request.json'), damaged=False)
    if request is False:
        return ''
    redactor, allowed = learned(output, request, state)
    return redactor.text(text, engine=False)[:ERROR_CHARS] if allowed else ''


def pictures(service, *, limit=20):
    """The pictures that were not made, whose reports are kept over a restart (image_gen.service)."""
    from .diagnostics import Redactor
    found = []
    try:
        folder = io_path(service.failed_folder())
        names = [name for name in os.listdir(folder) if re.fullmatch(r'[0-9a-f]{32}\.json', name)]
        kept = sorted(((folder / name).stat().st_mtime, name) for name in names)
    except (OSError, ValueError):
        return []
    for at, name in reversed(kept[-limit:]):
        report = _read(folder / name)
        if not report:
            continue
        redactor = Redactor()
        redactor.structured(report)        # its prompt, should it stand there
        said = report.get('error')
        said = said if isinstance(said, (str, dict)) else report.get('code')
        text = said if isinstance(said, str) else json.dumps(said, ensure_ascii=False) if said else ''
        found.append((at, dict(report=name[:32], work=None, kind='image', title=None, end='failed', seconds=None,
                               at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at)), error=redactor.text(text)[:ERROR_CHARS])))
    return found


def register(server, reports):
    """The two addresses of the page: comfy_progress registers them beside the report's."""
    import asyncio
    import logging
    from aiohttp import web
    from . import host
    headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}

    def output_root():
        return Path(host.folders().get_output_directory()).resolve()

    def allowed(request):
        from .agent import access
        from .agent.jobs import JobError
        try:
            access.check(request, local=True, lan=True)
        except JobError:
            raise web.HTTPForbidden(text='') from None

    def number(request, key, missing):
        asked = request.query.get(key, '')
        return int(asked) if asked.isascii() and asked.isdigit() and len(asked) < 13 else missing

    def is_away(request):
        from .agent import access
        from .agent.jobs import JobError
        try:
            access.check(request, local=True)
        except JobError:
            return True
        return False

    def ours(output):
        with reports.lock:
            return output.parent.name in {Path(each).parent.name for each in reports.runs.values()}        # however its folder is written

    def read(number, work, seen):
        from .comfy_chain import part_videos
        root = output_root() / 'FreeVideo'
        if work is not None:
            from .comfy_library import _video
            output = _video(root.parent, work)
        else:
            output = reports._lookup(number) if re.fullmatch(r'[0-9a-f]{32}', number or '') else None
            if output is None:
                service = getattr(server, '_freevideo_image_gen', None)
                report = service.report(number) if service is not None else None
                if report is None:
                    raise KeyError('Unknown run')
                return of_picture(report)
        output = Path(output)
        from .diagnostics import is_link
        if is_link(output.parent):
            raise KeyError('Unknown run')
        try:
            identity = output.parent.resolve().relative_to(root).as_posix()
        except ValueError:
            identity = None
        return of_video(output, [root / part / 'video.mp4' for part in part_videos(identity)] if identity else (), ours=ours, seen=seen)

    @server.routes.get('/freevideo/run-log')
    async def run_log(request):
        allowed(request)
        try:
            value = await asyncio.to_thread(read, request.query.get('report'), request.query.get('work'), number(request, 'seen', None))
        except (KeyError, ValueError):
            raise web.HTTPNotFound(text='') from None
        except OSError as error:
            logging.getLogger(__name__).warning('[FreeVideo] The log of a generation could not be read (%s %s).',
                                                type(error).__name__, getattr(error, 'errno', None) or '')
            raise web.HTTPServiceUnavailable(text='') from None
        return web.json_response(value, headers=headers)

    @server.routes.get('/freevideo/run-logs')
    async def run_logs(request):
        allowed(request)
        limit = max(1, min(number(request, 'limit', 20), MOST))
        unfinished, away = request.query.get('unfinished') == '1', is_away(request)

        def collect():
            from .comfy_chain import hidden_outputs
            from .comfy_library import typed_prompt
            from .diagnostics import read_bounded
            root = output_root()

            def title(identity):
                prompt = read_bounded(root / 'FreeVideo' / identity / 'prompt.txt', 65536)[0].decode('utf-8', errors='replace')
                return typed_prompt(root, identity, prompt) or prompt
            found = rows(root / 'FreeVideo', reports.numbers(root / 'FreeVideo'), title, limit=limit, unfinished=unfinished, ours=ours,
                         hidden=_below(hidden_outputs(root)), away=away)
            service = getattr(server, '_freevideo_image_gen', None)
            if service is not None:
                found += pictures(service, limit=limit)
            return [row for _, row in sorted(found, key=lambda row: row[0], reverse=True)[:limit]]
        return web.json_response(dict(items=await asyncio.to_thread(collect)), headers=headers)
