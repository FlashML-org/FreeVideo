"""Color looks: a look (a 3D colour table) applied to a picture or to every frame of a video.

Eight looks are built in, and one reads a .cube file the person picks (never a path they type: a network path on Windows
would send their sign-in to its owner, and FreeVideo gives a node none but its own folders'), 20 MB at most. The table is
applied with trilinear interpolation on the CPU (numpy), so it needs no graphics card. A video keeps its size, rate and sound.
"""
from functools import lru_cache, partial
from pathlib import Path

SIZE = 17
LOOKS = ('film', 'warm', 'cool', 'black_white', 'vintage', 'clear', 'night', 'high_contrast')


def _luma(rgb):
    return rgb[..., 0] * .2126 + rgb[..., 1] * .7152 + rgb[..., 2] * .0722


def _saturate(rgb, amount):
    grey = _luma(rgb)[..., None]
    return grey + (rgb - grey) * amount


def _curve(rgb, strength):
    """A gentle S-curve around the middle grey."""
    return rgb + strength * (rgb - .5) * (1. - abs(rgb - .5) * 2.) * 2.


def _look(name, rgb):
    import numpy
    if name == 'film':
        out = _curve(rgb, .35)
        out = out * .94 + .03                                   # blacks lifted a little, whites held back
        out = _saturate(out, .92) * numpy.array([1.03, 1., .96])  # warm highlights
    elif name == 'warm':
        out = rgb * numpy.array([1.08, 1.02, .88])
    elif name == 'cool':
        out = rgb * numpy.array([.9, 1., 1.1])
    elif name == 'black_white':
        out = _curve(_luma(rgb)[..., None].repeat(3, axis=-1), .25)
    elif name == 'vintage':
        matrix = numpy.array([[.393, .769, .189], [.349, .686, .168], [.272, .534, .131]])
        out = (rgb @ matrix.T) * .85 + rgb * .15
        out = out * .9 + .05
    elif name == 'clear':
        out = _saturate(rgb, 1.15) * 1.06 + .02
        out = out * numpy.array([.98, 1., 1.03])
    elif name == 'night':
        out = _saturate(rgb, .8) * numpy.array([.55, .66, .9])
    elif name == 'high_contrast':
        out = _curve(rgb, 1.0)
    else:
        raise ValueError('look')
    return numpy.clip(out, 0., 1.)


def built_in(name):
    """The look as a (SIZE, SIZE, SIZE, 3) table indexed [r, g, b]."""
    import numpy
    axis = numpy.linspace(0., 1., SIZE)
    grid = numpy.stack(numpy.meshgrid(axis, axis, axis, indexing='ij'), axis=-1)
    return _look(name, grid).astype('float32')


def read_cube(path):
    """A .cube file as the same table; raises ValueError when it is not a 3D table of at most 65 points a side."""
    import numpy
    if Path(path).stat().st_size > 20 * 1024 * 1024:
        raise ValueError('cube')
    size, rows, low, high = None, [], numpy.zeros(3), numpy.ones(3)
    for line in Path(path).read_text(encoding='utf-8-sig', errors='replace').splitlines():      # -sig: Notepad may put a mark before the first word
        words = line.split('#')[0].split()
        if not words:
            continue
        if words[0] == 'LUT_3D_SIZE':
            size = int(words[1])
        elif words[0] == 'DOMAIN_MIN':
            low = numpy.array([float(word) for word in words[1:4]])
        elif words[0] == 'DOMAIN_MAX':
            high = numpy.array([float(word) for word in words[1:4]])
        elif words[0] == 'LUT_3D_INPUT_RANGE':
            low, high = (numpy.full(3, float(word)) for word in words[1:3])
        elif words[0] in ('TITLE', 'LUT_1D_SIZE', 'LUT_1D_INPUT_RANGE'):
            if words[0] == 'LUT_1D_SIZE':
                raise ValueError('cube')
        elif len(words) == 3:
            rows.append([float(word) for word in words])
    if size is None or not 2 <= size <= 65 or len(rows) != size ** 3:
        raise ValueError('cube')
    table = numpy.array(rows, dtype='float32').reshape(size, size, size, 3)   # file order: red runs fastest
    table = table.transpose(2, 1, 0, 3)                                       # -> [r, g, b]
    if not (numpy.isfinite(table).all() and numpy.isfinite([low, high]).all() and (high > low).all()):
        raise ValueError('cube')
    if low.any() or (high != 1.).any():
        table = _over_all(table, low, high)
    return table.clip(0., 1.).astype('float32')


def _over_all(table, low, high):
    """A table whose points stand for the colours from `low` to `high`, as one of 65 points from 0 to 1."""
    import numpy
    line, size = numpy.linspace(0., 1., 65), len(table)
    for axis in range(3):
        position = ((line - low[axis]) / (high[axis] - low[axis]) * (size - 1)).clip(0., size - 1)
        first = numpy.minimum(position.astype('int32'), size - 2)
        part = (position - first).reshape([-1 if one == axis else 1 for one in range(4)])
        table = table.take(first, axis) * (1. - part) + table.take(first + 1, axis) * part
    return table


def apply(table, rgb, strength=1.):
    """rgb: uint8 (h, w, 3); returns uint8 of the same shape, `strength` (0 to 1) of the way to the look."""
    import numpy
    size = table.shape[0]
    out = numpy.empty(rgb.shape, dtype='uint8')
    step = max(1, 400000 // max(1, rgb.shape[1]))
    for top in range(0, rgb.shape[0], step):
        block = rgb[top:top + step].astype('float32') / 255.
        position = block * (size - 1)
        low = numpy.minimum(position.astype('int32'), size - 2)
        fraction = position - low
        r0, g0, b0 = low[..., 0], low[..., 1], low[..., 2]
        fr, fg, fb = (fraction[..., k:k + 1] for k in range(3))
        mixed = 0.
        for dr in (0, 1):
            for dg in (0, 1):
                for db in (0, 1):
                    weight = (fr if dr else 1. - fr) * (fg if dg else 1. - fg) * (fb if db else 1. - fb)
                    mixed = mixed + weight * table[r0 + dr, g0 + dg, b0 + db]
        result = block + (mixed - block) * float(strength)
        out[top:top + step] = numpy.clip(result * 255. + .5, 0., 255.).astype('uint8')
    return out


def full_table(table, strength):
    """Every one of the 256**3 colours through `apply` once, so a frame is one lookup, the same bytes: 2**24 numbers, each
    one colour's red, green and blue from its lowest byte up."""
    import numpy
    from concurrent.futures import ThreadPoolExecutor
    full, piece = numpy.empty(2 ** 24, dtype='<u4'), 2 ** 24 // 32

    def fill(start):
        every = numpy.arange(start, start + piece, dtype='uint32')
        colours = numpy.stack([every >> 16, (every >> 8) & 255, every & 255], axis=-1).astype('uint8')
        looked = apply(table, colours.reshape(512, -1, 3), strength).reshape(-1, 3).astype('<u4')
        full[start:start + piece] = looked[:, 0] | looked[:, 1] << 8 | looked[:, 2] << 16
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(fill, range(0, 2 ** 24, piece)))
    return full


def apply_full(full, rgb):
    import numpy
    height, width = rgb.shape[:2]
    asked = numpy.zeros((height, width, 4), dtype='uint8')
    asked[..., 2], asked[..., 1], asked[..., 0] = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    found = full.take(asked.view('<u4')[..., 0])
    return numpy.ascontiguousarray(found.view('uint8').reshape(height, width, 4)[..., :3])


OWN = 'own'      # the look of the person's own .cube file


def _table(values, context):
    return _own_table(values['cube'], partial(context.refuse, at='cube')) if values['look'] == OWN else built_in(values['look'])


def picture(values, context):
    from PIL import Image
    from freevideo_engine.picture_open import open_picture
    table = _table(values, context)
    source = open_picture(values['image'])
    profile = source.info.get('icc_profile') if source.mode in ('RGB', 'RGBA', 'P') else None      # which colors a phone's numbers mean
    if source.has_transparency_data:      # also where a color of its list, or one gray, stands for the see-through parts; a Lab picture's A is a color
        source = source.convert('RGBA')
    alpha = source.getchannel('A') if source.mode == 'RGBA' else None
    import numpy
    rgb = apply(table, numpy.asarray(source.convert('RGB')), float(values['strength']) / 100.)
    result = Image.fromarray(rgb)
    if alpha is not None:
        result.putalpha(alpha)
    target = Path(context.out) / 'looked.png'
    result.save(target, icc_profile=profile)
    return {'image': str(target)}


def clip(values, context):
    import av
    from freevideo_engine import video_colour, video_threads
    from freevideo_engine.plugin_upright import onward, sound_into
    full = full_table(_table(values, context), float(values['strength']) / 100.)
    target = Path(context.out) / 'looked.mp4'
    say = getattr(context, 'progress', lambda fraction: None)      # how far it is, for the bar on the page
    with video_colour.many_frames(), av.open(values['video']) as source, av.open(str(target), 'w') as output:
        video = source.streams.video[0]
        rate = video.average_rate or 24
        total = video.frames or float((source.duration or 0) / av.time_base * rate)
        count = 0
        stream = video_colour.written(output.add_stream('libx264', rate=rate))
        stream.width, stream.height = video.codec_context.width - video.codec_context.width % 2, \
            video.codec_context.height - video.codec_context.height % 2
        stream.pix_fmt, stream.codec_context.time_base = 'yuv420p', video.time_base
        stream.options = {'crf': '18'}
        video_threads.pin(stream)      # the file does not depend on the computer's processor
        at = onward()
        audio_in = source.streams.audio[0] if source.streams.audio else None
        write_sound = sound_into(output, audio_in)
        streams = [video] + ([audio_in] if audio_in is not None else [])
        for packet in source.demux(*streams):
            if packet.stream is audio_in:
                write_sound(packet)
                continue
            # The empty packet that ends the demux flushes the decoder: the last frames come out of it.
            for frame in packet.decode():
                rgb = video_colour.rgb(video_colour.told(source, frame)).to_ndarray()[:stream.height, :stream.width]
                done = av.VideoFrame.from_ndarray(apply_full(full, rgb), format='rgb24')
                done.pts, done.time_base = at(frame), frame.time_base
                for encoded in stream.encode(done):
                    output.mux(encoded)
                count += 1
                if total:
                    say(count / total)
        for encoded in stream.encode():
            output.mux(encoded)
    return {'video': str(target)}


def _own_table(path, refuse):
    try:
        return read_cube(path)      # one that begins as a network path is in FreeVideo's own folder, on a network drive
    except FileNotFoundError:
        raise refuse(WORDS['not_here'], next=WORDS['copy_it']) from None
    except (ValueError, IndexError):
        raise refuse(WORDS['not_usable'], next=WORDS['use_cube']) from None


def quick(table, rgb, strength):
    """As apply, by Pillow's own code: many times faster, at most a level or two of 255 apart. For the picture that follows
    the slider; what is made uses apply."""
    import numpy
    from PIL import Image, ImageFilter
    size = table.shape[0]
    line = numpy.linspace(0., 1., size, dtype='float32')
    same = numpy.stack(numpy.meshgrid(line, line, line, indexing='ij'), -1)
    mixed = numpy.clip(same + (table - same) * strength, 0., 1.).transpose(2, 1, 0, 3)      # Pillow counts red first
    look = ImageFilter.Color3DLUT(size, mixed.astype('float32').reshape(-1))
    return numpy.array(Image.fromarray(rgb).filter(look))


@lru_cache(maxsize=2)
def _picked(path, changed):
    """A picked file's table, read once while its strength is moved."""
    return read_cube(path)


def shown(field):
    """The picture with the look at a strength, while the person tries them (a node's `preview`)."""
    def draw(values, context):
        import numpy
        if values['look'] != OWN:
            table = built_in(values['look'])
        else:
            try:
                table = _picked(values['cube'], Path(values['cube']).stat().st_mtime_ns) if values['cube'] else None
            except (OSError, ValueError, IndexError):      # Generate says what is wrong with it
                table = None
        looked = values[field] if table is None else quick(table, values[field], float(values['strength']) / 100.)
        opacity = context.opacity[field]      # what is see-through stays so, as in what is made
        return looked if opacity is None else numpy.dstack([looked, opacity])
    return draw


# What the page shows, in its languages. How-to-use in plugin.json calls a setting by the same name.
WORDS = {
    'look_picture': dict(en='Image color grade', zh='图片调色', de='Farblook für Bilder', es='Gradación de color de imagen', fr='Étalonnage d’image',
                         id='Gradasi warna gambar', ru='Цветокоррекция изображения', tr='Görsel renk düzenleme', uk='Корекція кольору зображення',
                         it='Correzione colore immagine', pl='Korekcja kolorów obrazu',
                         **{'pt-BR': 'Gradação de cor de imagem', 'zh-Hant': '圖片調色'}),
    'look_video': dict(en='Video color grade', zh='视频调色', de='Farblook für Videos', es='Gradación de color de video', fr='Étalonnage de vidéo',
                       id='Gradasi warna video', ru='Цветокоррекция видео', tr='Video renk düzenleme', uk='Корекція кольору відео',
                       it='Correzione colore video', pl='Korekcja kolorów wideo',
                       **{'pt-BR': 'Gradação de cor de vídeo', 'zh-Hant': '影片調色'}),
    'image': dict(en='Image', zh='图片', de='Bild', es='Imagen', fr='Image', id='Gambar', ru='Изображение', tr='Görsel', uk='Зображення',
                  it='Immagine', pl='Obraz',
                  **{'pt-BR': 'Imagem', 'zh-Hant': '圖片'}),
    'video': dict(en='Video', zh='视频', de='Video', es='Video', fr='Vidéo', id='Video', ru='Видео', tr='Video', uk='Відео',
                  it='Video', pl='Wideo',
                  **{'pt-BR': 'Vídeo', 'zh-Hant': '影片'}),
    'look': dict(en='Look', zh='风格', de='Look', es='Estilo', fr='Rendu', id='Gaya', ru='Стиль', tr='Görünüm', uk='Стиль',
                 it='Stile', pl='Styl',
                 **{'pt-BR': 'Estilo', 'zh-Hant': '風格'}),
    'cube': dict(en='Color file', zh='调色文件', de='Farbdatei', es='Archivo de color', fr='Fichier de couleur', id='File warna', ru='Файл цвета',
                 tr='Renk dosyası', uk='Файл кольору',
                 it='File colore', pl='Plik kolorów', **{'pt-BR': 'Arquivo de cor', 'zh-Hant': '調色檔案'}),
    'strength': dict(en='Strength', zh='强度', de='Stärke', es='Intensidad', fr='Intensité', id='Kekuatan', ru='Сила', tr='Güç', uk='Сила',
                     it='Intensità', pl='Siła',
                     **{'pt-BR': 'Intensidade', 'zh-Hant': '強度'}),
    'film': dict(en='Film', zh='胶片', de='Film', es='Película', fr='Pellicule', id='Film', ru='Пленка', tr='Film', uk='Плівка',
                 it='Pellicola', pl='Klisza',
                 **{'pt-BR': 'Filme', 'zh-Hant': '膠片'}),
    'warm': dict(en='Warm', zh='暖调', de='Warm', es='Cálido', fr='Chaud', id='Hangat', ru='Теплый', tr='Sıcak', uk='Теплий',
                 it='Caldo', pl='Ciepłe',
                 **{'pt-BR': 'Quente', 'zh-Hant': '暖調'}),
    'cool': dict(en='Cool', zh='冷调', de='Kühl', es='Frío', fr='Froid', id='Sejuk', ru='Холодный', tr='Soğuk', uk='Холодний',
                 it='Freddo', pl='Zimne',
                 **{'pt-BR': 'Frio', 'zh-Hant': '冷調'}),
    'black_white': dict(en='Black and white', zh='黑白', de='Schwarzweiß', es='Blanco y negro', fr='Noir et blanc', id='Hitam putih', ru='Черно-белый',
                        tr='Siyah beyaz', uk='Чорно-білий',
                        it='Bianco e nero', pl='Czarno-białe', **{'pt-BR': 'Preto e branco', 'zh-Hant': '黑白'}),
    'vintage': dict(en='Vintage', zh='复古', de='Vintage', es='Vintage', fr='Vintage', id='Vintage', ru='Винтаж', tr='Vintage', uk='Вінтаж',
                    it='Vintage', pl='Retro',
                    **{'pt-BR': 'Vintage', 'zh-Hant': '復古'}),
    'clear': dict(en='Clear', zh='清透', de='Klar', es='Nítido', fr='Lumineux', id='Jernih', ru='Чистый', tr='Berrak', uk='Чистий',
                  it='Limpido', pl='Przejrzyste',
                  **{'pt-BR': 'Límpido', 'zh-Hant': '清透'}),
    'night': dict(en='Night', zh='夜色', de='Nacht', es='Noche', fr='Nuit', id='Malam', ru='Ночь', tr='Gece', uk='Ніч',
                  it='Notte', pl='Noc', **{'pt-BR': 'Noite', 'zh-Hant': '夜色'}),
    'high_contrast': dict(en='High contrast', zh='高对比', de='Hoher Kontrast', es='Alto contraste', fr='Contraste élevé', id='Kontras tinggi',
                          ru='Высокий контраст', tr='Yüksek kontrast', uk='Високий контраст',
                          it='Contrasto elevato', pl='Wysoki kontrast', **{'pt-BR': 'Alto contraste', 'zh-Hant': '高對比'}),
    'own': dict(en='Import from file…', zh='从文件导入…', de='Aus Datei importieren…', es='Importar desde archivo…', fr='Importer depuis un fichier…',
                id='Impor dari file…', ru='Импорт из файла…', tr='Dosyadan içe aktar…', uk='Імпортувати з файлу…',
                it='Importa da file…', pl='Importuj z pliku…',
                **{'pt-BR': 'Importar de arquivo…', 'zh-Hant': '從檔案匯入…'}),
    'not_here': dict(en='The color file is not on this computer.', zh='调色文件不在这台电脑上。', de='Die Farbdatei befindet sich nicht auf diesem Computer.',
                     es='El archivo de color no está en este equipo.', fr='Le fichier de couleur n’est pas sur cet ordinateur.',
                     id='File warna tidak ada di komputer ini.', ru='Файл цвета находится не на этом компьютере.', tr='Renk dosyası bu bilgisayarda değil.',
                     uk='Файл кольору не на цьому комп’ютері.',
                     it='Il file colore non è su questo computer.', pl='Pliku kolorów nie ma na tym komputerze.', **{'pt-BR': 'O arquivo de cor não está neste computador.', 'zh-Hant': '調色檔案不在這台電腦上。'}),
    'copy_it': dict(en='Copy it to this computer, then choose it again.', zh='请复制到这台电脑，再重新选择。',
                    de='Kopieren Sie sie auf diesen Computer und wählen Sie sie dann erneut aus.', es='Cópielo en este equipo y vuelva a elegirlo.',
                    fr='Copiez-le sur cet ordinateur, puis choisissez-le à nouveau.', id='Salin ke komputer ini, lalu pilih lagi.',
                    ru='Скопируйте его на этот компьютер и выберите снова.', tr='Bu bilgisayara kopyalayın, sonra yeniden seçin.',
                    uk='Скопіюйте його на цей комп’ютер і виберіть знову.',
                    it='Copiarlo su questo computer, quindi sceglierlo di nuovo.',
                    pl='Skopiuj go na ten komputer, a potem wybierz ponownie.',
                    **{'pt-BR': 'Copie para este computador e escolha novamente.', 'zh-Hant': '請複製到這台電腦，再重新選擇。'}),
    'not_usable': dict(en='This color file cannot be used.', zh='这个调色文件不能使用。', de='Diese Farbdatei kann nicht verwendet werden.',
                       es='Este archivo de color no se puede usar.', fr='Ce fichier de couleur est inutilisable.', id='File warna ini tidak dapat digunakan.',
                       ru='Этот файл цвета использовать нельзя.', tr='Bu renk dosyası kullanılamıyor.', uk='Цей файл кольору не можна використати.',
                       it='Questo file colore non può essere usato.', pl='Nie można użyć tego pliku kolorów.',
                       **{'pt-BR': 'Este arquivo de cor não pode ser usado.', 'zh-Hant': '這個調色檔案不能使用。'}),
    'use_cube': dict(en='Use a 3D .cube file.', zh='请换一个 3D 的 .cube 文件。', de='Verwenden Sie eine 3D-Datei im .cube-Format.', es='Use un archivo .cube 3D.',
                     fr='Utilisez un fichier .cube 3D.', id='Gunakan file .cube 3D.', ru='Используйте файл .cube с 3D-таблицей.',
                     tr='3D bir .cube dosyası kullanın.', uk='Використайте 3D-файл .cube.',
                     it='Usare un file .cube 3D.', pl='Użyj pliku 3D .cube.',
                     **{'pt-BR': 'Use um arquivo .cube 3D.', 'zh-Hant': '請換一個 3D 的 .cube 檔案。'}),
}


HINT = dict(en='Color looks for images and video, or your own', zh='给图片和视频换一种色调，也可以用自己的调色文件',
            de='Farblooks für Bilder und Videos, auch eigene', es='Estilos de color para imágenes y videos, o el suyo propio',
            fr='Rendus de couleur pour images et vidéos, ou le vôtre', id='Gaya warna untuk gambar dan video, atau milik Anda sendiri',
            ru='Цветовые стили для изображений и видео, в том числе свои', tr='Görsel ve videolar için renk stilleri, kendi dosyanız da olur',
            uk='Колірні стилі для зображень і відео, зокрема власні', it='Stili di colore per immagini e video, anche personali',
            pl='Style kolorów dla obrazów i wideo, także własne', **{'pt-BR': 'Estilos de cor para imagens e vídeos, ou o seu próprio', 'zh-Hant': '給圖片和影片換一種色調，也可以用自己的調色檔案'})


def register(api):
    looks = [dict(value=name, label=WORDS[name]) for name in LOOKS + (OWN,)]
    own = dict(cube=_own_table)
    ports = [dict(name='look', type='choice', label=WORDS['look'], options=looks, default='film'),
             dict(name='cube', type='file', label=WORDS['cube'], accept=['.cube'], when=dict(look=OWN)),
             dict(name='strength', type='number', label=WORDS['strength'], default=100, min=0, max=100, step=1, unit='%')]
    image, video = dict(name='image', type='image', label=WORDS['image']), dict(name='video', type='video', label=WORDS['video'])
    api.node('look_picture', label=WORDS['look_picture'], category='look', hint=HINT, inputs=[image] + ports, outputs=[image], run=picture, preview=shown('image'), checks=own)
    api.node('look_video', label=WORDS['look_video'], category='look', hint=HINT, inputs=[video] + ports, outputs=[video], run=clip, preview=shown('video'), checks=own)
