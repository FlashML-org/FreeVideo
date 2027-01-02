"""What a quality level can be set to: for every acceleration the counts of first-pass steps it runs with, and for each of
them the counts of the second pass, the first-pass sizes and the step caches. Worked out from the registered pieces, so the
Create page, the canvas, the assistant and the launcher all ask this and none has a list of its own.
"""
from . import tiers

SLOT = 'sampler'
NONE = 'none'
OWN = 'step_cache/'


def cache_of(identity):
    """What a level calls the step cache it has: ours by its name, the one of a plugin by its whole id."""
    return identity[len(OWN):] if identity.startswith(OWN) else identity


def piece_of(cache):
    return cache if '/' in cache else OWN + cache


def _brought(data, model):
    """The caches that plugins bring to a model, {id: the piece}."""
    return {identity: piece for identity, piece in data['pieces'].items() if 'brought' in piece and piece['slots'] == ['step_cache'] and model in piece['fits'].get('model', ())}


def _least(piece):
    return max([rule.get('steps_below', 0) for rule in piece.get('idle', ())], default=0)


def _caches():
    """{cache: the fewest first-pass steps a level uses it with}. With fewer steps no video was looked at, so it is not offered."""
    least = {}
    for tier in tiers.TIERS.values():
        if tier['step_cache']:
            least[tier['step_cache']] = min(tier['steps'], least.get(tier['step_cache'], tier['steps']))
    return least


def _kept(data, model, steps, offered):
    """The caches that are not offered here and run all the same: a set of one's own from before may name one."""
    return [cache_of(identity) for identity, piece in data['pieces'].items()
            if (identity.startswith(OWN) or 'brought' in piece and piece['slots'] == ['step_cache']) and model in piece['fits'].get('model', ())
            and cache_of(identity) not in offered and steps >= _least(piece)]


def _seconds(piece, steps):
    """The second-pass counts that go with `steps` first-pass steps; 0 is no second pass."""
    params, rules = piece.get('params', {}), {rule['rule']: rule for rule in piece.get('rules', [])}
    refine, only = params.get('refine_steps'), rules.get('two_pass_needs_steps')
    least = rules.get('two_pass_from_steps')
    if refine is None or not params.get('two_pass', {}).get('ready') or only is not None and only['steps'] != steps or least is not None and steps < least['steps']:
        return [0]
    fewer = rules.get('second_fewer_than_first')
    return [0] + [count for count in range(refine['min'], refine['max'] + 1)
                  if fewer is None or count < steps or count == fewer.get('unless')]


def caches(first, second):
    """The step caches that are offered with these first-pass steps and this second pass: with one, none was looked at."""
    return [NONE] if second else first['caches']


def _first(data, identity, piece, model):
    params, out = piece.get('params', {}), []
    looked = {name: least for name, least in _caches().items()
              if model in data['pieces'].get(OWN + name, {}).get('fits', {}).get('model', ())}
    # Its maker says from how many steps one of a plugin does something. One whose plugin went, or that failed twice, is only kept.
    looked.update({identity: _least(piece) for identity, piece in _brought(data, model).items() if not {'gone', 'failed'} & set(piece['brought'])})
    for steps in range(params['steps']['min'], params['steps']['max'] + 1):
        second = _seconds(piece, steps)
        offered = [NONE] + [name for name, least in looked.items() if steps >= least]        # without a second pass (caches)
        out.append(dict(steps=steps, piece=identity, usual=params['steps'].get('default', steps), second=second, second_default=params['refine_steps']['default'] if len(second) > 1 else 0,
                        scales=sorted(params.get('upscale', {}).get('choices', ()), reverse=True) if len(second) > 1 else [],
                        caches=offered, kept_caches=_kept(data, model, steps, offered)))
    return out


def choices(data, *, usable=lambda identity: None, missing=lambda identity: 0, accelerations=True):
    """[{id, name, model, recommended, first}], the recommended one first. A maker's LoRAs for other step counts are one row,
    whose `first` says which piece makes each count. `usable(id)`: None, or why not (resolve.usable); one that is only planned
    is left out. `missing(id)`: the bytes still to download. `accelerations` False: only what the levels themselves are made
    with, which a level needs to be read and changed where no other acceleration can be chosen."""
    from .schemes.read import USER
    first = data['rows'][0]['stack']['model']       # of several models of one family the levels are made with the first
    levels = {row['when'].get('tier'): row['stack'] for row in data['rows'] if row['stack'].get('model') == first}
    usual, own_ways = levels['light'], {identity for stack in levels.values() for identity in stack.get(SLOT, ())}
    rows = {}
    for identity, piece in data['pieces'].items():
        if SLOT not in piece.get('slots', ()) or 'steps' not in piece.get('params', {}):
            continue
        recommended, why = identity in usual[SLOT], usable(identity)
        if why == 'planned' or not (accelerations or identity in own_ways):
            continue
        for model in piece['fits']['model']:
            own = 'model/' + model
            if usable(own) == 'planned':
                continue
            name = piece['show']['name']
            row = rows.setdefault((own, identity if identity.startswith(USER) else name),
                                  dict(id=identity, name=name, model=own, recommended=False, first=[]))
            row['recommended'] = row['recommended'] or recommended
            made = {one['steps'] for one in row['first']}       # two pieces of a maker for one count: the first that can be offered
            for one in _first(data, identity, piece, model):
                if one['steps'] not in made:
                    row['first'].append(dict(one, download_bytes=missing(own) + missing(identity), why_not=why or usable(own)))
    for row in rows.values():
        row['first'].sort(key=lambda one: one['steps'])
    return sorted(rows.values(), key=lambda row: not row['recommended'])


def _near(values, wanted):
    return min(values, key=lambda value: (abs(value - wanted), -value))


def move(rows, have, *, to=None, steps=None):
    """What `have` {id, steps, second, scale, cache} becomes with another acceleration or step count: the nearest count there is
    (the larger of two as near), and with another acceleration no fewer than it is usually run with, which are the person's to ask
    for; a second pass that is not there is only kept off where the person could have had one. What a count takes away is kept in
    `before` {second, scale, cache} and comes back with the first count that has it. A second pass takes a step cache away as well. An `id` that is not in the rows is a maker
    that is gone: nothing is known of it but its counts. Every page asks for it here (levels.moved, accel_page); the cases it is
    checked with are in tests/data/level_choices.json."""
    def of(identity):
        return next((row for row in rows if row['id'] == identity), None)

    def at(row, count):
        return next((one for one in row['first'] if one['steps'] == count), None) if row else None
    before, row = at(of(have['id']), have['steps']), of(to or have['id'])
    counts = [one['steps'] for one in row['first']]
    first = at(row, _near(counts, have['steps'] if steps is None else steps))
    if steps is None and row['id'] != have['id'] and first['steps'] < first['usual']:
        first = at(row, _near(counts, first['usual']))
    count = first['steps']
    gone = have.get('before') or {}
    # One that a count took away was not the person's to keep off, whatever goes with that count now. What is made in one pass stays so
    # with another acceleration too, unless the one before knows no second pass at all: then the new one is taken with its own.
    could = 'second' not in gone and (have['second'] > 0 or before is not None and len(before['second']) > 1)
    was, left = have if could else gone, {}
    if len(first['second']) == 1:
        second = first['second'][0]
        left.update({name: was[name] for name in ('second', 'scale') if name in was})
    elif 'second' not in was or before is not None and before['piece'] != first['piece'] and was['second'] == before['second_default']:
        second = first['second_default']         # the count the piece itself is run with, unless the person had another
    else:
        second = 0 if was['second'] == 0 else _near([value for value in first['second'] if value], was['second'])
    scale = (was['scale'] if was.get('scale') in first['scales'] else first['scales'][0]) if first['scales'] else None
    # One that is not offered stays while it runs; one that was offered goes where it is not.
    offered = caches(first, second)
    stays = have['cache'] in offered or not second and have['cache'] in first['kept_caches'] and (before is None or have['cache'] not in before['caches'])
    cache, taken = have['cache'] if stays else NONE, have['cache'] if have['cache'] != NONE else gone.get('cache')
    if cache == NONE and taken:
        if taken in offered:
            cache = taken
        else:
            left['cache'] = taken
    return dict(id=row['id'], steps=count, second=second, scale=scale, cache=cache, **(dict(before=left) if left else {}))


def answer(root):
    """What the pages ask for. `accelerations`: whether another one can be chosen; without the acceleration page the levels' own
    are there all the same, for their steps, sizes and caches."""
    from . import accel_use
    from .schemes import read, resolve
    if not accel_use.shown():
        return dict(accelerations=False, rows=choices(read.eight_first(read.load()), accelerations=False))
    from .accel_page import any_machine, rows_of
    from .comfy_bridge import engine_model_root
    from .model_providers import default_providers
    from .model_store import Store
    from .chosen_video_model import current
    family = current(root)
    data, machine, unknown = read.load(family=family), None, {}
    try:
        data = accel_use._data(accel_use._read(root, family), family)
        machine = accel_use.machine(root)
    except accel_use.NotKnown:              # what computer this is: nothing is left out for that, and a page asks again
        machine, unknown = any_machine(data), dict(unknown=True)
    base = engine_model_root(environ=dict(FREEVIDEO_HOME=str(root)))
    queue = rows_of(data, Store(root, default_providers(base, root)).table()['models'])

    def missing(identity):
        row = queue.get(identity)
        return 0 if row is None or row['state'] == 'ready' else max(0, row['bytes'] - row['have_bytes'])
    return dict(accelerations=True, rows=choices(data, usable=lambda identity: resolve.usable(data, identity, machine), missing=missing), **unknown)


def register_routes(server, web, root):
    @server.routes.get('/freevideo/levels/choices')
    async def level_choices(_request):
        import asyncio
        return web.json_response(await asyncio.to_thread(lambda: answer(root())), headers={'Cache-Control': 'no-store'})
