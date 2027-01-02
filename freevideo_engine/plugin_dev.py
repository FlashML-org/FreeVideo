"""Tools for whoever makes a plugin, a person or their agent.

  check(folder)   one pass over a plugin folder: manifest, dependency rules, the load checks, what the page code calls, and
                  a smoke load. Returns [{where, problem, fix}], one short row per problem, [] when there is none.
  api(name)       the one-line usage of one name of the interface, or the list of names.
  new(folder, id) a plugin folder made from the example, ready to change.
Every answer is short and structured on purpose: whoever reads it reads it whole."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import plugin_accelerations, plugin_environment, plugin_guard, plugin_pieces, plugin_rules, plugin_skills, plugin_video_kit, plugin_web_form, plugin_wording, plugin_workflows
from .plugin_registry import FIRST_VERSION

# What a plugin's page module is given as `fv` (kept equal to app/src/plugins/api.ts by tests/test_plugin_dev.py):
# name -> usage. The first line of each is what `api` answers; nothing here is read at run time by the page.
PAGE = {
    'settings.add': "fv.settings.add({key, type: 'toggle'|'number'|'choice'|'text', label: {en, zh}, default, min?, max?, options?}[]): adds rows to the plugin's settings",
    'settings.get': 'fv.settings.get(key): the current value of one of the plugin\'s settings',
    'settings.set': 'fv.settings.set(key, value): changes one of the plugin\'s settings',
    'settings.onChange': 'fv.settings.onChange(key, (value) => void): called when that setting changes',
    'commands.add': 'fv.commands.add([{id, label: {en, zh}, run, keywords?}]): rows of the command search',
    'menus.canvas': 'fv.menus.canvas(at => [{id, label, run}]): rows in the canvas menu; read at.x and at.y (where it was opened) inside run, they are not known before',
    'menus.card': 'fv.menus.card((card) => [{id, label, run}]): rows in a card\'s menu; return [] for cards that are not yours',
    'panels.add': 'fv.panels.add({id, title, view({card})}): a side panel; view returns fv.ui nodes that FreeVideo draws (card: the selected one or null)',
    'cards.type': 'fv.cards.type({name, label, hint, category, settings, view({card, update})}): a card kind drawn from the fv.ui nodes view returns; update(settings patch) keeps what a person changed; returns its type name for fv.canvas.add',
    'cards.badge': 'fv.cards.badge((card) => string | null): a short text beside a card\'s title',
    'events.on': 'fv.events.on("plugin.<id>.<name>", (message) => void): one of the plugin\'s own messages from its engine part',
    'engine.fetch': 'fv.engine.fetch(path, init?): fetch of the plugin\'s own engine routes (api.route); no other address',
    'canvas.add': 'fv.canvas.add({type, x?, y?, settings?}): puts a card on the canvas; returns its id (a string)',
    'canvas.card': 'fv.canvas.card(id): a copy of one card',
    'canvas.cards': 'fv.canvas.cards(): copies of the cards of the canvas',
    'canvas.onChange': 'fv.canvas.onChange((ids) => void): called when cards change',
    'canvas.update': 'fv.canvas.update(id, {settings?, title?, text?}): changes a card',
    'redraw': 'fv.redraw(cardId?): asks FreeVideo to call the views of that card (or all of them) again',
    'ui.row': "fv.ui.row([nodes], {gap: 's'|'m'|'l', align: 'start'|'center'|'end'|'between'}): nodes side by side (they wrap)",
    'ui.column': "fv.ui.column([nodes], {gap, align}): nodes one under another",
    'ui.heading': 'fv.ui.heading(words): a small heading',
    'ui.text': "fv.ui.text(words, {quiet?, tone: 'normal'|'warn'|'error', lines: 1|2|3}): a paragraph; lines cuts it short (full text on hover)",
    'ui.divider': 'fv.ui.divider(): a thin line',
    'ui.list': 'fv.ui.list([nodes]): rows with a line between them',
    'ui.number': 'fv.ui.number({label, value, min?, max?, step?, on: (value) => void}): a number box',
    'ui.slider': 'fv.ui.slider({label, value, min, max, step?, unit?, on}): a slider with its value beside it',
    'ui.toggle': 'fv.ui.toggle({label, value, on}): a switch',
    'ui.choice': "fv.ui.choice({label, value, options: [string | {value, label}], on}): one of some (segments when 4 or fewer short ones)",
    'ui.field': 'fv.ui.field({label, value, on}): a line of text to type',
    'ui.pick': "fv.ui.pick({label, value: {id, name} | null, accept: 'image'|'video'|'audio'|'any', on}): a person chooses a work or a file of that kind; on gets {id} (FreeVideo shows its file's name), and the engine part reads it with api.material(id)",
    'ui.image': "fv.ui.image({src: a path of the plugin's own routes or a media id (one of the card's own, or one a person picked for it), alt}) or fv.ui.image({bitmap: an OffscreenCanvas or ImageBitmap at most 4096x4096, alt}): a picture",
    'ui.audio': "fv.ui.audio({src: a path of the plugin's own routes or a media id (one of the card's own, or one a person picked for it), label}): a sound with a play key and its waveform",
    'ui.video': "fv.ui.video({src: a path of the plugin's own routes or a media id (one of the card's own, or one a person picked for it), label}): a video, played when the person presses play",
    'ui.progress': 'fv.ui.progress({value: 0..1 or null for not known, label?}): a bar and a line of status under it',
    'ui.button': "fv.ui.button({label, kind: 'plain'|'fill'|'quiet'|'danger', on: () => void, disabled?: words why, icon?, aria?, confirm?: {title, body}}): a key; one fill per view; danger asks first",
    't': 'fv.t(en, zh): the words in the person\'s language',
    'api': 'fv.api: the interface number (1)',
    'plugin': 'fv.plugin: {id, name, version} of this plugin',
}
ENGINE = {
    'node': "api.node(name, label=, inputs=[{name, type, ...}], outputs=[...], run=fn, gpu=False): a card type; run(values) -> {output name: value}; types: text, number (optional min, max, step: with min and max the page draws a slider, except for a seed or more than 1000 steps, which are typed), boolean, choice (options=[...], at most 50), image/video/audio/file (a media file's path; run in the queue); mask (a grey picture; interface 2); color ('#rrggbb', needs a default; interface 2); time (seconds, or None when left empty; interface 2). Interface 2 (\"api\": 2 in plugin.json, which `new` writes for a node; interface 1 ignores these keys) also has, on a media input, optional=True (None when empty) or many={'min': 1, 'max': 8} (a list in the person's order), on a mask input of='<picture input>', and on a text output as='card'; a setting may have main=True (shown on the card, two sliders and two others at most; the rest, and a seed always, are under More settings), when={'<choice or switch>': value or values} (needs a default, but for a file or a time; hidden ones reach run as their default), group, on a number unit, and on one number ring={'x': 'cx', 'y': 'cy'}: a circle the person drags on the picture, the number its radius in percent of the shorter side (min and max within 0 to 100), cx and cy two numbers from 0 to 100, its middle in percent of the width and the height; one output may be main=True (the card shows it); node(example='examples/x.jpg') is the card's picture before a run; node(category='look') is where people find it, by what they want to do: content (the things in the picture change: taken away, moved, swapped, redrawn), look (they stay, their look, frame or speed changes), sound (music too), text (subtitles and words), export, guide (references and control) (without one, or with another word: with the others); node(hint={'en': ..., 'zh': ...}) is one line under its name in lists, at most 80 characters; node(ask=fn) (interface 2) asks the prompt model on this computer one question before the run, which finds the answer as context.answer, a flat {name: words, number or true/false}, or None: always do something sensible with None. fn may return a list of two questions: the answer is then a list as long, None for the one without; node(again=True) lets a person have the same thing made another way: context.again (and given['again'] in ask) counts from 0, and an input named seed is moved on by itself; node(described='after') names the part of the answer that describes the whole picture after the edit: the person can read it and write their own, and run then finds theirs there (of two questions, in the first answer). context.described is what the person wrote, to be used as it is, or None where they wrote nothing. node(look=fn) (interface 2, a video-edit node with again=True): where the person's own agent is linked to the card, it looks at the video that was made; fn(given, answer) returns {'told': what the pictures show, 'questions': [{'text': a yes-or-no question, 'good': 'yes' or 'no', 'must': True or False}], 'at': [up to three shares of the length, 0 to 1]} or None; FreeVideo shows it the marked part before and after at these moments, and where a question that must be good is not, the node runs again with context.again one higher, three videos at most, and the best stays. fn(given) returns {'system': the rules, 'text': the question, 'pictures': [at most two input names]} or None; given has the settings, for a video the words it was made from, for a marked place True or False; with a second argument run(values, context) context.out is the folder media outputs go in, and the output value is the file's path in it (interface 2: image .png or .jpg, video .mp4, mask .png; an animated GIF or WebP is a file output with accept=['.gif', '.webp']). A label (the node's, a port's) is a string or {'en': ..., 'zh': ...} (en required: the page shows its own language, else en); a choice's options are strings or {'value': 'film', 'label': {'en': 'Film', 'zh': '胶片'}}; a file port needs accept=['.cube']; a text OUTPUT meant for the person (a note) may be {'en': ..., 'zh': ...} too, the page shows its own language. Media: there is no ffmpeg, use PyAV (copy a stream with add_stream_from_template to keep the sound). Models: declare them in plugin.json (model)",
    'context': "run(values, context), interface 2: context.out (a pathlib.Path, the folder media outputs go in); context.progress(done / total): how far it is, 0 to 1; raise context.refuse({'en': ..., 'zh': ..., 'values'?: {...}}, next={'en': ..., 'zh': ...}, at='<input>'): what is wrong with what was given and how to put it right, as the card says it. A run the person stops is ended from outside: nothing to check for",
    'preview': "api.node(..., preview=fn) (api 2): the card's large picture with the settings as they are, drawn again while the person moves a slider; fn(values, context) gets the settings as run does, a picture or video as a numpy array height x width x 3 uint8 (a mask height x width; a sound or a file is None), and returns such an array; context.opacity['<input>'] is how opaque each pixel is (height x width, uint8), None where all of it is: where the run keeps that, return it as a fourth channel; the picture is made smaller first: multiply sizes in pixels by context.scale; the random numbers of random, numpy.random and torch start the same each time; no files, no network, no graphics card, no model. Within a tenth of a second it follows the slider, within 3 seconds it comes when the slider is let go; leave it out where that cannot be",
    'material': "api.material(id) -> Path: the work or file a person chose for this plugin with a pick node of its page (the id its on() was given), read only; PermissionError for any other",
    'route': "api.route(method, path, handler): GET/POST/PUT/DELETE under /freevideo/plugins/<id>/api/<path>; handler(request) -> JSON-able value",
    'download': "api.download(urls, sha256, size, mirror=None, name=None) -> Path: a file known only while the node runs, such as a font chosen by the words (a model is declared in plugin.json instead: model), fetched like FreeVideo's own (the person's download order, resume, SHA-256 check, progress in the model download's style). urls: https addresses of one file; mirror: its ModelScope address; it goes in paths.model_root()/<plugin name>/ (owner__name for a plugin not made by FreeVideo) and a file already there that matches is returned as is. Call it from run(), never at load; a failure is one sentence for the person",
    'workflow': "plugin.json \"workflows\": the examples, each put on the canvas with one press and ready to run; every node is in at least one (needed to publish). A try with example true and no picture, video or sound in inputs writes one, with its row here; with a canvas at hand, one can be saved from it. [{\"file\": \"workflows/one.freevideo.json\" (on the canvas: select the cards, save as a workflow, then as a file), \"label\": {\"en\": ..., \"zh\": ...}, \"picture\": \"workflows/one.jpg\" (what it made, 16:9, 640 wide or more, no words on it, at most 1 MB; one that makes a sound has none), \"media\": {\"c0\": {\"file\": \"workflows/street.mp4\", \"from\": \"who made it\", \"licence\": \"CC0-1.0\"}}}]. The file holds no media: media gives each empty picture, video or sound card its file, by the card's key in the file. Each at most 20 MB, and only what may be passed on. A label says what it does: at most 10 characters in Chinese, 34 in other languages. Only FreeVideo's cards and this plugin's own; no LoRA and no character",
    'skill': "plugin.json \"skills\": ways to word a prompt, listed for the prompt enhancement while the plugin is on; no code is needed. [{\"file\": \"skills/rain.md\" (.md or .txt, UTF-8, at most 64 KB; the first 8 KB of all that are chosen are read), \"label\": {\"en\": \"Rain at night\", \"zh\": \"...\"}, \"lang\"?: \"zh\" or \"en\" (listed in pages of that language alone)}], at most 20. Say how to film and word it, never what happens in it; it cannot change a setting or use a tool.",
    'model': "api.model(name) -> Path: the folder of a model plugin.json declares, its files under the names declared there, checked. plugin.json (api 2): \"models\": [{\"name\": \"birefnet\", \"licence\": {\"name\": \"MIT\", \"restricted\": false (true: no commercial use), \"url\"?: ...}, \"files\": [{\"file\": \"model.safetensors\", \"url\": \"https://huggingface.co/...\", \"mirror\"?: its ModelScope address, \"sha256\": ..., \"bytes\": ...}], \"nodes\"?: [the nodes that need it; all when left out], \"when\"?: \"asked\" (fetched only when the code calls api.model: one of two sizes, say)}]. FreeVideo says the size and the licence before a run and fetches the files before the node takes the graphics card. Never change a file in the folder: other plugins may use the same one. Data formats only (.safetensors, .onnx, .gguf, .json, .txt); .pt, .ckpt and .bin are not taken into the plugin list",
    'dubbing_backend': 'api.dubbing_backend(name, "module:Class"): official plugins only',
    'register': 'def register(api): in the engine entry; called once when the plugin loads',
    **plugin_video_kit.USAGE,
}
MANIFEST = ('plugin.json: icon: "icon.png" (a square PNG of 16 to 512 px, or an SVG, at most 64 KB, inside the folder; the plugin list shows only a PNG; draw what the plugin does in white lines on a coloured rounded square, from the SVG under "The icon" in the guide), id (= folder name), name, version (x.y.z), api: 2 (1 is enough without a node), '
            'usage: {text: "1. ...\\n2. ...", pictures?: [up to 3 PNG/JPEG/WebP files in the folder]} (how to use it, 2 to 4 numbered steps, plain text, at most 1000 characters; i18n.<language>.usage: the same text in that language), '
            'author?, description?, kinds?: ["feature"|"setting"|"model"|"node"] (none for a plugin of workflows or skills alone), workflows? (fv plugin api workflow), skills? (fv plugin api skill), web: {entry: "web/index.js"}?, engine: {entry: "engine.py"}?, '
            'needs? {"<owner>/<name>": ">=1.0.0"} (other plugins it uses, installed with it), licence? (SPDX id, such as "MIT"), permissions?: ["network"|"files"|"commands"], domains?: [every host, with network], models?, fonts?, '
            'requires_freevideo? (">=' + FIRST_VERSION + '"), '
            'requirements.txt for packages (never torch or the packages FreeVideo installs with a version); requirements?: "my_plugin/requirements.txt" names another file, '
            'where the one at the top of the repository is for working on it, false: none')


def api(name=None):
    """One name's usage as a line, or every name with its group."""
    if not name:
        return dict(page=sorted(PAGE), engine=sorted(ENGINE), manifest='fv plugin api manifest')
    name = str(name).removeprefix('fv.').removeprefix('api.')
    if name == 'manifest':
        return dict(usage=MANIFEST)
    for table in (PAGE, ENGINE):
        if name in table:
            return dict(usage=table[name])
    group = sorted(key for key in PAGE if key.startswith(name + '.'))
    if group:
        return dict(group=name, names=group, usage=[PAGE[key] for key in group])
    # A type, a key of plugin.json, a part of `context`: said in the usage of another name.
    word = re.compile(r'(?:(?<![\w.])|(?<=context\.))%s(?!\w)' % re.escape(name.removeprefix('context.')), re.I)
    part = [key for key, usage in dict(ENGINE, manifest=MANIFEST, **PAGE).items() if word.search(usage)][:4]
    return dict(error='no such name', fix='it is a part of: %s; ask for that' % ', '.join(part) if part and len(name) > 2 else 'fv plugin api lists the names')


def _host():
    from . import plugin_host
    return plugin_host


def valid_id(value):
    """Whether `value` is an id this FreeVideo accepts: <owner>/<name> (and, from the older host, a bare name)."""
    host = _host()
    if not isinstance(value, str):
        return False
    return host.plugin_id(value) is not None if hasattr(host, 'plugin_id') else bool(host.ID.fullmatch(value))


def folder_for(value):
    """The folder name the host keeps this id in: <owner>__<name> (the bare name on the older host)."""
    host = _host()
    return host.folder_name(host.plugin_id(value)) if hasattr(host, 'folder_name') and hasattr(host, 'plugin_id') else value


def raw_id(folder):
    try:
        value = json.loads((Path(folder) / 'plugin.json').read_text(encoding='utf-8')).get('id')
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) else None


def staged(folder, directory):
    """A copy of the plugin in `directory` under the folder name the host expects (the work folder may be named anything)."""
    value = raw_id(folder)
    target = Path(directory) / (folder_for(value) if valid_id(value) else Path(folder).name)
    shutil.copytree(folder, target, symlinks=False, ignore=shutil.ignore_patterns('.git', '__pycache__', 'node_modules', '.deps', '.deps-*'))
    return target


def _in_plugins(folder):
    """Whether the folder stands in the plugins folder itself, where FreeVideo reads it under its own name."""
    try:
        return Path(folder).resolve().parent == _host().root().resolve()
    except OSError:
        return False


def _row(where, problem, fix):
    return dict(where=where, problem=problem, fix=fix)


def _manifest(folder, hints):
    rows = []
    path = folder / 'plugin.json'
    if not path.is_file() and not (folder / 'pyproject.toml').is_file():
        return [_row('plugin.json', 'missing', 'fv plugin api manifest')], None
    try:
        raw = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else None
    except ValueError as error:
        return [_row('plugin.json', 'not valid JSON: %s' % str(error)[:60], 'fix the syntax')], None
    host_ = _host()
    if raw is not None:
        for key in ('id', 'name', 'version'):
            if not isinstance(raw.get(key), str) or not raw[key].strip():
                rows.append(_row('plugin.json', '%s missing' % key, 'add "%s": "..."' % key))
        if isinstance(raw.get('id'), str) and not valid_id(raw['id']):
            rows.append(_row('plugin.json', 'id %r is not <owner>/<name>' % raw['id'], 'owner = your GitHub name, name = lower case letters, digits and -; e.g. "me/film-grain"'))
        if isinstance(raw.get('version'), str) and not re.fullmatch(r'\d+\.\d+\.\d+([-+][0-9A-Za-z.-]+)?', raw['version']):
            hints.append(_row('plugin.json', 'version %r is not x.y.z' % raw['version'], 'use 1.0.0'))
        if isinstance(raw.get('id'), str) and '/' not in raw['id'] and hasattr(host_, 'plugin_id') and not _official(folder):
            rows.append(_row('plugin.json', 'id %r has no owner; a bare name is read as freevideo/%s' % (raw['id'], raw['id']), 'use <owner>/<name>, the owner being the GitHub account that publishes it'))
        if type(raw.get('api')) is not int or raw['api'] not in (1, 2):
            rows.append(_row('plugin.json', 'api must be 1 or 2', 'add "api": 2 (1 has no optional or several-item inputs)'))
        elif raw.get('models') is not None:
            from . import plugin_models
            wrong = 'models needs "api": 2' if raw['api'] < 2 else plugin_models.problem(raw['models'])
            if wrong:
                rows.append(_row('plugin.json', wrong if wrong.startswith('models') else 'models: ' + wrong, 'fv plugin api model'))
        if valid_id(raw.get('id')) and _in_plugins(folder) and host_.id_of_folder(folder.name) != host_.plugin_id(raw['id']):
            rows.append(_row('plugin.json', 'FreeVideo does not load it: the folder %s is not named after the id %s' % (folder.name[:80], raw['id']),
                             'rename the folder to %s' % folder_for(raw['id'])))
        if raw.get('needs') is not None:
            from . import plugin_needs
            wrong = plugin_needs.problem_of(raw['needs'], raw.get('id'))
            if wrong:
                rows.append(_row('plugin.json', wrong, '"needs": {"<owner>/<name>": ">=1.0.0"}'))
        for key, kind in (('web', 'entry'), ('engine', 'entry')):
            entry = (raw.get(key) or {}).get(kind) if isinstance(raw.get(key), dict) else None
            if entry and not (folder / entry).is_file():
                rows.append(_row('plugin.json', '%s.%s %s does not exist' % (key, kind, entry), 'create the file or remove the key'))
        files = (raw.get('web') or {}).get('files') if isinstance(raw.get('web'), dict) else None
        if files is not None:
            if not isinstance(files, list) or len(files) > 20:
                rows.append(_row('plugin.json', 'web.files is not a list of at most 20 paths', 'list the scripts in web/, in the order they load'))
            else:
                for item in files:
                    if not (isinstance(item, str) and item.startswith('web/') and item.endswith('.js') and '..' not in item and (folder / item).is_file()):
                        rows.append(_row('plugin.json', 'web.files: %s is not a script in web/' % str(item)[:60], 'name files like web/helpers.js that exist'))
                        break
    manifest = None
    if not rows:
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            try:
                manifest = _host().read_manifest(staged(folder, directory))
            except ValueError as error:
                rows.append(_row('plugin.json', 'FreeVideo cannot read it', 'compare with fv plugin new') if str(error) != 'impersonation' else
                            _row('plugin.json', 'the owner or the name has a word only FreeVideo\'s own plugins use', 'leave out FreeVideo, FlashML, official (in any language) and what looks like them'))
    return rows, manifest


def _requirements(folder):
    from . import plugin_requirements
    rows, value = [], plugin_requirements.manifest_in(folder)
    try:
        named = plugin_requirements.named(value)
    except ValueError as error:
        return [_row('plugin.json', str(error), 'write "requirements": "my_plugin/requirements.txt", or false when it needs no packages')]
    path = plugin_requirements.file_of(folder)
    if path is None:
        return [_row('plugin.json', 'requirements names %s, and there is no such file in the plugin' % named, 'put the file there, or correct the path')] if named and value.get('requirements') else rows
    if path.name not in os.listdir(path.parent):        # Windows and macOS find it under another spelling too, and the plugin list does not take that
        rows.append(_row(named, 'its name is written in other letters', 'rename it to %s' % named))
    for number, line in enumerate(path.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
        text = line.split('#')[0].strip()
        if not text or text.startswith('-'):
            continue
        match = re.match(r'([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$', text)
        if not match:
            continue
        name = re.sub(r'[-_.]+', '-', match.group(1)).lower()
        where = '%s:%d' % (named, number)
        if name in plugin_rules.ENGINE_PACKAGES or name.startswith(plugin_rules.ENGINE_PREFIXES):
            rows.append(_row(where, '%s belongs to FreeVideo\'s engine' % name, 'delete the line; FreeVideo\'s own is used'))
        elif name in plugin_rules.CORE_PACKAGES and (match.group(2) or match.group(3)):
            rows.append(_row(where, '%s is installed by FreeVideo and cannot be moved' % name, 'write "%s" without a version' % name))
    return rows


def _page_calls(folder, manifest):
    rows = []
    entry = manifest and manifest.get('web_entry')
    if not entry:
        return rows
    known = set(PAGE)
    groups = {key.split('.')[0] for key in known if '.' in key}
    for path in sorted((folder / entry).parent.rglob('*.js')):
        text = path.read_text(encoding='utf-8', errors='replace')
        for number, line in enumerate(text.splitlines(), 1):
            for match in re.finditer(r'\bfv\.([A-Za-z_]+)(?:\.([A-Za-z_]+))?', line):
                first, second = match.group(1), match.group(2)
                name = first if first in known and first not in groups else '%s.%s' % (first, second) if second else first
                if name in known or (first in groups and not second):
                    continue
                rows.append(_row('%s:%d' % (path.relative_to(folder), number), 'fv.%s is not in the interface' % name.replace('.undefined', ''),
                                 'fv plugin api %s' % (first if first in groups else '')))
    return (_web_form(folder, entry, manifest.get('web_files') or []) + rows)[:10]


def _web_form(folder, entry, files=()):
    """The page part's files (web.files, then the entry) are classic scripts, and one of them calls
    FreeVideo.registerExtension: they run in a worker of its own, where a module's export or import statement does not load."""
    texts = []
    for name in [*[file for file in files if file != entry], entry]:
        try:
            texts.append(((folder / name).relative_to(folder).as_posix(), (folder / name).read_text(encoding='utf-8', errors='replace')))
        except OSError:
            continue
    found = plugin_web_form.problem(texts, entry)
    return [_row(found[0], found[1], found[2])] if found else []


# What the interface a plugin names leaves out of its nodes without a word (plugin_host.left_out).
LEFT_OUT = (('newer', 'interface 1 ignores %s', '"api": 2 in plugin.json: from interface 2 on these are read'),
            ('unknown', 'no such key: %s', 'correct the spelling or take it out; interface 2 refuses it'),
            ('cut', 'only the first 1000 options of %s are shown', 'offer at most 1000, split it into two choices, or take a file or a text; interface 2 refuses more'))


def _smoke(folder, manifest, hints=None):
    """Loads the plugin the way the engine does, in a temporary plugins folder and a process of its own."""
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        return _smoke_staged(staged(folder, directory), manifest, hints)


def _smoke_staged(folder, manifest, hints=None):
    code = (
        "import json, os, shutil, sys, tempfile\n"
        "from pathlib import Path\n"
        "source = Path(sys.argv[1])\n"
        "with tempfile.TemporaryDirectory() as t:\n"
        "    folder = Path(t) / 'plugins'; folder.mkdir()\n"
        "    shutil.copytree(source, folder / source.name, symlinks=False)\n"
        "    os.environ['FREEVIDEO_PLUGINS'] = '1'; os.environ['FREEVIDEO_PLUGINS_DIR'] = str(folder)\n"
        "    os.environ['FREEVIDEO_PLUGIN_GITHUB'] = '1'\n"      # a copy in a folder of this check's own, thrown away after
        "    from freevideo_engine import plugin_host as host\n"
        "    host.load_all(); host.started(wait=True)\n"
        "    rows = [r for r in host.listing() if r['id'] == sys.argv[2]]\n"
        "    if rows and rows[0].get('state') == 'enabled' and sys.argv[2] in host._loaded:\n"
        "        from freevideo_engine.plugin_dev import long_examples, no_example, unnamed, refused_inputs\n"
        "        api = host._loaded[sys.argv[2]].api\n"
        "        rows[0]['adds'] = [kind for kind, given in (('node', api.nodes), ('route', api.routes), ('voice', api.dubbing)) if given]\n"
        "        rows[0]['refused'] = refused_inputs(api.nodes)\n"
        "        rows[0]['unnamed'] = unnamed(host._loaded[sys.argv[2]].api.nodes, host._loaded[sys.argv[2]].api.interface)\n"
        "        from freevideo_engine import plugin_wording\n"
        "        rows[0]['wording'] = plugin_wording.read(host._loaded[sys.argv[2]].api.nodes)\n"
        "        rows[0]['long_examples'] = long_examples(host._loaded[sys.argv[2]].api.nodes)\n"
        "        rows[0]['no_example'] = no_example(sys.argv[2], host._loaded[sys.argv[2]].api.nodes)\n"
        "        rows[0]['left_out'] = host._loaded[sys.argv[2]].api._left_out\n"
        "        from freevideo_engine import plugin_workflows\n"
        "        rows[0]['workflows'] = plugin_workflows.looked(folder / source.name, sys.argv[2], host._loaded[sys.argv[2]].api.nodes)\n"
        "        rows[0]['pointed'] = api._pointed\n"
        "    last = (host.read_state().get(rows[0]['id'] if rows else '') or {}).get('last_error') if rows else None\n"
        "    print(json.dumps(dict(rows[0], detail=str((last or {}).get('error') or '').split(chr(10))[0][:300], lines=str((last or {}).get('error') or '').split(chr(10))[1:]) if rows else None, default=str))\n")
    # Read as the page's server reads it: in its own small environment, without PyTorch (page_environment).
    from . import page_environment, paths
    python = page_environment.python(paths.data_root(), borrowed=True) or sys.executable
    from .plugin_requirements import file_of
    most = 600 if file_of(folder) else 120      # its packages are installed on the way
    try:
        done = subprocess.run([str(python), '-c', code, str(folder), manifest['id'] if manifest else folder.name], capture_output=True, text=True, timeout=most,
                              cwd=str(Path(__file__).resolve().parent.parent), env=plugin_environment.for_plugin())
    except subprocess.TimeoutExpired:
        return [_row('load', 'did not finish in %d s' % most, 'look for work at import time (downloads, loops)')]
    try:
        row = json.loads(done.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return [_row('load', 'the load check did not run', (done.stderr or '').strip().splitlines()[-1][:120] if done.stderr.strip() else 'run it again')]
    if row is None:
        return [_row('load', 'not found by FreeVideo', 'the folder needs a readable plugin.json')]
    if row.get('state') != 'enabled':
        own = re.search(r"No module named '(\w+)|attempted relative import", row.get('detail', ''))
        if own and (not own[1] or (folder / (own[1] + '.py')).is_file() or (folder / own[1]).is_dir()):
            return [_row('load', 'stopped: %s' % row['detail'], 'a second file of the plugin is imported by its name, after sys.path.append(str(Path(__file__).parent)); '
                         'give it a name of its own, such as film_grain_colours.py: plugins share one Python')]
        if 'No module named' in row.get('detail', '') and 'were not installed' not in row['detail']:
            return [_row('load', 'stopped: %s' % row['detail'], 'import torch and every other package inside the node\'s function, not at the top '
                         'of the file; a package FreeVideo lacks also goes in requirements.txt')]
        # The last of the plugin's own lines the error went through.
        place = re.match(r'\s*(\S+:\d+) in ', (row.get('lines') or [''])[-1])
        fix = ('take it out: a plugin does not run pip or change torch and FreeVideo\'s own libraries' if row.get('reason') in ('core_blocked', 'core_changed') else
               'correct it: FreeVideo runs the file and its register(api) as it loads the plugin; fv plugin api node has what an input or output takes')
        return [_row(place[1] if place else 'load', 'stopped: %s%s' % (row.get('reason') or row.get('state'), ' (%s)' % row['detail'] if row.get('detail') else ''), fix)]
    hints = [] if hints is None else hints
    kinds, adds = (manifest or {}).get('kinds') or [], row.get('adds')
    if (manifest or {}).get('engine_entry') and adds is not None:
        if not adds:
            return [_row(manifest['engine_entry'], 'adds nothing: it has no register(api), or that calls nothing', 'def register(api): with api.node(...) or api.route(...) in it')]
        if 'node' in kinds and 'node' not in adds:
            hints.append(_row(manifest['engine_entry'], 'declares kind "node" but registers no node', 'api.node(...) in register(api), or remove the kind'))
        if 'node' in adds and 'node' not in kinds:
            hints.append(_row('plugin.json', 'kinds does not name what it adds: node', '"kinds": ["node"], with what else it adds'))
    broken, looks = row.get('workflows') or ((), ())
    hints += [_row('names', 'node %s: no English and Chinese name for %s' % (node, ', '.join(names[:12])),
                   "people see these on the card: label={'en': 'Colour', 'zh': '颜色'} for the node and each setting, and options=[{'value': 'white', "
                   "'label': {'en': 'White', 'zh': '白色'}}] for each choice") for node, names in (row.get('unnamed') or {}).items()]
    hints += [_row('node %s' % node, problem, fix) for node, problem, fix in row.get('pointed') or ()]
    hints += [_row(*found) for found in [*(row.get('wording') or ()), *looks]]
    hints += [_row('node %s' % node, problem % ', '.join(lost[kind][:8]), fix)
              for node, lost in (row.get('left_out') or {}).items() for kind, problem, fix in LEFT_OUT if lost.get(kind)]
    if row.get('long_examples'):
        hints.append(_row('words', 'the placeholder of %s is longer than %d characters: a narrow box shows its start and …' % (', '.join(row['long_examples'][:12]), SHORT_EXAMPLE),
                          'a few words, such as {"en": "Make the cup red", "zh": "把杯子改成红色"}'))
    held = isinstance(manifest, dict) and type(manifest.get('api')) is int and manifest['api'] > 1
    if held and row.get('no_example'):
        hints.append(_row('example', 'no example picture for %s' % ', '.join(row['no_example'][:12]),
                          "fv plugin try with example true saves a result as the picture and says its place; then api.node(..., example='<that place>'): "
                          'the card shows it before the first run'))
    return [_row(*found) for found in broken[:12]] + [_row('node %s' % node, problem, fix) for node, problem, fix in (row.get('refused') or [])[:5]]


def _preview_rows(folder):
    """The nodes whose preview cannot be drawn (plugin_preview.measure). Only the maker's check says so: on the page the
    card keeps the picture it shows."""
    if not any(b'preview' in path.read_bytes() for path in folder.rglob('*.py') if '.deps' not in path.parts and path.is_file()):
        return []
    try:
        done = subprocess.run([sys.executable, '-m', 'freevideo_engine.plugin_preview', str(folder)], capture_output=True, text=True, encoding='utf-8',
                              errors='replace', timeout=300, cwd=str(Path(__file__).resolve().parent.parent), env=plugin_environment.for_plugin())
        found = json.loads(done.stdout.strip().splitlines()[-1])
    except (subprocess.TimeoutExpired, ValueError, IndexError):
        return [_row('preview', 'the previews could not be tried', 'run the check again; if it stays, take preview out')]
    return [_row('preview', 'node %s: %s' % (row['node'], 'takes more than 3 seconds' if row['error'] == 'late' else row['error']),
                 'preview draws from the arrays it is given, on the processor, within 3 seconds (a tenth of a second to follow the slider); where it '
                 'cannot, take preview out: the card then shows the change after Generate') for row in found if 'error' in row][:4]


def refused_inputs(nodes):
    """[(node, problem, fix)] of what the node declares and would itself refuse: such a run ends before it begins."""
    from . import plugin_host as host
    wrong = []
    for name, node in nodes.items():
        for port in node['inputs']:
            if port['type'] == 'file' and port.get('optional'):
                wrong.append((name, 'the file %s cannot be optional: a run without it is refused' % port['name'],
                              "leave optional out; 'when' asks for it only where a setting needs it"))
            if port['type'] in host.MEDIA_TYPES or 'default' not in port:
                continue
            try:
                host._value(port, port['default'])
            except ValueError:
                least, most = port.get('min'), port.get('max')
                wrong.append((name, 'the default of %s is no value it can have' % port['name'], dict(
                    choice='one of its options: %s' % ', '.join(str(value) for value in port.get('options', ())[:8]), boolean='True or False',
                    number='a number%s%s' % (' from %s' % least if least is not None else '', ' up to %s' % most if most is not None else ''),
                    text='a text%s' % (' of at most %d characters' % port['longest'] if 'longest' in port else '')).get(port['type'], port['type'])))
    return wrong


def no_example(plugin_id, nodes):
    """The nodes that make a picture or a video and have no example picture. One that makes only sounds or text has none to
    show."""
    from . import plugin_host as host
    return [name for name, node in nodes.items()
            if any(port['type'] in ('image', 'video') for port in node['outputs']) and not host.node_example(plugin_id, name)]


SHORT_EXAMPLE = 30      # characters of a placeholder that a box in two columns shows whole


def long_examples(nodes):
    """The settings whose placeholder a narrow box cannot show whole, each as node.setting."""
    return ['%s.%s' % (name, port['name']) for name, node in nodes.items() for port in node['inputs']
            if any(len(text) > SHORT_EXAMPLE for text in _texts(port.get('placeholder')))]


def _texts(said):
    return [text for text in (said.values() if isinstance(said, dict) else [said]) if isinstance(text, str)]


def unnamed(nodes, interface=1):
    """{node: [what has no name in both English and Chinese]}: the node, its settings and their options; from interface 2 on
    also its media inputs and its outputs, which the card names (before, a media input was named by FreeVideo's own words).
    A name with no word in it (16:9, 4K, GIF) reads the same in every language."""
    def named(label):
        if isinstance(label, dict):
            # An English name in Chinese characters is the Chinese one, which stands where there is none (plugin_host._label).
            return bool(label.get('en')) and not re.search('[\u4e00-\u9fff]', label['en']) and any(label.get(key) for key in ('zh', 'zh-Hans', 'zh-CN'))
        return not re.search(r'[a-z]{2}|[^\x00-\x7f]', str(label))
    out = {}
    for name, node in nodes.items():
        missing = [] if named(node['label']) else ['the node itself']
        for port in node['inputs']:
            if port['type'] in ('image', 'video', 'audio') and interface < 2:
                continue
            if not named(port['label']):
                missing.append(port['name'])
            labels = port.get('option_labels') or {}
            missing += ['%s=%s' % (port['name'], value) for value in port.get('options') or () if not named(labels.get(value, value))]
        if interface >= 2:
            missing += ['output ' + port['name'] for port in node['outputs'] if not named(port['label'])]
        if missing:
            out[name] = missing
    return out


# Import names the page's server has besides the standard library: its own environment (page_environment.packages)
# and FreeVideo itself. Distribution names that import by another name are listed.
PAGE_IMPORT_NAMES = {'pillow': 'PIL', 'pyyaml': 'yaml', 'typing-extensions': 'typing_extensions'}


def _page_modules():
    from . import page_environment
    names = {PAGE_IMPORT_NAMES.get(row.split('==')[0], row.split('==')[0].replace('-', '_'))
             for row in page_environment.packages(arm64=False)}
    return names | set(sys.stdlib_module_names) | {'freevideo_engine', '__future__'}


def _run_at_import(body):
    """The statements of a module body that run when it is imported and would stop it when an import fails: those at the
    top, in its if/try/with/for blocks and class bodies. Not the bodies of its functions, not what `if TYPE_CHECKING:`
    holds (never run), and not a try body whose handlers take an ImportError (the plugin goes on without the package)."""
    import ast
    for statement in body:
        if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield statement
        fields = ('body', 'orelse', 'finalbody', 'handlers')
        if isinstance(statement, ast.If) and _type_checking(statement.test):
            fields = ('orelse',)
        elif isinstance(statement, ast.Try) and any(_takes_import_error(handler) for handler in statement.handlers):
            fields = ('orelse', 'finalbody', 'handlers')
        for field in fields:
            inner = getattr(statement, field, None)
            if isinstance(inner, list):
                yield from _run_at_import(inner)


def _type_checking(test):
    import ast
    return (isinstance(test, ast.Name) and test.id == 'TYPE_CHECKING') or \
        (isinstance(test, ast.Attribute) and test.attr == 'TYPE_CHECKING')


def _takes_import_error(handler):
    """Whether an except clause catches a failed import: bare, or naming ImportError, ModuleNotFoundError, Exception
    or BaseException (alone or in a tuple)."""
    import ast
    if handler.type is None:
        return True
    names = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(getattr(name, 'id', getattr(name, 'attr', None)) in ('ImportError', 'ModuleNotFoundError', 'Exception', 'BaseException')
               for name in names)


def top_imports(folder, manifest):
    """A package imported at the top of the engine part (or of a file of the plugin's own that it imports at the top) that
    the page's server does not have. The page's server reads every plugin in its own small Python: without PyTorch and
    the engine's packages, and on an installation added to a ComfyUI, a Python of another version than the one the
    plugin's packages are installed for. Inside the node's function they are imported where they run, in the engine."""
    import ast
    entry = (manifest or {}).get('engine_entry')
    if not entry or not (folder / entry).is_file():
        return []
    have, rows, seen, told, todo = _page_modules(), [], set(), set(), [folder / entry]
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, SyntaxError):
            continue
        for statement in _run_at_import(tree.body):
            if isinstance(statement, ast.Import):
                names = [(alias.name.split('.')[0], 0) for alias in statement.names]
            elif isinstance(statement, ast.ImportFrom):
                names = [((statement.module or '').split('.')[0], statement.level)]
                if statement.level and not statement.module:
                    names = [(alias.name, statement.level) for alias in statement.names]
            else:
                continue
            for name, level in names:
                own = [p for p in (path.parent / (name + '.py'), path.parent / name / '__init__.py',
                                   folder / (name + '.py'), folder / name / '__init__.py') if name and p.is_file()]
                if own:
                    todo.append(own[0])
                elif level == 0 and name not in have and (path, name) not in told:
                    told.add((path, name))
                    rows.append(_row(path.relative_to(folder).as_posix(), 'imports %s at the top' % name,
                                     "import it inside the node's function: FreeVideo reads the plugin in a small Python "
                                     "of its own that does not have %s" % name))
    return rows


def _raw(folder):
    """plugin.json as it is written; {} when it cannot be read, which _manifest says."""
    try:
        value = json.loads((Path(folder) / 'plugin.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def check(folder, smoke=True, hints=None, words=True):
    """What keeps the plugin from running or is not safe, one short row each; [] when there is nothing. `hints`, a list when given,
    gets what is only pointed out and never stops it: a missing picture, name, language, description or example workflow, a
    long name, what publishing would refuse (publishing), the page part reaching for a document, a number with no unit...
    `words=False` leaves out the plugin's own name (plugin_wording)."""
    folder = Path(folder).resolve()
    if not folder.is_dir():
        return [_row(str(folder), 'not a folder', 'fv plugin new <folder>')]
    asked, hints = hints is not None, [] if hints is None else hints
    rows, manifest = _manifest(folder, hints)
    rows += _requirements(folder)
    hints += _icon_rows(folder) + _usage_rows(folder)
    rows += [_row(*found) for found in plugin_accelerations.problems(_raw(folder).get('accelerations'))[:12]]
    rows += [_row(*found) for found in plugin_pieces.problems(folder, _raw(folder).get('schemes'), _raw(folder).get('permissions'), _raw(folder).get('version'))[:12]]
    if manifest and not smoke:       # with the plugin loaded they are looked at together with its nodes (_smoke_staged)
        broken, looks = plugin_workflows.looked(folder, manifest['id'])
        rows += [_row(*found) for found in broken[:12]]
        hints += [_row(*found) for found in looks]
    if manifest:
        broken, looks = plugin_skills.looked(folder, plugin_skills.declared(folder))
        rows += [_row(*found) for found in broken[:12]]
        hints += [_row(*found) for found in looks]
    for problem in plugin_guard.scan(folder)[:5]:
        rows.append(_row('code', problem, 'remove it: plugins do not install packages or change core libraries'))
    rows += _page_calls(folder, manifest)
    rows += top_imports(folder, manifest)
    drawing, pointed = plugin_video_kit.problems(folder)      # a node that edits with FreeVideo's video model
    rows += [_row(*found) for found in drawing]
    if asked:
        if manifest:
            hints += publishing(folder)
            if plugin_workflows.wanting(folder, manifest['kinds']) and not _official(folder):
                hints.append(_row(*plugin_workflows.NONE))
        hints += [_row(*found) for found in plugin_workflows.hints(folder)]
        hints += _manifest_hints(folder, manifest) if manifest else []
        hints += _icon_hints(folder)
        hints += _page_hints(folder, manifest)
        hints += _engine_hints(folder)
        if manifest and manifest['api'] >= 2:
            hints += _said_hints(folder)
        hints += _model_hints(manifest)
        hints += [_row(*found) for found in pointed]
    if manifest and words:
        chinese = next((value for key, value in (manifest.get('i18n') or {}).items() if key.lower() in ('zh', 'zh-hans', 'zh-cn')), {})
        hints += [_row(*found) for found in plugin_wording.read({}, dict(en=manifest['name'], zh=chinese.get('name') or ''))]
    if smoke and not rows:
        rows += _smoke(folder, manifest, hints)
        rows += page_rows(folder, manifest, hints)
        if asked and not rows:
            hints += _preview_rows(folder)
    return rows


# Every key of plugin.json that FreeVideo, publishing or the plugin list reads.
KEYS = {'id', 'name', 'version', 'api', 'author', 'description', 'sentence', 'kinds', 'web', 'engine', 'i18n', 'usage', 'icon', 'highlights', 'models', 'fonts', 'files',
        'permissions', 'domains', 'licence', 'license', 'based_on', 'based-on', 'ported_from', 'ported-from', 'porter', 'requires_freevideo', 'requires-freevideo',
        'homepage', 'issues', 'example_video', 'example-video', 'example_poster', 'example-poster', 'share', 'share_code', 'workflows', 'skills', 'needs', 'requirements',
        'accelerations', 'schemes'}
CHINESE = ('zh', 'zh-hans', 'zh-cn')
BEFORE_REQUIREMENTS, READS_REQUIREMENTS = '0.9.2', '0.9.3'      # the last version that does not know the key "requirements", and the first that does


def _manifest_hints(folder, manifest):
    """What plugin.json says to nobody, or not to everybody: a key nothing reads, a name or a description in one language alone, a
    description that is cut, a range of versions without this one."""
    import difflib
    from . import plugin_registry as registry
    try:
        raw = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []                     # pyproject.toml: its table is read by the same names, and a mistake there is rare
    if _official(folder):
        return []
    hints = []
    for key in sorted(set(raw) - KEYS)[:5]:
        near = difflib.get_close_matches(key, KEYS, 1)
        hints.append(_row('plugin.json', 'nothing reads the key %r' % key[:40], 'it is written "%s"' % near[0] if near else 'take it out; fv plugin api manifest has the keys'))
    words = {('zh' if tag.lower() in CHINESE else tag.lower()): own for tag, own in (raw.get('i18n') or {}).items() if isinstance(own, dict)} if isinstance(raw.get('i18n'), dict) else {}
    for tag, language, code in (('en', 'English', 'en'), ('zh', 'Chinese', 'zh-Hans')):
        def given(key):
            text = raw.get(key)
            return bool((words.get(tag) or {}).get(key)) or isinstance(text, str) and bool(text.strip()) and bool(re.search('[\u4e00-\u9fff]', text)) == (tag == 'zh')
        missing = [key for key in ('name', 'description') if not given(key)]
        if missing:
            hints.append(_row('words', 'no %s in %s' % (' and '.join(missing), language), 'in plugin.json, "i18n": {"%s": {%s}}' % (code, ', '.join('"%s": "..."' % key for key in missing))))
    lines = raw.get('highlights')
    if isinstance(lines, list) and len(registry.highlights_that_fit(lines)) < len(lines):
        hints.append(_row('plugin.json', 'of the highlights only %d of %d are shown' % (len(registry.highlights_that_fit(lines)), len(lines)), PUBLISHING['bad_highlights'][1]))
    if isinstance(raw.get('description'), str) and len(raw['description'].strip()) > 200:
        hints.append(_row('plugin.json', 'the description has %d characters, and the plugin list shows 200' % len(raw['description'].strip()), 'one sentence; the steps go into usage'))
    wanted = raw.get('requires_freevideo') or raw.get('requires-freevideo')
    if raw.get('requirements') is not None and (not wanted or registry.parse_range(wanted) is not None and registry.in_range(BEFORE_REQUIREMENTS, wanted)):
        hints.append(_row('plugin.json', 'FreeVideo %s and before read the requirements.txt at the top whatever "requirements" says' % BEFORE_REQUIREMENTS,
                          'write "requires_freevideo": ">=%s"' % READS_REQUIREMENTS))
    try:
        here = registry.current_product_version()
        if registry.parse_range(wanted) and not registry.in_range(here, wanted):
            hints.append(_row('plugin.json', 'requires_freevideo %s leaves out this FreeVideo, %s' % (wanted, here), 'name the versions it runs in, or leave it out'))
    except (ValueError, OSError):
        pass
    return hints


# What publishing refuses (plugin_fields.Problem codes): the keys of plugin.json it is about, and how to put it right.
PUBLISHING = {
    'bad_permissions': (('permissions', 'domains'), '"permissions": those of "network", "files", "commands" that apply, [] for none'),
    'bad_domains': (('permissions', 'domains'), '"domains": ["api.example.com"]: full host names, at most 32, no https://, path or *.'),
    'bad_port': (('ported-from', 'ported_from', 'porter'), '"ported_from" as the port check gave it; "porter" is a GitHub account'),
    'bad_models': (('models',), 'fv plugin api model; of a .pt, .pth, .ckpt or .bin model use the .safetensors file'),
    'bad_fonts': (('fonts',), '"fonts": [{"file": "fonts/a.ttf", "licence": "OFL-1.1", "text": "fonts/OFL.txt"}]'),
    'bad_kinds': (('kinds',), '"kinds": those of "feature", "setting", "model", "node" that apply, each once'),
    'bad_highlights': (('highlights',), '"highlights": 1 to 3 lines of at most 16 Chinese characters or 32 letters, or take it out'),
    'bad_workflows': (('workflows',), None),     # the check says each of them (plugin_workflows)
    'bad_needs': (('needs',), '"needs": {"<owner>/<name>": ">=1.0.0"}: one to 8 plugins of the list'),
    'bad_skills': (('skills',), None),           # the check says each of them (plugin_skills)
    'bad_usage': (('usage',), None),             # the check says it (_usage_rows)
    'bad_version': (('version',), '"version": "1.0.0"'),
}
FONT_FIX = ('name each font under "fonts" in plugin.json with its licence and that licence\'s text in the folder; a font whose licence does not '
            'let it be passed on is taken out')
ODD = dict(where='plugin.json', problem='cannot be published: a value in it is not of the kind it has to be', fix='compare it with fv plugin api manifest')


def publishing(folder):
    """What this computer runs and publishing would refuse, one row each: the same reading of plugin.json, licence, fonts,
    requirements and sizes as publishing and the plugin list do (plugin_fields, plugin_fonts, plugin_registry, plugin_rules), over
    the files a publish starts from (plugin_git.coming). Never a reason not to try a plugin here. Not looked at: keys and private
    words in the files, which publishing says itself, a LICENSE that is not there while the licence is MIT, which publishing writes, and what
    only the plugin list looks at: the code and whether its packages have wheels (scripts/plugin_review_check.py, which is not part
    of the installed app), and what else is in the list. An assistant reads these rows: a file's name is made plain, and nothing a font says is in them."""
    import tempfile
    from . import plugin_fields, plugin_fonts, plugin_licences, plugin_privacy, plugin_registry as registry
    from .agent.canvas_words import plain
    folder = Path(folder).resolve()
    if _official(folder):
        return []
    rows, fields = [], None
    say = lambda where, problem, fix: rows.append(_row(where, 'cannot be published: ' + problem, fix))
    try:
        value = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        given = value.get('id')
    except (OSError, ValueError, AttributeError):
        return rows                   # not readable: the check says so
    if not isinstance(given, str) or not registry.ID.fullmatch(given):
        if valid_id(given) and '/' in given:      # any other the check says itself
            say('plugin.json', registry.ID_TEXT, 'an id like "me/film-grain", and the folder named after it, me__film-grain')
        value['id'] = registry.LOCAL_OWNER + '/plugin'      # the rest is looked at all the same
    with tempfile.TemporaryDirectory() as directory:
        copy = Path(directory) / registry.folder_name(value['id'])
        copy.mkdir()
        for _ in range(len(PUBLISHING) + 2):      # it stops at the first: said, taken out of the copy, read again
            (copy / 'plugin.json').write_text(json.dumps(value), encoding='utf-8')
            try:
                fields = plugin_fields.read_fields(copy)
                break
            except plugin_fields.Problem as problem:
                keys, fix = PUBLISHING.get(problem.code, ((), None))
                if fix:
                    say('plugin.json', plain(problem.sentence, 300), fix)
            except (TypeError, ValueError, AttributeError):      # one it has no word for: said, and read again with little else
                rows += [ODD] if ODD not in rows else []
                keys = set(value) - {'id', 'name', 'version', 'licence', 'license', 'fonts', 'requires_freevideo'}
            if not keys:
                break
            value = {key: item for key, item in value.items() if key not in keys} | ({'version': '1.0.0'} if 'version' in keys else {})
    if fields is None:
        return rows or [ODD]
    if registry.parse_range(fields['requires']) is None:
        say('plugin.json', 'requires_freevideo is not a range of versions', '"requires_freevideo": ">=%s"' % FIRST_VERSION)
    try:
        files, sizes, links = _starting_files(folder, {row[key] for row in fields['fonts'] for key in ('file', 'text')}, _listed_packages(folder))
    except (OSError, RuntimeError):       # plugin_git's own are RuntimeErrors
        say('.', 'its files could not be listed', 'run the check again')
        return rows
    going = [name for name in sizes if plugin_privacy.goes(name, fields['named'])]
    links = plugin_privacy.missed(folder, links, fields['named'])
    if not any(_is_licence(name) for name in (*files, *links)):
        if fields['licence'] and fields['licence'].strip().upper() != 'MIT':
            known = plugin_licences._metadata_licence(fields['licence'])
            say('LICENSE', 'plugin.json names %s and its text is not here' % ('the licence ' + known[0] if len(known) == 1 and known[0] != 'unknown' else 'another licence than MIT'),
                'add the text of that licence as LICENSE')
    elif not any(_is_licence(name) for name in links):       # of one that is a link that is all there is to say
        try:
            plugin_fields.may_be_listed(plugin_fields.plugin_licence(fields['licence'], files))
        except plugin_fields.Problem as problem:
            say('plugin.json', 'the plugin list does not take its licence' if problem.code == 'licence_not_listed' else 'the licence is not known', problem.sentence)
    for name in links[:5]:
        say(plain(name), '%s is a link, and the file it leads to does not go out with it' % plain(name), 'put the file itself in its place')
    for name in plugin_rules.odd_names(going)[:5]:
        say(plain(name), '%s is not the same file on every system: it differs from another only in upper and lower case, ends in a dot or a space, or is a name '
            'Windows does not take' % plain(name), 'rename it')
    for problem in plugin_fonts.problems(files, fields['fonts'], sizes=sizes)[0][:5]:
        name = plain(problem['file'])
        say(name, plugin_fonts.sentence(dict(problem, file=name)), FONT_FIX)
    for kind, name in fields['example'].items():
        if name not in going:
            say('plugin.json', 'the example %s it names is not among the files that go out' % kind, 'add that file, or take its name out')
    rows += _requirement_rows(files, _listed_packages(folder))
    return rows + _size_rows(folder, {name: sizes[name] for name in going}, fields['fonts'])


def _is_licence(name):
    return '/' not in name and name.upper().startswith(('LICENSE', 'LICENCE', 'COPYING'))


def _listed_packages(folder):
    """The files whose packages the plugin list looks at: the one plugin.json names, else the two a folder may have at its top."""
    from .plugin_requirements import manifest_in, named
    value = manifest_in(folder)
    try:
        name = named(value)
    except ValueError:
        return ()
    return (*([name] if name else ()), *(() if value.get('requirements') is not None else ('pyproject.toml',)))


def _starting_files(folder, named, packages):
    """({path: bytes}, {path: bytes in all}, [paths of links]) of the files a publish starts from. Whole, up to the size it may have:
    a licence, a font and its text (`named`) and the requirements; of any other file the first bytes, which tell a font under
    another name. Only of ordinary files: reading a pipe would wait for ever."""
    import stat
    from . import plugin_fonts, plugin_git, plugin_privacy
    files, sizes, links = {}, {}, []
    for name in plugin_git.coming(folder):
        path = folder / name
        try:
            found = path.lstat()
            if stat.S_ISLNK(found.st_mode):
                links.append(name)
            elif stat.S_ISREG(found.st_mode):
                most = plugin_fonts.MOST_BYTES if name in named or plugin_fonts.is_font(name) else \
                    plugin_privacy.TEXT_LIMIT if _is_licence(name) or name in packages else 3
                with open(path, 'rb') as file:
                    files[name] = file.read(most + 1)
                sizes[name] = found.st_size
        except OSError:
            continue
    return files, sizes, links


def _requirement_rows(files, packages):
    """The packages the plugin list refuses, by its own rules (plugin_rules), but for those the check says itself (_requirements)."""
    rows = []
    for name in packages:
        if name not in files:
            continue
        toml = name == 'pyproject.toml'
        try:
            found = plugin_rules.scan_requirements((plugin_rules.pyproject_lines if toml else str.splitlines)(files[name].decode('utf-8', 'replace')), name)
        except (ValueError, TypeError, AttributeError):
            rows.append(_row(name, 'cannot be published: it cannot be read, so its packages cannot be checked', 'correct it, or take it out'))
            continue
        rows += [_row('%s:%d' % (name, one['line']) if not toml else name, 'cannot be published: ' + one['sentence'],
                      'one package a line by its name, with versions if needed; one FreeVideo has without a version, or not at all')
                 for one in found if toml or one['code'] not in ('requirements_engine', 'requirements_core')]
    return rows[:5]


def _size_rows(folder, sizes, fonts):
    """What is too large to be published: one file, all of them, or their number. sizes: {path: bytes} of the files that go out."""
    from . import plugin_privacy
    from .agent.canvas_words import plain
    whole, most = {row[key] for row in fonts for key in ('file', 'text')}, plugin_privacy.TEXT_LIMIT
    fix = 'leave out what the plugin does not need; the files of a model are declared under "models" (fv plugin api model)'
    rows = [_row(plain(name), 'cannot be published: %s is over %d MB, which only pictures, an example video and fonts may be' % (plain(name), most // 1_000_000), fix)
            for name, size in sizes.items() if size > most and name not in whole and Path(name).suffix.lower() not in plugin_privacy.MEDIA][:5]
    total = sum(sizes.values())
    if len(sizes) > plugin_rules.MAX_FILES:
        rows.append(_row('.', 'cannot be published: it has %d files, and at most %d are taken' % (len(sizes), plugin_rules.MAX_FILES), fix))
    if total > plugin_rules.MAX_UNPACKED_BYTES:
        rows.append(_row('.', 'cannot be published: its files are over %d MB together' % (plugin_rules.MAX_UNPACKED_BYTES >> 20), fix))
    elif total > plugin_rules.MAX_ARCHIVE_BYTES and _packs_over(folder, sizes, plugin_rules.MAX_ARCHIVE_BYTES):
        rows.append(_row('.', 'cannot be published: its files are over %d MB packed' % (plugin_rules.MAX_ARCHIVE_BYTES >> 20), fix))
    return rows


def _packs_over(folder, names, most):
    """Whether these files take more than `most` bytes in an archive; it stops reading as soon as they do."""
    import zlib
    total = 0
    for name in names:
        packed = zlib.compressobj(wbits=-15)
        try:
            with open(folder / name, 'rb') as file:
                while piece := file.read(1 << 20):
                    total += len(packed.compress(piece))
                    if total > most:
                        return True
        except OSError:
            continue
        total += len(packed.flush())
    return total > most


def _icon_hints(folder):
    """An SVG icon is right on this computer, and the plugin list shows only a PNG before the plugin is installed
    (plugin_registry.png_icon)."""
    from . import plugin_icon, plugin_registry
    try:
        name = json.loads((folder / 'plugin.json').read_text(encoding='utf-8')).get('icon')
    except (OSError, ValueError, AttributeError):
        return []
    if not name or _official(folder) or plugin_icon.problem(folder, name) or plugin_registry.icon_path(name):
        return []
    return [_row('plugin.json', 'the plugin list does not show an SVG icon before the plugin is installed',
                 'save the same drawing as a square PNG of 256 px, such as icon.png, and name that as "icon"')]


def _model_hints(manifest):
    from . import plugin_models
    found = plugin_models.notes(manifest['models'] if manifest else ())      # a format that can run code: publishing says so
    return [_row('plugin.json', '%s: only at an address that is slow or closed in mainland China' % name,
                'use the file\'s Hugging Face address, or add "mirror": its ModelScope address') for name in found['unreached']]


# The page part runs in a worker of its own: there is no document, window or location. A use of one fails where it runs
# (or never runs); the load check finds those it reaches, and this points out the others. Only a hint: the word may stand
# in a string or for something of the plugin's own.
_PAGE_GLOBAL = re.compile(r'(?<![\w$.])(document|window|location)\s*[.\[(]')


def _page_hints(folder, manifest):
    entry = manifest and manifest.get('web_entry')
    if not entry:
        return []
    hints = []
    for name in [file for file in manifest.get('web_files') or [] if file != entry] + [entry]:
        try:
            lines = (folder / name).read_text(encoding='utf-8', errors='replace').splitlines()
        except OSError:
            continue
        if manifest['id'] != TEMPLATE.name and any(EXAMPLE_SAYS in line for line in lines):
            hints.insert(0, _row(name, "the example's own counter card is still in it, and the person would find it among their cards",
                                 'take it out with its settings, command, menu row and badge, unless this plugin is a counter'))
        for number, line in enumerate(lines, 1):
            found = None if line.lstrip().startswith(('//', '*')) else _PAGE_GLOBAL.search(line)
            if found:
                hints.append(_row('%s:%d' % (name, number), 'uses %s: the page part runs where there is none (a worker)' % found.group(1),
                                  'go through fv: a view of fv.ui nodes to show something, fv.engine.fetch for data, fv.settings to keep a value'))
    return hints[:5]


# Engine code reaching for files beyond its own folder: FreeVideo's folders by their functions, or a path written out
# from the root or home. A file a person chose for the plugin comes from api.material(id); the rest of what a plugin
# keeps stays in its own folder. Only a hint: engine code is not sandboxed (review and signatures are that layer).
_FOLDERS = ('get_output_directory', 'get_input_directory', 'get_temp_directory', 'get_user_directory')
_OPENERS = ('open', 'read_text', 'read_bytes', 'write_text', 'write_bytes', 'listdir', 'scandir', 'walk', 'glob', 'iglob',
            'copy', 'copy2', 'copyfile', 'copytree', 'move', 'remove', 'unlink', 'rmtree', 'Path')
_ABSOLUTE = re.compile(r'^(/|~|[A-Za-z]:[\\/]|\\\\)')


def _engine_hints(folder):
    import ast
    hints = []
    for path in sorted(folder.rglob('*.py')):
        relative = path.relative_to(folder)
        if relative.parts and (relative.parts[0] in ('.deps', 'node_modules', '__pycache__') or relative.parts[0].startswith('.deps-')):
            continue
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        for node in sorted((n for n in ast.walk(tree) if isinstance(n, ast.Call)), key=lambda n: (n.lineno, n.col_offset)):
            name = node.func.attr if isinstance(node.func, ast.Attribute) else node.func.id if isinstance(node.func, ast.Name) else ''
            first = node.args[0] if node.args else None
            written = isinstance(first, ast.Constant) and isinstance(first.value, str) and _ABSOLUTE.match(first.value)
            if name in _FOLDERS or (name in _OPENERS and written):
                what = name + '()' if name in _FOLDERS else repr(first.value)[:60]
                hints.append(_row('%s:%d' % (relative.as_posix(), node.lineno), 'reaches for files outside its folder (%s)' % what,
                                  'a file a person chose comes from api.material(id); keep the rest in the plugin\'s own folder'))
            if len(hints) >= 5:
                return hints
    return hints


_SENTENCE = re.compile(r'[a-z]\S* .*[a-z.!]$|[\u4e00-\u9fff]{3}', re.I | re.S)


def _said_hints(folder):
    """An error raised with a whole sentence: the person never sees it, and it counts as the plugin's failure. From interface 2 on
    a node can say what is wrong with what it was given (plugin_refuse)."""
    import ast
    hints = []
    for path in sorted(folder.rglob('*.py')):
        relative = path.relative_to(folder)
        if relative.parts[0].startswith(('.deps', 'node_modules', '__pycache__', 'test')):
            continue
        try:
            tree = ast.parse(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError):
            continue
        for node in sorted((n for n in ast.walk(tree) if isinstance(n, ast.Raise)), key=lambda n: n.lineno):
            error = node.exc
            if not (isinstance(error, ast.Call) and isinstance(error.func, ast.Name) and error.func.id in ('ValueError', 'RuntimeError', 'Exception') and error.args):
                continue
            said = error.args[0]
            said = said.left if isinstance(said, ast.BinOp) else said       # 'No %s here.' % name
            parts = said.values if isinstance(said, ast.JoinedStr) else [said]
            text = ''.join(part.value if isinstance(part, ast.Constant) and isinstance(part.value, str) else ' ' for part in parts).strip()
            if _SENTENCE.search(text):
                hints.append(_row('%s:%d' % (relative.as_posix(), node.lineno), 'the person never sees %r' % text[:40],
                                  "for something they can put right: raise context.refuse({'en': ..., 'zh': ...}, next={...}, at='<input>')"))
            if len(hints) >= 3:
                return hints
    return hints


def _official(folder):
    """A folder inside FreeVideo's own official plugins: its bare id is read as freevideo/<id> there, by design."""
    try:
        return Path(folder).resolve().parent == _host().official_root().resolve()
    except (OSError, AttributeError):
        return False


def _icon_rows(folder):
    """plugin.json's icon: a small SVG or PNG inside the folder (plugin_icon). A plugin without one is not stopped by it
    (check's answer says to draw one: see has_icon)."""
    from . import plugin_icon
    try:
        raw = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if not isinstance(raw, dict):
        return []
    if not raw.get('icon'):
        return []
    found = plugin_icon.problem(folder, raw['icon'])
    return [_row('plugin.json', 'icon: ' + found, 'an SVG or a square PNG of 16 to 512 pixels, at most 64 KB, inside the plugin folder; an SVG with no script or outside address')] if found else []


def _usage_rows(folder):
    """plugin.json's usage, how to use the plugin (plugin_usage), and its translations; none is no problem (has_usage)."""
    from . import plugin_usage
    try:
        raw = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        words = raw.get('i18n') if isinstance(raw.get('i18n'), dict) else {}
    except (OSError, ValueError, AttributeError):
        return []
    found = plugin_usage.rows(folder, raw.get('usage'))
    for locale, own in words.items():
        if isinstance(own, dict) and 'usage' in own and plugin_usage.usage_problem(dict(text=own['usage'])):
            found.append(('i18n.%s.usage is not plain text of at most %d characters' % (str(locale)[:12], plugin_usage.USAGE_TEXT), 'the same steps in that language'))
    return [_row('plugin.json', problem, fix) for problem, fix in found]


def has_usage(folder):
    return _has(folder, 'usage')


def has_icon(folder):
    return _has(folder, 'icon')


def _has(folder, key):
    try:
        return bool(json.loads((Path(folder) / 'plugin.json').read_text(encoding='utf-8')).get(key))
    except (OSError, ValueError, AttributeError):
        return True      # no readable plugin.json: another row says so


def _page_fix(said):
    """What puts right what the page part's try said: the usage of the name it begins with, or of the view's nodes."""
    name = re.match(r'[\w.]*', said)[0]
    if name in PAGE:
        return 'fv plugin api ' + name
    if re.match(r'(?:card|panel) \S+ view: ', said):
        return 'fv plugin api ui'
    return 'fv plugin api; the file is FreeVideo.registerExtension({ api: 1, setup(fv) { ... } });'


def page_rows(folder, manifest, hints=None):
    """The page module loaded once under a stand-in interface: it must load, and must register what its kinds declare."""
    entry = manifest and manifest.get('web_entry')
    if not entry:
        return []
    from . import plugin_page_check
    result = plugin_page_check.load(folder / entry, [folder / file for file in manifest.get('web_files') or [] if file != entry])
    if not result['ran']:
        return []
    if hints is not None:
        hints += [_row(entry, hint, _page_fix(hint)) for hint in result.get('hints', [])[:5]]
    rows = [_row(entry, error, _page_fix(error)) for error in result['errors'][:3]]
    if not rows:
        registered = result['registered']
        kinds = manifest.get('kinds') or []
        here = rows if not any(registered.values()) and not manifest.get('engine_entry') else hints if hints is not None else []      # all it has does nothing
        if 'setting' in kinds and not registered.get('settings'):
            here.append(_row(entry, 'declares kind "setting" but registers no setting', 'fv.settings.add([...]) or remove the kind'))
        if 'feature' in kinds and not any(registered.get(group) for group in ('commands', 'cards', 'panels', 'menus', 'badge', 'drop', 'events', 'canvas')):
            here.append(_row(entry, 'declares kind "feature" but registers no command, card, panel or menu', 'add one (fv plugin api commands.add) or remove the kind'))
    return rows


DEV_MARK = '.fv-plugin-dev'     # in a folder `new` made, and in what `install` copies of it: this plugin is the maker's own
MADE_HERE = '.made-here.json'   # in the plugins folder, {sha256 of a mark: id}: what `new` made on THIS computer. The mark in a folder
#                                 is a random string; a folder is the maker's own only when its mark is hashed in this record, so
#                                 a mark that comes with a downloaded repository (or none) counts for nothing.


def mark_made(folder, plugin_id):
    """Give the folder a new random mark and record its hash here: the folder is now made on this computer."""
    import hashlib
    import secrets
    token = secrets.token_hex(16)
    (Path(folder) / DEV_MARK).write_text(token, encoding='utf-8')
    path = _host().root() / MADE_HERE
    try:
        rows = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        rows = {}
    rows = rows if isinstance(rows, dict) else {}
    rows[hashlib.sha256(token.encode()).hexdigest()] = plugin_id
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(MADE_HERE + '.tmp')
    temporary.write_text(json.dumps(rows, indent=1), encoding='utf-8')
    os.replace(temporary, path)


def made_here(folder):
    """Whether `new` made this folder on this computer: its mark is in the record kept here."""
    import hashlib
    try:
        mark = Path(folder) / DEV_MARK
        if mark.is_symlink() or not mark.is_file() or mark.stat().st_size > 200:
            return False
        token = mark.read_text(encoding='utf-8')
        rows = json.loads((_host().root() / MADE_HERE).read_text(encoding='utf-8'))
        return isinstance(rows, dict) and hashlib.sha256(token.encode()).hexdigest() in rows
    except (OSError, ValueError):
        return False


TEMPLATE = Path(__file__).resolve().parent / 'plugin_examples' / 'counter'
EXAMPLE_SAYS = 'Counts up and down'      # what the card in it says of itself: a plugin that still says so has kept that card


NODE_ENGINE = """def register(api):
    def run(values, context):
        # values: {input name: value}; return {output name: value}. A media output is a file inside context.out.
        # Longer work says how far it is, 0 to 1, as it goes: context.progress(done / total).
        return {'result': values['text'].upper()}
    api.node('shout', label={'en': 'Shout', 'zh': '大写'}, category='text',
             hint={'en': 'Writes the words in capitals', 'zh': '把文字改成大写'},
             inputs=[{'name': 'text', 'type': 'text', 'label': {'en': 'Text', 'zh': '文字'}, 'default': 'hello'}],
             outputs=[{'name': 'result', 'type': 'text', 'as': 'card', 'label': {'en': 'Result', 'zh': '结果'}}], run=run)
"""


MOST_REMIX_BYTES = 50 * 1000 * 1000


def _name_mine(manifest, name=None):
    """The name of a version of one's own until the person gives it another, 'Film grain (my version)': in English or Chinese as the
    original has it. Its names in other languages go, or the page would show the original's there."""
    def mine(was, chinese):
        after = '（我的版本）' if chinese else ' (my version)'
        return was if was.endswith(after) else was[:80 - len(after)].rstrip() + after
    words, was = manifest.get('i18n'), manifest.get('name')
    for tongue, row in (words.items() if isinstance(words, dict) else ()):
        if isinstance(row, dict) and isinstance(row.get('name'), str):
            other = row.pop('name')
            if not name and tongue.startswith('zh'):
                row['name'] = mine(other, True)
    manifest['name'] = name or (mine(was, bool(re.search('[\u3400-\u9fff]', was))) if isinstance(was, str) and was else manifest['id'])


def _remix(folder, plugin_id, name, based_on):
    """A copy of an installed plugin as the base of a new one (改一改): the files and their licence and notices stay, the
    id and name are the new plugin's, the version starts again, and plugin.json says `based_on` (id, version, author) so
    the new card credits the original author. The original is only read."""
    host = _host()
    source_id = host.plugin_id(based_on)
    source = host.folder_of(source_id) if source_id else None
    if source is None or not source.is_dir():
        return dict(error='no installed plugin %r to start from' % (based_on,), fix='install it first, or start from the example')
    if source_id == plugin_id:
        return dict(error='the new plugin needs an id of its own', fix='give --id <owner>/<name> different from %s' % source_id)
    try:
        original = host.read_manifest(source)
    except (ValueError, OSError):
        return dict(error='that plugin cannot be read', fix='start from the example')
    src, dst = source.resolve(), folder.resolve()
    if dst == src or src in dst.parents or dst in src.parents:
        return dict(error='the new folder must be outside the plugin it starts from', fix='pick another folder')
    raw = json.loads((source / 'plugin.json').read_text(encoding='utf-8')) if (source / 'plugin.json').is_file() else {}
    if not (isinstance(raw.get('licence'), str) and raw['licence'].strip()) and not any(
            p.is_file() and not p.is_symlink() and p.name.upper().startswith(('LICENSE', 'LICENCE', 'COPYING')) for p in source.iterdir()):
        return dict(error='that plugin states no licence, so it cannot be copied or changed without its author\'s agreement',
                    fix='ask the author to add a licence, or start from the example')
    files, total = [], 0
    for base, dirs, names in os.walk(source, followlinks=False):
        dirs[:] = [d for d in dirs if not (Path(base, d).is_symlink() or d in ('.git', '.github', '__pycache__') or d == host.DEPS or d.startswith(host.DEPS + '-'))]
        for file in names:
            path = Path(base, file)
            if path.is_symlink() or file in ('.verified', DEV_MARK) or file.endswith(('.pyc', '.old')):
                continue
            files.append(path)
            total += path.stat().st_size
    if total > MOST_REMIX_BYTES:
        return dict(error='that plugin is too large to start from (its models and data are not copied)', fix='start from the example')
    for path in files:
        target = folder / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)       # the file's own bytes: a link is never followed
    path = folder / 'plugin.json'
    manifest = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else dict(api=1)
    manifest.update(id=plugin_id, version='0.1.0', author='',
                    based_on=dict(id=original['id'], version=original['version'], author=original['author'] or original['id'].split('/')[0]))
    _name_mine(manifest, name)
    for key in ('share', 'share_code'):   # a port's credit (ported_from) stays; a share code is the original's own
        manifest.pop(key, None)
    path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    from . import plugin_workflows
    plugin_workflows.moved(folder, original['id'], plugin_id)
    mark_made(folder, plugin_id)
    return dict(folder=str(folder), id=plugin_id, based_on=manifest['based_on'],
                next='change what the person asked for, keep the LICENSE and notices as they are, then fv plugin check %s' % folder)


SKILL_WORDS = '''One movement in one sentence, in the order they happen: the start, the contact, the result.
Say the shot size first, then who does what.
'''


def new(folder, plugin_id=None, name=None, kind='page', based_on=None):
    """A plugin folder from the example: kind 'page' (a card kind, a command, settings: the page side's example) or 'node'
    (an engine node and nothing on the page), 'edit' (a node that edits a video with FreeVideo's own video model), 'skill' (a way to word a prompt) or 'workflow' (examples for the canvas), the last two without any
    code. The id must be <owner>/<name>: the owner is the GitHub account that publishes."""
    folder = Path(folder)
    if folder.exists() and any(folder.iterdir()):
        return dict(error='the folder is not empty', fix='pick a new folder')
    plugin_id = plugin_id or folder.name
    if '/' not in plugin_id and hasattr(_host(), 'plugin_id'):
        return dict(error='the id %r has no owner (a bare name would be read as FreeVideo\'s own)' % plugin_id,
                    fix='give --id <owner>/<name>, the owner being the GitHub account that will publish it, e.g. me/%s' % plugin_id)
    from . import plugin_registry
    if '/' in plugin_id and not plugin_registry.ID.fullmatch(plugin_id):      # the plugin list's own rule: an id cannot be changed later
        return dict(error='the id %r cannot be published: %s' % (plugin_id[:120], plugin_registry.ID_TEXT), fix='give --id <owner>/<name> like me/film-grain')
    if valid_id(plugin_id) and _in_plugins(folder) and folder.name != folder_for(plugin_id):
        return dict(error='in the plugins folder FreeVideo loads a plugin only from a folder named after its id', fix='make it in %s' % folder.with_name(folder_for(plugin_id)))
    if based_on:
        return _remix(folder, plugin_id, name, based_on)
    if kind in ('node', 'edit'):
        folder.mkdir(parents=True, exist_ok=True)
        manifest = dict(id=plugin_id, name=name or plugin_id, version='0.1.0', api=2, author='', description='', kinds=['node'],
                        engine=dict(entry='engine.py'))
        if kind == 'edit':
            manifest.update(plugin_video_kit.start(folder, plugin_id))
        else:
            (folder / 'engine.py').write_text(NODE_ENGINE, encoding='utf-8')
    elif kind in ('skill', 'workflow'):
        manifest = dict(id=plugin_id, name=name or plugin_id, version='0.1.0', api=2, author='', description='', permissions=[])
        (folder / (kind + 's')).mkdir(parents=True, exist_ok=True)
        if kind == 'skill':
            (folder / 'skills' / 'one.md').write_text(SKILL_WORDS, encoding='utf-8')
            manifest['skills'] = [dict(file='skills/one.md', label=dict(en='One movement a sentence', zh='一句一个动作'))]
    else:
        shutil.copytree(TEMPLATE, folder, dirs_exist_ok=True)
        manifest = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
        manifest.update(id=plugin_id, name=name or plugin_id, version='0.1.0', author='', description='')
    (folder / 'plugin.json').write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    mark_made(folder, plugin_id)
    first = dict(node='edit engine.py', edit='edit engine.py', skill='edit skills/one.md and its label in plugin.json (fv plugin api skill)',
                 workflow='on the canvas select the cards, save them as a workflow and then as a file into workflows, and name it in plugin.json (fv plugin api workflow)').get(kind, 'edit web/index.js')
    return dict(folder=str(folder), id=plugin_id, next='%s, then fv plugin check %s' % (first, folder))
