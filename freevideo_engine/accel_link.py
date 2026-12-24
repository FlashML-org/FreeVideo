"""A piece a person adds to the acceleration page with a link: what the link holds in the page's own rows, and the piece one of
its files becomes. lora_repo reads the repository (its file list and the first bytes of the files) and fetches the file later;
nothing is downloaded by looking. Codes and names only: the page says them in words.

A LoRA that makes a video in fewer steps is one more way of sampling, with the steps its name says.
"""
import copy
import re

from .schemes import read

# Whether a video can be made with an added LoRA in place of the acceleration that is part of the installed weights. Until it can,
# the page is given no Links and shows no field for one (accel_page.Page).
USABLE = False
SLOT = 'sampler'
USUAL = 8               # steps taken when neither the file nor its repository says any
STEPS = re.compile(r'(?<![\dA-Za-z.])(\d{1,3})[-_ ]?steps?(?![A-Za-z])', re.I)
SUFFIX = '.safetensors'


def steps_of(file, repo=''):
    """How many steps a LoRA is made for, as its file's name says, else its repository's; None when neither does."""
    for text in (file.rsplit('/', 1)[-1], file, repo):
        found = STEPS.search(text)
        if found and int(found[1]):
            return int(found[1])
    return None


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


def rows(found):
    """The page's rows of a look: the files that could be read, the one chosen first and then those that can be used."""
    out = []
    for row in found['files']:
        if row.get('reason') == 'many':
            continue                    # more files than are read in one look
        can, why = bool(row.get('usable')), row.get('reason')
        if can and row.get('target') == 'image':
            can, why = False, 'image'
        steps = steps_of(row['file'], found['repo'])
        out.append(dict(id=read.USER + str(row.get('sha256'))[:12], file=row['file'], name=name_of(row['file'], found['repo']), kind=row['kind'], bytes=row['bytes'], can=can,
                        why=None if can else why or 'unknown', steps=steps or USUAL, told=steps is not None))
    return sorted(out, key=lambda row: (row['file'] != found['chosen'], not row['can']))


def piece(data, found, file):
    """The piece a file of a look becomes. ValueError when it cannot be one."""
    from .accel_sets import named
    row = next(row for row in found['files'] if row['file'] == file)
    shown = next(row for row in rows(found) if row['file'] == file)
    if not shown['can']:
        raise ValueError(shown['why'])
    # It works like the model's own way of sampling, with other steps.
    own = next(data['pieces'][i] for spec in data['specs'].values() if spec['kind'].startswith('video')
               for i in spec['original'] if SLOT in data['pieces'][i]['slots'])
    params = copy.deepcopy(own['params'])
    params['steps']['default'] = min(params['steps']['max'], max(params['steps']['min'], shown['steps']))
    source = {name: found[name] for name in ('host', 'repo', 'revision')}
    source.update({name: row[name] for name in ('file', 'bytes', 'sha256')}, license={name: found['license'].get(name) for name in ('name', 'url', 'base')})
    made = dict(id=read.USER + row['sha256'][:12], version=1, slots=[SLOT], layer=own['layer'], bind='weights', picture='changes',
                saves=['steps'], show=dict(name=named(shown['name']), line=dict(words='scheme.added')), fits=copy.deepcopy(own['fits']), params=params,
                rules=[copy.deepcopy(rule) for rule in own['rules'] if 'weights' not in rule], source=source, target='video')
    problems = []
    if not read.check_piece(made, made['id'], problems) or problems:
        raise ValueError('; '.join(problems))
    return made


def readable(data, kept):
    """The added pieces a file on the disk names, without those that are not whole."""
    out = {}
    for row in kept if isinstance(kept, list) else []:
        made, problems = row.get('piece') if isinstance(row, dict) else None, []
        try:
            if read.check_piece(made, 'added', problems) and not problems and made['id'].startswith(read.USER) and made['slots'] == [SLOT]:
                out[made['id']] = made
        except (AttributeError, KeyError, TypeError):
            continue
    return out


def row_id(made):
    """The piece's own row in the download queue (lora_repo.add)."""
    return 'lora-' + made['source']['sha256'][:12]


class Links:
    """An installation's: looking at a link, and putting an added file into the download queue."""

    def __init__(self, folder, store, loras):
        self.folder, self.store, self.loras = folder, store, loras

    def look(self, address):
        from . import lora_repo
        return lora_repo.look(address, token=lora_repo.saved_token(), mirror=lora_repo.uses_mirror(self.folder))

    def start(self, kept):
        """The row of its download, made when the piece is to be used and not before."""
        from . import lora_repo
        source = kept['piece']['source']
        row = {name: source[name] for name in ('file', 'bytes', 'sha256')}
        found = dict({name: source[name] for name in ('host', 'repo', 'revision', 'license')}, public=kept['public'], official=kept['official'],
                     files=[dict(row, usable=True, target='video')])
        return lora_repo.add(self.store, found, source['file'], self.loras())
