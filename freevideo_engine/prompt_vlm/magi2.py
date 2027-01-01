"""The rewrite of a user's scene into the caption format the MAGI-2 video model reads.

The local language model answers one JSON object under instruction(value); parse() checks it and
render() turns it into the Markdown text the video model is given, and display() into the plain
text the person sees.
"""
import json
import re
from collections import Counter

from .rules import (CJK_SPEECH, CJK_STRONG, EN_SPEECH, LABEL, QUOTED, SIGN_SAYS, WRITING, InvalidOutput,
                    spoken_quotes)

STAMP = re.compile(r'([0-9]{2}):([0-5][0-9]\.[0-9])-([0-9]{2}):([0-5][0-9]\.[0-9])')
ID = re.compile(r'<\s*(subject|object)[\s_]*([0-9]+)\s*>', re.IGNORECASE)
QUOTE_PAIRS = ('""', '“”', '「」', '『』', '«»', '‘’', "''")
LETTER = r'[^\W\d_]'


def _single(opening, closing):
    """A single-quoted span: an apostrophe inside a word neither opens nor closes it."""
    another = '(?<!%s)%s(?=%s)' % (LETTER, opening, LETTER)  # A later opening quote: not this span's content.
    return '(?<!%s)%s((?:(?!%s).)*?)%s(?!%s)' % (LETTER, opening, another, closing, LETTER)


# A quoted span, with the comma or colon and spaces that lead to it.
SPAN = re.compile(r'(?:[ \t]*[,:，：])?[ \t]*(?:“([^“”]*)”|"([^"]*)"|「([^「」]*)」|『([^『』]*)』|%s|%s)'
                  % (_single('‘', '’'), _single("'", "'")))
ENDS = '.!?。！？…'
# An English speech verb right before a cut quote, which '\0' marks: without its words it reads 'speaks'.
SAID_BEFORE = re.compile(r'\b(?:says|said|asks|asked|shouts|shouted|whispers|whispered|replies|replied|yells)\0', re.IGNORECASE)

RULES = '''You rewrite the user's scene into a video caption. Return one JSON object and nothing else.

Rules:
- Describe what is seen and heard, in English.
- Keep every quoted line of speech and every visible writing exactly as written, in its own language.
- Add no speech, captions or music the user did not ask for.
- Keep the user's order of events and ending.
- Add no action or event the user did not ask for, not even a second helping of one. When the user's actions are over
  before the time is, hold the last one: the people stay in it and only small motion goes on.
- Keep every detail the user wrote; never change or drop one, or contradict it.
- The video model was trained on long captions, so write out what a short request leaves open, in a way that fits it:
  every person, animal and main thing (a kite, a car) has its own entry, with age, hair, clothing and colours, or shape
  and material, and where it is; the place, its surfaces and background; where the light comes from; the shot size and
  camera; in every time segment what each subject does and how the body or thing moves; and what is heard.
  description is two or three full sentences, not the request repeated.
- Every action the user wrote is in segment_description and in its subject's action, and what moves keeps moving.
- Write camera_movement only when the user says how the camera moves; otherwise leave it out. Never call the camera static.
- What you add is the ordinary thing nobody would be surprised by: no bare feet, injuries, exact ages, brands or
  other striking details the user did not write.
- The video lasts {seconds} seconds, aspect ratio {ratio}.
- One action phase per time segment, about one segment per 2 to 4 seconds. Together the segments cover 0 to {seconds} seconds with no gap or overlap.
- For physical action (a fight, dance, run or sport): wide shots with every person whole, head to feet; no close-up,
  low angle or slow motion; at least two time segments, the move and then the landing; light bright enough to see every
  limb, also at night.
- About 12 words of speech fit in 5 seconds.
- Each line of speech is said as many times as the user wrote it, otherwise once.
- In context, description, segment_description and action fields say that someone speaks, never what is said; the words go only in dialogue_lines. Never translate a quote.

Shape (replace each ... with your content and fill every field; [] only for what the scene has none of):
{{"global_layer": {{
 "context": "...", "description": "...",
 "aesthetics": {{"style": "...", "color_scheme": "...", "mood_atmosphere": "..."}},
 "audio_baseline": {{"ambience": "...", "dialogue": {{"language": "...", "speaker_tags": ["..."]}}}},
 "alive_subjects_static": [{{"subject_id": "<subject 1>", "description": "...", "position": "...",
  "visual_attributes": {{"age_group": "...", "facial_features": "...", "clothing": "..."}}}}],
 "objects_static": [{{"object_id": "<object 1>", "description": "...", "position": "..."}}],
 "environment_baseline": {{"background_setting": "..."}},
 "lighting_baseline": {{"conditions": "...", "direction": "..."}},
 "camera_cinematography": {{"overall_camera_style": "..."}},
 "video_metadata": {{"duration": {seconds}, "aspect_ratio": {quoted_ratio}}}
}},
"dynamic_layer": {{"timeline_segments": [{{
 "segment_basic_info": {{"timestamp_range": "00:00.0-{first_end}", "segment_description": "...",
  "camera_delta": {{"composition": "...", "camera_movement": {{"type": "...", "direction": "..."}}}}}},
 "alive_subjects": [{{"subject_id": "<subject 1>",
  "action": {{"primary_action": "...", "motion_detail": "...", "facial_expression": "..."}}}}],
 "audio": {{"dialogue_lines": [{{"speaker": "<subject 1>", "text": "...", "delivery": "..."}}],
  "special_audio_events": [{{"sound_description": "...", "visual_sync": "..."}}]}}
}}]}}}}
timestamp_range is "MM:SS.s-MM:SS.s".'''


def _ratio(value):
    return value.get('ratio') or '16:9'


def _stamp(seconds):
    minutes, tenths = divmod(round(seconds * 10), 600)
    return '%02d:%04.1f' % (minutes, tenths / 10)


def seen(media):
    """The pictures the rewrite model looks at. Not a reference: it wrote the reference's people, place and pose into
    the scene, over the user's own words; the video model gets the picture itself."""
    return [row for row in media if row['role'] != 'reference']


def instruction(value):
    """The system rules for the language model."""
    seconds = value['seconds']
    rules = RULES.format(seconds='%g' % seconds, ratio=_ratio(value), quoted_ratio=json.dumps(_ratio(value)),
                         first_end=_stamp(min(seconds, 3)))
    roles = {row['role'] for row in value.get('media') or ()}
    if 'first' in roles:
        rules += '\nThe attached picture is the first frame: describe it as it is and do not contradict it.'
    if 'reference' in roles:
        rules += ("\nThe labels such as <Picture 1> or <Video 1> are the user's references; keep each one exactly as written "
                  'and use it where the user does. You cannot see or hear them: never say what is in them or how anything in '
                  "them looks or sounds. The people, the place, what happens and in which order come from the user's words.")
    return rules


class _Rejected(InvalidOutput):
    """InvalidOutput with its own reason: the base class only knows the H3 checks."""
    def __init__(self, reason):
        ValueError.__init__(self, reason)
        self.details = dict(condition=reason, category='format', retried=False)


def _found_object(answer):
    """The first JSON object in the answer that has a layer, else the first object at all."""
    decoder, first, at = json.JSONDecoder(), None, answer.find('{')
    while at >= 0:
        try:
            found, end = decoder.raw_decode(answer, at)
        except (ValueError, RecursionError):
            at = answer.find('{', at + 1)
            continue
        if 'global_layer' in found or 'dynamic_layer' in found:
            return found
        first = found if first is None else first
        at = answer.find('{', end)
    if first is None:
        raise _Rejected('no JSON object')
    return first


def _dialogue(segment):
    audio = segment.get('audio')
    lines = audio.get('dialogue_lines') if isinstance(audio, dict) else None
    return lines if isinstance(lines, list) else []


def _set_dialogue(segment, lines):
    if not isinstance(segment.get('audio'), dict):
        segment['audio'] = {}
    segment['audio']['dialogue_lines'] = lines


# A movement that says there is none. Any other one stays: whether the user asked for it cannot be told from a word
# list in every language, and the rules already say to write it only then.
STILL = ('', 'none', 'static', 'still', 'fixed', 'steady', '0', 'no movement', 'n/a')


def _camera_moving(data):
    """A camera written as static or none films a still picture: the movement is left out instead."""
    for segment in data['dynamic_layer']['timeline_segments']:
        info = segment.get('segment_basic_info')       # where the shape puts it
        delta = info.get('camera_delta') if isinstance(info, dict) else None
        if not isinstance(delta, dict):
            continue
        movement = delta.get('camera_movement')
        if not isinstance(movement, dict) or str(movement.get('type') or '').strip().lower() in STILL:
            delta.pop('camera_movement', None)


# The model likes a child barefoot; said or not, it is what the video then shows.
BARE = re.compile(r'bare[- ]?f(oo|ee)t|barefooted|shoeless|光脚|赤脚|赤足|打赤脚', re.IGNORECASE)
BARE_PHRASE = re.compile(r'(,\s*|\s+(and|with)\s+|\s+)?\b(barefoot(ed)?|shoeless|(with\s+|in\s+)?bare feet)\b', re.IGNORECASE)


def _shod(node):
    """Bare feet nobody wrote are left out, wherever they were said."""
    for key, child in (node.items() if isinstance(node, dict) else enumerate(node)):
        if isinstance(child, str):
            node[key] = BARE_PHRASE.sub('', child).strip(' ,')
        elif isinstance(child, (dict, list)):
            _shod(child)


def _letters(text):
    return ''.join(each for each in text.casefold() if each.isalnum())


def _only_typed(segments, scene):
    """Spoken lines the user did not write are removed: the model likes to make people talk. Where the user quoted
    speech, only quoted words count: the narration around them is not something anybody says."""
    quoted = [words for _, words in spoken_quotes(scene)]
    written = _letters(' | '.join(quoted)) if quoted else _letters(scene)
    for segment in segments:
        lines = _dialogue(segment)
        kept = [line for line in lines if isinstance(line, dict) and isinstance(line.get('text'), str)
                and _letters(line['text']) and _letters(line['text']) in written]
        if len(kept) != len(lines):
            _set_dialogue(segment, kept)


def _repaired_timeline(segments, seconds):
    """The segments in order, each starting where the one before ends, covering the video exactly.

    A segment left with no time is removed; its spoken lines move to the last kept one.
    """
    total = round(seconds * 10)  # Timestamps are in tenths of a second.
    kept, moved, start = [], [], 0
    for segment in segments:
        info = segment.get('segment_basic_info') if isinstance(segment, dict) else None
        stamp = info.get('timestamp_range') if isinstance(info, dict) else None
        found = STAMP.fullmatch(stamp) if isinstance(stamp, str) else None
        if not found:
            raise _Rejected('bad timestamp_range')
        end_minutes, end_seconds = found.groups()[2:]
        end = int(end_minutes) * 600 + round(float(end_seconds) * 10)
        if start >= total or end <= start:
            moved += _dialogue(segment)
            continue
        kept.append((segment, start, end))
        start = end
    if not kept:
        raise _Rejected('no timeline segment')
    last, start, _ = kept[-1]
    kept[-1] = last, start, total
    for segment, start, end in kept:
        segment['segment_basic_info']['timestamp_range'] = '%s-%s' % (_stamp(start / 10), _stamp(end / 10))
    if moved:
        _set_dialogue(last, _dialogue(last) + moved)
    return [segment for segment, _, _ in kept]


def _quotes(scene):
    """The words of each quoted span of the scene, in order."""
    return [next(group for group in match.groups() if group is not None).strip() for match in QUOTED.finditer(scene)]


def _said_once(segments, scene):
    """Keeps each spoken line only the first time it appears, or as many times as the scene itself has it."""
    marks = ''.join(QUOTE_PAIRS)
    asked, said = Counter(_quotes(scene)), Counter()
    for segment in segments:
        lines, kept = _dialogue(segment), []
        for line in lines:
            text = line.get('text') if isinstance(line, dict) else None
            words = text.strip().strip(marks).strip() if isinstance(text, str) else ''
            if words and said[words] >= max(1, asked[words]):
                continue
            said[words] += 1
            kept.append(line)
        if len(kept) < len(lines):
            _set_dialogue(segment, kept)


def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, (dict, list)):
        for child in node.values() if isinstance(node, dict) else node:
            yield from _strings(child)


def _words(text):
    """The words of a line or quoted span, without quote marks and outer punctuation."""
    return text.strip(''.join(QUOTE_PAIRS) + ENDS + ',;:，；：、 \t\r\n').casefold()


def _is_writing(before):
    """Whether the words right before a quote make it writing, such as a sign's or a title, rather than speech."""
    lead = re.split(r'[.!?。！？]', before[-60:])[-1].rstrip(' ,:，：')
    if SIGN_SAYS.search(lead):
        return True
    writing = max((match.start() for match in WRITING.finditer(lead)), default=-1)
    speech = max([match.start() for match in EN_SPEECH.finditer(lead)]
                 + [lead.rfind(verb) for verb in CJK_SPEECH + CJK_STRONG if verb in lead[-6:]], default=-1)
    return writing > speech


def _unquoted(text, spoken, written=()):
    """The text without its quoted speech; other quotes, such as a sign's writing, stay. written: the scene's own."""
    def cut(match):
        inner = next(group for group in match.groups() if group is not None).strip()
        if inner in written or _is_writing(text[:match.start()]):
            return match.group(0)
        ended = inner != '' and inner[-1] in ENDS
        if not ended and _words(inner) not in spoken:
            return match.group(0)
        before, after = text[:match.start()].rstrip(), text[match.end():].lstrip()
        # The quote's last mark also ended the sentence around it, unless that sentence goes on.
        if ended and before and before[-1] not in ENDS and (not after or after[0].isalpha() and not after[0].islower()):
            return '\0' + inner[-1]
        return '\0'
    cleaned = SPAN.sub(cut, text)
    return text if cleaned == text else SAID_BEFORE.sub('speaks', cleaned).replace('\0', '').strip()


def _without_speech(node, spoken, written):
    """Removes quoted speech, in place, from every string outside dialogue_lines and text_render."""
    for key, child in node.items() if isinstance(node, dict) else enumerate(node):
        if key in ('dialogue_lines', 'text_render'):
            continue
        if isinstance(child, str):
            node[key] = _unquoted(child, spoken, written)
        elif isinstance(child, (dict, list)):
            _without_speech(child, spoken, written)


def _check_kept(data, value):
    """Rejects an object that lost a quoted text of the scene."""
    written = list(_strings(data))
    for match in QUOTED.finditer(value['text']):
        words = next(group for group in match.groups() if group is not None)
        if not any(words in each for each in written):
            raise _Rejected('quoted text of the scene is missing')


def _add_labels(data, scene):
    """Adds the reference labels of the scene that the object does not mention."""
    written = list(_strings(data))
    missing = [label for label in dict.fromkeys(match.group(0) for match in LABEL.finditer(scene))
               if not any(label in each for each in written)]
    if not missing:
        return
    labels, layer = ' and '.join(missing), data['global_layer']
    # Never tied to a person: the label may be somebody else's, or a place, a movement or a voice.
    sentence = '%s %s for this scene.' % (labels, 'is a reference' if len(missing) == 1 else 'are references')
    described = layer.get('description')
    layer['description'] = '%s %s' % (described, sentence) if _line(described) else sentence


def parse(answer, value, full=False):
    """The checked object from the model's answer, with the video's own duration and aspect ratio."""
    data = _found_object(answer)
    layers = data.get('global_layer'), data.get('dynamic_layer')
    if not all(isinstance(layer, dict) and layer for layer in layers):
        raise _Rejected('global_layer or dynamic_layer missing')
    segments = layers[1].get('timeline_segments')
    if not isinstance(segments, list) or not segments:
        raise _Rejected('no timeline segment')
    if full and not any(isinstance(layers[0].get(key), list) and layers[0][key]
                        for key in ('alive_subjects_static', 'objects_static')):
        raise _Rejected('no subject listed')      # the request said back in sections: the video model gets nothing from it
    segments = layers[1]['timeline_segments'] = _repaired_timeline(segments, value['seconds'])
    _only_typed(segments, value['text'])
    _camera_moving(data)
    if not BARE.search(value['text']):
        _shod(data)
    _said_once(segments, value['text'])
    layers[0]['video_metadata'] = dict(duration=value['seconds'], aspect_ratio=_ratio(value))
    _check_kept(data, value)
    lines = [line for segment in segments for line in _dialogue(segment)]
    asked = [words for _, words in spoken_quotes(value['text'])]
    if lines or asked:
        # What the user quoted as speech belongs in a line: left only in a description, it is asked for again.
        spoken = {_words(line['text']) for line in lines} | {_words(words) for words in asked}
        written = set(_quotes(value['text'])) - set(asked)
        _without_speech(data, spoken - {''}, written)
        _check_kept(data, value)  # A quote that was only in a description is now gone: ask again.
    baseline = layers[0].get('audio_baseline')
    if isinstance(baseline, dict) and not any(_dialogue(segment) for segment in segments):
        baseline.pop('dialogue', None)          # nobody speaks: no language and no speakers for somebody to fill
    _add_labels(data, value['text'])
    return data


def _pruned(node):
    """The node without empty values, at any depth; None when nothing is left."""
    if isinstance(node, dict):
        node = {key: kept for key, child in node.items() if (kept := _pruned(child)) is not None}
    elif isinstance(node, list):
        node = [kept for child in node if (kept := _pruned(child)) is not None]
    return None if node is None or node == '' or node == {} or node == [] else node


def _plain(value):
    if isinstance(value, list):
        return ' | '.join(_plain(each) for each in value)
    text = value if isinstance(value, str) else json.dumps(value)
    return '\\n'.join(text.splitlines())


def _heading(key, depth):
    return '#' * depth + ' ' + key if depth <= 6 else '*%s*' % key


def _blocks(fields, depth):
    """Headings and runs of one-line fields; an object's one-line fields come before its sections."""
    lines, sections = [], []
    for key, value in fields.items():
        if isinstance(value, dict):
            sections += [_heading(key, depth), *_blocks(value, depth + 1)]
        elif isinstance(value, list) and any(isinstance(each, dict) for each in value):
            sections.append(_heading(key, depth))
            numbered = {'%s%d' % (key, number): each for number, each in enumerate(value, 1)}
            sections += _blocks(numbered, depth + 1)
        else:
            lines.append('%s:%s' % (key, _plain(value)))
    return (['\n'.join(lines)] if lines else []) + sections


def render(data):
    """The Markdown text the video model reads."""
    return '\n\n'.join(_blocks(_pruned(data) or {}, 1))


def _dict(node):
    return node if isinstance(node, dict) else {}


def _list(node):
    return node if isinstance(node, list) else []


def _line(value):
    """A string on one line; '' for anything that is not a string."""
    return ' '.join(value.splitlines()).strip() if isinstance(value, str) else ''


def _id_key(match):
    return match.group(1).lower(), int(match.group(2))


def _descriptions(layer):
    """{(kind, number): description} of the static subjects and objects."""
    found = {}
    for name, field in (('alive_subjects_static', 'subject_id'), ('objects_static', 'object_id')):
        for each in map(_dict, _list(layer.get(name))):
            match = ID.fullmatch(_line(each.get(field)))
            # An id inside a description is dropped: it could refer back to itself.
            text = ' '.join(ID.sub('', _line(each.get('description'))).split()).rstrip('.。')
            if match and text:
                found[_id_key(match)] = text
    return found


def _shown(value, names):
    """The value as shown text, each id replaced by its description."""
    def name(match):
        unknown = 'someone' if match.group(1).lower() == 'subject' else 'something'
        return names.get(_id_key(match), unknown)
    return ID.sub(name, _line(value))


def _quoted(words):
    for opening, closing in QUOTE_PAIRS:
        if len(words) > 1 and words[0] == opening and words.find(closing, 1) == len(words) - 1:
            return words
    return '"%s"' % words


def _span(stamp):
    """'0–3s' for a timestamp_range, '' when it is not one."""
    found = STAMP.fullmatch(stamp) if isinstance(stamp, str) else None
    if not found:
        return ''
    parts = found.groups()
    start, end = (('%.1f' % (int(minutes) * 60 + float(seconds))).removesuffix('.0')
                  for minutes, seconds in (parts[:2], parts[2:]))
    return '%s–%ss' % (start, end)


def display(data):
    """What the person sees in the prompt box for an object parse() returned."""
    layer = _dict(_dict(data).get('global_layer'))
    names = _descriptions(layer)
    paragraph = _shown(layer.get('description'), names) or _shown(layer.get('context'), names)
    lines = []
    for segment in map(_dict, _list(_dict(_dict(data).get('dynamic_layer')).get('timeline_segments'))):
        info = _dict(segment.get('segment_basic_info'))
        said = [_shown(info.get('segment_description'), names)]
        for line in map(_dict, _list(_dict(segment.get('audio')).get('dialogue_lines'))):
            words = _shown(line.get('text'), names)
            if not words:
                continue
            match = ID.fullmatch(_line(line.get('speaker')))
            speaker = names.get(_id_key(match)) if match else None
            said.append(('%s: ' % speaker if speaker else '') + _quoted(words))
        text = ' '.join(filter(None, said))
        if text:
            span = _span(info.get('timestamp_range'))
            lines.append('%s: %s' % (span, text) if span else text)
    return '\n\n'.join(filter(None, [paragraph, '\n'.join(lines)]))
