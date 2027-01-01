"""Landscape to portrait (official plugin): a video node.

The picture goes in the middle at its own proportions and a blurred, enlarged copy of it fills the rest ("blur"), or the
picture is enlarged until it fills the frame and the edges are cut ("crop"). The sound is copied as it is where
an MP4 holds it. Made with PyAV's own filters; nothing else is needed."""
from fractions import Fraction
from pathlib import Path

SIZES = ('1080x1920', '720x1280', '540x960')    # not a setting: 1080x1920; a caller may name another
MODES = ('blur', 'crop')
CHOICES = {'Blurred copy': 'blur', 'Crop': 'crop'}      # the English display names an earlier card saved -> the mode
SHRINK = 8


def _size(text):
    width, height = (int(part) for part in text.split('x'))
    return width, height


def _graph(stream, width, height, mode, strength, matrix='', full=False):
    """`matrix`: which colours the video's numbers mean. Unsaid, the filters turn an HD video's into those of an older one.
    `full`: it uses all 256 levels; the result, as every video here, does not."""
    import av
    # Those of HDR's (bt2020) are turned into BT.709's here; the others stay, and the encoder's entry turns them (video_colour).
    matrix = matrix and f':in_color_matrix={matrix}:out_color_matrix={"bt709" if matrix == "bt2020" else matrix}'
    graph = av.filter.Graph()
    source = graph.add_buffer(template=stream)
    if full:
        levels = graph.add('scale', f'in_range=pc:out_range=tv{matrix}')
        source.link_to(levels)
        source = levels
    sink = graph.add('buffersink')
    if mode == 'crop':
        fill = graph.add('scale', f'{width}:{height}:force_original_aspect_ratio=increase{matrix}')
        cut = graph.add('crop', f'{width}:{height}')
        source.link_to(fill)
        fill.link_to(cut)
        last = graph.add('format', 'yuv420p')
        cut.link_to(last)
        last.link_to(sink)
        return graph
    split = graph.add('split', '2')
    # The blurred copy is made small, blurred, and enlarged again: the same look at a fraction of the work.
    small = graph.add('scale', f'{width // SHRINK}:{height // SHRINK}:force_original_aspect_ratio=increase{matrix}')
    small_cut = graph.add('crop', f'{width // SHRINK}:{height // SHRINK}')
    blur = graph.add('gblur', f'sigma={max(1.0, strength / SHRINK)}')
    big = graph.add('scale', f'{width}:{height}:flags=bicubic{matrix}')
    fit = graph.add('scale', f'{width}:{height}:force_original_aspect_ratio=decrease{matrix}')
    over = graph.add('overlay', '(W-w)/2:(H-h)/2')
    last = graph.add('format', 'yuv420p')
    source.link_to(split)
    split.link_to(small, 0, 0)
    small.link_to(small_cut)
    small_cut.link_to(blur)
    blur.link_to(big)
    big.link_to(over, 0, 0)
    split.link_to(fit, 1, 0)
    fit.link_to(over, 0, 1)
    over.link_to(last)
    last.link_to(sink)
    return graph


def run(values, context):
    import av
    from freevideo_engine import video_colour, video_threads
    from freevideo_engine.plugin_upright import MATRIX, first_frame, onward, sound_into
    source = values['video']
    width, height = _size(values.get('size') if values.get('size') in SIZES else SIZES[0])
    mode = CHOICES.get(values.get('mode'), values.get('mode'))
    mode = mode if mode in MODES else MODES[0]
    strength = max(1, min(100, int(values.get('blur') or 40)))
    target = Path(context.out) / 'portrait.mp4'
    say = getattr(context, 'progress', lambda fraction: None)      # how far it is, for the bar on the page
    with av.open(source) as inside:
        video = inside.streams.video[0]
        audio = inside.streams.audio[0] if inside.streams.audio else None
        first, at = first_frame(source), onward()
        matrix = MATRIX.get(int(first.colorspace), '')
        graph = _graph(video, width, height, mode, strength, matrix, first.color_range == 2)
        numbers = video_colour.BT709 if matrix in ('bt709', 'bt2020') else video_colour.BT601
        graph.configure()
        rate = video.average_rate or Fraction(30)
        total = video.frames or float(Fraction(inside.duration or 0, av.time_base) * rate)
        count = 0
        with av.open(str(target), 'w') as outside:
            out_video = video_colour.written(outside.add_stream('libx264', rate=rate))
            out_video.width, out_video.height, out_video.pix_fmt = width, height, 'yuv420p'
            out_video.codec_context.time_base = video.time_base      # the frames keep their own times: a phone's differ a little
            out_video.options = {'crf': '22', 'preset': 'superfast'}
            video_threads.pin(out_video)      # the file does not depend on the computer's processor
            write_sound = sound_into(outside, audio)
            wanted = [video] + ([audio] if audio is not None else [])
            for packet in inside.demux(*wanted):
                if packet.stream.type == 'audio':
                    write_sound(packet)
                    continue
                for frame in packet.decode():
                    graph.push(frame)
                    while True:
                        try:
                            done = graph.pull()
                        except (av.BlockingIOError, av.EOFError):
                            break
                        done.pts, done.colorspace, done.color_range = at(done), numbers, video_colour.LIMITED
                        for out in out_video.encode(done):
                            outside.mux(out)
                    count += 1
                    if total:
                        say(count / total)
            graph.push(None)
            while True:
                try:
                    done = graph.pull()
                except (av.BlockingIOError, av.EOFError):
                    break
                done.pts, done.colorspace, done.color_range = at(done), numbers, video_colour.LIMITED
                for out in out_video.encode(done):
                    outside.mux(out)
            for out in out_video.encode(None):
                outside.mux(out)
    return dict(video=str(target))


# What the page shows, in its languages. How-to-use in plugin.json calls a setting by the same name.
WORDS = {
    'to_vertical': dict(en='Landscape to vertical', zh='横屏转竖屏', de='Quer- zu Hochformat', es='Horizontal a vertical', fr='Paysage vers vertical',
                        id='Lanskap ke vertikal', ru='Горизонтальное в вертикальное', tr='Yataydan dikeye', uk='Горизонтальне у вертикальне',
                        it='Da orizzontale a verticale', pl='Z poziomu do pionu',
                        **{'pt-BR': 'Horizontal para vertical', 'zh-Hant': '橫向轉直向'}),
    'video': dict(en='Video', zh='视频', de='Video', es='Video', fr='Vidéo', id='Video', ru='Видео', tr='Video', uk='Відео',
                  it='Video', pl='Wideo',
                  **{'pt-BR': 'Vídeo', 'zh-Hant': '影片'}),
    'fill': dict(en='Fill', zh='补齐方式', de='Füllung', es='Relleno', fr='Remplissage', id='Isian', ru='Заполнение', tr='Dolgu', uk='Заповнення',
                 it='Riempimento', pl='Wypełnienie',
                 **{'pt-BR': 'Preenchimento', 'zh-Hant': '補齊方式'}),
    'blur': dict(en='Blurred copy', zh='模糊画面', de='Unscharfe Kopie', es='Copia desenfocada', fr='Copie floutée', id='Salinan buram', ru='Размытая копия',
                 tr='Bulanık kopya', uk='Розмита копія',
                 it='Copia sfocata', pl='Rozmyta kopia', **{'pt-BR': 'Cópia desfocada', 'zh-Hant': '模糊畫面'}),
    'crop': dict(en='Crop', zh='裁切', de='Zuschneiden', es='Recortar', fr='Recadrer', id='Pangkas', ru='Обрезать', tr='Kırp', uk='Обрізати',
                 it='Ritaglia', pl='Kadruj',
                 **{'pt-BR': 'Cortar', 'zh-Hant': '裁切'}),
    'vertical': dict(en='Vertical video', zh='竖屏视频', de='Hochformat-Video', es='Video vertical', fr='Vidéo verticale', id='Video vertikal',
                     ru='Вертикальное видео', tr='Dikey video', uk='Вертикальне відео',
                     it='Video verticale', pl='Pionowe wideo', **{'pt-BR': 'Vídeo vertical', 'zh-Hant': '直向影片'}),
}


HINT = dict(en='Turns landscape video vertical: fill with blur or crop', zh='把横屏视频转成竖屏，可以补边或裁切',
            de='Macht aus Querformat Hochformat: Rand unscharf füllen oder zuschneiden', es='Pasa videos horizontales a vertical: relleno desenfocado o recorte',
            fr='Passe une vidéo paysage en vertical : bords floutés ou recadrage', id='Mengubah video lanskap menjadi vertikal: isi dengan buram atau pangkas',
            ru='Делает горизонтальное видео вертикальным: размытые края или обрезка', tr='Yatay videoyu dikey yapar: bulanık dolgu veya kırpma',
            uk='Робить горизонтальне відео вертикальним: розмиті краї або обрізання', it='Rende verticale un video orizzontale: bordi sfocati o ritaglio',
            pl='Zmienia poziome wideo na pionowe: rozmyte tło lub kadrowanie', **{'pt-BR': 'Deixa vertical um vídeo horizontal: bordas desfocadas ou corte', 'zh-Hant': '把橫向影片轉成直向，可以補邊或裁切'})


def register(api):
    api.node('landscape_to_vertical', label=WORDS['to_vertical'], category='look', hint=HINT, run=run,
             inputs=[dict(name='video', type='video', label=WORDS['video']),
                     dict(name='mode', type='choice', default='blur', label=WORDS['fill'],
                          options=[dict(value='blur', label=WORDS['blur']),
                                   dict(value='crop', label=WORDS['crop'])])],
             outputs=[dict(name='video', type='video', label=WORDS['vertical'])])
