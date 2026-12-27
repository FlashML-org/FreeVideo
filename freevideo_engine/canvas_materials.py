"""The pictures the person keeps among the canvas's materials (canvas_bridge.materials_page), and those they took out.

A picture dropped into the materials stays there when its card goes; one only put on a canvas is listed for as long as a
canvas has it, unless it was taken out of the list. The record is <output>/FreeVideo/.materials/pictures.json. The cleanup
of uploads (private_refs.scan) reads every record under that folder, so a picture named as kept keeps its file; one taken out is
named by the folder of its content alone, which no pattern of the cleanup finds, so it keeps nothing."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import time

from . import canvas_origin, private_store, shared_file
from .monitoring import save

NAME_MOST = 200


def record_path(output):
    return Path(output) / 'FreeVideo' / '.materials' / 'pictures.json'


def content(relative):
    """What stands for a picture taken out: the name of an upload's folder, made from its content; else its path."""
    kind, key = private_store.classify(relative) or (None, None)
    return key if kind == 'upload' else relative


def _read(output):
    """{kept: {path: {name, at}}, out: {content: at}}. Raises when the record is there and cannot be read: what is written
    back must not leave out what it held."""
    try:
        value = json.loads(shared_file.read_text(record_path(output)))
    except FileNotFoundError:
        value = {}
    kept, out = (value.get('kept', {}), value.get('out', {})) if isinstance(value, dict) else (None, None)
    if not isinstance(kept, dict) or not isinstance(out, dict):
        raise ValueError('The record of kept pictures is not valid.')
    return kept, out


def read(output):
    """(kept, out) for a list, which goes on without them when the record cannot be read."""
    try:
        return _read(output)
    except (OSError, ValueError):
        logging.getLogger(__name__).warning('[FreeVideo] The kept pictures could not be read', exc_info=True)
        return {}, {}


def keep(output, input_root, relative, name='', *, clock=time.time):
    """Keep a picture; FileNotFoundError when its file is gone. One kept already stays where it is in the list, with its
    name unless a new one is given."""
    name = ' '.join(name.split())[:NAME_MOST].strip()
    canvas_origin.named(name)       # as it is kept, so that a card made with it still says who wrote it
    # One step for a cleanup of uploads: it finds the picture in the record, or claimed after it began to read.
    with private_store.LOCK:
        if not (Path(input_root) / relative).is_file():
            raise FileNotFoundError(relative)
        kept, out = _read(output)
        former = kept.get(relative) or {}
        kept[relative] = dict(name=name or former.get('name') or '', at=former.get('at') or clock())
        out.pop(content(relative), None)
        save(record_path(output), dict(kept=kept, out=out), plain_paths=False, durable=True)
        private_store.claim([private_store.classify(relative)])


def take_out(output, relative, *, clock=time.time):
    """Out of the list until it is kept again, or the same picture is brought in again. Its cards and its file stay."""
    with private_store.LOCK:
        kept, out = _read(output)
        kept.pop(relative, None)
        out[content(relative)] = clock()
        save(record_path(output), dict(kept=kept, out=out), plain_paths=False, durable=True)
