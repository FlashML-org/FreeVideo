"""The people, places and things a prompt enhancement on the canvas is told of, as the creation page tells it: who each @Name is,
what the library says of them and which picture shows them (agent/cast_mention.expand_cast, as web/cast_mention.js expandCast).

The words come back with the same @Names (`back`, where the job ends): the card shows them so, and the shot that takes them writes
them out for the pictures and voices it has itself."""
import json
import re

from . import canvas_words

LONGEST = 12000     # what an enhance job takes as its text (agent/schema.enhance)
NOTE = 'rewrite'    # where the job keeps what `back` and the numbers of its pictures need
_MARK = '\n\x00'    # before the names put behind the words (told)


def told(text, people, *, everyone=False):
    """(the words with who is who in front, what `back` needs: the names behind its <Subject N>, those of its scenes and props). `people` is canvas_objects.mention_people's answer.
    `everyone`: those the words do not name are told of too. Descriptions too long to be read with the words are left out."""
    from .agent import cast_mention
    for known in (people, canvas_words.undescribed(people)):
        words = canvas_words.named(text, known['names'], known['instead'], known.get('also'))
        if everyone:
            handles = list(dict.fromkeys(row['cast']['handle'] for row in known['rows'] if (row.get('cast') or {}).get('handle')))
            named = {name for _, _, name in cast_mention.mention_ranges(words, handles, known.get('also'))}
            words += _MARK + ' '.join('@' + handle for handle in handles if handle not in named)
        full = cast_mention.expand_cast(words, known['rows'], continued=known['continued']).partition(_MARK)[0]
        if len(full) <= LONGEST:
            named = dict(subjects=cast_mention.subjects(words, known['rows']), places=cast_mention.places(words, known['rows']))
            return full, {key: names for key, names in named.items() if names}
    return text, {}


def back(text, note):
    """The words a job wrote with each <Subject N> as the @Name it was told of, and its scenes and props by theirs too, under
    whatever name the job wrote them (often a translation): without it nothing says what their pictures are."""
    from .queued_rewrite import restore_cast
    names, places = (note.get('subjects'), note.get('places')) if isinstance(note, dict) else (None, None)
    names = [name for name in names if isinstance(name, str)] if isinstance(names, list) else []
    places = [row for row in places if isinstance(row, (list, tuple)) and len(row) == 3] if isinstance(places, list) else []
    if not isinstance(text, str) or not names:
        return text
    return restore_cast(text, [*(dict(handle=name) for name in names), *(dict(handle=name, place=kind, picture=number) for name, kind, number in places if isinstance(name, str))])


def numbered(note, media):
    """The pictures of a job with the <Picture N> its words call them by, where some of the numbers are of media it is not shown."""
    numbers = note.get('numbers') if isinstance(note, dict) else None
    if not isinstance(numbers, list) or len(numbers) != len(media) or any(type(number) is not int for number in numbers):
        return media
    return [dict(row, kind='image', number=number) for row, number in zip(media, numbers)]


def picture_key(item):
    """What a library card's picture is known by on both sides: the enhance card's and the shot's."""
    return 'cast-picture:' + json.dumps({key: item[key] for key in ('file', 'library', 'frame') if key in item}, sort_keys=True)


def cast_read(card, into, table, cast_card):
    """What an enhance card's characters, scenes and props give it: {cards: {card: its library card}, names: {card: the name the
    words call it by}, others: {another name: the one in names}, items: the pictures read after the card's own, shown: {id(item): whose it is}}, or None without any. Every
    one gives its first picture before any gives a second."""
    from . import canvas_objects as objects
    links = [link for link in into.get(card['id'], ()) if link['use'] == 'reference' and link.get('enabled') is not False
             and (table.get(link['from']['card']) or {}).get('type') == 'cast']
    cards = {link['from']['card']: cast for link in links if (cast := objects.cast_lookup(cast_card, table[link['from']['card']]))}
    if not cards:
        return None
    once = {cast['id']: cast for cast in cards.values()}
    pictures = {identity: objects.cast_media(cast, voice=False) for identity, cast in once.items()}
    room = objects.ENHANCE_PICTURES - len(objects.enhance_pictures(card, into, table))
    more = room - sum(bool(found) for found in pictures.values())
    items, shown = [], {}
    for identity, cast in once.items():
        found = pictures[identity]
        extra = max(0, min(more, len(found) - 1))
        more -= extra
        kind = cast.get('kind') if cast.get('kind') in ('setting', 'prop') else None
        for item in found[:1 + extra]:
            items.append(item)
            shown[id(item)] = dict(id=identity, name=cast.get('name') or '', description=cast.get('description') or '', **({kind: True} if kind else {}), **({'also': cast['also']} if cast.get('also') else {}))
    near = into.get(card['id'], ())
    return dict(cards=cards, names=objects.strip_names(table, near, cast_card), others=objects.strip_others(table, near, cast_card), items=items[:max(0, room)], shown=shown)


def card_brief(words, pictures, read, target):
    """What an enhance card's job is given for its characters, scenes and props: {text, media, note}. `pictures`: how many of the card's
    own go before theirs, so the numbers in its words stay. A picture card takes no such card: for words that go to pictures they are
    described in words."""
    from . import canvas_objects as objects
    if target == 'image':
        text = canvas_words.named(words, list(read['names'].values()), plain(read), read['others'])
        about = '\n'.join('%s: %s' % (name_of(cast), line) for cast in {cast['id']: cast for cast in read['cards'].values()}.values()
                          if (line := ' '.join((cast.get('description') or '').split())))
        full = about + '\n\n' + text if about else text
        return dict(text=full if len(full) <= LONGEST else text, media=[], note={})
    own = [dict(file='own.png') for _ in range(pictures)]
    people = objects.mention_people(read['names'], read['cards'], own + read['items'], read['shown'], continued=False)
    text, note = told(words, people, everyone=True)
    return dict(text=text, media=read['items'], note=note)


def shot_brief(text, people, media):
    """What a shot's own prompt enhancement reads, as the creation page's: {text, media, note}. Only pictures there are already go
    along, each by the number it has in the shot."""
    from . import canvas_objects as objects
    from .agent import cast_mention
    text, note = told(text, people)
    seen = lambda item: isinstance(item, dict) and not str(item.get('from_job', '')).startswith('@')
    source = lambda item: {key: item[key] for key in ('file', 'from_job', 'library', 'frame', 'edit') if key in item}
    given, numbers = {}, []
    if media['references']:
        for index, number in cast_mention.picture_numbers([dict(file=objects.reference_file(item)) for item in media['references']]).items():
            if seen(media['references'][index]) and len(numbers) < objects.ENHANCE_PICTURES:
                given.setdefault('references', []).append(source(media['references'][index]))
                numbers.append(number)
    elif not media.get('middle') and all(seen(media[use]) for use in ('first', 'last') if media.get(use)):
        given = {use: source(media[use]) for use in ('first', 'last') if media.get(use)}
    return dict(text=text, media=given, note={**note, **(dict(numbers=numbers) if numbers else {})})


def name_of(cast):
    return ' '.join((cast.get('name') or '').split()) or 'Character'


def plain(read):
    """{the name the words call a card by: its name in the library}."""
    return {name: name_of(read['cards'][card]) for card, name in read['names'].items() if card in read['cards'] and name}


def read_before(card, into, table, cast_card, depth=0):
    """cast_read of an enhance card and of those its words come from: the names its words may have."""
    found = [read] if (read := cast_read(card, into, table, cast_card)) else []
    if depth < 8:
        for link in into.get(card['id'], ()):
            source = table.get(link['from']['card'])
            if link['use'] == 'prompt' and link.get('enabled') is not False and source is not None and source['type'] == 'enhance':
                found += read_before(source, into, table, cast_card, depth + 1)
    return found


def with_names(people, reads):
    """`people` (mention_people's answer for the card that takes the words) with the names of the enhance cards that wrote them: the one
    this card has for the same person, else the plain name. Nobody is called by a name that is somebody else's here."""
    if not reads:
        return people
    here = {row['cast']['id']: row['cast']['handle'] for row in people['rows'] if (row.get('cast') or {}).get('handle')}
    instead = dict(people['instead'])
    for read in reversed(reads):
        for card, name in read['names'].items():
            cast = read['cards'].get(card)
            if cast is not None and name:
                instead.pop(name, None)
                if cast['id'] not in here:
                    instead[name] = name_of(cast)
                elif here[cast['id']] != name:
                    instead[name] = '@' + here[cast['id']]
    others = {**{said: name for read in reversed(reads) for said, name in read['others'].items()}, **people.get('also', {})}
    return dict(people, names=list(dict.fromkeys([*people['names'], *(name for read in reads for name in read['names'].values() if name)])), instead=instead,
                **({'also': others} if others else {}))


def nobody(reads):
    """mention_people's answer for a card that has no people at all: a picture's."""
    return with_names(dict(names=[], instead={}, rows=[], continued=False), reads)
