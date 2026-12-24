"""The words a prompt enhance card writes, as the card that takes them sends them.

An enhance card numbers its own pictures (<Picture 1> is the first picture linked into it) and a card that takes its
words numbers its own, so a label is moved to the number the same picture has there, and one whose picture that card
does not have becomes plain words. Characters are named as @Name. When the words are written in the same run, this is
done as they arrive (agent/jobs.py), from the data the run left in the job's metadata.canvas.words (`frame`)."""
import json
import re

METADATA_BYTES = 16 * 1024  # what a job's metadata may take (agent/schema.py), counted by size
FRAME_BYTES = 15 * 1024  # of them, for the people
_LABEL = re.compile(r'\s*\(\s*<Picture (\d+)>\s*\)|(,?\s+(?:(?:as )?(?:shown|seen|pictured) )?(?:from|in) )?<Picture (\d+)>')


def placed(text, labels):
    """The text with each <Picture N> that `labels` names put where it says ('' for a picture the card does not have).
    A label it does not name stays."""
    if not labels:
        return text

    def put(found):
        name = '<Picture %s>' % (found[1] or found[3])
        if name not in labels:
            return found[0]
        if labels[name]:
            return found[0].replace(name, labels[name])
        return '' if found[1] or found[2] else 'the reference picture'
    return _LABEL.sub(put, text)


def said(text, names, instead, rows, continued):
    """The text with its @Name mentions written out for the reference rows sent (cast_mention.expand_cast)."""
    from .agent import cast_mention
    for start, end, name in reversed(cast_mention.mention_ranges(text, names)):
        if name in instead:
            text = text[:start] + instead[name] + text[end:]
    return cast_mention.expand_cast(text, rows, continued=continued)


def size(value):
    """The bytes `value` takes in a job's metadata (schema x-json-bytes): a Chinese character is six there, not three."""
    return len(json.dumps(value))


def undescribed(people):
    """The same people without their descriptions, which can be long: the pictures say it."""
    return dict(people, rows=[dict(row, cast={k: v for k, v in row['cast'].items() if k != 'description'}) if row.get('cast') else row
                              for row in people['rows']])


def fit(metadata):
    """Makes a canvas job's metadata small enough to be taken, in place: a job refused for it stops the whole run. What
    goes first is what the video does without: the words it is named by (it is then named from the whole prompt), the
    descriptions, what the version was made from; the people last, or a prompt that is not written yet keeps its @Name."""
    origin = metadata.get('canvas') or {}
    words = origin.get('words') or {}
    for step in ('prompt_text', 'descriptions', 'made_from', 'people'):
        if size(metadata) <= METADATA_BYTES:
            return
        if step == 'prompt_text':
            metadata.pop(step, None)
        elif step == 'made_from':
            origin.pop(step, None)
        elif words.get('people'):
            # A frame of its own: a run made several times shares the one it was given.
            words = {k: v for k, v in words.items() if k != 'people'} if step == 'people' else dict(words, people=undescribed(words['people']))
            origin['words'] = words


def frame(labels, people=None):
    """What a job keeps to finish words that are not written yet, or None when they are sent as they come. `people` is
    said's arguments after the text, as a dict."""
    kept = {}
    if labels:
        kept['labels'] = labels
    if people and people['names']:
        if size(people) > FRAME_BYTES:
            people = undescribed(people)
        if size(people) <= FRAME_BYTES:
            kept['people'] = people
    return kept or None


def finished(text, kept):
    """The words as the card sends them, from `frame`'s data (anything else leaves them as they are)."""
    if not isinstance(kept, dict):
        return text
    if isinstance(kept.get('labels'), dict):
        text = placed(text, kept['labels'])
    people = kept.get('people')
    if isinstance(people, dict) and '@' in text:
        try:
            text = said(text, people['names'], people['instead'], people['rows'], people['continued'])
        except (KeyError, TypeError, AttributeError, StopIteration):  # not this build's data: the words as written
            return text
    return text
