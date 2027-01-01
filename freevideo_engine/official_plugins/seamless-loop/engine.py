"""Seamless loop: the end of a clip flows back into its start.

The last `overlap` seconds are blended into the first ones, with a weight that rises from the end's picture to the
start's, and cut off the tail. Played again and again, the last frame is followed by a picture that is the natural next
one of the end, and the blend finishes where the start goes on unchanged. The sound is joined over the same stretch.
"""
from fractions import Fraction
from pathlib import Path

MIN_FRAMES = 8
ROWS = 32           # of a picture, blended at a time
TOO_SHORT = {'en': 'This video is too short.', 'zh': '这段视频太短。', 'zh-Hant': '這段影片太短。', 'de': 'Dieses Video ist zu kurz.',
             'es': 'Este video es demasiado corto.', 'fr': 'Cette vidéo est trop courte.', 'id': 'Video ini terlalu pendek.',
             'pt-BR': 'Este vídeo é curto demais.', 'ru': 'Это видео слишком короткое.', 'tr': 'Bu video çok kısa.', 'uk': 'Це відео закоротке.',
             'it': 'Questo video è troppo breve.', 'pl': 'To wideo jest za krótkie.'}
LONGER = {'en': 'Use a longer video.', 'zh': '请换一段长一些的视频。', 'zh-Hant': '請換一段長一些的影片。', 'de': 'Verwenden Sie ein längeres Video.',
          'es': 'Use un video más largo.', 'fr': 'Utilisez une vidéo plus longue.', 'id': 'Gunakan video yang lebih panjang.',
          'pt-BR': 'Use um vídeo mais longo.', 'ru': 'Используйте видео подлиннее.', 'tr': 'Daha uzun bir video kullanın.', 'uk': 'Використайте довше відео.',
          'it': 'Usare un video più lungo.', 'pl': 'Użyj dłuższego wideo.'}
AAC_RATES = (96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000)      # what the clip's sound can be written at
GAP = .04           # seconds between two pieces of sound that count as a pause, not as rounding
READING = .2        # the first pass's share of the time (it only reads; the second one writes the clip)


def blend_one(tail, head, weight):
    import numpy
    made = numpy.empty_like(tail)
    # A few rows at a time: the same numbers as for the whole picture at once, whose large arrays, asked for anew for every
    # frame, took a 4K frame many times as long.
    for top in range(0, len(tail), ROWS):
        rows = slice(top, top + ROWS)
        made[rows] = numpy.clip(tail[rows].astype('float32') * (1. - weight) + head[rows].astype('float32') * weight + .5, 0., 255.)
    return made


def blend_frames(frames, overlap):
    """frames: list of uint8 (h, w, 3) arrays; returns the looping list, `overlap` frames shorter."""
    total = len(frames)
    if overlap < 1 or total < 2 * overlap + 1:
        raise ValueError('The clip is too short for that overlap.')
    result = list(frames[:total - overlap])
    for index in range(overlap):
        result[index] = blend_one(frames[total - overlap + index], frames[index], (index + 1) / (overlap + 1))
    return result


def blend_sound(tail, head, weight):
    """int16 (samples, channels) both; the end's sound goes down while the start's comes up (weight: 0 to 1). The two are not
    alike, so their loudness, not their height, adds up to the same all the way."""
    import numpy
    weight = weight * (numpy.pi / 2)
    mixed = tail.astype('float32') * numpy.cos(weight) + head.astype('float32') * numpy.sin(weight)
    return numpy.clip(numpy.rint(mixed), -32768, 32767).astype('int16')


class Sound:
    """The clip's sound, kept in a file of the job's own folder while it runs (an hour of it is no matter for memory), counted
    from the first picture: what plays before it is left out, and where nothing plays there is silence."""
    def __init__(self, stream, video, path, longest):
        import av
        self.path, self.rate = Path(path), stream.rate if stream.rate in AAC_RATES else 48000
        self.channels = 1 if stream.codec_context.channels == 1 else 2
        self.resampler = av.AudioResampler(format='s16', layout='mono' if self.channels == 1 else 'stereo', rate=self.rate)
        starts = [float(s.start_time * s.time_base) if s.start_time is not None else 0. for s in (stream, video)]
        self.picture = starts[1]
        self.at = int(round((starts[0] - starts[1]) * self.rate))      # the next sample's place, from the first picture; under 0, before it
        self.longest = int(longest * self.rate)      # the clip's length: a time stamp beyond it is not one
        self.at = min(self.at, self.longest)
        self.file, self.samples, self.heard = open(self.path, 'wb'), None, False
        self._silence(self.at)

    def take(self, packet):
        import av
        try:
            frames = packet.decode()
        except av.error.FFmpegError:       # one damaged packet is a click; every one of them, a loop without sound
            return
        for frame in frames:
            if frame.pts is not None and frame.time_base:
                gap = int(round((float(frame.pts * frame.time_base) - self.picture) * self.rate)) - self.at
                if GAP * self.rate < gap <= self.longest - self.at:       # a pause the file writes as nothing at all
                    self._silence(max(0, self.at + gap) - max(0, self.at))
                    self.at += gap
            self.heard = True
            self._write(self.resampler.resample(frame))

    def _silence(self, samples):
        while samples > 0:
            self.file.write(bytes(min(samples, self.rate) * 2 * self.channels))
            samples -= self.rate

    def _write(self, frames):
        for frame in filter(None, frames):      # None: there was nothing to end
            data = frame.to_ndarray().tobytes()
            self.file.write(data[max(0, -self.at) * 2 * self.channels:])
            self.at += len(data) // (2 * self.channels)

    def loop(self, seconds, overlap):
        """How it is cut: the clip is `seconds` long and its last `overlap` seconds go into the start."""
        import numpy
        if self.heard:
            self._write(self.resampler.resample(None))
        self.file.close()
        self.whole, self.over = int(round(seconds * self.rate)), int(round(overlap * self.rate))
        self.length = self.whole - self.over
        if self.heard and self.path.stat().st_size:
            self.samples = numpy.memmap(self.path, dtype='int16', mode='r').reshape(-1, self.channels)

    def part(self, start, stop):
        """The looping sound's samples from start to stop."""
        import numpy
        got = self._from(start, stop)
        if start < self.over:
            end = min(stop, self.over)
            # The whole stretch's weights, so that it does not matter in what pieces it is asked for.
            weight = (numpy.arange(start + 1, end + 1, dtype='float32') / (self.over + 1))[:, None]
            got[:end - start] = blend_sound(self._from(self.length + start, self.length + end), got[:end - start], weight)
        return got

    def _from(self, start, stop):
        import numpy
        out = numpy.zeros((stop - start, self.channels), dtype='int16')
        if self.samples is not None:
            found = self.samples[start:stop]
            out[:len(found)] = found
        return out

    def close(self):
        self.samples = None         # Windows does not delete a file that is still mapped
        self.file.close()
        try:
            self.path.unlink()
        except OSError:
            pass        # another program holds it: the job's folder goes later, with all that is in it


def plays(path):
    """Seconds of picture in a file that does not say how long it is: a recording a browser or a stopped program left."""
    import av
    with av.open(path) as source:
        video = source.streams.video[0]
        times = [packet.pts for packet in source.demux(video) if packet.pts is not None]
        return float((max(times) - min(times)) * video.time_base) if times else 0.


def ending(path, first, times):
    """The video's frames from number `first` on, one at a time, read by themselves: `times` are the times of those frames."""
    import itertools
    import av
    from freevideo_engine import video_colour
    if None not in times and len(set(times)) == len(times):
        with av.open(path) as source:
            video = source.streams.video[0]
            try:
                source.seek(times[0], stream=video)
                frames = itertools.dropwhile(lambda frame: frame.pts is None or frame.pts < times[0], video_colour.frames(source, video))
                start = next(frames, None)
            except av.error.FFmpegError:
                start = None
            if start is not None and start.pts == times[0]:
                yield start
                yield from frames
                return
    # A file that cannot be gone into in the middle is read from its beginning.
    with av.open(path) as source:
        yield from itertools.islice(video_colour.frames(source), first, None)


def clip(values, context):
    """Two passes over the file: the first counts the frames, the second writes the clip, its end read beside its start for the
    blend. So only a few frames are ever held, whatever the size of the video and the length of the blend."""
    import av
    sound = None
    with av.open(values['video']) as source:
        heard = source.streams.audio[0] if source.streams.audio else None
        # A sound this computer cannot read (no decoder for it): the loop is made without it.
        if heard is not None and heard.codec_context is not None:
            sound = Sound(heard, source.streams.video[0], Path(context.out) / 'sound.part',
                          (source.duration or 0) / av.time_base or plays(values['video']))
    try:
        return _clip(values, context, sound)
    finally:
        if sound is not None:
            sound.close()


def _clip(values, context, sound):
    import collections
    import contextlib
    import av
    from freevideo_engine import video_colour, video_threads
    say = getattr(context, 'progress', lambda fraction: None)      # how far it is, for the bar on the page
    with av.open(values['video']) as source:
        video = source.streams.video[0]
        rate = video.average_rate or 24
        expected = video.frames or float((source.duration or 0) / av.time_base * rate)
        width = video.codec_context.width - video.codec_context.width % 2
        height = video.codec_context.height - video.codec_context.height % 2
        seconds = max(.1, float(values['overlap']))
        wanted = max(1, int(round(seconds * float(rate))))
        times, total = collections.deque(maxlen=wanted), 0
        for packet in source.demux(*([video] if sound is None else [video, source.streams.audio[0]])):
            if packet.stream.type == 'audio':
                sound.take(packet)
                continue
            for frame in packet.decode():
                times.append(frame.pts)
                total += 1
                if expected:
                    say(min(1., total / expected) * READING)
    if total < MIN_FRAMES:
        raise context.refuse(TOO_SHORT, next=LONGER, at='video')
    overlap = max(1, min(wanted, (total - 1) // 2))
    times = list(times)[-overlap:]
    if sound is not None:
        sound.loop(total / float(rate), overlap / float(rate))
    target = Path(context.out) / 'loop.mp4'
    with video_colour.many_frames(), av.open(values['video']) as source, av.open(str(target), 'w') as output, contextlib.closing(ending(values['video'], total - overlap, times)) as tail:
        stream = video_colour.written(output.add_stream('libx264', rate=rate))
        stream.width, stream.height, stream.pix_fmt = width, height, 'yuv420p'
        stream.options = {'crf': '18'}
        video_threads.pin(stream)      # the file does not depend on the computer's processor
        spoken, said, layout = None, 0, None
        if sound is not None and sound.samples is not None:
            layout = 'mono' if sound.channels == 1 else 'stereo'
            spoken = output.add_stream('aac', rate=sound.rate, layout=layout)
            spoken.bit_rate = 192000 if sound.channels == 2 else 96000

        def picture(frame):
            return video_colour.rgb(frame).to_ndarray()[:height, :width]

        def write(array):
            for packet in stream.encode(av.VideoFrame.from_ndarray(array, format='rgb24')):
                output.mux(packet)

        def speak(until):
            nonlocal said
            until = min(until, sound.length)
            while said < until:
                stop = min(said + 1024, sound.length)
                frame = av.AudioFrame.from_ndarray(sound.part(said, stop).reshape(1, -1), format='s16', layout=layout)
                frame.sample_rate, frame.pts, frame.time_base = sound.rate, said, Fraction(1, sound.rate)
                for packet in spoken.encode(frame):
                    output.mux(packet)
                said = stop
        for index, frame in enumerate(video_colour.frames(source)):
            if index >= total - overlap:
                break
            array = picture(frame)
            write(blend_one(picture(next(tail)), array, (index + 1) / (overlap + 1)) if index < overlap else array)
            if spoken is not None:
                speak(int((index + 1) / float(rate) * sound.rate))
            say(READING + (1. - READING) * (index + 1) / (total - overlap))
        for packet in stream.encode():
            output.mux(packet)
        if spoken is not None:
            speak(sound.length)
            for packet in spoken.encode():
                output.mux(packet)
    return {'video': str(target)}


# What the page shows, in its languages. How-to-use in plugin.json calls a setting by the same name.
WORDS = {
    'loop': dict(en='Seamless loop', zh='无缝循环', de='Nahtlose Schleife', es='Bucle continuo', fr='Boucle continue', id='Loop mulus', ru='Бесшовный цикл',
                 tr='Kesintisiz döngü', uk='Безшовний цикл',
                 it='Loop continuo', pl='Płynna pętla', **{'pt-BR': 'Loop contínuo', 'zh-Hant': '無縫循環'}),
    'video': dict(en='Video', zh='视频', de='Video', es='Video', fr='Vidéo', id='Video', ru='Видео', tr='Video', uk='Відео',
                  it='Video', pl='Wideo',
                  **{'pt-BR': 'Vídeo', 'zh-Hant': '影片'}),
    'overlap': dict(en='Blend length', zh='过渡长度', de='Überblendlänge', es='Duración de la transición', fr='Durée du fondu', id='Durasi transisi',
                    ru='Длина перехода', tr='Geçiş süresi', uk='Тривалість переходу',
                    it='Durata della dissolvenza', pl='Długość przejścia', **{'pt-BR': 'Duração da transição', 'zh-Hant': '過渡長度'}),
    'seconds': dict(en='s', zh='秒', de='s', es='s', fr='s', id='dtk', ru='с', tr='sn', uk='с',
                    it='s', pl='s', **{'pt-BR': 's', 'zh-Hant': '秒'}),
    'result': dict(en='Result', zh='结果', de='Ergebnis', es='Resultado', fr='Résultat', id='Hasil', ru='Результат', tr='Sonuç', uk='Результат',
                   it='Risultato', pl='Wynik',
                   **{'pt-BR': 'Resultado', 'zh-Hant': '結果'}),
}


HINT = dict(en='Loops a video; people may look doubled at the join', zh='让视频首尾相接，接头处人物可能重影',
            de='Macht aus einem Video eine Schleife; Personen evtl. doppelt am Übergang', es='Repite un video en bucle; las personas pueden verse dobles en la unión',
            fr='Met une vidéo en boucle ; les personnes peuvent se dédoubler au raccord', id='Membuat video berulang; orang bisa tampak ganda di sambungan',
            ru='Зацикливает видео; на стыке люди могут двоиться', tr='Videoyu döngüye alır; birleşme yerinde kişiler çift görünebilir',
            uk='Зациклює відео; на стику люди можуть двоїтися', it='Mette in loop un video; nel punto di giunzione le persone possono sdoppiarsi',
            pl='Zapętla wideo; na złączeniu osoby mogą wyglądać na podwójne', **{'pt-BR': 'Repete um vídeo em loop; pessoas podem aparecer duplicadas na emenda', 'zh-Hant': '讓影片首尾相接，接頭處人物可能重影'})


def register(api):
    api.node('loop', label=WORDS['loop'], category='look', hint=HINT, inputs=[
        dict(name='video', type='video', label=WORDS['video']),
        dict(name='overlap', type='number', label=WORDS['overlap'], default=1, min=.1, step=.1,
             unit=WORDS['seconds'])],
        outputs=[dict(name='video', type='video', label=WORDS['result'])], run=clip)
