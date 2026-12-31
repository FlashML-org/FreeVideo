# SPDX-License-Identifier: Apache-2.0
"""Layer-wise weight streaming for a forward pass.

Weights that ``Encoder.place`` left in host memory are copied to the compute device one placement unit
(decoder layer, vision block) ahead of use, on a side stream, and dropped after the unit ran. Parameters are
swapped by pointing ``Parameter.data`` at the device copy for the duration of the unit, then back at the host
tensor, so the module code is the same whether a weight is placed or streamed and results do not depend on it.
At most two units are staged at once (the running one and the next). A parameter marked ``stay_on_host`` is never
staged: its layer reads it from host memory itself (the Mac encoder decodes packed weights a slice at a time).

A ``source`` (``Encoder.reader``) brings a unit's weights to the device from the drive, read ahead of the pass; for a
unit it does not have, the copy is made from host memory.
"""
from contextlib import contextmanager

import torch


class Streamer:
    def __init__(self, device, source=None):
        self.source = source
        self.device = torch.device(device)
        self.cuda = self.device.type == 'cuda'
        self.stream = torch.cuda.Stream(self.device) if self.cuda else None

    def fetch(self, unit):
        """Start copying the unit's parameters that are not on the device. Returns what ``use`` takes."""
        todo = [p for p in unit.parameters() if p.device != self.device and not getattr(p, 'stay_on_host', False)]
        if not todo:
            return [], None
        if not self.cuda:
            return [(p, p.data.to(self.device)) for p in todo], None
        with torch.cuda.stream(self.stream):
            read = self.source.arrive(unit, todo) if self.source is not None else None
            items = list(zip(todo, read)) if read is not None else [(p, p.data.to(self.device, non_blocking=True)) for p in todo]
            event = torch.cuda.Event()
            event.record(self.stream)
        return items, event

    @contextmanager
    def use(self, fetched):
        items, event = fetched
        if event is not None:
            current = torch.cuda.current_stream(self.device)
            current.wait_event(event)
            for _, tensor in items:
                tensor.record_stream(current)
        previous = [(p, p.data) for p, _ in items]
        for p, tensor in items:
            p.data = tensor
        try:
            yield
        finally:
            for p, data in previous:
                p.data = data


def run_units(units, device, step, source=None):
    """Call ``step(index, unit)`` for each unit with its weights on ``device``, prefetching the next unit."""
    streamer = Streamer(device, source)
    fetched = streamer.fetch(units[0]) if units else None
    for index, unit in enumerate(units):
        following = streamer.fetch(units[index + 1]) if index + 1 < len(units) else None
        with streamer.use(fetched):
            step(index, unit)
        fetched = following
