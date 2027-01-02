"""The acceleration a saved video was made with, to make another the same way.

What a video was made with is kept with it (comfy_library.run_settings, `made`): the level it was asked for with, the pieces, and
`request`, what the engine was told (accel_page.as_request). A level can be changed or deleted since, and the files of a maker can
be gone; the steps alone are then worth nothing, as those of another maker's LoRA make a broken picture without it. So this says
which level makes exactly that today, or that the set itself can be had for this one video, or what of it is not here.

`again()` is the one place for it: Create, the canvas, the assistant and a script ask here.
"""
import logging
import re
from pathlib import Path

ONCE = 'as-'        # an `at` for one video, of no level: "made as that one was"
KINDS = dict(two_pass=bool, base_steps=int, refine_steps=int, upscale_factor=str, step_cache=str, fast_mode=str, attention=str)
MODEL = dict(model=str, model_lora=str, model_sparse=bool)
INSTALLED = '', None      # what a part of an uploaded video is made with (film_names)


def request_of(said):
    """The request that is kept of a video or on a card, without anything else that stands there; None where it is none."""
    if not isinstance(said, dict):
        return None
    kinds = dict(KINDS, **MODEL) if said.get('model') else KINDS
    said = dict(dict(refine_steps=3, upscale_factor='2', step_cache='none', fast_mode='none', attention='', **(dict(model_lora='', model_sparse=False) if kinds is not KINDS else {})), **said)
    if any(type(said.get(name)) is not kind or kind is str and len(said[name]) > 200 for name, kind in kinds.items()) or not 1 <= said['base_steps'] <= 100 \
            or not 0 <= said['refine_steps'] <= 100 or not re.fullmatch(r'[1-4](\.\d{1,2})?', said['upscale_factor']):
        return None
    # A name only a newer version has (a workflow from there): not something this one can make.
    from . import tiers
    from .generation import FAST_MODE_OPTIONS
    if said['step_cache'] != 'none' and not tiers.step_cache_known(said['step_cache']) or said['fast_mode'] not in FAST_MODE_OPTIONS:
        return None
    try:
        tiers.attention(said['attention'])
    except ValueError:
        return None
    rule = said.get('step_rule')
    if rule is not None:
        from .plugin_code import is_name
        if not is_name(rule):
            return None
    return dict({name: said[name] for name in kinds}, **({'step_rule': rule} if rule else {}))


def needs_its_set(request):
    """Whether these steps are not enough to say it: another maker's model, an attention of its own, or a first pass of another count
    than the installation's own LoRA is made for."""
    return bool(request.get('model') or request['attention'] or request.get('step_rule') or request['two_pass'] and request['base_steps'] != 8)


def _same(one, other):
    """Two requests that make the same video; the second pass of one that has none says nothing."""
    def plain(said):
        return {name: value for name, value in said.items() if said['two_pass'] or name not in ('refine_steps', 'upscale_factor')}
    return one is not None and other is not None and plain(one) == plain(other)


def _pieces(data, request, named):
    """The registered pieces the request needs files of: {id: piece}."""
    from .accel_page import _lora
    found = {}
    for identity, piece in data['pieces'].items():
        package = piece.get('package') or {}
        if request.get('model') and (package.get('model') == request['model'] and 'model' in piece['slots'] or request['model_lora'] and _lora(piece) == request['model_lora']) \
                or request['fast_mode'] != 'none' and piece.get('download') == 'fast' or identity in named:
            found[identity] = piece
    return found


def _queue(root):
    """(the installation's download queue, the folder its models are in)"""
    from .comfy_bridge import engine_model_root
    from .model_routes import build
    return build(engine_root=root, base=engine_model_root(environ=dict(FREEVIDEO_HOME=str(root))))


def _missing(root, data, request, kept, queue=None):
    """[{kind, id, name, bytes, can, state}] of what the request needs and is not on this computer. `can`: whether it can be downloaded
    here; `state`: how its download stands; while that goes on, `have`: the bytes that are here, and `row`: its row in the queue. `kept`: the pieces as the video names them, for one that was added with a link and is no
    longer in the list."""
    from . import accel_use
    from .accel_link import local
    from .accel_page import rows_of
    from .model_store import LIVE
    named = {row['id']: row for row in kept if isinstance(row, dict) and isinstance(row.get('id'), str)}
    pieces = _pieces(data, request, named)
    rows, out, machine = rows_of(data, (queue or _queue(root)[0]).table()['models']), [], None
    for identity, piece in pieces.items():
        row, source, kind, more = rows.get(identity), piece.get('source') or {}, piece['slots'][0], {}
        if row is not None:
            if row['state'] == 'ready':
                continue
            size, can, state = row['bytes'] - row['have_bytes'], True, row['state']
            if state in LIVE:
                more = dict(have=row['have_bytes'], row=row['id'])
        else:
            # A maker's file has no row before it is to be used (accel_page.Page._begin). What has neither a row nor an address and is
            # not here can only be named.
            if not request.get('model') or 'package' not in piece and not source:
                continue
            machine = machine or accel_use._record(root)
            if accel_use._installed(machine, request['model'], '' if 'model' in piece['slots'] else request['model_lora']) is not None:
                continue
            size, can, state = source.get('bytes', 0), bool(source) and not local(piece), 'absent'
        out.append(dict(kind=kind, id=identity, name=(piece.get('show') or {}).get('name') or '', bytes=max(0, size), can=can, state=state, **more))
    for identity, row in named.items():
        if identity not in data['pieces'] and identity.startswith('user/'):
            size = row.get('bytes')
            out.append(dict(kind=str(row.get('kind') or 'sampler')[:40], id=identity, name=str(row.get('name') or '')[:80],
                            bytes=size if type(size) is int and size > 0 else 0, can=False, state='absent'))
    # The LoRA of a model that cannot be had here is not worth its download.
    return [dict(row, can=row['can'] and all(other['can'] for other in out if other['kind'] == 'model')) for row in out]


def fetch(root, said, pieces=(), queue=None, wake=None):
    """Download what is missing of a set, where all of it can be had, as the acceleration page does; again() of it after that.
    model_store.ModelError, lora_add.AddError: one of them cannot begin."""
    from . import accel_use, model_downloader
    from .accel_link import Links, loras
    from .accel_page import rows_of
    from .model_store import LIVE
    lacks = again(root, said, pieces)['missing']
    if lacks and all(row['can'] for row in lacks):
        if queue is None:
            queue, base = _queue(root)
            wake = lambda: model_downloader.ensure_running(queue.folder, base)
        data = accel_use._data(accel_use._read(root))
        rows, added = rows_of(data, queue.table()['models']), {row['piece']['id']: row for row in accel_use.added(root) if isinstance(row.get('piece'), dict)}
        links = Links(root, queue, lambda: loras(root))
        for row in lacks:
            if row['id'] not in rows:
                links.start(added.get(row['id']) or dict(piece=data['pieces'][row['id']], public=True, official=True))
        rows = rows_of(data, queue.table()['models'])
        for row in lacks:
            now = rows[row['id']]
            if now['state'] not in (*LIVE, 'ready'):
                queue.act(now['id'], 'install' if 'install' in now['can'] else 'resume')
        wake()
    return again(root, said, pieces)


def _here(root, request):
    """Whether this computer can make a video with this request now. An attention that is named is used or refused, never replaced by
    the engine: a set from a computer with another card."""
    from . import accel_use, tiers
    from .schemes import resolve
    if request['step_cache'] not in ('none', *tiers.STEP_CACHES):
        from .plugin_pieces import there
        if not there(request['step_cache']):
            return False
    if request.get('step_rule'):
        from .plugin_pieces import there
        if not there(request['step_rule']):
            return False
    named = tiers.attention(request['attention'])
    if named:
        data, machine = accel_use._data(accel_use._read(root)), accel_use.machine(root)
        if any(resolve.usable(data, 'attention/' + part, machine) for part in named.split('/')):
            return False
    if request.get('model'):
        return accel_use._fits(request, accel_use._installed(accel_use._record(root), request['model'], request['model_lora']))
    if request['fast_mode'] != 'none':
        from .agent.jobs import fast_files_ready
        return fast_files_ready()
    return True


def again(root, said, pieces=()):
    """{level, at, request, missing} for what is kept of a video: `level`, one that makes exactly this today; without one `at` and
    `request`, for this one video; `missing` first where something has to be downloaded again. All None: it cannot be made here."""
    none = dict(level=None, at=None, request=None, missing=[])
    request = request_of(said)
    if request is None:
        return none
    from . import accel_use, levels
    if not accel_use.shown() and needs_its_set(request):
        return none
    data = accel_use._data(accel_use._read(root))
    missing = _missing(root, data, request, pieces if isinstance(pieces, (list, tuple)) else ())
    row = next((row for row in levels.here(root).listing()['levels'] if row['usable'] and _same(request_of(row['request']), request)), None)
    if row is not None:
        return dict(level=row['id'], at=row['at'], request=row['request'], missing=missing)
    if missing:
        return dict(none, request=request, missing=missing)
    if not _here(root, request):
        return none
    at = ONCE + levels.named('', request)
    levels._remember(at, request)           # what a job is made with is asked for by its `at` (levels.kept)
    return dict(level=None, at=at, request=request, missing=[])


def of_work(output_root, library_id):
    """What is kept of a saved video ({level, own, pieces, request, …}); {} for an older one."""
    from . import project_export
    from .comfy_library import run_settings
    try:
        made = run_settings(project_export.work_folder(output_root, library_id), Path(output_root) / 'FreeVideo').get('made')
    except (project_export.ExportError, OSError, ValueError):
        return {}
    return made if isinstance(made, dict) else {}


def on_card(settings, made):
    """A shot card's settings with the acceleration of the video it is made from, where its steps alone do not say it: as a level that
    the card keeps what it says of (canvas_objects.with_level finds which one that is today, or takes it for this card)."""
    request = request_of(made.get('request')) if isinstance(made, dict) else None
    if settings is None or request is not None and not needs_its_set(request):
        return settings
    from .levels import named
    steps = ('quality', 'sampling', 'base_steps', 'refine_steps', 'step_cache', 'upscale_factor')
    if request is None:
        own = dict(settings, **(settings.get('sampling') or {}))
        if own.get('two_pass', settings.get('pass') != 'off') and own.get('base_steps') not in (None, 8):
            # Two passes of another count were only ever made with a set, and it did not say which: those steps without it are no picture.
            return dict({key: value for key, value in settings.items() if key not in steps}, quality='light')
        return settings
    pieces = [{name: row.get(name) for name in ('kind', 'id', 'name', 'bytes')} for row in made.get('pieces') or () if isinstance(row, dict)]
    name = next((row['name'] for row in pieces if row['kind'] == 'sampler' and isinstance(row['name'], str)), '')
    passes = 'off' if not request['two_pass'] else 'preview' if settings.get('pass') == 'preview' else 'on'
    return dict({key: value for key, value in settings.items() if key not in steps}, level=ONCE + named('', request),
                level_values=dict(request, name=name, pieces=pieces), **{'pass': passes})


def for_card(root, said):
    """The `level` a request names for a card that keeps `said`; None where it cannot be made that way now."""
    request = request_of(said)
    if request is None or not needs_its_set(request):
        return None
    try:
        found = again(root, said, said.get('pieces'))
    except Exception as error:          # noqa: BLE001 - the card is made all the same, as one that names no level
        logging.warning('[FreeVideo] The acceleration of an earlier video could not be read (%s).', type(error).__name__)
        return None
    return None if found['missing'] else found['level'] or found['at']


def _names(machine, model, lora):
    """(model, lora) of a request as it is told apart from another: '' for the installation's own weights, however they are named."""
    from . import chosen_model
    if not model:
        model, lora = chosen_model.usual(machine)
    return '' if not model or model == chosen_model.OWN or chosen_model.is_own(machine, model) else model, lora or ''


def level_names(root, level, said=None):
    """_names() of the videos a quality level makes now; None where it cannot be said. `level`: its id; `said`: what a card keeps of
    one that is not in this computer's list."""
    from . import accel_use, levels
    now = None
    try:
        now = None if level.startswith(ONCE) else levels.numbers(root, level)
    except levels.LevelError:
        pass
    if now is None and not isinstance(said, dict) and level not in levels.BUILT_IN:
        return None
    chosen = now['request'] if now else request_of(said) or {}
    return _names(accel_use._record(root), chosen.get('model') or '', chosen.get('model_lora') or '')


def film_names(root, output_root, video):
    """_names() of a saved video, which a further part of it is made with; None for one whose model is gone: that is said when the
    part is made. INSTALLED for one that was not made here, an uploaded one: the part is made with the installation's own weights."""
    from . import accel_use, comfy_chain, project_export
    from .chosen_model import OWN
    folder, works = Path(video).resolve().parent, (Path(output_root) / 'FreeVideo').resolve()
    # A creation without the record was made here before there was another model.
    if project_export.library_id_of(output_root, video) is None and (works not in folder.parents or not ((folder / 'comfy-request.json').is_file() or comfy_chain.first_part(folder.relative_to(works).as_posix()))):
        return INSTALLED
    names, _, gone, _ = accel_use._made_with(video, output_root)
    machine = accel_use._record(root)
    found = _names(machine, names[0] or OWN, names[1])          # without a name: the installation's own
    # A model as published has no LoRA for the few steps of a further part, which is made with the usual one (accel_use.settle).
    return None if gone or found[0] and not found[1] and found != _names(machine, '', '') else found


def _maker(root, model, lora):
    """The name of the acceleration of _names(), as the list of steps has it; '' where it has none there."""
    from . import accel_use, chosen_model, levels
    from .accel_page import _lora
    if not lora:            # the earlier weights have theirs in them; a model as published has none
        return '' if model or chosen_model.is_own(accel_use._record(root)) else next((row['name'] for row in levels.here(root).rows if row['recommended']), '')
    pieces = accel_use._data(accel_use._read(root))['pieces'].values()
    return next(((piece.get('show') or {}).get('name') or '' for piece in pieces if _lora(piece) == lora and (not model or (piece.get('package') or {}).get('model', model) == model)), '')


def kept_of_film(root, film, chosen):
    """What a further part keeps of its video instead of what the chosen level says (accel_use.settle), both as of `film`() and
    `chosen`(): {of: 'acceleration', name: its maker's, '' where it has none in the list}, or {of: 'installed', name} where it goes on from an uploaded video;
    None where they are the same or it cannot be said. The weights an acceleration brings are not a choice of their own, and are not said."""
    from . import accel_use, chosen_model
    if not accel_use.shown():
        return None
    try:
        one = film()
        other = None if one is None else chosen()
        if one is None or other is None or one == other:
            return None
        if one == INSTALLED:            # made as a request that names no model, with the installation's own weights
            machine = accel_use._record(root)
            model, lora = chosen_model.usual(machine, own=True)
            name = _maker(root, *_names(machine, model or chosen_model.OWN, lora))
            return dict(of='installed', name=name) if name and name != _maker(root, *other) else None
        return dict(of='acceleration', name=_maker(root, *one))
    except Exception as error:          # noqa: BLE001 - it is only said beforehand; the video is made all the same
        logging.warning('[FreeVideo] What a further part keeps of its video could not be read (%s).', type(error).__name__)
        return None


def register_routes(server, web, root):
    """POST /freevideo/accel/v1/again {id: a saved video} or {values, pieces?: what a card keeps of one} -> again(), which writes
    nothing; with `fetch` true what is missing is downloaded first (fetch()). {id, level} -> {keeps}: kept_of_film(), of an uploaded video without the id."""
    import asyncio
    from .levels import HEADER

    @server.routes.post('/freevideo/accel/v1/again')
    async def accel_again(request):
        from .agent import access
        from .agent.jobs import JobError
        from .user_store import StoreError, _read_json, writes_allowed

        def reply(value, status=200):
            return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

        def work(body):
            if 'level' in body:
                from . import host, project_export
                if not isinstance(body.get('id', ''), str) or not isinstance(body['level'], str):
                    raise ValueError('id')
                if 'id' not in body:
                    return dict(keeps=kept_of_film(root(), lambda: INSTALLED, lambda: level_names(root(), body['level'])))
                outputs = host.folders().get_output_directory()
                try:
                    folder = project_export.work_folder(outputs, body['id'])
                except project_export.ExportError:
                    return dict(keeps=None)
                return dict(keeps=kept_of_film(root(), lambda: film_names(root(), outputs, folder / 'video.mp4'), lambda: level_names(root(), body['level'])))
            answer = fetch if body.pop('fetch', None) is True else again
            if 'id' in body:
                from . import host
                if not isinstance(body['id'], str):
                    raise ValueError('id')
                made = of_work(host.folders().get_output_directory(), body['id'])
                return answer(root(), made.get('request'), made.get('pieces'))
            return answer(root(), body.get('values'), body.get('pieces'))
        try:
            access.check(request, local=True, lan=True)
            if request.headers.get(HEADER) != '1' or not writes_allowed(request):
                return reply(dict(error=dict(code='forbidden')), 403)
            body = await _read_json(request, 64 * 1024)
            if not isinstance(body, dict) or not body or not {*body} - {'fetch'} or {*body} not in ({'id', 'level'}, {'level'}) and not {*body} <= {'id', 'fetch'} and not {*body} <= {'values', 'pieces', 'fetch'}:
                return reply(dict(error=dict(code='invalid_request')), 400)
            return reply(await asyncio.to_thread(work, body))
        except JobError:
            return reply(dict(error=dict(code='forbidden')), 403)
        except StoreError as error:
            return reply(dict(error=dict(code=error.code)), error.status)
        except ValueError:
            return reply(dict(error=dict(code='invalid_request')), 400)
        except Exception as error:      # noqa: BLE001 - the page says the video keeps none; what it was is in the log by its kind
            logging.warning('[FreeVideo] The acceleration of an earlier video could not be read (%s).', type(error).__name__)
            return reply(dict(error=dict(code='unavailable')), 503)
