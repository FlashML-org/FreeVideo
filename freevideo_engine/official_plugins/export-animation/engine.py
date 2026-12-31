"""Export animation (official plugin): a video node whose output is an animated GIF or WebP.

A short video is read once, at the largest size asked for and a frame rate chosen from the one asked for; each try that is
over the size limit takes the frames at a smaller size and a lower frame rate (down to a floor) until the file fits.
Of a longer one the pictures would not all fit in memory: its beginning says about how large the file would be, so the first
try is near the size asked for, and each try reads the video again, one picture at a time.
PyAV reads the video, Pillow writes the file."""
import math
from pathlib import Path

FORMATS = ('gif', 'webp')
CHOICES = {'GIF': 'gif', 'WebP': 'webp'}       # the display names an earlier card saved -> the format
MB = 1000 * 1000                                # decimal, as every size FreeVideo shows
HELD = 240              # pictures kept in memory at once; a video of more is read again for each try
LONGEST_SIDE = 2048     # pixels, either side
SMALLEST_WIDTH, SMALLEST_RATE = 120, 4.0
AT_ITS_SMALLEST = {'en': 'Made as small as it can be: about {size}.', 'zh': '已尽量压缩，文件约 {size}。', 'zh-Hant': '已盡量壓縮，檔案約 {size}。',
                   'de': 'So klein wie möglich: etwa {size}.', 'es': 'Reducido al mínimo posible: unos {size}.',
                   'fr': 'Réduit au minimum possible : environ {size}.', 'id': 'Sudah dibuat sekecil mungkin: sekitar {size}.',
                   'pt-BR': 'Reduzido ao mínimo possível: cerca de {size}.', 'ru': 'Файл сжат насколько возможно: около {size}.',
                   'tr': 'Olabildiğince küçültüldü: yaklaşık {size}.', 'uk': 'Файл стиснено наскільки можливо: близько {size}.',
                   'it': 'Compresso il più possibile: circa {size}.', 'pl': 'Zmniejszono, na ile się da: około {size}.'}


def _size(source_width, source_height, width):
    """(width, height) for a picture scaled to `width`, even, and never more than LONGEST_SIDE on either side (a very
    tall or very wide video would otherwise ask for a huge frame)."""
    scale = width / source_width
    scale = min(scale, LONGEST_SIDE / max(source_width, source_height))
    return max(2, round(source_width * scale / 2) * 2), max(2, round(source_height * scale / 2) * 2)


def _frames(path, width, rate, seconds):
    """(pictures, times) sampled every 1/rate seconds from the first `seconds`, scaled to `width` (even height): the first HELD
    pictures, and all the times. `times` has one more: when each picture is shown, counted from the first one, and when the
    last one ends."""
    import av
    from freevideo_engine import video_colour
    frames, times, next_at, start, end = [], [], 0.0, None, 0.0
    with av.open(path) as container:
        stream = container.streams.video[0]
        for frame in video_colour.frames(container, stream):
            if frame.pts is None:
                continue
            start = float(frame.pts * stream.time_base) if start is None else start      # a file may begin later than 0
            at = float(frame.pts * stream.time_base) - start
            end = min(seconds, at)
            if at >= seconds:
                break
            end = min(seconds, at + (1.0 / float(stream.average_rate) if stream.average_rate else 1.0 / rate))
            if at + .001 < next_at:      # an MKV or WebM gives times in whole milliseconds: one a little early is still the one meant
                continue
            next_at += 1.0 / rate
            if len(frames) < HELD:
                frames.append(_picture(frame, width))
            times.append(at)
    return frames, times + [end]


def _picture(frame, width):
    from freevideo_engine import video_colour
    size = _size(frame.width, frame.height, width)
    return video_colour.rgb(frame, width=size[0], height=size[1]).to_image()


def _again(path, width, times, say):
    """The pictures shown at `times` (as _frames gave them), read from the video one at a time."""
    import av
    from freevideo_engine import video_colour
    wanted = iter(times)
    due, start, shown = next(wanted, None), None, 0
    with av.open(path) as container:
        stream = container.streams.video[0]
        for frame in video_colour.frames(container, stream):
            if due is None:
                return
            if frame.pts is None:
                continue
            start = float(frame.pts * stream.time_base) if start is None else start
            if float(frame.pts * stream.time_base) - start < due - 1e-6:
                continue
            yield _picture(frame, width)
            shown += 1
            say(shown / len(times))
            due = next(wanted, None)


def _durations(times, unit):
    """How long each picture is shown, in ms, in whole `unit`s: each ends as near its time as the unit allows, so the
    rounding never adds up and the whole lasts as long as the video."""
    durations, shown = [], 0
    for end in times[1:]:
        until = max(shown + 20, round(end * 1000 / unit) * unit)
        durations.append(until - shown)
        shown = until
    return durations


def _reel(frames, count):
    """The pictures, `count` of them, as one that moves: each is there only while it is shown."""
    from PIL import Image

    class Reel(Image.Image):
        n_frames, is_animated, at = count, True, -1

        def seek(self, frame):
            while self.at < frame and (picture := next(frames, None)) is not None:
                self.im, self._mode, self._size, self.at = picture.im, picture.mode, picture.size, self.at + 1

        def tell(self):
            return max(0, self.at)
    reel = Reel()
    reel.seek(0)
    return reel


def _write(frames, target, kind, times):
    """`frames`: the pictures, one after the other. `times`: as _frames gives them. A GIF counts in hundredths of a second, a WebP
    in thousandths."""
    if kind != 'gif' and not isinstance(frames, list):
        # Pillow makes a list of all pictures of a WebP before it writes the first: it is given one that moves instead.
        _reel(frames, len(times) - 1).save(target, save_all=True, duration=_durations(times, 1), loop=0, quality=70, method=4)
        return
    rest = iter(frames)
    first = next(rest)
    if kind == 'gif':
        first.save(target, save_all=True, append_images=rest, duration=_durations(times, 10), loop=0)
    else:
        first.save(target, save_all=True, append_images=rest, duration=_durations(times, 1), loop=0, quality=70, method=4)


def _smaller(width, rate, over):
    """The width and rate of the next try after one that was `over` times too large. Size goes about with the area and the
    frame count: step down by what is missing, never less than 15% at a time."""
    step = max(0.5, min(0.85, (1 / over) ** 0.35))
    return max(SMALLEST_WIDTH, int(width * step) // 2 * 2), max(SMALLEST_RATE, rate * step ** 0.5)


def run(values, context):
    source = values['video']
    kind = CHOICES.get(values.get('format'), values.get('format'))
    kind = kind if kind in FORMATS else 'gif'
    limit = int(max(0.1, float(values.get('max_mb') or 8)) * MB)
    width = int(max(SMALLEST_WIDTH, min(1280, float(values.get('width') or 480))))
    rate = float(max(SMALLEST_RATE, min(30.0, float(values.get('fps') or 12))))
    seconds = max(0.5, float(values.get('seconds') or math.inf))
    target = Path(context.out) / ('animation.' + kind)
    progress = getattr(context, 'progress', lambda fraction: None)      # how far it is, for the bar on the page
    first, times = _frames(source, width, rate, seconds)
    if not first:
        raise ValueError('The video has no picture to export.')
    count = len(times) - 1
    use_width, use_rate, left = width, rate, 1.
    if count > len(first):
        _write(first, target, kind, times[:len(first) + 1])
        guess = target.stat().st_size * count / len(first)
        while guess > limit * 1.2 and (use_width, use_rate) != (SMALLEST_WIDTH, SMALLEST_RATE):
            before = use_width ** 2 * use_rate
            use_width, use_rate = _smaller(use_width, use_rate, guess / limit)
            guess *= use_width ** 2 * use_rate / before
    while True:
        done, left = 1. - left, left * .6       # how many tries it takes is not known: each goes part of the way that is left
        # The frames of this try: the first read, scaled down further and thinned to the lower rate.
        keep = max(1, round(count * use_rate / rate))
        indexes = sorted({min(count - 1, int(i * count / keep)) for i in range(keep)})
        shown = [times[index] for index in indexes]
        if count > len(first):
            frames = _again(source, use_width, shown, lambda part: progress(done + (1. - left - done) * part))
        else:
            progress(1. - left)
            frames = [_scaled(first[index], use_width, width) for index in indexes]
        _write(frames, target, kind, shown + times[-1:])     # the same total time, thinned or not
        if target.stat().st_size <= limit:
            return dict(image=str(target), note='')
        if use_width <= SMALLEST_WIDTH and use_rate <= SMALLEST_RATE:
            # Nothing smaller to try: the smallest one is the result, and it says so.
            size = '%.1f MB' % (target.stat().st_size / MB)
            return dict(image=str(target), note=dict(AT_ITS_SMALLEST, values=dict(size=size)))
        use_width, use_rate = _smaller(use_width, use_rate, target.stat().st_size / limit)


def _scaled(image, use_width, width):
    from PIL import Image
    from freevideo_engine.picture_size import resize
    if use_width == width:
        return image
    ratio = use_width / width
    return resize(image, (max(2, round(image.width * ratio / 2) * 2), max(2, round(image.height * ratio / 2) * 2)), Image.LANCZOS)


# What the page shows, in its languages. How-to-use in plugin.json calls a setting by the same name.
WORDS = {
    'export': dict(en='Export as GIF', zh='导出动图', de='Als GIF exportieren', es='Exportar como GIF', fr='Exporter en GIF', id='Ekspor sebagai GIF',
                   ru='Экспорт в GIF', tr='GIF olarak dışa aktar', uk='Експорт у GIF',
                   it='Esporta come GIF', pl='Eksportuj jako GIF', **{'pt-BR': 'Exportar como GIF', 'zh-Hant': '匯出動圖'}),
    'video': dict(en='Video', zh='视频', de='Video', es='Video', fr='Vidéo', id='Video', ru='Видео', tr='Video', uk='Відео',
                  it='Video', pl='Wideo',
                  **{'pt-BR': 'Vídeo', 'zh-Hant': '影片'}),
    'format': dict(en='Format', zh='格式', de='Format', es='Formato', fr='Format', id='Format', ru='Формат', tr='Biçim', uk='Формат',
                   it='Formato', pl='Format',
                   **{'pt-BR': 'Formato', 'zh-Hant': '格式'}),
    'max_mb': dict(en='Largest file size', zh='文件大小上限', de='Maximale Dateigröße', es='Tamaño máximo de archivo', fr='Taille de fichier maximale',
                   id='Ukuran file maksimum', ru='Наибольший размер файла', tr='En büyük dosya boyutu', uk='Найбільший розмір файлу',
                   it='Dimensione massima del file', pl='Największy rozmiar pliku',
                   **{'pt-BR': 'Tamanho máximo do arquivo', 'zh-Hant': '檔案大小上限'}),
    'mb': dict(en='MB', zh='MB', de='MB', es='MB', fr='MB', id='MB', ru='MB', tr='MB', uk='MB',
               it='MB', pl='MB', **{'pt-BR': 'MB', 'zh-Hant': 'MB'}),
    'animation': dict(en='Animation', zh='动图', de='Animation', es='Animación', fr='Animation', id='Animasi', ru='Анимация', tr='Animasyon', uk='Анімація',
                      it='Animazione', pl='Animacja',
                      **{'pt-BR': 'Animação', 'zh-Hant': '動圖'}),
    'note': dict(en='Note', zh='说明', de='Hinweis', es='Nota', fr='Remarque', id='Catatan', ru='Примечание', tr='Not', uk='Примітка',
                 it='Nota', pl='Uwaga',
                 **{'pt-BR': 'Observação', 'zh-Hant': '說明'}),
}


HINT = dict(en='Exports video as GIF or WebP, at a file size you set', zh='把视频存成 GIF 或 WebP，文件大小可以自己定',
            de='Exportiert Videos als GIF oder WebP, in der gewünschten Dateigröße', es='Exporta videos como GIF o WebP, con el tamaño de archivo que elija',
            fr='Exporte une vidéo en GIF ou WebP, à la taille de fichier voulue', id='Mengekspor video sebagai GIF atau WebP, dengan ukuran file pilihan Anda',
            ru='Экспортирует видео в GIF или WebP с нужным размером файла', tr='Videoyu GIF veya WebP olarak, seçtiğiniz dosya boyutunda dışa aktarır',
            uk='Експортує відео в GIF або WebP з потрібним розміром файлу', it='Esporta video in GIF o WebP, con la dimensione di file scelta',
            pl='Eksportuje wideo do GIF lub WebP, z wybranym rozmiarem pliku', **{'pt-BR': 'Exporta vídeos como GIF ou WebP, no tamanho de arquivo escolhido', 'zh-Hant': '把影片存成 GIF 或 WebP，檔案大小可以自己定'})


def register(api):
    api.node('export_animation', label=WORDS['export'], category='export', hint=HINT, run=run,
             inputs=[dict(name='video', type='video', label=WORDS['video']),
                     dict(name='format', type='choice', default='gif', label=WORDS['format'],
                          options=[dict(value=name.lower(), label=dict.fromkeys(WORDS['format'], name)) for name in ('GIF', 'WebP')]),
                     dict(name='max_mb', type='number', default=8, min=.1, step=.1, label=WORDS['max_mb'],
                          unit=WORDS['mb'])],
             outputs=[dict(name='image', type='file', accept=['.gif', '.webp'], label=WORDS['animation']),
                      dict(name='note', type='text', label=WORDS['note'])])
