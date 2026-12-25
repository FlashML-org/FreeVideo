"""What an assistant needs to cut a timeline well: one look over everything on it, and how to go about it.

The look puts what footage.look finds in each file, and what is said in it, on the frames of the timeline, so that no
program of the assistant's own has to be found, written or run for it.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import difflib
import io
import logging
import re
import threading
import time

from .. import comfy_editor, editor_live, footage

log = logging.getLogger(__name__)
KINDS = ('pauses', 'silent', 'cuts', 'black', 'still', 'shaky')
SAME, SAME_CHARACTERS = .6, 4       # how alike two lines are that say the same thing, and the shortest compared
KEPT = 64
LONG_PAUSE = 24                     # frames without a word that a cut film seldom wants
MOST_BEATS = 600
OFF_BEAT = 2                        # frames a picture may change beside a beat before it is felt

HOW = (
    'How to cut it. 1. Start with GET /freevideo/agent/v1/projects/{id}/footage?wait=50: what is said, the pauses, picture changes and bad '
    'parts of every clip, in timeline frames. GET /freevideo/agent/v1/projects/{id}/sheet (a JPEG; save it and look at it; start, end, count) shows '
    'the pictures as the finished film has them, cropped to its shape; of a long timeline ask for one stretch after the other. Need nothing else to find them. '
    '2. Said more than once (`again`): keep one telling whole, the one with every word right and nothing extra, which is not always the last. '
    'Remove the others, half sentences, and words that are directions or slips, not speech. '
    '3. Tighten: begin 4 to 8 frames before the first word and end 8 to 12 after the last; make a pause over 14 frames about 8 long, by cutting inside '
    '`pauses` only, never in a word. Keep a pause that carries feeling, but shorter. '
    'POST /freevideo/agent/v1/projects/{id}/operations {"revision": 2, "operations": [{"op": "split", "clip_ids": ["c1"], "frame": 452}, '
    '{"op": "trim", "clip_ids": ["c3"], "frame": 139, "edge": "start"}, {"op": "remove", "clip_ids": ["c5"]}, {"op": "remove_gaps"}]}: a clip and its sound go '
    'together; the answer names the clips a split made. '
    '4. Clips without speech: look at the sheet first, then choose an order of your own, not the order they were put in. Open with the most striking picture, vary wide and '
    'close, 2 to 4 seconds each, no two alike side by side. Leave out black, long still and shaky parts, and shots whose subject the crop cuts off, when there is '
    'something else. `move` changes places; a long silent stretch between clips that have sound is heard as a fault. '
    'A clip marked `unreadable` has a file that cannot be read: remove it and cut the rest; the page tells the user how many, so do not. '
    'With music (its clip has `beats`): let the picture change on a beat, every 4 or 8 of them, sooner where the music is lively, and end the pictures with the music. '
    '5. Each change answers with `left_over`: what is still said twice, half lines, long pauses, black, gaps, picture changes beside the beat, clips without speech you have not looked at (`not_looked_at`: the sheet shows them). Put it right, or leave it on purpose, before you say it is done; look at the sheet once more. '
    '6. Export only when asked to. Frames move after `remove_gaps`: cut from the end to the start, or read them again. To the user speak of seconds and of what is in the picture, never of frames or clip ids. '
)


def sheet(project, resolve, start=None, end=None, count=12):
    """(JPEG, ids of the clips whose picture is on it) of the timeline as an export shows it, cropped and with its texts:
    `count` moments, each with its frame and clip. Over the whole of it every picture clip is seen, a long one more often; of more clips than `count`, as many spread
    evenly from the first to the last."""
    from PIL import Image, ImageDraw, ImageFont
    from .. import editor_export
    clips = [clip for track in project['tracks'] if track['kind'] == 'video' for clip in track['clips']]
    length = max((clip['start'] + clip['frames'] for clip in clips), default=0)
    first, last = max(0, start or 0), min(length, end if end is not None else length)
    shown = [clip for clip in clips if clip['start'] < last and clip['start'] + clip['frames'] > first]
    if first >= last or not shown:
        raise ValueError('Nothing to see there')
    spans = [(max(clip['start'], first), min(clip['start'] + clip['frames'], last), clip['id']) for clip in shown]
    shares = [1] * min(len(spans), count)
    if len(spans) > count:
        spans = [spans[k * (len(spans) - 1) // max(1, count - 1)] for k in range(count)]
    while sum(shares) < count and max((b - a) / n for (a, b, _), n in zip(spans, shares)) > 12:
        longest = max(range(len(spans)), key=lambda i: (spans[i][1] - spans[i][0]) / shares[i])
        shares[longest] += 1
    moments = [(a + (b - a) * (2 * k + 1) // (2 * n), name) for (a, b, name), n in zip(spans, shares) for k in range(n)]
    tall = project['height'] > project['width']
    columns = min(len(moments), 6 if tall else 4)
    width = 1440 // columns if columns > 2 else 480
    height = round(width * project['height'] / project['width'])
    out = Image.new('RGB', (width * columns, height * -(-len(moments) // columns)))
    draw, font, there = ImageDraw.Draw(out), ImageFont.load_default(size=max(12, width // 18)), set()
    for place, (number, name) in enumerate(moments):
        x, y = width * (place % columns), height * (place // columns)
        try:
            out.paste(Image.fromarray(editor_export.render_frame(project, resolve, number)).resize((width, height)), (x, y))
            there.add(name)
        except (OSError, ValueError, editor_export.ExportError):
            draw.text((x + width // 3, y + height // 2), 'no picture', font=font, fill='#999')     # not made yet, or its file is gone
        label = '%s  %d  %d:%04.1f' % (name, number, number // comfy_editor.FPS // 60, number / comfy_editor.FPS % 60)
        draw.rectangle((x, y, *(at + 6 for at in draw.textbbox((x, y), label, font=font)[2:])), fill='#000')
        draw.text((x + 3, y + 3), label, font=font, fill='#fff')
    stream = io.BytesIO()
    out.save(stream, 'JPEG', quality=85)
    return stream.getvalue(), there


def said(path):
    """The lines spoken in a file, [(start, end, text)] in seconds of its sound; the reason when nobody could listen."""
    from .. import subtitle_ears, subtitle_sherpa  # noqa: F401  registers the recogniser
    try:
        engine = subtitle_ears.engine_for('transcribe')
        audio = subtitle_ears.decode_mono(path)
        if len(audio) <= subtitle_ears.RATE * .2:
            return []
        heard = engine.transcribe(audio, 'auto', lambda fraction: None, lambda: False)
    except subtitle_ears.EarsError as error:
        # An error behind it: the model is there and did not load, as a listening job says (projects.run_listen).
        return [] if error.reason == 'no_sound' else 'not_loaded' if error.reason == 'no_engine' and error.cause else error.reason
    except Exception as error:  # noqa: BLE001 - the clip was looked at all right: only its words are not known
        log.warning('A clip could not be listened to: %s', type(error).__name__)
        return 'not_loaded' if isinstance(error, ImportError) else 'failed'
    spaced = str(heard.get('language')) not in ('zh', 'ja', 'yue', 'th')
    return [(line['words'][0]['start'], line['words'][-1]['end'], (' ' if spaced else '').join(word['text'] for word in line['words']))
            for line in heard['lines'] if line['words']]


def again(lines):
    """Which lines say the same thing: [[index, …], …]. A line that holds another one whole counts too."""
    plain = [re.sub(r'\W+', '', line['text']).lower() for line in lines]
    groups, taken = [], set()
    for i, one in enumerate(plain):
        if i in taken or len(one) < SAME_CHARACTERS:
            continue
        group = [i]
        for j in range(i + 1, len(plain)):
            other = plain[j]
            if j in taken or len(other) < SAME_CHARACTERS:
                continue
            match = difflib.SequenceMatcher(None, one, other, autojunk=False)
            if match.ratio() >= SAME or sum(block.size for block in match.get_matching_blocks()) >= .8 * min(len(one), len(other)):
                group.append(j)
        if len(group) > 1:
            groups.append(group)
            taken.update(group)
    return groups


class Looks:
    def __init__(self, root, clock=time.monotonic):
        self.root, self.clock = root, clock
        self.lock, self.worker, self.found = threading.Condition(), ThreadPoolExecutor(1, 'footage'), OrderedDict()
        self.wanted = OrderedDict()         # project -> its files, for the edits asked about last
        self.shown = OrderedDict()          # project -> the picture sources an assistant saw on a sheet

    def _key(self, source):
        path = comfy_editor.media_path(self.root, source)
        stat = path.stat()
        return str(path), stat.st_size, stat.st_mtime_ns

    def _read(self, key, tell, music=None):
        try:
            value = dict(footage.look(key[0]))
            tell('look')
            if value['sound']:
                tell('listen')
                lines = said(key[0])        # its times count from where the sound begins, everything else from the picture
                value['said'] = lines if isinstance(lines, str) else [(start + value['late'], end + value['late'], text) for start, end, text in lines]
            else:
                value['said'] = []
            if music is not None and value['sound']:
                try:
                    value['beats'] = [at + value['late'] for at in comfy_editor.beats(self.root, music)['beats']]      # counted like the words
                except Exception as error:  # noqa: BLE001 - music without a beat found is music all the same, not a file to be removed
                    log.warning('No beat could be found: %s', type(error).__name__)
        except Exception as error:  # noqa: BLE001 - one unreadable file must not hide the others
            log.warning('Footage could not be looked over: %s', type(error).__name__)
            value = dict(unreadable=True)
        with self.lock:
            self.found[key] = value
            wanted = set().union(*self.wanted.values())
            spare = [old for old, there in self.found.items() if there is not None and old not in wanted]
            for old in spare[:max(0, len(self.found) - KEPT)]:      # never one being read, nor one of the edit looked at now
                del self.found[old]
            self.lock.notify_all()

    def showed(self, project, clips):
        """The assistant was given a sheet of this project with the pictures of these clips on it."""
        with self.lock:
            self.shown[project['id']] = {row['source'] for row in self._clips(project) if row['id'] in clips} | self.shown.pop(project['id'], set())
            while len(self.shown) > KEPT:
                self.shown.popitem(last=False)

    def unseen(self, project, spoken):
        """The picture clips without a word that the assistant has not seen: nothing it was told says what they show."""
        with self.lock:
            shown = self.shown.get(project['id'], ())
        return [row['id'] for row in self._clips(project) if row['track'] == 'v1' and row['id'] not in spoken and row['source'] not in shown]

    def over(self, project, wait=0., turn=None):
        """What is on the timeline; `state` is 'looking' while files are still read, and the next call goes on waiting."""
        rows, keys = self._clips(project), {}
        for source in dict.fromkeys(row['source'] for row in rows):
            try:
                keys[source] = self._key(source)
            except (OSError, ValueError):
                keys[source] = None
        first = {row['source']: row['id'] for row in reversed(rows)}
        music = {row['source'] for row in rows if row['track'] != 'v1'}      # sound put there by itself: its beat matters
        with self.lock:
            self.wanted.pop(project['id'], None)
            self.wanted[project['id']] = {key for key in keys.values() if key is not None}
            while len(self.wanted) > 4:
                self.wanted.popitem(last=False)
            for source, key in keys.items():
                if key is not None and key not in self.found:
                    self.found[key] = None
                    self.worker.submit(self._read, key, lambda doing, clip=first[source]: turn and editor_live.LIVE.step(project['id'], turn, doing, clip=clip),
                                       source if source in music else None)
            until = self.clock() + wait
            while any(key is not None and self.found.get(key, 0) is None for key in keys.values()):
                left = until - self.clock()
                if left <= 0:
                    break
                self.lock.wait(min(left, 5.))
            seen = {source: self.found.get(key) if key is not None else dict(unreadable=True) for source, key in keys.items()}
        unread = [row['id'] for row in rows if (seen[row['source']] or {}).get('unreadable')]
        if turn and unread:
            editor_live.LIVE.unread(project['id'], turn, unread)
        lines, clips = [], []
        for row in rows:
            value = seen[row['source']]
            out = {name: row[name] for name in ('id', 'track', 'start', 'frames')}
            if value is None:
                out['looking'] = True
            elif value.get('unreadable'):
                out['unreadable'] = True
            else:
                out.update(self._placed(row, value))
                heard = not isinstance(value['said'], str)
                if not heard:
                    out['not_heard'] = ('No speech model is installed here' if value['said'] == 'no_engine' else 'The speech model could not be loaded' if value['said'] == 'not_loaded'
                                        else 'It is too long to listen to' if value['said'] == 'too_long'
                                        else 'Listening to this file failed') + ': what is said is not known, only where it is quiet.'
                for start, end, text in value['said'] if heard else ():
                    a, b = self._at(row, start), self._at(row, end)
                    inside = min(b, row['start'] + row['frames']) - max(a, row['start'])
                    if inside >= 3:         # what a cut left of a line is told too: it is heard
                        lines.append(dict(clip=row['id'], start=max(a, row['start']), end=min(b, row['start'] + row['frames']), text=text,
                                          **(dict(cut_off=True) if a < row['start'] - 2 or b > row['start'] + row['frames'] + 2 else {})))
            clips.append(out)
        lines.sort(key=lambda line: line['start'])
        looking = sum(value is None for value in seen.values())
        unseen = [] if looking else self.unseen(project, {line['clip'] for line in lines})
        return dict(state='looking' if looking else 'ready', **(dict(left=looking, next='Ask again with wait=50.') if looking else {}),
                    **(dict(next='Nobody speaks in %s: GET /freevideo/agent/v1/projects/%s/sheet and look at it before you cut, then put the pictures in '
                                 'an order of your own.' % (', '.join(unseen), project['id'])) if unseen else {}),
                    revision=project['revision'], frames=max([row['start'] + row['frames'] for row in rows], default=0),
                    said=lines, again=again(lines), clips=clips)

    def left_over(self, project):
        """What a cut of looked-over footage still has that is mostly a slip: lines said twice, half lines, long pauses, black
        and empty places; None when there is nothing, or when nobody looked over all of it."""
        rows = self._clips(project)
        try:
            keys = {self._key(source) for source in {row['source'] for row in rows}}
        except (OSError, ValueError):
            return None
        with self.lock:
            if not keys or any(self.found.get(key) is None for key in keys):
                return None
        value = self.over(project)
        lines, clips = value['said'], value['clips']
        spoken = {line['clip'] for line in lines}
        ends = [0, *sorted(at for row in rows if row['track'] == 'v1' for at in (row['start'], row['start'] + row['frames']))]
        found = dict(said_again=[[lines[index] for index in group] for group in value['again']],
                     half_lines=[line for line in lines if line.get('cut_off')],
                     long_pauses=[pause for clip in clips if clip['id'] in spoken for pause in clip.get('pauses', ()) if pause[1] - pause[0] > LONG_PAUSE],
                     black=[part for clip in clips for part in clip.get('black', ())],
                     gaps=[[a, b] for a, b in zip(ends[::2], ends[1::2]) if b > a],
                     not_looked_at=self.unseen(project, spoken))
        beats = sorted({beat for clip in clips for beat in clip.get('beats', ())})
        if beats:       # only where music is heard; a change under speech keeps to the words
            near = lambda at: min(beats, key=lambda beat: abs(beat - at))
            changes = sorted({row['start'] for row in rows if row['track'] == 'v1' and beats[0] < row['start'] <= beats[-1]})
            found['off_beat'] = [dict(change=at, beat=near(at)) for at in changes if abs(near(at) - at) > OFF_BEAT and not any(line['start'] - 12 <= at <= line['end'] + 12 for line in lines)]
        return {name: rows for name, rows in found.items() if rows} or None

    @staticmethod
    def _clips(project):
        rows = []
        for track in project['tracks']:
            for clip in track['clips']:
                if clip.get('reverse') or not clip.get('source') or track['kind'] not in ('video', 'audio') or track['kind'] == 'audio' and clip.get('link'):
                    continue        # the sound of a picture clip is in the same file; a clip played backwards has no lines to cut at
                rows.append(dict(id=clip['id'], track=track['id'], start=clip['start'], frames=clip['frames'], first=clip['in'],
                                 speed=float(clip.get('speed') or 1), source=clip['source']['kind'] + ':' + clip['source']['id']))
        return rows

    @staticmethod
    def _at(row, seconds):
        return round(row['start'] + (seconds * comfy_editor.FPS - row['first']) / row['speed'])

    def _placed(self, row, value):
        """What was found in the file, on the frames of the timeline the clip shows."""
        out, first, last = {}, row['start'], row['start'] + row['frames']
        for kind in KINDS:
            if kind == 'cuts':
                found = [at for at in (self._at(row, seconds) for seconds in value['cuts']) if first < at < last]
            else:
                found = [[max(a, first), min(b, last)] for a, b in ((self._at(row, a), self._at(row, b)) for a, b in value[kind])
                         if min(b, last) - max(a, first) >= 3]
            if found:
                out[kind] = found
        beats = [at for at in (self._at(row, seconds) for seconds in value.get('beats') or ()) if first <= at < last]
        if beats:
            out['beats'] = beats[:MOST_BEATS]
        if not value['sound']:
            out['no_sound'] = True
        return out
