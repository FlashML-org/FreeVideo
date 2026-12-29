"""The words a person wrote on a card, kept beside the ones an assistant put there: settings.prompt_by = {'ai', 'own'}.

`ai` is what the assistant wrote last, `own` what the person wrote last with their own hand; a card whose words were an
assistant's from the start has no `own`. The page shows both, and going back is a change of the prompt alone. Kept with
the card, so a copy, an export and a reload have them too. A prompt in the model's sections that a person changed keeps
`ai` alone: by it the page goes on reading the description, without the sections around it (app/src/core/promptSides)."""
import contextlib
import contextvars
import re

FIELD = 'prompt_by'
KINDS = ('shot', 'image', 'text')
# Whose words are written now, when the one who writes them is not their author: a suggestion the person accepts.
AUTHOR = contextvars.ContextVar('freevideo_canvas_author', default=None)


# How a prompt in the sections the model is told begins (app/src/core/enginePrompt).
SECTIONS = re.compile(r'\s*(?:[^\n]{1,400}?, )??(?:body_swap:\s*)?(?:subject_definitions|summary|retention_analysis|detailed_description|'
                      r'integrated_multimodal_description|overall_soundscape|non_diegetic_music)[^\S\n]*:')


@contextlib.contextmanager
def words_of(by):
    before = AUTHOR.set(by if is_assistant(by) else None)
    try:
        yield
    finally:
        AUTHOR.reset(before)


def is_assistant(by):
    return isinstance(by, str) and by.lower().startswith(('agent:', 'assistant'))


def words(card):
    """What a card says itself: the text of a text card, the prompt of any other."""
    said = card.get('text') if card.get('type') == 'text' else (card.get('settings') or {}).get('prompt')
    return said if isinstance(said, str) else ''


def kept(card):
    """{'ai', 'own'} as stored, or {}; `own` may be missing."""
    row = (card.get('settings') or {}).get(FIELD)
    good = isinstance(row, dict) and isinstance(row.get('ai'), str) and isinstance(row.get('own', ''), str)
    return {key: row[key] for key in ('ai', 'own') if key in row} if good else {}


def after(before, card, assistant, others=()):
    """What a card keeps once `before` (None: it is new) became `card`; `others`: the cards it may be a copy of."""
    now, row = words(card), kept(card)
    if not assistant:
        if now in row.values():
            return row
        # Typed by hand: these words are the person's. In sections, what the assistant wrote says how they are read.
        return {'ai': row['ai']} if 'ai' in row and SECTIONS.match(now) and SECTIONS.match(row['ai']) else {}
    if before is None:
        copied = next((other for other in others if words(other) == now), None)
        if now in row.values() or not now.strip():
            return row
        return kept(copied) if copied is not None else {'ai': now}       # a copy says whose words its card holds
    was, row = words(before), kept(before)
    if now == was:
        return row
    own = row.get('own') if was == row.get('ai') else was
    if now == own:
        return {}                                            # the assistant put the person's words back
    return {'ai': now, **({'own': own} if own and own.strip() else {})}


def without(card):
    """The card as an assistant reads it: its own words alone, not what they were before."""
    settings = card.get('settings')
    return dict(card, settings={name: value for name, value in settings.items() if name != FIELD}) if isinstance(settings, dict) and FIELD in settings else card


def keep(change, by):
    """Every card whose words this change concerns keeps them so (canvas_store._commit)."""
    assistant = is_assistant(AUTHOR.get() or by)
    for (area, identity), before in list(change.before.items()):
        card = change.document['cards'].get(identity) if area == 'cards' else None
        if card is None or card['type'] not in KINDS:
            continue
        settings = card.get('settings') or {}
        others = (other for name, other in change.document['cards'].items() if name != identity and change.before.get(('cards', name), other) is not None)
        row = after(before, card, assistant, others)
        if row != settings.get(FIELD, {}):
            settings = {name: value for name, value in settings.items() if name != FIELD}
            change.put('cards', identity, dict(card, settings=dict(settings, **({FIELD: row} if row else {}))))
