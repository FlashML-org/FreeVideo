"""A screenplay in, a finished short drama out: the reference director loop for agents.

    ./freevideo agent drama plan film.json             # preview prompts and take counts
    ./freevideo agent drama start film.json            # start a durable film
    ./freevideo agent drama get ID --since 1 --wait 25
    ./freevideo agent drama sheet ID SHOT              # review the takes of one shot
    ./freevideo agent drama choose ID SHOT --take 2
    ./freevideo agent drama reshoot ID SHOT --note "..."
    ./freevideo agent drama finish ID                  # join the chosen takes
    ./freevideo agent drama cancel ID

The screenplay is structured (characters, shots, lines), so a planner model only
has to decide what happens. This module writes the H3 prompts, links shots that
continue each other, asks the local VLM to score every shot against its own
description, retakes weak shots with new seeds (with the shots that continue
from them), keeps the best take of each and assembles the cut.
"""
import json
import math
import re
import sys
import time

from . import spec as specs
from .schema import MAX_BATCH
from ..chain_plan import CONTINUE_SECONDS, BLOCK_SECONDS, MAX_SECONDS
from ..reference_words import told as described  # told() below is a whole shot in words

EXAMPLE = {
    'title': '末班车', 'name': 'the-last-train', 'aspect': '9:16', 'quality': 'light',
    'style': 'Live-action, cinematic, rainy night in a modern Chinese city, teal and amber light',
    'characters': {'lin': {'name': 'the young woman', 'look': 'in her twenties with shoulder-length black hair, a '
                           'mustard-yellow raincoat over a white shirt, carrying a small brown leather suitcase',
                           'voice': 'soft, clear'}},
    'shots': [
        {'id': 'platform', 'seconds': 6, 'framing': 'vertical medium-wide shot of an empty elevated platform',
         'action': 'Lin runs in through shallow puddles and stops under a flickering lamp, catching her breath and '
                   'looking up at the departure board.', 'camera': 'The camera tracks her with small amplitude, then '
         'holds still.', 'lines': [{'who': 'lin', 'line': '还来得及吗？', 'how': 'says breathlessly'}],
         'sound': 'Heavy rain on the platform roof, splashing footsteps, the buzz of the lamp.'},
        {'id': 'arrival', 'seconds': 10, 'continue': True, 'framing': 'vertical medium close-up',
         'action': 'A train headlight sweeps across Lin\'s face; the wind of the arriving train lifts her wet hair and '
                   'her worry turns into a relieved smile.', 'camera': 'The camera pushes in slowly toward her face.',
         'lines': [{'who': 'lin', 'line': '来了。', 'how': 'says quietly'}],
         'sound': 'A rising rumble and screech of brakes, a rush of wind, a pneumatic hiss.'},
        {'id': 'window', 'seconds': 6, 'framing': 'vertical medium shot inside a night subway car',
         'action': 'Lin sits by the rain-streaked window with the suitcase on her knees, watching city lights '
                   'slide past.', 'camera': 'The camera pushes in slowly to her profile.',
         'lines': [{'who': 'lin', 'line': '再见了。', 'how': 'says softly'}],
         'sound': 'The hum of the subway, rain tapping on glass.'},
    ],
    'review': {'min_score': 7, 'retakes': 1, 'frames': 6},
    'transition': 'crossfade', 'transition_seconds': .4,
}


class Screenplay(ValueError):
    """All validation problems; the string remains the first legacy message."""
    def __init__(self, problems):
        self.problems = problems if isinstance(problems, list) else [{'path': '', 'message': problems}]
        super().__init__(self.problems[0]['message'])


CAPTIONED = 3  # the score of a take with unwanted captions
CARD = re.compile(r'c[0-9a-f]{12}')  # characters.<key>.card names a cast library card
# Words of ordinary English sentences: as the short name of a person, every one of them in a shot would be read as that
# person ("a tray" as "Chen Yu tray"), and the person would be in shots that never name it.
NO_SHORT_NAME = frozenset('a an the i he she it they we you his her its their and or of on in at to is as by'.split())
# How a shot carries its cast cards. Change these after the reference tests; nothing else needs to.
# Each person is two pictures: one sheet of every view (made by the cast library when the card has none), then
# the face close-up. A continuing shot carries the same pictures.
FACE_ORDER = ('face', 'front', 'three_quarter')  # the one picture standing for a person, then any other label, in card order
MAX_VOICES = 3      # voice clips per shot, the model limit
MAX_REFERENCES = 32


def as_is(ref):
    """Whether a reference is a recording heard in the shot as it is (or is written as one, right or wrong)."""
    return isinstance(ref, dict) and (ref.get('use') == 'original' or 'range' in ref)


def recording(shot):
    """(index, reference) of the recording this shot uses as it is, which sets its length; None without one."""
    refs = shot.get('references')
    return next(((j, ref) for j, ref in enumerate(refs if isinstance(refs, list) else []) if as_is(ref)), None)


def check(play, single_seconds=math.inf, *, new=False):
    """Validate every independent field, mutating only missing shot ids.

    single_seconds: the longest shot this machine generates at once, where a video cannot go on in further parts; it then
    bounds a shot that carries pictures. Elsewhere such a shot is made in parts, each with the pictures.
    new: written now, not one that is kept and may have been accepted under earlier rules."""
    problems = []

    def problem(path, message):
        problems.append(dict(path=path, message=message))

    def validate(function, *args, **kwargs):
        try:
            function(*args, **kwargs)
        except specs.SpecError as error:
            problems.extend(error.errors)
        except (TypeError, ValueError, OverflowError):
            problem(args[1] if len(args) > 1 else '', 'must contain valid JSON field values')

    if not isinstance(play, dict) or not isinstance(play.get('shots'), list) or not play['shots']:
        problem('/shots', 'A screenplay needs at least one shot')
    if not isinstance(play, dict):
        raise Screenplay(problems)
    characters = play.get('characters', {})
    if not isinstance(characters, dict):
        problem('/characters', 'must be an object')
        characters = {}
    for key, person in characters.items():
        path = '/characters/' + str(key).replace('~', '~0').replace('/', '~1')
        if not isinstance(key, str) or not key:
            problem(path, 'character names must be non-empty strings')
        elif '\x00' in key:
            problem(path, 'character names cannot contain NUL')
        elif new and key.lower() in NO_SHORT_NAME:
            problem(path, 'is an ordinary English word: use another short name for this person, here and in the shots, such as "lin"')
        if not isinstance(person, dict):
            problem(path, 'must be an object')
            continue
        for field in ('name', 'look', 'voice', 'language'):
            if field in person:
                validate(specs._text, person[field], path + '/' + field, empty=True)
        if 'card' in person and (not isinstance(person['card'], str) or not CARD.fullmatch(person['card'])):
            problem(path + '/card', 'must be a cast card ID like c0123456789ab')
    for field in ('title', 'style', 'music', 'language'):
        if field in play:
            validate(specs._text, play[field], '/' + field, empty=True)
    if 'name' in play and (not isinstance(play['name'], str) or not specs.SLUG.fullmatch(play['name'])):
        problem('/name', 'must be a short project name')
    if 'continuity' in play:
        if not isinstance(play['continuity'], dict):
            problem('/continuity', 'must be an object of text by character name, and optionally "set"')
        else:
            for key, text in play['continuity'].items():
                validate(specs._text, text, '/continuity/' + str(key).replace('~', '~0').replace('/', '~1'), empty=True)
    if 'outline' in play:
        # The story, posted in the chat before shooting: beats in order, each what happens and why.
        outline = play['outline']
        beats = outline.get('beats') if isinstance(outline, dict) else None
        if not isinstance(beats, list) or not beats or set(outline) - {'beats'}:
            problem('/outline', 'must be {"beats": [{"what", "why"}]} with at least one beat')
        else:
            for j, beat in enumerate(beats):
                path = '/outline/beats/%d' % j
                if not isinstance(beat, dict) or set(beat) - {'what', 'why'} or not isinstance(beat.get('what'), str):
                    problem(path, 'must be {"what": what happens, "why": what causes it}')
                    continue
                validate(specs._text, beat['what'], path + '/what', 500)
                if 'why' in beat:
                    validate(specs._text, beat['why'], path + '/why', 500, empty=True)
    scenes = play.get('blocking', {})
    if not isinstance(scenes, dict):
        problem('/blocking', 'must be an object of text by scene name')
        scenes = {}
    for key, text in scenes.items():
        path = '/blocking/' + str(key).replace('~', '~0').replace('/', '~1')
        if not isinstance(key, str) or not specs.SLUG.fullmatch(key):
            problem(path, 'scene names must be short names')
        validate(specs._text, text, path, empty=True)
    if 'captions' in play:
        validate(specs._bool, play['captions'], '/captions')
    if 'quality' in play and (not isinstance(play['quality'], str) or play['quality'] not in specs.QUALITY):
        problem('/quality', 'must be one of ' + ', '.join(specs.QUALITY))
    # Check aspect and megapixels independently before their combined canvas.
    if 'aspect' in play:
        aspect = play['aspect']
        match = re.fullmatch(r'(\d{1,3}):(\d{1,3})', aspect) if isinstance(aspect, str) else None
        if not match or not int(match[1]) or not int(match[2]):
            problem('/aspect', 'must be like "16:9", "9:16" or "1:1"')
    if 'megapixels' in play:
        validate(specs._number, play['megapixels'], '/megapixels', .1, 16)
    if not any(p['path'] in ('/aspect', '/megapixels') for p in problems):
        validate(specs.canvas_size, {key: play[key] for key in ('aspect', 'megapixels') if key in play})
    if 'seconds' in play:
        validate(specs._number, play['seconds'], '/seconds', SHORTEST, MAX_SECONDS)
    names = set()
    for i, shot in enumerate(play.get('shots', []) if isinstance(play.get('shots'), list) else []):
        path = '/shots/%d' % i
        if not isinstance(shot, dict):
            problem(path, '/shots/%d must be an object' % i)
            continue
        shot.setdefault('id', 'shot-%d' % (i + 1))
        if not isinstance(shot['id'], str) or not specs.SLUG.fullmatch(shot['id']) or shot['id'] in names:
            problem(path + '/id', '/shots/%d/id must be a unique short name' % i)
        if isinstance(shot['id'], str):
            names.add(shot['id'])
        if not any(isinstance(shot.get(key), str) and shot[key].strip() for key in ('action', 'idea', 'prompt')) and not shot.get('cuts'):
            problem(path, '/shots/%d needs action, idea, prompt or cuts' % i)
        if shot.get('continue') and i == 0:
            problem(path + '/continue', '/shots/0 cannot continue a previous shot')
        if 'continue' in shot:
            validate(specs._bool, shot['continue'], path + '/continue')
        if 'scene' in shot and (not isinstance(shot['scene'], str) or shot['scene'] not in scenes):
            problem(path + '/scene', 'must name a scene of blocking')
        for field in ('action', 'idea', 'prompt', 'camera', 'framing', 'sound', 'music', 'blocking'):
            if field in shot:
                validate(specs._text, shot[field], path + '/' + field, empty=True)
        if 'continuity' in shot:
            if not isinstance(shot['continuity'], dict):
                problem(path + '/continuity', 'must be an object of text by character name, and optionally "set"')
            else:
                for key, text in shot['continuity'].items():
                    validate(specs._text, text, path + '/continuity/' + str(key).replace('~', '~0').replace('/', '~1'), empty=True)
        for field, low, high in (('takes', 1, MAX_BATCH), ('seed', 0, specs.MAX_SEED)):
            if field in shot:
                validate(specs._int, shot[field], path + '/' + field, low, high)
        if 'seconds' in shot:
            validate(specs._number, shot['seconds'], path + '/seconds', SHORTEST, MAX_SECONDS)
        # A continuing shot starts from the previous one and may add reference pictures, never a first frame.
        if shot.get('first') is not None and shot.get('continue'):
            problem(path, 'first is exclusive with continue')
        elif shot.get('first') is not None and shot.get('references') and not frame_beside_references():
            problem(path, 'on a Mac a shot has a first frame or references, not both')
        # A shot longer than one 15 s block needs two-pass text generation, and one that continues another does where not every level will do.
        seconds = shot.get('seconds', play.get('seconds'))
        long = isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > 15
        from ..continuation import every_level
        if ((shot.get('continue') and not every_level() or long) and play.get('quality') in specs.QUALITY
                and not specs.QUALITY[play['quality']][0] and all(p['path'] != '/quality' for p in problems)):
            problem('/quality', '"light" or "medium" (two-pass) when a shot %sis longer than 15 s' % ('' if every_level() else 'continues another or '))
        over = (isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > single_seconds)
        if over and not shot.get('continue') and recording(shot):
            problem(path + '/seconds', 'at most %d on this machine when a recording is used as it is; choose a shorter '
                    'range of it, or give the rest to further shots' % single_seconds)
        elif over and (shot.get('first') is not None or shot.get('references') and not shot.get('continue')):
            problem(path + '/seconds', 'at most %d with a first frame or references on this machine' % single_seconds)
        elif over and not shot.get('continue') and _carded(play, shot):
            # Cast cards travel as references, which one generation (at most single_seconds) carries.
            problem(path + '/seconds', 'at most %d on this machine when a character in the shot has a cast card '
                    '(a following shot with continue=true carries the same people further)' % single_seconds)
        if shot.get('first') is not None:
            validate(specs.media_item, shot['first'], path + '/first', image=True)
        if 'references' in shot:
            refs = shot['references']
            if not isinstance(refs, list) or len(refs) > 32:
                problem(path + '/references', 'must be a list of at most 32 items')
            if isinstance(refs, list):
                if sum(map(as_is, refs)) > 1:
                    problem(path + '/references', 'must use at most one recording as it is')
                for j, ref in enumerate(refs):
                    here = path + '/references/%d' % j
                    if as_is(ref):
                        validate(specs.media_item, ref, here, early=True)
                        if shot.get('continue'):
                            problem(here, 'must be a picture when the shot continues; a recording used as it is needs a '
                                    'shot of its own (no continue)')
                        continue
                    validate(specs.media_item, ref, here, image=bool(shot.get('continue')))
                    if shot.get('continue') and not specs.still_picture(ref):
                        problem(here, 'must be a picture when the shot continues')
        if 'cast' in shot:
            if not isinstance(shot['cast'], list):
                problem(path + '/cast', 'must be a list of character names')
            else:
                for j, key in enumerate(shot['cast']):
                    if not isinstance(key, str) or key not in characters:
                        problem(path + '/cast/%d' % j, 'must name a character')
        if 'cuts' in shot:
            _check_cuts(shot, path, characters, seconds, problem, validate)
        lines = shot.get('lines', [])
        if not isinstance(lines, list):
            problem(path + '/lines', 'must be a list')
            continue
        for j, line in enumerate(lines):
            line_path = path + '/lines/%d' % j
            if not isinstance(line, dict):
                problem(line_path, 'must be an object')
                continue
            if not isinstance(line.get('who'), str) or line['who'] not in characters:
                problem(line_path + '/who', '/shots/%d/lines/%d/who must name a character' % (i, j))
            validate(specs._text, line.get('line'), line_path + '/line')
            for field in ('how', 'language'):
                if field in line:
                    validate(specs._text, line[field], line_path + '/' + field, empty=True)
    if problems:
        raise Screenplay(problems)
    return play


def _check_cuts(shot, path, characters, seconds, problem, validate):
    """Numbered cuts inside one generation: each starts at "at" seconds (the first at 0), strictly later than the one before."""
    cuts = shot['cuts']
    if not isinstance(cuts, list) or not cuts:
        problem(path + '/cuts', 'must be a list of at least one cut')
        return
    last = None
    for j, cut in enumerate(cuts):
        here = '%s/cuts/%d' % (path, j)
        if not isinstance(cut, dict):
            problem(here, 'must be an object')
            continue
        for key in cut:
            if key not in CUT_FIELDS:
                problem(here + '/' + key, 'is not a cut field (%s)' % ', '.join(CUT_FIELDS))
        at = cut.get('at', 0 if j == 0 else None)
        if isinstance(at, bool) or not isinstance(at, (int, float)) or at < 0 or (j == 0 and at != 0):
            problem(here + '/at', 'must be the second the cut starts (0 for the first cut)')
        elif last is not None and at <= last:
            problem(here + '/at', 'must be later than the cut before')
        elif isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and at >= seconds:
            problem(here + '/at', 'must be before the end of the shot (%s s)' % seconds)
        else:
            last = at
        for field in ('framing', 'action', 'camera'):
            if field in cut:
                validate(specs._text, cut[field], here + '/' + field, empty=True)
        if not any(isinstance(cut.get(k), str) and cut[k].strip() for k in ('action', 'framing')):
            problem(here, 'needs an action or framing')
        for k, line in enumerate(cut.get('lines', []) if isinstance(cut.get('lines', []), list) else [None]):
            if not isinstance(line, dict) or line.get('who') not in characters:
                problem('%s/lines/%d' % (here, k), 'must be a line from a named character')
            else:
                validate(specs._text, line.get('line'), '%s/lines/%d/line' % (here, k))


SHORTEST = 1.625         # seconds of the shortest shot
CUT_FIELDS = ('at', 'framing', 'action', 'camera', 'lines')


def _stamp(seconds):
    whole = int(seconds)
    return '%02d:%02d.%03d' % (whole // 60, whole % 60, round((seconds - whole) * 1000))


def _mentions(text, word):
    """Whole-word, case-insensitive match; a blank word never matches."""
    word = (word or '').strip()
    return bool(word) and re.search(r'(?<!\w)' + re.escape(word) + r'(?!\w)', text, re.I) is not None


def _parts(shot):
    """What holds the shot's action and lines: its cuts when it has them, else the shot itself."""
    cuts = shot.get('cuts')
    if isinstance(cuts, list) and cuts:
        return [cut for cut in cuts if isinstance(cut, dict)]
    return [shot]


def words(shot):
    """What happens in the shot, in one line: a card's title, a note in the edit."""
    texts = [part.get('action') or part.get('framing') if part is not shot else part.get('action') or part.get('idea')
             for part in _parts(shot)]
    return ' '.join(' '.join(text.split()) for text in texts if isinstance(text, str) and text.strip())


def cut_words(shot):
    """What a shot written as cuts shows, each cut numbered and timed as in `prompt`; None for any other shot."""
    parts = _parts(shot)
    if shot in parts:
        return None
    rows = []
    for number, cut in enumerate(parts, 1):
        at = cut.get('at')
        row = '[Shot %d]' % number + (' At %s,' % _stamp(at) if number > 1 and isinstance(at, (int, float)) else '')
        framing = (cut.get('framing') or '').strip().rstrip('.')
        rows.append(' '.join(x for x in (row, framing and framing + '.', (cut.get('action') or '').strip()) if x))
    return '\n'.join(rows) or None


def _seconds(stamp):
    """The seconds of a time written as in cut_words (00:03.000, 0:03 or 3), or None for anything else."""
    found = re.fullmatch(r'(?:(\d+):)?(\d+(?:\.\d+)?)', stamp)
    return round(int(found[1] or 0) * 60 + float(found[2]), 3) if found else None


def cuts_within(cuts, before, seconds):
    """The cuts of a shot `before` seconds long, for `seconds`: as they are while each still starts within it, else each
    moved to the same part of the new length."""
    if max((cut.get('at') or 0 for cut in cuts), default=0) < seconds:
        return cuts
    return [dict(cut, at=round(cut['at'] * seconds / before, 3)) if cut.get('at') else dict(cut) for cut in cuts]


def seconds_range(play, shot, single_seconds=math.inf):
    """(shortest, longest) whole seconds check() takes for this shot: one in a one-pass film is made in one generation,
    and so is one that carries pictures where a video cannot go on in further parts (single_seconds)."""
    longest = MAX_SECONDS
    if play.get('quality') in specs.QUALITY and not specs.QUALITY[play['quality']][0]:
        longest = 15
    if shot.get('first') is not None or not shot.get('continue') and (shot.get('references') or _carded(play, shot)):
        longest = min(longest, single_seconds)
    return math.ceil(SHORTEST), math.floor(longest)


def cuts_reworded(shot, text):
    """The cuts of the shot with what happens in each, and when it starts, put as `text` says it (cut_words, edited), their
    camera and lines kept; None when `text` no longer has those cuts one by one."""
    parts = _parts(shot)
    rows = re.split(r'(?m)^[ \t]*\[Shot (\d+)\](?:[ \t]*At ([\d:.]+),)?[ \t]*', text.strip())
    if shot in parts or rows[0].strip() or [int(n) for n in rows[1::3]] != list(range(1, len(parts) + 1)):
        return None
    changed = []
    for number, (cut, when, said) in enumerate(zip(parts, rows[2::3], (row.strip() for row in rows[3::3]))):
        framing = (cut.get('framing') or '').strip().rstrip('.')
        cut = dict(cut)
        at = _seconds(when) if number and when else None
        if at is not None and when != _stamp(cut.get('at') or 0):
            cut['at'] = at
        if framing and re.match(re.escape(framing) + r'\s*(?:[.。]|$)', said):     # else it was reworded too: "Wide shots of ..."
            said = said[len(framing):].lstrip('.。 ')
        else:
            cut.pop('framing', None)
        if not said and not cut.get('framing'):
            return None
        cut['action'] = said
        changed.append(cut)
    return changed


def told(play, shot):
    """All of the shot in plain words, for a card that is made on its own: what happens, the camera, and who says what."""
    if shot.get('prompt'):
        return shot['prompt'].strip()
    characters, people, parts = play.get('characters') or {}, cast(play, shot), _parts(shot)
    rows = []
    for number, part in enumerate(parts, 1):
        row = []
        if part is not shot:
            at = part.get('at')
            row.append('[Shot %d]' % number + (' At %s,' % _stamp(at) if number > 1 and isinstance(at, (int, float)) else ''))
        framing = (part.get('framing') or '').strip().rstrip('.')
        happens = part.get('action') or (part.get('idea') if part is shot else None) or ''
        row += [framing and framing + '.', named(dict(characters=characters), people, happens).strip(), (part.get('camera') or '').strip()]
        for line in part.get('lines') or ():
            who, how = _cap((characters.get(line['who']) or {}).get('name') or line['who']), (line.get('how') or '').strip()
            chinese = guess(line['line']) == 'Chinese'
            row.append('%s说：“%s”' % (who, line['line']) if chinese else '%s %s: “%s”' % (who, how or 'says', line['line']))
        rows.append(' '.join(x for x in row if x))
    return '\n'.join(row for row in rows if row) or None


def cast(play, shot):
    """Characters in this shot, speakers first, in order of appearance."""
    parts = _parts(shot)
    order = [line['who'] for part in parts for line in part.get('lines', [])]
    # A cut may say who is in it in its framing alone.
    texts = [part.get('action', '') for part in parts] + [part.get('framing') or '' for part in parts if part is not shot]
    order += [key for key, person in play.get('characters', {}).items() if key in (shot.get('cast') or [])
              or any(_mentions(text, person.get('name', key)) or _mentions(text, key) for text in texts)]
    return list(dict.fromkeys(order))


# The cards of the people in a shot that opens with a first frame of its own go along as in any other shot. Off until films
# show that the frame and the people both stay as they are: without them the shot knows the people by their descriptions.
FIRST_WITH_CARDS = False


def frame_beside_references():
    """Whether this engine takes a first frame together with references (media_request.keyframes_as_guides)."""
    return sys.platform != 'darwin'


def _carded(play, shot):
    """Whether check() can already see a cast card on someone in this shot; malformed fields are reported elsewhere."""
    try:
        return any(isinstance(play['characters'][key].get('card'), str) for key in cast(play, shot))
    except (AttributeError, KeyError, TypeError):
        return False


def needs_machine_limit(play):
    """Whether check() would refuse this film at the 15 s default but might accept it at this machine's own limit."""
    for shot in play['shots']:
        seconds = shot.get('seconds', play.get('seconds'))
        if (isinstance(seconds, (int, float)) and not isinstance(seconds, bool) and seconds > BLOCK_SECONDS
                and (shot.get('first') is not None
                     or not shot.get('continue') and (shot.get('references') or _carded(play, shot)))):
            return True
    return False


SHOWN_TEXT = re.compile(r'["“「][^"”」]+["”」]')


def _cap(name):
    """A name as written, with its first letter upper-case: 'Old Ren' stays 'Old Ren'."""
    return name[:1].upper() + name[1:]


def _look(key, person):
    return '%s is %s.' % (_cap(person.get('name') or key), person['look'].rstrip('.'))


def _voice(person):
    return ' with a %s voice' % person['voice'] if person.get('voice') else ''


def _shown_words(play, chosen):
    """[(what prompt() wrote of someone whose pictures or recording go along, what is left to say of it)]. A prompt is written
    when the film is planned and the cards are read when a take is sent, so the words are taken out here; those of somebody
    whose card is gone, does not fit or stays out of a first frame stay in."""
    from ..prompt_english import in_english
    pairs = []
    for characters in (play.get('characters') or {}, in_english(play, {})[0]['characters']):
        for key, _, images, heard in chosen:
            person = characters[key]
            if images and person.get('look'):
                left = described(person['look'], heard=heard)
                if left != person['look'].strip():
                    pairs.append((' ' + _look(key, person), ' ' + _look(key, dict(person, look=left)) if left else ''))
            if heard and person.get('voice') and not described(person['voice'] + ' voice', heard=True):
                name = _cap(person.get('name') or key)
                pairs.append((name + _voice(person) + ' (S', name + ' (S'))
    return list(dict.fromkeys(pairs))


PAPER = re.compile(r'\b(note|letter|paper|card|sign|screen|book|poster|message|menu|map)\b', re.I)


def prompt(play, shot):
    """The H3 prompt of one shot, from its structured fields."""
    if shot.get('prompt'):
        return shot['prompt']
    characters = play.get('characters', {})
    people = cast(play, shot)
    lead = ', '.join(x for x in (play.get('style'), shot.get('framing')) if x)
    # A speaker's number is its place in the order of vocal events of this video (the official rule): the first
    # voice heard is (S1), the next new one (S2); the number is reused at every later line of the same shot.
    heard = [line['who'] for part in _parts(shot) for line in part.get('lines', [])]
    numbers = {key: number for number, key in enumerate(dict.fromkeys(heard), 1)}
    spoken = set()

    def say(line):
        who = line['who']
        person = characters[who]
        first = who not in spoken
        spoken.add(who)
        voice = _voice(person) if first else ''
        language = line.get('language') or person.get('language') or play.get('language') or guess(line['line'])
        return '%s%s (S%d) %s: <d>[%s] %s</d>' % (_cap(person.get('name') or who), voice,
                                                  numbers[who], line.get('how') or 'says', language, line['line'])

    def looks():
        return [_look(key, characters[key]) for key in people if characters[key].get('look')]

    def continuity():
        """The film's table of clothes, props and places, the rows of the people in this shot (and 'set'), in every shot.
        A row written in the shot itself replaces the film's row of that person (or 'set') for this shot only."""
        table = {**(play.get('continuity') if isinstance(play.get('continuity'), dict) else {}),
                 **(shot.get('continuity') if isinstance(shot.get('continuity'), dict) else {})}
        if not table:
            return []
        rows = ['%s: %s.' % (_cap(characters[key].get('name') or key), table[key].strip().rstrip('.'))
                for key in people if isinstance(table.get(key), str) and table[key].strip()]
        if isinstance(table.get('set'), str) and table['set'].strip():
            rows.append(table['set'].strip().rstrip('.') + '.')
        return ['Continuity - ' + ' '.join(rows)] if rows else []

    def blocking():
        """Who stands where in this shot's scene; a shot's own blocking replaces its scene's for this shot only."""
        scenes = play.get('blocking') if isinstance(play.get('blocking'), dict) else {}
        text = shot.get('blocking') if isinstance(shot.get('blocking'), str) and shot['blocking'].strip() else scenes.get(shot.get('scene'))
        return ['Blocking - ' + text.strip().rstrip('.') + '.'] if isinstance(text, str) and text.strip() else []

    cuts = shot.get('cuts')
    if cuts:
        # Numbered cuts inside one generation: [Shot 1] has no time, the others say when they start.
        seconds = shot.get('seconds')
        parts = []
        for number, cut in enumerate(cuts, 1):
            row = [('[Shot 1] ' if number == 1 else '[Shot %d] At %s, ' % (number, _stamp(cut['at']))).rstrip()]
            if number == 1:
                row += [lead + '.' if lead else '']
                if shot.get('continue'):
                    row.append('Continuing from the opening frame, the scene keeps its exact layout, lighting and characters.')
                row += looks() + continuity() + blocking()
            if cut.get('framing'):
                row.append(named(play, people, cut['framing']).strip().rstrip('.') + '.')
            if cut.get('action'):
                row.append(named(play, people, cut['action']))
            if cut.get('camera'):
                row.append(cut['camera'])
            row += [say(line) for line in cut.get('lines', [])]
            if number == len(cuts) and isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
                row.append('The shot ends at %s.' % _stamp(seconds))
            parts.append(' '.join(x for x in row if x))
        body = '\n'.join(parts)
    else:
        parts = ['[Shot 1] ' + (lead + '.' if lead else '')]
        if shot.get('continue'):
            parts.append('Continuing from the opening frame, the scene keeps its exact layout, lighting and characters.')
        parts += looks() + continuity() + blocking()
        parts.append(named(play, people, shot.get('action', '')))
        if shot.get('camera'):
            parts.append(shot['camera'])
        parts += [say(line) for line in shot.get('lines', [])]
        body = ' '.join(p for p in parts if p)
    if not play.get('captions'):
        # No sentence here forbids subtitles: of the same films, those told "No subtitles, no on-screen text." had more.
        scene = ' '.join(shot.get(k) or '' for k in ('framing', 'action', 'camera')) + ' ' + (play.get('style') or '')
        scene += ' ' + ' '.join(c.get(k) or '' for c in (cuts or []) for k in ('framing', 'action', 'camera'))
        if PAPER.search(scene) and not SHOWN_TEXT.search(scene):
            # A model writes the spoken line on any note it is asked to show close; a blank or unreadable face avoids it.
            body += ' Any note, paper or sign in frame has a blank face with only faint folds, seen from the side or out of focus.'
    sound = shot.get('sound') or 'Natural ambience of the scene.'
    # Only a shot's own music is written; a score for the whole film is imported and laid on the sound track.
    music = shot.get('music') or 'N/A'
    return ('integrated_multimodal_description: ' + body +
            '\n\noverall_soundscape: ' + sound + '\n\nnon_diegetic_music: ' + music)


def one_line(description):
    """A card's description for the definitions: they are one line, which ends where the first line does, and what is
    typed in several would cut them short for whoever reads them (web/cast_mention.js oneLine)."""
    return re.sub(r'[ \t]*[\r\n][ \t\r\n]*', ' ', description.strip().rstrip('.'))


def subject_definitions(subjects):
    """The prompt prefix tying cast cards to their reference tags; the one place its wording lives.

    subjects: [{'name', 'description', 'pictures': (first, last), a list of such pairs, or None, 'audio': number or None}].
    The page writes the same prompt from the same wording (web/cast_mention.js); tests/fixtures/subject_definitions.json
    holds the cases both sides must reproduce exactly."""
    parts = []
    for number, subject in enumerate(subjects, 1):
        text = '<Subject %d> is %s' % (number, subject['name'])
        description = one_line(subject.get('description') or '')
        text += (': %s.' % description) if description else '.'
        tags = []
        if subject.get('pictures'):
            # One (first, last) pair, or several when the person's pictures are not side by side.
            ranges = [subject['pictures']] if isinstance(subject['pictures'][0], int) else subject['pictures']
            pictures = ', '.join('<Picture %d>' % a if a == b else '<Picture %d> to <Picture %d>' % (a, b)
                                 for a, b in ranges)
            single = len(ranges) == 1 and ranges[0][0] == ranges[0][1]
            tags.append('%s show%s its appearance' % (pictures, 's' if single else ''))
        if subject.get('audio'):
            tags.append('<Audio %d> is its voice' % subject['audio'])
        if tags:
            text += ' ' + '; '.join(tags) + '.'
        parts.append(text)
    return 'subject_definitions: ' + ' '.join(parts)


def _views(card):
    """The card's pictures other than a sheet, best stand-in first: the face, the front, the three-quarter view, the rest."""
    rank = {label: i for i, label in enumerate(FACE_ORDER)}
    rows = [(i, row) for i, row in enumerate(card.get('images') or []) if row['label'] != 'sheet']
    rows.sort(key=lambda r: (rank.get(r[1]['label'], len(rank)), r[0]))
    return [row['media'] for _, row in rows]


def sheet_of(card):
    """The card's sheet of every view: one it carries itself, else the one the cast library made from its pictures."""
    own = next((row['media'] for row in card.get('images') or [] if row['label'] == 'sheet'), None)
    return own or card.get('_sheet')


def person_pictures(card):
    """The pictures one person carries into a shot, in order: the sheet, then the face close-up (the front view
    when there is no face). Two of them on every device. A card that has no sheet (one picture, or none could be
    made) carries its face alone (else the front view)."""
    views = _views(card)
    sheet = sheet_of(card)
    if sheet is None:
        return views[:1]
    return [sheet] + [view for view in views[:1] if view.get('file') != sheet.get('file')]


def is_sound(reference):
    """Whether a shot's own reference is a sound, or a video taken for its voice."""
    from .cast_mention import AUDIO
    if isinstance(reference, dict) and reference.get('voice_only') is True:
        return True
    return AUDIO.search(str(reference.get('file') or '') if isinstance(reference, dict) else str(reference)) is not None


def cast_references(play, shot, cards, *, continues=False):
    """Which cast cards a shot carries, as references and a prompt prefix.

    cards maps a card ID to the current card, or None once it is gone. The same
    function serves plan previews and the moment a take is submitted.
    pictures_each is the most pictures one person carries in this shot.
    cast_reference: None (no character in the shot has a card), 'own' (the shot
    names its own first frame and no references, which carries only the written descriptions, or an empty list of references), 'missing' (a card was deleted),
    'partial' (not everyone fit) or 'cards'. 'omitted' lists people left out
    entirely; 'voice_omitted' lists people whose pictures are carried but whose
    voice did not fit, or who speak in a continuing shot that does not send it.
    Of a shot with lines only the people who speak them send their clip.
    'voice_shared' lists the people with a voice clip who speak in this shot, in any of its
    cuts, when they are two or more: the model follows a clip reliably only when one of them
    speaks in the whole generated video. A shot that continues the previous one carries the same
    pictures as any shot, and the voice clip of the one person with a recording who
    speaks in it; with several, or none, its voices carry on from the previous shot.
    A shot that uses a recording as it is sends no voice clip: the voice heard is the recording's."""
    characters = play.get('characters', {})
    keys = [k for k in cast(play, shot) if isinstance(characters[k].get('card'), str)]
    result = dict(cast_reference=None, people=[], omitted=[], voice_omitted=[], voice_shared=[], missing=[], references=[],
                  prefix=None, subjects=[], cards={}, pictures_each=None, clip_seconds=[], own_pictures=0, shown_words=[])
    if not keys:
        return result
    own = shot.get('references') if isinstance(shot.get('references'), list) else None
    if own is not None and not own:
        # An empty list is the shot's own choice of no pictures: no cards are added.
        result['cast_reference'] = 'own'
        return result
    if shot.get('first') is not None and own is None and not (FIRST_WITH_CARDS and frame_beside_references()):
        # The first frame alone; the people still get their written descriptions.
        subjects = []
        for key in keys:
            card = cards.get(characters[key]['card'])
            if card is None:
                result['missing'].append(key)
                continue
            subjects.append(dict(name=characters[key].get('name') or key, description=card.get('description'),
                                 pictures=None, audio=None))
        subjects = [s for s in subjects if (s['description'] or '').strip()]
        if subjects:
            result['prefix'] = subject_definitions(subjects)
            result['subjects'] = subjects
        result['cast_reference'] = 'missing' if result['missing'] else 'own'
        return result
    offset = len(own or [])  # the shot's own references come first; the cards follow them
    shown, heard = sum(map(specs.still_picture, own or [])), sum(map(is_sound, own or []))  # counted apart, as the model numbers them
    from ..continued_voice import quotes_speech
    quoted = any(quotes_speech(part['action']) for part in _parts(shot) if isinstance(part.get('action'), str))
    as_recorded = recording(shot) is not None  # its voice is the one heard: no card adds another
    spoken = {}
    for line in (line for part in _parts(shot) for line in part.get('lines', [])):
        spoken[line['who']] = spoken.get(line['who'], 0) + 1
    recorded = [key for key in keys if spoken.get(key) and (cards.get(characters[key]['card']) or {}).get('voice') is not None]
    result['voice_shared'] = recorded if len(recorded) > 1 and not as_recorded else []
    from ..continuation import references_supported
    # A shot that goes on from a video hears several speakers as a new one does, where the machine takes more than one sound.
    several = len(recorded) > 1 and references_supported()
    # People with more lines come first when not everyone fits; ties keep the order of appearance.
    chosen, pictures, voices = [], 0, 0  # tags count per kind: the recording is no <Picture N>
    for key in sorted(keys, key=lambda k: -spoken.get(k, 0)):
        identity = characters[key]['card']
        card = cards.get(identity)
        if card is None:
            result['missing'].append(key)
            continue
        images = person_pictures(card)
        if (continues and not several or as_recorded) and not images:
            result['omitted'].append(key)  # nothing to show, and no voice of its own goes with it at this point
            continue
        # In a shot with lines, the recording of someone who only listens stays out: two recordings in one video mix up its voices.
        # When the action itself quotes speech, who speaks is not known.
        clip = not as_recorded and card.get('voice') is not None and (key in spoken or not spoken or quoted and not continues)
        voice = (not continues or several) and clip and voices < MAX_VOICES
        if offset + pictures + len(images) + voices + voice > MAX_REFERENCES:
            result['omitted'].append(key)
            continue
        # Only a speaker's voice is missed: someone who just appears is not heard.
        if clip and not voice and (not continues or key in spoken):
            result['voice_omitted'].append(key)  # shown, without the voice
        pictures, voices = pictures + len(images), voices + voice
        chosen.append((key, card, images, voice))
    defined = {key for key, _, images, _ in chosen if images} | {
        key for key in result['omitted'] if ((cards.get(characters[key]['card']) or {}).get('description') or '').strip()}
    if (continues and len(recorded) == 1 and offset + pictures < MAX_REFERENCES
            # Not beside a sound of the shot's own, nor when the lines may not be all, or someone the prompt does not define speaks.
            and not (heard or quoted or shot.get('prompt') or set(spoken) - defined)):
        # One recording at most (continued_voice.one_voice), added last: it never costs anyone their pictures.
        chosen = [(key, card, images, key == recorded[0]) for key, card, images, _ in chosen]
        result['voice_omitted'] = [key for key in result['voice_omitted'] if key != recorded[0]]
    chosen.sort(key=lambda row: keys.index(row[0]))
    result['shown_words'] = _shown_words(play, chosen) if not shot.get('prompt') else []        # a prompt of the shot's own is nobody's to cut
    subjects, clips, picture = [], [], shown
    for key, card, images, voice in chosen:
        result['cards'][card['id']] = card['revision']
        result['references'].extend(dict(item) for item in images)
        if voice:
            clips.append(dict(card['voice']['clip']))
            result['clip_seconds'].append(card['voice'].get('end', 15.) - card['voice'].get('start', 0.))
        person = characters[key]
        subject = dict(name=person.get('name') or key,
                       description=described(card.get('description'), kind=card.get('kind', 'character'), shown=bool(images), heard=voice),
                       pictures=(picture + 1, picture + len(images)) if images else None,
                       audio=heard + len(clips) if voice else None)
        picture += len(images)
        if images or voice:
            subjects.append(subject)
        result['people'].append(dict(character=key, card=card['id'], revision=card['revision'],
                                     pictures=len(images), voice=voice))
    # Someone left out of the pictures still gets a written definition, numbered after the pictured people,
    # so every carded person in the shot is a Subject and keeps one number in the story and in the voice lines.
    for key in result['omitted']:
        card = cards.get(characters[key]['card'])
        if card is not None and (card.get('description') or '').strip():
            subjects.append(dict(name=characters[key].get('name') or key, description=card.get('description'),
                                 pictures=None, audio=None))
    result['references'].extend(clips)
    result['own_pictures'] = offset
    result['pictures_each'] = max((len(images) for _, _, images, _ in chosen), default=0) or None
    if subjects:
        result['prefix'] = subject_definitions(subjects)
        result['subjects'] = subjects
    result['cast_reference'] = ('missing' if result['missing'] else
                                'partial' if result['omitted'] or result['voice_omitted'] else 'cards')
    return result


def ref2va(text, resolved):
    """A prompt written for pictures: tags in the story, then summary, retention_analysis and detailed_description.

    Reference generation takes six sections in a fixed order (subject_definitions comes from the cards, see with_cast);
    the first-frame form keeps integrated_multimodal_description. Names become <Subject N> everywhere in the story."""
    head = 'integrated_multimodal_description: '
    subjects = resolved.get('subjects') or []
    if not resolved.get('references') or not subjects or not text.startswith(head) or '\n\noverall_soundscape:' not in text:
        return text
    body, rest = text[len(head):].split('\n\noverall_soundscape:', 1)
    tags = {}
    for number, subject in enumerate(subjects, 1):
        name = (subject.get('name') or '').strip()
        if name:
            tags[name] = number
    for name, number in sorted(tags.items(), key=lambda kv: -len(kv[0])):
        body = re.sub(r'(?<![\w<])%s(?!\w)' % re.escape(name), '<Subject %d>' % number, body, flags=re.I)
    marks = [(m.start(), int(m.group(1))) for m in re.finditer(r'\[Shot (\d+)\]', body)]
    total = len(marks)

    def appears(number):
        tag = '<Subject %d>' % number
        shots = [n for i, (at, n) in enumerate(marks)
                 if tag in body[at:marks[i + 1][0] if i + 1 < total else len(body)]]
        if total and len(shots) == total:
            return 'all shots'
        return ', '.join('[Shot %d]' % n for n in shots) if shots else 'the story'

    voiced = any(s.get('audio') for s in subjects)
    first = re.sub(r'\[Shot \d+\](?: At [\d:.]+,)?\s*', '', body.split('\n')[0]).strip()
    if len(first) > 240:
        cut = first[:240]
        first = (cut[:cut.rfind('. ') + 1] if '. ' in cut else cut.rstrip()).strip()
    summary = ('[reference generation%s] ' % (' + audio reference' if voiced else '')) + first
    lines = []
    for number, subject in enumerate(subjects, 1):
        if not subject.get('pictures'):
            lines.append('<Subject %d> (appears in %s): described - identity, hair, clothing and accessories follow '
                         'the written description.' % (number, appears(number)))
            continue
        if subject.get('kept'):      # a place or an object of a script's shot (cast_mention.script_cast)
            lines.append('<Subject %d> (appears in %s): fully_preserved - %s kept exactly as in the reference picture.'
                         % (number, appears(number), subject['kept']))
            continue
        lines.append('<Subject %d> (appears in %s): fully_preserved - identity, hair, clothing and accessories are kept '
                     'exactly as in the reference pictures.' % (number, appears(number)))
    for number, subject in enumerate(subjects, 1):
        if subject.get('audio'):
            lines.append("<Audio %d>: reference - the target references the voice timbre of <Audio %d> for <Subject %d>'s lines."
                         % (subject['audio'], subject['audio'], number))
    return ('summary: ' + summary + '\n\nretention_analysis:\n' + '\n'.join(lines) +
            '\n\ndetailed_description:\n' + body + '\n\noverall_soundscape:' + rest)


def with_cast(text, resolved):
    """The submitted prompt: the subject definitions, then the shot's own prompt. Plan previews and submissions both
    call this."""
    if not resolved.get('prefix'):
        return text
    for written, left in resolved.get('shown_words') or ():
        text = text.replace(written, left)
    return resolved['prefix'] + '\n\n' + ref2va(text, resolved)


def named(play, people, text):
    """Screenplays use short names; prompts and the reviewer see the full description's name."""
    full = {key: play.get('characters', {})[key].get('name') for key in people}
    full = {key: name for key, name in full.items() if name and key.lower() != name.lower()}
    if not full:
        return text
    # A name that is already written out stays as it is, so it comes first at every place in the text.
    kept = {form for name in full.values() for form in (name, _cap(name))}
    short = {form: name for key, name in reversed(full.items()) for form in (key, key.capitalize())}
    forms = sorted(kept, key=len, reverse=True) + sorted(short.keys() - kept, key=len, reverse=True)

    def write(hit):
        form = hit.group()
        if form in kept:
            return form
        return _cap(short[form]) if hit.start() == 0 and form[:1].isupper() else short[form]
    return re.sub(r'(?<!\w)(?:%s)(?!\w)' % '|'.join(map(re.escape, forms)), write, text)


def guess(text):
    if any('぀' <= c <= 'ヿ' for c in text):
        return 'Japanese'
    if any('가' <= c <= '힯' for c in text):
        return 'Korean'
    if any('一' <= c <= '鿿' for c in text):
        return 'Chinese'
    return 'English'


def intent(play, shot):
    """What the shot should show, in plain words, for the reviewer."""
    parts, people = _parts(shot), cast(play, shot)
    lines = ' '.join('%s says "%s".' % (play['characters'][l['who']].get('name', l['who']), l['line'])
                     for part in parts for l in part.get('lines', []))
    looks = ' '.join('%s: %s.' % (play['characters'][k].get('name', k), play['characters'][k].get('look', ''))
                     for k in people)
    if isinstance(shot.get('cuts'), list) and shot['cuts']:
        shown = [x for cut in parts for x in (named(play, people, cut.get('framing') or ''),
                                              named(play, people, cut.get('action') or ''), cut.get('camera'))]
    else:
        shown = [named(play, people, shot.get('action') or shot.get('idea') or ''), shot.get('camera')]
    return ' '.join(x.strip().rstrip('.') + '.' for x in (shot.get('framing'), *shown, lines, looks) if x and x.strip())


def shot_seconds(play, shot):
    """A shot says its length; else the film does; else 6 s, and CONTINUE_SECONDS for a shot that continues the
    one before (a full continuing part, which keeps the video to the full number of parts)."""
    return shot.get('seconds', play.get('seconds', CONTINUE_SECONDS if shot.get('continue') else 6))


def shot_job(play, shot, index, ref):
    job = dict(ref=ref, label='%s · %s' % (play.get('title') or 'drama', shot['id']), project=play.get('name'),
               aspect=play.get('aspect', '9:16'), quality=play.get('quality', 'light'),
               seconds=shot_seconds(play, shot), metadata={'drama_shot': shot['id']})
    if play.get('megapixels'):
        job['megapixels'] = play['megapixels']
    if shot.get('seed') is not None:
        job['seed'] = shot['seed']
    if shot.get('idea') and not shot.get('action') and not shot.get('prompt'):
        job['prompt'] = {'from_job': '@%s-idea' % ref}
    else:
        job['prompt'] = prompt(play, shot)
    if shot.get('continue'):
        job['media'] = {'first': {'from_job': '@s%d' % (index - 1), 'frame': 'last'}}
    elif shot.get('first'):
        job['media'] = {'first': shot['first']}
    return job


def review_job(play, refs, ref='review'):
    """One VLM job (one model load) scoring every listed shot against its intent."""
    frames = play.get('review', {}).get('frames', 6)
    questions = []
    for shot, shot_ref in refs:
        questions.append({'text': 'These frames are from one shot of a short drama. The shot should show: %s '
                          'Score 0-10 how well the frames match this and how good the shot looks (faces, hands, '
                          'motion, consistent character appearance). Also say whether any subtitle, caption or '
                          'other text is drawn over the picture (signs and screens in the scene do not count). '
                          'Answer only JSON {"score": integer, "captions": boolean, "issues": [string]}.'
                          % intent(play, shot),
                          'video': {'from_job': shot_ref, 'frames': frames}})
    return dict(ref=ref, kind='vlm', format='json', max_tokens=300, label='%s · review' % (play.get('title') or 'drama'),
                project=play.get('name'), questions=questions)


def batch(play):
    """The whole first pass as one batch: ideas, shots, one review."""
    check(play)
    rows = []
    for i, shot in enumerate(play['shots']):
        if shot.get('idea') and not shot.get('action') and not shot.get('prompt'):
            rows.append(dict(ref='s%d-idea' % i, kind='enhance', text=shot['idea'],
                             seconds=shot_seconds(play, shot), project=play.get('name'),
                             label='%s · %s idea' % (play.get('title') or 'drama', shot['id'])))
        rows.append(shot_job(play, shot, i, 's%d' % i))
    rows.append(review_job(play, [(shot, '@s%d' % i) for i, shot in enumerate(play['shots'])]))
    return rows


def run(client, play, *, log=print):
    """Generate, review, retake weak shots, assemble; returns a report."""
    started = time.monotonic()
    rows = batch(play)
    made = client.batch(rows)
    ids = {row['ref']: job['id'] for row, job in zip(rows, made)}
    shots = play['shots']
    takes = {i: [ids['s%d' % i]] for i in range(len(shots))}
    # Which take of the previous shot each take of a continuing shot starts from.
    parents = {ids['s%d' % i]: ids['s%d' % (i - 1)] for i in range(1, len(shots)) if shots[i].get('continue')}
    scores = {}
    log('submitted %d jobs' % len(made))

    def score(review_id, refs):
        view = client.wait(review_id)
        answers = (view.get('result') or {}).get('answers') or []
        if len(answers) != len(refs):
            # A failed review is not a bad review: leave these takes unscored instead of retaking them.
            log('review %s: %s, %d of %d answers; takes stay unscored' % (review_id, view.get('status'),
                                                                         len(answers), len(refs)))
        for (i, job), answer in zip(refs, answers):
            value = (answer.get('json') or {}).get('score')
            scores[job] = value if isinstance(value, (int, float)) else None
            # H3 sometimes draws spoken lines as captions; a new seed usually avoids it.
            if not play.get('captions') and (answer.get('json') or {}).get('captions') is True and scores[job]:
                scores[job] = min(scores[job], CAPTIONED)
                answer['json'].setdefault('issues', []).insert(0, 'captions drawn on the picture')
            log('shot %s take %s: score %s %s' % (shots[i]['id'], job, scores[job],
                                                  '; '.join((answer.get('json') or {}).get('issues') or [])[:200]))
    for i in range(len(shots)):
        view = client.wait(ids['s%d' % i])
        log('shot %s: %s' % (shots[i]['id'], view['status']))
    score(ids['review'], [(i, ids['s%d' % i]) for i in range(len(shots))])
    review = play.get('review', {})
    for _ in range(review.get('retakes', 1)):
        chosen = best(shots, takes, scores, parents)
        weak = [i for i in range(len(shots)) if scores.get(chosen[i]) is not None
                and scores[chosen[i]] < review.get('min_score', 7)]
        if not weak:
            break
        # A retaken shot changes its last frame: the shots that continue from it are retaken too.
        redo = set()
        for i in weak:
            redo.add(i)
            j = i + 1
            while j < len(shots) and shots[j].get('continue'):
                redo.add(j)
                j += 1
        rows = []
        for i in sorted(redo):
            job = shot_job(play, dict(shots[i], seed=None), i, 'r%d' % i)
            if shots[i].get('continue'):
                job['media']['first']['from_job'] = ('@r%d' % (i - 1)) if i - 1 in redo else chosen[i - 1]
            if isinstance(job['prompt'], dict):
                job['prompt'] = {'from_job': ids['s%d-idea' % i]}
            rows.append(job)
        rows.append(review_job(play, [(shots[i], '@r%d' % i) for i in sorted(redo)]))
        made = client.batch(rows)
        new = {row['ref']: job['id'] for row, job in zip(rows, made)}
        log('retaking %s' % ', '.join(shots[i]['id'] for i in sorted(redo)))
        for i in sorted(redo):
            client.wait(new['r%d' % i])
            takes[i].append(new['r%d' % i])
            if shots[i].get('continue'):
                parents[new['r%d' % i]] = new['r%d' % (i - 1)] if i - 1 in redo else chosen[i - 1]
        score(new['review'], [(i, new['r%d' % i]) for i in sorted(redo)])
    chosen = best(shots, takes, scores, parents)
    final = client.submit(dict(kind='assemble', clips=chosen, transition=play.get('transition', 'crossfade'),
                               transition_seconds=play.get('transition_seconds', .4), name=play.get('name') or 'drama',
                               label=play.get('title') or 'drama', project=play.get('name')))
    final = client.wait(final['id'])
    report = dict(title=play.get('title'), status=final['status'], video=(final.get('result') or {}).get('video'),
                  seconds=(final.get('result') or {}).get('seconds'), elapsed_seconds=time.monotonic() - started,
                  shots=[dict(id=shot['id'], takes=[dict(job=j, score=scores.get(j)) for j in takes[i]], chosen=chosen[i])
                         for i, shot in enumerate(shots)], assemble=final['id'],
                  unreviewed=[shot['id'] for i, shot in enumerate(shots) if scores.get(chosen[i]) is None])
    return report


def best(shots, takes, scores, parents):
    """The takes to assemble. Shots joined by "continue" are chosen together: of the chains of takes in which
    each take starts from the previous one, the one whose weakest take scores highest (then the highest total,
    then the earliest)."""
    chosen, i = [], 0
    while i < len(shots):
        end = i
        while end + 1 < len(shots) and shots[end + 1].get('continue'):
            end += 1
        def chains(k, parent):
            options = takes[k] if k == i else [j for j in takes[k] if parents.get(j) == parent]
            for take in options:
                if k == end:
                    yield [take]
                else:
                    for rest in chains(k + 1, take):
                        yield [take] + rest
        found = list(chains(i, None))
        if not found:   # a broken chain cannot happen through run(); keep each shot's best take
            found = [[max(takes[k], key=lambda j: scores.get(j) or 0) for k in range(i, end + 1)]]
        order = {take: n for k in range(i, end + 1) for n, take in enumerate(takes[k])}
        value = lambda chain: (min(scores.get(j) or 0 for j in chain), sum(scores.get(j) or 0 for j in chain),
                               -sum(order[j] for j in chain))
        chosen += max(found, key=value)
        i = end + 1
    return chosen


def main(client, path, *, dry_run=False):
    play = EXAMPLE if path == 'example' else json.loads(open(path, encoding='utf-8').read())
    if dry_run:
        return dict(prompts={shot['id']: prompt(play, shot) for shot in check(play, new=True)['shots']
                             if not (shot.get('idea') and not shot.get('action'))}, batch={'jobs': batch(play)})
    import sys
    return run(client, play, log=lambda text: print(text, file=sys.stderr, flush=True))
