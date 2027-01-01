"""The recordings a part that continues a video speaks with.

When exactly one character with a recording speaks in it, that recording is sent and the prompt says whose it is
(continuation.given_voice). On NVIDIA a part takes all its sounds where one of them would not do: several people with
recordings speak, the prompt names a sound for something else than a voice, or the film it goes on from never heard the sound.
Otherwise the opening of the film stands in, as without recordings, and the prompt names none. Read from the prompt as it is sent, where people are <Subject N>, so every way of asking for a
video is judged by the same rule."""
import re

from .chain_store import VOICE_TAG
from .comfy_assets import cast_id
from .prompt_vlm import rules

# A person's definition as cast_mention.expand_cast and drama.subject_definitions write it, up to its pictures or its voice.
DEFINED = re.compile(r'<Subject (\d+)> is (?:[^<]|<(?!Subject|Picture|Audio))*'
                     r'(?:<Picture (\d+)>(?:[^.;<]|<Picture \d+>)*? its appearance(?:; <Audio (\d+)> is its voice)?|<Audio (\d+)> is its voice)\.')
# What a shot of a film adds about each voice (drama.ref2va).
KEPT_VOICE = re.compile(r"\n?<Audio \d+>: reference - the target references the voice timbre of <Audio \d+> for <Subject (\d+)>'s lines\.")
# A speaker of a film as drama.prompt writes one.
FILM_SPEAKER = re.compile(r'<Subject \d+>(?: with an? (?:[^<(.]|\((?!S\d)|\.(?! [A-Z])|<Subject \d+>)*voice)? \(S\d+\)')

# A line is a person's when its clause begins with them and goes on to a speech verb; whose any other line is, is not known.
# Here <Subject 1> is Zq1:   Then Ann with a warm voice (S1) turns to Ben and says softly:   接着安对本笑着说：
_START = r'\s*(?:[a-z]+_[a-z_]+: *)?(?:\[Shot \d+\] *)?(?:(?:[Tt]hen|[Aa]nd|接着|然后),? *)*Zq(\d+)(?: with an? (?:[\w-]+,? ){1,4}voice)?(?: ?\(S\d+\))?'
_NAME = r'(?:Zq\d+|[A-Z]\w+|him|her|them|the \w+)'
# How somebody says it (开心地说), and nobody else in it: 妈高兴地 after a name is another person.
_MANNER = r'(?:(?![地的他她它听等让看叫使令被把和与跟同及身旁边后前妈爸爹娘哥姐弟妹爷奶叔伯姨舅姑婆公妻夫友师员人们儿女孩童子客警医生板])[\u4e00-\u9fff])'
SPEAKS = [re.compile(_START + form + r'[\s:：,，]*') for form in (
    r'(?:,? (?:[a-z]+ly|then|and|begins|(?:turns|looks|smiles|nods)(?: (?:to|at) %s)?))*,? (?:%s|%s)(?: [a-z]+ly)*(?:(?: (?:to|at|a|à|zu))? %s)?(?: [a-z]+ly)*'
    % (_NAME, rules.SAID_VERBS, rules.SPEECH_VERBS, _NAME),
    r' *(?:[对向]Zq\d+|(?:微笑|笑|哭|轻|低|小|大|高)[着地声]*|先|又|再|回|'
    r'(?:面)?对着?镜头|看着镜头|开口|继续|接着|%s{1,3}地){0,5}(?:%%s)(?:着|道)?(?:Zq\d+)?' % _MANNER % '|'.join(rules.CJK_SPEECH + rules.CJK_STRONG))]
TOGETHER = re.compile(r'\b(?:together|along with|in unison)\b|一起|齐声|异口同声')
SIGN = re.compile(r'(?:\b(?:sign|banner|poster|screen|label|caption|title|text)s? (?:reads?|says?|shows?)|写着|写有|印着)[\s:：,，]*$', re.I)
_LINE, _END = re.compile(r'<(d|en|zh|ja|ko|cn)>.*?</\1>', re.S), re.compile(r'[.!?;。！？；\n]')


NAMED = re.compile(r'(?i)<\s*audio\s*\d+\s*>')


def unvoiced(text, speaker=None):
    """The prompt without its people's voices, for a part that sends no recording; `speaker`, a definition of it, keeps one.
    Only the sentences the program writes about voices are touched."""
    def person(found):
        said = VOICE_TAG.sub('', found[0])
        if speaker is None or found.start() != speaker.start():
            return said
        return (said[:-1] + '; ' if found[2] else said + ' ') + '<Audio 1> is its voice.'
    if speaker is None and KEPT_VOICE.search(text):
        text = text.replace('[reference generation + audio reference]', '[reference generation]', 1)
    kept = lambda found: re.sub(r'<Audio \d+>', '<Audio 1>', found[0]) if speaker and found[1] == speaker[1] else ''
    return KEPT_VOICE.sub(kept, DEFINED.sub(person, text))


def one_voice(text, rows, whole=None):
    """(the prompt, the row of the one recording to send or None). `rows`: the reference rows in use, in the order sent.
    `whole`: the description the part's text was split from. The split can put one person's pictures behind another's name,
    so a definition that no longer stands as it was written there is not followed."""
    from .generate import dialogue_reason
    silent = unvoiced(text)
    # A sound the prompt names in other words is not a voice: the one sound sent would be taken for it.
    if dialogue_reason(silent) is not None or NAMED.search(silent):
        return silent, None
    people, recorded = _people(text, rows, whole)
    # A shot of a film says for whose lines it brings the one recording, from its lines (drama.cast_references), and marks
    # each speaker (S1), (S2): all of them must be defined, or the recording would be lent to somebody else.
    kept = [int(found[1]) for found in KEPT_VOICE.finditer(text)]
    film = whole is None and len(kept) == 1 and len(FILM_SPEAKER.findall(silent)) == len(re.findall(r'\(S\d+\)', silent)) > 0
    who = set(kept) if film else _who_speaks(silent)
    if None in who or len(who & set(recorded)) != 1:
        return silent, None
    speaker, = who & set(recorded)
    return unvoiced(text, people[speaker]), recorded[speaker]


def all_sounds(text, rows, whole=None, *, foreign=False):
    """(the prompt, the rows of the sounds to send) of a part that takes any number of them. `foreign`: it goes on from a video
    that was made without these sounds, so its opening cannot stand in for one."""
    from .generate import dialogue_reason
    silent, given = one_voice(text, rows, whole)
    if given is not None:
        return silent, [given]
    heard = [row for row in rows if _heard(row)]
    if not heard:
        return silent, []
    people, recorded = _people(text, rows, whole)
    number = {speaker: next(at for at, other in enumerate(heard, 1) if other is row) for speaker, row in recorded.items()}
    # The numbers the prompt names must be those of the sounds that are sent, or one would be taken for another.
    named = {speaker: int(person[3] or person[4] or 0) for speaker, person in people.items()}
    if any(at and number.get(speaker) != at for speaker, at in named.items()):
        return silent, []
    if not NAMED.search(silent):
        # Without a line a sound nobody named made a part say words nobody wrote.
        if dialogue_reason(silent) is not None:
            return silent, []
        # As in one_voice, a line that is not plainly anyone's brings nobody's recording; a film names its speakers itself.
        kept = {int(found[1]) for found in KEPT_VOICE.finditer(text)}
        film = whole is None and kept and len(FILM_SPEAKER.findall(silent)) == len(re.findall(r'\(S\d+\)', silent)) > 0
        speaking = (kept if film else _who_speaks(silent)) & set(recorded)
        loose = [row for row in heard if not any(row is own for own in recorded.values())]
        if len(speaking) < 2 and not (loose and (foreign or len(heard) > 1)):
            return silent, []

    def person(found):
        at = number.get(int(found[1]))
        said = VOICE_TAG.sub('', found[0])
        return said if at is None else (said[:-1] + '; ' if found[2] else said + ' ') + '<Audio %d> is its voice.' % at
    return DEFINED.sub(person, text), heard


def request_voice(text, media):
    """(the prompt, the media, whether a recording is sent) of one video that continues another, from the inputs a
    generation reads (comfy_assets.connect_assets)."""
    from .media_request import MAX_REFERENCES
    from .continuation import references_supported
    if not isinstance(text, str):
        return text, media, False
    if references_supported():
        return _request_sounds(text, media)
    references = (media or {}).get('references') or []
    connected = (media or {}).get('_connected') or {}
    # A sound used as is is the video's own; no voice goes with it.
    own = (media or {}).get('_audio_use') == 'original' or any(row.get('use') == 'original' for row in references)
    # Its first and last frames go as pictures too (comfy_media.continued).
    pictures = sum(row['kind'] == 'image' for row in references) + sum((media or {}).get(name) is not None for name in ('first', 'last'))
    if own or pictures >= MAX_REFERENCES or set(connected) - {'reference_audio'}:
        return unvoiced(text), media, False
    rows = [dict(file=row['path'], use=row.get('use'), voice_only=row.get('voice_only'), at=index,
                 **({'cast': dict(id=row['cast'])} if 'cast' in row else {})) for index, row in enumerate(references)]
    text, given = one_voice(text, rows)
    if given is None:
        return text, media, False
    kept = [row for index, row in enumerate(references) if row['kind'] != 'audio' or index == given['at']]
    return text, dict(media, references=kept, _connected={}), True


def _request_sounds(text, media):
    """request_voice where a part takes any number of sounds, those of the node's own sockets too. What is not sent is left
    out of the media, so that everything in it is used."""
    from .comfy_assets import REFERENCE_INPUTS
    references, connected = (media or {}).get('references') or [], (media or {}).get('_connected') or {}
    rows = [dict(file=row['path'], use=row.get('use'), voice_only=row.get('voice_only'), at=index,
                 **({'cast': dict(id=row['cast'])} if 'cast' in row else {})) for index, row in enumerate(references)]
    # As they are sent (comfy_media.export): the sockets after the panel, a batch as that many pictures, the sound last.
    for name in REFERENCE_INPUTS:
        shape = getattr(connected.get(name), 'shape', ())
        rows += [dict(file='socket.png')] * (0 if connected.get(name) is None else shape[0] if len(shape) == 4 else 1)
    if connected.get('reference_audio') is not None:
        rows.append(dict(file='socket.wav', use=media.get('_audio_use'), at='reference_audio'))
    if any(row.get('use') == 'original' for row in rows):
        # A sound used as is is the video's own; no voice goes with it.
        text, sent = unvoiced(text), []
    else:
        text, sent = all_sounds(text, rows, foreign=True)
    left = [row['at'] for row in rows if _heard(row) and not any(row is other for other in sent)]
    if left:
        media = dict(media, references=[row for index, row in enumerate(references) if index not in left],
                     _connected={name: value for name, value in connected.items() if name not in left})
    return text, media, len(sent) == 1 and not NAMED.search(unvoiced(text))


UNHEARD = 'The reference sounds are not used: no line in this part is plainly spoken by one of them.'


BESIDE = 'Beside a sound used as it is, no other sound is used.'


def sounds_left(given, media):
    """What to say of the sounds a person gave and request_voice took out, as a list of no line or one."""
    def count(value):
        value = value or {}
        return sum(row['kind'] == 'audio' or row.get('voice_only') is True for row in value.get('references') or []) + (
            (value.get('_connected') or {}).get('reference_audio') is not None)
    if count(media) == count(given):
        return []
    own = (given or {}).get('_audio_use') == 'original' or any(row.get('use') == 'original' for row in given.get('references') or [])
    return [BESIDE] if own else [UNHEARD] if not count(media) else []


def _people(text, rows, whole=None):
    """({subject number: its definition in the prompt}, {subject number: the row of its recording})."""
    people = {int(found[1]): found for found in reversed(list(DEFINED.finditer(text)))}
    recorded = _recorded(people, rows)
    if whole is not None:
        written = {unvoiced(person[0]) for person in DEFINED.finditer(whole)}
        recorded = {number: row for number, row in recorded.items() if unvoiced(people[number][0]) in written}
    return people, recorded


def _heard(row):
    """Whether the model numbers a reference as <Audio N>: a sound file, or a video taken for its voice."""
    from .agent import cast_mention
    return row.get('use') != 'original' and (bool(cast_mention.AUDIO.search(row['file']))
                                             or row.get('voice_only') is True and not cast_mention.IMAGE.search(row['file']))


def _recorded(people, rows):
    """{subject number: the row of its recording}: the sound of the card its picture belongs to, else the one its definition
    names by number."""
    from .agent import cast_mention
    sound = lambda row: bool(cast_mention.AUDIO.search(row['file']))
    shown = {number: rows[index] for index, number in cast_mention.picture_numbers(rows).items()}
    # As the model counts them: sound files and videos taken for their voice, in the order sent.
    sounds = [row for row in rows if sound(row) or row.get('voice_only') is True and not cast_mention.IMAGE.search(row['file'])]
    found = {}
    for number, person in people.items():
        card, at = cast_id(shown.get(int(person[2] or 0), {})), int(person[3] or person[4] or 0)
        found[number] = (next((row for row in rows if cast_id(row) == card and sound(row)), None) if card is not None
                         else sounds[at - 1] if 0 < at <= len(sounds) else None)
    return {number: row for number, row in found.items() if row is not None and sound(row) and row.get('use') != 'original'}


def spoken_clauses(scene):
    """The clause before each line in the text, tagged or quoted. The words of a sign are no line."""
    lines = [(found.start(), found.end()) for found in _LINE.finditer(scene)]
    lines += [found.span() for found in rules.QUOTED.finditer(scene) if not any(a <= found.start() < b for a, b in lines)]
    lines.sort()
    clauses = [_END.split(scene[last:start])[-1] for last, (start, _) in zip([0] + [end for _, end in lines], lines)]
    return [clause for clause in clauses if not SIGN.search(clause) or re.search(r'Zq\d', clause)]


def quotes_speech(text):
    """Whether what happens in a shot holds words somebody may say: a quote that is not writing the shot shows."""
    return bool(rules.spoken_quotes(text)) or any(not rules.WRITING.search(clause) for clause in spoken_clauses(text))


def _who_speaks(text):
    """The subject number of each line's speaker, None for a line that does not say plainly whose it is."""
    # A shot of a film first sums itself up and lists its people.
    scene = DEFINED.sub(' ', rules.split_source(text)[0]).rpartition('detailed_description:')[2]
    scene = re.sub(r'\bAt [\d:.]+, *', '', re.sub(r'<Subject (\d+)>', r'Zq\1', scene))
    speakers = set()
    for clause in spoken_clauses(scene):
        found = None if TOGETHER.search(clause) else next(filter(None, (form.fullmatch(clause) for form in SPEAKS)), None)
        speakers.add(int(found[1]) if found else None)
    return speakers or {None}
