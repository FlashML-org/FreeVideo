"""Remove background: cuts the subject out of a picture as a transparent PNG (BiRefNet, MIT licence).

The full model (Swin-L, half precision) or the light one (Swin-T): freevideo_engine.cutout_model says which, and fetches it before the
node takes the graphics card, from Hugging Face or the ModelScope mirror, checked against its SHA-256.
"""
from pathlib import Path

from freevideo_engine import cutout_model as models, room

SIZE = 1024
SEEN = 26        # of 255: a cutout with nothing more solid than this in it shows nothing
MEAN, STD = (0.485, 0.456, 0.406), (0.229, 0.224, 0.225)


def fetch(api, row):
    """The weights file of one size: here already, or the core's download (Hugging Face, then the ModelScope mirror, SHA-256 checked, resumed)."""
    return api.download(row['urls'], row['sha256'], row['bytes'], mirror=models.MIRROR + row['file'], name=row['file'])


def _graphics():
    """What this card can give the network at all: which one is used shows in the cutout, so it does not go by what other
    programs hold just now."""
    try:
        return room.most()
    except Exception:
        return None


def made(variant, device, path, out, api=None, loaded=lambda: None, weights=None):
    """The cutout, on `device`; on the processor where the card turns out not to have the room (the same network)."""
    def run_on(where):
        network = load(variant, where, api, weights)      # most of the time: the model read from disk
        loaded()
        return cut(path, out, network, where)
    if device == 'cuda':
        try:
            with room.limited():
                return run_on(device)
        except Exception as error:
            if not room.card_full(error):
                raise
        # Outside the handler, so that the network that did not fit is let go.
        room.budget.empty()
    return run_on('cpu')


def build(make, state):
    """The network made by `make()` and filled from `state`. It is made without values (meta) and takes the file's tensors as
    they are: the random start the weights would overwrite is not computed (2-3 s a run). Should the file leave anything
    unset (a table the model makes itself), the plain way is used instead."""
    import torch
    with torch.device('meta'):
        network = make()
    network.load_state_dict(state, strict=False, assign=True)
    if any(parameter.is_meta for parameter in network.parameters()) or any(buffer.is_meta for buffer in network.buffers()):
        network = make()
        network.load_state_dict(state)
    return network


def load(variant, device, api=None, weights=None):
    import torch
    from safetensors.torch import load_file
    import importlib.util
    spec = importlib.util.spec_from_file_location('freevideo_birefnet_model', Path(__file__).resolve().parent / 'model.py')
    birefnet = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(birefnet)
    row = models.VARIANTS[variant]
    dtype = torch.float16 if device == 'cuda' else torch.float32
    state = load_file(str(weights or fetch(api, row)))
    return build(lambda: birefnet.BiRefNet(row['backbone']), state).to(device=device, dtype=dtype).eval()


class Nothing(ValueError):
    """The network saw no subject: the cutout would be an empty picture."""


def cut(path, out, network, device):
    """The picture at `path` with everything but its subject made transparent, saved in `out` as a PNG."""
    import numpy
    import torch
    from PIL import Image, ImageChops, ImageOps
    from freevideo_engine.picture_open import open_picture
    from freevideo_engine.picture_size import resize
    with open_picture(path) as opened:
        picture = ImageOps.exif_transpose(opened).convert('RGBA')
        profile = opened.info.get('icc_profile') if opened.mode in ('RGB', 'RGBA', 'P') else None      # one for print or gray does not describe the PNG
    before = picture.getchannel('A')      # what is see-through already stays so
    picture = picture.convert('RGB')
    small = numpy.asarray(resize(picture, (SIZE, SIZE), Image.BILINEAR), dtype=numpy.float32) / 255.
    small = (small - numpy.array(MEAN, dtype=numpy.float32)) / numpy.array(STD, dtype=numpy.float32)
    dtype = next(network.parameters()).dtype
    batch = torch.from_numpy(small.transpose(2, 0, 1)).unsqueeze(0).to(device=device, dtype=dtype)
    with torch.no_grad():
        mask = network(batch)[-1].sigmoid().float().cpu()[0, 0]
    mask = resize(Image.fromarray((mask.numpy().clip(0, 1) * 255 + .5).astype('uint8')), picture.size, Image.BILINEAR)
    kept = ImageChops.multiply(mask, before)
    if kept.getextrema()[1] < SEEN:
        raise Nothing('no subject')
    picture.putalpha(kept)
    target = str(out) + '/remove-background.png'
    picture.save(target, icc_profile=profile)
    return target


# What the page shows, in its languages. How-to-use in plugin.json calls a setting by the same name.
WORDS = {
    'remove': dict(en='Remove background', zh='去背景', de='Hintergrund entfernen', es='Quitar fondo', fr='Supprimer l’arrière-plan', id='Hapus latar',
                   ru='Удалить фон', tr='Arka planı kaldır', uk='Видалити фон',
                   it='Rimuovi sfondo', pl='Usuń tło', **{'pt-BR': 'Remover fundo', 'zh-Hant': '去背景'}),
    'image': dict(en='Image', zh='图片', de='Bild', es='Imagen', fr='Image', id='Gambar', ru='Изображение', tr='Görsel', uk='Зображення',
                  it='Immagine', pl='Obraz',
                  **{'pt-BR': 'Imagem', 'zh-Hant': '圖片'}),
    'cutout': dict(en='Cutout', zh='抠图', de='Freisteller', es='Recorte', fr='Détourage', id='Potongan', ru='Вырезка', tr='Kesim', uk='Вирізка',
                   it='Scontorno', pl='Wycięcie',
                   **{'pt-BR': 'Recorte', 'zh-Hant': '去背'}),
    'nothing': dict(en='No subject was found in this image. Choose another one.', zh='没有在这张图片里找到主体，请换一张。',
                    de='In diesem Bild wurde kein Motiv gefunden. Wählen Sie ein anderes.', es='No se encontró ningún sujeto en esta imagen. Elija otra.',
                    fr='Aucun sujet n’a été trouvé dans cette image. Choisissez-en une autre.', id='Tidak ada subjek yang ditemukan pada gambar ini. Pilih gambar lain.',
                    ru='На этом изображении не найден объект. Выберите другое.', tr='Bu görselde bir özne bulunamadı. Başka bir görsel seçin.',
                    uk='На цьому зображенні не знайдено об’єкта. Виберіть інше.',
                    it="Nessun soggetto trovato in questa immagine. Sceglierne un'altra.",
                    pl='Na tym obrazie nie znaleziono głównego obiektu. Wybierz inny.',
                    **{'pt-BR': 'Nenhum objeto principal foi encontrado nesta imagem. Escolha outra.', 'zh-Hant': '沒有在這張圖片裡找到主體，請換一張。'}),
}


HINT = dict(en="Cuts out an image's subject as a transparent PNG", zh='取出图片的主体，存成透明背景的 PNG',
            de='Stellt das Motiv eines Bildes als transparentes PNG frei', es='Recorta el sujeto de una imagen como PNG transparente',
            fr='Détoure le sujet d’une image en PNG transparent', id='Memotong subjek gambar menjadi PNG transparan',
            ru='Вырезает объект изображения в прозрачный PNG', tr='Görseldeki konuyu saydam bir PNG olarak ayırır',
            uk='Вирізає об’єкт зображення в прозорий PNG', it="Ritaglia il soggetto di un'immagine come PNG trasparente",
            pl='Wycina obiekt z obrazu jako przezroczysty PNG', **{'pt-BR': 'Recorta o assunto de uma imagem como PNG transparente', 'zh-Hant': '取出圖片的主體，存成透明背景的 PNG'})


def register(api):
    def run(values, context):
        variant, device = models.pick(_graphics(), models.here() or ('full', 'light'))
        try:
            report = getattr(context, 'progress', lambda fraction: None)
            return {'cutout': made(variant, device, values['image'], context.out, api, lambda: report(.7))}
        except Nothing:
            raise context.refuse(WORDS['nothing'], at='image') from None

    api.node('cutout', label=WORDS['remove'], category='content', hint=HINT,
             inputs=[{'name': 'image', 'type': 'image', 'label': WORDS['image']}],
             outputs=[{'name': 'cutout', 'type': 'image', 'label': WORDS['cutout']}], run=run, gpu=True)
