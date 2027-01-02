"""What FreeVideo knows of a model, in one file: model_sheets/<id>.json. With it and a few lines of `feed` a model is added; nothing of the
engine, the pages, the downloads, the placing in memory or the report is written for it.

Data only, in these fields; one that is missing, unknown or of another kind is said by name when the file is read:
    schema 1, id, label, kind (image, video), sound
    license {name, url, consent}: consent, whether a person agrees to it before the download. And for the page's list of the licenses, each left out where
        nothing is to be said: words, its name there, a text or {en, zh}; of {en, zh}, what the model is called there instead of the label; note {en, zh}, where and
        for what the model may be used; also [{of, name, url}], what comes with the model under a license of its own, of and name each a text or {en, zh}.
    files [{file, repo, revision, bytes, sha256} and, where they differ, remote_file, modelscope {repo, revision}]. Or, for a model with a `program`,
        the name of the list its download has already, a .json in freevideo_engine: a list is kept once.
    parts {text, model, decode}, each {class, config, weights, stored, dtype, blocks}:
        class   library:Name, a class of diffusers or transformers, or one of our own (freevideo_engine...:Name)
        config  what the class is made with, as its author's config.json has it
        weights the files it reads, as `files` names them; stored: plain, or int8-rows (rows of INT8 with a scale each: weight, weight_scale, comfy_quant)
        dtype   bf16 or fp32, what it is calculated in; what its class itself keeps in fp32 stays so (kept_exact)
        blocks  the lists of repeated layers in it, in the order they run: these are moved in and out, all else stays. Each {name} and, for the
                fast kernels, block, how such a layer is made in the words of BLOCK, with roles {role: name in the layer}, which of its matrices is which,
                and takes, what its forward is given. Without the three its own arithmetic runs.
                takes {main, turn, turn_as, modulation, parts, text, mask}: the names of its arguments, each only where there is one: what goes through all
                layers; the rotation of q and k, and what it is made of (TURNS: complex numbers, a pair (cos, sin), or such a pair with each number twice);
                what the modulation is made from; the text it attends to; the mask. An argument that is not named here has to be left out or None: with
                more than that the layer's own arithmetic runs. parts is the order of the modulation as it is cut: shift1, scale1 and gate1 of the
                attention, shift2, scale2 and gate2 of the part after it, without the shifts where there are none. Scales are added to 1. Its role
                `modulation` is a matrix that what is given goes through, or a table that it is added to.
        take    of `text` alone: {layer, template, most}: the layer whose output is used (-2: the last but one), raw or chat (chat-thinking: with its
                thinking on), and the tokens at most. Its tokenizer's files are in `files`, each in the folder tokenizer/.
        attention  of `model`, left out: exact. sage2: the one that is quicker and not exact, once films or pictures made with it were looked at.
        A part may be {own, weights} instead: module:name of a function of ours that loads it, for a model whose own fast way the plain one has not.
    program  of a video model that is made by more than the plain way, left out: by the plain one. null: by the engine itself; a name: by a process of its own
        from the folder of that name below <installation>/video-models (video_part). Every part of it is {own}.
    names [[pattern, replacement]]: from the names in the weights to those in the class, each applied to what the one before it left; [] when they are the same.
    sampling {method, steps {usual, least, most}, shift, guidance, negative}: steps: how often the model is run, which an author may count
        as one less than the number they write; negative: none, second-pass, each-layer (both in one pass, a layer
        at a time for the two), together (as one batch); and skip, the layers the negative one leaves out; sigmas, the noise of each step where it is a table of its own.
    does {side, size, takes, ways} and, for a video, rates and seconds, as video_models._row says them; a picture's `takes` is {references}.
        size {usual} in megapixels, and least, most, most_from_pictures, tiers {name: megapixels}, over {area, width, height}: above that area no side is longer.
        references {image, video, audio}, for a video: of each kind it takes, how many (most) and how long, as video_models._row says; left out: pictures alone.
        state {channels, cell, redraw_cell}, for a video: the shape of what a stopped video is kept as, and continued from.
        ways: what of the program's own ways to work it is connected to, of WAYS. What is not in it is not shown on the pages and not taken by the service.
    words  whose way of writing a description is kept to (prompt_vlm), null while there is none: then nothing offers to improve it.
    needs  {vendor: [...]}: the graphics cards it runs on, of VENDORS; on others it is not shown. And, for a model with a `program`, card_bytes: what of the card it takes
        at the least, which a video that stopped for want of it waits for; reads_disk: true where a video reads much of the model from the disk, again and
        again; first_read {weights, gb}: what the first step of a process just started reads with these weights.
    room   [{stage, fixed, each, per, measured}]: GiB, and GiB for each megapixel or token; measured {machine, version}, null: an estimate. Only chooses how it
        is placed, and refuses nothing.
    feed   module:Name of a model_run.Feed, which hands the inputs to the class; model_feeds/<name>.py is the place for it. Its `step` is always written,
        as each class has arguments of its own; null only where every part is {own}.
    page   of a picture model, and each of these left out where nothing is to be said: how the page shows it (scripts/page_models.py writes it there).
        place       where it stands in the lists, from 1; without one after the others
        short       its name without its maker's; without one the label
        use         {en, zh}: in a line what it is good at, in the words of the page, which are translated like all others
        no_card     {en, zh}: what is said where the computer has no card it runs on; without it the general words
        shares      whether it has files in common with the video models, which are then not fetched twice
        first_for   what the page goes to this model for when none is chosen, each at one model alone: any (nothing more is known: its sizes and its
                    number of pictures stand in), many (more pictures than that one takes), sketch, pose.
                    What only some can do, as changing an area, is in `ways`: then the page goes to one that can.
"""
import contextlib
import inspect
import json
import logging
import math
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent / 'model_sheets'
SCHEMA, KINDS, PARTS = 1, ('image', 'video'), ('text', 'model', 'decode')
LIBRARIES = ('diffusers', 'transformers')
NEGATIVE, PER = ('none', 'second-pass', 'each-layer', 'together'), ('megapixel', 'token')
STORED, DTYPES, TEMPLATES, ATTENTIONS = ('plain', 'int8-rows'), ('bf16', 'fp32'), ('raw', 'chat', 'chat-thinking'), ('exact', 'sage2')
BLOCK = dict(norm=('rms', 'layer'), norm_after=(True, False), qk=('none', 'rms', 'rms-all', 'layer'), turn=('none', 'halves', 'pairs'), gate=('none', 'silu'),
             cross=(True, False), modulation=('none', 'token', 'part', 'whole'), modulation_shift=(True, False), modulation_gate=('plain', 'tanh'))
TURNS = ('complex', 'cos-sin', 'cos-sin-twice')
WAYS = dict(image=('loras', 'mask', 'layout', 'cast_view'),       # LoRAs, a part of the picture painted over, a layout drawn first, a person from other sides
            video=('second_pass', 'extend', 'redraw', 'step_cache', 'fast', 'lora', 'preview', 'parts', 'swap'))
VENDORS = ('nvidia', 'amd', 'intel', 'apple')
ROLES = ('q', 'k', 'v', 'out', 'value', 'down')       # every such layer has these; `may`: gate where there is one, the norms, and the same of the attention to the text
ROLES_MAY = ('gate', 'qn', 'kn', 'norm1', 'norm2', 'norm1_after', 'norm2_after', 'modulation', 'cross_norm', 'cross_q', 'cross_k', 'cross_v', 'cross_out', 'cross_qn', 'cross_kn')
FIRST_FOR = ('any', 'many', 'sketch', 'pose')
NUMBER = (int, float)
LIST, REFERENCES = re.compile(r'([a-z_]+/)?[a-z0-9_-]+\.json'), ('image', 'video', 'audio')
URL = re.compile(r'https://\S+')
LIMITS = dict(least_seconds=NUMBER, most_seconds=NUMBER, all_seconds=NUMBER, sound=bool, from_voice=bool)
ID, SHA, CLASS = re.compile(r'[a-z0-9][a-z0-9.-]{0,60}'), re.compile(r'[0-9a-f]{64}'), re.compile(r'[a-z_][\w.]*:[A-Za-z_]\w*')
ARGUMENT = re.compile(r'[A-Za-z_]\w*')


class SheetError(ValueError):
    """The words name the field."""


def _fields(value, where, must, may=()):
    if not isinstance(value, dict):
        raise SheetError('%s: an object is expected' % where)
    missing, extra = sorted(set(must) - set(value)), sorted(set(value) - set(must) - set(may))
    if missing or extra:
        raise SheetError('%s: %s' % (where, '; '.join(filter(None, (missing and 'missing: ' + ', '.join(missing), extra and 'not known: ' + ', '.join(extra))))))


def _is(value, kinds, where, *, least=None, one_of=None, like=None, none=False):
    if value is None and none:
        return
    good = isinstance(value, kinds) and (isinstance(value, bool) == (kinds is bool)) and not (isinstance(value, float) and not math.isfinite(value))
    if not good or least is not None and value < least or one_of is not None and value not in one_of or like is not None and not like.fullmatch(value):
        raise SheetError('%s: %s is not what belongs here' % (where, json.dumps(value)[:80]))


def _list(value, where, *, some=True):
    if not isinstance(value, list) or some and not value:
        raise SheetError('%s: a list%s is expected' % (where, ' with something in it' if some else ''))
    return enumerate(value)


def listed(sheet):
    """The names of the files of a model, also where their list is kept elsewhere in the program: for tests. To be known a model needs no list."""
    rows = sheet['files']
    if isinstance(rows, str):
        rows = json.loads((Path(__file__).resolve().parent / rows).read_text(encoding='utf-8'))
    return {row['file'] for row in (rows['files'] if isinstance(rows, dict) else rows)}


def _files(rows):
    names = set()
    for at, row in _list(rows, 'files'):
        where = 'files[%d]' % at
        _fields(row, where, ('file', 'repo', 'revision', 'bytes', 'sha256'), ('remote_file', 'modelscope'))
        for key in ('file', 'repo', 'revision', *(('remote_file',) if 'remote_file' in row else ())):
            _is(row[key], str, '%s.%s' % (where, key))
        if row['file'] in names or any(part in ('', '.', '..') for part in row['file'].split('/')) or re.search(r'[\\:]', row['file']):
            raise SheetError('%s.file: %s is there twice, or is not a plain path' % (where, row['file']))
        names.add(row['file'])
        _is(row['bytes'], int, where + '.bytes', least=1)
        _is(row['sha256'], str, where + '.sha256', like=SHA)
        if 'modelscope' in row:
            _fields(row['modelscope'], where + '.modelscope', ('repo', 'revision'))
    return names


def _block(row, where):
    _fields(row, where, ('name',), ('block', 'roles', 'takes'))
    _is(row['name'], str, where + '.name')
    if len(row) == 1:
        return
    _fields(row, where, ('name', 'block', 'roles', 'takes'))             # one of them alone says nothing
    _fields(row['block'], where + '.block', BLOCK)
    for key, value in row['block'].items():
        _is(value, type(BLOCK[key][0]), '%s.block.%s' % (where, key), one_of=BLOCK[key])
    wanted = ROLES + (() if row['block']['gate'] == 'none' else ('gate',)) + (() if row['block']['qk'] == 'none' else ('qn', 'kn'))
    wanted += ('cross_q', 'cross_k', 'cross_v', 'cross_out') if row['block']['cross'] else ()
    _fields(row['roles'], where + '.roles', wanted, ROLES + ROLES_MAY)
    for key, value in row['roles'].items():
        _is(value, str, '%s.roles.%s' % (where, key))
    _takes(row['takes'], where + '.takes', row['block'])


def _takes(value, where, block):
    turned, modulated = block['turn'] != 'none', block['modulation'] != 'none'
    must = ('main',) + (('turn', 'turn_as') if turned else ()) + (('modulation', 'parts') if modulated else ()) + (('text',) if block['cross'] else ())
    _fields(value, where, must, ('mask',))
    names = [value[key] for key in value if key not in ('turn_as', 'parts')]
    for key in value:
        if key not in ('turn_as', 'parts'):
            _is(value[key], str, '%s.%s' % (where, key), like=ARGUMENT)
    if len(set(names)) != len(names):
        raise SheetError('%s: one argument is named twice' % where)
    _is(value.get('turn_as', TURNS[0]), str, where + '.turn_as', one_of=TURNS)
    if modulated:
        for at, part in _list(value['parts'], where + '.parts'):
            _is(part, str, '%s.parts[%d]' % (where, at))
        wanted = [kind + number for number in '12' for kind in (('shift',) if block['modulation_shift'] else ()) + ('scale', 'gate')]
        if sorted(value['parts']) != sorted(wanted):
            raise SheetError('%s.parts: each of %s once, in the order they are cut' % (where, ', '.join(wanted)))


def _weights(part, where, files):
    for at, file in _list(part['weights'], where + '.weights'):
        _is(file, str, '%s.weights[%d]' % (where, at))
        if files is not None and file not in files:       # None: their list is kept elsewhere (listed)
            raise SheetError('%s.weights[%d]: %s is not in files' % (where, at, file))


def _part(name, part, files):
    where = 'parts.' + name
    if isinstance(part, dict) and 'own' in part:
        _fields(part, where, ('own', 'weights'))
        _is(part['own'], str, where + '.own', like=CLASS)
        if not part['own'].startswith('freevideo_engine.'):
            raise SheetError('%s.own: %s is not ours' % (where, part['own']))
        _weights(part, where, files)
        return
    _fields(part, where, ('class', 'config', 'weights', 'stored', 'dtype', 'blocks', *(('take',) if name == 'text' else ())), ('attention',) if name == 'model' else ())
    _is(part['class'], str, where + '.class', like=CLASS)
    library = part['class'].split(':')[0]
    if library not in LIBRARIES and not library.startswith('freevideo_engine.'):
        raise SheetError('%s.class: %s is neither of %s nor ours' % (where, library, ', '.join(LIBRARIES)))
    _is(part['config'], dict, where + '.config')
    _weights(part, where, files)
    _is(part['stored'], str, where + '.stored', one_of=STORED)
    _is(part['dtype'], str, where + '.dtype', one_of=DTYPES)
    _is(part.get('attention', 'exact'), str, where + '.attention', one_of=ATTENTIONS)
    for at, row in _list(part['blocks'], where + '.blocks', some=name == 'model'):       # a decoder may have none: it is cut into tiles
        _block(row, '%s.blocks[%d]' % (where, at))
    if name == 'text':
        _fields(part['take'], where + '.take', ('layer', 'template', 'most'))
        _is(part['take']['layer'], int, where + '.take.layer')
        _is(part['take']['template'], str, where + '.take.template', one_of=TEMPLATES)
        _is(part['take']['most'], int, where + '.take.most', least=1)
        if not any(file.startswith('tokenizer/') for file in files):
            raise SheetError('files: the tokenizer of %s is not there: no file in tokenizer/' % where)


def _sampling(value):
    _fields(value, 'sampling', ('method', 'steps', 'shift', 'guidance', 'negative'), ('skip', 'sigmas'))
    _is(value['method'], str, 'sampling.method')
    steps = value['steps']
    _fields(steps, 'sampling.steps', ('usual', 'least', 'most'))
    _is(steps['least'], int, 'sampling.steps.least', least=1)
    _is(steps['usual'], int, 'sampling.steps.usual', least=steps['least'])
    _is(steps['most'], int, 'sampling.steps.most', least=steps['usual'], none=True)
    _is(value['shift'], NUMBER, 'sampling.shift', least=0, none=True)
    _is(value['guidance'], NUMBER, 'sampling.guidance', least=0, none=True)
    _is(value['negative'], str, 'sampling.negative', one_of=NEGATIVE)
    for at, layer in _list(value.get('skip', []), 'sampling.skip', some=False):
        _is(layer, int, 'sampling.skip[%d]' % at, least=0)
    for at, noise in _list(value.get('sigmas', [1.]), 'sampling.sigmas'):
        _is(noise, NUMBER, 'sampling.sigmas[%d]' % at, least=0)


def _does(value, kind):
    _fields(value, 'does', ('side', 'size', 'takes', 'ways', *(('rates', 'seconds') if kind == 'video' else ())), ('references', 'state') if kind == 'video' else ())
    _fields(value['side'], 'does.side', ('multiple', 'min', 'max'))
    for key, side in value['side'].items():
        _is(side, int, 'does.side.' + key, least=1)
    _fields(value['size'], 'does.size', ('usual',), ('least', 'most', 'most_from_pictures', 'tiers', 'over'))
    for key in ('usual', 'least', 'most', 'most_from_pictures'):
        _is(value['size'].get(key), NUMBER, 'does.size.' + key, least=.01, none=key not in value['size'])
    _is(value['size'].get('tiers', {}), dict, 'does.size.tiers')
    for key, size in value['size'].get('tiers', {}).items():
        _is(size, NUMBER, 'does.size.tiers.' + key, least=.01)
    if 'over' in value['size']:
        _fields(value['size']['over'], 'does.size.over', ('area', 'width', 'height'))
        for key, number in value['size']['over'].items():
            _is(number, int, 'does.size.over.' + key, least=1)
    takes = ('first', 'last', 'middle', 'references') if kind == 'video' else ('references',)
    _fields(value['takes'], 'does.takes', takes)
    for key, count in value['takes'].items():
        _is(count, int, 'does.takes.' + key, least=0)
    for at, way in _list(value['ways'], 'does.ways', some=False):
        _is(way, str, 'does.ways[%d]' % at, one_of=WAYS[kind])
    if kind == 'video':
        for at, rate in _list(value['rates'], 'does.rates'):
            _fields(rate, 'does.rates[%d]' % at, ('fps', 'step', 'plus', 'least', 'tail'))
            for key, number in rate.items():
                _is(number, NUMBER if key == 'fps' else int, 'does.rates[%d].%s' % (at, key), least=0 if key in ('plus', 'tail') else 1)
        _fields(value['seconds'], 'does.seconds', ('usual',))
        _is(value['seconds']['usual'], NUMBER, 'does.seconds.usual', least=.1)
        _fields(value.get('references', {}), 'does.references', (), REFERENCES)
        for name, limit in value.get('references', {}).items():
            where = 'does.references.' + name
            _fields(limit, where, ('most',), LIMITS)
            _is(limit['most'], int, where + '.most', least=1)
            for key, kinds in LIMITS.items():
                if key in limit:
                    _is(limit[key], kinds, '%s.%s' % (where, key), least=None if kinds is bool else 0)
        if 'state' in value:
            _fields(value['state'], 'does.state', ('channels', 'cell', 'redraw_cell'))
            for key, number in value['state'].items():
                _is(number, int, 'does.state.' + key, least=1)


def _needs(value, program):
    _fields(value, 'needs', ('vendor',), ('card_bytes', 'reads_disk', 'first_read') if program else ())
    for at, vendor in _list(value['vendor'], 'needs.vendor'):
        _is(vendor, str, 'needs.vendor[%d]' % at, one_of=VENDORS)
    _is(value.get('card_bytes'), NUMBER, 'needs.card_bytes', least=1, none='card_bytes' not in value)
    _is(value.get('reads_disk', False), bool, 'needs.reads_disk')
    if 'first_read' in value:
        _fields(value['first_read'], 'needs.first_read', ('weights', 'gb'))
        _is(value['first_read']['weights'], str, 'needs.first_read.weights')
        _is(value['first_read']['gb'], NUMBER, 'needs.first_read.gb', least=0)


def _page_words(value, where, plain=False):
    """A text in the words of the page, {en, zh}; with `plain` also one that is the same in every language, such as a name."""
    if plain and isinstance(value, str):
        value = {'': value}
    else:
        _fields(value, where, ('en', 'zh'))
    for language, words in value.items():
        _is(words, str, '.'.join(filter(None, (where, language))), like=re.compile(r'\S.*'))


def _license(value):
    _fields(value, 'license', ('name', 'url', 'consent'), ('words', 'of', 'note', 'also'))
    _is(value['name'], str, 'license.name')
    _is(value['url'], str, 'license.url', like=URL)
    _is(value['consent'], bool, 'license.consent')
    for key in ('words', 'of', 'note'):
        if key in value:
            _page_words(value[key], 'license.' + key, plain=key == 'words')
    for at, row in _list(value.get('also', []), 'license.also', some=False):
        where = 'license.also[%d]' % at
        _fields(row, where, ('of', 'name', 'url'))
        _page_words(row['of'], where + '.of', plain=True)
        _page_words(row['name'], where + '.name', plain=True)
        _is(row['url'], str, where + '.url', like=URL)


def _page(value):
    _fields(value, 'page', (), ('place', 'short', 'use', 'no_card', 'shares', 'first_for'))
    _is(value.get('place', 1), int, 'page.place', least=1)
    _is(value.get('short', ''), str, 'page.short')
    for key in ('use', 'no_card'):
        if key in value:
            _page_words(value[key], 'page.' + key)
    _is(value.get('shares', False), bool, 'page.shares')
    for at, reason in _list(value.get('first_for', []), 'page.first_for', some=False):
        _is(reason, str, 'page.first_for[%d]' % at, one_of=FIRST_FOR)


def check(sheet):
    """The sheet itself, once every field is what it must be."""
    _fields(sheet, 'the file', ('schema', 'id', 'label', 'kind', 'sound', 'license', 'files', 'parts', 'names', 'sampling', 'does', 'words', 'needs', 'room', 'feed'), ('program', 'page'))
    _is(sheet['schema'], int, 'schema', one_of=(SCHEMA,))
    _is(sheet['id'], str, 'id', like=ID)
    _is(sheet['label'], str, 'label')
    _is(sheet['kind'], str, 'kind', one_of=KINDS)
    _is(sheet['sound'], bool, 'sound')
    _license(sheet['license'])
    program = 'program' in sheet
    _is(sheet.get('program'), str, 'program', like=ID, none=True)
    if program and isinstance(sheet['files'], str):
        files = _is(sheet['files'], str, 'files', like=LIST)        # None: what it lists is not looked at here
    else:
        files = _files(sheet['files'])
    _fields(sheet['parts'], 'parts', PARTS)
    if sheet['kind'] == 'video' and program != all(isinstance(part, dict) and 'own' in part for part in sheet['parts'].values()) or program and sheet['kind'] != 'video':
        raise SheetError('program: it belongs to a video model whose every part is {own}, and to no other')
    for name in PARTS:
        _part(name, sheet['parts'][name], files)
    for at, pair in _list(sheet['names'], 'names', some=False):
        if not isinstance(pair, list) or len(pair) != 2 or not all(isinstance(text, str) for text in pair):
            raise SheetError('names[%d]: [pattern, replacement] is expected' % at)
        try:
            re.compile(pair[0])
        except re.error as error:
            raise SheetError('names[%d]: %s' % (at, error)) from None
    _sampling(sheet['sampling'])
    _does(sheet['does'], sheet['kind'])
    _is(sheet['words'], str, 'words', none=True)
    _needs(sheet['needs'], program)
    for at, row in _list(sheet['room'], 'room', some=False):
        where = 'room[%d]' % at
        _fields(row, where, ('stage', 'fixed', 'each', 'per', 'measured'))
        _is(row['stage'], str, where + '.stage', one_of=PARTS)
        _is(row['fixed'], NUMBER, where + '.fixed', least=0)
        _is(row['each'], NUMBER, where + '.each', least=0)
        _is(row['per'], str, where + '.per', one_of=PER)
        if row['measured'] is not None:
            _fields(row['measured'], where + '.measured', ('machine', 'version'))
    _is(sheet['feed'], str, 'feed', like=CLASS, none=True)
    if 'page' in sheet:
        if sheet['kind'] != 'image':
            raise SheetError('page: only a picture model has it')
        _page(sheet['page'])
    return sheet


def read(path):
    path = Path(path)
    try:
        sheet = check(json.loads(path.read_text(encoding='utf-8')))
    except (SheetError, ValueError) as error:
        raise SheetError('%s: %s' % (path.name, error)) from None
    if sheet['id'] != path.stem:
        raise SheetError('%s: id: the file is named for another model than %s' % (path.name, sheet['id']))
    return sheet


def sheets(root=None):
    """{id: sheet} of every model described so. One that cannot be read is an error: for tests and tools."""
    return {path.stem: read(path) for path in sorted(Path(root or ROOT).glob('*.json'))}


_said = set()       # what was logged of the sheets left out


def offered(root=None, program=False):
    """The same for what people are shown, of the models the plain way makes, or with `program` of those that have one: a sheet that cannot be
    read, or whose license asks for a consent that no page asks for yet, is left out alone, and the log says so once."""
    found = {}
    for path in sorted(Path(root or ROOT).glob('*.json')):
        try:
            sheet = read(path)
            if ('program' in sheet) != program:
                continue
            if sheet['license']['consent'] and not program:         # those with a program have their page that asks
                raise SheetError('license.consent: no page asks for it yet')
            found[path.stem] = sheet
        except (OSError, ValueError) as error:
            if (path, str(error)) not in _said:
                _said.add((path, str(error)))
                logging.error('[FreeVideo] The model described in %s is left out: %s', path.name, error)
    return found


def find(name, root=None):
    """The sheet of this name; another model never stands in for one that is not known."""
    path = Path(root or ROOT) / ('%s.json' % name)
    if not isinstance(name, str) or not ID.fullmatch(name) or not path.is_file():
        raise SheetError('This version of FreeVideo does not know the model %s.' % json.dumps(str(name)[:80]))
    return read(path)


def renamed(sheet, name):
    """The name in the class of a weight as its file has it."""
    for pattern, replacement in sheet['names']:
        name = re.sub(pattern, replacement, name)
    return name


# What follows needs torch and the libraries: for the process that runs the model, and for tests.

def made_of(part):
    """The class a part names."""
    import importlib
    module, _, name = part.get('class', part.get('own')).partition(':')
    try:
        return getattr(importlib.import_module(module), name)
    except (ImportError, AttributeError):
        raise SheetError('parts: %s is not there' % part.get('class', part.get('own'))) from None


@contextlib.contextmanager
def _no_weights():
    """Every weight a module takes on has its shape alone and no memory, and none is filled. What a class calculates when it is made, such as the
    tables of its rotary embedding, is no weight and in no file: it is there as usual."""
    import torch
    from torch import nn
    register, fills = nn.Module.register_parameter, {name: getattr(nn.init, name) for name in dir(nn.init) if name.endswith('_') and not name.startswith('_')}

    def light(self, name, value):
        bare = type(value) is nn.Parameter and not value.is_meta        # one that is already bare stays itself: two modules may share it
        register(self, name, nn.Parameter(value.to('meta'), requires_grad=False) if bare else value)
    nn.Module.register_parameter = light
    for name in fills:
        setattr(nn.init, name, lambda tensor, *rest, **named: tensor)
    try:
        with torch.no_grad():
            yield
    finally:
        nn.Module.register_parameter = register
        for name, fill in fills.items():
            setattr(nn.init, name, fill)


def empty(part):
    """The part as its class makes it, without its weights. Not beside another thread that makes a model."""
    if 'own' in part:
        raise SheetError('parts: %s loads it itself: there is no class to make' % part['own'])
    cls = made_of(part)
    try:
        with _no_weights():
            return (cls(cls.config_class(**part['config'])) if part['class'].startswith('transformers:') else cls(**part['config'])).eval()
    except TypeError as error:          # a word of the config this version of the class does not know: it is not passed over
        raise SheetError('parts: %s: %s' % (part['class'], error)) from None


def kept_exact(model):
    """Names of the modules its class keeps in fp32 whatever the rest is calculated in."""
    return tuple(getattr(type(model), '_keep_in_fp32_modules', None) or ())


def blocks(part, model):
    """The repeated layers in the order they run, [(name, layer, its row in `blocks`)]; the matrices named by their roles are there."""
    from torch.nn import ModuleList
    rows = []
    for row in part['blocks']:
        layers = _inside(model, row['name'])
        if not isinstance(layers, ModuleList) or not len(layers):
            raise SheetError('parts: %s has no list of layers named %s' % (part['class'], row['name']))
        for at, layer in enumerate(layers):
            for role, name in row.get('roles', {}).items():
                if _inside(layer, name) is None:
                    raise SheetError('parts: %s.%d of %s has no %s, named as its %s' % (row['name'], at, part['class'], name, role))
            arguments = inspect.signature(layer.forward).parameters
            takes = {key: name for key, name in row.get('takes', {}).items() if key not in ('turn_as', 'parts')}
            for key, name in takes.items() if not any(one.kind is one.VAR_KEYWORD for one in arguments.values()) else ():
                if name not in arguments:
                    raise SheetError('parts: %s.%d of %s is not given %s, named as its %s' % (row['name'], at, part['class'], name, key))
            rows.append(('%s.%d' % (row['name'], at), layer, row))
    return rows


def _inside(module, name):
    for word in name.split('.'):
        module = getattr(module, word, None) if not word.isdigit() else module[int(word)] if int(word) < len(module) else None
        if module is None:
            return None
    return module


def unfilled(sheet, model, names):
    """(tensors of the class that no weight fills, weights that fill none), for the names in its files."""
    filled, want = {name for name, _ in model.named_parameters()}, set(model.state_dict())
    want -= {name for name, _ in model.named_parameters(remove_duplicate=False)} - filled       # a shared one is filled under its first name
    have = {renamed(sheet, name) for name in names}
    return sorted(want - have), sorted(have - set(model.state_dict()))
