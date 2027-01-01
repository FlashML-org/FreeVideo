"""A request for a video model that is not H3 (video_models): what the pages, the canvas, the assistant and the queue ask it for.

`video_model` names it; without the name, or with `h3`, nothing here is used. What such a model takes is read from the row it reports
and nowhere else: its sides, its frame rates, its steps, how much media it goes by. A length is made in one run, whatever it is.
Only what the model cannot do is refused here; what this computer has room for is tried (video_part)."""
from __future__ import annotations

import collections
import math

OWN = 'h3'
USUAL_SECONDS = 10
# A request's media by name, and what a row calls them under `takes`.
MEDIA = {'first': 'first', 'last': 'last', 'middle': 'middle', 'references': 'references'}
# What a request can ask for besides, and what a row calls it under `does`.
WAYS = {'preview': 'preview', 'refine_from': 'second_pass', 'upscale_to': 'second_pass', 'continue_from': 'extend', 'loras': 'lora'}


def named(value):
    """The other model a request (or a run's inputs) names, or None for H3."""
    found = value.get('video_model') if isinstance(value, dict) else None
    return found if isinstance(found, str) and found not in ('', OWN) else None


def row(identity):
    """The model of this name as it is on this computer (video_models.usable), or None: what a page does not show, a card does not ask for."""
    from . import comfy_bridge, video_models
    found = video_models.find(identity)
    return found and video_models.usable(comfy_bridge.installation_root(), found)


def _does(about, name):
    return about['does'][name]


def size_of(about, value):
    """(width, height) the video is made at: the request's own, or its shape on this model's grid; not larger than the model has."""
    from .video_models import within
    a, b = map(int, value.get('aspect', '16:9').split(':'))
    total, step = value.get('megapixels', about['size']['usual']) * 1024 ** 2, about['side']['multiple']
    fitting = tuple(max(about['side']['min'], round(math.sqrt(total * p / q) / step) * step) for p, q in ((a, b), (b, a)))
    asked = fitting if 'aspect' in value or 'megapixels' in value else tuple(value.get(key, usual) for key, usual in zip(('width', 'height'), fitting))
    if any(type(side) is not int or side % step or side > about['side']['max'] for side in asked):
        return asked        # none it can be made at: refused by its own numbers
    return within(about, *asked, _way(about, value)[0] if about['size'].get('more') else None)


def _steps(about, value):
    return (value.get('sampling') or {}).get('base_steps', about['steps']['usual'])


def reference_kind(item):
    """'image', 'video' or 'audio': what a reference of a request is, by its name."""
    from .canvas_objects import reference_file
    from .comfy_assets import media_kind
    try:
        return media_kind(reference_file(item if isinstance(item, dict) else dict(file=item)))
    except ValueError:
        return 'image'


def number_problems(about, width, height, seconds, steps, fps=None):
    """[(field, what it takes, what it got)] for the numbers this model cannot be asked for."""
    side, found = about['side'], []
    for name, value in (('width', width), ('height', height)):
        if type(value) is not int or value % side['multiple'] or not side['min'] <= value <= side['max']:
            found.append((name, 'a multiple of %d from %d to %d' % (side['multiple'], side['min'], side['max']), value))
    if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
        found.append(('seconds', 'a length above 0', seconds))
    rates = [one['fps'] for one in about['rates']]
    if fps is not None and fps not in rates:
        found.append(('fps', ' or '.join('%g' % one for one in rates), fps))
    least, most = about['steps']['least'], about['steps']['most']
    if type(steps) is not int or steps < least or most and steps > most:
        found.append(('sampling/base_steps', 'at least %d' % least if not most else '%d to %d' % (least, most), steps))
    return found


def problems(value, path, diagnostic):
    """What this model cannot be asked for in a generate request (agent/schema.issues)."""
    identity = named(value)
    about = row(identity)
    if about is None:
        return [diagnostic(path + '/video_model', 'a video model of this FreeVideo', identity, reason='video_model_unknown')]
    found = []
    try:
        width, height = size_of(about, value)
    except (ValueError, TypeError, ZeroDivisionError):
        width, height = size_of(about, {})      # the shape is refused by the schema itself
    for name, allowed, got in number_problems(about, width, height, value.get('seconds', USUAL_SECONDS), _steps(about, value),
                                              value.get('fps')):
        found.append(diagnostic(path + '/' + name, allowed, got))
    if 'quality' in value:              # as_ours puts it aside: a name nobody knows is refused here as it is for H3
        from .agent import schema
        found += schema.issues(schema.generate.shared()['properties']['quality'], value['quality'], path + '/quality')
    for key, way in WAYS.items():
        if value.get(key) and not _does(about, way):
            found.append(dict(diagnostic(path + '/' + key, 'absent with this video model', value[key], reason='video_model_way'), way=way))
    media = value.get('media')
    if isinstance(media, dict):
        kinds = collections.Counter(map(reference_kind, media.get('references') or ()))
        for kind, count in kinds.items():
            most = (about['references'].get(kind) or {}).get('most', 0)
            if count > most:
                found.append(dict(diagnostic(path + '/media/references', 'at most %d of this kind with this video model' % most if most
                                             else 'without this kind for this video model', count, reason='video_model_media'), media=kind))
        for key, name in MEDIA.items():
            given = media.get(key)
            count = 0 if not given else len(given) if isinstance(given, list) else 1
            if count > about['takes'][name]:
                found.append(dict(diagnostic(path + '/media/' + key, 'at most %d with this video model' % about['takes'][name] if about['takes'][name]
                                             else 'absent with this video model', count, reason='video_model_media'), media=name))
    return found


def with_chosen(value, root):
    """(request, note): a request that names no video model is for the one chosen on this computer. What that model cannot make (a
    video that goes on from another, a second pass) is made with H3 as before, and the note says so."""
    if value.get('kind', 'generate') != 'generate' or value.get('video_model') is not None:
        return value, None
    from . import video_models
    identity = video_models.chosen(root)
    if identity == OWN:
        return value, None
    meant = dict(value, video_model=identity)
    if not problems(meant, '', lambda *args, **more: dict(more)):
        return meant, None
    if value.get('refine_from') is not None:
        return value, None                      # a second pass is always that of the model that made the preview
    return value, '%s cannot make this request in FreeVideo yet, so the video is made with %s.' % (row(identity)['label'], row(OWN)['label'])


def as_ours(value):
    """The request with everything this model has rules of its own for put aside, for the checks every request goes through."""
    out = {key: item for key, item in value.items() if key not in (
        'video_model', 'sampling', 'quality', 'level', 'level_must', 'level_set_aside', 'width', 'height', 'megapixels', 'seconds',
        'single', 'block_seconds', 'preview', 'refine_from', 'upscale_to', 'continue_from', 'part_prompts', 'first_frame_reference', 'fps')}
    media = out.get('media')
    if isinstance(media, dict) and media.get('middle'):
        out['media'] = {key: item for key, item in media.items() if key != 'middle'}
    return out


def only_its_own(request):
    """A canvas card's request of this model without the settings the card keeps for H3 (its second pass and parts), which are
    there again once the card goes back to H3."""
    out = {key: item for key, item in request.items() if key not in (
        'preview', 'single', 'block_seconds', 'part_prompts', 'first_frame_reference')}
    steps = (out.pop('sampling', None) or {}).get('base_steps')
    return dict(out, sampling=dict(base_steps=steps)) if steps is not None else out


def _way(about, value):
    """(steps, options) of a request: its own steps, else those of its quality level, which each model has for itself, and the way
    that level is made."""
    from . import comfy_bridge, levels
    own = (value.get('sampling') or {}).get('base_steps')
    if type(own) is not int:
        own = None          # refused by its own number
    for name in (value.get('level') or value.get('quality') or 'light', 'light'):       # a saved level that is gone: as the usual one
        said = levels.video_steps(comfy_bridge.installation_root, name, about['id'], own)
        if said:
            return said
    return own or about['steps']['usual'], None


# What a card keeps for H3, which another model has for itself or not at all.
H3_WAYS = ('pass', 'sampling', 'base_steps', 'refine_steps', 'step_cache', 'upscale_factor', 'level', 'level_values')
# The quality chosen on a card while another model was in use, by that model's id (app/src/core/modelInUse by_model), and what of it is asked for.
BY_MODEL, MODEL_WAYS = 'by_model', ('quality', 'level', 'level_values', 'base_steps')
LINKS = {'last': 'last', 'middle': 'middle', 'first': 'first', 'reference': 'references', 'sound': 'references', 'lora': 'lora'}


def cards_for(document, chosen):
    """The canvas as it is compiled where a video can be made with another model than H3. Each shot is made with the one it names
    (`video_model`), with H3 where it names none: `chosen` is what a request without a name is made with, so H3 is named then. A shot of
    another model is without what it keeps for H3 and without the links that model does not take; all of it stays on the canvas, and is
    there again with H3. A shot that goes on from a video is H3's where the model it names cannot, and one that makes a video again is."""
    from .canvas_objects import WANTED, card_table, link_list, source_kind
    table = card_table(document)
    of = {identity: named(card.get('settings') or {}) for identity, card in table.items() if card.get('type') == 'shot'}
    if chosen == OWN and not any(of.values()):
        return document
    about = {name: row(name) for name in set(of.values()) if name}
    ours = {link['to']['card'] for link in link_list(document) if link.get('enabled') is not False
            and (link['use'] == 'refine' or link['use'] == 'continue' and not ((about.get(of.get(link['to']['card'])) or {}).get('does') or {}).get('extend'))}

    def made_with(card):
        if card['id'] in ours or (card.get('settings') or {}).get('upscale_to') is not None:
            return None
        return about.get(of.get(card['id']))

    def fit(card):
        if card.get('type') != 'shot':
            return card
        settings, model = dict(card.get('settings') or {}), made_with(card)
        if model is None:
            if card['id'] not in ours and of[card['id']] and settings.get('upscale_to') is None:
                return card         # one this service does not know: the request says so
            return dict(card, settings=dict(settings, video_model=OWN)) if chosen != OWN or of[card['id']] else card
        does, own = model['does'], settings.pop(BY_MODEL, None)
        own = own.get(model['id']) if isinstance(own, dict) else None
        left = {*H3_WAYS, *(() if does['lora'] else ('loras',))}
        if settings.get('wants') in WANTED and not does.get(LINKS[WANTED[settings['wants']][1]]):
            left.add('wants')       # it waits for something this model has no place for
        kept = {key: value for key, value in settings.items() if key not in left}
        kept.update({key: own[key] for key in MODEL_WAYS if key in own} if isinstance(own, dict) else {})
        return dict(card, settings=kept)

    def drawn(link):
        way, target = LINKS.get(link['use']), table.get(link['to']['card'])
        model = made_with(target) if way and target is not None and target.get('type') == 'shot' else None
        if model is None:
            return link
        kinds, taken = model.get('references'), bool(model['does'].get(way))
        if taken and way == 'references' and kinds:
            source = table.get(link['from']['card'])
            kind = 'audio' if link['use'] == 'sound' else source_kind(source) if source else None
            taken = kind not in ('image', 'video', 'audio') or bool(kinds.get(kind))
        # A sound used as it is, and following a video by its depth, its lines or its first steps alone, are ways of H3's.
        if not taken or link.get('mode') == 'original' and not model['does'].get('as_is'):
            return dict(link, enabled=False)
        left = () if model['does'].get('guides') else ('depth', 'lines', 'early_steps')
        if ((kinds or {}).get('video') or {}).get('sound', True) is None:
            left += ('sound',)      # it never uses the sound of a reference video
        return {key: value for key, value in link.items() if key not in left}
    out = dict(document)
    for key, change in (('cards', fit), ('links', drawn)):
        held = document.get(key)
        out[key] = {at: change(one) for at, one in held.items()} if isinstance(held, dict) else [change(one) for one in held or ()]
    return out


def as_card(settings, request):
    """A shot card's settings for a saved request (canvas_legacy, recipe): one made with another model names it, and has its quality and
    steps where the card keeps those of that model."""
    model = named(request)
    if not model or settings is None:
        return settings
    steps = (request.get('sampling') or {}).get('base_steps')
    own = {**({'quality': request['quality']} if request.get('quality') else {}), **({'base_steps': steps} if steps is not None else {})}
    left = {*H3_WAYS, 'quality', 'single', 'block_seconds', 'first_frame_reference'}
    return dict({key: value for key, value in settings.items() if key not in left}, video_model=model, **({BY_MODEL: {model: own}} if own else {}))


def new_card(card):
    """A shot an assistant or a script adds, which is made with the video model chosen last (as one added on the page is)."""
    from . import comfy_bridge, video_models
    settings = card.get('settings')
    if card.get('type') != 'shot' or settings is not None and not isinstance(settings, dict) or {'video_model', 'upscale_to'} & set(settings or {}) \
            or card.get('versions') or card.get('ref'):
        return card
    try:
        chosen = video_models.chosen(comfy_bridge.installation_root())
    except Exception as error:      # noqa: BLE001 - without an answer it is H3's, as a card that names none
        import logging
        logging.warning('[FreeVideo] The video model in use could not be read (%s).', type(error).__name__)
        return card
    return card if chosen == OWN else dict(card, settings=dict(settings or {}, video_model=chosen))


def numbers(value):
    """What a job of this model is made with (agent/spec.normalize): one run of one pass, its frames counted the model's way."""
    from . import video_models
    about = row(named(value))
    width, height = size_of(about, value)
    seconds = float(value.get('seconds', USUAL_SECONDS))
    steps, options = _way(about, value)
    frames, rate = video_models.frames_for(about, seconds, value.get('fps'))
    return dict(video_model=named(value), width=width, height=height, seconds=seconds, quality=value.get('quality') or 'light', two_pass=False, preview=False,
                base_steps=steps, refine_steps=3, single=True, single_max_frames=frames, frames=frames, output_seconds=frames / rate, fps=rate,
                video_options=options)
