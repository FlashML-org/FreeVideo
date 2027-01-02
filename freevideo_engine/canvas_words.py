"""The words a prompt enhance card writes, as the card that takes them sends them.

An enhance card numbers its own pictures (<Picture 1> is the first picture linked into it) and a card that takes its
words numbers its own, so a label is moved to the number the same picture has there, and one whose picture that card
does not have becomes plain words. Characters are named as @Name. When the words are written in the same run, this is
done as they arrive (agent/jobs.py), from the data the run left in the job's metadata.canvas.words (`frame`).

Words shared by several cards are put after a prompt as they stand (`with_shared`), and never go into a rewrite: where the
prompt is written later they wait with the job and are put after what was written, or after the words it falls back on."""
import json
import re

METADATA_BYTES = 16 * 1024  # what a job's metadata may take (agent/schema.py), counted by size
FRAME_BYTES = 15 * 1024  # of them, for the people
_LABEL = re.compile(r'\s*\(\s*<Picture (\d+)>\s*\)|(,?\s+(?:(?:as )?(?:shown|seen|pictured) )?(?:from|as in|in) )?[ \t]*<Picture (\d+)>')
# A label that only points, behind the noun phrase a preposition has already ("are visible through the window panes <Picture 1>."). Two
# words behind the article may be a noun and the verb the label is the object of ("the girl on the left wears <Picture 1>."): they
# are a noun phrase where the sentence has its verb before. Whatever else stands there is a sentence the label belongs to.
_POINTS = re.compile(r'(?:^|[\s(])(?:about|above|across|against|along|around|at|behind|below|beneath|beside|between|by|from|in|inside|into|near|of|on|onto|outside|over|through|'
                     r'to|toward|towards|under|with|within) (?:the|a|an|his|her|its|their|this|that|these|those) ([a-z-]+)(?: ([a-z-]+))?$')
_SAID = re.compile(r'\b(?:is|are|was|were)\b')
_NO_NOUN = re.compile(r'(?:\w*(?:ing|ed)|that|which|who|as|like|and|or|but|than|hold|holds|wear|wears|carry|carries|show|shows|match|matches|resemble|resembles|follow|'
                      r'follows|use|uses|have|has|is|are|was|were|see|sees|put|puts|take|takes|keep|keeps|copy|copies|about|above|across|against|along|around|at|behind|below|'
                      r'beneath|beside|between|by|from|in|inside|into|near|of|off|on|onto|outside|over|through|to|toward|towards|under|with|within)\Z')


def _points(before, after):
    """Whether a label between these words only points there, so that the sentence is whole without it. Unsure is no."""
    found = _POINTS.search(before) if after in ('', '.', ',', ';', ':', ')', '\n') else None
    words = [word for word in found.groups() if word] if found else []
    return (bool(words) and not any(_NO_NOUN.match(word) for word in words)
            and (len(words) == 1 or bool(_SAID.search(re.split(r'[.!?;\n]', before[:found.start()])[-1]))))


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
        if found[1] or found[2]:
            return ''
        return '' if _points(text[:found.start()], text[found.end():found.end() + 1]) else found[0].replace(name, 'the reference picture')
    return _LABEL.sub(put, text)


# The parts of a prompt written in fields (a script's shot, one written by the enhancement): what is seen, then what is heard.
SEEN_PART = re.compile(r'(?m)^[ \t]*(?:integrated_multimodal_description|detailed_description)[ \t]*:')
HEARD_PART = re.compile(r'(?m)^[ \t]*(?:overall_soundscape|non_diegetic_music)[ \t]*:')


def with_shared(own, shared):
    """A prompt with the shared words after it, a line each (app/src/links/shared.ts, tests/data/canvas_shared_cases.json); where
    it is written in fields, after what is seen: at its very end they would say what the music is. The words themselves are not
    touched."""
    shared = [text for text in shared if text.strip()]
    seen = SEEN_PART.search(own) if shared else None
    heard = HEARD_PART.search(own, seen.end()) if seen else None
    if heard:
        return '\n'.join([own[:heard.start()].rstrip(), *shared]) + '\n\n' + own[heard.start():]
    return '\n'.join([*([own] if own.strip() else []), *shared])


def shared_with(spec):
    """The shared words a job with a prompt written later puts after it ('' for none): a video keeps them beside the words it
    falls back on, a picture keeps how many letters of those they are."""
    prompt = spec.get('prompt')
    if isinstance(prompt, dict):
        return prompt['then'] if isinstance(prompt.get('then'), str) else ''
    origin = (spec.get('metadata') or {}).get('canvas')
    kept = origin.get('words') if isinstance(origin, dict) else None
    length = kept.get('shared') if isinstance(kept, dict) else None
    return prompt[-length:] if isinstance(prompt, str) and type(length) is int and length > 0 else ''


def named(text, names, instead, also=None):
    """The text with the @Names that `instead` has another word for changed to it; `also`: cast_mention.other_handles."""
    from .agent import cast_mention
    for start, end, name in reversed(cast_mention.mention_ranges(text, names, also)):
        if name in instead:
            text = text[:start] + instead[name] + text[end:]
    return text


def said(text, names, instead, rows, continued, also=None):
    """The text with its @Name mentions written out for the reference rows sent (cast_mention.expand_cast); `also`: other_handles."""
    from .agent import cast_mention
    return cast_mention.expand_cast(named(text, names, instead, also), rows, continued=continued)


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


def frame(labels, people=None, shared=0, table=None):
    """What a job keeps to finish words that are not written yet, or None when they are sent as they come. `people` is
    said's arguments after the text, as a dict; `shared` the letters at the end of a picture's own prompt that are shared words;
    `table` what the table of a script has of its shot, which the words are only the description of (canvas_script.shot_frame)."""
    kept = dict(shared=shared) if shared else {}
    if labels:
        kept['labels'] = labels
    if people and people['names']:
        if size(people) > FRAME_BYTES:
            people = undescribed(people)
        if size(people) <= FRAME_BYTES:
            kept['people'] = people
    if table:
        kept['table'] = table
    return kept or None


def written_for(spec, text):
    """The prompt of a job whose words another job wrote (`text`), as it is shown and kept with the work."""
    origin, then = (spec.get('metadata') or {}).get('canvas'), shared_with(spec)
    kept = origin.get('words') if isinstance(origin, dict) else None
    if isinstance(kept, dict) and kept.get('table'):
        return finished(text, kept, then)
    return text + '\n' + then if then.strip() else text


def finished(text, kept, shared=''):
    """The words as the card sends them, from `frame`'s data (anything else leaves them as they are), with the `shared` ones
    after them: those number the card's own media already."""
    if not isinstance(kept, dict):
        return with_shared(text, [shared])
    if isinstance(kept.get('labels'), dict):
        text = placed(text, kept['labels'])
    if isinstance(kept.get('table'), dict):
        from .canvas_script import finished_shot
        try:
            return finished_shot(text, kept['table'], shared)
        except (KeyError, TypeError, AttributeError, ValueError):  # not this build's data: the words as written
            pass
    text = with_shared(text, [shared])
    people = kept.get('people')
    if isinstance(people, dict) and '@' in text:
        try:
            text = said(text, people['names'], people['instead'], people['rows'], people['continued'], people.get('also'))
        except (KeyError, TypeError, AttributeError, StopIteration):  # not this build's data: the words as written
            return text
    return text
