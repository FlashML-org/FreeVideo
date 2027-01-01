"""Storyboard sheet: a video laid out on one picture, shot by shot, with shot numbers and times (PyAV and Pillow only)."""
import math

SAMPLES_PER_SECOND = 2          # frames looked at to find where the shots change
THUMB_WIDTH, GAP = 360, 8
MIN_FRAMES = 2
MOST_PIXELS = 170_000_000       # of the sheet: FreeVideo opens no picture above 178 million, so with very many frames each is smaller
MIXED = .15                     # how far a frame on the way from one shot to the next may be from a mixture of the two, of what changes
LOOKING = .7                    # the share of the time that goes into finding the shots (the whole video is read)


def _small(frame):
    return frame.to_ndarray(width=16, height=16, format='gray').astype('int16')


def _mixed(pictures, first, last):
    """Whether these are mixtures of two pictures, more of the one or of the other."""
    first, way = first.astype(float), last.astype(float) - first
    size, whole = (way * way).sum(), abs(way).mean()
    left = [abs(one - first - way * max(0., min(1., ((one - first) * way).sum() / size))).mean() for one in pictures] if size else [1.]
    return bool(sum(left) / len(left) < MIXED * whole)


def _turns(looks):
    """Whether the picture turned into another one over these looks, every frame from one row to the next: at once (a cut), or through
    mixtures of the two (a dissolve). What moves fast, hands or a door, changes as much but is no mixture on its way."""
    first, last = looks[0].astype(float), looks[-1].astype(float)
    way = last - first
    whole = abs(way).mean()
    if not whole:
        return False
    if max(abs(after.astype(float) - before).mean() for before, after in zip(looks, looks[1:])) > whole / 2:
        return True
    return _mixed(looks[len(looks) // 4:len(looks) * 3 // 4 + 1], first, last)


def _look(path, say):
    """[(time, 16x16 gray, whether it turned into another picture since the row before)] for about SAMPLES_PER_SECOND frames
    a second, the picture's length in seconds, and when it begins (a file may begin later than 0). Times are counted from the first frame."""
    import av
    rows, begins, last, looks = [], 0., None, []
    with av.open(path) as container:
        stream = container.streams.video[0]
        stream.thread_type = 'AUTO'
        total = float(stream.duration * stream.time_base) if stream.duration else float(container.duration or 0) / 1_000_000
        step, due = 1. / SAMPLES_PER_SECOND, 0.
        for frame in container.decode(stream):
            if last is None:
                begins = float(frame.time or 0.)
            moment = float(frame.time or 0.) - begins
            last = moment if last is None else max(last, moment)
            looks.append(_small(frame))
            if moment + 1e-6 >= due:
                rows.append((moment, looks[-1], len(looks) > 1 and _turns(looks)))
                due, looks = moment + step, looks[-1:]
                if total and moment:
                    say(min(1., moment / total) * LOOKING)
        if last is not None:      # not what the file says: its sound may go on after the picture
            total = last + float(1 / (stream.average_rate or 24))
    return rows, total, begins


def _shots(rows):
    """Indexes into `rows` where a new shot starts: the picture turned into another one and changed much more than it usually does
    between two looks."""
    if len(rows) < 3:
        return [0]
    jumps = [float(abs(rows[i][1] - rows[i - 1][1]).mean()) for i in range(1, len(rows))]
    ordered = sorted(jumps)
    usual = ordered[len(ordered) // 2]
    limit = max(18., 4. * usual)
    starts, turned = [0], [i for i, jump in enumerate(jumps, 1) if jump > limit and rows[i][2]]
    while turned:
        first = last = turned.pop(0)
        while turned and turned[0] == last + 1 and _mixed([row[1] for row in rows[first:last + 1]], rows[first - 1][1], rows[last + 1][1]):
            last = turned.pop(0)                 # one dissolve, longer than the time between two looks
        starts.append(last)
    return starts


def _picked(rows, total, count):
    """(time, number of the shot it is in) of the frames to show: one per shot when there are enough shots, else evenly in time."""
    starts = _shots(rows)
    if len(starts) >= count:
        chosen = [starts[round(i * (len(starts) - 1) / max(1, count - 1))] for i in range(count)] if count > 1 else [starts[0]]
        # a frame a little after the cut, not the last frame of the shot before it
        return [(min(rows[i][0] + 0.15, max(0., total - 0.05)), starts.index(i) + 1) for i in chosen]
    moments = [(i + 0.5) * total / count for i in range(count)]
    return [(moment, max(1, sum(rows[start][0] <= moment for start in starts))) for moment in moments]


def _number(rows, starts, number, moment, frame):
    """The shot a frame is in. The cuts are known to about half a second only: between the last look at a shot and the first at
    the next, it is in the one it looks like."""
    if number < len(starts) and rows[starts[number] - 1][0] < moment:
        small, start = _small(frame), starts[number]
        if abs(small - rows[start][1]).mean() < abs(small - rows[start - 1][1]).mean():
            return number + 1
    return number


def _frame_at(container, stream, moment):
    from freevideo_engine import video_colour
    container.seek(int(moment / stream.time_base), stream=stream, backward=True)
    last = None
    for frame in video_colour.frames(container, stream):
        last = frame
        if frame.time is not None and frame.time >= moment:
            break
    return last


def _clock(seconds, tenths=False):
    seconds = max(0., seconds)
    if tenths:     # a short video: the times differ by less than a second
        return '%d:%04.1f' % (int(seconds) // 60, seconds % 60)
    return '%d:%02d' % (int(seconds) // 60, int(seconds) % 60) if seconds < 3600 else '%d:%02d:%02d' % (int(seconds) // 3600, int(seconds) // 60 % 60, int(seconds) % 60)


def _columns(count):
    return min(count, 3 if count <= 9 else 4 if count <= 16 else 6 if count <= 36 else math.ceil(math.sqrt(count)))


def _width(count, columns, video):
    """The width of each picture: THUMB_WIDTH, or as much less as keeps the sheet at a size that can be opened."""
    tall, rows, width = max(video.height, 1) / max(video.width, 1), math.ceil(count / columns), THUMB_WIDTH
    while width > 16 and (columns * (width + GAP) + GAP) * (rows * (math.ceil(width * tall) + GAP) + GAP) > MOST_PIXELS:
        width -= 1
    return width


def make(path, count, out, say=lambda fraction: None):
    import av
    from PIL import Image, ImageDraw, ImageFont
    from freevideo_engine import video_colour
    from freevideo_engine.picture_size import resize
    rows, total, begins = _look(path, say)
    if not rows or total <= 0:
        raise ValueError('no picture in the video')
    pictures, height = [], None
    with av.open(path) as container:
        stream = container.streams.video[0]
        count = max(1, min(count, round(total * float(stream.average_rate or 24))))      # no more than the video has
        picks, starts = _picked(rows, total, count), _shots(rows)
        columns = _columns(len(picks))
        width = _width(len(picks), columns, stream.codec_context)
        for moment, number in picks:
            frame = _frame_at(container, stream, begins + moment)
            if frame is not None:
                whole = video_colour.rgb(frame).to_image()
                height = height or max(1, round(whole.height * width / whole.width))
                # Made small here: a few dozen pictures of a 4K video as they are take a gigabyte.
                pictures.append((_number(rows, starts, number, moment, frame), frame.time - begins if frame.time is not None else moment, resize(whole, (width, height))))
            say(LOOKING + (1. - LOOKING) * len(pictures) / len(picks))
    if not pictures:
        raise ValueError('no picture in the video')
    columns = min(len(pictures), columns)
    rows_n = math.ceil(len(pictures) / columns)
    gap = GAP
    sheet = Image.new('RGB', (columns * width + (columns + 1) * gap, rows_n * height + (rows_n + 1) * gap), (24, 24, 26))
    font = ImageFont.load_default(size=max(14, width // 16))
    for index, (number, moment, picture) in enumerate(pictures):
        left, top = gap + index % columns * (width + gap), gap + index // columns * (height + gap)
        tile = picture.convert('RGBA')
        label = '%d   %s' % (number, _clock(moment, total < 20))
        draw = ImageDraw.Draw(tile, 'RGBA')
        box = draw.textbbox((0, 0), label, font=font)
        pad = 6
        draw.rectangle((0, height - (box[3] - box[1]) - 2 * pad, box[2] - box[0] + 2 * pad + 4, height), fill=(0, 0, 0, 170))
        draw.text((pad + 2, height - (box[3] - box[1]) - pad - box[1]), label, font=font, fill=(255, 255, 255, 255))
        sheet.paste(tile.convert('RGB'), (left, top))
    target = out + '/storyboard-sheet.png'
    sheet.save(target)
    return target


# What the page shows, in its languages. How-to-use in plugin.json calls a setting by the same name.
WORDS = {
    'storyboard': dict(en='Storyboard sheet', zh='分镜海报', de='Storyboard-Blatt', es='Hoja de guion gráfico', fr='Planche de storyboard', id='Lembar storyboard',
                       ru='Раскадровка на листе', tr='Storyboard sayfası', uk='Розкадровка на аркуші',
                       it='Poster storyboard', pl='Plakat ze storyboardem', **{'pt-BR': 'Folha de storyboard', 'zh-Hant': '分鏡海報'}),
    'video': dict(en='Video', zh='视频', de='Video', es='Video', fr='Vidéo', id='Video', ru='Видео', tr='Video', uk='Відео',
                  it='Video', pl='Wideo',
                  **{'pt-BR': 'Vídeo', 'zh-Hant': '影片'}),
    'frames': dict(en='Frames', zh='画面数', de='Bilder', es='Fotogramas', fr='Images', id='Frame', ru='Кадры', tr='Kareler', uk='Кадри',
                   it='Frame', pl='Klatki',
                   **{'pt-BR': 'Quadros', 'zh-Hant': '畫面數'}),
    'sheet': dict(en='Sheet', zh='海报', de='Blatt', es='Hoja', fr='Planche', id='Lembar', ru='Лист', tr='Sayfa', uk='Аркуш',
                  it='Poster', pl='Plakat',
                  **{'pt-BR': 'Folha', 'zh-Hant': '海報'}),
}


HINT = dict(en="Lays out a video's shots on one sheet, with times", zh='把视频的各个镜头排在一张图上，并标出时间',
            de='Zeigt die Shots eines Videos mit Zeiten auf einem Blatt', es='Reúne las tomas de un video en una hoja, con sus tiempos',
            fr='Réunit les plans d’une vidéo sur une planche, avec les temps', id='Menata shot video dalam satu lembar, lengkap dengan waktunya',
            ru='Собирает планы видео на одном листе с указанием времени', tr='Videodaki çekimleri süreleriyle tek sayfada dizer',
            uk='Збирає плани відео на одному аркуші із зазначенням часу', it='Raccoglie le inquadrature di un video in un foglio, con i tempi',
            pl='Układa ujęcia wideo na jednym arkuszu, z czasami', **{'pt-BR': 'Reúne as tomadas de um vídeo em uma folha, com os tempos', 'zh-Hant': '把影片的各個鏡頭排在一張圖上，並標出時間'})


def register(api):
    def run(values, context):
        count = max(MIN_FRAMES, int(values.get('frames') or 9))
        return {'sheet': make(values['video'], count, str(context.out), getattr(context, 'progress', lambda fraction: None))}

    api.node('sheet', label=WORDS['storyboard'], category='export', hint=HINT,
             inputs=[{'name': 'video', 'type': 'video', 'label': WORDS['video']},
                     {'name': 'frames', 'type': 'number', 'label': WORDS['frames'], 'default': 9, 'min': MIN_FRAMES, 'step': 1}],
             outputs=[{'name': 'sheet', 'type': 'image', 'label': WORDS['sheet']}], run=run)
