"""What a run of a plugin node is given, checked before it is queued: each input against what the node declares, each
file against its kind and the limits (plugin_host.LIMITS). A refusal says which input and which item."""
from pathlib import Path

from . import plugin_edit, plugin_finds, plugin_host as host
from .canvas_objects import INPUT_KINDS


class Refused(ValueError):
    """`code` as the page knows it; `port` the input's name, `index` the item's place from 0 (for one still missing,
    the place it would have), `limit` the bound passed;
    for a mask of the wrong size, `mask` and `image`, the two as [width, height]."""

    def __init__(self, code, port=None, index=None, limit=None, mask=None, image=None):
        super().__init__(code)
        self.code, self.port, self.index, self.limit, self.mask, self.image = code, port, index, limit, mask, image

    def answer(self):
        return {key: value for key, value in dict(error=self.code, port=self.port, index=self.index, limit=self.limit,
                                                  mask=self.mask, image=self.image).items() if value is not None}


def shown(path):
    """[width, height] of a picture as a person sees it (a note on how to turn it counted), from its header."""
    from .plugin_upright import open_picture
    with open_picture(path) as picture:
        turned = picture.getexif().get(0x0112) in (5, 6, 7, 8)
        return [picture.height, picture.width] if turned else [picture.width, picture.height]


def _look(path):
    """Refused: not really a picture, a video or a sound, or a picture of more pixels than allowed."""
    from .plugin_upright import open_media, open_picture
    try:
        if INPUT_KINDS.get(path.suffix.lower()[1:]) == 'image':
            with open_picture(path) as picture:
                if picture.width * picture.height > host.LIMITS['pixels']:
                    raise Refused('too_many_pixels', limit=host.LIMITS['pixels'])
            return
        with open_media(path) as media:
            if not (media.streams.video or media.streams.audio):
                raise Refused('not_media')
    except Refused:
        raise
    except Exception as error:   # noqa: BLE001 - whatever stops it being opened
        too_large = type(error).__name__ == 'DecompressionBombError'
        raise Refused('too_many_pixels' if too_large else 'not_media', limit=host.LIMITS['pixels'] if too_large else None) from None


def gather(node, inputs, agent=False):
    """{input: value} for plugin_node_run: a file's path, a list of them, None for an optional input left empty, or the
    setting's value. `inputs` is what was sent, {input: reference or list of references or value}. `agent`: one is linked, and finds what
    was not chosen on a video."""
    from . import plugin_node_queue as queue
    inputs = inputs if isinstance(inputs, dict) else {}
    ports = node['inputs']
    settings = {port['name']: inputs.get(port['name'], port.get('default')) for port in ports if port['type'] not in host.MATERIAL + host.PICKS}
    hidden = host.unseen(ports, settings)
    settings = host.settled(ports, settings)
    values, whole = {}, plugin_edit.edited(node.get('kind'), ports) if node.get('kind') == 'video-edit' else None

    def one(port, value, index):
        name = port['name']
        try:
            path = Path(queue._resolve(port, value))
            _look(path)
        except Refused as refused:
            raise Refused(refused.code, name, index, refused.limit) from None
        except ValueError as error:
            raise Refused(str(error), name, index) from None
        except OSError:      # gone since it was looked up
            raise Refused('bad_value', name, index) from None
        return str(path)

    for port in ports:
        name, kind = port['name'], port['type']
        if kind in host.PICKS or plugin_edit.painted(port) and not isinstance(inputs.get(name), str):     # chosen on the video
            try:
                values[name] = plugin_edit.read(port, inputs.get(name))
            except ValueError:
                raise Refused('bad_value', name) from None
            if values[name] is None and kind != 'range' and not port.get('optional') and not str(settings.get(plugin_finds.words_of(node, port, agent)) or '').strip():
                raise Refused('no_area', name)
            continue
        if plugin_edit.painted(port):       # a mask another node made of a video
            port = dict(port, type='video')
        if name == whole and isinstance(inputs.get(name), dict):       # a part of a video in the edit view
            try:
                values[name] = plugin_edit.part(inputs[name], queue._part)
            except ValueError:
                raise Refused('bad_value', name) from None
            try:
                _look(Path(values[name]['part']))
            except Refused as refused:
                raise Refused(refused.code, name, None, refused.limit) from None
            continue
        if kind not in host.MATERIAL:
            value = settings.get(name)
            if kind == 'file' and name in hidden:      # not asked for with what is chosen: the plugin is given None
                values[name] = None
                continue
            try:
                values[name] = queue._resolve_input(value, port) if kind == 'file' else host._value(port, value)
            except ValueError:
                raise Refused('bad_value', name) from None
            continue
        value = inputs.get(name, port.get('default'))
        if 'many' in port:
            value = [] if value is None else value
            if not isinstance(value, list):
                raise Refused('bad_value', name)
            least, most = port['many']['min'], port['many']['max']
            if len(value) > most:
                raise Refused('too_many', name, limit=most)
            if len(value) < least:
                raise Refused('missing_input', name, len(value), least)
            values[name] = [one(port, item, index) for index, item in enumerate(value)]
        elif value is None or value == '':
            if not port.get('optional'):
                raise Refused('missing_input', name)
            values[name] = None
        else:
            values[name] = one(port, value, None)
    for port in ports:      # a mask is painted on a picture: without that picture there is none, and it is as large
        if port['type'] in ('mask',) + host.PICKS and values[port['name']] is not None:
            if values.get(port['of']) is None:
                raise Refused('missing_input', port['of'])
            if port['type'] != 'mask' or plugin_edit.painted(port):
                continue        # it is as large by how it is made; one that was linked is looked at as the run begins
            try:
                mask, image = shown(values[port['name']]), shown(values[port['of']])
            except Exception:   # noqa: BLE001 - gone since it was measured
                raise Refused('not_media', port['name']) from None
            if mask != image:
                raise Refused('mask_size', port['name'], mask=mask, image=image)
    return values
