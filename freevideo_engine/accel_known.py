"""How an acceleration LoRA is to be sampled: with how many steps, at which noise levels, and in which way. It is made for its
own, and with any others the picture is wrong and nothing says so. Files that are known are listed by what is in them, not by
their names, with the settings their makers publish (in their README, their ComfyUI node or their own program's settings). Of any other, what its own header says counts, then the usual ones; those
may not be its own, and `sure` says so. Standard library only: the launcher reads this too.

shifts: of the time, for the picture and the sound. renoise: 'both' where a step goes to the finished picture and puts new noise
on it, in both passes (step_grid.renoising); None: Euler steps. moves_times: it changes how the model reads the time as well,
so the sampling tables that come with the model are not its own. passes 1: its second pass breaks up the picture, so it makes the
whole of it in one. Its second pass otherwise takes the last three noise levels of the first (own_points), which it was made for,
or as many of the last as `refine_steps` says, where three of others spoil the picture. references False: its maker has another file for
requests with reference pictures, videos or sounds, or did not make it for them. It is used for them all the same where it is
chosen; the word is there to be said beside it (for_references).
All of them are used at full strength. One that has output heads for parts of the sampling time (interval_heads) says so in its
file, and needs no word here."""
import re

from .schemes import read

def known(rows):
    """The settings of the LoRAs that are offered ready to use (schemes/loras.json), by what is in their files."""
    return tuple(dict({name: row[name] for name in ('steps', 'renoise', 'moves_times', 'passes', 'refine_steps', 'references') if name in row}, shifts=tuple(row['shifts']),
                      files=(row['source']['sha256'], *row.get('also', ()))) for row in rows if 'source' in row)


KNOWN = known(read.loras())


def listed(sha256):
    """Whether this very file is one of those offered ready to use. The engine is known to read it: nobody guesses from its header."""
    return any(sha256 in row['files'] for row in KNOWN)

KINDS = {'t2va', 'i2va', 'ref2va_audio', 'ref2va_av'}      # the tables one way of sampling needs, by what a video is given


def tables():
    """{(steps, shifts)} there are sampling tables for: those that come with the model, and those a video fetches when it needs
    them. Without its table a video would first fetch 26 GB."""
    from .beside_install import catalog
    from .sampling_assets import shifts
    found = {}
    for model in catalog()['models'].values():
        for table in (model.get('tables') or {}).get('sets', []):
            if 'package' not in table:      # those of one package are for its own weights
                found.setdefault((table['steps'], tuple(round(n) for n in shifts(table))), set()).add(table['task'])
    return {(8, (6, 3))} | {way for way, kinds in found.items() if kinds >= KINDS}


USUAL = dict(steps=8, shifts=(6, 3), renoise=None)      # of the model's own acceleration LoRAs

# The names in a file's header that speak of making videos. Those of its training speak of steps and noise too.
SAYS = {'sampling', 'sampler', 'steps', 'num_inference_steps', 'inference_steps', 'video_shift', 'audio_shift', 'recommended_settings'}
STEPS = re.compile(r'\bsteps\s*[:=]?\s*(\d{1,3})\b|(?<![\d.])(\d{1,3})[- ]steps?\b', re.I)
SHIFTS = [re.compile(name + r'[ _-]shift\s*[:=]?\s*(\d+(?:\.\d+)?)', re.I) for name in ('video', 'audio')]
RENOISE = re.compile(r're-?nois|\blcm\b', re.I)
OTHER_NOISE = re.compile(r'ancestral|stochastic|\bsde\b|(?:\bno|\bnot|without)\s+re-?nois', re.I)     # said, and not one of the two ways there are


def told(metadata):
    """What a file's own header says of it: {steps, shifts, renoise} with those it names. renoise 'unclear': new noise is spoken
    of, and not as anything that can be done here."""
    text = '; '.join('%s: %s' % (name, value) for name, value in (metadata or {}).items() if isinstance(value, str) and str(name).lower() in SAYS)
    text = re.sub(r'["\'{}_\s]+', ' ', text)[:4000]           # it may be written as JSON
    said = {}
    if (found := STEPS.search(text)) and int(found[1] or found[2]):
        said['steps'] = int(found[1] or found[2])
    both = [shift.search(text) for shift in SHIFTS]
    if all(both):
        said['shifts'] = tuple(float(found[1]) for found in both)
    if OTHER_NOISE.search(text):
        said['renoise'] = 'unclear'
    elif RENOISE.search(text):
        said['renoise'] = 'both'
    return said


def settings(sha256, said=None, named=None, there=None):
    """{steps, shifts, renoise, passes, own_points, sure, refine_steps where it names one, references False where it is not for them} for a file: by what is in it, else by what its header says (told) and the steps in its name
    or its repository's. Unsupported says why no video can be made with it. `there`: tables(), where many are asked for."""
    row = next((row for row in KNOWN if sha256 in row['files']), None)
    if row is None:
        said = said or {}
        row = dict(USUAL, steps=named or USUAL['steps'])
        row.update(said)
        if row['renoise'] == 'unclear':
            raise Unsupported('unsupported')
    if (row['steps'], tuple(row['shifts'])) not in (there or tables()) or row.get('moves_times'):
        raise Unsupported('steps' if tuple(row['shifts']) == USUAL['shifts'] and row['steps'] != USUAL['steps'] else 'unsupported')
    return dict(steps=row['steps'], shifts=[*row['shifts']], renoise=row.get('renoise'), passes=row.get('passes', 2), own_points=row['steps'] == USUAL['steps'] and row.get('passes') != 1,
                sure='files' in row or 'shifts' in (said or {}), **{name: row[name] for name in ('refine_steps', 'references') if name in row})


def for_references(piece):
    """Whether a piece is made for requests with references as well: by its own word, and one a person added by what is in its file."""
    sha256 = (piece.get('source') or {}).get('sha256')
    return piece.get('references') is not False and not any(row.get('references') is False and sha256 in row['files'] for row in KNOWN)


class Unsupported(ValueError):
    """No video can be made with this file as it is meant to be; the text is the page's code for why."""


def of_file(path, sha256, named=None):
    """settings() of a file that is on this computer; None when no video can be made with it."""
    from .lora_check import read_header
    from .long_paths import io_path
    said = {}
    if not any(sha256 in row['files'] for row in KNOWN):
        try:
            said = told(read_header(io_path(path))[1])
        except (OSError, ValueError):       # not there, or not whole: whoever asks for the file itself says so
            pass
    try:
        return settings(sha256, said, named)
    except Unsupported:
        return None
