"""The small picture of what is being sampled, drawn the same way for every model.

After a step a sampler holds the model's prediction of the clean latents. A fixed per-pixel affine map from the latent
channels to RGB draws it small, without the VAE. What is particular to a model is its map (a JSON file, ``Map``) and where
its clean latents are after a step (``clean``, see ``Watch``); everything else is here: whether previews are wanted, the
drawing, the size, the encoding, the file the page reads, from which step on, and that a failure only ends the previews of
this request.

It only reads what the sampler has already made and never writes to it, so the result is identical with previews on or off.
A model that runs in an environment of its own loads this file there as it is: the standard library, torch and Pillow only.
"""
import io
import json
import os
import time
from pathlib import Path

ENV = 'FREEVIDEO_FRAME_PREVIEW'
SIDE = 512          # the longer side of one picture at most
QUALITY = 80
FRAMES = 16         # most pictures in a video's strip; the page's guards use the same bound
WIDTH = 336         # the most columns of each of them
STRIP_QUALITY = 82
# Base64 characters of one picture on a worker's pipe; longer lines are dropped there (128 KiB). Pictures of 16 MP measured
# 15-30 KB as JPEG, so this is never reached in practice.
LIMIT = 96 * 1024


def disabled(environ=None):
    value = (os.environ if environ is None else environ).get(ENV, '')
    return value.strip().lower() in ('0', 'off', 'false', 'no')


class Map:
    """The affine map of one model's latents: ``k`` x ``k`` pixels for each latent, out[j = rgb*k*k + dy*k + dx] =
    sum_c latent[c] * weight[c][j] + bias[j], in [0, 1]. ``source`` is its JSON file, or the tensors of a map that looks at the
    latents around each one too: {'weight': [3*k*k, channels, a, a], 'bias': [3*k*k]}. ValueError when it is malformed."""
    def __init__(self, source):
        self.tensors, self.around = None, None
        if isinstance(source, dict):
            weight, bias = source['weight'], source['bias']
            k = round((weight.shape[0] / 3) ** .5) if weight.ndim == 4 else 0
            if not 1 <= k <= 16 or weight.shape[0] != 3 * k * k or bias.shape != (3 * k * k,) or weight.shape[2] != weight.shape[3] or not weight.shape[3] % 2:
                raise ValueError('Unsupported preview map')
            self.k, self.channels, self.weight, self.bias, self.around = k, weight.shape[1], weight.float(), bias.float(), weight.shape[3] // 2
            return
        value = json.loads(Path(source).read_text(encoding='utf-8'))
        k, channels, weight, bias = value['k'], value['channels'], value['weight'], value['bias']
        outputs = 3 * k * k if type(k) is int else 0
        if (value.get('version') != 1 or not outputs or not 1 <= k <= 8 or type(channels) is not int or not 1 <= channels <= 256
                or len(weight) != channels or any(len(row) != outputs for row in weight) or len(bias) != outputs):
            raise ValueError('Unsupported preview map')
        self.k, self.channels, self.weight, self.bias = k, channels, weight, bias

    def draw(self, latents):
        """float (n, 3, h*k, w*k) of the clean latents (n, h, w, channels); the map stays on their device."""
        import torch
        n, h, w, channels = latents.shape
        if channels != self.channels:
            raise ValueError('unexpected latents')
        if self.tensors is None or self.tensors[0].device != latents.device:
            self.tensors = tuple(torch.as_tensor(value, dtype=torch.float32, device=latents.device) for value in (self.weight, self.bias))
        if self.around is not None:
            around = torch.nn.functional.pad(latents.permute(0, 3, 1, 2).float(), (self.around,) * 4, mode='replicate')
            return torch.nn.functional.pixel_shuffle(torch.nn.functional.conv2d(around, *self.tensors), self.k)
        out = torch.addmm(self.tensors[1], latents.reshape(-1, channels).float(), self.tensors[0])
        return out.reshape(n, h, w, 3, self.k, self.k).permute(0, 3, 1, 4, 2, 5).reshape(n, 3, h * self.k, w * self.k)


def pixels(pictures, *, side=None, width=None):
    """uint8 (height, n * width, 3) numpy strip of float pictures (n, 3, height, width), side by side, each at most
    ``side`` long or ``width`` wide."""
    import torch
    high, wide = pictures.shape[-2:]
    scale = min(side / max(high, wide) if side else 1., width / wide if width else 1.)
    if scale < 1:
        size = (max(1, round(high * scale)), max(1, round(wide * scale)))
        pictures = torch.nn.functional.interpolate(pictures, size=size, mode='area')
    strip = pictures.clamp(0., 1.).mul(255.).round().to(torch.uint8).permute(2, 0, 3, 1)
    return strip.reshape(strip.shape[0], -1, 3).cpu().numpy()


def jpeg(picture, quality=QUALITY):
    """JPEG bytes of a uint8 (height, width, 3) picture."""
    from PIL import Image
    buffer = io.BytesIO()
    Image.fromarray(picture).save(buffer, 'JPEG', quality=quality)
    return buffer.getvalue()


def chosen(count, most=FRAMES):
    """Which of ``count`` latent pictures of a video stand in its strip: evenly spaced, the first and the last with them."""
    most = min(most, count)
    return sorted({round(i * (count - 1) / max(1, most - 1)) for i in range(most)})


def put(path, data):
    """Write the picture the page reads. False: another program has the last one open (Windows), and it stays; the next step
    has a newer one anyway."""
    part = str(path) + '.tmp'
    Path(part).write_bytes(data)
    for wait in (.05, .1, None):
        try:
            os.replace(part, path)
            return True
        except PermissionError:
            if os.name != 'nt':
                raise
            if wait:
                time.sleep(wait)
    return False


def take_away(path):
    for name in (str(path), str(path) + '.tmp'):
        try:
            os.remove(name)
        except OSError:
            pass


class Watch:
    """A sampler calls it after each step with ``(step, total, *state)``, ``state`` being whatever it has at hand;
    ``clean(*state)`` makes of it the clean latents (n, h, w, channels). ``send(step=, total=, width=, height=, jpeg=bytes)``
    receives every picture from step ``first`` on. ``strip``: a video's pictures (``chosen``), side by side, and ``frames`` says
    how many.

    Never raises: the first failure (no map, a full card, a closed pipe) ends the previews of this request, and ``ended()`` is
    told once.
    """
    def __init__(self, send, source, clean, *, first=1, strip=False, ended=None):
        self.send, self.clean, self.first, self.strip, self.ended, self.map = send, clean, first, strip, ended, None
        try:
            if send is not None and not disabled():
                self.map = Map(source)
        except Exception:
            self.stop()

    @property
    def active(self):
        return self.map is not None

    def stop(self):
        self.map = None
        try:
            if self.ended is not None:
                self.ended()
        except Exception:
            pass

    def __call__(self, step, total, *state):
        if self.map is None or step < self.first:
            return
        try:
            import torch
            with torch.no_grad():
                drawn = self.map.draw(self.clean(*state))
                picture = pixels(drawn, **(dict(width=WIDTH) if self.strip else dict(side=SIDE)))
            self.send(step=step, total=total, width=picture.shape[1] // len(drawn), height=picture.shape[0],
                      jpeg=jpeg(picture, STRIP_QUALITY if self.strip else QUALITY), **(dict(frames=len(drawn)) if self.strip else {}))
        except Exception:
            self.stop()


def watch(send, source, clean, **options):
    """A ``Watch``, or None where no picture would come: previews are off, or nobody asks for them."""
    found = Watch(send, source, clean, **options)
    return found if found.active else None
