"""What a report says of the acceleration page: which quality levels are not as we made them and with which pieces, what is still
being downloaded for them or was not, and which were given up. Without it a combination a person put together cannot be made
again from their report.

A report is public. So a name a person gave is never in it, nor where a LoRA they added came from: only the piece's checksum, size
and kind. The code is written anew for the same reason: the one that is shared carries both (accel_code). What a piece that came
with FreeVideo is called, and the settings it has, are the same for everybody.

Nothing here writes, waits, asks the computer anything or raises: it is read while something else has already failed.
"""
import json
import re
import time
from pathlib import Path

SCHEMA = 1
MOST = 24           # rows of any one kind
WORD = re.compile(r'[a-z][a-z0-9_]{0,39}\Z')            # a slot, or the reason a download gives
ROW = re.compile(r'[a-z0-9][A-Za-z0-9_.:-]{0,63}\Z')      # a row of the download queue
ERROR = re.compile(r'[A-Z][A-Za-z]{0,59}( \d{1,10})?\Z')      # failure_details.error_name
ADDED = re.compile(r'user/([0-9a-f]{12})\Z')
AT = re.compile(r'[A-Za-z0-9_.:<> ]{1,400}\Z')         # accel_sets.trace: files, lines and functions of this program, <lambda> among them
ROOM = ('need', 'free')
UPSCALER = 'upscaler/lbh-3d'       # what makes the picture larger before the second pass where a stack names nothing else
MOVING = ('failed', 'paused', 'queued', 'downloading', 'checking')


def _word(value, like=WORD):
    return value if isinstance(value, str) and like.match(value) else None


def _count(value):
    return value if type(value) in (int, float) and 0 <= value < 2 ** 53 else None


def piece(data, entry):
    """One piece of a stack: {slot, id, version, sha256?, params?, off?}; one a person added: {slot, own: its checksum's start, bytes, kind, steps?, steps_from}."""
    identity, made = entry.get('id'), data['pieces'].get(entry.get('id'))
    slot, off = _word(entry.get('slot')), dict(off=True) if entry.get('on') is False else {}
    if made is not None and 'code' in made:
        rules = dict(made.get('params', {}))
        for spec in data['specs'].values():
            for place in spec['slots']:
                if place['id'] == slot:
                    rules.update({name: rule for name, rule in place['params'].items() if name not in rules})
        said = {name: value for name, value in (entry.get('params') or {}).items() if name in rules
                and (type(value) in (int, float, bool) or value in rules[name].get('choices', ()))}
        file = (made.get('source') or {}).get('sha256')
        return dict(slot=slot, id=identity, version=made['version'], **(dict(sha256=file[:12]) if file else {}), **(dict(params=said) if said else {}), **off)
    added = ADDED.match(str(identity))
    if added is None:
        return dict(slot=slot, unknown=True, **off)         # of a newer version, or a file somebody wrote in
    from . import accel_link
    source = (made or {}).get('source') or {}
    steps = ((made or {}).get('params') or {}).get('steps', {}).get('default')
    return dict(slot=slot, own=added[1], **({} if made is None else dict(bytes=_count(source.get('bytes')), kind='file' if accel_link.local(made) else 'link')),
                **(dict(steps=steps, steps_from=made.get('steps_from') or accel_link.steps_from(source, steps=steps)) if type(steps) is int else {}), **off)


def code(data, stack):
    """The stack as the page's code, with no name and with nothing a person added; None where there is none."""
    from . import accel_code
    try:
        return accel_code.write(data, stack, '', ())[0]
    except Exception:           # noqa: BLE001 - the pieces stand beside it
        return None


def public_code(text):
    """Whether a code says nothing but which pieces and settings of ours, or also a name or a place a piece was fetched from;
    None for a text that is no code."""
    from . import accel_code
    from .schemes import read
    try:
        found = accel_code.scan(read.load(), text)
    except Exception:           # noqa: BLE001 - it is none
        return None
    return not found['name'] and not found['beside']


def upscaler(data, entries):
    """What makes the picture larger for the second pass: '' where there is one pass, None where it cannot be told."""
    from .schemes import resolve
    entries = [entry for entry in entries if entry.get('on') is not False]
    sampler = next((entry for entry in entries if entry.get('slot') == 'sampler'), None)
    try:
        made = data['pieces'][sampler['id']]
        got = resolve._eff(data, resolve._spec(data, entries), sampler)
        if not got.get('two_pass') or resolve._one_pass(made, sampler.get('params') or {}, got):
            return ''
    except Exception:           # noqa: BLE001 - no sampler, or one that is not known here
        return None
    named = next((entry.get('id') for entry in entries if entry.get('slot') == 'upscaler'), UPSCALER)
    return named if named == UPSCALER or named in data['pieces'] else 'unknown'         # of a newer version, or a file somebody wrote in


def stack(data, entries):
    """{pieces, upscaler, code} of a stack, for whoever writes what one video was made with as well."""
    entries = [entry for entry in entries if isinstance(entry, dict)]
    return dict(pieces=[piece(data, entry) for entry in entries], upscaler=upscaler(data, entries), code=code(data, entries))


def cannot(data, entries, machine):
    """[{id, why}] of what a stack has that this computer cannot use, in the page's own words for it; a piece a person added as `own`."""
    from .accel_bench import Bench
    try:
        bench = Bench(data, machine)
        rows, left = bench.hitches(entries), bench.unfilled([entry for entry in entries if isinstance(entry, dict)])
    except Exception:           # noqa: BLE001 - what stands beside it is said all the same
        return []
    said = []
    for row in rows[:MOST]:
        one = piece(data, dict(id=row['id'], slot=row['slot']))
        said.append(dict({name: one[name] for name in ('id', 'own', 'unknown') if name in one}, why=row['why']))
    return said or ([dict(slot=left, why='empty')] if left else [])


def _levels(data, kept, sets, machine, page):
    from . import level_choices, levels
    from .accel_bench import SETS, Bench
    from .schemes import resolve
    rows = level_choices.choices(data, usable=lambda identity: resolve.usable(data, identity, machine), accelerations=page)
    found, out = levels.Levels(sets, data, machine, rows, page), []
    gone = kept.get('given_up') if isinstance(kept.get('given_up'), list) else []
    own = {row['uid']: 'own %d' % (at + 1) for at, row in enumerate(kept['sets'])}

    def waiting(identity):
        said = kept['waiting'].get(identity)
        return dict(waiting=dict(stack(data, said['stack']), downloads=[_word(row, ROW) or 'other' for row in said['rows'][:MOST]])) if said else {}
    for name in levels.BUILT_IN:
        if name in kept['levels'] or name in kept['waiting']:
            whole = found.built_in(kept, name)
            if whole is None:
                out.append(dict(level=name, not_here=True))
                continue
            base, values, usual, lost = whole
            now, before = found._others(base), found._others(found.bench.ready_made(name))
            changed = [field for field in levels.FIELDS if values.get('piece' if field == 'acceleration' else field) != usual.get('piece' if field == 'acceleration' else field)]
            changed += [slot for slot in dict.fromkeys([*before, *now]) if slot != levels.CACHE and [entry['id'] for entry in now.get(slot, ())] != [entry['id'] for entry in before.get(slot, ())]]
            bad = cannot(data, base, machine)
            out.append(dict(level=name, changed=changed, **stack(data, base), **(dict(cannot=bad) if bad else {}), **(dict(not_here=True) if lost else {}),
                            **(dict(failed_twice=True) if levels.named(name, base) in gone else {}), **waiting(name)))
        elif name == SETS[0] and (bad := cannot(data, Bench(data, machine).ready_made(name), machine)):
            out.append(dict(level=name, cannot=bad))        # as we made it, and there is nothing for it here
    for row in kept['sets'][:MOST]:
        bad = cannot(data, row['stack'], machine)
        out.append(dict(level=own[row['uid']], **stack(data, row['stack']), **(dict(cannot=bad) if bad else {}), **(dict(failed_twice=True) if levels.named(row['uid'], row['stack']) in gone else {}), **waiting(row['uid'])))
    return out


def _other_models(root, page):
    """[{model, in_use, here, levels}] of every other video model that is in use, or whose levels were changed."""
    from . import accel_sets, chosen_video_model, levels
    from .accel_page import any_machine
    machine, used, out = accel_sets.Sets(root).remembered().get('machine'), chosen_video_model.current(root), []
    for family in chosen_video_model._families():
        if family == chosen_video_model.OWN:
            continue
        sets, data = accel_sets.Sets(root, family), chosen_video_model.data_of(family)
        kept = levels.whole(sets.read() if sets.path.exists() else dict(sets=[]))
        changed = bool(kept['sets'] or kept['levels'] or kept['waiting'])
        if changed or family == used:
            out.append(dict(model=family, in_use=family == used, here=chosen_video_model.here(root, family),
                            levels=_levels(data, kept, sets, machine or any_machine(data), page) if changed else []))
    return out


def _downloads(root):
    """The rows of the download queue that are under way, stopped or not finished, with why."""
    from .model_store import Store
    out = []
    for identity, row in Store(Path(root), {}).read()['rows'].items():
        if not isinstance(row, dict) or row.get('state') not in MOVING:
            continue
        more = row.get('more') if isinstance(row.get('more'), dict) else {}
        out.append(dict(row=_word(identity, ROW) or 'other', state=row['state'], **{name: value for name, value in dict(
            reason=_word(row.get('reason')) or ('other' if row.get('reason') else None), error=_word(more.get('error'), ERROR), done=_count(row.get('done')), total=_count(row.get('total')), **{name: _count(more.get(name)) for name in ROOM}).items() if value is not None}))
    return sorted(out, key=lambda row: MOVING.index(row['state']))[:MOST]


def _weights(root):
    """How the models' files lie on the disk, in numbers and fixed words; {} where that is not known."""
    from .beside_install import state
    return state(root)


def _not_kept(root):
    """{count, error, first, last, kept_since?} of the changes on the page that could not be written down, times in UTC."""
    from .accel_sets import not_kept
    said = not_kept(root)
    when = {name: time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(said[name])) for name in ('first', 'last') if type(said.get(name)) is int}
    return dict(count=_count(said.get('count')) or 1, error=_word(said.get('error'), ERROR) or 'other', **when, **(dict(kept_since=True) if said.get('kept_since') is True else {})) if said else {}


def _not_opened(root):
    """{error, at, last, shown_since?} of the page that could not be shown, the time in UTC."""
    from .accel_sets import not_opened
    said = not_opened(root)
    if not said:
        return {}
    at = said.get('at') if isinstance(said.get('at'), str) and AT.match(said['at']) else ''
    return dict(error=_word(said.get('error'), ERROR) or 'other', at=at, last=time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(said['last'])),
                **(dict(shown_since=True) if said.get('shown_since') is True else {}))


def chosen(root):
    """{schema, page, levels, downloads, not_opened?, not_kept?, weights?, unread?} of an installation, or None where there is no such page (a Mac). `levels`: those that
    are not as we made them; a level of one's own is called "own" and its number, never by its name."""
    import sys
    if sys.platform == 'darwin' or root is None:
        return None
    from . import accel_link, accel_sets, accel_use, levels
    from .accel_page import any_machine
    from .schemes import read
    out, unread = dict(schema=SCHEMA, page=accel_use.shown(), levels=[], downloads=[]), []
    try:
        sets = accel_sets.Sets(root)
        kept = sets.read()
        if kept.get('damaged') or kept.get('set_aside'):
            out['file_was_damaged'] = True
        kept = levels.whole(kept)
        earlier = {name: kept[name] for name in ('using', 'wanted') if isinstance(kept.get(name), dict)}     # of a version without levels
        heard = sets.remembered().get('machine')
        if kept['sets'] or kept['levels'] or kept['waiting'] or earlier or heard:
            # Also those the engine leaves aside now, because the model they are for is not here.
            data = read.load()
            data = dict(data, pieces=dict(data['pieces'], **accel_link.readable(data, kept.get('added'))))
            out.update({'earlier_' + name: stack(data, said['stack']) for name, said in earlier.items()})
            # As it was heard last; asking now could take a minute.
            out['levels'] = _levels(data, kept, sets, heard or any_machine(data), out['page'])
        gone = kept.get('given_up') if isinstance(kept.get('given_up'), list) else []
        if gone:
            out['given_up'] = len(gone)
    except Exception as error:      # noqa: BLE001 - the report goes without it, and says so
        unread.append('levels: ' + type(error).__name__)
    try:
        other = _other_models(root, out['page'])
        if other:
            out['video_models'] = other
    except Exception as error:      # noqa: BLE001
        unread.append('video_models: ' + type(error).__name__)
    try:
        out['downloads'] = _downloads(root)
    except Exception as error:      # noqa: BLE001
        unread.append('downloads: ' + type(error).__name__)
    try:
        shut = _not_opened(root)
        if shut:
            out['not_opened'] = shut
    except Exception as error:      # noqa: BLE001
        unread.append('not_opened: ' + type(error).__name__)
    try:
        lost = _not_kept(root)
        if lost:
            out['not_kept'] = lost
    except Exception as error:      # noqa: BLE001
        unread.append('not_kept: ' + type(error).__name__)
    try:
        weights = _weights(root)
        if weights:
            out['weights'] = weights
    except Exception as error:      # noqa: BLE001
        unread.append('weights: ' + type(error).__name__)
    return dict(out, unread=unread) if unread else out


def _size(value):
    return '%.1f GiB' % (value / 2 ** 30) if value >= 2 ** 30 else '%.0f MiB' % (value / 2 ** 20)


def line(root, limit=600):
    """The same in one line, for a report that travels in an address; '' where there is no such page, or it is closed and there
    is nothing to say. The codes give way first."""
    said = chosen(root)
    if said is None or not said['page'] and not (said['levels'] or said['downloads'] or said.get('not_opened') or said.get('not_kept') or said.get('unread')):
        return ''

    def words(codes):
        parts = []
        for row in said['levels']:
            text = row['level'] + (' (%s)' % ', '.join(row['changed']) if row.get('changed') else '')
            own = ['own LoRA ' + one['own'] + (' (%d steps assumed)' % one['steps'] if one.get('steps_from') == 'assumed' else '') for one in row.get('pieces', ()) if 'own' in one]
            flags = [word for name, word in (('not_here', 'cannot be made here'), ('failed_twice', 'failed twice'), ('waiting', 'waits for a download')) if row.get(name)]
            flags += ['cannot use ' + ', '.join('%s (%s)' % (one.get('id') or ('own LoRA ' + one['own'] if 'own' in one else one.get('slot') or 'an unknown piece'), one['why']) for one in row['cannot'])] if row.get('cannot') else []
            parts.append(' '.join([text, *([row['code']] if codes and row.get('code') else []), *own]) + (' - ' + ', '.join(flags) if flags else ''))
        out = [('page off; ' if not said['page'] else '') + ('; '.join(parts) or 'all levels as made')]
        shut = said.get('not_opened')
        if shut:
            out.append('page not opened: %s%s, last %s%s' % (shut['error'], ' (%s)' % shut['at'] if shut['at'] else '', shut['last'], ', opened since' if shut.get('shown_since') else ''))
        lost = said.get('not_kept')
        if lost:
            out.append('changes not saved: %s (%s), last %s%s' % (lost['count'], lost['error'], lost['last'], ', saved since' if lost.get('kept_since') else ''))
        out += ['video model %s%s%s' % (row['model'], '' if row['in_use'] else ', not in use', '' if row['here'] else ', not installed') for row in said.get('video_models', ())]
        for row in said['downloads']:
            out.append('%s %s%s%s%s' % (row['row'], row['state'], ' ' + row['reason'] if row.get('reason') else '', ' (%s)' % row['error'] if row.get('error') else '',
                                      ' %s of %s' % (_size(row.get('done', 0)), _size(row['total'])) if row.get('total') else ''))
        return 'Acceleration: ' + ' | '.join(out) + (' | not read: ' + ', '.join(said['unread']) if said.get('unread') else '')
    text = words(True)
    return text if len(text) <= limit else words(False)[:limit]


def packed(root):
    """The bytes of the file in the exported report; None where there is nothing to say."""
    said = chosen(root)
    return json.dumps(said, ensure_ascii=False, indent=2).encode('utf-8') if said else None
