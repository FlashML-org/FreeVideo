"""A piece a person adds to the acceleration page with a link: what the link holds in the page's own rows, and the piece one of
its files becomes. lora_repo reads the repository (its file list and the first bytes of the files) and fetches the file later;
nothing is downloaded by looking. Codes and names only: the page says them in words.

A LoRA that makes a video in fewer steps is one more way of sampling, with the steps its name says.
"""
import logging
from pathlib import Path
import re

from .schemes import read

SLOT = 'sampler'
USUAL = 8               # steps taken when neither the file nor its repository says any
STEPS = re.compile(r'(?<![\dA-Za-z.])(\d{1,3})[-_ ]?steps?(?![A-Za-z])', re.I)
SUFFIX = '.safetensors'


def base(data):
    """The piece of a model whose acceleration is a file of its own, so that an added LoRA can take its place; None while there
    is none that can be installed. In the other models the acceleration is part of the weights."""
    able = [piece for piece in data['pieces'].values() if 'model' in piece['slots'] and 'package' in piece and piece.get('state') != 'planned']
    return min(able, key=lambda piece: piece['code'], default=None)


def _model(data):
    """(the model an added piece goes with, that model's own way of sampling)."""
    model = base(data)
    if model:       # the acceleration it comes with, which the added one takes the place of: its original set has none
        return model, next(data['pieces'][slot['fallback'][0]] for slot in data['specs'][model['value']['spec']]['slots'] if slot['id'] == SLOT)
    model = min((piece for piece in data['pieces'].values() if 'model' in piece['slots']
                 and data['specs'][piece['value']['spec']]['kind'].startswith('video')), key=lambda piece: piece['code'])
    return model, next(data['pieces'][i] for i in data['specs'][model['value']['spec']]['original'] if SLOT in data['pieces'][i]['slots'])


def int8_layers():
    """{layer: shape} an added LoRA is put on: those of the INT8 weights of a model with the attention as published. Asked before
    that model is installed, and whatever other one is."""
    from .lora_check import LAYOUT
    return {name.replace('.attn.orig.', '.attn.'): shape for name, shape in LAYOUT.items()
            if re.search(r'^context_embedder$|\.attn\.(orig\.)?to_(q|k|v|out\.0)$|\.ff\.net\.(0\.proj|2)$', name)}


def steps_of(file, repo=''):
    """How many steps a LoRA is made for, as its file's name says, else its repository's; None when neither does."""
    for text in (file.rsplit('/', 1)[-1], file, repo):
        found = STEPS.search(text)
        if found and int(found[1]):
            return int(found[1])
    return None


STEPS_FROM = ('listed', 'header', 'name', 'assumed')


def steps_from(source, said=None, steps=USUAL):
    """Where the steps of a LoRA are from: the 'listed' files whose makers publish them, its own 'header' (`said`: accel_known.told),
    its 'name', or 'assumed': nobody says any, and it is used with the usual ones, which may not be its own."""
    from .accel_known import KNOWN
    if any(source.get('sha256') in row['files'] for row in KNOWN):
        return 'listed'
    if (said or {}).get('steps'):
        return 'header'
    if steps_of(str(source.get('file')), str(source.get('repo') or '')):
        return 'name'
    return 'assumed' if steps == USUAL else 'header'        # another count, and neither of the others says it


def name_of(file, repo):
    """The name shown: the file's own without its steps, which stand beside it; the repository's where that says nothing."""
    from .lora_repo import GENERIC, plain
    base = file.rsplit('/', 1)[-1]
    base = base[:-len(SUFFIX)] if base.lower().endswith(SUFFIX) else base
    for text in (base, repo.split('/')[-1]):
        text = plain(re.sub(r'([-_ ])[-_ ]+', r'\1', STEPS.sub('', text)).strip('-_ .').replace('_', ' '))
        if text and text.lower().replace(' ', '_') not in GENERIC:
            return text
    return 'LoRA'


def rows(found, data=None):
    """The page's rows of a look: the files that could be read, the one chosen first and then those that can be used. `sure` is
    False for a file nobody says the settings of: it is used with the usual ones, and the page says so."""
    from .accel_known import Unsupported, settings, tables
    out, only = [], bool(data and base(data))
    there = tables() if only else None
    for row in found['files']:
        if row.get('reason') == 'many':
            continue                    # more files than are read in one look
        can, why = bool(row.get('usable')), row.get('reason')
        if can and row.get('target') == 'image':
            can, why = False, 'image'
        elif can and only and row.get('partial'):
            can, why = False, 'layers'      # the INT8 weights would leave a part of its training out and say nothing
        steps, sure, passes, refine = steps_of(row['file'], found['repo']), True, 2, None
        if can and only:
            try:
                known = settings(row.get('sha256'), row.get('sampling'), steps, there)
                steps, sure, passes, refine = known['steps'], known['sure'], known['passes'], known.get('refine_steps')
            except Unsupported as error:
                can, why = False, str(error)
        # One of this computer's own files is put into the LoRA folder; from a link, a file that is offered ready to use is that piece.
        offered = read.of_file(data, str(row.get('sha256') or '')) if data and found.get('host') else None
        out.append(dict(id=offered or read.USER + str(row.get('sha256'))[:12], file=row['file'], name=name_of(row['file'], found['repo']), kind=row['kind'], bytes=row['bytes'], can=can,
                        why=None if can else why or 'unknown', steps=steps or USUAL, told=steps is not None, sure=sure, passes=passes, refine=refine))
    return sorted(out, key=lambda row: (row['file'] != found['chosen'], not row['can']))


def piece(data, found, file):
    """The piece a file of a look becomes. ValueError when it cannot be one."""
    from .accel_sets import named
    row = next(row for row in found['files'] if row['file'] == file)
    shown = next(row for row in rows(found, data) if row['file'] == file)
    if not shown['can']:
        raise ValueError(shown['why'])
    # It works like the model's own way of sampling, with other steps: those it was made for, where the model's own has one count.
    _, own = _model(data)
    source = {name: row[name] for name in ('file', 'bytes', 'sha256')}
    if found['host']:               # a file of this computer (accel_file) has no address and no licence to show
        source.update({name: found[name] for name in ('host', 'repo', 'revision')}, license={name: found['license'].get(name) for name in ('name', 'url', 'base')})
    made = dict(id=read.USER + row['sha256'][:12], version=1, slots=[SLOT], show=dict(name=named(shown['name']), line=dict(words='scheme.added')), source=source, target='video',
                **read.steps_piece(own, shown['steps'], shown['passes'], shown['refine']))
    problems = []
    if not read.check_piece(made, made['id'], problems) or problems:
        raise ValueError('; '.join(problems))
    return made


def written(made, found, file):
    """What is written down of an added piece besides where it is from: {piece, official, steps_from}."""
    row = next(row for row in found['files'] if row['file'] == file)
    return dict(piece=made, official=found['official'], steps_from=steps_from(dict(row, repo=found['repo']), row.get('sampling')))


def local(made):
    """Whether an added piece was a file of this computer: it is in the LoRA folder from the start, so nothing is fetched for it."""
    return 'source' in made and set(made['source']) == read.LOCAL_SOURCE[0]


def readable(data, kept):
    """The added pieces a file on the disk names, without those that are not whole. A file of this computer that is not there
    now is one of them: it keeps its name, and whoever shows it says that it is gone (accel_page.Page.lost). `steps_from` stands
    in a piece where it was written down."""
    out = {}
    for row in kept if isinstance(kept, list) else []:
        made, problems = row.get('piece') if isinstance(row, dict) else None, []
        try:
            if read.check_piece(made, 'added', problems) and not problems and made['id'].startswith(read.USER) and made['slots'] == [SLOT]:
                out[made['id']] = dict(made, steps_from=row['steps_from']) if row.get('steps_from') in STEPS_FROM else made
        except (AttributeError, KeyError, TypeError):
            continue
    return out


def row_id(made):
    """The piece's own row in the download queue (lora_repo.add)."""
    return 'lora-' + made['source']['sha256'][:12]


def loras(root):
    """The LoRA folder of an installation."""
    from .comfy_library import lora_folder
    from .swap_lora import installation_folders
    folders = installation_folders(root)
    if folders is None:
        raise FileNotFoundError('loras')
    return lora_folder(folders)


def path_of(kept, loras):
    """Where the file of a local piece is: in the folder it was put into, and where that has none, in the LoRA folder of now."""
    from .long_paths import io_path
    folder = kept.get('folder')
    if isinstance(folder, str) and folder:
        path = Path(folder) / kept['file']
        if io_path(path).is_file():
            return path
    return Path(loras()) / kept['file']


def on_this_computer(root):
    """{row_id: (path, sha256)} of the added pieces that were a file of this computer, for what makes the videos (chosen_model).
    Whether the file is still there, and still that one, is asked by it."""
    from .accel_use import added
    out = {}
    try:
        rows = added(root)
    except OSError:
        return out
    for kept in rows:
        for made in readable(None, [kept]).values():
            if local(made) and isinstance(kept.get('file'), str):
                try:
                    out[row_id(made)] = path_of(kept, lambda: loras(root)), made['source']['sha256']
                except OSError:             # its disk is not there: it cannot be used now
                    continue
    return out


class Links:
    """An installation's: looking at a link, and putting an added file into the download queue."""

    def __init__(self, folder, store, loras):
        self.folder, self.store, self.loras = folder, store, loras

    def look(self, address):
        from . import lora_repo
        return lora_repo.look(address, token=lora_repo.saved_token(), mirror=lora_repo.uses_mirror(self.folder), targets=int8_layers())

    def look_file(self, path):
        from . import accel_file
        return accel_file.look(path, int8_layers())

    def sweep(self):
        """What a launcher that ended in the middle of an add left in the LoRA folder. On a thread of its own: the folder can be on a
        slow disk, or on one that is asleep, and nothing on the page waits for this."""
        import threading
        from . import lora_add

        def work():
            try:
                lora_add.sweep(self.loras())
            except Exception:           # noqa: BLE001 - it is looked for again the next time
                logging.debug('[FreeVideo] The LoRA folder was not swept', exc_info=True)
        threading.Thread(target=work, name='freevideo-acceleration-sweep', daemon=True).start()

    def place(self, found, adding):
        """{file, folder}: its name in the LoRA folder, and which that was. `adding`: an accel_file.Adding, to give it up."""
        from . import accel_file
        from .lora_add import AddError
        try:
            folder = self.loras()
        except OSError:
            raise AddError('no_folder') from None
        return dict(file=accel_file.place(found, folder, adding), folder=str(folder))

    def has(self, kept):
        """Whether the file of a local piece is where it was put."""
        from .long_paths import io_path
        try:
            return io_path(path_of(kept, self.loras)).stat().st_size == kept['piece']['source']['bytes']
        except Exception:               # noqa: BLE001 - whatever its folder answers, a file that cannot be found is not there
            return False

    def start(self, kept):
        """The row of its download, made when the piece is to be used and not before."""
        from . import lora_repo
        source = kept['piece']['source']
        row = {name: source[name] for name in ('file', 'bytes', 'sha256')}
        found = dict({name: source[name] for name in ('host', 'repo', 'revision', 'license')}, public=kept['public'], official=kept['official'],
                     files=[dict(row, usable=True, target='video')])
        return lora_repo.add(self.store, found, source['file'], self.loras())
