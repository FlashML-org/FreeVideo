"""MiniMax H3 rewrite contract, derived from the official writing guides.

https://github.com/MiniMax-AI/MiniMax-H3/tree/main/skills/h3-prompt-writing
The public guide describes a prompt format, not a released Context-IR model.
"""
from bisect import bisect_right
from functools import lru_cache
import math
import re

from ..chain_plan import MAX_SECONDS
from ..music_request import NOTE, asks_for_no_music, no_music, writes_own_music
from . import names, skills
from .. import reference_words
from .. import timed_prompt
from .. import video_models
from ..timed_prompt import language  # the tag timed lines get, so both paths agree

BASE_FIELDS = ('integrated_multimodal_description', 'overall_soundscape', 'non_diegetic_music')
REF_FIELDS = ('subject_definitions', 'summary', 'retention_analysis', 'detailed_description',
              'overall_soundscape', 'non_diegetic_music')


# The longest description the prompt model takes (the page and the chain runner say too_long past it).
PROMPT_CHARS = 12000
VARIATIONS = 2 ** 31                 # a rewrite asked for again: this number picks another wording of the same


def request(value):
    """The checked request. Without `variation` the same words give the same rewrite; with one it is worded differently,
    the same way for the same number (the person asked again, the words unchanged). `skills`: the writing styles (skills.py)."""
    if not isinstance(value, dict):
        raise ValueError('invalid_request')
    chosen = skills.checked(value['skills']) if value.get('skills') else []
    result = dict(checked(value), **({'skills': chosen} if chosen else {}))
    if value.get('target', 'video') == 'video':
        result.update(video_words(value))
    variation = value.get('variation')
    if variation is None:
        return result
    if type(variation) is not int or not 0 <= variation < VARIATIONS:
        raise ValueError('invalid_request')
    return dict(result, variation=variation)


def sends_words_as_typed(value):
    """Whether a rewrite gives the words back: with reference material, MAGI-2's own enhancer does not rewrite either,
    and a rewrite that cannot see the material describes it wrongly over the user's words."""
    if not isinstance(value, dict) or value.get('target', 'video') != 'video' or not isinstance(value.get('text'), str):
        return False
    name = value.get('video_model')
    model = video_models.find(name) if isinstance(name, str) else None
    if model is None or model['words'] != 'magi2':
        return False
    if model['id'] == 'magi-2' and not video_models.MAGI2_ENHANCE:
        return True
    media = value.get('media')
    return bool(LABEL.search(value['text'])) or isinstance(media, list) and any(
        isinstance(row, dict) and row.get('role') == 'reference' for row in media)


def video_words(value):
    """Which video model the rewrite is for: only MAGI-2 adds anything to the request (magi2.py)."""
    if 'video_model' not in value and value.get('words') == 'magi2':
        # request() applied to its own output, which no longer names the model.
        return {key: value[key] for key in ('words', 'ratio') if key in value}
    name = value.get('video_model')
    if name is not None and not isinstance(name, str):
        raise ValueError('invalid_request')
    model = video_models.find(name)
    if model is None:
        raise ValueError('invalid_request')
    if model['words'] != 'magi2':
        return {}
    width, height = value.get('width'), value.get('height')
    if not all(type(side) is int and side > 0 for side in (width, height)):
        return dict(words='magi2')
    common = math.gcd(width, height)
    return dict(words='magi2', ratio='%d:%d' % (width // common, height // common))


def checked(value):
    prompt, seconds, media = value.get('text'), value.get('seconds'), value.get('media', [])
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > PROMPT_CHARS:
        raise ValueError('invalid_prompt')
    if value.get('target', 'video') not in ('video', 'image'):
        raise ValueError('invalid_request')
    if value.get('target') == 'image':
        return image_request(value, prompt, media)
    if type(seconds) not in (float, int) or not math.isfinite(seconds) or not 1 <= seconds <= MAX_SECONDS:
        raise ValueError('invalid_duration')
    if not isinstance(media, list) or len(media) > 8:
        raise ValueError('too_many_images')
    roles = []
    for row in media:
        # kind and number say which <Picture N> / <Video N> label the scene uses for the row; connected
        # nodes and audio are left out of the list, so the numbers can skip.
        if (not isinstance(row, dict) or not {'file', 'role'} <= set(row) <= {'file', 'role', 'kind', 'number', 'optional'} or
                row.get('optional', True) is not True or
                not isinstance(row['file'], str) or row['role'] not in ('first', 'last', 'reference') or
                row.get('kind', 'image') not in ('image', 'video') or
                (row.get('kind') == 'video' and row['role'] != 'reference') or
                (type(row.get('number', 1)) is not int or not 1 <= row.get('number', 1) <= 99)):
            raise ValueError('unsupported_media')
        roles.append(row['role'])
    if 'reference' in roles and any(r in roles for r in ('first', 'last')):
        raise ValueError('mixed_media')
    if roles.count('first') > 1 or roles.count('last') > 1:
        raise ValueError('mixed_media')
    mode = mode_of(roles)
    # Anchor numbering must match the encoder even when the UI added last first.
    if mode != 'ref2va':
        media = sorted(media, key=lambda r: r['role'] != 'first')
    if len({'number' in row for row in media}) > 1:
        raise ValueError('unsupported_media')
    counters, rows = {}, []
    for row in media:
        kind = row.get('kind', 'image')
        counters[kind] = counters.get(kind, 0) + 1
        rows.append(dict(file=row['file'], role=row['role'], kind=kind, number=row.get('number', counters[kind]),
                         **({'optional': True} if row.get('optional') else {})))
    media = rows
    if len({label(row) for row in media}) != len(media):
        raise ValueError('unsupported_media')
    return dict(text=prompt, seconds=float(seconds), media=media, mode=mode)


def mode_of(roles):
    return ('ref2va' if 'reference' in roles else 'fl2va' if 'first' in roles and 'last' in roles
            else 'i2va' if 'first' in roles else 'l2va' if 'last' in roles else 't2va')


LABEL = re.compile(r'<(Picture|Video|Audio) (\d+)>')


def label(row):
    return '<%s %d>' % ('Video' if row['kind'] == 'video' else 'Picture', row['number'])


def unseen_labels(value):
    """Labels the scene uses for media the model cannot look at (audio, connected nodes)."""
    shown = {label(row) for row in value['media']}
    found = []
    for match in LABEL.finditer(value['text']):
        if match.group(0) not in shown and match.group(0) not in found:
            found.append(match.group(0))
    return found


def required_labels(value):
    return [label(row) for row in value['media']] + unseen_labels(value)


# The rewrite model sometimes writes a label in other brackets, case or spacing: "<Subject 1> (Picture 1): ...",
# "（Picture 2）", "[Picture 3]", "<Picture4>". Those spans become the exact label, and only for a label this request
# uses; the rest of the text, and the same forms of any other number, stay as written. Quoted words (writing on
# screen) and spoken lines (<d>...</d>) are the user's own words and stay as written too.
LABEL_FORM = re.compile(r'([(\[<（［【＜〈《])[ \t]*(picture|video|audio)[ \t]*(\d{1,2})[ \t]*([)\]>）］】＞〉》])', re.I)
LABEL_BRACKETS = dict(zip('([<（［【＜〈《', ')]>）］】＞〉》'))


def label_forms(text, value):
    used = set(required_labels(value))
    def exact(match):
        written = '<%s %d>' % (match.group(2).capitalize(), int(match.group(3)))
        return written if LABEL_BRACKETS[match.group(1)] == match.group(4) and written in used else match.group(0)
    kept = sorted((found.start(), found.end()) for pattern in (QUOTED, TAGGED) for found in pattern.finditer(text))
    pieces, at = [], 0
    for start, end in kept:
        if end > at:
            start = max(start, at)
            pieces += [LABEL_FORM.sub(exact, text[at:start]), text[start:end]]
            at = end
    return ''.join(pieces) + LABEL_FORM.sub(exact, text[at:])


def instruction(value):
    rule = """Rewrite the user scene as an English MiniMax H3 video prompt. Follow the requested
actions and camera movement exactly. Image references describe appearance, not whether an
object moves. Keep dialogue, lyrics and visible writing verbatim in their original language.
Add concrete motion, framing, lighting and sounds without changing the intended scene.
Do not invent dialogue, captions or music. Return only the sections listed below, each starting
on its own line with its heading and a colon, separated by one blank line. No preface,
commentary, markdown fences or JSON.
Use [Shot 1] for the opening; if the user wants cuts, add [Shot 2] At MM:SS.mmm, etc.
Keep unbroken shots unbroken.
Spoken words never go in quotation marks (quotes mean text visible on screen). Write each spoken
line as a speaker ID, then the exact words with their punctuation inside <d>[Language] ...</d>,
untranslated; each speaker keeps one ID and different speakers get different IDs, e.g.
The young woman (S1) says softly: <d>[Chinese] 再见了。</d> The man (S2) replies: <d>[English] Wait.</d>
Dialogue belongs only in the first section, not in the sound sections.
"""
    if TIMED_MARK.search(value['text']):
        rule += ('The scene has fixed times. Keep every "At MM:SS.mmm" sentence and every [Shot n] At MM:SS.mmm cut '
                 'exactly as given, in the same order and at the same time; add the picture, camera and sound around them.\n')
    if value['mode'] == 'ref2va':
        rule += ("""subject_definitions: Name each visible subject literally <Subject 1>, <Subject 2>, etc.,
with its source <Picture N> or <Video N>, and in two or three words which one it is there ("the woman", "the red car").
The picture shows how it looks: say nothing anywhere of its face, hair, age, build or clothes, except what the user's own
words say or change. Preserve the supplied numbering.
""" if reference_words.REFERENCE_WINS else """subject_definitions: Name each visible subject literally <Subject 1>, <Subject 2>, etc.,
with its appearance and source <Picture N> or <Video N>. Preserve the supplied numbering.
""") + """\
A video is shown as one still frame.
summary: [reference generation] State what happens in the requested video.
retention_analysis: Mark each subject fully_preserved, partially_preserved, attribute_transfer,
or weak_reference. This describes retained visual attributes, not motion restrictions.
detailed_description: [Shot 1] Describe the target video, using <Subject N> identifiers.
"""
    else:
        rule += 'integrated_multimodal_description: [Shot 1] Describe the target video.\n'
        for row in value['media']:
            timestamp = '0.00' if row['role'] == 'first' else f'{value["seconds"]:.2f}'
            rule += (f'Anchor {label(row)} to the {row["role"]} frame at {timestamp} seconds; '
                     'keep its pictured layout at that anchor.\n')
    rule += """overall_soundscape: Environmental sounds, or N/A.
non_diegetic_music: Music only if requested, otherwise N/A.
Use only supplied media labels; do not invent audio or video references.
"""
    unseen = unseen_labels(value)
    if unseen:
        rule += ('The scene also uses ' + ', '.join(unseen) + ', which you cannot see. '
                 'Keep each of those labels exactly as written, where the scene uses it.\n')
    fields = REF_FIELDS if value['mode'] == 'ref2va' else BASE_FIELDS
    return (rule + skills.framed(value.get('skills')) + f'Cover {value["seconds"]:.3f} seconds. All sections are required, in this order: '
            + ', '.join(fields) + f'. Begin with "{fields[0]}:".')


def sections(text, fields):
    """Each expected heading on its own paragraph, as H3 expects.

    The model sometimes runs every section into one line ("... overall_soundscape: N/A
    non_diegetic_music: N/A"), mostly when pictures are attached; only the expected
    heading names are split out, so prose is never cut.
    """
    names = '|'.join(fields)
    text = re.sub(r'(?m)^(?:#{1,3} +)?\*{0,2}(%s)\*{0,2}:\*{0,2}' % names, r'\1:', text)
    text = re.sub(r'(?<=\S)[ \t]+(%s):' % '|'.join(fields[1:]), r'\n\n\1:', text)
    text = re.sub(r'[ \t]+\n', '\n', text)
    # A scene and a prop are told among the subjects (agent/cast_mention.expand_cast); on a line of its own each looked like a section too many.
    text = re.sub(r'(?<=\S)\n+(?:[-*] +|#{1,3} +)?\*{0,2}(setting|prop)\*{0,2}:\*{0,2}(?= )', r' \1:', text)
    return re.sub(r'\n+(?=(?:%s):)' % names, '\n\n', text).strip()


# A media label the rewrite still leaves out after the correction is added in a short sentence of its own at the end of
# the scene section, the part the prompt box shows, so the rewrite is used and the addition can be seen.
ADDED_REFERENCE = {'first': '%s is the first frame.', 'last': '%s is the last frame.', 'reference': '%s is also a reference.'}


def add_references(text, value):
    """(draft, labels): the draft laid out in sections, with one sentence for each media label it does not write, and
    the labels added. A draft whose sections are not all there in order comes back with no labels added."""
    text = text.strip() if isinstance(text, str) else ''
    if text.startswith('```') and text.endswith('```'):
        text = '\n'.join(text.splitlines()[1:-1]).strip()
    text = label_forms(text, value)
    fields = REF_FIELDS if value['mode'] == 'ref2va' else BASE_FIELDS
    text = sections(text, fields)
    end = text.find('\n\noverall_soundscape:')
    missing = [each for each in required_labels(value) if each not in text]
    if re.findall(r'(?m)^([a-z_]+):', text) != list(fields) or end < 0 or not missing:
        return text, []
    roles = {label(row): row['role'] for row in value['media']}
    added = ' '.join(ADDED_REFERENCE[roles.get(each, 'reference')] % each for each in missing)
    return text[:end].rstrip() + ' ' + added + text[end:], missing


# Every output check has one fixed name and one category. Names and categories are the only thing a
# rejection reports: never the prompt, never the rejected draft. The page shows the category and the
# feedback carries both; tests/test_prompt_vlm_checks.py fails when a check has no entry here.
CHECKS = {
    'type_or_length': 'length', 'output_token_limit': 'length', 'split_event_length': 'length',
    'split_shared_length': 'length', 'parts_length': 'length', 'reverse_length': 'length', 'answer_empty': 'length',
    'headings': 'structure', 'missing_shot_1': 'structure', 'empty_section': 'structure', 'json': 'structure',
    'answer_count': 'structure', 'answer_fields': 'structure', 'answer_error': 'structure',
    'split_not_text': 'structure', 'split_sections': 'structure', 'split_event_repeats_shared': 'structure',
    'split_action_placed_twice': 'structure', 'split_empty_part': 'structure', 'parts_count': 'structure',
    'split_dropped_tail': 'structure', 'split_labels_lost': 'media',
    'timestamp_not_before_duration': 'timing', 'timing_lost': 'timing', 'subject_lost': 'text',
    'picture_index_out_of_range': 'media', 'unsupported_audio_video_reference': 'media',
    'missing_picture_reference': 'media',
    'missing_text': 'text', 'style_words': 'text', 'split_text_changed': 'text', 'reverse_line_missing': 'text',
    'split_lines_order': 'dialogue', 'split_unknown_line': 'dialogue',
}


class InvalidOutput(ValueError):
    """Stable rejection metadata; never retain the prompt or rejected draft."""
    def __init__(self, condition, text=None, value=None):
        super().__init__('invalid_output')
        draft = text if isinstance(text, str) else ''
        required = required_labels(value) if isinstance(value, dict) and 'media' in value else []
        pictures = [int(each[len('<Picture '):-1]) for each in required if each.startswith('<Picture ')]
        indices = {int(i) for i in re.findall(r'<Picture (\d+)>', draft)}
        self.details = dict(condition=condition, category=CHECKS[condition], output_characters=len(draft),
                            missing_pictures=sorted(i for i in pictures if f'<Picture {i}>' not in draft),
                            missing_references=[each for each in required if each not in draft],
                            out_of_range_pictures=sorted(i for i in indices if i not in pictures),
                            retried=False)


class ContextLength(ValueError):
    """A request past the model's input limit. The details are whole numbers only, never text of the prompt."""
    def __init__(self, input_tokens, input_limit, image_count):
        super().__init__('context_length')
        self.details = dict(input_tokens=int(input_tokens), input_limit=int(input_limit), image_count=int(image_count))


def clean_counts(counts):
    """The counts as read from the file, rebuilt so that a damaged or hand-edited file still counts on:
    only the known actions and checks, only whole numbers (anything else restarts at zero)."""
    counts = counts if isinstance(counts, dict) else {}
    whole = lambda value: value if type(value) is int and value >= 0 else 0
    jobs, checks = counts.get('jobs'), counts.get('checks')
    jobs = jobs if isinstance(jobs, dict) else {}
    checks = checks if isinstance(checks, dict) else {}
    since = counts.get('since')
    clean = dict(schema=1, jobs={}, checks={})
    if isinstance(since, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', since):
        clean['since'] = since
    for action in ('rewrite', 'ask', 'split', 'reverse'):
        row = jobs.get(action)
        if isinstance(row, dict):
            clean['jobs'][action] = {key: whole(row.get(key)) for key in ('total', 'recovered', 'failed')}
    for name, category in CHECKS.items():
        row = checks.get(name)
        if isinstance(row, dict):
            clean['checks'][name] = dict(category=category, **{key: whole(row.get(key)) for key in ('rejected', 'first', 'recovered', 'final')})
    return clean


def count_checks(counts, action, state, day=None):
    """Add one finished job to the local check counts and return them; numbers only, no text.

    Only jobs that reached a verdict count: a finished answer, or a failure by an output check. A
    cancelled job or one that ran out of memory never reached the checks, so it is no denominator.
    Per check: first = jobs whose first draft it rejected, recovered = those jobs that then finished
    after the single retry, final = jobs it ended with a failure, rejected = every rejection
    including the retry's. Read together with the job totals: first / total is how often the model
    trips the check, recovered / first how often one retry repairs it, final / total how often a
    person sees the message because of it.
    """
    done = state.get('phase') == 'complete'
    if action not in ('rewrite', 'ask', 'split', 'reverse') or not (
            done or state.get('phase') == 'failed' and (state.get('error') == 'invalid_output' or state.get('output_rejection'))):
        return clean_counts(counts) if counts else counts
    counts = clean_counts(counts)
    if day:
        counts.setdefault('since', day)
    jobs = counts.setdefault('jobs', {}).setdefault(action, dict(total=0, recovered=0, failed=0))
    checks = counts.setdefault('checks', {})
    rows = [row for row in (state.get('diagnostics') or {}).get('output_rejections') or []
            if isinstance(row, dict) and row.get('condition') in CHECKS]
    final = state.get('output_rejection')
    final = final if isinstance(final, dict) and final.get('condition') in CHECKS else None
    if final is not None and not done and not (rows and rows[-1]['condition'] == final['condition']):
        rows.append(final)
    jobs['total'] += 1
    if done:
        jobs['recovered'] += bool(rows)
    else:
        jobs['failed'] += 1
    first = set()
    for row in rows:
        check = checks.setdefault(row['condition'], dict(category=CHECKS[row['condition']], rejected=0, first=0, recovered=0, final=0))
        check['rejected'] += 1
        if not row.get('retried') and row['condition'] not in first:
            # One count per check and job, however many first-pass drafts (the time-point rescale is one) it rejected.
            first.add(row['condition'])
            check['first'] += 1
            check['recovered'] += done
    if final is not None and not done:
        checks[final['condition']]['final'] += 1
    return counts


def validate_output(text, value):
    if value.get('words') == 'magi2':
        # Not the H3 format: the worker checked the model's answer (magi2.parse) before rendering this text.
        if not isinstance(text, str) or not text.strip():
            raise InvalidOutput('type_or_length', text, value)
        return text
    if not isinstance(text, str) or not 100 <= len(text.strip()) <= 20000:
        raise InvalidOutput('type_or_length', text, value)
    text = text.strip()
    if text.startswith('```') and text.endswith('```'):
        text = '\n'.join(text.splitlines()[1:-1]).strip()
    text = label_forms(text, value)
    fields = REF_FIELDS if value['mode'] == 'ref2va' else BASE_FIELDS
    text = sections(text, fields)
    found = re.findall(r'(?m)^([a-z_]+):', text)
    if found != list(fields) or not text.startswith(fields[0] + ':'):
        raise InvalidOutput('headings', text, value)
    if not re.search(r'\[Shot \d+\]', text):
        name = 'detailed_description' if value['mode'] == 'ref2va' else fields[0]
        text = text.replace(name + ':', name + ': [Shot 1]', 1)
    if '[Shot 1]' not in text:
        raise InvalidOutput('missing_shot_1', text, value)
    for marker in fields:
        section = text.split(marker + ':', 1)[1].split('\n\n', 1)[0].strip()
        if not section:
            raise InvalidOutput('empty_section', text, value)
    for minutes, seconds in TIME_POINT.findall(text):
        if int(minutes) * 60 + float(seconds) >= value['seconds']:
            raise InvalidOutput('timestamp_not_before_duration', text, value)
    # Only the labels the scene itself uses: the media given, plus audio and connected media it cannot see.
    required = required_labels(value)
    for found in LABEL.finditer(text):
        if found.group(0) not in required:
            raise InvalidOutput('picture_index_out_of_range' if found.group(1) == 'Picture'
                                else 'unsupported_audio_video_reference', text, value)
    for each in required:
        if each not in text:
            raise InvalidOutput('missing_picture_reference', text, value)
    if asks_for_no_music(value['text']) and not writes_own_music(value['text']):
        # Asked for no music, and no score of the user's own: the score section says so whatever the rewrite wrote.
        text = re.sub(r'^non_diegetic_music:.*\Z', 'non_diegetic_music: N/A', text, flags=re.M | re.S)
    return dialogue(text, value['text'])


# Spoken lines -------------------------------------------------------------------------------------------
# H3 reads double-quoted text as writing visible on screen; speech must be (S1) <d>[Language] ...</d>.
# Opening and closing marks: “…” 「…」 『…』 "…" ＂…＂, and «…» „…“ „…” »…« as Russian, Ukrainian, French, German and
# others write them.
QUOTES = (('\u201c', '\u201d'), ('\u300c', '\u300d'), ('\u300e', '\u300f'), ('"', '"'), ('\uff02', '\uff02'),
          ('\u00ab', '\u00bb'), ('\u201e', '\u201c'), ('\u201e', '\u201d'), ('\u00bb', '\u00ab'))
QUOTED = re.compile('|'.join('%s([^%s\n]{1,400})%s' % (re.escape(a), re.escape(b), re.escape(b)) for a, b in QUOTES))
# Verbs that end the words right before a spoken quote. Bare 叫/道/喝 also mean "named",
# "road" or "drink", so only their speech compounds count; the strong verbs may be followed
# by a few characters (说了一句：).
CJK_SPEECH = ('说道', '喊道', '叫道', '问道', '答道', '笑道', '叹道', '骂道', '吼道', '念道', '喝道', '唤道', '回道',
              '大叫', '尖叫', '叫喊', '吆喝', '呼喊', '惊呼', '高呼', '呼唤', '念叨', '嘀咕', '嘟囔', '低语', '耳语',
              '回应', '回复', '告诉', '宣布', '感叹', '自语', '叮嘱', '嘱咐', '曰',
              '言う', '言っ', '叫ぶ', '叫ん', '囁', 'つぶや', '呟', '答え', '尋ね', '歌う', '話す',
              '말하', '외치', '묻', '대답', '속삭')
CJK_STRONG = ('说', '喊', '问', '答', '吼', '嚷', '唱', '讲', '骂', '补了一句', '补上一句', '加了一句', '补充')
EN_SPEECH = re.compile(r"\b(?:says?|said|saying|asks?|asked|asking|repl(?:y|ies|ied|ying)|answers?|answered|"
                       r"shouts?|shouted|shouting|yells?|yelled|yelling|whispers?|whispered|whispering|"
                       r"calls? out|called out|cries|cried|crying out|screams?|screamed|mutters?|"
                       r"muttered|murmurs?|murmured|adds?|added|exclaims?|exclaimed|sings?|sang|singing|"
                       r"tells?|told|announces?|announced|begs?|begged|pleads?|pleaded|laughs?|sighs?|sighed|"
                       r"speaks?|spoke|speaking|goes)\b[^\n.!?]{0,24}$", re.I)
NOUNS = (r'写着|写有|写的|印着|刻着|标着|显示|字样|字幕|招牌|牌子|标语|横幅|海报|屏幕|标题|文字|书名|名叫|叫做|叫作|'
         r'名为|名字|称为|号称|看板|書かれ|表示|간판|\bsigns?|\bbanners?|\bcaptions?|\btitles?|\bposters?|'
         r'\bscreens?|\blabels?|\bboards?|\bneon|\btext|\bplacards?|\bgraffiti|\bheadlines?|\bsubtitles?|'
         r'\blettering|\bnamed|\bcalled|\btitled|\bnicknamed|\bbrand\w*|\breads?|\breading|\bwritten|'
         r'\bprinted|\bpainted|\bspelled|'
         # Signs in other languages: German, French, Spanish, Russian, Ukrainian, Turkish, Vietnamese.
         r'\bschild(?:er|ern)?\b|\baufschrift\w*|\bplakat\w*|\bschriftzug\w*|\benseignes?\b|\bpanneaux?\b|'
         r'\baffiches?\b|\bletreros?\b|\bвывеск\w*|\bнадпис\w*|\bтабличк\w*|\bвивіск\w*|'
         r'\bнапис\w*|\blevha\w*|\bafiş\w*|biển hiệu|bảng hiệu|tấm biển|\bécriteaux?\b|\bpancartes?\b|'
         r'\btafel\w*|\binschrift\w*|\bbeschriftung\w*|\brótulos?\b|\bpancartas?\b|\bплакат\w*|\bафиш\w*|\bбаннер\w*')
# Writing, not speech: a sign "OPEN", 写着“老街馄饨”, a sign that says "OPEN", a shop called "Kiko".
WRITING = re.compile(NOUNS, re.I)
# Sign words that are English words too (a drug cartel, an inscription): writing only in a scene written in another
# language; tabela (Turkish sign, Portuguese and Polish table) only when the scene has a Turkish letter.
OTHER_WRITING = re.compile(r'\bcartel(?:es)?\b|\binscriptions?\b', re.I)
TURKISH_WRITING = re.compile(r'\btabela\w*', re.I)
SIGN_SAYS = re.compile(r'(?:%s)\w*\s+(?:that\s+|which\s+)?(?:says|said|reads|shows|displays)$' % NOUNS, re.I)

# What a person does while speaking, or whose voice it is, right before a colon: the whole sentence after it is said. With
# anything between them it may be what the words are on: 他指着T恤：“加油！”, she smiles and unfolds the note: "Come home."
GESTURES = re.compile(
    r'(?:摇了?一?摇?头|点了?一?点?头|点头示意|叹了?一?口?气|耸了?一?耸?肩膀?|[挥摆招]了?一?[挥摆招]?手|皱了?起?眉头?|[微苦冷大傻偷]笑|笑了?一?笑|笑起来|[他她它]笑|笑(?=着$)|'
    r'哭了?起?来?|哽咽|愣住|愣了一下|转过?身来?|回过?头来?|[抬低]起?下?头|[低轻大小]声|开口|旁白|画外音|独白|心想)[着了]?$|'
    r'\b(?:(?:shakes?|shook) (?:his|her|their|its) head|(?:nod|shrug|grin|gasp)s?|nodded|shrugged|grinned|gasped|smile[sd]?|frown(?:s|ed)?|'
    r'wave[sd]|turn(?:s|ed)? (?:around|back)|lean(?:s|ed)? (?:in|over|closer|forward)|sobs?|sobbed|chuckle[sd]?|'
    r'narrator|voice-?over)(?: \w+ly)?$', re.I)


def plain(words):
    """Comparable form: no tags, speaker IDs, quotes, punctuation, spacing or case."""
    words = re.sub(r'<[^>]{1,24}>|\(S\d+(?:,S\d+)*\)|\[[A-Za-z]+\]', '', words)
    return re.sub(r'[\W_]+', '', words).lower()


# A scene written in another language than Chinese, Japanese, Korean or English: its speech verbs are not listed above,
# so a quoted span counts as speech when it follows a colon or ends like a sentence (говорит: «…», dice: "¿…?",
# ruft: „…!“); a quoted name or sign without either (вывеска «Кафе») does not. A sign after a colon (une enseigne :
# « Café de la Gare ») is taken as speech: keeping a few words too many costs less than losing a line.
EN_WORDS = frozenset('the and of with is are was were she he his her him they their them this that from into while '
                     'for an as by its then there who which says said a in on at to it you we i be not no up down '
                     'over under out off my your our me us do does did have has had will would can could'.split())
# Only words no English prompt uses (son, die, Dan, la, le ... are left out).
OTHER_WORDS = frozenset('el los las un una unos unas al y que por con dos su sus es esta este pero muy como para les une '
                        'des du et avec dans sa il elle ils elles je nous vous pas sont der das ein eine und ist mit im '
                        'sie ich nicht auf uma não ela ele elas eles gli che ile yang dengan dit répond demande murmure crie sagt ruft '
                        'fragt flüstert antwortet dice responde pregunta grita susurra diz pergunta risponde chiede'.split())
# Speech verbs that follow the quote: « Je reviens demain », dit la femme; „Ich komme morgen“, sagt sie.
SPEECH_VERBS = (r'dit|répond|demande|murmure|crie|sagt|ruft|fragt|flüstert|antwortet|dice|responde|pregunta|grita|'
                r'susurra|diz|pergunta|risponde|chiede|говорит|сказал|сказала|кричит|спрашивает|отвечает|шепчет|каже|'
                r'сказав|кричить|питає|відповідає|шепоче|dedi|diyor|sordu|nói')
AFTER_SPEECH = re.compile(r'[\s,.!?…\u2014\u2013-]*(?:\w+\s+){0,3}?(?P<verb>%s)\b' % SPEECH_VERBS, re.I)
SPEECH_VERB = re.compile(r'\b(?:%s)\b' % SPEECH_VERBS, re.I)
# Of those, the ones that are also English words (dice) count when the scene or the quoted words are in another
# language, or when the quote has the shape of a Spanish speech tag: a comma or dash, dice, then a word that follows it
# in Spanish or the end of the sentence ("Hola", dice la mujer.). The English noun does not take that shape
# ("Seven", dice spill across the table).
AFTER_SPEECH_ENGLISH = frozenset(('dice',))
SPANISH_DICE = re.compile(r'\s*[,\u2014\u2013-]\s*dice(?=\s+(?:el|la|ella|él|un|una|ya|mientras|con|y)\b|\s*[.,!?…]|\s*$)')


def other_language(scene):
    """Whether the scene, outside its quotes, is written in another language than Chinese, Japanese, Korean or
    English: at least two of its words, and more than are common English words, are not English (a letter outside
    ASCII, or a common Spanish, French, German, Portuguese, Italian, Turkish or Indonesian word). One accented name
    or loanword (José, café, résumé) in an English scene is not enough."""
    outside = QUOTED.sub(' ', scene)
    if re.search('[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]', outside):
        return False
    words = re.findall(r'[^\W\d_]+', outside.lower())
    english = sum(word in EN_WORDS for word in words)
    other = sum(not word.isascii() or word in OTHER_WORDS for word in words)
    return other >= 2 and other > english


# A quote right after the word that calls it a name or title: The book "Moby Dick.", a ship named "Gull."
NAMED = re.compile(r'\b(?:book|novel|story|poem|ship|boat|yacht|film|movie|song|album|show|play|title|titled|named|called|'
                   r'shop|store|caf[eé]|restaurant|bar|hotel|brand|band|magazine|newspaper)[ \t]*:?[ \t]*$', re.I)


def spoken_lines(scene):
    """Quoted spans the user introduced as speech (not signs or captions), in order."""
    return [words for _, words in spoken_quotes(scene)]


def continued(scene, match):
    """Whether this quote goes on with the line of the speaker named right before it: "Run," Mia said. "Now."

    The sentence between the two quotes holds only the speaker and the verb, and the speaker is someone (not "Nobody
    answers."). The quote must end with punctuation of its own, as a spoken line does, so a name after it stays as it
    is: "Hi," Mia said. "Moby Dick" lies there. So does a sign the words after it describe: "OPEN!" glowed over the
    door, "NO ENTRY!" is painted on it, “出口。”两个大字亮着, “小心地滑！”的牌子倒了. Japanese 「」 need no mark of
    their own (see below).
    """
    words = next(group for group in match.groups() if group is not None).strip()
    after = scene[match.end():]
    # Japanese leaves the full stop out of 「」: 「走ろう」と彼は言った。「早く」 goes on without one, when the quote
    # ends the sentence or is said (と, って); a name stays as it is: 「ゆきかぜ」は港にいる, 「出口」の看板, 「ゆきかぜ」という
    # 船, と呼ばれる, と「はやて」, との, とか, っていう.
    japanese = (match.group(0)[0] in '「『' and re.match(
        r'[ \t]*(?:$|[。、！？!?]|と(?!い[うっわ]|呼|名|書|記|[「『]|の|か)|って(?!いう|呼))', after)
                and re.search('[\u3040-\u30ff]', scene[max(0, match.start() - 64):match.end()]))
    if words[-1] not in '.!?…,。！？，～~' and not japanese or (words[-1] == '.' and re.match(r'[ \t]+[a-z]', after)):
        return False
    if after.startswith('的') or re.search(NOUNS + '|字', re.split(r'[.!?;。！？；\n]', after, maxsplit=1)[0], re.I):
        return False
    # Lowercase words after "!" or "?" go on with the sentence: a speaker's verb (she adds) or and/then keep it spoken.
    if words[-1] in '!?…' and re.match(r'[ \t]+(?!(?:and|then|but|so|as|while)\b)[a-z]', after) and not re.match(
            r'[ \t]+(?:[\w\'-]+[ \t]+){0,3}?(?:%s|%s)\b' % (SAID_VERBS, SPEECH_VERBS), after, re.I):
        return False
    marks = re.escape(''.join(sorted({mark for pair in QUOTES for mark in pair})))
    # The gap is at most 60 characters after a quote mark: the last 64 before this quote are enough to look in.
    gap = re.search(r'[%s]([^%s\n]{1,60})$' % (marks, marks), scene[max(0, match.start() - 64):match.start()])
    if not gap or re.search(NOUNS, gap.group(1), re.I) or re.match(
            r'[\s,]*(?:nobody|no one|no-one|none)\b', gap.group(1), re.I) or re.search(
            r"\b(?:does not|doesn't|did not|didn't|never)\b|没人|没有人|无人|谁也没|没有?(?:说|回|答|应|吭)", gap.group(1), re.I):
        return False
    gap = gap.group(1)
    verbs = '|'.join(map(re.escape, CJK_SPEECH + CJK_STRONG))
    return bool(re.match(r'[ \t]*,?[ \t]*(?:[\w\'-]+[ \t]+){0,3}?(?:%s|%s)\b(?:[ \t-]+(?!(?:and|then|but|while|as|before|after)\b)'
                         r'[\w\'-]+){0,3}?[ \t]*[.,;:]?[ \t]*$' % (SAID_VERBS, SPEECH_VERBS), gap, re.I)
                or re.match(r'[\s，,]*(?:と|って)?[^\s，,。.!?！？：:]{0,6}?(?:%s)[^\s，,。.!?！？：:]{0,3}[。，,：:]?\s*$' % verbs, gap))


def spoken_quotes(scene):
    """(match, words) of each quote spoken_lines counts as speech, in order."""
    lines = []
    other = other_language(scene)
    turkish = bool(re.search('[\u0131\u0130\u015f\u015e\u011f\u011e]', scene))
    for match in QUOTED.finditer(scene):
        words = next(group for group in match.groups() if group is not None).strip()
        before = scene[max(0, match.start() - 40):match.start()]
        after = scene[match.end():match.end() + 12]
        if not plain(words):
            continue
        lead = before.rstrip(' :：,，\u3000')
        if SIGN_SAYS.search(lead):
            continue
        writing = max((m.end() for m in (*WRITING.finditer(lead), *(OTHER_WRITING.finditer(lead) if other else ()),
                                         *(TURKISH_WRITING.finditer(lead) if turkish else ()))), default=-1)
        cues = [len(lead) for verb in CJK_SPEECH if lead.endswith(verb)]
        # A verb a sentence end parts from the quote speaks it only when the quote has its own stop (他大喊。“快跑！”),
        # not a name that follows: “你好，”她说。“海鸥号”停在岸边。
        cues += [lead.rfind(verb) + len(verb) for verb in CJK_STRONG if verb in lead[-6:] and (
            words[-1] in '。！？!?，,…～~' or not re.search('[。！？!?]', lead[lead.rfind(verb) + len(verb):]))]
        cues += [m.start() + 1 for m in EN_SPEECH.finditer(lead)]
        if cues:
            # Whichever cue is nearer the quote decides: 招牌亮着，老板说：“…” is speech.
            speech = max(cues) > writing
        else:
            opens = '[%s]' % ''.join(sorted({a for a, b in QUOTES}))
            verb = re.match(r'[\s,，。.!?！？]*(?:と|って)?\s*(?:[^\s,，。.!?！？]{0,6}?)(?:%s)'
                            % '|'.join(CJK_SPEECH + CJK_STRONG), after)
            # A verb in the next sentence that opens a quote of its own speaks that one, not this name or title:
            # 船名“海鸥号”。他喊道：“起锚！” Chinese speech keeps its full stop inside the quote, a name does not.
            if verb and re.search('[。.!?！？]', verb.group()) and re.match(
                    r'[\s:：,，]*' + opens, scene[match.end() + verb.end():]):
                verb = None
            said = re.match(r'[\s,]*(?:\w+\s+){0,3}(?:says|said|asks|asked|replies|replied|shouts|shouted|'
                            r'whispers|whispered|calls|called|cries|cried)\b', after, re.I)
            # English keeps the full stop inside the quote for speech too ("Hello." Anna says: "Hi there."), so only a
            # quote the same sentence calls a name or title gives way: The book "Moby Dick." Mia says: "Read it." (or said.)
            if said and words[-1] in '.!?' and not said.group().lstrip().startswith(',') and re.match(
                    r'[ \t]*[:.]?[ \t]*' + opens, scene[match.end() + said.end():]) and NAMED.search(before):
                said = None
            speech = (writing < 0 or writing < len(lead) - 8) and bool(verb or said)
            # A sign word in the same clause as the quote, with no speech verb after it, makes the quote writing
            # (une enseigne lumineuse : « … », Ein Schild an der Tür: „…“); a sign word before a sentence end or before
            # the speaker's verb does not (Под вывеской стоит мужчина и говорит: «…»).
            tail = lead[writing:] if writing >= 0 else ''
            near_writing = writing >= 0 and not re.search(r'[.!?…]', tail) and not SPEECH_VERB.search(tail)
            if not speech and not near_writing:
                # Speech verbs of other languages after the quote; English and CJK scenes do not use them, except the
                # few that are English words too (rolls the dice), which count when the scene or the quoted words
                # themselves are in another language ("Volveré mañana", dice la mujer).
                verb = AFTER_SPEECH.match(scene[match.end():match.end() + 40])
                speech = bool(verb) and (verb.group('verb').lower() not in AFTER_SPEECH_ENGLISH or other or
                                         other_language(words) or bool(SPANISH_DICE.match(scene[match.end():])))
            if not speech and other and not near_writing:
                speech = bool(re.search(r'[:：]\s*$', before)) or words[-1] in '.!?…'
            if not speech and re.search(r'[:：]\s*$', before) and words[-1] in '。！？.!?…～~':
                # No verb of speech, but what somebody does, a colon and a whole sentence: 他摇摇头：“再来一盘。”, she shrugs: "Maybe."
                # Things have words on them after a colon too (灯箱：“营业中！”, a cake: "Happy birthday!"): those stay writing.
                clause = re.split('[,，、;；。.!?！？…]', lead)[-1]
                speech = bool(GESTURES.search(clause.rstrip())) and not WRITING.search(clause)
        if not speech and continued(scene, match):
            speech = True
        if speech:
            lines.append((match, words))
    return lines


# English verbs that say the quote right beside them; unlike EN_SPEECH, nothing may come between: asks about "Dune".
SAID_VERBS = (r'says?|said|asks?|asked|repl(?:y|ies|ied)|answers?|answered|shouts?|shouted|yells?|yelled|whispers?|'
              r'whispered|calls? out|called out|cries|cried(?: out)?|screams?|screamed|mutters?|muttered|'
              r'murmurs?|murmured|adds?|added|exclaims?|exclaimed|tells?|told|announces?|announced|begs?|begged|'
              r'pleads?|pleaded|sighs?|sighed|sings?|sang|saying|asking|shouting|yelling|whispering|singing|'
              r'calling out|crying out|muttering|murmuring')


def said_at(scene, match):
    """Whether this quote, which spoken_lines counts as speech, is plainly someone speaking it here.

    spoken_lines may count a name or title as speech, which only keeps its words as written; drawing it as dialogue
    makes a character say it, so only a quote a speaker introduces or answers right beside it is written as dialogue.
    """
    lead = scene[:match.start()].rstrip(' \t\u3000')
    after = scene[match.end():match.end() + 40]
    verbs = '|'.join(map(re.escape, CJK_SPEECH + CJK_STRONG))
    if re.match(r'\s*(?:と|って)\s*(?:%s)' % verbs, after):
        return True  # 「また明日ね」と言う
    if continued(scene, match):
        return True  # "Run," Mia said. "Now."
    if not lead or lead[-1] in '.!?。！？…' or re.search('[%s]$' % ''.join(b for a, b in QUOTES), lead):
        # A quote that starts its sentence is said when its speaker follows in the same sentence: “好的。”老人点头说.
        return bool(re.match(r'[\s,，]*[^\s,，。.!?！？:：]{0,6}?(?:%s)' % verbs, after)
                    or re.match(r'[\s,\u2014\u2013-]*(?:\w+\s+){0,3}?(?:%s|%s)\b' % (SAID_VERBS, SPEECH_VERBS), after, re.I))
    if lead[-1] in ':：,，':
        return True
    # A sign or screen in the same clause is what says it: a shop sign saying "OPEN".
    if re.search(NOUNS, re.split(r'[.!?;。！？；,，]', lead)[-1], re.I):
        return False
    return (any(lead.endswith(verb) for verb in CJK_SPEECH + CJK_STRONG) or
            bool(re.search(r'\b(?:%s|%s)(?:\s+\w+ly|\s+(?:to\s+)?(?:him|her|them|me|us|you)|\s+to\s+(?:the\s+|a\s+|an\s+|his\s+|her\s+)?\w+)?$'
                           % (SAID_VERBS, SPEECH_VERBS), lead, re.I)))


def split_source(text):
    """Description, sound sections and spoken lines, using only the prompt's text."""
    sound = re.search(r'(?m)^[ \t]*overall_soundscape[ \t]*:', text)
    scene, soundscape = (text[:sound.start()], text[sound.start():]) if sound else (text, '')
    tagged = re.findall(r'<(?:d|en|zh|ja|ko|cn)>\s*(.*?)\s*</(?:d|en|zh|ja|ko|cn)>', scene, re.S)
    lines = [line for line in tagged if plain(line)] + spoken_lines(scene)
    return scene, soundscape, list(dict.fromkeys(lines))


def dialogue(text, scene):
    """Turn the user's spoken lines that came back quoted into H3 dialogue, verbatim.

    Matching is by words only, so a changed full stop or added <en> tag still matches;
    the user's own words and punctuation are restored. On-screen text stays quoted.
    """
    lines = spoken_lines(scene) if isinstance(scene, str) else []
    around = scene if isinstance(scene, str) else ''  # a line that does not show its language takes the scene's
    by_words = {plain(line): line for line in lines}
    single = len(set(by_words)) == 1
    def tag(match):
        body = match.group(1).strip()
        return '<d>[%s] %s</d>' % (language(body, around), body)
    # <d>speech</d> without a language, or <en>speech</en>-style tags.
    text = re.sub(r'<d>(?!\s*\[)\s*([^<\n]{1,400}?)\s*</d>', tag, text)
    text = re.sub(r'<(?:en|zh|ja|ko|cn)>\s*([^<\n]{1,400}?)\s*</(?:en|zh|ja|ko|cn)>', tag, text)
    if not by_words:
        return text
    # Speech belongs in the description; the sound sections (last in every mode) only summarise.
    found = re.search(r'(?m)^overall_soundscape:', text)
    body_end = found.start() if found else len(text)
    def match_line(words):
        key = plain(words)
        if key in by_words:
            return by_words[key]
        for other, line in by_words.items():
            if len(key) >= 2 and (key in other or other in key) and min(len(key), len(other)) >= .8 * max(
                    len(key), len(other)):
                return line
        return None
    pieces, position = [], 0
    for match in QUOTED.finditer(text):
        words = next(group for group in match.groups() if group is not None)
        line = match_line(words)
        if line is None:
            continue
        pieces.append(text[position:match.start()])
        if match.start() >= body_end:
            # Sound sections only summarise; keep the words without on-screen quotes.
            pieces.append(line)
        else:
            lead = ''.join(pieces)[-24:]
            speaker = '' if re.search(r'\(S\d+(?:,S\d+)*\)[^()<]{0,16}$', lead) else '(S1) ' if single else ''
            replacement = '%s<d>[%s] %s</d>' % (speaker, language(line, around), line)
            gloss = re.match(r'\s*\([A-Za-z][^()\n]{0,80}\)', text[match.end():])
            if gloss and language(line, around) != 'English':
                # A translation gloss after the line would be read as more speech.
                pieces.append(replacement)
                position = match.end() + gloss.end()
                continue
            pieces.append(replacement)
        position = match.end()
    pieces.append(text[position:])
    text = ''.join(pieces)
    sung, speakers = sung_lines(scene), {}
    if len(by_words) == 1 and not sung and not re.search(r'\(S\d+', text):
        # One speaker in the scene: give the line its stable ID.
        text = re.sub(r'(?<!\) )<d>\[', '(S1) <d>[', text)
    # A line set after the description, among the sound sections, is spoken there by nobody: it goes back with the missing ones.
    at = len(description(text))
    # A line the music sings stays with the music.
    def back(found):
        line = match_line(found.group(2))
        if not line or line in sung:
            return found.group()
        if found.group(1):
            speakers.setdefault(line, found.group(1))
        return ''
    after = SPOKEN_AFTER.sub(back, text[at:])
    if after != text[at:]:
        # A section that held nothing else says so: an empty one is refused.
        text = text[:at] + re.sub(r'(?m)^([ \t]*\w+_\w+:)[ \t.]*$', r'\1 N/A', after.rstrip())
    missing = missing_lines(text, scene)
    if missing:
        # Last resort after the worker's retry: never drop the user's dialogue silently.
        named = by_speaker(text, scene, lines, missing, speakers)
        said = ['%s says: <d>[%s] %s</d>' % (named[line], language(line, around), line) for line in missing]
        shown = description(text)
        rest, shown = text[len(shown):], shown.rstrip()
        # Such a draft mostly tells that someone speaks and leaves out the words: each line goes right after its own sentence,
        # so that a pause between two lines stays between them. Lines with no such sentence left end the description.
        spots = [] if '<d>' in shown else [each.end() for each in SENTENCE.finditer(shown)
                                          if SPEAKS.search(each.group()) and not UNSAID.search(each.group())]
        spots = spots[:len(said)] + [len(shown)] * (len(said) - len(spots))
        for at, line in reversed(list(zip(spots, said))):
            shown = shown[:at] + ' ' + line + shown[at:]
        text = shown + ('\n\n' + rest if rest else '')
    return text


def by_speaker(text, scene, lines, missing, speakers):
    """What each missing line is said by: "The speaker (S1)". Two people of the scene get two numbers and one person keeps theirs, the
    one the text already has where it has one; a line the scene does not plainly give to somebody gets no number."""
    ids = [int(n) for n in re.findall(r'\(S(\d+)', text)]
    if len({plain(line) for line in lines}) == 1:
        return {line: 'The speaker (%s)' % speakers.get(line, 'S%d' % (max(ids) + 1 if ids else 1)) for line in missing}
    from .speakers import people
    who, words = people(scene)
    numbers, unclear = {}, False
    placed = [(found.group(2), found.group(1)) for found in re.finditer(r'\(S(\d+)\)[^()<\n]{0,16}<d>(?:\[[A-Za-z]+\])?\s*([^<\n]{1,400}?)\s*</d>', text)]
    for line, number in placed + [(line, number[1:]) for line, number in speakers.items()]:
        person = who.get(plain(line))
        if person is None:
            unclear = True      # one of the numbers in use, but whose cannot be told
        else:
            numbers.setdefault(person, int(number))
    several, named = len({person for person in who.values() if person is not None}) > 1, {}
    for line in missing:
        person = who.get(plain(line))
        if person is not None and person not in numbers and not unclear:
            numbers[person] = max([*ids, *numbers.values()], default=0) + 1
        number = speakers.get(line) or (person in numbers and 'S%d' % numbers[person])
        named[line] = ((words.get(person) if several else None) or 'The speaker') + (' (%s)' % number if number else '')
    return named


SENTENCE = re.compile(r'[^.!?\n]+[.!?]+(?=\s|$)')
SPEAKS = re.compile(r'\b(?:says?|saying|speaks?|speaking|asks?|asking|repl(?:y|ies|ying)|answers?|answering|shouts?|shouting|yells?|yelling|'
                    r'whispers?|whispering|call(?:s|ing)? out|repeats? (?:the|her|his|their) call|cries out|screams?|mutters?|muttering|'
                    r'murmurs?|murmuring|adds?|exclaims?|announces?)\b', re.I)
UNSAID = re.compile(r"\b(?:not|never|without|nobody|no one|nothing)\b|n[’']t\b", re.I)


TIMED_MARK = re.compile(r'\bAt (\d{2}:\d{2}\.\d{3})')
TAGGED = re.compile(r'<d>(?:\[[A-Za-z]+\])?\s*([^<\n]{1,400}?)\s*</d>')


# With what leads to it ("The man (S1) says:"), never a section's heading.
SPOKEN_AFTER = re.compile(r'\s*(?:(?:(?<=[.!?>\n])|(?<=_soundscape:)|(?<=_music:))(?!\s*\w+_\w+:)[^.!?<>:()\n]{0,80}:?\s*)?'
                          r'(?:\((S\d+)(?:,S\d+)*\)[^()<\n]{0,16})?<d>(?:\[[A-Za-z]+\])?\s*([^<\n]{1,400}?)\s*</d>')
# The music, not a person, has the words: 背景音乐唱着：“…”, a song plays, singing "…". Only where the music itself is what sings: its name
# opens the clause and the verb follows it. Anything else (“他关掉音乐说”, "the music teacher says") is somebody speaking.
MUSIC_SINGS = re.compile(
    r'^(?:这时|此时|忽然|远处|耳边|[^他她它我你们人孩者员师，,]{0,8}(?:里|中|上|的)){0,2}(?:背景|轻柔的?|温柔的?|舒缓的?)?'
    r'(?:音乐|配乐|歌声|歌曲|歌词|主题曲|片尾曲|片头曲|插曲|歌(?=[里中])|[一这那]首[^他她我你，,]{0,5}歌)(?:里|中)?(?:的?(?:女声|男声|童声|合唱))?'
    r'(?:正|在|又|也|还|轻轻|缓缓|慢慢|低低|反复|地|的)*(?:唱(?:着|道|出|到|的是)?|写(?:着|道))$'
    r'|(?:^|\b(?:while|as|and|where) )(?:(?:a|an|the|its|soft|slow|quiet|old|sad|background|theme|closing) )*(?:bgm|music|song|soundtrack|lyrics?|ballad|chorus)'
    r'(?: (?:on|in|over|from) the \w+)?(?: (?:plays?|playing))?,? ?(?:softly |quietly )?(?:sings?|singing|says?|goes?|going)$', re.I)


def sung_lines(scene):
    """The quoted lines of the scene that its music sings."""
    lines = []
    for match, words in spoken_quotes(scene) if isinstance(scene, str) else ():
        clause = re.split(r'[.!?;。！？；\n]', scene[:match.start()].rstrip(' :：,，\u3000'))[-1].strip()
        if MUSIC_SINGS.search(clause) or MUSIC_SINGS.search(re.split('[,，]', clause)[-1].strip()):
            lines.append(words)
    return lines


def description(text):
    """The first section of a rewrite, where speech belongs: all before the sound sections, or all where there are none."""
    found = re.search(r'(?m)^[ \t]*overall_soundscape[ \t]*:', text)
    return text[:found.start()] if found else text


def missing_lines(text, scene):
    """The user's spoken lines that the rewrite's description does not contain: one that stands only after it is missing too."""
    have, heard, sung = plain(description(text)), plain(text), sung_lines(scene)
    lines = spoken_lines(scene)
    if TIMED_MARK.search(scene):
        # A timed scene already wraps its dialogue as <d>[Language] ...</d>; those lines are as fixed as quoted ones.
        lines += [line for line in TAGGED.findall(scene) if plain(line)]
    return [line for line in dict.fromkeys(lines) if plain(line) not in (heard if line in sung else have)]


# A scene that says what was before, or what is said at once: "No," he answers after she asked "Coming?" is not told in the order it is
# spoken in. In the languages a scene is written in most; a word too many only means that the order is not looked at.
UNORDERED = re.compile(
    r'\b(?:before|after|earlier|previously|when|once|because|since|while|as|meanwhile|together|had (?:just )?(?:said|asked)|remember\w*|recall\w*|flashbacks?|at (?:once|the same time)|'
    r'nachdem|bevor|vorher|zuvor|als|wenn|weil|während|gleichzeitig|después|antes|cuando|porque|mientras|après|avant|quand|lorsque|parce|pendant|dopo|prima|quando|perché|mentre|'
    r'depois|enquanto|zanim|przedtem|wcześniej|kiedy|gdy|ponieważ|podczas|sonra|önce|çünkü|iken|setelah|sebelum|ketika|karena|sambil|после|перед|раньше|когда|потому|пока|одновременно)\b'
    r'|之前|以前|之后|之後|以后|以後|刚才|刚刚|刚|剛|回忆|回憶|想起|倒叙|倒敘|插叙|插敘|因为|因為|当|當|同时|同時|一起|齐声|齊聲|前に|さっき|後で|とき|時に|から|전에|후에|아까|때|동시에', re.I)


def moved_lines(text, scene):
    """Whether the rewrite's description has the user's spoken lines in another order: an answer before its question. False too when the
    scene's own words (not what is said in it) may tell them in another order than they are spoken in; a line that is not there is
    missing_lines' part."""
    if UNORDERED.search(QUOTED.sub(' ', scene)):
        return False
    have, sung, at = plain(description(text)), sung_lines(scene), 0
    for line in spoken_lines(scene):
        if line in sung or plain(line) not in have:
            continue
        at = have.find(plain(line), at)
        if at < 0:
            return True
        at += len(plain(line))
    return False


def quotes(text):
    """The quoted words of a text."""
    return [next(group for group in found.groups() if group is not None).strip() for found in QUOTED.finditer(text)]


def lost_words(text, scene):
    """Whether the rewrite's description lacks something the user put in quotes: a spoken line, or writing to be seen."""
    have = plain(description(text))
    return bool(missing_lines(text, scene)) or any(plain(words) not in have for words in quotes(scene) if words not in sung_lines(scene))


def added_words(text, scene):
    """Whether the rewrite's description has a spoken line, or quoted writing, that the user's words do not have."""
    text, have = description(text), plain(scene)
    return any(plain(words) not in have for words in TAGGED.findall(text) + quotes(re.sub(r'<d>.*?</d>', ' ', text, flags=re.S)))


def lost_marks(text, scene):
    """The scene's fixed times (At MM:SS.mmm) that the rewrite dropped or moved out of order."""
    have = iter(TIMED_MARK.findall(text))
    return [mark for mark in TIMED_MARK.findall(scene) if mark not in have]


TIMING_RETRY = ('Your rewrite lost or reordered these fixed times. Keep every sentence that starts with "At MM:SS.mmm" '
                'and every [Shot n] At MM:SS.mmm cut exactly as given, in the same order: ')


DIALOGUE_RETRY = ('Your rewrite left out these spoken lines. Rewrite the whole prompt again in the same format. Write each line once, '
                  'verbatim, as (S1) <d>[Language] ...</d>, inside the first section, in the sentence where that person speaks; what '
                  'happens between two lines (a pause, a look, a movement) stays between them. Write nothing after the sound sections:\n')

CJK_RUN = re.compile('[\u3041-\u3096\u30a1-\u30fa\u30fc\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3]+')
LEFT_WORDS_RETRY = ('Your rewrite left these words of the user untranslated in the English description: %s. Write each in English '
                    '(a name in Latin letters). Keep spoken lines and writing seen in the picture as they are. Return the complete '
                    'prompt in the same required section format.')


MARKED = re.compile("《([^》\n]{1,80})》|〈([^〉\n]{1,80})〉|\u2018([^\u2019\n]{1,80})\u2019|(?<![A-Za-z])'([^'\n]{1,80})'(?![A-Za-z])")


def kept_words(scene):
    """What the user put in quotes or title marks: writing or a name, never a word to translate."""
    held = (next(filter(None, found.groups()), '').strip() for each in (QUOTED, MARKED) for found in each.finditer(scene))
    return [words for words in held if words]


# A name as the definitions in front of a scene give it (agent/cast_mention.expand_cast), and the letters of one that is not Latin.
_TOLD_NAME = re.compile(r'(?<!\S)(?:<Subject \d+> is|setting:|prop:) (.+?)(?=: |\. <(?:Picture|Audio) \d+>)')
_CALLED_TOO = re.compile(r' \(also called ([^()\n]*)\)$')
_OTHER_LETTERS = re.compile('[\u0370-\u1fff\u2e80-\ud7ff\uf900-\ufaff]')
NAMES_RULE = ('\n\nThese are names. Wherever you mention one, write it exactly so, in these letters, also in an English sentence; never '
              'translate it or spell it in Latin letters: %s.')


def told_names(scene):
    """The names the definitions in front of `scene` give its characters, scenes and props, where they are not in Latin letters.
    Translated, a name is no longer the one its definition and its picture go by."""
    front = scene.partition('\n\n')[0]
    told = [name for found in _TOLD_NAME.findall(front) for name in _CALLED_TOO.sub(r', \1', found).split(', ')]
    return list(dict.fromkeys(name for name in told if _OTHER_LETTERS.search(name))) if re.match(r'(?:subject_definitions|setting|prop): ', front) else []


def story(scene):
    """The scene without the definitions in front of it: those say what the pictures of its cards show."""
    front, _, rest = scene.partition('\n\n')
    return rest if rest and re.match(r'(?:subject_definitions|setting|prop): ', front) else scene


def _without(names, text):
    for name in sorted(names, key=len, reverse=True):
        text = text.replace(name, ' ')
    return text


def left_words(text, scene):
    """The words an English rewrite of `scene` left in Chinese, Japanese or Korean ("A宇航员 in a white suit"), each once;
    none for a rewrite in one of those languages. Spoken lines, what the user or the rewrite put in quotes or title marks, and
    writing named right before it (a sign reads 欢迎光临) stay as the user gave them, and so do the names of characters, scenes and props."""
    rest = re.sub(r'<d>.*?</d>', ' ', text, flags=re.S)
    for each in (QUOTED, MARKED):
        rest = each.sub(' ', rest)
    for words in kept_words(scene):
        rest = rest.replace(words, ' ')
    rest = _without(told_names(scene), rest)
    found = list(CJK_RUN.finditer(rest))
    if sum(len(each.group()) for each in found) * 5 > len(re.findall('[A-Za-z]', rest)):
        return []
    return list(dict.fromkeys(each.group() for each in found if not WRITING.search(re.split(r'[.!?\n]', rest[max(0, each.start() - 60):each.start()])[-1])))


FACTS_RETRY = ('Your rewrite changed or left out these facts of the user\'s scene. Write each one exactly so, with the rest as it '
               'is, and return the complete prompt in the same required format: %s.')


def facts_retry(facts):
    return FACTS_RETRY % '; '.join('%s = %s' % (row['word'], row['english']) for row in facts)


def lost_facts(text, scene):
    """The names, numbers and colours of `scene` (names.lost) that its rewrite does not have."""
    return names.lost(_without(told_names(scene), described(scene)), text)


def notes_left(before, after):
    """Whether a correction carries words of the correction itself ("彼岸花 = red spider lilies.") or Chinese the draft had not."""
    return bool(re.search(r'[\u3400-\u9fff]\s*=\s*[A-Za-z]', after)) or not set(CJK_RUN.findall(after)) <= set(CJK_RUN.findall(before))


def lost_writing(before, after, scene):
    """Whether `after` lacks some writing, title or name in the user's language that `before` rightly kept."""
    held = set(CJK_RUN.findall(re.sub(r'<d>.*?</d>', ' ', before, flags=re.S))) - set(left_words(before, scene))
    return not all(words in after for words in held)


def words_corrected(before, after, scene):
    """Whether `after` has fewer untranslated words than `before` and still every writing, title and name it had."""
    return len(left_words(after, scene)) < len(left_words(before, scene)) and not lost_writing(before, after, scene)


TIME_POINT = re.compile(r'\bAt (\d{2}):(\d{2}\.\d{3})')
# A rewritten prompt that keeps time points from an earlier, longer version ("At 00:07.000" in a 5 s video)
# is rejected; one correction turn asks for the same story fitted inside the requested length.
TIMESTAMP_RETRY = ('Your rewrite has time points at or after the end of the %g-second video. Rewrite the whole prompt '
                   'again in the same format with the same story fitted inside %g seconds: every "At MM:SS.mmm" time '
                   'point must be earlier than %g seconds, so move later actions earlier or merge them. Keep every '
                   'other detail and the required section format.\n')


def fit_time_points(text, seconds):
    """The same text with every "At MM:SS.mmm" scaled so the latest one falls at 90% of the video, order kept.

    Used only for a rewrite that was rejected for time points at or after the end of the video and still has
    them after the correction turn; the story and every other word are untouched.
    """
    points = TIME_POINT.findall(text)
    latest = max((int(minutes) * 60 + float(second) for minutes, second in points), default=0.)
    if latest < seconds:
        return text
    def scaled(match):
        milliseconds = round((int(match.group(1)) * 60 + float(match.group(2))) * .9 * seconds / latest * 1000)
        return 'At %02d:%06.3f' % (milliseconds // 60000, milliseconds % 60000 / 1000)
    return TIME_POINT.sub(scaled, text)


def described(scene):
    """The user's scene without its spoken lines and the writing in it: what a rewrite puts into its own words."""
    for line in spoken_lines(scene):
        scene = scene.replace(line, ' ')
    for each in (QUOTED, MARKED):
        scene = each.sub(' ', scene)
    return scene


# The user's own words on what is behind: then the rewrite is left as it is.
BEHIND = re.compile('背景|底色|纯色|純色|白底|黑底|抠像|绿幕|(?i:back(?:ground|drop)|green screen)')
PLACE_RULE = ('\n\nThe reference pictures only show what the subjects look like. If the scene names a place, put them there in detailed_description, tell what '
              'is seen around them there, and have them do what the user asks.')
# A place in an English rewrite: after a preposition and before a pause or a joining word, so that a school uniform, a forest green
# sweater or a sea turtle is none. One that is not here leaves the rewrite as it is.
_PLACE_WORDS = (
    r'streets?|roads?|alleys?|avenue|sidewalk|pavement|crossing|crosswalk|highway|bridge|tunnel|city|town|village|cityscape|skyline|downtown|plaza|market|'
    r'bazaar|mall|shop|store|supermarket|caf[eé]|coffee shop|restaurant|pub|diner|bakery|kitchen|dining (?:room|table)|living room|bedroom|bathroom|room|'
    r'hallway|corridor|attic|basement|garage|balcony|rooftop|house|apartment|building|office|school|classroom|campus|library|museum|gallery|hospital|station|'
    r'airport|subway|bus stop|harbou?r|dock|pier|port|stage|theat(?:er|re)|cinema|studio|gym|stadium|playground|playing field|pool|park|garden|yard|'
    r'courtyard|lawn|meadow|grassland|farm|barn|orchard|vineyard|forest|woods?|jungle|rainforest|bamboo grove|mountains?|hill(?:side)?|slope|cliff|valley|'
    r'canyon|cave|desert|dunes?|snow(?:field)?|glacier|iceberg|beach|shore(?:line)?|coast(?:line)?|sea(?:side)?|ocean|seabed|reef|island|lake|river(?:bank)?|'
    r'stream|pond|waterfall|swamp|castle|palace|temple|church|shrine|pagoda|tower|ruins|great wall|space(?:ship|craft)?|planet|moon|mars|circus|carnival|'
    r'amusement park|zoo|aquarium|greenhouse|laborator(?:y|ies)|lab|factory|warehouse|construction site|campsite|campfire|tent|boat|ship|tokyo|paris|london|'
    r'new york|beijing|shanghai|lanes?|(?:running |race)?track|fields?|platform|promenade|(?:outer )?space|square|bar|path|trail|sofa|couch|bench|bed|stairs|'
    r'staircase|doorway|roof|grass|sand|counter|table|home|sky|clouds|train|car|deck')
PLACES = re.compile(
    r"\b(?:in|on|at|through|along|across|inside|outside|near|beside|by|around|into|onto|down|up|under|beneath|behind|past|over|to|towards?|from|between|amid|among|off|overlooking|surrounded by)\s+"
    r"(?:(?:[a-z'-]+|<[^>]+>),?\s+){0,5}?(?:" + _PLACE_WORDS + r")(?=\s*(?:[.,;:!?)\n<]|$)|\s+(?:and|with|as|while|at|in|on|under|of|is|are|where|that|behind|beside|by|near|during|after|before|full|"
    r"lined|lit|covered|surrounded|filled|to|from|through|looking|holding|towards?|against)\b)|\bunderwater\b", re.I)
# The empty ground a character sheet or a product shot stands on, as a rewrite tells it: never "a white background card" or "a soft background hum".
_EMPTY = (r'(?:(?:plain|solid|simple|clean|blank|empty|neutral|uniform|seamless|flat|smooth|light|dark|pale|soft|off|white|black|gr[ae]y|beige|cream|ivory|tan|pink|blue|'
          r'green|yellow|colou?red|colou?r|studio|minimal|minimalist|single)[\s,-]+(?:and\s+)?)+')
_ENDS = r'(?=\s*(?:[.,;!?)\n]|<Picture|and\b|while\b|as\b|$))'
BACKDROP = re.compile(r',?\s*(?:\b(?:is|are|while)\s+)?(?:\b(?:standing|stands|sitting|sits|set|placed|shown|posed|isolated|depicted|positioned)\s+)?'
                      r'\b(?:on|against|in front of|over|with|and)\s+(?:a|an|the)\s+%sback(?:ground|drop)\b%s' % (_EMPTY, _ENDS), re.I)
_BETWEEN = re.compile(r'(?i)%s,(?=\s)' % BACKDROP.pattern.replace(r',?\s*', r',\s*', 1))       # between two commas
# "The background is a plain, single-color surface.": a sentence of its own goes whole.
BACKDROP_SENTENCE = re.compile(r'(?<=[.!?\]>])[ \t]+The\s+back(?:ground|drop)\s+(?:is|remains|stays)\s+(?:a\s+|an\s+)?(?:%s)?(?:back(?:ground|drop)|surface|ground|wall|colou?r|beige|white|'
                               r'gr[ae]y|cream)(?:,[^.!?\n]*)?[.!?]' % _EMPTY, re.I)
# "He was", "She's", "is now", "is shown", "is slowly": the "standing" after it is the sentence's own verb.
_UNFINISHED = re.compile(r"(?i)(?:\b(?:was|were|be|been|being|is|are|am|not|now|still|also|just|then|shown|seen|depicted|pictured|remains?|keeps?|kept|(?!only\b)[a-z]+ly)"
                         r"|n['\u2019]t|['\u2019](?:s|re|m))$")
_ASIDE = re.compile(r'(<d>.*?</d>|"[^"\n]*"|\u201c[^\u201d\n]*\u201d)', re.S)       # spoken or written words
_SECTION = re.compile(r'(?m)^(?=[a-z_]+:)')


def pictured(value):
    """Whether pictures show what the subjects look like and the user says nothing of what is behind them."""
    return bool(any(row['role'] == 'reference' and row.get('kind', 'image') == 'image' for row in value.get('media') or ())
                and not BEHIND.search(described(value['text'])))


def without_backdrop(text, value):
    """The rewrite without the empty ground of a reference picture, where it puts the subject in some other place as well. With
    no such place that ground is where the subject is. "stands on a light beige background, mouth open" keeps its "stands"."""
    if not pictured(value):
        return text
    def left(match):
        if match.string[:match.start()].endswith(('scene', 'Scene')):       # "The scene is set on ..." says nothing without it
            return match.group()
        # "He is on a white background and waves" says nothing without it; "is standing on ..., smiling" keeps "is standing".
        said = re.match(r'\W*((?:is|are)\b(?:\s+(?:standing|sitting)\b)?)', match.group(), re.I)
        if said and ' ' not in said.group(1).strip():
            return match.group()
        rest = re.match(r'\s+(\w+)', match.string[match.end():])
        # "A crocodile, shown on ..., opens its mouth" needs neither comma, "on a sofa, standing on ..., a lamp beside her" one.
        comma = ',' if match.group().endswith(',') and not (rest and re.fullmatch(r'(?!(?:his|its|this)$)\w+(?:s|ed)|and', rest.group(1), re.I)) else ''
        own = '|standing|sitting' if not match.group().startswith(',') and _UNFINISHED.search(match.string[:match.start()]) else ''
        verb = re.search(r'\b(?:stands|sits%s)\b' % own, match.group(), re.I)
        if said:
            return ' ' + said.group(1) + (',' if match.group().endswith(',') else '')
        return (' ' + verb.group() if verb else '') + comma
    def bare(part):
        return BACKDROP.sub(left, _BETWEEN.sub(left, BACKDROP_SENTENCE.sub('', part)))
    def plain(part):
        return ''.join(piece if _ASIDE.fullmatch(piece) else bare(piece) for piece in _ASIDE.split(part))
    sections = _SECTION.split(text)
    story = ' '.join(_ASIDE.sub(' ', plain(each)) for each in sections if each.startswith(('summary:', 'detailed_description:', 'integrated_multimodal_description:')))
    if not PLACES.search(story):
        return text
    return ''.join(plain(each) if each.startswith(('subject_definitions:', 'summary:', 'detailed_description:', 'integrated_multimodal_description:')) else each
                   for each in sections)


def spoken_marked(scene):
    """The scene with what someone plainly says in it already as <d>[Language] ...</d>: a model told only below which lines to keep
    often writes that a person speaks and leaves out the words. Writing seen in the picture stays in its quotes."""
    if '<d>' in scene:
        return scene                    # a timed scene has them so already
    parts, at, sung = [], 0, sung_lines(scene)
    for match, words in spoken_quotes(scene):
        if said_at(scene, match) and words not in sung:
            parts += [scene[at:match.start()], '<d>[%s] %s</d>' % (language(words, scene), words)]
            at = match.end()
    return ''.join(parts) + scene[at:]


def user_text(value):
    """The user's scene, plus the spoken lines the rewrite must keep verbatim."""
    text = f'User scene to rewrite (preserve every requested action):\n{spoken_marked(value["text"])}'
    lines = spoken_lines(value['text'])
    if lines:
        text += '\n\nSpoken lines to keep verbatim inside <d>[Language] ...</d>:\n' + '\n'.join(
            '- [%s] %s' % (language(line, value['text']), line) for line in lines)
    told = told_names(value['text'])
    return (text + (PLACE_RULE if pictured(value) else '') + names.shown(_without(told, described(value['text'])))
            + (NAMES_RULE % '; '.join(told) if told else ''))


ASK_SYSTEM = """You are a precise visual assistant for video production. The user supplies images
labelled <Image 1>, <Image 2>, etc. in the order given, then a question about them. Answer the
question directly and concretely from what is actually visible: subjects, faces, clothing,
colours, setting, framing, camera angle, lighting, motion cues and any visible text. Say plainly
when something is not visible or cannot be determined from the images; never invent details.
Answer in the language of the question unless it asks for another language."""
ASK_JSON = ('Return only one valid JSON value that answers the question. No markdown fences, '
            'no commentary before or after it.')
ASK_JSON_RETRY = ('Your previous reply was not valid JSON. Return only the corrected JSON value, '
                  'with no markdown fences or commentary.')


def ask_request(value):
    """Questions about images for agents; images are ComfyUI input files."""
    if not isinstance(value, dict) or set(value) - {'questions', 'format', 'max_tokens', 'system', 'mode'}:
        raise ValueError('invalid_request')
    if value.get('mode', 'ask') != 'ask':
        raise ValueError('invalid_request')
    questions = value.get('questions')
    if not isinstance(questions, list) or not 1 <= len(questions) <= 8:
        raise ValueError('invalid_request')
    answer_format = value.get('format', 'text')
    if answer_format not in ('text', 'json'):
        raise ValueError('invalid_request')
    max_tokens = value.get('max_tokens', 600)
    if type(max_tokens) is not int or not 16 <= max_tokens <= 1500:
        raise ValueError('invalid_request')
    system = value.get('system')
    if system is not None and (not isinstance(system, str) or not system.strip() or len(system) > 4000):
        raise ValueError('invalid_prompt')
    rows, total = [], 0
    for question in questions:
        if not isinstance(question, dict) or set(question) - {'text', 'images'}:
            raise ValueError('invalid_request')
        text, images = question.get('text'), question.get('images', [])
        if not isinstance(text, str) or not text.strip() or len(text) > 8000:
            raise ValueError('invalid_prompt')
        if not isinstance(images, list) or len(images) > 16:
            raise ValueError('too_many_images')
        selected = []
        for image in images:
            if (not isinstance(image, dict) or set(image) - {'file', 'label'}
                    or not isinstance(image.get('file'), str) or not image['file']):
                raise ValueError('unsupported_media')
            label = image.get('label')
            if label is not None and (not isinstance(label, str) or len(label) > 80):
                raise ValueError('invalid_request')
            # One line: a label cannot add instructions after its image.
            label = ' '.join(label.split()) if label else ''
            selected.append(dict(file=image['file'], **({'label': label} if label else {})))
        total += len(selected)
        rows.append(dict(text=text, images=selected))
    if total > 24:
        raise ValueError('too_many_images')
    return dict(mode='ask', questions=rows, format=answer_format, max_tokens=max_tokens,
                system=system.strip() if system else None)


def ask_instruction(value):
    system = value.get('system') or ASK_SYSTEM
    return system + ('\n' + ASK_JSON if value['format'] == 'json' else '')


def image_tokens(count):
    """Vision tokens per image, so up to 16 frames fit the input limit."""
    return max(64, min(512, 4800 // max(1, count)))


def parse_json(text):
    """The JSON value in a reply, tolerating fences or a short preface."""
    if not isinstance(text, str):
        raise ValueError('invalid_json')
    text = text.strip()
    if text.startswith('```'):
        lines = text.splitlines()[1:]
        if lines and lines[-1].strip().startswith('```'):
            lines = lines[:-1]
        text = '\n'.join(lines).strip()
    import json
    try:
        return text, json.loads(text)
    except ValueError:
        pass
    starts = [index for index in (text.find('{'), text.find('[')) if index >= 0]
    if starts:
        start = min(starts)
        end = text.rfind('}' if text[start] == '{' else ']')
        if end > start:
            try:
                return text[start:end + 1], json.loads(text[start:end + 1])
            except ValueError:
                pass
    raise ValueError('invalid_json')


# Image prompts -------------------------------------------------------------------------------------------
# The H3 Image expansion prompt as published, plus one rule: the expansion invents no writing of its own
# (taglines, release dates, logos), since every word in the caption is drawn in the picture. The published
# guide asks posters and covers for a title/subtitle/tagline hierarchy; the rule only holds against that
# right before the user's prompt (at the end of the system prompt FreeToken still added them).
IMAGE_RULE = ('This rule overrides the guidance above: add no text the user did not ask for. The only visible text '
              'in the image is the text the input asks for; do not add a tagline, subtitle, release date, logo, '
              'credits, QR code, author name or any other wording, even on a poster, cover or package.')
IMAGE_INPUT = 'input_text: {input text}\noutput_text:'
IMAGE_OUTPUT_TOKENS = 1024


# Each picture model gets the rewriting its own authors publish: MiniMax's caption expansion for H3 Image (its
# edit variant when there are reference pictures), Qwen-Image's prompt polish for Qwen (its edit variant with
# references). The pictures go in as <Picture N> in upload order, as the generation reads them.
# model: reference pictures it takes. MOSS-Image takes none and is rewritten with Qwen-Image's text rewriting (image_style).
IMAGE_MODELS = {'minimax-h3-image': 16, 'qwen-image-2.1-turbo': 5, 'moss-image-sft': 0}
# The published instructions alone are 3.4k-7.7k tokens; 16 pictures at image_tokens(16) add 4.8k more.
IMAGE_INPUT_TOKENS = 14000
PROSE_PICTURE = re.compile(r'(?<![<\w])[Pp]icture (\d{1,2})(?![>\w])')
RATIO = re.compile(r'([1-9]\d{0,3}):([1-9]\d{0,3})')


def image_request(value, prompt, media):
    model = value.get('image_model', 'minimax-h3-image')
    aspect = value.get('aspect', 'adaptive')
    if model not in IMAGE_MODELS or not isinstance(aspect, str) or not (aspect == 'adaptive' or RATIO.fullmatch(aspect)):
        raise ValueError('invalid_request')
    if not isinstance(media, list):
        raise ValueError('unsupported_media')
    if len(media) > IMAGE_MODELS[model]:
        raise ValueError('too_many_images')
    rows = []
    for at, row in enumerate(media):
        # Reference pictures only; number is the N of its <Picture N>, by default its place in the list.
        if (not isinstance(row, dict) or not {'file', 'role'} <= set(row) <= {'file', 'role', 'kind', 'number'} or
                not isinstance(row['file'], str) or row['role'] != 'reference' or row.get('kind', 'image') != 'image' or
                type(row.get('number', 1)) is not int or not 1 <= row.get('number', 1) <= 99):
            raise ValueError('unsupported_media')
        rows.append(dict(file=row['file'], role='reference', kind='image', number=row.get('number', at + 1)))
    if len({row['number'] for row in rows}) != len(rows):
        raise ValueError('unsupported_media')
    return dict(text=prompt, media=rows, mode='image', image_model=model, aspect=aspect)


def image_style(value):
    """Which published rewriting the request uses: h3, h3-edit, qwen-en, qwen-zh or qwen-edit."""
    if value.get('image_model', 'minimax-h3-image') == 'minimax-h3-image':
        return 'h3-edit' if value['media'] else 'h3'
    if value['media']:
        return 'qwen-edit'
    return 'qwen-zh' if any('\u4e00' <= c <= '\u9fff' for c in value['text']) else 'qwen-en'


def image_instruction(value):
    """The system message, and the writing styles after it: what the user message asks for comes later and stands."""
    chosen = skills.framed(value.get('skills'))
    return image_system(value) + ('\n\n' + chosen.rstrip() if chosen else '')


def image_system(value):
    """H3's own; Qwen's rewriting goes in the user message, as its authors send it."""
    style = image_style(value)
    if style == 'h3':
        from .h3_image_prompt import SYSTEM
        return SYSTEM.strip()
    if style == 'h3-edit':
        from .h3_image_edit_prompt import TASK
        return TASK.rstrip()
    # The system messages its two example scripts send with them.
    return ('you are a helpful assistant, you should provide useful answers to users.' if style == 'qwen-edit'
            else 'You are a helpful assistant.')


def image_user_text(value):
    """The text after the pictures (see image_picture_text), with the user's prompt."""
    import json
    style, text = image_style(value), value['text']
    if style == 'h3':
        from .h3_image_prompt import TASK
        return TASK.replace(IMAGE_INPUT, IMAGE_RULE + '\n\n' + IMAGE_INPUT).replace('{input text}', text) + names.shown(described(text))
    if style == 'h3-edit':
        return (IMAGE_RULE + '\n\nUser Editing Instruction (JSON string): ' + json.dumps(text, ensure_ascii=False) +
                '\nUser Aspect Ratio Selection: ' + value.get('aspect', 'adaptive') + names.shown(described(text)))
    from . import qwen_image_prompt as qwen
    system, line = dict(qwen_en=(qwen.SYSTEM_EN, qwen.INPUT_EN), qwen_zh=(qwen.SYSTEM_ZH, qwen.INPUT_ZH),
                        qwen_edit=(qwen.EDIT, qwen.INPUT_EDIT))[style.replace('-', '_')]
    return system + '\n\n' + IMAGE_RULE + line.replace('{input}', text.strip())


def image_picture_text(value, row, ratio):
    """The text part right before a reference picture. ratio is its W:H in lowest terms, or None."""
    if image_style(value) == 'h3-edit':
        return 'Reference Media\n%s\n%s' % (label(row), 'aspect_ratio ' + ratio if ratio else 'aspect_ratio unavailable')
    return label(row)


def image_caption(text, value):
    """The rewritten prompt from the model's reply: H3's JSON, Qwen's edit JSON or Qwen's plain text."""
    return image_caption_added(text, value)[0]


CAPTION_CUT = 1200


def ended_caption(text):
    """A picture prompt the model never stopped writing, ended after a whole sentence within CAPTION_CUT characters; None
    when there is none to keep. A usual one has 600 to 900 characters."""
    import json
    found = re.search(r'"(?:expanded_caption|Rewritten)"\s*:\s*"', text)
    ends = [each.end() for each in re.finditer(r'[.!?。！？](?=\s|[\u3400-\u9fff]|$)', text[found.end():found.end() + CAPTION_CUT])] if found else []
    if not ends:
        return None
    try:
        words = json.loads('"%s"' % text[found.end():found.end() + ends[-1]], strict=False)
    except ValueError:
        return None
    return json.dumps({found.group().split('"')[1]: words}, ensure_ascii=False)


def image_caption_added(text, value):
    """(caption, labels): the rewritten prompt, with one sentence at the end for each <Picture N> of the user's prompt
    it does not write, and the labels added. A one-picture edit is often written about "the image" or "the photo", and
    Qwen's published edit rewriting has fixed sentences with no picture in them (colorizing, restoring)."""
    style = image_style(value)
    if style in ('qwen-en', 'qwen-zh'):
        caption = text
    else:
        try:
            _, answer = parse_json(text)
        except ValueError:
            raise InvalidOutput('json', text, value) from None
        caption = answer.get('Rewritten' if style == 'qwen-edit' else 'expanded_caption') if isinstance(answer, dict) else None
    if style.startswith('qwen') and isinstance(caption, str):
        # Qwen's rewriting writes one line and names pictures in prose ("picture 1"); the generation reads <Picture N>.
        given = {row['number'] for row in value['media']}
        caption = PROSE_PICTURE.sub(lambda m: '<Picture %s>' % m.group(1) if int(m.group(1)) in given else m.group(0),
                                    caption.replace('\n', ' '))
    if not isinstance(caption, str) or not caption.strip():
        return validate_image(caption, value), []
    written = label_forms(caption, value)
    missing = [each for each in dict.fromkeys('<%s %s>' % found for found in LABEL.findall(value['text'])) if each not in written]
    if missing:
        caption = caption.rstrip() + ' ' + ' '.join(ADDED_REFERENCE['reference'] % each for each in missing)
    return validate_image(caption, value), missing


def validate_image(text, value):
    """A caption is plain text that keeps every quoted text and every <Picture N> of the user's prompt verbatim,
    and names no picture it was not given."""
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 20000:
        raise InvalidOutput('type_or_length', text, value)
    text = label_forms(text, value)
    for found in QUOTED.finditer(value['text']):
        words = next(each for each in found.groups() if each is not None).strip()
        if words and words not in text:
            raise InvalidOutput('missing_text', text, value)
    required = required_labels(value)
    for found in LABEL.finditer(text):
        if found.group(0) not in required:
            raise InvalidOutput('picture_index_out_of_range' if found.group(1) == 'Picture'
                                else 'unsupported_audio_video_reference', text, value)
    for each in LABEL.findall(value['text']):
        if '<%s %s>' % each not in text:
            raise InvalidOutput('missing_picture_reference', text, value)
    return text.strip()


ANSWER_KEYS ={'text', 'json', 'tokens', 'seconds', 'error', 'truncated', 'retried'}


def validate_answers(answers, value):
    """Worker output shape for an ask job: one answer per question, in order."""
    if not isinstance(answers, list) or len(answers) != len(value['questions']):
        raise InvalidOutput('answer_count')
    for answer in answers:
        if not isinstance(answer, dict) or set(answer) - ANSWER_KEYS or not isinstance(answer.get('text', ''), str):
            raise InvalidOutput('answer_fields')
        if 'error' not in answer and not answer.get('text', '').strip():
            raise InvalidOutput('answer_empty')
        if 'error' in answer and answer['error'] not in ('invalid_json', 'context_length'):
            raise InvalidOutput('answer_error')
    return answers


# Long videos: one description per part --------------------------------------------------------------------
# Every part of a long video is generated from its own text. Handing each part the whole description makes
# the model play the story from the start again in every part: the opening pause, the first line and the
# first action come back after each seam. Each part instead gets the shared look and sound plus only what
# happens during its own seconds.
#
# The small local model only sorts the events: spoken lines become placeholders it places, and the shared
# description, the sound sections and the words themselves are put back by code, so they cannot drift.
# As many parts as a long video can have (chain_plan.MAX_PARTS; a test keeps them equal). The worker process does
# not import chain_plan, which reads web/chain_rules.js.
SPLIT_MAX_PARTS = 1440
# Asking for no pause, or for everything in progress to keep going, makes the model keep talking past the
# seam with invented words; the plain sentence keeps the picture going without that.
CONTINUE = 'Continuing from the previous moment.'
SPEAKER = re.compile(r'(?:\(S\d+(?:,S\d+)*\)\s*)?<d>(\[[A-Za-z]+\])?\s*([^<\n]{1,400}?)\s*</d>')


def split_request(value):
    if not isinstance(value, dict) or set(value) - {'text', 'seconds', 'mode', 'continued'}:
        raise ValueError('invalid_request')
    text, seconds = value.get('text'), value.get('seconds')
    if type(value.get('continued', False)) is not bool:
        raise ValueError('invalid_request')
    if not isinstance(text, str) or not text.strip() or len(text) > PROMPT_CHARS:
        raise ValueError('invalid_prompt')
    if (not isinstance(seconds, list) or not 2 <= len(seconds) <= SPLIT_MAX_PARTS or
            any(type(s) not in (float, int) or not math.isfinite(s) or not 1 <= s <= 60 for s in seconds)):
        raise ValueError('invalid_duration')
    return dict(mode='split', text=text, seconds=[float(s) for s in seconds],
                continued=value.get('continued', False))


def speech_seconds(words):
    """Rough speaking time: about 2.6 English words or 4.5 CJK characters a second."""
    cjk = len(re.findall(r'[぀-ヿ㐀-鿿가-힯]', words))
    return round(cjk / 4.5 + len(re.findall(r'[A-Za-z0-9À-ɏ]+', words)) / 2.6, 1)


def part_source(text, said=None):
    """(body, sound sections, lines): the description with each spoken line as [L1], [L2], ...

    H3 prompts keep their sound sections apart; they describe the whole video and are repeated as written. A list
    given as said gets, for each line, whether it may be written as dialogue (said_at). A description that asks for no
    music gives every part a score section that says so: the sentence itself would end up in one part only.
    """
    said = [] if said is None else said
    body, sound = text.strip(), ''
    headed = body.startswith('integrated_multimodal_description:')
    told = no_music(body)
    changed = told != body and (headed or not re.search(r'(?m)^[ \t]*\w+_\w+[ \t]*:', body))
    body = told if changed else body
    found = re.search(r'(?m)^overall_soundscape:', body) if headed else None
    if changed and not found:
        found = re.search(r'(?m)^%s$' % re.escape(NOTE), body)
    if found:
        body, sound = body[:found.start()].strip(), body[found.start():].strip()
        body = body[len('integrated_multimodal_description:'):].strip() if headed else body
        body = re.sub(r'^\[Shot 1\]\s*', '', body)
    lines = []
    def tagged(match):
        lines.append(match.group(0))
        said.append(True)
        return '[L%d]' % len(lines)
    body = SPEAKER.sub(tagged, body)
    found = spoken_quotes(body)
    spoken = {words for _, words in found}
    here = {match.start() for match, _ in found}
    def quoted(match):
        words = next(group for group in match.groups() if group is not None).strip()
        if words not in spoken:
            return match.group(0)
        lines.append(match.group(0))
        # The same words can be a sign in one place and spoken in another: each place is judged by itself.
        said.append(match.start() in here and said_at(body, match))
        return '[L%d]' % len(lines)
    if spoken:
        body = QUOTED.sub(quoted, body)
    numbers = [int(n) for n in re.findall(r'\[L(\d+)\]', body)]
    if sorted(numbers) != list(range(1, len(lines) + 1)):
        raise ValueError('invalid_prompt')
    # A quoted line may stand before one that was written as dialogue: they are counted as they stand.
    lines[:], said[:] = [lines[n - 1] for n in numbers], [said[n - 1] for n in numbers]
    count = iter(range(1, len(lines) + 1))
    body = re.sub(r'\[L\d+\]', lambda match: '[L%d]' % next(count), body)
    return body, sound, lines


# A time the person wrote for the whole video, with the cut it may open: "At 00:45.000, ", "At 0:45 ", "[Shot 2] At 00:45.000, ".
# Not a time of day: At 10:30 pm, At 1:30 in the afternoon.
OF_THE_DAY = (r"(?!\s*(?:[ap]\.?m\b|o.clock\b)|\s+(?:(?:in\s+the|on\s+(?:a|an|the)|that|this)\s+(?:\w+\s+)?(?:morning|afternoon|evening|night)\b"
              r"|(?:at|by)\s+(?:night|dawn|dusk|noon|midnight)\b))")
WRITTEN_AT = re.compile(r"(?:(\[Shot \d+\])\s*)?(?<!\w)At (\d{1,3}):([0-5]\d)(?:\.(\d{1,3}))?(?![\d:])(?:s\b)?(?!\s*(?:[-–—~～]|to\b|until\b|and\b)\s*\d{1,3}:\d)" +
                        OF_THE_DAY + r"\s*[:,，]?\s*", re.ASCII)
# Times said inside sentences, in the ways people write them. A stretch: from 0:05 to 0:20, [0:05 - 0:20], 从0:05跑到0:20,
# 0:05から0:20まで. A moment: at 0:50, 在0:50时, or a sentence that opens with one (0:50 she smiles). Others only bound
# something (until 0:20): nothing is placed by them.
_T = r"(?<![\d:])(\d{1,3}):([0-5]\d|60)(?:\.(\d{1,3}))?(?!\d|:\d)(?:\s?(?:s|sec|秒)(?![a-z]))?" + OF_THE_DAY
_OPEN, _SHUT = r"(?:[\[(（【]\s*)?", r"(?:\s*[\])）】])?(?:\s*[:：,，、])?"
_TO = r"(?:\s*(?:-|–|—|~|～|〜|→|到|至|から|부터)\s*|\s+(?:to|until|till|and|bis|à|a|hasta|alle|до)\s+"
STRETCH = re.compile(
    _OPEN + r"(?:\b(?:at|from|between|von|de|desde|dalle|от|с)\s+|[从從在第]\s*)?" + _T + _TO + r"|([^\s\d,，。]{1,6}?)[到至]\s*)" + _T +
    r"(?:\s*(?:まで|까지|之间|之間|期间|期間|秒))?" + _SHUT, re.I)
_WHEN = r"(?:\s*(?:的?时候|的?時候|时|時|处|處|开始|開始|起|に|で|から|에|부터))?"
MOMENT = re.compile(
    r"(?:\b(?:at|um|à|às|alle)\s+)?\b(?:around|about|approximately|roughly)\s+" + _T + _SHUT +
    r"|(?:\b(?:at|um|à|às|alle)\s+|(?:在|於|于|从|從|到了|大约|大約|约|約|第)\s*)" + _T + _WHEN + _SHUT +
    r"|[\[(（【]\s*" + _T + r"\s*[\])）】](?:\s*[:：,，])?|(?<=[,，、;；])\s*" + _T + _WHEN + r"(?:\s*[:：,，、])?|" + _T + _WHEN[:-1] + r"(?:\s*[,，、])?|^\s*" + _T + r"(?:\s*[:：,，、])?", re.I)
BOUND = re.compile(r"(?:,\s*)?(?:\b(?:until|till|by|before|after|since|to|from|bis|hasta)\s+|(?:直到|到|至|从|從)\s*)?" + _T +
                   r"(?:\s*(?:之前|以前|之后|以后|まで|까지))?", re.I)
# The times a shot list is written by, at the start of a line or of a sentence: 0:00-0:15, Shot 2 (0:15-0:30):, 镜头3：0-5秒.
_LABEL = r"(?:\[?(?:(?:shot|scene|part|clip|镜头|鏡頭|分镜|分鏡|场景|場景|カット|シーン|第)\s*)(\d{1,2})\s*(?:镜头?|鏡頭?|场|場|幕|カット)?\]?\s*[:：.、-]?\s*)"
HEADING = re.compile(_LABEL + "?" + _OPEN + "(?:" + _T + _TO + ")" + _T + r"(?:秒)?|" + _T + _WHEN + r")\s*[\])）】]?(?:\s*(?:[:：,，、|]|-(?=\s)|–|—))*\s*", re.I)
PLAIN_SECONDS = re.compile(r"(^|[\[(（【|:：\s])第?(\d{1,3})\s?(?:s|秒)?\s?[-–—~～〜到至]\s?(\d{1,3})\s?(?:s|sec|secs|seconds|秒钟?|秒鐘)(?![a-z])", re.I)
LASTS = re.compile('\ue001(\\d+)-(\\d+)\ue002\\s*')      # from when until when the words of a line last (shot_list)
# What a line of a shot list calls its picture, sound or writing before a colon: no name of somebody who speaks (字幕：, 背景音：,
# Lighting:). Words that also call a speaker stay out (Narrator, 旁白, 台词, Son, Ses, 人声).
FRAMING = re.compile(
    r"((?<!\w)(?:shots?|close-?ups?|views?|angles?|scenes?|camera(?:\s+(?:movement|work|move))?|visuals?|actions?|settings?|location|place|sounds?|audio|"
    r"music|sfx|vfx|bgm|effects?|soundtrack|soundscape|ambien(?:ce|t)|noises?|video|transitions?|dissolve|fade(?:[\s-](?:in|out))?|subtitles?|captions?|"
    r"titles?|text|background|foreground|lighting|lights|mood|atmosphere|tone|style|environment|weather|time|composition|framing|movement|"
    r"pac(?:e|ing)|colou?rs?|details?|description|content|story|plot|opening|ending|intro|outro|props?|costumes?|notes?|"
    r"escena|c[áa]mara|m[úu]sica|sonido|plano|transici[óo]n|subt[íi]tulos?|t[íi]tulo|texto|fondo|cena|c[âa]mera|som|transi[çc][ãa]o|legendas?|fundo|"
    r"sc[èe]ne|cam[ée]ra|musique|gros\s+plan|sous-titres?|titre|texte|d[ée]cor|ambiance|szene|kamera|musik|einstellung|nahaufnahme|totale|"
    r"[üu]bergang|untertitel|titel|hintergrund|сцена|камера|музыка|звук|план|переход|титры|субтитры|текст|фон|музика|перехід|титри|субтитри|тло|"
    r"sahne|m[üu]zik|yak[ıi]n\s+plan|ge[çc]i[şs]|altyaz[ıi]|ba[şs]l[ıi]k|metin|arka\s+plan|adegan|transisi|teks|judul|latar)|"
    r"^景|[远遠全中近空夜日外内內街雪大特]景|镜头|鏡頭|特写|特寫|画面|畫面|场景|場景|动作|動作|音乐|音樂|配乐|配樂|音效|声音|聲音|背景[音声聲]|"
    r"环境[音声聲]|環境[音声聲]|底噪|音轨|音軌|转场|轉場|过渡|過渡|淡入|淡出|叠化|疊化|黑屏|黑场|黑場|切换|切換|字幕|标题|標題|片名|片头|片頭|片尾|"
    r"文字|文案|背景|前景|环境|環境|氛围|氛圍|气氛|氣氛|情绪|情緒|灯光|燈光|光线|光線|光影|色调|色調|色彩|风格|風格|运镜|運鏡|机位|機位|构图|構圖|"
    r"视角|視角|景别|景別|节奏|節奏|特效|效果|内容|內容|剧情|劇情|情节|情節|故事|描述|说明|說明|备注|備註|时间|時間|地点|地點|天气|天氣|服装|服裝|道具|"
    r"开场|開場|开头|開頭|结尾|結尾|结局|結局|尾声|尾聲|表情|细节|細節|"
    r"シーン|カット|カメラ|音楽|効果音|テロップ|場面|転換|장면|카메라|음악|효과음|배경음?|자막|화면|전환)\s*[:：]\s*", re.I)
# "Cut to: a rainy pier." opens a new shot with what stands behind it, as "Cut:" does.
CUT_TO = re.compile(r"^(?:(?:hard\s+|jump\s+|smash\s+)?cuts?\s+(?:back\s+)?to|switch(?:es)?\s+to|corte\s+(?:a|para)|coupe\s+(?:à|sur|vers)|schnitt\s+(?:auf|zu)|"
                    r"镜头切[到至换換]|鏡頭切[到至換]|切[到至入]|切[换換][到至为為]|[转轉][到至])\s*[:：]\s*(?=\S)", re.I)
# Not a time of the video: what a clock or a sign in the picture shows, a scale, a lead.
NOT_ITS_TIME = re.compile(
    r"(?:\b(?:reads?|reading|shows?|showing|displays?|displaying|(?:clock|timer|watch|stopwatch|countdown)\s+(?:is\s+)?at)\b|写着|寫著|显示|顯示|指向|指着)"
    r"[^,.;!?，。；！？]{0,40}?\d{1,3}:[0-5]\d(?:\s*[-–—~到至]\s*\d{1,3}:[0-5]\d)?"
    r"|(?:\bat\s+)?\b(?:an?\s+)?\d{1,3}:[0-5]\d\s*(?:scale|ratio|lead|score|win|victory|的?比例|的?比分|领先|領先)", re.I)
HIDDEN = '\ue000'       # stands for the colon of such a time while the others are looked for
SHOT_HEAD = re.compile(r"\s*(?:\[Shot (\d+)\]|\bShot (\d+)\s*[:：.]?\s*(?=[\[(（【\d]))\s*")
_ANY = re.compile(_T)
SHOT_TIME = re.compile(r'\s*(?:\[[^\[\]\n]{1,16}\]\s*)?(?:[\[(（【]\s*)?(?=\d{1,3}:\d)')
# What the page writes in front of a prompt that names characters: every part needs it (web/cast_mention.js expandCast).
# They are one line. Those of an older video end with their last sentence: a description could hold line breaks.
DEFINED = re.compile(r'(?:[^\n]{0,400}?\s)?(?:subject_definitions|setting|prop): '
                     r'(?:(?:(?!\n[a-z]+(?:_[a-z]+)*:)[\s\S]){0,20000}?(?:<Picture \d+> shows? (?:its appearance|the (?:place|object))|<Audio \d+> is its voice)\.[ \t]*\n\n|[^\n]*\n\n)')
# Sections besides the description and the sound: such a prompt retells its story in several places, and the model sorts it.
OTHER_SECTIONS = re.compile(r'(?m)^(?!subject_definitions:|overall_soundscape:|non_diegetic_music:|setting:|prop:)'
                            r'[a-z]+(?:_[a-z]+)*:')
# The least time a sentence without a time of its own is given at the start of a part, before that part's first written time.
ROOM_SECONDS = 2.


@lru_cache(maxsize=1)
def cut_words():
    from ..i18n import all_keywords
    return tuple(all_keywords('cut'))  # the server does not know which language wrote the text


# A line that goes on after its quoted words is no "Name: words" line.
QUOTE_THEN_MORE = re.compile(r'^[^:：]{1,14}[:：]\s*(?:%s)\s*[^\s.。!！?？]' % QUOTED.pattern.replace('(', '(?:'))


def shot_list(text, told_by_length=False):
    """A shot list as time lines: each entry on one line that begins with its time, whatever stood around that (a label, brackets,
    a colon, a bullet, a table) and with the lines written under it. `told_by_length`: the times were counted by shot_lengths."""
    text = PLAIN_SECONDS.sub(lambda m: '%s%d:%02d-%d:%02d' % (m.group(1), *divmod(int(m.group(2)), 60), *divmod(int(m.group(3)), 60))
                             if int(m.group(2)) < int(m.group(3)) else m.group(0), text)
    raw, rows = re.split(r'\r\n|\r|\n', text), []
    for number, line in enumerate(raw):
        if re.fullmatch(r'\s*\|?[\s|:-]*-{3}[\s|:-]*', line) or line.strip().startswith('|') and number + 1 < len(raw) and re.fullmatch(
                r'\s*\|[\s|:-]*-{3}[\s|:-]*', raw[number + 1]):
            continue        # the rule of a table, and the names of its columns
        line = re.sub(r'^\s*(?:[-*•·>]\s+|#+\s+|\|\s*)+', '', line).replace('**', '').strip()
        if line.endswith('|'):
            line = re.sub(r'\s*\|\s*', ' | ', line[:-1]).strip()
        # An entry may follow another on the same line.
        rows += [each.strip() for each in re.split(r'(?<=[.!?。！？;；])\s*(?=%s)' % re.sub(r'\((?!\?)', '(?:', HEADING.pattern), line, flags=re.I) if each]
    entries, first = [], []
    for row in rows:
        found = HEADING.match(row)
        if not found or not row[found.end():].strip() and not (entries or found.group(1) or found.group(2)):
            row = timed_prompt.LOOSE.sub('', row).strip()       # a time nobody can read (0:75)
            if row:
                (entries[-1][3] if entries else first).append(row)
            continue
        label, a, b, c, d, e, f, g, h, i = found.groups()
        begin = timed_ms(a or g, b or h, c or i)
        entries.append([begin, timed_ms(d, e, f) if d else None, bool(label and int(label) > 1), [row[found.end():].strip()]])
    told = []
    for begin, over, cuts, words in entries:
        words = [each for each in words if each]
        speech = re.compile(r'(?:%s)[ \t　]*[:：]' % '|'.join(map(re.escape, cut_words())), re.I)
        cut_to = words and CUT_TO.match(words[0])
        if cut_to:
            cuts, words[0] = True, words[0][cut_to.end():]
        words = [FRAMING.sub(r'\1，' if wide(each) else r'\1, ', each, count=1) if FRAMING.match(each) or len(each.split(':')[0].split('：')[0]) < 13 and
                 FRAMING.search(each[:16]) else each for each in words]
        if not words:
            continue
        spoken = timed_prompt.SPEECH.match(words[0]) and not timed_prompt.NAME_BREAK.search(timed_prompt.SPEECH.match(words[0]).group(1))
        if spoken and told_by_length and (QUOTE_THEN_MORE.search(words[0]) or spoken_quotes(words[0])):
            spoken = False      # she asks: "Here?" He nods.
        lead, rest = words[0].replace(' | ', ', '), ' '.join(timed_prompt.sentence(each.replace(' | ', ', ')) for each in words[1:])
        lasts = ('\ue001%06d-%06d\ue002' if told_by_length else '\ue001%d-%d\ue002') % (begin, over) if over and over > begin and not spoken and not speech.match(lead) else ''
        told.append((begin, 'Cut: ' if cuts and begin and not spoken and not speech.match(lead) else '', lasts, lead, rest, bool(spoken)))
    if not told:
        return None
    lines = [timed_prompt.sentence(each) for each in first]
    for begin, cuts, lasts, lead, rest, spoken in told:
        time = '%d:%02d.%03d ' % (begin // 60000, begin // 1000 % 60, begin % 1000)
        if spoken:      # what stands under a spoken line is seen while it is said
            lines += [time + lead] + ([time + rest] if rest else [])
        else:
            lines.append(time + cuts + lasts + (timed_prompt.sentence(lead) + ' ' + rest if rest else lead))
    return '\n'.join(lines)


def timed_ms(minutes, seconds, fraction=None):
    return (int(minutes) * 60 + int(seconds)) * 1000 + int((fraction or '').ljust(3, '0'))


def before_the_list(text, told_by_length=False):
    """What is written before a list of times that starts at 0:00, or ''."""
    listed = None if timed_prompt.WRITTEN.search(text) else shot_list(text, told_by_length)
    lines = (listed or '').split('\n')
    first = next((number for number, line in enumerate(lines) if timed_prompt.LOOSE.match(line)), 0)
    return ' '.join(map(timed_prompt.sentence, lines[:first])) if first and re.match(r'0+:00(?:\.0+)?\s', lines[first]) else ''


def timed_notation(text, told_by_length=False):
    """(text, whether it had time lines): lines such as "0:45 Lin: Hello." as "At 00:45.000, ..." of the whole video. What is
    written under such a line belongs to it, and so does a line whose time cannot be read: its words stay."""
    if timed_prompt.WRITTEN.search(text):
        return text, False
    listed = shot_list(hide_other_times(text), told_by_length)
    if listed is None:
        return text, False
    kept = []
    for line in listed.split('\n'):
        words = timed_prompt.LOOSE.sub('', line).strip() if timed_prompt.LOOSE.match(line) and not timed_prompt.TIME.match(line) else line
        if words != line and kept:
            kept[-1] = timed_prompt.sentence(kept[-1]) + ' ' + words
        elif words:
            kept.append(words)
    lines = [line for line in kept if not timed_prompt.parse(line, cut_words())[2]]     # a cut with nothing after it
    return timed_prompt.convert('\n'.join(lines), 10 ** 6, cut_words=cut_words())['text'], True


def hide_other_times(text, end=None):
    hide = lambda match: re.sub(r'(?<=\d):(?=\d)', HIDDEN, match.group(0))
    rows = text.split('\n')
    shapes = timed_prompt.shape_lines(rows)
    text = '\n'.join(re.sub(r'(?<=\d):(?=\d)', HIDDEN, row, count=1) if index in shapes else row for index, row in enumerate(rows))
    text = NOT_ITS_TIME.sub(hide, QUOTED.sub(hide, text))
    # Far past the end of the video it is the time of day (a bus leaves at 8:30).
    return text if end is None else _ANY.sub(lambda match: hide(match) if timed_ms(*match.groups()) >= 2 * end else match.group(0), text)


def without_times(sentence):
    """A sentence without the times of the whole video said in it."""
    if not re.search(r'\d:\d', sentence):
        return sentence
    return tidy(BOUND.sub(' ', MOMENT.sub(' ', STRETCH.sub(lambda match: ' ' + between(match), sentence))))


def between(match):
    """What a stretch had between its two times, with the comma after it: 从0:05跑到0:20，她笑 is 跑，她笑."""
    words = match.group(4) or ''
    return words + '，' if words and match.group(0)[-1] in ',，、' else words


def timeless(body, lines=(), end=None):
    """The description without the times of the whole video: they are not times of a part, and a model that sees them copies
    them into one."""
    body = hide_other_times(body, end)
    if re.search(r'\d:\d', body):
        body = re.sub('\0(\\w?)', lambda match: match.group(1).upper(), WRITTEN_AT.sub('\0', body))
        kept = [without_times(SHOT_HEAD.sub('', sentence)) if re.search(r'\d:\d', sentence) else sentence for sentence in sentences(body, lines)]
        body = ('' if wide(body) else ' ').join(filter(None, kept))
    return body.replace(HIDDEN, ':')


def defined_apart(text):
    """(what the page writes in front of a prompt that names characters, the description). Every part needs the first."""
    found = DEFINED.match(text)
    at = found.end() if found else 0
    words = re.compile(r'[^\n]{1,400}?\s(?=integrated_multimodal_description:)').match(text, at)    # a LoRA's, before an enhanced prompt
    at = words.end() if words else at
    return text[:at], text[at:]


def tidy(words):
    """A sentence some words were taken out of."""
    words = re.sub(r'\s+([,.;:!?，。；：！？])', r'\1', ' '.join(words.split()))
    words = re.sub(r'([,，])(?=[.。!！?？,，])', '', words).lstrip(' ,，;；')
    words = re.sub('(?<=[\u3040-\u30ff\u3400-\u9fff]) (?=[\u3040-\u30ff\u3400-\u9fff])', '', words)
    return words[:1].upper() + words[1:]


def moments(sentence, timed=False):
    """The sentence in pieces that each say one time: He sits at 0:10 and stands up at 0:40. `timed`: a time stands in front of
    it already."""
    pieces, begin, taken = [], 0, [match for match in STRETCH.finditer(sentence)]
    taken += [match for match in MOMENT.finditer(sentence) if not any(match.start() < each.end() and each.start() < match.end() for each in taken)]
    taken.sort(key=lambda match: match.start())
    if timed and taken and taken[0].start():
        taken.insert(0, re.match('', sentence))
    for before, match in zip(taken, taken[1:]):
        joints = list(re.finditer(r'[,，;；、]\s*(?:and\s+|then\s+)*|\s(?:and|then|while)\s+(?:then\s+)?', sentence[before.end():match.start()]))
        if before.group(0).rstrip()[-1:] in tuple(',，、') and not joints and not sentence[before.end():match.start()].strip():
            continue
        if joints:
            joint = joints[-1]
            pieces.append(sentence[begin:before.end() + joint.start()])
            begin = before.end() + joint.end()
        elif before.end() and sentence[before.end() - 1] in ',，、' or re.match(r'\s*(?:[\d\[(（【])', match.group(0)) and sentence[before.end():match.start()].strip():
            pieces.append(sentence[begin:match.start()])
            begin = match.start()
    return [timed_prompt.sentence(piece.strip()) for piece in pieces] + [sentence[begin:].strip()] if pieces else [sentence]


def told_times(at, cut, words, lines, end):
    """[[time, whether it cuts, words, when it is over or None]] of what is written after one time, by the times said inside
    its sentences (He waves at 00:50. From 0:05 to 0:20 he runs.)."""
    found, rest, listed, headed = [[at, cut, [], None]], None, False, False
    for sentence in [piece for number, whole in enumerate(sentences(words, lines))
                     for piece in ([whole] if LASTS.search(whole) else moments(whole, at is not None and not number))]:
        lasts = LASTS.search(sentence)
        if lasts:       # an entry of a shot list: all that is written in it belongs to it
            found.append([int(lasts.group(1)), False, [], int(lasts.group(2))])
            sentence, listed = LASTS.sub('', sentence), True
        head = SHOT_HEAD.match(sentence)
        cuts = bool(head and int(head.group(1) or head.group(2)) > 1)
        sentence = sentence[head.end():] if head else sentence
        match, begin, over = STRETCH.search(sentence), None, None
        if match:
            begin, over = timed_ms(*match.group(1, 2, 3)), timed_ms(*match.group(5, 6, 7))
            left = sentence[:match.start()] + ' ' + between(match) + sentence[match.end():]
        if not match or over <= begin or begin >= end:
            match, over = MOMENT.search(sentence), None
            if match:
                groups = match.groups()
                begin = timed_ms(*next(groups[index:index + 3] for index in range(0, len(groups), 3) if groups[index]))
                left = sentence[:match.start()] + ' ' + sentence[match.end():]
        if match:
            found.append([begin, cuts, [without_times(tidy(left))], over])
            rest, listed = over, False
            # [Shot 2] (0:05-0:12) A close-up. He sits down: a stretch in front of a shot is that of the whole shot, not
            # of its first sentence. (From 0:05 to 0:12 he runs. He sits down: the second one comes after it.)
            headed = over is not None and bool(SHOT_TIME.match(sentence)) and match.start() <= SHOT_TIME.match(sentence).end()
            continue
        if not listed and (rest is not None and not headed or cuts):
            found.append([rest if rest is not None else found[-1][0], cuts, [], None])      # told once that is over
            rest, headed = None, False
        found[-1][2].append(without_times(sentence))
    result, owed = [], False
    for time, cuts, told, over in found:
        told = ' '.join(filter(None, told))
        owed = owed or cuts
        if told:
            result.append([time, owed, told, over])
            owed = False
    return result


def spoken_seconds(line):
    """How long a line of part_source takes to say, in any language that puts spaces between its words."""
    words = re.sub(r'\(S\d+(?:,S\d+)*\)|</?d>|\[[A-Za-z]+\]', ' ', line)
    wide_ones = '\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af'
    return max(1., len(re.findall('[%s]' % wide_ones, words)) / 4.5 + len(re.findall(r'[^\W_%s]+' % wide_ones, words)) / 2.6)


def cut_line(words, fits):
    """Spoken words in runs that fit: cut after a sentence, else a comma, else a word. None is lost."""
    units = [words]
    for cut in (r'.+?(?:[.!?…]+(?=\s)|[。！？…]+|$)\s*', r'.+?(?:[,;:](?=\s)|[，、；：]|$)\s*',
                r'[\u3040-\u30ff\u3400-\u9fff]|\S+?(?=[\s\u3040-\u30ff\u3400-\u9fff]|$)\s*|\s+'):
        units = [part for unit in units for part in ([unit] if fits(unit) else re.findall(cut, unit, re.S))]
    runs = ['']
    for unit in units:
        if runs[-1].strip() and not fits(runs[-1] + unit):
            runs.append('')
        runs[-1] += unit
    return [run.strip() for run in runs]


def readable_lines(text):
    """Dialogue too long for SPEAKER to read as one line, as several: its tag is never cut in two."""
    def several(match):
        name, tag, words = match.groups()
        runs = cut_line(words, lambda run: len(run) <= 400)
        again = ' %s goes on saying: ' % name.strip() if name else ' '
        return (name + ' begins saying: ' if name else '') + again.join('<d>%s%s</d>' % (tag or '', run) for run in runs)
    return re.sub(r'(?:([^\n:.,，。]{1,14}\(S\d+\)) begins saying: )?<d>(\[[A-Za-z]+\]\s*)?((?!\[[A-Za-z]+\])[^<\n]{401,}?)\s*</d>', several, text)


def shorter_lines(piece, lines, said, limit):
    """The piece, or several when its spoken line takes longer than a part."""
    marks = [int(n) for n in re.findall(r'\[L(\d+)\]', piece)]
    if len(marks) != 1 or not said[marks[0] - 1] or spoken_seconds(lines[marks[0] - 1]) <= limit:
        return [piece]
    line = lines[marks[0] - 1]
    found = SPEAKER.fullmatch(line)
    start, stop = found.span(2) if found else (1, len(line) - 1)
    head, tail = piece.split('[L%d]' % marks[0])
    again = (clauses(head) or [''])[-1].replace('begins saying', 'goes on saying')
    pieces = []
    for words in cut_line(line[start:stop], lambda run: spoken_seconds(run) <= limit):
        lines.append(line[:start] + words + line[stop:])
        said.append(True)
        pieces.append('%s[L%d]' % ((again + ' ' if again else '') if pieces else head, len(lines)))
    pieces[-1] += tail
    return pieces


# Times said in words (At 20 seconds, 第20秒, in the last ten seconds, 最后十秒), Chinese and English. They are turned into the
# notation above before the parts are shared out. A time read wrongly is worse than one not read: each form has its place in the
# sentence, and what may as well be a length, a record or a countdown is left alone.
_ONES = 'one|two|three|four|five|six|seven|eight|nine'
ENGLISH_NUMBERS = {word: number for number, word in enumerate(
    'zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split())}
ENGLISH_NUMBERS.update({word: 10 * number for number, word in enumerate('twenty thirty forty fifty sixty seventy eighty ninety'.split(), 2)})
CHINESE_NUMBERS = dict(zip('零〇一二两兩三四五六七八九', (0, 0, 1, 2, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
_N = (r"(?:\d{1,3}|(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:[ -](?:%s))?|(?:%s)(?!teen)|"
      r"ten|eleven|twelve|(?:thir|four|fif|six|seven|eigh|nine)teen)" % (_ONES, _ONES))
_S, _MIN = (r"[\s-]{0,2}(?:seconds?|secs?|s(?=\s*(?:[^\w\s]|$)|\s+(?:(?:the|an?|he|she|they|it|we|his|her|on|onwards?|into|in|and|to|until|till)\b|(?-i:[A-Z]))))"
             r"(?![\w'’])", r"[\s-]{0,2}(?:minutes?|mins?)(?![a-z'’])")
_D = (r"(?<![\w.:])(?:(?:half\s+a|a\s+half|half)[\s-]minute(?![\w'’])|(?:" + _N + "|an?)" + _MIN + r"(?:\s+and\s+a\s+half(?!\s+\w)|,?\s{0,2}(?:and\s+)?" + _N + _S +
      r")?|\d{1,2}\s?m\s?\d{1,2}\s?s(?!\w)|" + _N + _S + ")")
_ZN = r"(?:\d{1,3}|[零〇一二两兩三四五六七八九十]{1,4})"
_ZS = _ZN + r"\s?秒(?:[钟鐘](?![声聲响響表楼樓摆擺])|(?![钟鐘](?![声聲响響表楼樓摆擺])))"
_ZD = r"(?<![\d.])(?:半分[钟鐘]|" + _ZN + r"\s?分(?:[钟鐘]?半(?:[钟鐘]|(?![钟鐘]))|[钟鐘]?\s?" + _ZS + r"|[钟鐘])|" + _ZS + ")"
_ZAT = r"(?<![\d.])(?![一二两兩]\s?秒)(?:" + _ZN + r"\s?分[钟鐘]?\s?)?" + _ZS       # 第一分钟 is a stretch, not a moment
_VIDEO = r"(?:the|this)\s+(?:whole\s+)?(?:video|clip|film|movie)\b"
_ZVIDEO = r"(?:整[个段]|整[個段])?(?:视频|視頻|影片|短片|片子|全片)"
_NOT_OF = r"(?:\s+(?:of|into)\s+" + _VIDEO + r"|(?!\s+(?:of|into|after|since|before|when|is|are|was|were)\b))"
_PICTURE = r"\s+(?:an?|the)\s+(?:[\w-]+\s+){0,3}(?:shot|view|close-up|closeup|image|picture|scene|title)\b"
_ZWHEN = r"(?:\s?(?:的?[时時]候|[时時](?![间間长長限差段])|[处處](?![理于於])))"
_ZEND = "一?直?[到至](?:最[后後]|[结結]束|[结結]尾)"
_ZNOT = r"(?!\s?(?:的|[钟鐘]|前|之前|以前|[内內里裡]|之[内內]|以[内內]|多|[到至~～–—-]))"
# (what it says, where it may stand, pattern). A moment, a stretch, how long the opening or the ending is, a time counted from
# another one, a time only by its place among others, and the opening or the ending without a number.
SAID_TIMES = [(kind, place, re.compile(pattern, re.I)) for kind, place, pattern in (
    ('moment', 'any', r"(?<!\w)(?:(?:at|from)(?:\s+(?:about|around|roughly|exactly))?|around|about)\s+(?:the\s+)?(?P<a>" + _D +
     r")(?:[\s-]{1,2}mark\b)(?:\s+(?:on|onwards?)\b)?" + _NOT_OF),
    ('moment', 'any', r"(?<!\w)at\s+(?:(?:about|around|roughly|exactly)\s+)?(?P<a>" + _D + r")(?:\s+into\s+" + _VIDEO + r"|\s+in(?=\s*[,:;.]))?"
     r"(?!\s*(?:-|–|—)\s*\d|\s*[-–]?\s*(?:per|each|every|a\s+(?:time|piece|lap|turn|go|shot|day)|apart|intervals?|or|of|in|into|long|late|early|ago|old|before|past|to|till|until|left|flat|remaining|later|after|mark|"
     r"record|pace|speed|most|least|sharp|timers?|behind|ahead)\b|\s+and\s+(?:\d|" + _N + r")\b)"),
    ('moment', 'any', r"(?<!\w)(?:at|from)\s+second\s+(?P<a>\d{1,3})(?![\d.:]|\s*(?:-|–|to|until)\s*\d)(?:\s+(?:on|onwards?)\b)?"),
    ('moment', 'any', r"(?<!\w)from\s+(?P<a>" + _D + r")\s+(?:on|onwards?|(?:to|until|till)\s+the\s+(?:very\s+)?end)\b"),
    ('moment', 'any', r"(?:(?:about|around|just|some)\s+)?(?P<a>" + _D + r")\s+into\s+" + _VIDEO),
    ('moment', 'sentence', r"(?:(?:about|around|just|some)\s+)?(?P<a>" + _D + r")\s+in(?=\s*[,:;]|\s+(?:he|she|they|we|it|someone)\b)"),
    ('moment', 'sentence', r"after\s+the\s+first\s+(?P<a>" + _D + r")" + _NOT_OF),
    ('stretch', 'clause', r"from\s+(?P<a>" + _D + "|" + _N + r"(?!\s*(?:am|pm|o.clock)\b))\s*(?:-|–|—|\bto\b|\buntil\b|\btill\b)\s*(?P<b>" + _D + ")" +
     _NOT_OF),
    ('stretch', 'sentence', r"between\s+(?P<a>" + _D + "|" + _N + r")\s+and\s+(?P<b>" + _D + ")" + _NOT_OF + r"(?!\s+(?:pass(?:es)?|go|elapse|later)\b)"),
    ('stretch', 'any', r"(?<!\w)(?:from|between)\s+seconds?\s+(?P<a>\d{1,3})\s*(?:-|–|—|\bto\b|\buntil\b|\band\b)\s*(?:second\s+)?(?P<b>\d{1,3})(?![\d.:])"),
    ('stretch listed', 'sentence', r"(?P<a>\d{1,3})\s?(?:-|–|—|~|\bto\b)\s?(?P<b>\d{1,3}" + _S + r")(?=\s*[:,])"),
    ('first', 'clause', r"(?:for|in|during|over|throughout)\s+the\s+(?:very\s+)?(?:first|opening)\s+(?P<a>" + _D + r"|half[\s-]minute(?![\w'’]))" + _NOT_OF),
    ('first here', 'sentence', r"the\s+(?:very\s+)?(?:first|opening)\s+(?P<a>" + _D + r")(?:\s+of\s+" + _VIDEO +
     r")?(?=\s*:|\s+(?:only\s+)?(?:shows?|should)\b)"),
    ('last', 'clause', r"(?:for|in|during|over|throughout)\s+the\s+(?:very\s+)?(?:last|final|closing)\s+(?P<a>" + _D + r"|half[\s-]minute(?![\w'’]))" + _NOT_OF +
     r"(?!\s*,?\s+(?:\w+\s+){1,3}(?:has|have|had)\b|\s*,?\s+\w+['’](?:ve|d)\b)"),
    ('last here', 'sentence', r"the\s+(?:very\s+)?(?:last|final|closing)\s+(?P<a>" + _D + r")(?:\s+of\s+" + _VIDEO +
     r")?(?=\s*:|\s+(?:only\s+)?(?:shows?|should)\b)"),
    ('after', 'sentence', r"after\s+(?:(?:about|around)\s+)?(?!an?\s+min(?:utes?)?\b(?!\s+and\b|,?\s+" + _N + r"))(?P<a>" + _D +
     r")(?!\s*(?:-|–)|\s+(?:of|or|with|without|in|into|on|at|long|spent|and)\b)"),
    ('later', 'sentence', r"after\s+another\s+(?P<a>" + _D + r")(?!\s+(?:of|or|with|without|in|on|at|long|spent|and)\b)"),
    ('later', 'sentence', r"(?:(?:about|around|just|some)\s+)?(?!an?\s)(?P<a>" + _D + r")\s+later\b"),
    ('listed', 'sentence', r"(?P<a>" + _D + r")(?=\s*[:,])"),
    ('start', 'sentence', r"(?:right\s+)?(?:at\s+the\s+(?:very\s+)?(?:start|beginning)|in\s+the\s+beginning)(?:\s+of\s+" + _VIDEO +
     r"|(?!\s+(?:of|line|lines|gate|gates|point|block|blocks|and|or)\b))"),
    ('start here', 'sentence', _VIDEO + r"\s+(?:opens|starts|begins)\s+(?:with|on|in)\b|(?:we|it)\s+(?:opens?|starts?|begins?)\s+(?:with|on)" + _PICTURE),
    ('end here', 'sentence', r"(?:(?:only|right|just)\s+)?at\s+the\s+(?:very\s+end(?:\s+of\s+" + _VIDEO + r"|(?!\s+of\b))|end\s+of\s+" + _VIDEO + ")|" +
     _VIDEO + r"\s+(?:ends|closes|finishes)\s+(?:with|on|in)\b|we\s+end\s+(?:with|on)\b|it\s+(?:ends|closes)\s+(?:with|on)" + _PICTURE),
    ('finally here', 'sentence', r"(?:finally|lastly)(?=\s*,|\s+(?:(?:he|she|they|we|it|the|an?|both|everyone|everybody|all)\b|<|(?-i:[A-Z])))|(?:at|in)\s+the\s+end\b(?!\s+of\b)|(?:finally|at\s+the\s+end)\s*,?\s+" + _VIDEO + r"\s+ends\b"),
    ('moment', 'any', r"(?:(?:就?在|大?[约約]|大概|等到|到了?|[当當])\s?){0,2}第\s?(?P<a>" + _ZAT + ")(?:" + _ZWHEN + r"|左右|[开開]始(?=[，,])|之?[后後](?!的))?" + _ZNOT + r"(?!\s?就[能会會可])"),
    ('moment', 'any', r"[从從]第\s?(?P<a>" + _ZAT + r")(?:\s?(?:[开開]始|起|往[后後]|以[后後]|" + _ZEND + r"))?" + _ZNOT),
    ('moment', 'clause', r"[从從]\s?(?P<a>" + _ZD + r")\s?(?:[开開]始|起|往[后後]|" + _ZEND + ")"),
    ('moment', 'clause', r"(?:(?:就?在|大?[约約]|大概|等到|到了?|[当當])\s?){0,2}(?P<a>" + _ZD + r")(?:左右)?" + _ZWHEN),
    ('moment', 'clause', r"(?:在|到了?|等到)\s?(?P<a>" + _ZD + r")(?:左右)?(?=\s?[，,：:])"),
    ('stretch', 'any', r"[从從]?第\s?(?P<a>" + _ZAT + r")(?P<verb>[^\s\d,，。！？!?到至第的]{0,4})\s?[到至~～–—-]\s?第?\s?(?P<b>" + _ZAT +
     r")(?:之?[间間]|期[间間]|[这這]段[时時][间間]|" + _ZWHEN + ")?" + _ZNOT),
    ('stretch', 'any', r"[从從]?第\s?(?P<a>" + _ZN + r")\s?[到至~～–—-]\s?第?(?P<b>" + _ZAT + r")(?:之?[间間]|期[间間]|" + _ZWHEN + ")?" + _ZNOT),
    ('stretch', 'clause', r"[从從]\s?(?P<a>" + _ZD + r")\s?[到至]\s?(?P<b>" + _ZD + r")(?:之?[间間]|期[间間]|[这這]段[时時][间間])?" + _ZNOT),
    ('stretch listed', 'sentence', r"(?P<a>" + _ZN + r")\s?[到至~～–—-]\s?(?P<b>" + _ZS + r")(?=\s?[，,：:])"),
    ('first', 'clause', r"在?(?:" + _ZVIDEO + r"的?)?(?:[开開][头頭始场場]的?|一[开開]始的?|最[开開]始的?|最初的?)?(?:最?前|[头頭](?!\s?一))\s?(?P<a>" + _ZD +
     r")(?:[里裡内內]|之[内內])?(?!\s?(?:的|前|[后後]|之|以|多|左右[后後]))"),
    ('first', 'clause', r"在?(?:" + _ZVIDEO + r"的?)?(?:[开開][头頭始场場]的?|最[开開]始的?|最初的?)\s?(?P<a>" + _ZD + r")(?:[里裡内內]|之[内內])?(?!\s?(?:的|前|[后後]|之|以|多))"),
    ('last', 'clause', r"(?:在|到了?)?(?:" + _ZVIDEO + r"的?)?最[后後]的?\s?(?P<a>" + _ZD + r")(?:[里裡内內]|之[内內])?(?!\s?(?:的|前|之|以|多|倒|[读讀]|[冲衝]刺|[绝絕]))"),
    ('after', 'sentence', r"(?:大?[约約])?(?P<a>" + _ZD + r")(?:之|以)?[后後](?!的|面|方)"),
    ('later', 'sentence', r"(?:又|再)?[过過]了?\s?(?P<a>" + _ZD + r")(?:之?[后後])?(?=[，,])"),
    ('listed', 'sentence', r"(?P<a>" + _ZAT + r")(?=\s?[，,：:])"),
    ('start', 'sentence', r"在?(?:" + _ZVIDEO +
     r"的?)?(?:一[开開]始|最[开開]始|[刚剛][开開]始|[开開]始[时時]|[开開]始的[时時]候|[开開][头頭](?:[处處])?|[开開][场場]|片[头頭])[时時]?(?!\s?(?:的|是|白|曲|[间間]|[一两兩三几幾][个個]?字|[为為]|[几幾]|有|[写寫]|" +
     _ZD + "))"),
    ('start here', 'sentence', r"(?:" + _ZVIDEO + r")?的?(?:[开開][头頭]|[开開][场場]|片[头頭])(?=是|[为為])|(?:" + _ZVIDEO +
     r"|[画畫]面)(?:以|[从從]|由)[^，,。！？!?\d第]{1,30}?(?:[开開]始|[开開][场場]|[开開][头頭])(?=[，,。])"),
    ('end here', 'sentence', r"在?" + _ZVIDEO + r"的?(?:最[后後]|[结結]尾|末尾)(?!\s?(?:的|一[个個]|" + _ZN + r"))|在?(?:[结結]尾|片尾)[处處]?(?!\s?(?:曲|的|字))|" +
     _ZVIDEO + r"(?:快要?)?[结結]束[时時前]|" + "(?:" + _ZVIDEO + r"|[画畫]面|故事)以[^，,。！？!?]{1,30}?[结結]束"),
    ('finally here', 'sentence', r"最[后後](?=\s?[，,]|[两兩二三]个?人|[两兩]個人|\s?[^\s\d零〇一二两兩三四五六七八九十百几幾半的那這这排名次张張悔面方通机機晚时時关關阶階线線])|最[终終](?=[，,])"),
)]
# Seconds may be those of a match, a countdown, a recipe or a recording that the story tells of. Such a text is only read when two of
# its times open a sentence, as a plan of the video does.
CONTEST = re.compile(r"(?<!strikes a )(?<!lights a )\b(?:match(?:es)?|games?|races?|overtime|half-?time|count(?:s|ing)?[\s-]?down|timers?|stopwatch|buzzer|referee|"
                     r"boxing|basketball|football|soccer|bombs?|rockets?|lift-?off|fuse|auction|new year|seconds\s+left)\b|"
                     r"比[赛賽]|球[赛賽场場门門]|[篮籃足排网網]球|拳[击擊]|回合|[赛賽]跑|起跑|决赛|決賽|倒[计計][时時]|倒[数數]|[读讀]秒|[计計][时時]|秒表|裁判|冲刺|衝刺|炸[弹彈]|拆[弹彈]|火箭|[发發]射|点火|點火|烟花|煙花|拍[卖賣]|跨年|"
                     r"\b(?:clock|records?|personal\s+best|laps?|sprints?|microwave|oven|simmer|recipe|flip|breath|app|alarm|tapes?|recordings?|footage|surveillance|"
                     r"security|rewinds?|pauses|songs?|chorus|beat\s+drops?|tells?|says?\s+\w)\b|"
                     r"[录錄][像音影]|[监監]控|[回重]放|播放|剪[辑輯]|磁[带帶]|唱片|[暂暫]停|[显顯]示|歌曲|副歌|[纪紀][录錄]|成[绩績]|微波|烤箱|煮|第.[节節]", re.I)
# Before a colon, what is no name: what stands after any other one may be spoken (Tom: I'll jump at 20 seconds. 他说：第20秒你就跳。).
PLAN_LABEL = re.compile(r"(?:视频|視頻|影片|短片|片子|画面|畫面|镜头|鏡頭|分镜|分鏡|内容|內容|剧情|劇情|故事|情节|情節|场景|場景|声音|聲音|音效|音乐|音樂|配乐|配樂|动作|動作|节奏|節奏|时间|時間|安排|顺序|順序|要求|如下|一[镜鏡]到底|[长長][镜鏡][头頭]|"
                        r"\b(?:video|clip|film|movie|shots?|scenes?|camera|visuals?|actions?|story|plot|timeline|timing|schedule|sounds?|audio|music|order|follows|plan|take))\s*$", re.I)
COUNTS_UP = re.compile(r"[数數跑撑撐持憋忍说說问問喊答]\s?到?了?$")
# A time that was not read, and one that only says how long something lasts: she waits for five seconds, 他等了五秒.
TIME_LEFT = re.compile(_D + '|' + _ZD + '|第\\s?' + _ZAT, re.I)
LASTS_SO_LONG = re.compile(r"(?:\bfor|[了等])\s*(?:about|around|大?[约約]|整整)?\s*$", re.I)
THEN = re.compile(r"\b(?:then|next|after(?:wards| that)|later|before)\b|然后|然後|接着|接著|之后|之後|随后|隨後|再", re.I)
RIGHT_AWAY = re.compile(r"\b(?:right away|straight away|at once|immediately|instantly)\b|[马馬]上|立刻|立即|随即|隨即", re.I)
# The entry of a shot list that says how long it lasts: Shot 1 (10 s):, Scene 2 - 15 seconds:, 镜头一（10秒）：.
SHOT_LABEL_AT = re.compile(
    r"(?:^|(?<=[.!?。！？;；”」]))(?:[ \t]*(?:[-*•#\[【]{1,4}[ \t]*){0,2})(?:(?:shot|scene|clip|part)[ \t]*#?(?P<en>\d{1,2}|" + _N + r")(?!\w)|"
    r"第[ \t]?(?P<nth>" + _ZN + r")[ \t]?(?:[个個]?[镜鏡][头頭]?|[场場]景?|幕|段)|(?:分?[镜鏡][头頭]?|[场場]景|片段)[ \t]?(?P<zh>" + _ZN + r"))", re.I | re.M)
SHOT_LENGTH = re.compile(
    r"[\]】]?(?:[ \t]*[:：][ \t]*(?=\d|[(（\[【]|" + _ZN + "|" + _N +
    r"))?(?P<title>[^\n:：。.!?！？(（\[【]{0,30})(?:[(（\[【][ \t]*(?:[时時][长長][:：]?|[约約]|about|duration:?)?[ \t]*(?P<a>" + _D + "|" + _ZD +
    r")[ \t]*[)）\]】]\*{0,2}[ \t]*(?:[:：|]|[-–—]{1,2}(?=[ \t])|(?=\n))?"
    r"|(?<=[ \t:：,，|–—-])(?P<b>" + _D + "|" + _ZD + r")[ \t]*(?:[)）\]】]|\*\*){0,2}[ \t]*(?:[:：|，,]|[-–—]{1,2}(?=[ \t])))\*{0,2}[ \t]*"
    r"\n?[ \t]*", re.I)


def opens_video(words):
    """Whether the words only say how the video opens: said again later, it would open again."""
    return any(pattern.match(words) for kind, _, pattern in SAID_TIMES if kind == 'start here')


def said_number(words):
    """A number of a time in digits or words, or None: 20, twenty-five, 零五, 二十五."""
    words = words.strip().lower()
    if words.isascii():
        found = [int(word) if word.isdigit() else ENGLISH_NUMBERS.get(word) for word in re.split(r'[\s-]+', words)]
        return None if None in found else sum(found)
    tens, ten, ones = words.rpartition('十')
    digits = [CHINESE_NUMBERS.get(each) for each in (tens, ones.lstrip('零〇')) if each]
    if None in digits or ten and tens in ('零', '〇'):
        return None
    return (10 * CHINESE_NUMBERS.get(tens, 1) if ten else 0) + CHINESE_NUMBERS.get(ones.lstrip('零〇'), 0)


def said_ms(words):
    """How long the words of a time say, in ms, or None: 20 seconds, a minute and ten seconds, 1m05s, half a minute, 一分零五秒."""
    words = words.strip().lower()
    if re.match(r'half|a\s+half|半分', words):
        return 30000
    total, rest = 0, words
    found = re.match(r'(.*?)[\s-]*(?:minutes?|mins?|m(?![a-z])|分[钟鐘]?)', words)
    if found:
        number = 1 if found.group(1) in ('', 'a', 'an') else said_number(found.group(1))
        if number is None:
            return None
        total, rest = 60000 * number, re.sub(r'^[\s,]*(?:and\s+)?', '', words[found.end():])
        if rest in ('a half', '半'):
            return total + 30000
    if rest:
        number = said_number(re.sub(r'[\s-]*(?:seconds?|secs?|s|秒[钟鐘]?)$', '', rest))
        return None if number is None or number > 180 else total + 1000 * number
    return total


def stands(text, at):
    """Where in its sentence the word at `at` stands: 'sentence' (its start), 'clause' or 'any'."""
    before = text[max(0, at - 16):at]
    if not before.strip():
        return 'sentence' if at <= 16 or '\n' in before else 'any'
    before = re.sub(r'(?:(?<!\w)(?:and|then|but|so)|然[后後]|接[着著])[\s,，]*$', '', before, flags=re.I) if len(before) > 3 else before
    if not before.strip() or '\n' in before[len(before.rstrip()):]:
        return 'sentence'
    last = before.rstrip()[-1]
    if last == ']' and text[at:at + 1].islower():
        return 'any'        # Ann says [L1] at 20 seconds
    return 'sentence' if last in '.!?。！？…]”"」' else 'clause' if last in ',，;；:：、—' else 'any'


def unquoted_speech(body, at, read):
    """Whether the words at `at` stand behind a colon on their line that may open what somebody says; read: the times before it."""
    line = body.rfind('\n', 0, at) + 1
    for colon in re.finditer('[:：]', body[line:at]):
        place = line + colon.start()
        if not (PLAN_LABEL.search(body, max(line, place - 24), place) or re.match(r'[:：]\s*\[L\d+\]', body[place:place + 12])
                or any(stop <= place <= stop + 1 for _, stop, *_ in read)):
            return True
    return False


def said_clock(ms):
    return '%d:%02d.%03d' % (ms // 60000, ms // 1000 % 60, ms % 1000)


def shot_lengths(text, end):
    """A shot list that says how long each shot lasts, with the times that makes; any other text as it is."""
    labels = list(SHOT_LABEL_AT.finditer(text))
    if len(labels) < 2:
        return text
    rows = []
    for number, label in enumerate(labels, 1):
        found = SHOT_LENGTH.match(text, label.end())
        length = said_ms(found.group('a') or found.group('b')) if found else None
        if said_number(label.group('en') or label.group('zh') or label.group('nth')) != number or not length:
            return text
        rows.append((label, found, length))
    total = sum(length for *_, length in rows)
    if not .9 * end <= total <= 1.1 * end:
        return text
    kept, at, begin, scale = [], 0, 0, min(1, end / total)
    for number, (label, found, length) in enumerate(rows, 1):
        over = end if number == len(rows) else begin + round(length * scale)
        title = found.group('title').strip(' \t,，、*|-–—')
        kept += [text[at:label.start()], '' if label.start() == 0 or text[label.start() - 1] == '\n' else '\n',
                 'Shot %d (%s-%s): ' % (number, said_clock(begin), said_clock(over)), title + ('，' if wide(title) else ', ') if title else '']
        at, begin = found.end(), over
    return ''.join(kept) + text[at:]


STRETCH_ENTRY = re.compile(r"(?:^|(?<=[。！!；;.]))[ \t]*第?(\d{1,3})\s?[秒s]?\s?(?:-|–|—|~|～|到|至|to)\s?(\d{1,3})\s?(?:秒[钟鐘]?|s|sec|seconds)\s?[，,：:]\s?", re.I)


def one_line_list(text):
    """第1-15秒，...。第16-30秒，...。 on one line, each stretch on a line of its own as other lists are; any other text as it is."""
    rows = list(STRETCH_ENTRY.finditer(text))
    left = TIME_LEFT.sub('', STRETCH_ENTRY.sub('', text)) != STRETCH_ENTRY.sub('', text)
    if len(rows) < 2 or '\n' in text.strip() or left or any(int(a.group(2)) > int(b.group(1)) or int(a.group(1)) >= int(a.group(2)) for a, b in zip(rows, rows[1:])):
        return text
    return STRETCH_ENTRY.sub(lambda row: '\n%s-%s秒：' % row.group(1, 2) if '秒' in row.group(0) else '\n%s-%ss: ' % row.group(1, 2), text).lstrip()


def said_times(body, lines, end, last_part, alone=False):
    """The description with the times said in words written as the clock of the whole video: "Twenty seconds in, he asks" is
    "[0:20.000] he asks". What names the opening or the ending without a number is placed when the text has another time, when all
    before the ending is one sentence, or when nobody else sorts it (alone).

    All of its times are read or none: a plan understood by half puts the rest in the wrong place. A description that writes its
    times as a clock is left alone."""
    if any(timed_ms(*match.groups()) < end for match in _ANY.finditer(body)):
        return body
    hidden = [match.span() for match in QUOTED.finditer(body)]
    found = []
    for kind, place, pattern in SAID_TIMES:
        for match in pattern.finditer(body):
            found.append((match.start(), -match.end(), kind, place, match))
    if not found:
        return body
    ends = [match.end() for match in re.finditer(r'[。！？!?\n]|\.(?!\w)|\[L\d+\]', body)] + [len(body)]
    contest, taken, inside, over, quote, dot = bool(CONTEST.search(body)), [], set(), 0, 0, 0
    for start, _, kind, place, match in sorted(found, key=lambda each: each[:2]):
        while quote < len(hidden) and hidden[quote][1] <= start:
            quote += 1
        while ends[dot] <= start and dot + 1 < len(ends):
            dot += 1
        if start < over or quote < len(hidden) and hidden[quote][0] < match.end():
            continue
        words, where, numbers = match.group(0), stands(body, start), match.groupdict()
        if place == 'sentence' and where != 'sentence' or place == 'clause' and where == 'any' or where == 'any' and words[0] in '到等':
            continue
        if unquoted_speech(body, start, taken):
            return body
        sentence, name, begin, until = slice(ends[dot - 1] if dot else 0, ends[dot]), kind.split()[0], None, None
        if 'a' in numbers:
            if contest and (where == 'any' and CONTEST.search(body, sentence.start, sentence.stop) or name not in ('moment', 'stretch') and
                            not re.search(_VIDEO + '|' + _ZVIDEO, words, re.I)):
                return body
            if where == 'any':
                # Counted by somebody, or from something else (数到第十秒, 门关上后第5秒), or the second one inside a sentence.
                if sentence.start in inside or COUNTS_UP.search(body[max(0, start - 4):start]) or body[start - 1:start] in tuple('后後') and words[0] == '第':
                    return body
                inside.add(sentence.start)
            begin, until = numbers['a'], numbers.get('b')
            if until and re.fullmatch(_N + '|' + _ZN, begin, re.I):     # From 10 to 25 seconds: the first has the unit of the second.
                begin += ' minutes' if re.search('min', until, re.I) and not re.search(r's(?:ec\w*)?$', until, re.I) else ' seconds'
            begin, until = said_ms(begin), until and said_ms(until)
            if begin is None or begin >= end or 'b' in numbers and not (until and begin < until <= end):
                continue
            if name in ('first', 'last') and begin <= 2000 or re.match('前\\s?[一1]\\s?分', words) or re.search(
                    r'\b(?:one|a)\s+minute$', words, re.I) and re.search(r'\bthe\s+next\b', body[match.end():sentence.stop], re.I):
                return body         # 前一秒她还在笑; at the last second he catches her hand; at one minute she laughs, the next she is alone
        if taken and taken[-1][5] == sentence and re.fullmatch(r'[\s,，、]*(?:and|then|和|与|及|以及|跟|到)?[\s,，、]*', body[over:start], re.I):
            return body             # 第5秒和第50秒各出现一次: two times of one thing
        taken.append((start, match.end(), kind, begin, until, sentence))
        over = match.end()
    # 0 to 10 seconds: ... 10 to 20 seconds: ... are times when one follows on another; one alone may be a length.
    begins, overs = ({each[side] for each in taken if each[2] == 'stretch listed'} for side in (3, 4))
    taken = [each for each in taken if each[2] != 'stretch listed' or each[4] in begins or each[3] in overs]
    if not taken:
        return body
    # Moments in the middle of sentences may be of anything (开机第5秒), in English when there is only one; and "At 20 seconds." alone tells nothing.
    if all(each[2] == 'moment' and stands(body, each[0]) == 'any' for each in taken) and (len(taken) == 1 or not body[slice(*taken[0][:2])].isascii()) or any(
            not kind.endswith('here') and body[whole.start - 1:whole.start] != ']' and not re.search(r'\w', body[whole.start:start] + body[stop:whole.stop])
            for start, stop, kind, _, _, whole in taken):
        return body
    if contest and sum(each[3] is not None and stands(body, each[0]) == 'sentence' for each in taken) < 2:
        return body
    ahead = [(start, end - begin if kind.startswith('last') else begin) for start, _, kind, begin, *_ in taken
                      if kind.split()[0] in ('moment', 'stretch', 'first', 'last')]
    ahead.sort()
    # The time told before each one, and whether that was counted from the start (After 10 seconds ... After 20 seconds ...).
    placed, before, counted, coming = [], None, False, 0
    for number, (start, stop, kind, begin, until, sentence) in enumerate(taken):
        while coming < len(ahead) and ahead[coming][0] <= start:
            coming += 1
        name, english = kind.split()[0], body[start:stop].isascii()
        if name in ('start', 'end', 'finally'):
            placed.append((start, stop, kind, None, None, sentence))
            before = 0 if name == 'start' and before is None else before
            continue
        if name == 'last':
            begin = end - begin
        elif name == 'first':
            begin, until = 0, begin
        elif name in ('after', 'later', 'listed'):
            if before is None and (name != 'after' or not english and begin < 30000 and not any(
                    other[2] == 'after' and other[3] > begin for other in taken[number + 1:number + 2])):
                continue        # nothing to count from
            if name == 'listed' and body[stop:stop + 2].lstrip()[:1] in tuple(',，') and coming == len(ahead):
                continue        # 60 seconds, one take
            limit = next((time for _, time in ahead[coming:coming + 1] if time > (before or 0)), end)
            both = (begin, (before or 0) + begin)
            both = both[1:] if name == 'later' else both[:1] if name == 'listed' else both if english or counted or not before else both[::-1]
            begin = next((time for time in both if (before or 0) < time < limit), None)
            if begin is None or name == 'listed' and not before:
                continue
        placed.append((start, stop, kind, begin, until, sentence))
        before, counted = begin if until is None else until, name == 'after'
    timed = [(start, begin if until is None else until) for start, _, _, begin, until, _ in placed if begin is not None]
    read = [(start, stop) for start, stop, *_ in placed]
    values = {time for *_, begin, until, _ in placed for time in (begin, until) if time is not None}
    for match in TIME_LEFT.finditer(body):
        if any(start < match.end() and match.start() < stop for start, stop in read + hidden):
            continue
        length = said_ms(match.group(0).lstrip('第 '))
        if length is not None and length < end and (length in values or not LASTS_SO_LONG.search(body, max(0, match.start() - 12), match.start())):
            return body
    if not timed:
        ending = [each for each in placed if each[2].split()[0] in ('end', 'finally') and each[0]]
        if not ending or not alone and (THEN.search(body, 0, ending[-1][0]) or len(sentences(body[:ending[-1][0]], lines)) != 1):
            return body
        placed = ending[-1:]
    kept, at, latest, last_written = [], 0, max((time for _, time in timed), default=0), max((start for start, _ in timed), default=0)
    dated = {bisect_right(ends, start) for start, _ in timed}
    others = sorted({start for start, *_ in placed}) + [len(body)]
    final = max((start for start, _, kind, *_ in placed if kind.startswith('finally')), default=0)
    for start, stop, kind, begin, until, sentence in placed:
        name, _, here = kind.partition(' ')
        if begin is None:
            if bisect_right(ends, start) in dated:
                continue
            if name == 'start':
                begin = 0
            elif name == 'finally' and (start < final or last_written > start or latest >= last_part):
                continue
            else:
                # Room for what is told and said there, inside the last part.
                told = sentences(body[start:others[bisect_right(others, start)]], lines)
                if name == 'finally' and len(told) > 3:
                    continue        # the story goes on
                need = sum(1000 * spoken_seconds(lines[int(n) - 1]) for piece in told for n in re.findall(r'\[L(\d+)\]', piece))
                begin = max(last_part, min(latest, end - 1000), round(end - max(5000, 2500 * len(told) + need)))
        time = '[%s%s]' % (said_clock(begin), '-' + said_clock(until) if until is not None else '')
        if until is None and body[start:stop].isascii() and stands(body, start) == 'any':
            time = 'at ' + said_clock(begin)        # says "Here?" at 0:20 and ...: a bracket would open the next sentence
        words = body[start:stop] if here == 'here' else ''
        verb = re.search(r'[从從]?第\s?%s([^\s\d,，。！？!?到至第的]{1,4})[到至]' % _ZAT, body[start:stop]) if name == 'stretch' else None
        words = verb.group(1) if verb else '开始' if name == 'moment' and re.search('[开開]始$', body[start:stop]) and stands(body, start) == 'any' else words
        lead = body[at:start]
        # 深夜的小面馆，第10秒…: what stands before the first time of a sentence is not told at that time.
        front = body[sentence.start:start]
        if at <= sentence.start and re.search('[，,]\\s*$', front) and wide(front) and action(plain(front)) and not re.search(
                r'(?:[时時后後前]|[时時]候)[，,]\s*$|^\s*(?:[当當]|如果|等)', front) and not _ANY.search(front):
            lead = re.sub(r'[，,]\s*$', '。', lead)
        kept += [lead, time, ' ' if words and not wide(words) else '', words]
        at = stop
    return ''.join(kept) + body[at:]


def misread(parts, lines):
    """Whether times said in words leave the first part with nothing, or any part while another has a whole story in it: they were
    not the times of the video."""
    told = [' '.join(words for *_, words in part) for part in parts]
    return not told[0] or not all(told) and any(len(sentences(words, lines)) > 2 or len([each for each in clauses(words) if action(each)]) > 4 for words in told if words)


def timed_split(value, carry_on=None, alone=False, said_too=True):
    """Part texts by the times written in the description, or None when it has none (the prompt model, or order_split, then
    sorts it).

    Each time goes to the part whose seconds hold it and counts from that part's own start there. A part that carries on
    is generated with the end of the part before it in front, so its new seconds start after that (chain_plan.OVERLAP). What
    is written after one time and before the next is told in between: when that is several parts, its sentences are shared
    out over them. A time inside a sentence counts too when it says plainly when (told_times); what goes on into later parts
    is told in each. An enhanced prompt (integrated_multimodal_description) brings shot times of its own: they count when they
    reach past the first part. Where its story leaves parts empty, the model is asked how it goes on (None), and `carry_on`
    is what it said: {part: words}, {} for nothing. A spoken line is said whole in one part: one that
    would still be spoken when its part ends opens the next part instead. Each part says again how the shot it is in opens.
    Times out of order are put in order; what is written for a time past the end closes the last part. Times said in words
    count as well (said_times; `alone`: nobody else sorts the text; not when that goes wrong, `said_too`), and so do the lengths of a shot list (shot_lengths).
    No text is lost.
    """
    from ..chain_plan import FPS, OVERLAP
    text, seconds = value['text'].strip(), value['seconds']
    defined, text = defined_apart(text)
    heading = 'integrated_multimodal_description:'
    enhanced = text.startswith(heading)
    text = text[len(heading):].strip() if enhanced else text
    if OTHER_SECTIONS.search(text):
        return None
    starts = [round(1000 * sum(seconds[:index])) for index in range(len(seconds) + 1)]
    end = starts[-1]
    sections = re.search(r'(?m)^(?:overall_soundscape|non_diegetic_music):', text)
    sound = '\n\n' + text[sections.start():].strip() if sections else ''
    text = text[:sections.start()] if sections else text
    clocked = enhanced or any(timed_ms(*match.groups()) < end for match in _ANY.finditer(text))
    text = text if clocked else one_line_list(text)
    counted = text if clocked else shot_lengths(text, end)
    by_length = counted is not text
    ahead = before_the_list(hide_other_times(counted, end), by_length)
    text, lines_typed = timed_notation(hide_other_times(counted, end), by_length)
    text = readable_lines(text)
    said = []
    body, _, lines = part_source(text, said)
    body = hide_other_times(body, end)
    # The times said inside a shot list or an enhanced prompt may be those of the shot.
    written = body
    if said_too and not enhanced and not lines_typed and '[Shot ' not in body:
        body = said_times(body, lines, end, starts[-2], alone)
    # (time or None, whether it cuts, words), in the order written; the words before the first time open the video.
    marks = list(WRITTEN_AT.finditer(body))
    events = [(None, False, body[:marks[0].start()] if marks else body)]
    for mark, following in zip(marks, [*(each.start() for each in marks[1:]), len(body)]):
        cut, minutes, second, fraction = mark.groups()
        at = (int(minutes) * 60 + int(second)) * 1000 + int((fraction or '').ljust(3, '0'))
        events.append((at, bool(cut) and cut != '[Shot 1]', body[mark.end():following]))
    told = [each for event in events for each in told_times(*event, lines, end)]
    opens = lines_typed and ahead and told[0][3] is None and re.match(r'\s*(?:\[Shot 1\]\s*)?(%s)\s*(?=\S)' % r'\s*'.join(map(re.escape, ''.join(ahead.split()))), told[0][2])
    if opens:
        told[:1] = [(None, False, opens.group(1), None), (0, False, told[0][2][opens.end():], None)]
    if not any(at is not None and (starts[1] if enhanced else 0) < at < end or over is not None and at < end for at, _, _, over in told) \
            and not (lines_typed and marks):
        return None
    def begins(at, over):
        """What starts in the last half second of a part (at 15 s, in a part of 15.083 s) starts with the next one: nothing of it would be seen before."""
        return next((start for start in starts[1:-1] if at and 0 < start - at <= 500 and (over is None or over - start > 500)), at)
    events = [(begins(at, over), cut, words, over) for at, cut, words, over in told]
    # One thing that lasts into later parts (From 0:05 to 0:20 he swims.) is told in each: such a part would show something else.
    # Several in a row (She stands up. She opens the door.) are shared out below, each told once, as spoken lines are.
    def one_thing(words):
        told = sentences(words, lines)
        while len(told) > 1 and SEEN_FROM.search(told[0]):
            told = told[1:]
        return len(told) == 1
    events += [(start, False, words, over) for at, _, words, over in events if over is not None and one_thing(words) and not re.search(r'\[L\d+\]', words) and not (by_length and spoken_quotes(words))
               for start in starts[1:-1] if at < start and over - start >= 1000 * ROOM_SECONDS]
    late = [words for at, _, words, _ in events if at is not None and at >= end]
    events = sorted((event for event in events if event[0] is None or event[0] < end), key=lambda event: event[0] or 0)
    def part_of(at):
        return next(index for index in range(len(seconds)) if at < starts[index + 1])
    parts, spoken_until, shots = [[] for _ in seconds], 0, []
    coming = [end]      # the next written time after each event, from the last one back
    for at, *_ in reversed(events[1:]):
        coming.append(at or coming[-1])
    for (at, cut, words, over), later in zip(events, reversed(coming)):
        begin = at or 0
        until = max(begin + 1, min(later, over or end))
        first, last = part_of(begin), part_of(until - 1)
        # A line is cut only when no part has room for it, and what is left of it follows at once.
        whole = sentences(words, lines)
        cuts = [shorter_lines(piece, lines, said, min(seconds) if number else max(min(seconds), (starts[first + 1] - begin) / 1000))
                for number, piece in enumerate(whole)]
        pieces, follows = [piece for each in cuts for piece in each], [number > 0 for each in cuts for number in range(len(each))]
        # The last of its parts gets something of its own soon: little is told there, unless most of its time is there. What
        # opens a shot (a harbour at dawn) does not fill a part by itself.
        if last > first and until < end and until - starts[last] <= starts[last] - begin and (
                until - starts[last] <= 400 * seconds[last] or len(pieces) - 1 <= last - first):
            last -= 1
        spans = [(min(until, starts[part + 1]) - max(begin, starts[part])) / 1000 for part in range(first, last + 1)]
        owner = allot([weight(piece, lines) for piece in pieces], spans)
        if enhanced and len(pieces) < len(spans):
            # Told when their time comes, one after another, not spread with gaps between: the model goes on from the last.
            owner = [max(0, number - 1) if cut else number for number in range(len(pieces))]
        for number in range(1, len(pieces)):
            # An answer given right away does not wait for the next part.
            if '[L' in pieces[number] and '[L' in pieces[number - 1] and RIGHT_AWAY.search(pieces[number]):
                owner[number] = owner[number - 1]
        # Where each piece really goes: a line that its part has no time left for opens the next one, with what follows it.
        places, now, here, moved = [], begin, first, None
        for piece, part, goes_on in zip(pieces, owner, follows):
            here = here if goes_on else max(here, first + part)
            now = max(now, starts[here])
            speech = [lines[int(n) - 1] for n in re.findall(r'\[L(\d+)\]', piece) if said[int(n) - 1]]
            if speech:
                now, need = max(now, spoken_until), 1000 * sum(map(spoken_seconds, speech))
                while now + need > starts[here + 1] and here + 1 < len(seconds):
                    here += 1
                    now = max(now, starts[here])
                if not places and here > first:
                    moved = round(now)  # when it can begin: a line said before it may go on into this part
                now = spoken_until = now + need
            else:
                now += min(1000, 1000 * spans[part] / owner.count(part))
            places.append(here)
        if cut or at is None or by_length and not at:
            shots.append((moved or at or 0, words, over))
        at = at if moved is None else moved
        for part in dict.fromkeys(places):
            told = ' '.join(piece for piece, where in zip(pieces, places) if where == part)
            opens_it = part == places[0]
            parts[part].append((at if opens_it else None, cut and opens_it, told))
        silent = [piece for piece in pieces if '[L' not in piece and not QUOTED.search(piece)]
        if over is not None and silent and '[L' not in words and not one_thing(words) and not (by_length and spoken_quotes(words)):
            # All of it is told before it is over: the last thing seen goes on, not the scene the video opened with.
            for part in range(places[-1] + 1, len(seconds)):
                if min(over, end) - starts[part] >= 1000 * ROOM_SECONDS:
                    parts[part].append((starts[part], False, silent[-1]))
    parts[-1] += [(None, False, words) for words in late]
    if body is not written and misread(parts, lines):
        return timed_split(value, carry_on, alone, False)
    after = max(index for index, part in enumerate(parts) if part)
    if enhanced and carry_on is None and after < len(parts) - 1:
        return None
    for index, words in (carry_on or {}).items():
        if index > after:
            parts[index].append((None, False, words))
    # What stands before a list that starts at 0:00 (人物：小美，短发。Watercolour animation.) is no scene: it is for the whole video.
    front = ''
    if lines_typed and len(events) > 1 and not events[0][0] and not events[0][1] and events[0][3] is None and events[1][0] == 0:
        front = for_all_parts(events[0][2])
        shots = [shot for shot in shots if shot[1] != events[0][2]] or [(0, *events[1][2:])]
    openings = [(at, '' if body is not written and opens_video(words) or SPEECH_LINE.match(words) else opening_words(words), over)
                for at, words, over in shots or [(0, *event[2:]) for event in events[:1] if not event[0] and body is written]]
    scenes = []
    if lines_typed and not by_length:
        # 15-30s: it rains, the boat lands. Another scene than the first, and the one a part that begins at 28 s goes on with.
        scenes = [(at, opening_words(words), over) for at, cut, words, over in events
                  if at and not cut and (NEW_SCENE.search(words) or over and PLACES.search(words))]
        openings = sorted(openings + scenes, key=lambda each: each[0] or 0)
    # (0:05-0:20) A close-up of her face. She cries: how she is seen goes on into the next part, without a [Shot 2] too.
    openings = sorted(openings + [(at, opening_words(words), over) for at, cut, words, over in events
                                  if at and over is not None and not cut and SEEN_FROM.search(opening_words(words))], key=lambda each: each[0] or 0)
    texts = []
    for index, part in enumerate(parts):
        # The shot that is on when the part begins; one that opens with speech alone leaves the shot before it to be named.
        opening, over = next(((words, over) for at, words, over in reversed(openings) if words and (at < starts[index] or not at) and not (
            # It rains. She runs home: the scene before that one says who she is.
            (at, words, over) in scenes and (not (part or over) or part and not front and leans_on(part[0][2], openings[0][1]) and not in_common(part[0][2], words)))), ('', None))
        if over and over <= starts[index] and (by_length and not (part and pronoun_subject(part[0][2])) or
                                               lines_typed and not (part and leans_on(part[0][2], opening) and not (front and in_common(front, opening)))):
            opening = ''        # that shot is over, and who is in this one is said there
        opening = opening[:1].upper() + opening[1:]
        carries_on = bool(index or value.get('continued'))
        shot, told, before = 1, [], 0
        for at, cut, words in part:
            moment = 0 if at is None else at - starts[index] + (round(1000 * OVERLAP / FPS) if carries_on else 0)
            # Said while another line is still spoken: it follows, and its own time would lead back.
            if moment > before or moment and cut:
                before = moment = max(moment, before)
                shot += cut
                words = '%sAt %s, %s' % ('[Shot %d] ' % shot if cut else '', timed_prompt.clock(moment), words)
            told.append(words)
        words = re.sub(r'\[L(\d+)\]', lambda m: dialogue_line(lines[int(m.group(1)) - 1]) if said[int(m.group(1)) - 1]
                       else lines[int(m.group(1)) - 1], ' '.join(told)) or quiet(body)
        if index and '<Subject ' not in opening + words:
            # Who the pictures show is still there, only the words left are not about them.
            begun = max((at for at, *_ in shots if at < starts[index]), default=0)
            there = [label for label in named_labels(' '.join(words for at, _, words, _ in events if begun <= (at or 0) < starts[index]))
                     if label.startswith('<Subject')]
            if there:
                named = '画面里有%s。' % '和'.join(there) if wide(body) else '%s %s in the scene.' % (' and '.join(there), 'is' if len(there) == 1 else 'are')
                opening = ' '.join(filter(None, (opening, named)))
        if opening and plain(opening) in plain(words):
            opening = ''        # told again there as it goes on
        if index and front:
            opening = ' '.join(filter(None, (front, opening)))
        words = '[Shot 1] ' + ' '.join(([CONTINUE] if carries_on else []) + ([opening] if index and opening else []) + [words])
        texts.append((defined + (heading + ' ' if enhanced else '') + words).replace(HIDDEN, ':') +
                     sound_of(sound, starts[index], starts[index + 1], round(1000 * OVERLAP / FPS) if carries_on else 0, end))
    return texts


def sound_of(sound, start=None, stop=None, before=0, end=10 ** 9):
    """The sound sections of one part: a sound with a time of the whole video is heard in the part that holds it, on that
    part's clock. Without a part, only the times go."""
    def section(line):
        name, colon, words = line.partition(':')
        kept = []
        for sentence in sentences(hide_other_times(words, end)):
            for time, _, told, over in told_times(None, False, WRITTEN_AT.sub(lambda m: 'At %s:%s, ' % m.group(2, 3), sentence), [], end):
                if time is None or start is None:
                    kept.append(told)
                elif time < stop and (over > start if over is not None else time >= start):
                    moment = max(time - start, 0) + (before if time >= start or before else 0)
                    kept.append('At %s, %s' % (timed_prompt.clock(moment), told) if moment else told)
        return '%s: %s' % (name, ' '.join(kept).replace(HIDDEN, ':') or ('N/A' if name == 'non_diegetic_music' else 'Quiet ambient sound of the scene.')) if colon else line
    return '\n'.join(section(line) if re.search(r'\d:\d', line) else line for line in sound.split('\n'))


def named_labels(text):
    """The labels that say who or what is meant, in the order written: <Subject 1>, <Picture 2>."""
    return list(dict.fromkeys(re.findall(r'<(?:Subject|Picture|Video|Audio) \d+>', text)))


# Someone is said to speak and the words are not there: "The woman (S2) continues saying."
SPEAKS_ALONE = re.compile(r"(?:\b(?:says?|saying|asks?|asking|repl(?:ies|y|ying)|answers?|speaks?|speaking|adds?|continues? (?:speaking|talking)"
                          r"|goes on (?:speaking|talking))|(?:说|说道|(?<![疑访学])问|回答|答道|继续说|说着))\s*[:：,，]?\s*[.。…]*$", re.I)


def without_lone_speech(event, body, lines):
    """One part's words without the speech whose line is said elsewhere: whoever is only said to speak makes words up. What
    the description says itself stays (nobody answers.), and so does what is done in the same sentence."""
    if not lines or not SPEAKS_ALONE.search(event) and not any(SPEAKS_ALONE.search(piece) for piece in sentences(event, lines)):
        return event
    kept, body = [], plain(re.sub(r'\s*\[L\d+\]', '', body))
    for piece in sentences(event, lines):
        if '[L' not in piece and '[P' not in piece and SPEAKS_ALONE.search(piece) and plain(piece) not in body:
            piece = re.sub(r'(?:\s*[,，]\s*|\s+and\s+)[^,，]*$', '。' if wide(piece) else '.', piece) if re.search(
                r'[,，]|\sand\s', piece) else ''
            piece = '' if SPEAKS_ALONE.search(piece) else piece
        kept.append(piece)
    return (' ' if not wide(event) else '').join(filter(None, kept))


def split_instruction(value):
    count = len(value['seconds'])
    rows, start = [], 0.
    for i, length in enumerate(value['seconds'], 1):
        rows.append(f'Part {i}: {start:.0f}-{start + length:.0f} s')
        start += length
    opening = 'continues an earlier video' if value.get('continued') else 'is the opening'
    # Without spoken lines the markers go unmentioned: told about them, the model adds one with a note on it.
    source = defined_apart(value['text'])[1]
    spoken, labels = bool(part_source(source)[2]), named_labels(source)
    markers = """; the
[L] markers and how someone speaks belong in the parts""" if spoken else ''
    lines = """
The markers [L1], [L2], ... are all the words spoken in the video; their speaking time is given. Copy each
marker once, in order, into the part where it is said, together with the words that bring it in, as "he
nods and says [L2]." or "她点点头说 [L2]。"; spread them so each part's speech fits its seconds.""" if spoken else ''
    example = ("""She waves and shouts [L1], runs to the end of the pier and jumps
into the sea. Speaking time: [L1] 2 s""" if spoken else """She waves, runs to the end of the pier and jumps
into the sea.""")
    first = 'She waves and shouts [L1], then' if spoken else 'She waves, then'
    return f"""A long video is made of {count} parts generated one after another; each part continues where the
previous one ended. Sort the user's description into what stays the same and what happens in each part:
{chr(10).join(rows)}
Shared: only what stays the same in every part: who is in the scene and how they look, the place, the
lighting, the camera framing, the style and the background sound. Copy these words from the description.
Leave out every action, movement, event and change, camera moves and anything that only appears later{markers}. Shared never retells the story.
Part N: only what happens during that part, in the order of the description, so each action happens
once. Part 1 {opening}; each later part picks up where the previous part ended. When the story is
shorter than the video, the later parts carry it on with a simple new development that follows from it,
such as a next small action or a new view of the scene; they never repeat an earlier action. Every part
has something of its own.{lines}
Example for a 2-part video. Description: A girl in a yellow raincoat stands on a wooden pier at dawn,
filmed in a wide shot, gulls crying. {example}
Shared: A girl in a yellow raincoat on a wooden pier at dawn, filmed in a wide shot, gulls crying.
Part 1: {first} starts running along the pier.
Part 2: She reaches the end of the pier and jumps into the sea.
{f"Write {', '.join(labels)} exactly like that wherever you mean them, in Shared too.{chr(10)}" if labels else ''}\
Write in the language of the description. Answer with exactly these lines and nothing else:
Shared: ...
{chr(10).join(f'Part {i}: ...' for i in range(1, count + 1))}"""


def line_ends(line):
    """Whether a spoken line ends with its own full stop, question or exclamation mark."""
    return re.sub(r'<[^>]{1,24}>', '', line).strip(' "”“」『』「\'’')[-1:] in SENTENCE_END


def ended_lines(body, lines):
    """The description with a full stop after the marker of a line that ends its sentence, when another follows: a
    marker swallows the mark with its line, and "says [L1] The potter" reads to the model as one sentence it may
    leave out whole."""
    def mark(match):
        if not line_ends(lines[int(match.group(1)) - 1]):
            return match.group(0)
        return match.group(0) + ('。' if wide(lines[int(match.group(1)) - 1]) else '.')
    return re.sub(r'\[L(\d+)\](?=\s+[A-Z]|\s*[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af])', mark, body)


def split_user_text(value):
    body, _, lines = part_source(defined_apart(value['text'])[1])
    body = timeless(body, lines, 1000 * sum(value['seconds']))
    text = f'Description of the whole {sum(value["seconds"]):.0f}-second video:\n{ended_lines(body, lines)}'
    if lines:
        text += '\n\nSpeaking time: ' + ', '.join('[L%d] %.0f s' % (i, max(1, speech_seconds(line)))
                                                 for i, line in enumerate(lines, 1))
    return text


def split_answer(text, count):
    if not isinstance(text, str):
        raise InvalidOutput('split_not_text')
    text = text.strip().strip('`').strip()
    found = list(re.finditer(r'(?m)^[ \t*#]*(Shared|Part[ \t]+(\d+))[ \t*]*[:：]', text))
    names = [m.group(2) or 'shared' for m in found]
    # An answer that stops after the last part with something to tell leaves the later parts empty.
    if (not 1 < len(names) <= count + 1 or names != ['shared'] + [str(i) for i in range(1, len(names))]
            or text[:found[0].start()].strip(' \t\n*#')):
        raise InvalidOutput('split_sections')
    ends = [m.start() for m in found[1:]] + [len(text)]
    values = [' '.join(text[m.end():end].split()).strip('* ') for m, end in zip(found, ends)]
    return values[0], values[1:] + [''] * (count + 1 - len(names))


def place_lines(body, lines, seconds):
    """Spoken lines to parts, in order, when the model did not place them.

    A line starts halfway between where an even spread of the speech puts it and where it stands in the
    story between the first and the last line; a line that would run into the next part starts early enough to fit.
    """
    if not lines:
        return []
    total, lengths = sum(seconds), [max(1., speech_seconds(line)) for line in lines]
    ends = [sum(seconds[:i + 1]) for i in range(len(seconds))]
    gap = max(0., total - sum(lengths)) / len(lines)
    first = body.index('[L1]')
    span = max(1, body.index('[L%d]' % len(lines)) - first)  # Scenery after the last line is not story time.
    placed, clock = [], 0.
    for index, length in enumerate(lengths):
        even = sum(lengths[:index]) + index * gap
        story = (body.index('[L%d]' % (index + 1)) - first) / span * total
        start = max(clock, min((even + story) / 2, total - sum(lengths[index:])))
        part = next((n for n, end in enumerate(ends) if start < end), len(ends) - 1)
        opening = ends[part - 1] if part else 0.
        if start + length > ends[part] and part < len(ends) - 1:
            if ends[part] - length >= max(clock, opening):
                start = ends[part] - length
            elif start - opening > seconds[part] / 2:  # A long line starting early in a part stays there.
                part, start = part + 1, max(start, ends[part])
        placed.append(part)
        clock = start + length
    return placed


def weight(piece, lines):
    """How much time a piece of story takes: its words, with its spoken lines put back."""
    return len(re.sub(r'\[[LP](\d+)\]', lambda m: lines[int(m.group(1)) - 1], piece))


def spoken(line, words):
    """A line put back by code: H3 lines carry their own speaker tag; plain quotes need a speech verb."""
    if '<d>' in line:
        return line
    return ('说：' if language(words) in ('Chinese', 'Japanese') else 'says: ') + line


def clauses(text):
    """Sentences, and the comma-separated pieces inside them, in order. A period before a digit (00:04.000)
    or a letter does not end one."""
    pieces = re.findall(r'.+?(?:[。！？!?；;，,]+[”"’』」)]*|\.(?![\w])[”"’』」)]*|$)', text, re.S)
    return [piece.strip() for piece in pieces if piece.strip()]


def sentences(body, lines=()):
    """Sentences in order; a spoken line [L1] ends one. A period before a digit or a letter does not.

    A line the sentence goes on after does not end it: lowercase words follow (A nurse says, "Wake up," and opens the
    blinds.), or, given the lines, it ends with a comma (护士说：“醒醒，”然后拉开窗帘。).
    """
    going_on = [str(n) for n, line in enumerate(lines, 1) if re.search(r'[,，、]$', line.strip(' "”“」『』「\'’'))]
    marker = r'\[L%s\d+\](?![,，]?\s*[a-z])[。！？!?.，,]*' % ('(?!(?:%s)\\])' % '|'.join(going_on) if going_on else '')
    return [piece.strip() for piece in re.findall(
        r'.+?(?:%s|[。！？!?]+[”"’』」)]*|\.(?![\w])[”"’』」)]*|$)' % marker, ' '.join(body.split()), re.S)
        if piece.strip()]


def wide(words):
    """Mostly Chinese, Japanese or Korean letters."""
    letters = re.findall(r'[^\W\d_]', words)
    return sum(bool(re.match('[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]', c)) for c in letters) * 2 > len(letters)


def action(words):
    """Long enough to be an action rather than a name: six Chinese or Japanese characters, or twelve letters."""
    return len(words) >= (6 if re.search('[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]', words) else 12)


# A sentence is about the shot or the sound only when that is what it says from its start: a label ("Sound:",
# "声音："), a framing ("Static medium shot", "A close-up of ...", "The shot is a static medium shot", "Filmed in a
# medium shot", "固定中景", "特写镜头对准碗", "采用中景") or the camera as the subject of a camera move ("The camera
# follows ...", "镜头在低处从侧面跟拍"). The same words inside a story sentence keep it story ("He takes a long shot at
# the goal.", "她把镜头对准窗外", "镜头前的她摇了摇头", "镜头里她慢慢转过身去", "远景处一只鸟飞过"): taken for the shot, it
# would stay in Shared and the action would repeat in every part. So does someone acting after a framing ("Close-up,
# she lifts the bowl.", "Wide shot, a boat drifts across the lake.", "特写，她把碗举到灯下。"): the framing clause is the
# shot and stays in Shared where the model put it, the action is story and is told once.
SHOT_LABEL = re.compile(r'^\W*(?:sounds?|audio|camera|shot|framing|声音|音效|镜头|拍摄)\s*[:：]', re.I)
FILMING = re.compile(
    r'^\W*(?:(?:an?|the|one)\s+)?(?:(?:static|fixed|steady|slow|extreme|wide|medium|long|full|tracking|aerial'
    r'|establishing|overhead|handheld|low-angle|high-angle)[- ])*(?:(?:wide|medium|close|long|full|tracking|aerial'
    r'|establishing|overhead|handheld|low-angle|high-angle|two)[- ]shots?|two-shots?'
    r'|close-ups?(?!\s+(?:photos?|photographs?|pictures?|images?|portraits?)\b))\b'
    r'|^\W*(?:an?\s+)?(?:static|fixed|locked-off|handheld|steady) camera\s*(?:[,.;:]|$)'
    r'|^\W*the (?:shot|framing) is\b|^\W*(?:filmed|shot|framed) (?:in|as|from|with) (?:an?|one) \w'
    r'|^\W*(?:(?:采用|使用)?(?:一个|一组)?(?:固定|静止|手持)?的?(?:大?特写|中近景|中景|近景|远景|全景|俯拍|仰拍|航拍)(?:镜头)?'
    r'|(?:固定|跟拍|手持)镜头)(?![处里中上下内外前])(?:[^了着过]|过(?=渡))*$',
    re.I)
# The camera as the subject, then a camera move.
CAMERA_MOVE = re.compile(
    r'^\W*(?:the\s+|an?\s+)?(?:(?:static|fixed|handheld|steady)\s+)?camera\s+(?:(?:slowly|then|gently|now|also)\s+)?'
    r'(?:follows|tracks|pans|tilts|zooms|dollies|pushes|pulls|moves|circles|orbits|holds|stays|rises|cranes|drifts'
    r'|is (?:static|still|fixed|handheld|locked-off))\b'
    r'|^\W*(?:一个)?镜头(?![前里外中内上下])[^。！？，,]{0,12}?(?:跟拍|跟随|推近|推进|拉远|拉近|拉开|摇向|下移|上移|移向|移到'
    r'|环绕|俯拍|仰拍|固定|对准|定格|慢慢|缓缓)', re.I)
# Someone or something other than the camera doing something in the same sentence: "The camera moves to her face and
# she smiles.", "Close-up, she lifts the bowl.", "Wide shot, a boat drifts across the lake.", "特写，她把碗举到灯下。"
# A pronoun counts where a clause starts ("A close-up of the bowl she made." is the shot); a word ending in s after
# "the/a + noun" counts when more words follow it and the word before it is not a preposition ("Medium shot, a woman
# with glasses.", "Static medium shot, the soft morning tones." are the shot, "Medium shot, a woman with glasses sits
# down." is story). A short action that ends the sentence ("Wide shot, the wind howls.") stays with the shot. A noun and a word ending in s with words after them can
# still be a noun ("Wide shot, the harbour lights glow."): taken for story, the framing clause still stays and only
# the rest is told once.
BY = r'(?:with|of|in|on|at|by|from|for|under|over|near|behind|beside|and|or)\b'
ACTOR = re.compile(r"(?:^|[,;:]|\b(?:and|while|as|when|until|before|after|then))\s*(?:he|she|they|we|you)\s+[a-z']+"
                   r"|\b(?:and|while|as|when|until|before|after|then)\s+(?:the|an?|his"
                   r"|her|their|its)\s+(?!camera\b)[a-z-]+\s+[a-z]+(?:s|ed)\b"
                   r"|[,;]\s*(?:the|an?|his|her|their|its)\s+(?!camera\b)(?:[a-z-]+\s+){0,3}?(?!%s)[a-z-]+\s+"
                   r"(?!is\b|was\b|has\b)[a-z]*[a-rt-z]s\s+\w|[，,；;]\s*[他她它](?!们?的)" % BY, re.I)
# The first sentence after the shot and the sound is the scene when it brings someone or something in.
BRINGS_IN = re.compile(r'\W*(?:an?|one|two|three)\s|\W*[一两三](?:[位个只名群艘座片辆条张对家棵间所块头匹排盏扇道]|人)', re.I)


def filming(sentence):
    """A sentence about the shot or the sound ("Static medium shot", "The camera follows...", "Sound: ...",
    "镜头从侧面跟拍"), not story. Only these: "She picks up the camera." and "Close-up, she lifts the bowl." are story."""
    sentence = sentence.strip()
    return bool(SHOT_LABEL.search(sentence) or (FILMING.search(sentence) or CAMERA_MOVE.search(sentence))
                and not ACTOR.search(sentence))


def quiet(body):
    return '画面继续，没有人说话。' if language(body) == 'Chinese' else 'The scene goes on and nobody speaks.'


def sentence_words(text):
    """What two wordings of one sentence share: words of three letters or more, or pairs of Chinese, Japanese or
    Korean characters."""
    text = re.sub(r'\[[LP]\d+\]', ' ', text)
    if wide(text):
        letters = plain(text)
        return {letters[i:i + 2] for i in range(len(letters) - 1)}
    return {word for word in re.findall(r'[^\W\d_]{3,}', text.lower())}


def sources(pieces, told, common=frozenset(), marked=None):
    """For each piece, the description sentence (an index into told, their sentence_words) most of its words come
    from, or None. A piece as near to two sentences as to each other (the description says nearly the same thing
    twice) takes the first of them after the sentence the pieces before it came from, so each is taken in turn.
    Common words (in told already without them) do not count. Given marked (the sentence of each spoken line), a
    piece with a line's marker comes from that line's sentence."""
    found, last = [], -1
    for piece in pieces:
        line = re.search(r'\[L(\d+)\]', piece) if marked else None
        if line and int(line.group(1)) <= len(marked) and marked[int(line.group(1)) - 1] is not None:
            found.append(marked[int(line.group(1)) - 1])
            last = found[-1]
            continue
        words = sentence_words(piece) - common
        share = [len(words & each) / len(words) for each in told] if len(words) >= 2 and told else [0.]
        if max(share) < .5:
            found.append(None)
            continue
        ties = [index for index, each in enumerate(share) if each == max(share)]
        found.append(next((index for index in ties if index > last), ties[-1]))
        last = found[-1]
    return found


def put_back_lines(events, body, lines, *, strict=False):
    """The events with every spoken line in them once, in order: a line the model left out goes back right after
    the model's wording of the sentence the line ends, so where the line is said still follows where the model put
    that moment. Each sentence of a part is taken for the description's sentence most of its words come from. When
    the model left that sentence out too, or the line opens it ("Hello," she says.), the line goes before the next
    sentence the model kept, or after the one before. None when none is found between the lines around it; the lines
    are then placed by speaking time. Strict takes only the line's own sentence: a part that lost it lost story too,
    and the model is asked again.

    A line put back stands as [P]: the model's sentence may have lost the words that bring it in.
    """
    where = {int(n): part for part, event in enumerate(events) for n in re.findall(r'\[L(\d+)\]', event)}
    missing = [n for n in range(1, len(lines) + 1) if n not in where]
    if not missing:
        return events
    told = [sentence_words(sentence) for sentence in sentences(body, lines)]
    marked = [next((i for i, sentence in enumerate(sentences(body, lines)) if '[L%d]' % n in sentence), None)
              for n in range(1, len(lines) + 1)]
    events = [sentences(event) for event in events]
    for number in missing:
        index = marked[number - 1]
        if index is None:
            return None
        low = max([part for n, part in where.items() if n < number], default=0)
        high = min([part for n, part in where.items() if n > number], default=len(events) - 1)
        where_at = [(part, at) for part in range(len(events)) for at in range(len(events[part]))]
        traced = sources([events[part][at] for part, at in where_at], told)
        found = [(told_at, part, at) for told_at, (part, at) in zip(traced, where_at) if low <= part <= high]
        # Each model sentence comes from one description sentence (sources), so it takes only that one's lines.
        own = [(part, at + 1) for told_at, part, at in found if told_at == index]
        later = [(told_at, part, at) for told_at, part, at in found if told_at is not None and told_at > index]
        earlier = [(told_at, part, at + 1) for told_at, part, at in found if told_at is not None and told_at < index]
        if own:
            part, at = own[-1]
        elif strict:
            return None
        elif later:
            _, part, at = min(later)
        elif earlier:
            _, part, at = max(earlier)
        else:
            return None
        while at < len(events[part]) and re.fullmatch(r'\[[LP]\d+\]', events[part][at]):
            at += 1  # After a line already put back there.
        events[part].insert(at, '[P%d]' % number)
        where[number] = part
    return [('' if wide(' '.join(pieces)) else ' ').join(pieces) for pieces in events]


SAYS = re.compile(r'\b(?:sa(?:ys?|ying)|speak(?:s|ing)?|talk(?:s|ing)?|tell(?:s|ing)?|ask(?:s|ing)?|answer(?:s|ing)?|repl(?:y|ies|ying)|shout(?:s|ing)?|'
                  r'whisper(?:s|ing)?|sing(?:s|ing)?|chat(?:s|ting)?|conversation|voices?)\b', re.I)


SCREEN = re.compile(r'\b(?:text|title|caption|subtitles?|credits|words?|screen|logo)\b|字幕|文字|标题|標題|屏幕', re.I)


ABOUT_PARTS = re.compile(r'\s*[(（](?:no (?:new|change|further|action|\[L)|nothing (?:new|happens)|unchanged|same as|continue[sd]? from|无变化|没有变化|无新|无动作|没有新|同上|延续第)[^()（）]*[)）]', re.I)


def novel(events, shared, body, lines):
    """{part: words} of what the model made up to carry the story on: no sentence of the description, and nobody speaks."""
    told, found = [sentence_words(sentence) for sentence in sentences(body, lines)], {}
    for index, event in enumerate(events):
        pieces = [piece for piece in sentences(event) if len(sentence_words(piece)) >= 2 and wide(piece) == wide(body)
                  and not re.search(r'[\d<>\[\]"“”「」]', piece) and not SAYS.search(piece) and not SCREEN.search(piece)
                  and not any(verb in piece for verb in CJK_SPEECH + CJK_STRONG) and plain(piece) not in plain(shared)]
        pieces = [piece for piece, known in zip(pieces, sources(pieces, told)) if known is None]
        if pieces:
            found[index] = ' '.join(pieces)[:400]
    return found


DEEDS = re.compile(r'[,，、;；]|\b(?:and|then|before|while)\b|然后|接着|随后|之后|并且|同时|最后')


def as_written(events, traced, described, held, shared):
    """The events of a prompt nobody asked to enhance, without what the model made up once the story was told: its
    sentences after the last one traced to the description (traced: the described sentence of each). Nothing goes
    while the description has more to tell, as any of them may be that in the model's own words: a sentence that is in
    no part and not in Shared, or a deed of the sentences the parts come from with a word no part says ("He waves,
    nods and leaves"). One that says a word of the description nothing else in the answer says stays, as does one too
    short to judge."""
    def stems(text):
        return {word[:4] for word in sentence_words(text)}
    rows, last = [sentences(event) for event in events], max(at for at, index in enumerate(traced) if index is not None)
    flat = [(part, piece) for part, row in enumerate(rows) for piece in row]
    said, told = set().union(stems(shared), *(stems(piece) for _, piece in flat[:last + 1])), set().union(*map(stems, described))
    after = {index for index in traced if index is not None}
    heard = set(plain(shared + ''.join(piece for _, piece in flat[:last + 1])))
    def untold(deed):
        # Chinese words are cut by pairs of letters here, and a pair across two told words is no new one: its letters decide.
        return bool(stems(deed) - said) and (not wide(deed) or any(letter not in heard for letter in plain(deed)))
    if any(index not in held for index in range(max(after) + 1, len(described))):
        return events       # a whole sentence is told in other words or not at all: which of these it is cannot be known
    if any(untold(deed) for index in after for deed in DEEDS.split(described[index])):
        return events       # nor which of the sentences that follow is one of these deeds, and which the model's
    kept, cut = [[] for _ in rows], set()
    for at, (part, piece) in enumerate(flat):
        if at > last and len(sentence_words(piece)) >= 2 and '[L' not in piece:
            if not stems(piece) & told - said:
                cut.add(part)
                continue
            said |= stems(piece)
        kept[part].append(piece)
    return [('' if wide(event) else ' ').join(kept[part]) if part in cut else event for part, event in enumerate(events)]


def validate_split(text, value, *, strict=False, notes=None):
    """Part texts built from the model's sorting; every spoken line kept once, in order.

    Shared is what every part repeats, so an action in it is played again in every part: words of Shared
    that also stand in a part, or in the description after its opening sentence, are story and are left
    out, and a Shared that holds a spoken line or a whole part is the story itself and fails, as does an
    answer in another language than the description. Strict also fails on such words, on a part with
    nothing of its own and on lines not placed once and in order, so the model can be asked again;
    otherwise a misplaced line is placed by speaking time and an empty later part carries on quietly.
    A story told in fewer parts than the video has is spread over the video (notes['spread'] says so).
    """
    defined, source = defined_apart(value['text'])
    body, sound, lines = part_source(source)
    enhanced = 'integrated_multimodal_description:' in source
    shared, events = split_answer(text, len(value['seconds']))
    # The model's note on its own sorting, "(no change; continues from Part 2)", is no story.
    events = [ABOUT_PARTS.sub(lambda note: note[0] if plain(note[0]) in plain(source) else '', event).strip() for event in events]
    timed = timed_split(value, novel(events, shared, timeless(body, lines, 1000 * sum(value['seconds'])), lines)
                        if enhanced else {})
    if timed is not None:
        if wide(body) != wide(shared + ' '.join(events)):
            timed = timed_split(value, {})
        if notes is not None:
            notes['spread'] = False
        return timed
    body, sound = timeless(body, lines, 1000 * sum(value['seconds'])), sound_of(sound)
    labels = named_labels(sentences(body, lines)[0])
    if any(label not in shared and not all(label in event for event in events) for label in labels) or any(
            label not in shared + ' '.join(events) for label in named_labels(body)):
        raise InvalidOutput('split_labels_lost')        # nobody would be who the pictures show
    written = shared  # Before story is taken out of it: what the model held in Shared it did not leave out.
    def known(event):
        # A marker for a line the description does not have is the model writing about markers, not story: strict
        # asks again, otherwise the marker and what follows it in that part go.
        for match in re.finditer(r'\[L(\d+)\]', event):
            if not 1 <= int(match.group(1)) <= len(lines):
                if strict:
                    raise InvalidOutput('split_unknown_line')
                return event[:match.start()].strip()
        return event
    events = [known(event) for event in events]
    if re.search(r'\[L\d+\]', shared) or wide(body) != wide(shared + ' '.join(events)):
        raise InvalidOutput('split_text_changed')
    used = set()
    def once(match):
        # A marker written twice stays where it first stands; the space before the one that goes goes too ("he says
        # again.", not "he says again .").
        if match.group(1) in used:
            return ''
        used.add(match.group(1))
        return match.group(0)
    events = [' '.join(re.sub(r'\s*(\[L\d+\])', once, event).split()) for event in events]
    keys = [plain(re.sub(r'\[L\d+\]', '', event)) for event in events]
    if any(len(event) > 4000 for event in events):
        raise InvalidOutput('split_event_length')
    if any(key and (key in plain(shared) or key == plain(body)) for key in keys):
        raise InvalidOutput('split_event_repeats_shared')
    # Each part sentence is taken for the description sentence most of its words come from.
    described = sentences(body, lines)
    # Words in many of the sentences ("the", "potter") make a sentence in other words look like one it is not.
    words = [sentence_words(sentence) for sentence in described]
    common = {word for word in set().union(*words) if sum(word in each for each in words) > max(1, len(words) / 3)}
    words = [each - common for each in words]
    marked = [next((i for i, sentence in enumerate(described) if '[L%d]' % n in sentence), None)
              for n in range(1, len(lines) + 1)]
    # The description writes the scene, then the shot and the sound, then the story. What comes before the shot and
    # sound sentences that come before the sentence the parts start from is the scene, and stays in Shared for every
    # part (12-09: "Behind the potter, wooden shelves...", "Static medium shot", "Sound: the low hum of the wheel"
    # played in Part 1 only). Story the model left in Shared after them still opens Part 1. The parts start from
    # the sentence their first traced one comes from: a later part that carries on in its own words ("passes
    # beneath a birch trunk") can come nearest a scene sentence. A description that opens with the shot and the sound
    # writes its scene right after them: its first sentence about neither is the scene, as the first sentence is when
    # the scene comes first (12-09 L4: "远景，手持镜头。声音：海浪……。一位穿绿色雨衣的年轻女子……" moved the woman and the pier into
    # Part 1). Only that one sentence, and only when it brings someone or something in ("A potter...", "一位..."):
    # after a framing that already set the scene ("A wide shot of an old potter at a wheel. He pulls the clay up.",
    # "Static medium shot. The potter pulls..."), the next sentence is the opening action, and story the model left
    # in Shared opens Part 1 instead of repeating in every part.
    first = next((index for index in sources([piece for event in events for piece in sentences(event)], words, common,
                                             marked) if index is not None), 0)
    scene = next((index for index in range(first) if not filming(described[index])), -1)
    if scene > 0 and not BRINGS_IN.match(described[scene]):
        scene = -1
    opens = max(1 + scene, 1 + max((index for index in range(first) if filming(described[index])), default=0))
    # Story clauses, each with whether it stands in the first half of the description. The framing clause of a story
    # sentence ("Static medium shot, she lifts the bowl.") is the shot.
    told_at, story = 0, []
    for index, sentence in enumerate(described):
        for piece in clauses(sentence):
            said = plain(re.sub(r'\[L\d+\]', '', piece))
            if index >= opens and not filming(sentence) and not filming(piece) and action(said):
                story.append((said, told_at < len(body) / 2))
            told_at += len(piece)
    if not 20 <= len(shared) <= 4000:
        raise InvalidOutput('split_shared_length')
    def placed_twice(piece):
        return action(plain(piece)) and any(plain(piece) in key for key in keys)
    def told(piece):
        return next((early for words, early in story if action(plain(piece))
                     and (plain(piece) in words or words in plain(piece))), None)
    if strict and any(placed_twice(piece) for piece in clauses(shared)):
        raise InvalidOutput('split_action_placed_twice')
    join = '' if wide(shared) else ' '
    kept = [piece for piece in clauses(shared) if not placed_twice(piece) and told(piece) is None]
    # Story the model left in Shared alone: its first half opens the video, the rest is not repeated.
    opening = [piece for piece in clauses(shared) if not placed_twice(piece) and told(piece)]
    taken = len(kept) < len(clauses(shared))
    shared = ' '.join(join.join(kept).split()).rstrip(',，;；')
    if taken and shared and not re.search(r'[.!?。！？…]["”’』」)]*$', shared):
        shared += '。' if join == '' else '.'  # "Close-up." before the part, not "Close-up She lifts".
    leading = 0  # Sentences of story moved from Shared to the opening of Part 1.
    if opening:
        lead = ' '.join(join.join(opening).split()).rstrip(',，;；。.') + ('。' if join == '' else '.')
        events[0] = join.join([lead[:1].upper() + lead[1:], events[0]]).strip()
        keys[0] = plain(re.sub(r'\[L\d+\]', '', events[0]))
        leading = len(sentences(lead))
    seen, cleaned = [], []
    for event, key in zip(events, keys):
        if any(key in earlier for earlier in seen):
            key = ''
        seen.append(key)
        cleaned.append(event if key else ' '.join(re.findall(r'\[L\d+\]', event)))
    events = cleaned
    # A story longer than the video has parts: the model told its first events, one a part, and stopped (12-09,
    # L4-mm-*-a16-p8). What the description tells after the last sentence the parts come from, and Shared does not
    # hold, is the end of the story it left out. Strict asks again and says where the answer stopped; otherwise the
    # end is told after the model's parts, the parts and the left-out sentences shared out over the video in order.
    # Sentences the model wrote after the last one traced to the description stand for as many of what follows it,
    # in its own words.
    pieces = [piece for event in events for piece in sentences(event)]
    traced = sources(pieces, words, common, marked)
    last = max((at for at, index in enumerate(traced) if index is not None), default=None)
    held, dropped = set(sources(clauses(written), words, common)), []
    if last is not None:
        reworded = sum(len(sentence_words(piece)) >= 2 for piece in pieces[last + 1:])
        after = max(index for index in traced if index is not None) + 1
        dropped = [sentence for index, sentence in enumerate(described[after:], after) if index not in held
                   and action(plain(re.sub(r'\[L\d+\]', '', sentence)))][reworded:]
    if dropped and notes is not None:
        notes['dropped'] = dropped
    if dropped and strict:
        raise InvalidOutput('split_dropped_tail')
    if last is not None and not dropped and not enhanced:
        events = as_written(events, traced, described, held, shared)
    if dropped:
        placed = set(re.findall(r'\[L\d+\]', ' '.join(events)))
        def unsaid(sentence):
            # A line the model already placed is said there; the sentence still ends ("... and says." not "... and
            # says He leaves").
            kept = re.sub(r'\s*(\[L\d+\])', lambda m: '' if m.group(1) in placed else m.group(0), sentence).strip()
            if kept == sentence.strip() or re.search(r'[.!?。！？…]["”」』]?$|\[L\d+\]$', kept):
                return kept
            kept = kept.rstrip(' ,;:，；：、')
            return kept + ('。' if wide(kept) else '.') if kept else kept
        pieces = []
        for event in events + [unsaid(sentence) for sentence in dropped]:
            if not re.sub(r'\[L\d+\]', '', event).strip():
                if pieces and event.strip():
                    pieces[-1] = pieces[-1] + ' ' + event.strip()  # A line on its own stays with the story before it.
                continue
            pieces.append(' '.join(event.split()))
        if len(pieces) <= len(events):
            events = pieces + [''] * (len(events) - len(pieces))  # Spread below, as a story the model told in full.
        else:
            events = [''] * len(events)
            for piece, part in zip(pieces, allot([weight(piece, lines) for piece in pieces], value['seconds'])):
                events[part] = join.join(each for each in (events[part], piece) if each)
    # A story shorter than the video: the model told it in the first parts and left the rest empty, or did not
    # write them. Its sentences are spread over the video, each followed by parts that carry on quietly, so the
    # story lasts the whole video instead of ending early; the number of parts and their seconds stay. A part that
    # tells several sentences (the whole story in Part 1) gives each its own place.
    own = [event for event in events if re.sub(r'\[L\d+\]', '', event).strip()]
    spread = 0 < len(own) < len(events) and own == events[:len(own)] and not ''.join(events[len(own):]).strip()
    if spread:
        pieces, events = [piece for event in own for piece in sentences(event, lines)], [''] * len(events)
        pieces[:leading + 1] = [join.join(pieces[:leading + 1])]  # Story moved from Shared opens the first one.
        for piece, part in zip(pieces, allot([weight(piece, lines) for piece in pieces], value['seconds'])):
            events[part] = join.join(each for each in (events[part], piece) if each)
    if not re.sub(r'\[L\d+\]', '', events[0]).strip() or strict and not spread and not all(
            re.sub(r'\[L\d+\]', '', event).strip() for event in events):
        raise InvalidOutput('split_empty_part')
    # A part with far more of the story than the others plays only a few of its events in its seconds: asked again
    # after stopping early, the model put the rest of a 16-event story in its last part ([1,1,1,1,1,1,1,9], 12-09).
    # The sentences after Part 1 are then shared out over the video in order. Far more is over twice the even share
    # and at least four (three still fit a part's seconds); the model's own uneven answers in the A/B stayed at 1.5
    # times or less. Part 1 is not counted as piled and opens the video as written: it can open with story moved from
    # Shared. Counting it changes none of the 909 recorded answers (12-09: Part 1 holds one sentence in 769, none is
    # over twice the even share); it was left out when the scene still moved into Part 1 (three to six sentences, 210
    # of them over).
    count = [sum(bool(re.sub(r'\[L\d+\]', '', piece).strip()) for piece in sentences(event, lines)) for event in events]
    if max(count[1:], default=0) >= 4 and max(count[1:]) > 2 * sum(count) / len(events):
        pieces = [events[0]]
        for piece in (piece for event in events[1:] for piece in sentences(event, lines)):
            if not re.sub(r'\[L\d+\]', '', piece).strip():
                pieces[-1] = join.join([pieces[-1], piece.strip()])  # A line on its own stays with its sentence.
                continue
            pieces.append(piece)
        events = [''] * len(events)
        for piece, part in zip(pieces, allot([weight(piece, lines) for piece in pieces], value['seconds'])):
            events[part] = join.join(each for each in (events[part], piece) if each)
    events = put_back_lines(events, body, lines, strict=strict) or events
    placed = [int(n) for event in events for n in re.findall(r'\[[LP](\d+)\]', event)]
    if placed != list(range(1, len(lines) + 1)) and strict:
        raise InvalidOutput('split_lines_order')
    if placed != list(range(1, len(lines) + 1)):
        # The model reordered a line, or left one out where its sentence cannot be found: keep its events, place the
        # lines by time.
        events = [' '.join(re.sub(r'\s*\[[LP]\d+\]\s*[:：,，]?', ' ', event).split()).rstrip(':：,，') for event in events]
        for number, part in enumerate(place_lines(body, lines, value['seconds']), 1):
            events[part] = (events[part] + ' [P%d]' % number).strip()
    events = [without_lone_speech(event, body, lines) for event in events]
    def restore(words):
        # [L] stands where the model put a line in its own words; [P] where code placed it. A full stop the model
        # copied after the marker of a line that ends with its own goes (the model was shown one, see ended_lines).
        def put(m):
            line = lines[int(m.group(2)) - 1]
            return (line if m.group(1) == 'L' else spoken(line, shared)) + ('' if line_ends(line) else m.group(3))
        return re.sub(r'\[([LP])(\d+)\]([.。]?)', put, words)
    parts = []
    for index, event in enumerate(events):
        words = ' '.join(([CONTINUE] if index or value.get('continued') else []) + ([shared] if shared else []) +
                         [restore(event) if re.sub(r'\[[LP]\d+\]', '', event).strip() else
                          (restore(event) + ' ' + quiet(body)).strip()])
        if sound:
            words = 'integrated_multimodal_description: [Shot 1] ' + words + '\n\n' + sound
        parts.append(defined + words)
    if notes is not None:
        notes['spread'] = spread
    return parts


# What stands before a speech verb and names who speaks: "a little girl in yellow", "Tom", 一位老人. A pronoun, a
# connective or a manner ("then she turns", 边跑边, 笑着) names nobody new.
EN_NAMES = re.compile(r"(?:(?i:and|then|where|while|as|but|so)\s+)*(?:(?i:a|an|the|two|three|four|some|one|another)\s|"
                      r"(?!(?:Then|And|Suddenly|Finally|He|She|They|It|We|You|I)\b)[A-Z]\w)")
CJK_NO_NAME = re.compile('他|她|它|我|你|彼|然后|接着|随后|并|同时|边|一边|又|再|最后|忽然|突然|于是|还|也|对|朝|向|笑|看着|转|回头|'
                         '抬头|低头|挥|大声|小声|轻声|高声|低声|开心|高兴|兴奋|微笑')
CJK_MANNER = re.compile('(?:(?:大声|小声|轻声|高声|低声|开心|高兴|兴奋|微笑着|笑着|激动|认真|温柔|轻轻|慢慢)[地的]?'
                        '|(?:对着?|朝着?|向着?)[^，,]{0,4})$')
# Quoted words that are writing or a name: after a word for either (a sign reads "OPEN", 名叫“年糕”) or before a thing
# that carries writing (an "EXIT" sign, “老街馄饨”的招牌).
WRITTEN_RIGHT_BEFORE = re.compile(r'\b(?:words?|letters|logos?)$', re.I)  # "the word", not "reads a letter aloud".
# What someone writes, and a quote that is called characters right after it: 写一个很大的“福”字, paints "LUCK" on the wall.
IS_WRITTEN = re.compile(r'(?:[写寫刻绣繡][^，,。]{0,8}?[的下上出个個着著了成]|\b(?:writes?|paints?|carves?|spells?|embroiders?|writing|painting|carving|spelling))$', re.I)
WRITTEN_SIGNS = re.compile('[一二两兩三四五六七八九十几幾]?[个個]?[大小]?字(?!幕)')
CARRIES_WRITING = re.compile(r'(?:signs?|banners?|posters?|logos?|labels?|buttons?|stickers?)\b|的?(?:招牌|牌子|字样|横幅|'
                             r'海报|标志|标签|按钮)', re.I)


def speech_start(text, limit):
    """Where the opening has to stop: the first [L] marker, or the first quoted words before `limit` that are neither
    writing nor a name (a dog, "Biscuit", sleeps; “海鸥号”的船长). No list of speech verbs is long enough, so any other
    quoted words are taken for a line: leaving a quoted name out of the repeats costs less than a line said in every
    part."""
    found = re.search(r'\[L\d+\]', text)
    end = found.start() if found else len(text)
    for quote in QUOTED.finditer(text):
        if quote.start() >= min(end, limit):
            break
        words = next(group for group in quote.groups() if group is not None).strip()
        before = text[max(0, quote.start() - 40):quote.start()].rstrip()
        lead = before.rstrip(' :：,，')
        after = text[quote.end():quote.end() + 24].lstrip()
        if (SIGN_SAYS.search(lead) or any(len(lead) - m.end() <= 6 for m in WRITING.finditer(lead))
                or WRITTEN_RIGHT_BEFORE.search(lead) or CARRIES_WRITING.match(after) or IS_WRITTEN.search(lead) or WRITTEN_SIGNS.match(after)):
            continue
        named = after.startswith('的') or before.endswith((',', '，')) and after.startswith((',', '，'))
        if named and words and words[-1] not in SENTENCE_END + '…,，、—':
            continue
        return quote.start()
    return end


def without_verb(clause):
    """The clause that leads into a line, up to its speech verb."""
    found = EN_SPEECH.search(clause)
    cut = found.start() if found else len(clause)
    # A Chinese or Japanese speech verb stands right before its line; the nearest one counts (讲台上说).
    tail = max(0, len(clause) - 6)
    verbs = [(m.end(), m.start()) for verb in CJK_SPEECH + CJK_STRONG
             for m in re.finditer(re.escape(verb) + ('(?![台桌座堂])' if verb == '讲' else ''), clause) if m.start() >= tail]
    if verbs:
        cut = min(cut, min(start for end, start in verbs if end == max(verbs)[0]))
    cut = min([cut] + [m.start() for m in SPEECH_VERB.finditer(clause) if len(clause) - m.end() <= 24
                       and (m.group().lower() not in AFTER_SPEECH_ENGLISH or other_language(clause))])
    clause = re.sub(r'(?:\s+(?:and|then|who|as|while|with|to|at|et|und|y|e|и|і|ve))*[\s,，;；:：]*$', '', clause[:cut], flags=re.I)
    return CJK_MANNER.sub('', clause)


# An opening whose subject is a pronoun names nobody: said again, it only acts the same moment out after every join.
SUBJECT_PRONOUN = re.compile(
    r"(?:(?:and|but|so|then|now|next|later|suddenly|slowly|finally|meanwhile)\b[\s,]*|然后|接着|随后|突然|忽然|只见|这时)*"
    r"(?:(?:he|she|they|it(?!['’]s\b|\s+(?:is|was|snows|rains)\b)|elle|elles|ils|er|sie|él|ellos|ellas|он|она|они|він|вона|вони)\b"
    r"|[他她它]们?(?!的)|彼女?ら?(?![の方岸])|(?:그|그녀|그들)(?:는|은|가|이)(?!\w))", re.I)
ENGLISH_SELF = re.compile(r'(?:I(?!\s+\w+i\b)|You)\b')  # Not the Italian article: "I cani".
# A clause that only says when, where or how, so the subject comes after it: "In a snowy forest, he", “清晨，她”.
# A name may end like an adverb (Emily, King Arthur) or be as short as one (小丽跳舞), so neither says so by itself.
LEAD_IN = re.compile(
    r"(?:(?:in|on|at|under|beneath|inside|outside|by|near|after|before|during|with|without|as|when|while|from|beside|"
    r"behind|across|along|through|over|amid|early|late|then|now|later|suddenly|slowly|finally|meanwhile|next)\b"
    r"|(?:one|that|every|the next) (?:day|night|morning|evening|afternoon)\b|\w+(?:ing|ly)[，,]$"
    r"|\w+ly \w+ing\b|\w+ing (?:out|in|on|at|into|onto|up|down|over|under|through|across|along|by|with|from|to|toward|"
    r"towards|around|behind|beside|near|off|back|away|a|an|the|his|her|their|its)\b"
    r"|(?:清晨|早晨|早上|上午|中午|下午|傍晚|黄昏|黎明|夜晚|深夜|晚上|第二天|次日|不久|片刻后|这天|那天|一天|某天|然后|接着|随后|突然|忽然|这时|此时)[，,]$"
    r"|(?:在|当|随着)|[^，,在着了站坐走跑躺蹲]*(?:里|中|时|时分|时候|之后|下|边)[，,]$)", re.I)


def pronoun_subject(opening):
    for clause in clauses(opening):
        if SUBJECT_PRONOUN.match(clause) or ENGLISH_SELF.match(clause) and not other_language(opening):
            return True
        if not LEAD_IN.match(clause):
            break
    return False


# A new time of day, weather or place: what is written there is another scene than the one the video opened with.
NEW_SCENE = re.compile(
    r"\b(?:dawn|sunrise|morning|noon|midday|afternoon|sunset|dusk|twilight|evening|night(?:fall)?|midnight|rain(?:s|ing|y)?|snow(?:s|ing|y)?|storm(?:s|y)?|"
    r"fog(?:gy)?|indoors|outdoors|(?:years?|months?|weeks?|days?|hours?)\s+later|(?:next|following)\s+(?:day|morning|night|scene)|elsewhere|meanwhile)\b|"
    r"[清凌]晨|黎明|早[晨上]|[上中下]午|正午|傍晚|黄昏|黃昏|日[出落]|夕阳|夕陽|夜[里裡晚间間色深]|深夜|午夜|晚上|入夜|天[亮黑]|[下大小暴]雨|雨[天夜中后後]|[下大]雪|雪[天地]|"
    r"起[风風雾霧]|[雾霧]中|第二天|次日|[翌隔]天|多年[后後]|[年月周天][后後以]|[室屋][内內外里裡]|另一[边邊处處]|与此同时|與此同時", re.I)
# How near or far something is seen: the words that open a shot.
SEEN_FROM = re.compile(r"\bclose-?\s?ups?\b|\b(?:wide|medium|full|long|tracking|aerial|overhead|establishing|static|low[\s-]angle|high[\s-]angle|two|over-the-shoulder)[\s-]+(?:shot|view)s?\b|"
                       r"[特大][写寫]|[全中近远遠]景|[俯仰航]拍", re.I)
# A time line that is only what somebody says, as timed_prompt writes it: nothing is seen there to be told again.
SPEECH_LINE = re.compile(r'[^\n.。!！?？]{1,16}\(S\d+\) begins saying:')
SAME_ONE = re.compile(r"(?:(?:and|but|then|now|next|later|suddenly|slowly|finally)\b[\s,]*)*(?:the|this|that|these|those|both|his|her|their|its)\s", re.I)


def in_common(one, other):
    """Whether two descriptions name something alike: two characters in a row (小美), or a word of four letters and more (Anna)."""
    def names(text):
        return {run[at:at + 2] for run in re.findall('[\u3400-\u4dbf\u4e00-\u9fff]+', text) for at in range(len(run) - 1)} | \
            {word for word in re.findall(r'[^\W\d_\u3400-\u9fff]{4,}', text.lower()) if word not in ('with', 'that', 'this', 'from', 'they', 'then', 'into', 'over')}
    return bool(names(one) & names(other))


# What tells how the list is written or how long the video is, not what is seen: it is said to nobody but the writer.
ABOUT_THE_LIST = re.compile(r"\||^\W*《[^》]*》\W*$|\b(?:shot\s*list|story\s*board|script|running\s+time|(?:total|full)\s+(?:length|duration|time)|as\s+follows|\d+\s*(?:s|sec|seconds?|min|minutes?))\b|"
                            r"总长|總長|时长|時長|全长|全長|按.{0,6}[顺順]序|如下|以下|分[镜鏡][头頭]?[表脚腳]|每[个個][镜鏡][头頭]|[\d一二两兩三四五六七八九十]+\s*(?:秒|分[钟鐘])", re.I)


def for_all_parts(words, most=160):
    """What is written for the whole video, to be said in each part: who is in it and how it looks, sentence by sentence up to
    `most` characters of Chinese or twice as many letters, without what is spoken."""
    kept, room = [], most if wide(words) else 2 * most
    for number, sentence in enumerate(sentences(' '.join(words.split()))):
        if ABOUT_THE_LIST.search(sentence):
            continue
        said = opening_words(sentence) if not number or QUOTED.search(sentence) or '[L' in sentence else sentence
        if said and (not kept or sum(map(len, kept)) + len(said) <= room):
            kept.append(said)
    return ' '.join(kept)


def leans_on(words, opening):
    """Whether what is told now needs `opening` to say who it is about: a pronoun, "the girl", or somebody named there (女孩), and no
    new time or place of its own."""
    if pronoun_subject(words):
        return True
    if NEW_SCENE.search(words):
        return False
    if wide(words):
        return in_common(words, opening)
    return any(SAME_ONE.match(clause) for clause in clauses(words)[:2])


def opening_words(body):
    """Who and where a description opens with, to be said again in every part: its opening sentence up to its first
    spoken or quoted line, without the verb that brings the line in. '' when the opening is only a line, or names its
    subject by a pronoun alone."""
    body = ' '.join(body.split())
    sentence = sentences(body)[0]
    trailed = re.split(r'(?<=…)\s*(?=[A-Z\u4e00-\u9fff])', sentence)  # "up the stairs… He lights the lamp."
    if len(trailed) > 1:
        sentence = trailed[0].rstrip('… ')
    at = speech_start(body, len(sentence))  # The whole description: a quoted line may run past its first sentence.
    if at < len(sentence):
        head = sentence[:at].rstrip(' :：,，')
        if not head:
            return ''
        last = clauses(head)[-1]
        before = head[:head.rfind(last)]
        said = without_verb(last)
        names = (said and not CJK_NO_NAME.match(said)) if re.search('[\u3040-\u30ff\u4e00-\u9fff]', said) \
            else said and other_language(body) or EN_NAMES.match(said)  # Keeping too much costs less than losing who.
        # A clause that names nobody goes with the line, when the clauses before it say enough by themselves.
        sentence = before + said if names or not action(plain(before)) else before
        sentence = re.sub(r'[\s,，;；:：]*$', '', sentence)
        if re.search(r'(?<![\w])(?:he|she|they|it|we|you|i)$', sentence, re.I):
            return ''  # "Smiling, she says …": a pronoun left alone names nobody.
    sentence = sentence.strip()
    if len(plain(QUOTED.sub('', sentence))) < (2 if wide(sentence) else 3):  # Only speech.
        return ''
    if pronoun_subject(sentence):
        return ''
    if sentence.rstrip('”"’』」)')[-1:] in SENTENCE_END:
        return sentence
    return sentence.rstrip(',，;；:：') + ('。' if wide(sentence) else '.')


def dialogue_line(line):
    """A spoken line as H3 dialogue: H3 reads quoted words as writing on screen. The words stay as written."""
    found = QUOTED.fullmatch(line)
    if not found:
        return line
    words = next(group for group in found.groups() if group is not None).strip()
    return '<d>[%s] %s</d>' % (language(words), words)


def allot(sizes, seconds):
    """The part each piece of a story goes to, in order. Fewer pieces than parts are spread evenly over the video;
    otherwise each part takes the pieces whose middle falls in its share of the video, at least one each."""
    count = len(seconds)
    if len(sizes) <= count:
        return [index * count // len(sizes) for index in range(len(sizes))]
    owner, total, ends, clock, done = [], max(1, sum(sizes)), [], 0., 0
    for length in seconds:
        clock += length
        ends.append(clock / sum(seconds))
    for index, size in enumerate(sizes):
        middle = (done + size / 2) / total
        done += size
        part = next(n for n, end in enumerate(ends) if middle <= end or n == count - 1)
        low = owner[-1] if owner else 0
        # Room for every later part to get one piece, and no part skipped while pieces remain.
        part = max(low, count - (len(sizes) - index), min(part, low + 1 if owner else 0))
        owner.append(part)
    return owner


def order_split(value):
    """Part texts when the prompt model cannot sort the description: its sentences in order, each in one part.

    The opening sentence (who and where, without speech) is said again in every part: a part that names no subject
    draws whatever the last frames suggest. Everything else is said once, so no part plays the story again; a spoken
    line ends its sentence unless the sentence goes on after it. A part between sentences carries on from the previous
    one without speech. A description with times is split by them (timed_split); shot labels without one are left out.
    """
    timed = timed_split(value, {}, alone=True)
    if timed is not None:
        return timed
    said = []
    defined, source = defined_apart(value['text'])
    body, sound, lines = part_source(source, said)
    body, sound = re.sub(r'\[Shot \d+\]\s*', '', timeless(body, lines, 1000 * sum(value['seconds']))), sound_of(sound)
    pieces = sentences(body, lines)
    count = len(value['seconds'])
    if not pieces:
        raise ValueError('invalid_prompt')
    # A short story is spread over the video instead of ending early; a longer one goes by its sentences' sizes.
    owner = allot([weight(piece, lines) for piece in pieces], value['seconds'])
    events = [[] for _ in range(count)]
    for piece, part in zip(pieces, owner):
        events[part].append(piece)
    opening = opening_words(body)
    parts = []
    for index, event in enumerate(events):
        # A part with no sentence of its own goes on quietly instead of inventing speech.
        words = re.sub(r'\[L(\d+)\]', lambda m: dialogue_line(lines[int(m.group(1)) - 1]) if said[int(m.group(1)) - 1] else lines[int(m.group(1)) - 1], ' '.join(event)) or quiet(body)
        words = ' '.join(([CONTINUE] if index or value.get('continued') else []) +
                         ([opening] if index and opening else []) + [words])
        if sound:
            words = 'integrated_multimodal_description: [Shot 1] ' + words + '\n\n' + sound
        parts.append(defined + words)
    return parts


# The six sections of a prompt written for references. Only the description has the shots; the others are about the whole video.
SECTION = re.compile(r'(?m)^[ \t]*(subject_definitions|summary|retention_analysis|detailed_description|overall_soundscape|non_diegetic_music)[ \t]*[:：][ \t]*', re.I)
OF_ALL_SHOTS = re.compile(r'[ \t]*[(（](?:appears|appearing|seen|heard|used|active)\s+(?:only\s+)?in[ \t]+\[Shot[^)）]*[)）]'
                          r'|[ \t]*[(（][^()（）\n]{0,8}(?:出现|出現|出场|出場|登场|登場|用)(?:在|于|於)[ \t]*[\[［](?:Shot|镜头|鏡頭)[^)）]*[)）]', re.I)
PLAIN_CLOCK = re.compile(r'(?<![\w:.])(\d{1,3})\.(\d{3})(?![\w:]|\.\d)')


def by_sections(value):
    """(the request with only what is told shot by shot, a function that puts the other sections around each part's text) for a
    prompt with a detailed_description; (value, None) for any other. What is said about the people, the pictures and the voices
    stands in every part as it was written: the numbers of the shots, which each part counts anew, are left out of it, and of
    the summary only how it opens is told again, since all of it would be played in each part."""
    text = value['text'].strip() if isinstance(value['text'], str) else ''
    names = re.match(r'[^\n]{1,400}?\s(?=subject_definitions: )', text)      # the words of a LoRA
    front, text = (names.group(0), text[names.end():]) if names else ('', text)
    found = list(SECTION.finditer(text))
    told = {}
    for match, after in zip(found, [*(each.start() for each in found[1:]), len(text)]):
        told.setdefault(match.group(1).lower(), []).append(text[match.end():after].strip())
    if len(told.get('detailed_description', ())) != 1 or 'integrated_multimodal_description:' in text:
        return value, None
    front += text[:found[0].start()]
    scene = told['detailed_description'][0]
    # 13.020 is a time where the shots are timed so: "In the coda (13.020-20.000) no voice is heard."
    end = round(1000 * sum(value['seconds']))
    known = {timed_ms(*match.groups()) for match in _ANY.finditer(scene)}
    def clock(match):
        at = 1000 * int(match.group(1)) + int(match.group(2))
        return timed_prompt.clock(at) if at in known and at <= end else match.group(0)
    told = {name: '\n'.join(filter(None, words)) if name == 'detailed_description' or not known
            else PLAIN_CLOCK.sub(clock, '\n'.join(filter(None, words))) for name, words in told.items()}
    sound = ''.join('\n\n%s: %s' % (name, told[name]) for name in ('overall_soundscape', 'non_diegetic_music') if name in told)
    speech, nobody = bool(split_source(scene)[2]), quiet(SPEAKER.sub('', scene))    # in the language it is described in

    def whole(name, words):
        if name == 'summary':
            kind = re.match(r'\s*\[[^\]\n]{1,80}\]\s*', words)
            kind, words = (kind.group(0).strip(), words[kind.end():]) if kind else ('', words)
            opening = next(iter(sentences(' '.join(words.split()))), '') if words.strip() else ''
            # One with a time or a line in it is something that happens, once.
            return ' '.join(filter(None, (kind, '' if spoken_lines(opening) or timeless(opening, (), end) != opening else opening)))
        return timeless_lines(OF_ALL_SHOTS.sub('', words), end)
    around = {name: whole(name, told[name]) for name in ('subject_definitions', 'summary', 'retention_analysis') if name in told}

    def part(words):
        words = words.strip()
        words = words[len('integrated_multimodal_description:'):].strip() if words.startswith('integrated_multimodal_description:') else words
        cut = SOUND_SECTIONS.search(words)
        words, heard = (words[:cut.start()], words[cut.start():]) if cut else (words, '')
        if speech and not split_source(words)[2] and nobody not in words:
            words += ' ' + nobody       # a voice is described above, and nobody uses it here
        # The sections in the order they were written; the description and the sound follow.
        return front + ''.join('%s: %s\n\n' % (name, around[name]) for name in told if around.get(name)) + 'detailed_description: ' + words + heard
    return dict(value, text='integrated_multimodal_description: ' + scene + sound), lambda parts: [part(words) for words in parts]


def timeless_lines(text, end):
    """Each line without the times of the whole video, for what every part says."""
    return '\n'.join(timeless(line, (), end) if re.search(r'\d:\d', line) else line for line in text.split('\n'))


SOUND_SECTIONS = re.compile(r'\n\n(?:overall_soundscape|non_diegetic_music):')
SENTENCE_END = '.。!！?？'


def own_words(texts):
    """Where each split part's own events stand in its text: [start, end] in UTF-16 units, or None.

    The continuation sentence, the shared description, subject definitions, LoRA trigger words and sound
    sections are put there by code and are the same in every part; the page shows and edits only the rest.
    The shared description is what the parts start with in common, up to a sentence end before a space.
    """
    starts, ends = [], []
    for text in texts:
        found = SOUND_SECTIONS.search(text)
        ends.append(found.start() if found else len(text))
        at = text.find(CONTINUE + ' ')
        starts.append(at + len(CONTINUE) + 1 if at >= 0 else None)
    # The opening part has no continuation sentence; what stands before it elsewhere comes first there too.
    lead = next((texts[i][:at - len(CONTINUE) - 1] for i, at in enumerate(starts) if at is not None), None)
    if lead is not None and starts and starts[0] is None and texts[0].startswith(lead):
        starts[0] = len(lead)
    known = [texts[i][at:ends[i]] for i, at in enumerate(starts) if at is not None and at <= ends[i]]
    if len(known) < 2:
        return [None] * len(texts)
    common = known[0]
    for words in known[1:]:
        common = common[:next((i for i, (a, b) in enumerate(zip(common, words)) if a != b), min(len(common), len(words)))]
    def whole_sentence(words):
        # A whole sentence, not one word: at least two words, where each CJK character is a word of its own.
        return len(re.findall(r'[぀-ヿ㐀-鿿가-힯]|[^\W\d_]+', words, re.UNICODE)) >= 2
    shared = next((k for k in range(len(common), 0, -1) if common[k - 1] in SENTENCE_END
                   and whole_sentence(common[:k])
                   and all(len(words) == k or words[k] == ' ' for words in known)), None)
    if shared is None:
        return [None] * len(texts)
    def units(text, index):
        return len(text[:index].encode('utf-16-le')) // 2
    spans = []
    for text, at, end in zip(texts, starts, ends):
        if at is None or at > end or not text[at:end].startswith(common[:shared]):
            spans.append(None)
            continue
        begin = at + shared + 1
        # A part with nothing of its own shows the shared description it repeats.
        spans.append([units(text, at), units(text, end)] if begin >= end
                     else [units(text, begin), units(text, end)])
    return spans


def validate_parts(parts, value):
    """Worker output shape for a split job: one non-empty text per part."""
    if not isinstance(parts, list) or len(parts) != len(value['seconds']):
        raise InvalidOutput('parts_count')
    if any(not isinstance(part, str) or not 40 <= len(part) <= 20000 for part in parts):
        raise InvalidOutput('parts_length')
    return parts


# What the retry says about the first answer, by the check it failed: greedy decoding answers the same request the same.
SPLIT_REASONS = {
    'split_dropped_tail': ('Your answer stopped before the end of the description and left out {dropped} and what '
                           'follows. Tell the whole description: when it has more events than the video has parts, put '
                           'several events in each part, in order, about as many in each part.'),
    'split_empty_part': 'In your answer a part had nothing of its own.',
    'split_labels_lost': 'Your answer left out who or what is meant: copy every <...> label, and into Shared too.',
    'split_sections': 'Your answer did not have the Shared line and one line for each part.',
    'split_action_placed_twice': 'In your answer an action stood in Shared as well as in a part.',
    'split_event_repeats_shared': 'In your answer an action stood in Shared as well as in a part.',
    'split_lines_order': 'In your answer the [L] markers were not each copied once and in order.',
}


SPLIT_RETRY = ('Answer again with exactly one "Shared:" line and the "Part N:" lines, every [L] marker exactly once '
               'and in order, and no marker in Shared. Shared holds no action, and every part has something of its '
               'own that no other part repeats.')


def split_retry(value, reason=None, dropped=None):
    """SPLIT_RETRY, without the markers for a description without spoken lines (see split_instruction), after what
    was wrong with the first answer (reason, the check it failed; dropped, the sentences it left out at the end)."""
    if part_source(defined_apart(value['text'])[1])[2]:
        again = SPLIT_RETRY
    else:
        again = ('Answer again with exactly one "Shared:" line and the "Part N:" lines. Shared holds no action, and '
                 'every part has something of its own that no other part repeats.')
    said = SPLIT_REASONS.get(reason)
    if not said:
        return again
    first = ' '.join(dropped[0].split())[:300] if dropped else ''
    return said.format(dropped='"%s"' % first if first else 'its end') + ' ' + again


# Reverse prompt: describe a video from frames shown with their times, then ask for its camera movement.
# The description is plain text for the user (or the model rewrite that follows); spoken lines are never
# transcribed by the model: the caller gives them and the code writes them back as <d>[Language] ...</d>.
REVERSE_FRAMES = (4, 32)
REVERSE_DEFAULT_FRAMES = 16
REVERSE_INPUT_TOKENS = 6500
REVERSE_OUTPUT_TOKENS = 450
REVERSE_CAMERA_TOKENS = 80
REVERSE_LINES = 12
REVERSE_DESCRIBE = ("Describe this video so that a text-to-video model can recreate it as closely as possible. Cover the "
                    "subjects and their appearance; what each subject does, in order, with rough times in seconds; the "
                    "setting, lighting, colours and style; and any visible text exactly, inside double quotes. Write one "
                    "paragraph of plain description, with no lists and no preamble, about 120 to 220 words.")
REVERSE_CAMERA = ("Look only at how the camera moves between the first frame and the last frame. Compare the size and "
                  "position of the main subject and the background in the first and last frames: if the subject grows "
                  "larger the camera pushes in; if it shrinks the camera pulls out; if the background slides sideways "
                  "the camera pans or tracks; if the viewing angle around the subject changes the camera orbits; if "
                  "nothing changes it is static. Answer with one sentence naming the camera movement and its direction.")


def reverse_request(value):
    """A file from ComfyUI's input folder, how many frames to look at, and the spoken lines the caller already has."""
    if not isinstance(value, dict) or set(value) - {'file', 'frames', 'lines', 'mode', 'language'} or value.get('mode', 'reverse') != 'reverse':
        raise ValueError('invalid_request')
    name, frames, lines = value.get('file'), value.get('frames', REVERSE_DEFAULT_FRAMES), value.get('lines', [])
    if not isinstance(name, str) or not name or len(name) > 1024:
        raise ValueError('unsupported_media')
    if type(frames) is not int or not REVERSE_FRAMES[0] <= frames <= REVERSE_FRAMES[1]:
        raise ValueError('invalid_request')
    if (not isinstance(lines, list) or len(lines) > REVERSE_LINES
            or any(not isinstance(line, str) or not plain(line) or len(line) > 400 for line in lines)):
        raise ValueError('invalid_request')
    language = value.get('language', 'en')
    if language not in ('en', 'zh'):
        raise ValueError('invalid_request')
    return dict(mode='reverse', file=name, frames=frames, lines=[line.strip() for line in lines], language=language)


REVERSE_IN_CHINESE = ' Write it in Chinese.'


def reverse_describe(value):
    """The description question, asking for Chinese when the page is in Chinese."""
    return REVERSE_DESCRIBE + (REVERSE_IN_CHINESE if value.get('language') == 'zh' else '')


def reverse_camera(value):
    return REVERSE_CAMERA + (REVERSE_IN_CHINESE if value.get('language') == 'zh' else '')


def reverse_text(description, camera, lines):
    """What the user sees: the description, the camera sentence, then each spoken line exactly as given."""
    parts = [description.strip(), camera.strip()]
    spoken = ' '.join('<d>[%s] %s</d>' % (language(line, description), line) for line in lines)
    if spoken:
        parts.append(spoken)
    return '\n\n'.join(part for part in parts if part)


def validate_reverse(text, value):
    """Worker output for a reverse job: text of a sensible length that keeps every given spoken line verbatim."""
    if not isinstance(text, str) or not 40 <= len(text.strip()) <= 20000:
        raise InvalidOutput('reverse_length')
    for line in value.get('lines', ()):
        if line not in text:
            raise InvalidOutput('reverse_line_missing')
    return text
