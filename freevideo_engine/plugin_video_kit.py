"""What whoever makes a plugin that edits with FreeVideo's own video model starts from, and what is looked at in it.

  USAGE            one line for each part of the interface (plugin_dev.api: `fv plugin api video`, `clip`, `generate`, ...)
  start(folder)    the parts of `fv plugin new --kind edit`: a node that draws one place of a video again, and its example workflow
  problems(folder) what would only go wrong once a video is being made, read from the code before anything runs

Only the code is read here: nothing of the plugin runs, and no model is needed."""
import ast
import json
import re
from pathlib import Path

ASKED = ('words', 'was', 'each')      # what a node may ask of generate beyond the basic: video_model=['words']

MENU = dict(zh=8, en=24)         # letters a name in a menu has room for
USAGE = {
    'video': "context.video, interface 2, only for a node made with api.node(..., video_model=True): FreeVideo's own video model. video.open(path, first=0, count=None, seed=1) or video.open(frames=<array>, seed=1) -> clip: "
             'a video, or a part of it (frame numbers at 24 a second), ready to be edited; video.limits: how long one can be; video.generate(...) (generate). The model and its memory are FreeVideo\'s: a plugin is never given the model',
    'clip': 'what video.open gives. clip.signal and clip.noise: numpy float32 [time, height, width, channels], both may be changed; clip.fresh_noise(n): other noise of the same size, the same again for the same seed and n; '
            'clip.cells(masks, grow=24, feather=16): what a mask input gave (its path), a mask for each frame (white where it may change) or one for all of them -> the cells to give generate; grow and feather in pixels, 0 for exactly that; clip.grid: frames, height, width of the opened part, '
            'cell and block (pixels), channels, time(i) (the place in time of frame i). Take sizes from grid, never write them down: another model has others; '
            "clip.prompt: the words the video was made from, '' where they are not known: a prompt for an edit that keeps the scene, when the person wrote none; not for a removal, it names what is to go",
    'generate': "video.generate(clip, area=, prompt=, start=, redraw=None, words=None, was=None, each=None) -> made. area: where the result may differ; everything outside stays the original, picture and sound. redraw: the part of area the model draws, "
                'all of it when left out; the rest of area is shown as clip.signal has it. start: how much noise to begin from, 1 = from nothing, lower keeps more; never the number of a step. It begins at the step whose noise is nearest, and most of the steps are near 1: 0.97 draws six of eight, 0.88 three, 0.7 and less the last one alone, which changes next to nothing; made.started says which it was. words, was, each: ask for them with video_model=[...]',
    'edit': "api.node(..., kind='video-edit', video_model=True): an edit of a video, which people find where they edit (the editor, the menu of a creation, the canvas) with the controls FreeVideo already has; places=['clip-editor', 'work-menu', 'canvas'] to name only some. "
            "Inputs: the video; {'name': 'where', 'type': 'mask', 'of': 'clip'}: a place people mark, or {'type': 'move', 'of': 'clip'}: marked and dragged to its new place (gives from, to, dx, dy); {'name': 'span', 'type': 'range', 'of': 'clip', 'optional': True}: a stretch of time (gives start, end, first, count, all of it when left empty); then texts, numbers, switches",
    'made': "what generate gives. made.save('video') -> the file, to be returned as an output: the whole of the original with only the part you opened and changed put in its place; made.open() -> a clip to go on from; made.started: [the step it began at, of how many]; both the same: only the last one was drawn, so begin with more; made.settings: what was used",
    'words': "generate(words=[{'text': 'red ball', 'strength': 3, 'area': cells, 'until': 0.5}]): how much the picture looks at a word of the prompt, 1 = as it is, 0 = not at all; area and until may be left out. Needs video_model=['words']",
    'was': "generate(prompt='a man in a green coat', was='a man in a red coat', ...): changes how a thing looks and keeps its shape; was says what is there now. Not together with redraw or a changed clip.noise; about twice the time. Needs video_model=['was']",
    'each': "generate(each=function): called after each step with step.left (noise left, 1 to 0), step.picture, step.noise, step.area, all of which it may change; 60 seconds each time, no graphics card and no video.* inside. Needs video_model=['each']",
    'on_card': 'context.on_card(function, ...) -> what the function returns: your own model on the graphics card, in a process that ends when it is done. The function stands at the outermost level of the file; it is given, and gives, only '
               'numbers, text, lists, dictionaries, numpy arrays and paths; no video.* inside. import torch in it, not in run',
}

NODE = 'redraw_spot'
WORKFLOW = 'workflows/redraw.freevideo.json'
SAMPLE = 'workflows/sample.mp4'
ENGINE = '''"""Draws one place of a video again, as the words say. FreeVideo's own video model draws; this file says where and from what."""


def run(given, context):
    video, span = context.video, given['span']
    clip = video.open(given['clip'], first=span['first'], count=span['count'], seed=given['seed'])
    area = clip.cells(given['where'])       # what the person marked; a plugin can also find the place itself: context.on_card
    made = video.generate(clip, area=area, prompt=given['prompt'], start=given['change'] / 100)
    return {'video': made.save('video')}


def register(api):
    api.node('redraw_spot', label={'en': 'Redraw a spot', 'zh': '重绘一处'}, kind='video-edit', video_model=True, run=run,
             inputs=[{'name': 'clip', 'type': 'video', 'label': {'en': 'Video', 'zh': '视频'}},
                     {'name': 'where', 'type': 'mask', 'of': 'clip', 'label': {'en': 'Where', 'zh': '哪里'}},
                     {'name': 'span', 'type': 'range', 'of': 'clip', 'optional': True, 'label': {'en': 'From when to when', 'zh': '哪一段'}},
                     {'name': 'prompt', 'type': 'text', 'main': True, 'lines': 3, 'default': 'a wooden table by a window with a vase of yellow tulips on it',
                      'placeholder': {'en': 'Describe the whole picture after the change, not only the marked spot', 'zh': '描述改好后的整个画面，不只写圈出的那一处'}, 'label': {'en': 'After the change', 'zh': '改好的画面'}},
                     {'name': 'change', 'type': 'number', 'main': True, 'default': 100, 'min': 10, 'max': 100, 'step': 1, 'unit': '%',
                      'label': {'en': 'Amount of change', 'zh': '改动多少'}},
                     {'name': 'seed', 'type': 'number', 'default': 1, 'min': 0, 'max': 999999, 'step': 1, 'label': {'en': 'Seed', 'zh': '随机种子'}}],
             outputs=[{'name': 'video', 'type': 'video', 'label': {'en': 'Video', 'zh': '视频'}}])
'''


def start(folder, plugin_id):
    """Writes the example's files into `folder` and gives what plugin.json says of them."""
    from . import plugin_try
    folder = Path(folder)
    (folder / 'workflows').mkdir(parents=True, exist_ok=True)
    (folder / 'engine.py').write_text(ENGINE, encoding='utf-8')
    plugin_try._sample_media('video', folder / SAMPLE)
    card = lambda key, kind, dx, **more: dict(key=key, id=key, type=kind, dx=dx, dy=0, w=320, h=180, versions=[], current=None, **more)
    workflow = dict(kind='freevideo.workflow', version=1, name='Redraw a spot', clip=dict(
        kind='freevideo.cards', version=1, canvas=None, origin=dict(x=0, y=0), inputs=[],
        cards=[card('c0', 'shot', 0), card('c1', '%s.node-%s' % (plugin_id, NODE), 400, settings=dict(fields=dict(where=dict(at=0, shapes=[dict(kind='rect', x=.05, y=.55, w=.25, h=.4)]))))],
        links=[{'use': 'reference', 'order': 0, 'from': dict(key='c0', port='out'), 'to': dict(key='c1', port='clip')}]))
    (folder / WORKFLOW).write_text(json.dumps(workflow, indent=1, ensure_ascii=False) + '\n', encoding='utf-8')
    return dict(workflows=[dict(file=WORKFLOW, label=dict(en='Redraw a spot', zh='重绘一处'),
                                media=dict(c0=dict(file=SAMPLE, **{'from': 'Made with FreeVideo', 'licence': 'Apache-2.0'})))])


# What is looked at in the code -----------------------------------------------------------------------------------------
def _name(node):
    return node.id if isinstance(node, ast.Name) else None


def _keywords(call):
    return {one.arg: one.value for one in call.keywords if one.arg}


def _calls(tree, name):
    """The calls of a method of this name: x.name(...)."""
    return [one for one in ast.walk(tree) if isinstance(one, ast.Call) and isinstance(one.func, ast.Attribute) and one.func.attr == name]


def _nothing(value):
    return value is None or isinstance(value, ast.Constant) and value.value in (None, False)


class _File:
    """One file of the plugin: its functions, its nodes, and which of them draw with the video model."""

    def __init__(self, tree):
        self.tree = tree
        self.outer = {one.name: one for one in tree.body if isinstance(one, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.functions = [one for one in ast.walk(tree) if isinstance(one, (ast.FunctionDef, ast.AsyncFunctionDef))]
        self.nodes = [(call, _keywords(call)) for call in _calls(tree, 'node') if 'run' in _keywords(call)]
        self.contexts = {}      # function -> the name its context has
        for one in self.functions:
            given = [arg.arg for arg in (*one.args.posonlyargs, *one.args.args)]
            if len(given) == 2 and (given[1] == 'context' or any(_name(keywords['run']) == one.name for _, keywords in self.nodes)):
                self.contexts[one] = given[1]

    def videos(self, function):
        """Where this function takes the video model from its context."""
        context = self.contexts.get(function)
        return [one for one in ast.walk(function) if isinstance(one, ast.Attribute) and one.attr == 'video' and context and _name(one.value) == context]

    def models(self, function):
        """The names in this function that hold the context, the model or a clip of it: none of them can go into another process."""
        held = {self.contexts[function]} if function in self.contexts else set()
        for one in ast.walk(function):
            if not isinstance(one, ast.Assign):
                continue
            value = one.value
            taken = isinstance(value, ast.Attribute) and value.attr == 'video' and _name(value.value) in held or \
                isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) and value.func.attr in ('open', 'generate') and \
                (_name(value.func.value) in held or isinstance(value.func.value, ast.Attribute) and value.func.value.attr == 'video')
            if taken:
                held |= {target.id for target in one.targets if isinstance(target, ast.Name)}
        return held


def _asked(value):
    """What video_model=... of a node asks for: a set, None when it is not there, 'other' when it is not written out."""
    if _nothing(value):
        return None
    if isinstance(value, ast.Constant) and value.value is True:
        return set()
    if isinstance(value, (ast.List, ast.Tuple)) and all(isinstance(one, ast.Constant) and isinstance(one.value, str) for one in value.elts):
        return {one.value for one in value.elts}
    return 'other'


def _written(folder):
    """(its place, tree) of the plugin's own files."""
    for path in sorted(Path(folder).rglob('*.py')):
        relative = path.relative_to(folder)
        if any(part.startswith(('.', '__pycache__', 'node_modules')) for part in relative.parts) or relative.name.startswith('test_') or relative.parts[0] in ('tests', 'test'):
            continue
        try:
            yield relative.as_posix(), ast.parse(path.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, SyntaxError, ValueError, RecursionError):
            continue            # said by the load


def problems(folder):
    """([(where, problem, fix)] of what cannot work, the same of what is only pointed out)."""
    wrong, pointed = [], []
    for place, tree in _written(folder):
        file = _File(tree)
        _nodes(file, place, wrong, pointed)
        _drawing(file, place, wrong)
        _card(file, place, wrong)
    return wrong[:12], pointed[:5]


def _nodes(file, place, wrong, pointed):
    for call, keywords in file.nodes:
        where, asked, run = '%s:%d' % (place, call.lineno), _asked(keywords.get('video_model')), file.outer.get(_name(keywords['run']))
        if isinstance(asked, set) and asked - set(ASKED):
            wrong.append((where, 'video_model asks for %s, which there is not' % ', '.join(sorted(asked - set(ASKED))[:3]), 'True, or a list of %s' % ', '.join(ASKED)))
        if asked is not None and not _nothing(keywords.get('gpu')):
            wrong.append((where, 'gpu and video_model stand together', 'leave gpu out: run has no graphics card of its own here; what needs one goes in context.on_card'))
        _named(keywords, where, wrong, pointed)
        if run is None:
            continue
        if file.videos(run) and asked is None:
            wrong.append((where, 'run uses context.video and the node does not say so', 'api.node(..., video_model=True)'))
        if asked is None or asked == 'other':
            continue
        used = {name for one in _calls(run, 'generate') for name in ASKED if not _nothing(_keywords(one).get(name))}
        if used - asked:
            wrong.append((where, 'run uses %s and the node does not ask for it' % ', '.join(sorted(used - asked)), 'video_model=%r' % sorted(used | asked & set(ASKED))))
        if (asked & set(ASKED)) - used and _calls(run, 'generate'):
            pointed.append((where, 'asks for %s and run does not use it' % ', '.join(sorted(asked - used)), 'take it out: where the model cannot do it, the node is not shown'))
        for one in ast.walk(run):
            names = [alias.name for alias in one.names] if isinstance(one, ast.Import) else [one.module or ''] if isinstance(one, ast.ImportFrom) else ()
            if any(name.split('.')[0] == 'torch' for name in names):
                pointed.append(('%s:%d' % (place, one.lineno), 'torch in run, which has no graphics card', 'put what needs the card in a function of its own and call context.on_card(function, ...)'))
                break


def _named(keywords, where, wrong, pointed):
    """The name of an edit stands in a menu between FreeVideo's own."""
    kind, label = keywords.get('kind'), keywords.get('label')
    if _nothing(kind) or not isinstance(label, ast.Dict):
        return
    for key, value in zip(label.keys, label.values):
        if not (isinstance(key, ast.Constant) and isinstance(value, ast.Constant) and isinstance(value.value, str)):
            continue
        most = MENU.get(str(key.value).split('-')[0])
        if most and len(value.value) > most:
            wrong.append((where, 'the name %r is too long for a menu' % value.value[:40], 'A feature name can have up to 8 Chinese characters or 24 letters'))
        elif re.search(r'(?i)\bAI\b|智能|一键|\bsmart\b|\bone.click\b', value.value) or value.value in ('Remove', '去掉', 'Edit', '编辑'):
            pointed.append((where, 'the name %r does not say what people get' % value.value[:40], 'a verb and what it is done to: Remove object, 去掉物体'))


def _drawing(file, place, wrong):
    seen = set()
    for function in file.functions:
        held = file.models(function)
        if not held and not file.videos(function):
            continue
        for call in _calls(function, 'generate'):
            owner = call.func.value
            if call in seen or not (_name(owner) in held or isinstance(owner, ast.Attribute) and owner.attr == 'video'):
                continue
            seen.add(call)
            where, keywords, rest = '%s:%d' % (place, call.lineno), _keywords(call), any(one.arg is None for one in call.keywords)
            missing = [name for name in ('area', 'prompt', 'start') if name not in keywords and not rest]
            if missing and len(call.args) < 2:
                wrong.append((where, 'generate without %s' % ', '.join(missing), 'video.generate(clip, area=clip.cells(masks), prompt=..., start=1.0)'))
            begin = keywords.get('start')
            if isinstance(begin, ast.Constant) and (type(begin.value) not in (int, float) or not 0 < begin.value <= 1):
                wrong.append((where, 'start is %r' % (begin.value,), 'how much noise it begins from, above 0 and up to 1, not the number of a step: models take different numbers of steps'))
            if not _nothing(keywords.get('was')) and not _nothing(keywords.get('redraw')):
                wrong.append((where, 'was and redraw stand together', 'one of them: was changes how a thing looks and keeps its shape, redraw draws it new'))
            noisy = next((one for one in ast.walk(function) if isinstance(one, (ast.Assign, ast.AugAssign)) for target in (one.targets if isinstance(one, ast.Assign) else [one.target])
                          for inner in ast.walk(target) if isinstance(inner, ast.Attribute) and inner.attr == 'noise' and _name(inner.value) in held), None)
            if not _nothing(keywords.get('was')) and noisy:
                wrong.append(('%s:%d' % (place, noisy.lineno), 'the noise is changed and was is used', 'leave clip.noise as it is: with was every step has noise of its own'))
            for name in ('each',):
                step = file.outer.get(_name(keywords.get(name))) or next((one for one in ast.walk(function) if isinstance(one, ast.FunctionDef) and one.name == _name(keywords.get(name))), None)
                busy = step and next((one for one in (*_calls(step, 'generate'), *_calls(step, 'on_card'), *_calls(step, 'open')) if isinstance(one.func.value, ast.Attribute) or _name(one.func.value) in held), None)
                if busy:
                    wrong.append(('%s:%d' % (place, busy.lineno), '%s inside the function given as each' % busy.func.attr, 'do it before generate: the model has the graphics card and waits for this function'))
        for call in _calls(function, 'save'):
            first = call.args[0] if call.args else None
            if isinstance(first, ast.Constant) and isinstance(first.value, str) and any(sign in first.value for sign in './\\') and _keywords(call) == {} and _name(call.func.value) in held:
                wrong.append(('%s:%d' % (place, call.lineno), 'made.save is given a file name', "made.save('video'): a name without an ending or a folder; it gives the file"))


def _card(file, place, wrong):
    for function in file.functions:
        held = file.models(function)
        for call in _calls(function, 'on_card'):
            if function not in file.contexts or _name(call.func.value) != file.contexts[function]:
                continue
            where, first = '%s:%d' % (place, call.lineno), call.args[0] if call.args else None
            name = _name(first)
            if first is None or isinstance(first, (ast.Lambda, ast.Call, ast.Constant)) or name and name not in file.outer and any(one.name == name for one in file.functions):
                wrong.append((where, 'on_card is not given a function of the outermost level', 'def it beside run, not inside it, and give its name: context.on_card(find, path). It runs in a process of its own'))
                continue
            handed = next((_name(value) for value in (*call.args[1:], *(one.value for one in call.keywords)) if _name(value) in held), None)
            if handed:
                wrong.append((where, 'on_card is handed %s' % handed, 'only numbers, text, lists, dictionaries, numpy arrays and paths go to another process: hand it the path or clip.signal'))
            inside = file.outer.get(name)
            if inside is not None and any(_name(one) == 'context' or isinstance(one, ast.Attribute) and one.attr == 'video' and _name(one.value) == 'context' for one in ast.walk(inside)):
                wrong.append((where, '%s uses the context' % name, 'give it what it needs and do the rest in run: video.* there would wait for the card it holds itself'))
