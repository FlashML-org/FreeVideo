"""The acceleration one video was chosen with and the one it was made with, for its report and for its record in the works.

`begin` notes what was chosen as the video starts, `finish` what it was really made with once it ended, from the command and
the engine's own records; `clean` is what a report takes of that, and `made` what the page of a work shows. Only what the records
say is said: a difference whose reason they do not hold has none. Pieces are written by accel_report.stack alone, so no name a person
gave is in anything a report reads; the id of a level of one's own is kept in a file a report does not take.
"""
import json
import logging
import re
import sys
from pathlib import Path

from . import accel_report
from .accel_link import STEPS_FROM

FILE = 'accel-switches.json'        # in the installation: what the last videos were made with, where that changed
LEVEL_FILE = 'video.accel-level.json'     # beside a video: the level and the request it was made with, for the page alone; not packed into a report
KEPT = 5
WHYS = ('graphics_memory', 'piece_missing', 'kernel_not_built', 'failed_twice', 'set_failed', 'continues_other_model', 'piece_failed',
        'plugin_off', 'plugin_removed', 'piece_given_up', 'piece_left_out')
FAILURES = re.compile(r'[a-z_]{1,32}\Z')
# The places of a stack in which what was chosen and what was used are compared.
SLOTS = ('model', 'precision', 'sampler', 'attention_global', 'attention_window', 'step_cache', 'attention_view', 'step_rule')
PRECISIONS = {'int8': 'precision/int8', 'native-fp8': 'precision/fp8', 'fp8': 'precision/fp8', 'bf16-weight-only': 'precision/bf16', 'bf16': 'precision/bf16'}
ATTENTIONS = ('sage2', 'cudnn', 'torch-flash', 'fa2', 'fa4', 'dense')
BUILT = ('light', 'medium', 'high', 'max', 'fast')


def _map(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def on():
    from . import accel_use
    return sys.platform != 'darwin' and accel_use.shown()


def _pieces_there(kept):
    """The pieces there are, with those a person added, also where no model can take them now: a level may still name one."""
    from . import accel_link, accel_use
    data = accel_use._data(kept)
    return dict(data, pieces=dict(data['pieces'], **accel_link.readable(data, kept.get('added'))))


def _data(root):
    from . import accel_sets
    return _pieces_there(accel_sets.Sets(root).read())


# ---- what was chosen -----------------------------------------------------------------------------------------------
def _chosen(root, level, at):
    """(what a report may say of the level a request names, that level's own id or None); (None, None) where it names none, or
    the one it was queued with is another by now."""
    from . import accel_sets, levels
    kept = levels._read(accel_sets.Sets(root))
    stack = name = identity = None
    wanted = level if level in BUILT else None
    if at or wanted:
        found = levels.here(root)
        for row in kept['sets']:
            if at and levels.named(row['uid'], row['stack']) == at:
                stack, name, identity = row['stack'], 'own', row['uid']
        for builtin in () if stack else BUILT:
            made = found.built_in(kept, builtin) if at or builtin == wanted else None
            if made and (at and levels.named(builtin, made[0]) == at or not at and builtin == wanted):
                stack, name, identity = made[0], builtin, builtin
        using = kept.get('using')
        if stack is None and using and at and using.get('at') == at:
            stack = using['stack']
    if stack is None:
        return None, None
    data = _data(root)
    return dict(**({'level': name} if name else {}), **accel_report.stack(data, stack)), identity


def request(*, two_pass, base_steps, refine_steps, upscale_factor, step_cache, fast_mode, attention, model, model_lora, model_sparse, step_rule=None):
    """What a video was asked with, as accel_page.as_request writes a set, from what the engine received and before it chose anything."""
    from .chosen_model import OWN
    out = dict(two_pass=bool(two_pass), base_steps=base_steps, refine_steps=refine_steps, upscale_factor='%g' % upscale_factor,
               step_cache=step_cache or 'none', fast_mode=fast_mode or 'none', attention=attention or '')
    if model and model != OWN:
        out.update(model=model, model_lora=model_lora or '', model_sparse=model_sparse is not False)
    if step_rule:
        out['step_rule'] = step_rule
    return out


def begin(root, run, chosen, previous=None, before=None, request=None, not_used=None):
    """What goes into the request's record as `accel`; None where there is no page or nothing could be read. `chosen`: (the level the
    request names, `at`). `previous`: the folder of the preview this goes on from, and `before` its record: it keeps what that had.
    `request`: what this one was asked with (request()), kept for the page of the work. `not_used`: {name, why} of an acceleration that was chosen and is not used;
    its name, which a person may have given, stays in that file, and the record has the reason alone."""
    if not on():
        return None
    try:
        from .monitoring import save
        if previous is not None:
            said = _map(_map(before).get('chosen'))
            try:
                kept = json.loads((Path(previous) / LEVEL_FILE).read_text(encoding='utf-8'))
                save(Path(run) / LEVEL_FILE, kept, plain_paths=False)
            except (OSError, ValueError):
                pass
            return dict(chosen=said) if said else {}
        level, at = chosen or (None, '')
        left = dict(not_used=not_used) if not_used else {}
        reason = dict(not_used=not_used['why']) if not_used else {}
        save(Path(run) / LEVEL_FILE, dict(id=None, at=at or '', request=request, **left), plain_paths=False)
        said, identity = _chosen(root, level, at)
        if said is None:
            return reason
        save(Path(run) / LEVEL_FILE, dict(id=identity, at=at or '', request=request, **left), plain_paths=False)
        return dict(chosen=said, **reason)
    except Exception as error:      # noqa: BLE001 - the video is made all the same
        logging.warning('[FreeVideo] The chosen acceleration could not be noted for the report (%s).', type(error).__name__)
        return None


# ---- what it was made with -------------------------------------------------------------------------------------------
def _argument(command, flag):
    return command[command.index(flag) + 1] if flag in command[:-1] else None


def _sampler(data, command, model, lora):
    """The sampler piece of these weights and this LoRA; None where it cannot be told."""
    from . import accel_link
    if '--fast-mode' in command:
        return 'sampler/pi-h3'
    if not model:
        return 'sampler/turbo'
    if not lora:
        plain = 'sampler/%s-plain' % model
        return plain if plain in data['pieces'] else None
    for identity, piece in data['pieces'].items():
        if 'sampler' not in piece.get('slots', ()):
            continue
        package = piece.get('package') or {}
        if (package.get('model'), package.get('name')) == (model, lora) or 'source' in piece and accel_link.row_id(piece) == lora:
            return identity
    return None


def used_stack(data, command, engine, model='', lora=''):
    """[{slot, id, params?}] of what a video was made with, from its command and the engine's record; a place nothing is known of is left out."""
    engine, out = _map(engine), []

    def put(slot, identity, **more):
        if identity in data['pieces']:
            out.append(dict(slot=slot, id=identity, **more))

    def own(kind, name):
        """This model's own piece of that name where it has one, else the one for all."""
        mine = '%s/%s-%s' % (kind, model, name)
        return mine if model and mine in data['pieces'] else '%s/%s' % (kind, name)
    spec = data['specs'].get(model)
    windowless = spec is not None and not any(slot['id'] == 'attention_window' for slot in spec['slots'])
    put('model', 'model/' + model if model else 'model/vdn')
    two = '--no-two-pass' not in command
    params = dict(steps=int(_argument(command, '--base-steps') or 8), two_pass=two)
    if two:
        params.update(refine_steps=int(_argument(command, '--refine-steps') or 3), upscale=float(_argument(command, '--upscale-factor') or 2))
    sampler = _sampler(data, command, model, lora)
    if sampler:
        out.append(dict(slot='sampler', id=sampler, params=params))      # an added one is not one of `pieces` until it is read
    config = _map(engine.get('config'))
    precision = PRECISIONS.get(config.get('linear_compute')) or PRECISIONS.get(config.get('precision'))
    if precision:
        put('precision', own('precision', 'int8') if precision == 'precision/int8' else precision)
    passes = [_map(row) for row in _list(engine.get('sampling_passes'))] or ([engine] if config else [])
    names = str(_map(passes[0].get('compute_configuration') if passes else None).get('attention') or config.get('attention') or '').split('/')
    for slot, name in zip(('attention_global', 'attention_window'), names):
        if slot == 'attention_window' and windowless:
            continue        # it has no local attention: the engine names the one kernel for both halves
        if name in ATTENTIONS:
            put(slot, 'attention/' + name)
    said = _map(passes[0].get('step_cache') if passes else None)
    if said.get('kind') and not said.get('disabled_reason') and not said.get('fault'):
        from .plugin_code import about
        brought = about(said['kind'])
        put('step_cache', 'plugin/' + brought['id'] if brought else 'step_cache/' + str(said['kind']))
    rules = [said for said in (_map(row.get('step_rule')) for row in passes) if said.get('kind')]
    if rules and not any(said.get('fault') for said in rules):
        from .plugin_code import about
        brought = about(rules[0]['kind'])
        if brought:
            put('step_rule', 'plugin/' + brought['id'])
    if any(_map(row.get('sparse_attention')).get('sparse_steps') for row in passes):
        put('attention_view', own('attention', 'sparse'))
    return out


def _details(command, engine, report):
    engine = _map(engine)
    passes = [_map(row) for row in _list(engine.get('sampling_passes'))] or [engine]
    out = {}
    plan = _map(engine.get('sampling_plan')) or _map(_map(report).get('sampling_plan'))
    first = _map(plan.get('first'))
    if type(first.get('width')) is int and type(first.get('height')) is int:
        out['first_size'] = [first['width'], first['height']]
    if len(passes) > 1:
        start = _map(passes[1].get('refinement')).get('start_index')
        if type(start) is int:
            out['second_from'] = start
    config = _map(engine.get('config'))
    attention = [str(_map(row.get('compute_configuration')).get('attention') or config.get('attention') or '') for row in passes]
    if any(attention):
        out['attention'] = attention
    sparse = [dict(sampling_pass=number, steps=said.get('steps'), sparse_steps=said.get('sparse_steps'))
              for number, row in enumerate(passes, 1) for said in [_map(row.get('sparse_attention'))] if said]
    if sparse:
        out['sparse'] = sparse
    said = _map(passes[0].get('step_cache'))
    if said.get('kind'):
        skipped = said.get('cached_steps')
        out['cache'] = dict(kind=str(said['kind']), skipped=len(skipped) if isinstance(skipped, list) else 0)
    return out


def _after(reason):
    """The reason code of a video made without what was chosen (fast_fallback), and the kind of failure behind it."""
    from . import fast_fallback
    from .adaptive import classify_failure
    codes = fast_fallback.notes(reason)
    if reason == fast_fallback.SET_GONE:
        return 'piece_missing'
    if reason in (fast_fallback.SET_ROW, fast_fallback.SET_OFF_ROW, fast_fallback.ROW_REASON) or codes == fast_fallback.STRAIGHT:
        return 'failed_twice'
    kind = classify_failure(reason.split('\n', 1)[-1])['kind']
    return 'graphics_memory' if kind == 'gpu_oom' else 'kernel_not_built' if kind in ('kernel_failed', 'local_build_refused') else 'set_failed'


def _missing(machine, data, chosen):
    """The places of `chosen` whose model or acceleration is not on this computer."""
    from . import accel_link, accel_use
    for row in chosen:
        piece = data['pieces'].get(row.get('id'), {})
        package = piece.get('package')
        if row.get('slot') in ('model', 'sampler') and package:
            if not accel_use._installed(machine, package['model'], '' if row['slot'] == 'model' else package['name']):
                yield row['slot']
        elif row.get('slot') == 'sampler' and 'source' in piece and not accel_link.local(piece):
            entry = next(iter(_map(_map(piece.get('fits')).get('models'))), None) or 'h3'
            if not accel_use._installed(machine, entry, accel_link.row_id(piece)):
                yield row['slot']


def _plugin_why(data, chosen):
    """Why the engine was not asked for what a plugin brings, where that is known. Its files are not what is missing."""
    brought = _map(_map(data['pieces'].get(chosen)).get('brought'))
    gone = brought.get('gone')
    return 'plugin_' + gone if gone in ('off', 'removed') else 'piece_given_up' if brought.get('failed') else 'piece_left_out'


def differences(data, chosen, used, *, after='', command=(), engine=None, report=None, machine=None):
    """[{slot, chosen, used, why?}] where the two stacks are not the same; only places the records say something of."""
    engine, report = _map(engine), _map(report)

    def by(rows):
        return {row['slot']: row for row in rows}

    def said(row):
        return row and (row.get('id') or ('own ' + row['own'] if row.get('own') else None))
    have, got = by(chosen), by(used)
    ran = bool(_map(engine.get('config')))
    withheld = set()
    for row in _list(_map(report).get('resource_planning')):
        withheld.update(_map(_map(_map(row).get('attention_backends')).get('withheld')))
    gone = set(_missing(_map(machine), data, chosen)) if machine else set()
    # A further part is made with the model of the film it goes on from, and what goes with that model.
    film = '--continue-from' in command and said(have.get('model')) not in (None, said(got.get('model')))
    out = []
    for slot in SLOTS:
        one, two = have.get(slot), got.get(slot)
        if slot in ('precision', 'attention_global', 'attention_window', 'step_cache', 'attention_view', 'step_rule') and not ran:
            continue        # it never came to sampling
        if slot in ('precision', 'attention_global', 'attention_window') and two is None:
            continue        # the engine's record does not name it
        params = lambda row: _map(row and row.get('params'))
        same = said(one) == said(two) and all(params(two).get(name, value) == value for name, value in params(one).items())
        if same:
            continue
        why = _after(after) if after else 'continues_other_model' if film else None
        if why is None:
            backend = str(said(one) or '').partition('/')[2]
            if slot in gone and not str(said(one)).startswith('plugin/'):
                why = 'piece_missing'
            elif slot.startswith('attention_') and slot != 'attention_view' and (backend in withheld or report.get('compat_route')):
                why = 'kernel_not_built'
            elif slot == 'step_cache' and one and '--step-cache' in command:
                # The placement leaves the first-block cache out where the card has no room for it (policy, runtime).
                passes = _list(engine.get('sampling_passes'))
                ran_as = _map(_map(passes[0] if passes else engine).get('step_cache'))
                reason = ran_as.get('disabled_reason')
                if ran_as.get('fault'):             # the code of a plugin: those steps and the rest were computed
                    why = 'piece_given_up' if _map(ran_as['fault']).get('kind') == 'GivenUp' else 'piece_failed'
                if reason == 'residual_offload' or said(one) == 'step_cache/fbcache' and not _map(engine['config']).get('step_cache'):
                    why = 'graphics_memory'
            elif slot == 'step_rule' and '--step-rule' in command:
                passes = _list(engine.get('sampling_passes'))
                fault = _map(_map(_map(passes[0] if passes else engine).get('step_rule')).get('fault'))
                # From the step it failed at on, the model's own sampling took the steps.
                why = 'piece_given_up' if fault.get('kind') == 'GivenUp' else 'piece_failed'
            elif slot in ('step_cache', 'step_rule') and str(said(one)).startswith('plugin/'):
                why = _plugin_why(data, said(one))
        out.append(dict(slot=slot, chosen=said(one), used=said(two), **({'why': why} if why else {})))
    return out


def _switched(root, to, *, seconds=None, reloaded=None, failed=None):
    """Keeps what the last video was made with, a row where that changed, and what the last load of each model took; the rows."""
    from .monitoring import save
    path = Path(root) / FILE
    try:
        kept = _map(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError):
        kept = {}
    rows, now = _list(kept.get('rows')), kept.get('now')
    if now and now != to:
        row = dict({'from': now, 'to': to}, **{name: value for name, value in (('seconds', seconds), ('reloaded', reloaded), ('failed', failed)) if value is not None})
        rows = [*rows, row][-KEPT:]
    loads = _map(kept.get('loads'))
    if reloaded and seconds:
        loads = dict(loads, **{to['model']: seconds})
    if now != to or loads != _map(kept.get('loads')):
        save(path, dict(now=to, rows=rows, **(dict(loads=loads) if loads else {})), plain_paths=False)
    return rows


def loads(root):
    """{model: seconds} the last load of each video model took on this computer; a model that was not loaded since this is kept is
    not in it."""
    from .effort_forecast import positive
    try:
        kept = _map(json.loads((Path(root) / FILE).read_text(encoding='utf-8')))
    except (OSError, ValueError):
        return {}
    return {model: seconds for model, seconds in _map(kept.get('loads')).items() if positive(seconds)}


def finish(state, root, machine, *, model='', lora='', engine=None, report=None, error=None):
    """Adds to state['accel'] what the video was made with, once it ended. `error`: what stopped it, None for a finished one."""
    said = state.get('accel')
    if said is None or state.get('status') not in ('complete', 'failed'):
        return
    try:
        command = state.get('command') or []
        data = _data(root)
        entries = used_stack(data, command, engine, model, lora)
        written = accel_report.stack(data, entries)
        plan = _map(_map(engine).get('sampling_plan')) or _map(_map(report).get('sampling_plan'))
        if plan.get('enabled') is False:
            written['upscaler'] = ''        # a small picture is made in one pass whatever was asked
        said['used'] = dict(written, **_details(command, engine, report))
        chosen = _map(said.get('chosen'))
        if chosen:
            said['differences'] = differences(data, chosen.get('pieces') or [], written['pieces'], after=state.get('after_fast') or '',
                                              command=command, engine=engine, report=report, machine=machine)
        sampler = next((row for row in written['pieces'] if row['slot'] == 'sampler'), {})
        to = dict(model=model or 'vdn', sampler=sampler.get('id') or ('own ' + sampler['own'] if sampler.get('own') else None),
                  **({'level': chosen['level']} if chosen.get('level') else {}), **({'code': written['code']} if written['code'] else {}))
        kind = None
        if error is not None:
            from .adaptive import classify_failure
            kind = classify_failure(error)['kind']
        kept = _map(engine).get('resident_engine_cache_hit')
        load = _map(engine).get('load_seconds')
        said['switches'] = _switched(root, to, seconds=round(load, 1) if type(load) in (int, float) else None,
                                     reloaded=not kept if type(kept) is bool else None, failed=kind)
    except Exception as problem:    # noqa: BLE001 - the video and its report are there all the same
        logging.warning('[FreeVideo] What the video was made with could not be noted (%s).', type(problem).__name__)


# ---- what a report takes ----------------------------------------------------------------------------------------------
def _pieces(data, rows):
    out = []
    for row in _list(rows)[:16]:
        row = _map(row)
        slot = row.get('slot') if row.get('slot') in (*SLOTS, 'upscaler') else None
        own = row.get('own')
        if isinstance(own, str) and re.fullmatch(r'[0-9a-f]{12}', own):
            kept = dict(slot=slot, own=own)
            if type(row.get('bytes')) is int:
                kept['bytes'] = row['bytes']
            if row.get('kind') in ('file', 'link'):
                kept['kind'] = row['kind']
            if type(row.get('steps')) is int:
                kept['steps'] = row['steps']
            if row.get('steps_from') in STEPS_FROM:
                kept['steps_from'] = row['steps_from']
        else:
            piece = data['pieces'].get(row.get('id')) if isinstance(row.get('id'), str) else None
            if not piece or 'code' not in piece:
                out.append(dict(slot=slot, unknown=True))
                continue
            rules = dict(piece.get('params', {}))
            for spec in data['specs'].values():
                for place in spec['slots']:
                    if place['id'] == slot:
                        rules.update({name: rule for name, rule in place['params'].items() if name not in rules})
            params = {name: value for name, value in _map(row.get('params')).items() if name in rules
                      and (type(value) in (int, float, bool) or value in rules[name].get('choices', ()))}
            kept = dict(slot=slot, id=row['id'], version=piece['version'])
            if isinstance(row.get('sha256'), str) and re.fullmatch(r'[0-9a-f]{12}', row['sha256']):
                kept['sha256'] = row['sha256']
            if params:
                kept['params'] = params
        if row.get('off') is True:
            kept['off'] = True
        out.append(kept)
    return out


def _numbers(row, names):
    return {name: row[name] for name in names if type(row.get(name)) in (int, float) and 0 <= row[name] < 2 ** 53}


def clean(value):
    """The `accel` of a record as a report says it, built anew from fixed words and numbers; None where there is nothing, or
    where it cannot be read: the report is written without it, a broken installation is when one is wanted most."""
    try:
        return _clean(value)
    except Exception:           # noqa: BLE001 - whatever is wrong with the table of pieces or the record
        logging.exception('[FreeVideo] What a video was made with is not in this report')
        return None


def _clean(value):
    value = _map(value)
    if not value:
        return None
    from . import levels
    from .schemes import read
    data = read.load()

    def identity(said):
        if isinstance(said, str) and (said in data['pieces'] and 'code' in data['pieces'][said] or re.fullmatch(r'own [0-9a-f]{12}', said)):
            return said
        return None

    def code(said):
        return said if isinstance(said, str) and accel_report.public_code(said) else None

    def stack(row):
        out = dict(pieces=_pieces(data, row.get('pieces')))
        upscaler = row.get('upscaler')
        if 'upscaler' in row and (upscaler in (None, '', 'unknown', accel_report.UPSCALER) or identity(upscaler)):
            out['upscaler'] = upscaler
        if code(row.get('code')):
            out['code'] = row['code']
        if row.get('level') in (*BUILT, 'own'):
            out['level'] = row['level']
        return out

    def side(row):
        row = _map(row)
        out = {name: row[name] for name, allowed in (('level', (*BUILT, 'own')), ('model', ('vdn', 'h3', 'h3-image'))) if row.get(name) in allowed}
        if identity(row.get('sampler')):
            out['sampler'] = row['sampler']
        if code(row.get('code')):
            out['code'] = row['code']
        return out
    result = {}
    if value.get('chosen'):
        result['chosen'] = stack(_map(value['chosen']))
    if value.get('not_used') in levels.NOT_USED:
        result['not_used'] = value['not_used']
    used = _map(value.get('used'))
    if used:
        out = result['used'] = stack(used)
        size = used.get('first_size')
        if isinstance(size, list) and len(size) == 2 and all(type(n) is int and 0 < n < 100000 for n in size):
            out['first_size'] = size
        out.update(_numbers(used, ('second_from',)))
        attention = [text for text in _list(used.get('attention'))[:2] if isinstance(text, str) and all(part in ATTENTIONS for part in text.split('/'))]
        if attention:
            out['attention'] = attention
        sparse = [_numbers(_map(row), ('sampling_pass', 'steps', 'sparse_steps')) for row in _list(used.get('sparse'))[:2]]
        if sparse:
            out['sparse'] = sparse
        cache = _map(used.get('cache'))
        if cache.get('kind') in ('fbcache', 'easycache-av'):
            out['cache'] = dict(kind=cache['kind'], **_numbers(cache, ('skipped',)))
    if isinstance(value.get('differences'), list):
        result['differences'] = [dict(slot=row['slot'], chosen=identity(row.get('chosen')), used=identity(row.get('used')),
                                      **({'why': row['why']} if row.get('why') in WHYS else {}))
                                 for row in map(_map, value['differences'][:len(SLOTS)]) if row.get('slot') in SLOTS]
    rows = []
    for row in map(_map, _list(value.get('switches'))[-KEPT:]):
        said = {'from': side(row.get('from')), 'to': side(row.get('to'))}
        said.update(_numbers(row, ('seconds',)))
        if type(row.get('reloaded')) is bool:
            said['reloaded'] = row['reloaded']
        if isinstance(row.get('failed'), str) and FAILURES.match(row['failed']):
            said['failed'] = row['failed']
        rows.append(said)
    if rows:
        result['switches'] = rows
    return result or None


_read = [None, None]        # (the file and its stamp, (what is kept, the pieces)) for a list of many works


def _known(root, sets):
    stamp = (str(sets.path), sets.stamp())
    if _read[0] != stamp:
        kept = sets.read()
        _read[:] = stamp, (kept, _pieces_there(kept))
    return _read[1]


# ---- what the page of a work shows --------------------------------------------------------------------------------------
def made(folder, state):
    """_made(), or None where the record cannot be read: the settings of the work are shown without it."""
    try:
        return _made(folder, state)
    except Exception:           # noqa: BLE001
        logging.exception('[FreeVideo] What a work was made with could not be read')
        return None


def _as_made(command, identity, request, at=''):
    """(the level a finished video is named by, the request another of the same is asked with), from the level and the request
    that were chosen; `at`: the level was one the person had changed. Previews of earlier versions were sampled for 2x whatever was chosen, and so were their second passes; and a
    video that Light made instead of Fast or of a set is no work of what was chosen."""
    if '--upscale-from' in command or '--fast-mode' in command:
        return identity, request
    from . import tiers
    from .comfy_bridge import request_level
    two = '--no-two-pass' not in command
    steps, refine = int(_argument(command, '--base-steps') or 8), int(_argument(command, '--refine-steps') or 3)
    factor = float(_argument(command, '--upscale-factor') or 2) if two else 2.
    asked, previewed = _map(request), bool({'--preview', '--refine-from'} & set(command))
    if previewed and not at and two and factor == 2 and tiers.TIERS.get(identity, {}).get('upscale', 2) != 2:
        # The assistant's asked for 2x themselves, under the level's name.
        return None, dict(asked, upscale_factor='2') if asked else request
    if not asked:
        kept = identity not in BUILT or not previewed \
            or identity == request_level(None, steps, two, refine, _argument(command, '--step-cache'), factor)
        return identity if kept else None, request
    if two and asked.get('two_pass') and str(asked.get('upscale_factor') or 2) != '%g' % factor:
        return None, dict(asked, upscale_factor='%g' % factor)
    if asked.get('fast_mode') not in (None, 'none') or (bool(asked.get('two_pass')), asked.get('base_steps')) != (two, steps):
        return None, request
    return identity, request


def _made(folder, state):
    """{level, own, pieces: [{kind, id, name, bytes}], first, second, second_from, at, request} of a finished video; None for one made before this
    was kept. `kind`: the piece's place in the stack. `bytes`: what would have to be downloaded to make it again, 0 where it is here.
    `request`: what it was asked with (request()), for another of the same (accel_again). `acceleration_not_used`: {name, why} (levels.not_used),
    there only where another one was chosen. All of it is for this computer's page only."""
    used = _map(_map(_map(state).get('accel')).get('used'))
    if not used or not on():        # switched off since: the saved sets are not read
        return None
    from . import accel_link, accel_sets, accel_use
    try:
        said = _map(json.loads((Path(folder) / LEVEL_FILE).read_text(encoding='utf-8')))
    except (OSError, ValueError):
        said = {}
    try:
        from .comfy_bridge import installation_root
        root = installation_root()
        kept, data = _known(root, accel_sets.Sets(root))
    except Exception:           # noqa: BLE001 - the work is shown without it
        return None
    machine = accel_use._record(root)
    added = {str(row['piece']['id']): row['piece'] for row in _list(kept.get('added'))}
    rows = []
    for row in map(_map, _list(used.get('pieces'))):
        if row.get('own'):
            row = dict(row, id=next((key for key in added if key.startswith('user/' + row['own'])), 'user/' + row['own']))
        rows.append(row)
    # An added one has no place among our pieces until it is read; what is asked here is whether its file is still here.
    gone = set(_missing(machine, data, rows)) if machine else set()
    pieces = []
    for row in rows:
        identity = row.get('id')
        piece = data['pieces'].get(identity) or added.get(identity) or {}
        size = _map(piece.get('source')).get('bytes')
        pieces.append(dict(kind=str(row.get('slot') or ''), id=identity, name=_map(piece.get('show')).get('name') or str(identity),
                           bytes=size if row.get('slot') in gone and type(size) is int else 0))
    command = state.get('command') or []
    # Not the level of a film that was made with its own model instead of that level's.
    other = any(_map(row).get('why') == 'continues_other_model' for row in _list(_map(_map(state).get('accel')).get('differences')))
    named, request = _as_made(command, said.get('id'), said.get('request'), said.get('at'))
    level = None if other else named
    left = said['not_used'] if isinstance(said.get('not_used'), dict) else _plugin_left(data, _map(state.get('accel')).get('differences'))
    second = None if '--no-two-pass' in command else int(_argument(command, '--refine-steps') or 3)
    return dict(level=level, own=bool(level) and level not in BUILT, pieces=pieces, first=int(_argument(command, '--base-steps') or 8),
                second=second, second_from=used.get('second_from'), at='' if other else said.get('at') or '', request=request,
                **({'acceleration_not_used': left} if left else {}))


def _plugin_left(data, rows):
    """{name, why} of a plugin's piece that was chosen and that the video was made without: 'partway' where it went on without it,
    'left_out' where no more is known than that."""
    whys = dict(piece_failed='partway', piece_given_up='failed_twice', plugin_off='plugin_off', plugin_removed='plugin_removed', piece_left_out='left_out',
                piece_missing='left_out')
    for row in map(_map, _list(rows)):
        chosen = str(row.get('chosen') or '')
        if chosen.startswith('plugin/') and row.get('why') in whys:
            name = _map(_map(data['pieces'].get(chosen)).get('show')).get('name')
            return dict(name=name or chosen.rpartition('/')[2], why=whys[row['why']])
    return None
