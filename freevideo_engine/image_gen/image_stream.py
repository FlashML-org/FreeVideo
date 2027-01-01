"""Layer streaming for the image model's DiT blocks and text-encoder layers.

The engine's ``LayerOffloader`` already does what the image model needs:
frozen CPU weights packed into pinned planes, two CUDA slots, a copy stream and
one layer of prefetch, with weights rebound only while a layer runs. This
module wraps it for a stack of identical layers and adds the one thing the
video path does not need: choosing, per request, how many of the first layers
stay on the card between uses (``set_resident``).

A stack must be run front to back every pass (the offloader enforces it): 32
DiT blocks each denoising step, 36 encoder layers once per prompt.
"""
from contextlib import contextmanager

from ..offload import LayerOffloader, pin_layer_weights


IMAGE_WORKING_RESERVE = 6 * 2**30  # private memory beyond the weights: tensors, tokenizer, decoder, the process itself


def cgroup_pin_cap(reserve=IMAGE_WORKING_RESERVE):
    """Bytes of locked weights a memory-limited group can take, or None without a limit.

    ``live_pin_capacity`` reads the machine's free memory, which a container or
    systemd scope with a lower cap does not share; locked pages cannot be
    reclaimed, so what is left of the cap after the working set bounds them.
    """
    from ..hardware import cgroup_memory
    group = cgroup_memory()
    room = group.get('reclaimable_available_bytes', group.get('available_bytes'))
    return None if room is None else max(0, room - reserve)


def checkpoint_layer_source(path, layers, prefix='blocks.'):
    """A direct-read source of the checkpoint for the streamed layers, or None.

    A layer that does not stay pinned is read from the file by page faults
    when its weights are views of the mapped checkpoint: one stream at about
    a third of the drive's sequential rate, which was the whole cost of a
    16 GB machine's step. The video engine's reader takes the bytes with
    large direct reads, ahead of the layer that is computing. The module
    names its int8 weights ``weight_int8`` where the file says ``weight``;
    a name the file does not hold under either spelling leaves the layers
    on the mapped views.
    """
    from ..streamed_weights import SafetensorLayers
    try:
        source = SafetensorLayers([path], [f'{prefix}{index}.' for index in range(len(layers))], direct_read=True)
    except (OSError, ValueError, KeyError):
        return None
    for index, layer in enumerate(layers):
        for name, _ in list(layer.named_parameters()) + list(layer.named_buffers()):
            key = f'{prefix}{index}.{name}'
            if key in source.keys:
                continue
            stored = key.replace('weight_int8', 'weight')
            if stored not in source.keys:
                return None
            source.keys[key] = source.keys[stored]
            source.byte_ranges[key] = source.byte_ranges[stored]
    return source


@contextmanager
def asked_between(layers, check):
    """``check()`` before each of ``layers`` runs, before its weights are brought: what it raises ends the pass between two
    layers, the one before it finished and let go of (``StreamedStack.end_between``)."""
    hooks = [layer.register_forward_pre_hook(lambda *_: check(), prepend=True) for layer in layers]
    try:
        yield
    finally:
        for hook in hooks:
            hook.remove()


class StreamedStack:
    """``layers`` hold frozen CPU weights; they are moved to the card on use."""

    def __init__(self, layers, *, name, device='cuda', pin=True, max_pin_bytes=None, prefetch=True, host_prefetch=None,
                 progress=None, weight_source=None):
        self.name = name
        self.layers = list(layers)
        if not self.layers:
            raise ValueError('StreamedStack needs at least one layer')
        # Host bytes of every layer, pinned or not: the weights hold this much of
        # the host whichever storage they ended up on.
        self.host_bytes = sum(tensor.numel() * tensor.element_size() for layer in self.layers
                              for tensor in list(layer.parameters()) + list(layer.buffers()))
        # Pinning is an optimization: a host that refuses it costs transfer
        # speed, not the request (pin_layer_weights keeps the unpinned layers
        # on their ordinary storage and the offloader stages them).
        pin_options = {'progress': progress} if progress is not None else {}
        cap = cgroup_pin_cap()
        if cap is not None:
            max_pin_bytes = cap if max_pin_bytes is None else min(max_pin_bytes, cap)
        self.pinned_bytes = pin_layer_weights(self.layers, max_bytes=max_pin_bytes, **pin_options) if pin else 0
        self.offloader = LayerOffloader(self.layers, device=device, prefetch=prefetch, host_prefetch=host_prefetch,
                                      weight_source=weight_source)
        self.layer_bytes = max(sum(count * parameter.element_size()
                                   for parameter, _, _, _, count, _ in entries)
                               for entries in self.offloader.layout)
        self.resident = 0

    @property
    def pinned_layers(self):
        return sum(self.offloader.pinned_layers)

    def set_resident(self, count):
        """Keep the first ``count`` layers' weights on the card after their first use.

        Only at a pass boundary (between requests, or between stages). The
        planes fill during the next pass through the normal streaming path, so
        the first pass after raising it still pays the copies once.
        """
        count = max(0, min(int(count), len(self.layers)))
        self.offloader.cache_between_steps(count * self.layer_bytes, max_layers=count)
        self.resident = count
        return count

    def end_between(self):
        """After a pass that was ended between two layers (``asked_between``): the next one begins at the first again."""
        if not self.offloader.at_boundary:
            self.offloader.end_pass_early()

    def release_card(self, wanted):
        """Take at least ``wanted`` bytes of blocks off the card, whole layers at a time; the bytes given back. The
        layers with a locked host copy leave first (``cache_between_steps``): they come back without a file read.
        Only at a pass boundary."""
        before = self.offloader.cached_bytes()
        if wanted <= 0 or not before:
            return 0
        self.set_resident(max(0, before - wanted) // self.layer_bytes)
        return before - self.offloader.cached_bytes()

    def release_host(self, wanted):
        """Give at least ``wanted`` bytes of locked host copies back, whole layers at a time, where the layers can be
        read from the checkpoint again; the bytes given back. Layers with a copy on the card go first: they need the
        host's only once they leave the card. Only at a pass boundary."""
        offloader, freed = self.offloader, 0
        locked = [index for index, pinned in enumerate(offloader.pinned_layers) if pinned]
        for index in sorted(locked, key=lambda index: (index not in offloader.cached, -index)):
            if freed >= wanted:
                break
            freed += offloader.release_pinned(index)
        self.pinned_bytes -= freed
        return freed

    def stats(self):
        return dict(name=self.name, layers=len(self.layers), layer_bytes=self.layer_bytes,
                    pinned_layers=self.pinned_layers, pinned_bytes=self.pinned_bytes,
                    resident_layers=self.resident, cached_bytes=self.offloader.cached_bytes(),
                    **self.offloader.stats())

    def close(self):
        self.offloader.close()


class ResidentStack:
    """Every layer lives on the card and nothing is kept on the host.

    Stands in for ``StreamedStack`` while the planned residency is the whole
    stack, so the host holds no second copy of the weights. ``to_streamed``
    brings the layers back for a request whose budget no longer fits them all.
    """

    def __init__(self, layers, *, name, device='cuda'):
        self.name = name
        self.layers = list(layers)
        if not self.layers:
            raise ValueError('ResidentStack needs at least one layer')
        self.device = device
        self.host_bytes = 0
        self.layer_bytes = max(sum(tensor.numel() * tensor.element_size()
                                   for tensor in list(layer.parameters()) + list(layer.buffers()))
                               for layer in self.layers)
        self.resident = len(self.layers)

    at_boundary = True
    cpu = ()   # no host weights

    @property
    def offloader(self):
        return self

    def set_resident(self, count):
        return self.resident

    def end_between(self):
        pass

    def stats(self):
        return dict(name=self.name, layers=len(self.layers), layer_bytes=self.layer_bytes, pinned_layers=0,
                    pinned_bytes=0, resident_layers=self.resident, cached_bytes=0, host_copy=False)

    def to_streamed(self, **options):
        """Copy the layers back to the host and return a ``StreamedStack`` over them."""
        moved = []
        try:
            for layer in self.layers:
                layer.to('cpu')
                moved.append(layer)
        except BaseException:
            for layer in moved:
                layer.to(self.device)
            raise
        try:
            return StreamedStack(self.layers, name=self.name, device=self.device, **options)
        except Exception:
            # Locking pages failed: stream from ordinary memory instead.
            return StreamedStack(self.layers, name=self.name, device=self.device, **{**options, 'pin': False})

    def close(self):
        pass
