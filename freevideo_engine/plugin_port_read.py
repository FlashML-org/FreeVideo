"""What the port check reads out of a project's own files besides its licence: models its libraries fetch by themselves, the
projects it says it took code from, and what each ComfyUI node takes and gives. Text only: nothing is run or imported."""
from __future__ import annotations

import ast
import re

MAX_CREDITS, MAX_NODES, MAX_SAYS = 40, 250, 140
# The code is a stranger's, so what is followed in it has an end: classes looked at for one node, inputs or parents of one class.
MAX_PARENTS, MAX_PORTS = 50, 200

# ------------------------------------------------------------------ models a library fetches: no address stands in the code

_PIPELINES = re.compile(r'\bfrom[ \t]+torchaudio\.pipelines[ \t]+import[ \t]*(\([^)]{0,600}\)|[^\n#]{1,300})')
_PIPELINE = re.compile(r'\btorchaudio\.pipelines\.([A-Z][A-Z0-9_]{2,80})\b')
_HUB = re.compile(r'\btorch\.hub\.load\(\s*(?:repo_or_dir\s*=\s*)?[\'"]([\w.-]{1,100}/[\w.-]{1,100})')
_TIMM = re.compile(r'\btimm\.create_model\(\s*[\'"]([\w.-]{1,120})[\'"][^)\n]{0,200}\bpretrained\s*=\s*True')
_VISION = re.compile(r'\b(?:torchvision\.)?models\.(\w{3,60})\([^)\n]{0,200}\b(?:pretrained\s*=\s*True|weights\s*=\s*[^N\s])')
_FACE = re.compile(r'\bFaceAnalysis\(')
# The one library whose own terms for its models are known and fixed (its README: "non-commercial research purposes only").
_INSIGHTFACE = 'non-commercial research (insightface)'


def library_models(text):
    """{source: licence or None} of the models the libraries used here download by themselves."""
    seen = {}
    for hit in _PIPELINES.finditer(text):
        for name in re.findall(r'\b[A-Z][A-Z0-9_]{2,80}\b', hit.group(1)):
            seen['torchaudio.pipelines.' + name] = None
    for hit in _PIPELINE.finditer(text):
        seen['torchaudio.pipelines.' + hit.group(1)] = None
    for hit in _HUB.finditer(text):
        seen['torch.hub: ' + hit.group(1)] = None
    for hit in _TIMM.finditer(text):
        seen['timm: ' + hit.group(1)] = None
    if 'torchvision' in text:
        for hit in _VISION.finditer(text):
            seen['torchvision.models.' + hit.group(1)] = None
    if 'insightface' in text and _FACE.search(text):
        seen['insightface'] = _INSIGHTFACE
    return seen


# ------------------------------------------------------------------ whose code is in it

_LINK = re.compile(r'github\.com/([A-Za-z0-9-]{1,39})/([A-Za-z0-9._-]{1,100})(?!/(?:issues|pull|discussions)\b)(?![A-Za-z0-9._-])')
_TOOK = re.compile(r'\b(?:code|based|credits?|thanks?|adapt\w*|port(?:ed|s)?|encapsulat\w*|original\w*|borrow\w*|modif\w+|copied|taken|derived|'
                   r'fork\w*|implementation|refer\w*)\b|代码|来自|感谢|基于|改编|移植|封装|参考|原作者', re.I)
_HEADER = re.compile(r'^\s*(?:#|//|\*|"""|\'\'\')?.{0,120}?\b(?:by|copyright|\(c\)|author)\b.{0,160}$', re.I)
_LICENCE = re.compile(r'\b(?:licen[cs]e|copyright|\(c\))', re.I)
HEADER_LINES = 12
MAX_SECTIONS = 24
_TITLE = re.compile(r'^\s{0,3}#{1,6}\s+(\S.{0,399})$')


def credits(rel, text, own, readme=False):
    """The lines of one file that name another project or author: [(project or None, 'file:line', what it says, the heading of the
    README it stands under or None)]."""
    rows, section = [], None
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > 4000:
            line = line[:4000]
        if readme and (title := _TITLE.match(line)):
            section = ' '.join(re.sub(r'<[^>]{0,200}>|[*`#]', '', title.group(1)).split())[:60] or section
        links = {'/'.join((o, r.removesuffix('.git').rstrip('.'))) for o, r in _LINK.findall(line)}
        links = sorted(x for x in links if x.lower() != own.lower())
        says = ' '.join(line.split())
        if readme:
            if links and _TOOK.search(line):
                at = min(line.find(x.split('/')[0]) for x in links)
                says = ' '.join(line[max(0, at - MAX_SAYS):at + MAX_SAYS // 2].split()) if len(says) > MAX_SAYS else says
                rows += [(x, '%s:%d' % (rel, number), says, section) for x in links]
        elif links and line.lstrip()[:1] in ('#', '/', '*', '"', "'", 'h') or links and _TOOK.search(line):
            rows += [(x, '%s:%d' % (rel, number), says[:MAX_SAYS], None) for x in links]
        elif number <= HEADER_LINES and _LICENCE.search(line) and _HEADER.match(line):
            rows.append((None, '%s:%d' % (rel, number), says[:MAX_SAYS], None))
    return rows


def grouped(rows):
    """One row a project, with where it is named and the README headings it is named under, which often are the names of the nodes
    its code is in; at most MAX_CREDITS, the ones a source file names first."""
    seen = {}
    for project, where, says, section in sorted(rows, key=lambda row: row[1].upper().startswith('README')):
        row = seen.setdefault((project or says).lower(), dict(project=project, where=[], says=says, sections=[]))
        if len(row['where']) < 3:
            row['where'].append(where)
        if section and section not in row['sections'] and len(row['sections']) < MAX_SECTIONS:
            row['sections'].append(section)
    return list(seen.values())[:MAX_CREDITS]


# ------------------------------------------------------------------ the nodes of a ComfyUI pack

MEDIA = {'IMAGE': 'image', 'MASK': 'mask', 'AUDIO': 'audio', 'VIDEO': 'video'}
PLAIN = {'STRING': 'text', 'INT': 'number', 'INTEGER': 'number', 'FLOAT': 'number', 'BOOLEAN': 'boolean', 'COMBO': 'choice', 'COLOR': 'color'}


def _kind(value):
    if isinstance(value, ast.Tuple) and value.elts:
        value = value.elts[0]
    if isinstance(value, ast.Constant) and isinstance(value.value, str):
        return MEDIA.get(value.value.upper()) or PLAIN.get(value.value.upper()) or value.value[:40]
    return 'choice'      # a list, or a name that holds one


def _inputs(method):
    """{'required': [...], 'optional': [...]} of the kinds INPUT_TYPES returns, as far as it is written out."""
    out = dict(required=[], optional=[])
    for node in ast.walk(method):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values):
            if isinstance(key, ast.Constant) and key.value in out and isinstance(value, ast.Dict):
                out[key.value] += [_kind(v) for k, v in zip(value.keys, value.values) if k is not None][:MAX_PORTS - len(out[key.value])]
    return out


def _schema(method):
    """What a node of ComfyUI's newer form says in define_schema, as (name, takes, gives): io.Schema(node_id="…",
    inputs=[io.Image.Input("image", optional=True), …], outputs=[io.Image.Output()]). A part not written out there is None."""
    call = next((n for n in ast.walk(method) if isinstance(n, ast.Call) and (getattr(n.func, 'attr', None) or getattr(n.func, 'id', None)) == 'Schema'), None)
    said = {k.arg: k.value for k in call.keywords} if call else {}

    def ports(value, end):
        """[(kind, optional)] of a list of io.<Kind>.Input(…) or .Output(…), or None."""
        if not isinstance(value, (ast.List, ast.Tuple)):
            return None
        rows = []
        for port in value.elts[:MAX_PORTS]:
            if not (isinstance(port, ast.Call) and isinstance(port.func, ast.Attribute) and port.func.attr == end):
                return None
            of = port.func.value
            if isinstance(of, ast.Call) and of.args and isinstance(of.args[0], ast.Constant):      # io.Custom("NAME").Input
                kind = str(of.args[0].value)[:40]
            else:
                kind = getattr(of, 'attr', None) or getattr(of, 'id', None) or 'other'
            kind = MEDIA.get(kind.upper()) or PLAIN.get(kind.upper()) or ('choice' if kind == 'DynamicCombo' else kind.upper())
            rows.append((kind, any(k.arg == 'optional' and isinstance(k.value, ast.Constant) and k.value.value is True for k in port.keywords)))
        return rows
    takes, gives, name = ports(said.get('inputs'), 'Input'), ports(said.get('outputs'), 'Output'), said.get('node_id')
    if takes is not None:
        takes = dict(required=[kind for kind, optional in takes if not optional], optional=[kind for kind, optional in takes if optional])
    return (name.value[:80] if isinstance(name, ast.Constant) and isinstance(name.value, str) else None), takes, gives and [kind for kind, _ in gives]


def why_not(needs, gives):
    """Why a node has no place of its own on the canvas (None: it has), as interface 2 has them."""
    known = {*MEDIA.values(), *PLAIN.values()}
    if any(kind not in known for kind in (*needs, *gives)) or 'color' in gives:
        return 'objects'          # hands a model, a latent, a colour or the like to the next node: do the whole chain in one node
    made, taken = (any(kind in MEDIA.values() for kind in kinds) for kinds in (gives, needs))
    return None if made or (taken and 'text' in gives) else 'text_only'      # what a caption says becomes a card


def nodes(texts):
    """The nodes a pack's Python files register, one line each ("Film V2: image, image? -> image"; ? is optional, plain values
    are left out), by whether they have a place on the canvas: {'fits': [...], 'objects': [...], ...}. What a node has from the
    class it is made from counts; 'unread' names those whose inputs or outputs are not written out in the code."""
    classes, names = {}, {}
    for text in texts:
        if not any(word in text for word in ('INPUT_TYPES', 'NODE_CLASS_MAPPINGS', 'RETURN_TYPES', 'define_schema')):
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                classes.setdefault(node.name, _class(node))
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if isinstance(key, ast.Constant) and isinstance(key.value, str) and isinstance(value, ast.Name):
                        names.setdefault(value.id, key.value[:80])
    parents = {base for row in classes.values() for base in row['bases']}
    out, count, looked = {}, 0, 0
    for name, row in classes.items():
        if name in parents and name not in names:      # what others are made from, not a node itself
            continue
        if not row['schema'] and not (row['takes'] or row['gives'] is not None or name in names):
            continue
        looked += 1
        if looked > 4 * MAX_NODES or count == MAX_NODES:
            break
        takes, gives = _whole(name, classes)
        if takes is None and not row['schema']:
            continue
        count += 1
        shown = names.get(name) or row['name'] or name
        if takes is None or gives is None:      # it says so in a way that is not read here
            out.setdefault('unread', []).append(shown[:200])
            continue
        plain = PLAIN.values()
        media = [k for k in takes['required'] if k not in plain] + [k + '?' for k in takes['optional'] if k not in plain]
        line = '%s: %s -> %s' % (shown, ', '.join(media) or 'no media', ', '.join(gives) or 'nothing')
        out.setdefault(why_not(takes['required'], gives) or 'fits', []).append(line[:200])
    return out


def _class(node):
    """What one class says of itself: takes and gives (None: it does not), whether it adds to its parent's inputs, its parents."""
    schema = next((n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == 'define_schema'), None)
    if schema is not None:
        name, takes, gives = _schema(schema)
        return dict(takes=takes, more=False, gives=gives, schema=True, name=name, bases=[])
    method = next((n for n in node.body if isinstance(n, ast.FunctionDef) and n.name == 'INPUT_TYPES'), None)
    gives = next((n.value for n in node.body if isinstance(n, ast.Assign) and
                  any(isinstance(t, ast.Name) and t.id == 'RETURN_TYPES' for t in n.targets)), None)
    return dict(takes=_inputs(method) if method else None, more=bool(method) and any(isinstance(n, ast.Name) and n.id == 'super' for n in ast.walk(method)),
                gives=[_kind(v) for v in gives.elts[:MAX_PORTS]] if isinstance(gives, (ast.Tuple, ast.List)) else None,
                schema=False, name=None,
                bases=[b.id if isinstance(b, ast.Name) else b.attr for b in node.bases[:MAX_PARENTS] if isinstance(b, (ast.Name, ast.Attribute))])


def _whole(name, classes):
    """(takes, gives) of a class with what it has from its parents; None for what none of them says. Beyond MAX_PARENTS classes
    nothing is looked up, and the node counts as one that could not be read (gives None)."""
    takes, gives, more, left, seen = None, None, True, [name], set()
    while left:
        at = left.pop(0)
        row = classes.get(at)
        if row is None or at in seen:
            continue
        if len(seen) == MAX_PARENTS:
            return takes, None
        seen.add(at)
        if row['takes'] is not None and more:
            takes = row['takes'] if takes is None else {key: row['takes'][key] + takes[key] for key in takes}
            more = row['more']
        gives = row['gives'] if gives is None else gives
        left = row['bases'] + left
    return takes, gives
