""""@name" of a character, scene or prop in a prompt, written as the model reads it, for the runs no page prepares
(a canvas run, from the page or from an assistant).

The rule is the page's (web/cast_mention.js expandCast); tests/fixtures/cast_mentions.json holds the cases both sides
must reproduce exactly. A change to one is a change to both."""
import re

from . import drama
from ..reference_words import told

IMAGE = re.compile(r'\.(png|jpe?g|webp|bmp|tiff?)$', re.I)
AUDIO = re.compile(r'\.(wav|mp3|flac|ogg|m4a|aac|opus)$', re.I)


def mention_ranges(text, names):
    """[(start, end, name)] of every "@name": the longest name first, and a name that ends in a Latin letter or a digit
    only where the word ends there ("@Ann" is not found in "@Anna")."""
    names = sorted(dict.fromkeys(name for name in names if name), key=len, reverse=True)
    if not names or '@' not in text:
        return []
    whole = [re.escape(name) + ('(?![A-Za-z0-9_])' if re.search('[A-Za-z0-9_]$', name) else '') for name in names]
    return [(found.start(), found.end(), found[1]) for found in re.finditer('@(%s)' % '|'.join(whole), text)]


def picture_numbers(rows):
    """{row index: its <Picture N>}: every picture, in the order sent."""
    shown = [i for i, row in enumerate(rows) if IMAGE.search(row.get('file') or '')]
    return {index: number for number, index in enumerate(shown, 1)}


def _people(rows):
    """The cards the list has a picture of, by id, each with its rows and (a character) its first sound."""
    people = {}
    for index, row in enumerate(rows):
        cast = row.get('cast') or {}
        if not cast.get('id') or not IMAGE.search(row.get('file') or ''):
            continue
        name = cast.get('name') or ''
        people.setdefault(cast['id'], dict(name=name, handle=cast.get('handle') or name, rows=[], voice=None,
                                           description=cast.get('description') or '',
                                           setting=cast.get('setting') is True, prop=cast.get('prop') is True))
        people[cast['id']]['rows'].append(index)
    for index, row in enumerate(rows):
        person = people.get((row.get('cast') or {}).get('id'))
        if person and AUDIO.search(row.get('file') or '') and not (person['setting'] or person['prop']) and person['voice'] is None:
            person['voice'] = index
    return list(people.values())


def _described(kind, thing, number, shows):
    description = drama.one_line(told(str(thing['description']), kind=kind))
    return '%s: %s%s. <Picture %d> shows the %s.' % (kind, thing['name'], ': ' + description if description else '', number, shows)


def expand_cast(text, rows, *, continued=False):
    """The prompt with its mentions written out. `rows` are the reference rows in the order they are sent:
    {file, voice_only?, cast?: {id, name, handle?, description?, setting?, prop?}}. `continued`: the video continues
    another, which takes no voice."""
    rows = [row for row in rows if row.get('enabled') is not False and row.get('role', 'reference') == 'reference']
    people = _people(rows)
    ranges = mention_ranges(text, [person['handle'] for person in people])
    if not ranges:
        return text
    numbers = picture_numbers(rows)
    order, places, things, result, at = [], [], [], '', 0
    for start, end, name in ranges:
        result += text[at:start]
        at = end
        person = next(person for person in people if person['handle'] == name)
        shown = any(index in numbers for index in person['rows'])
        if person['setting'] or person['prop']:
            found = places if person['setting'] else things
            if shown and person not in found:
                found.append(person)
            result += person['name']
            continue
        if not shown:
            result += person['name']
            continue
        if person not in order:
            order.append(person)
        result += '<Subject %d>' % (order.index(person) + 1)
    result += text[at:]
    first = lambda thing: next(numbers[index] for index in thing['rows'] if index in numbers)
    described = [_described('setting', place, first(place), 'place') for place in places]
    described += [_described('prop', thing, first(thing), 'object') for thing in things]
    if not order and not described:
        return result
    sounds = [] if continued else [i for i, row in enumerate(rows) if AUDIO.search(row.get('file') or '')
                                   or (row.get('voice_only') is True and not IMAGE.search(row.get('file') or ''))]
    subjects = []
    for person in order:
        pictures = []
        for number in sorted(numbers[index] for index in person['rows'] if index in numbers):
            if pictures and number == pictures[-1][1] + 1:
                pictures[-1][1] = number
            else:
                pictures.append([number, number])
        heard = person['voice'] in sounds
        subjects.append(dict(name=person['name'], description=told(person['description'], heard=heard), pictures=pictures,
                             audio=sounds.index(person['voice']) + 1 if heard else None))
    definitions = ([drama.subject_definitions(subjects)] if subjects else []) + described
    return ' '.join(definitions) + '\n\n' + result
