"""The engine's way to weight files that lie in two: the base's and a small one with what only this model has (weight_own).

The tensors are taken from both under the names the model has for them (`Places.load`, and `entry` for the blocks that are read
while sampling). What is a little different in an INT8 matrix is added on the card: by `on_card` for a block that stays there,
and by the LayerOffloader for one on its way. Host copies hold the base's
bytes, as they do beside a weight change (weight_delta), and give the same numbers as the whole files.
"""
from pathlib import Path

from .model_folder import shared, sources
from .weight_delta import ROOT, LayerChange, add, blocks, flat, layer_file
from .weight_own import layout, own_changes

LAYERS = 'transformer_blocks.', 'token_refiner.refiner_blocks.'
KEEP_RESERVE = 4 * 2**30        # what stays free where the changes of streamed blocks are kept between the steps


class Places:
    """Where the weight files of one loaded engine lie, decided once. While it runs the whole files can come back, or go:
    a block read from the base with no change added, or from the whole file with one, would be noise nothing reports."""

    def __init__(self, folder):
        self.folder, self.known, self.found = Path(folder), shared(folder), {}

    def of(self, file):
        if file not in self.found:
            self.found[file] = sources(self.folder, file, self.known)
        return self.found[file]

    def entry(self, file):
        """What SafetensorLayers takes for this weight file: its path, or (the path it would have, where each tensor lies)."""
        found = self.of(file)
        return found[0] if len(found) == 1 else (self.folder / file, layout(*found, file))

    def load(self, file, read):
        """The tensors of a weight file by name, read with `read(path)`. Those outside of the layers are whole; in a layer
        the INT8 ones that differ from the base's wait for the card (`bind`)."""
        found = self.of(file)
        if len(found) == 1:
            return read(found[0])
        places, tensors = layout(*found, file), {path: read(path) for path in found}
        values = {name: tensors[path][there] for name, (path, there) in places.items()}
        for name, (parts, begins) in own_changes(found[1]).items():
            if not name.startswith(LAYERS):
                whole = values[name].clone()
                LayerChange({name: (parts, begins)}, {}).put({name: whole.view(-1)})
                values[name] = whole
        return values

    def tensor(self, file, name):
        """One tensor as the model has it."""
        from .streamed_weights import _open_safetensors
        found = self.of(file)
        path, there = (found[0], name) if len(found) == 1 else layout(*found, file)[name]
        with _open_safetensors(path, framework='pt', device='cpu') as opened:
            value = opened.get_tensor(there)
        if len(found) == 2 and (change := own_changes(found[1], name).get('')):
            value = value.clone()
            add(value.view(-1), *change)
        return value

    def bind(self, model):
        """Each layer of a model whose files lie in two gets its own part."""
        for name, layer in blocks(model):
            found = self.of(layer_file(name))
            if len(found) == 2 and name not in ROOT:
                layer._freevideo_own = Own(found[1], name + '.')


def places(engine):
    """Those of this engine, as it was loaded."""
    found = getattr(engine, 'weight_places', None)
    if found is None:
        found = engine.weight_places = Places(engine.model_folder)
    return found


class Own:
    """What one layer has that the base does not."""

    def __init__(self, path, prefix):
        self.path, self.prefix, self.names, self.ready, self.kept = Path(path), prefix, None, None, False

    def _read(self):
        found = own_changes(self.path, self.prefix)
        if self.names is not None:
            found = {name: value for name, value in found.items() if name in self.names}
        return LayerChange(found, {})

    def prepare(self):
        """For a reader's thread, so that the one that computes finds it read."""
        if self.ready is None:
            self.ready = self._read()

    def change(self, keep=False):
        """`keep`: this block comes to the card at every step; host memory holds its change where there is room for it, else
        it is read with the block each time."""
        from .streamed_weights import converted_fits
        found, self.ready = self.ready or self._read(), None
        if keep and (self.kept or converted_fits(found.bytes(), KEEP_RESERVE)):
            self.ready, self.kept = found, True
        return found

    def only(self, layer):
        """Without the matrices that something else has taken the place of."""
        self.names, self.ready = {name for name, _ in layer.state_dict(keep_vars=True).items()}, None


def on_card(layer):
    """Give a layer that has just come to the card, with the base's bytes, what only this model has."""
    if (own := getattr(layer, '_freevideo_own', None)) is not None:
        change = own.change()
        change.put(flat(layer, change))


def off_card(layer):
    """Back to the base's bytes, which host memory and the files have."""
    if (own := getattr(layer, '_freevideo_own', None)) is not None:
        change = own.change()
        change.take(flat(layer, change), None)
