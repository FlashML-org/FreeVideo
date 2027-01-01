"""Follows a thing that was clicked in a video, with the graphics card where there is one, in a process that ends with it.

    python -m freevideo_engine.plugin_follow_run --call <folder>

A node that borrows the video model sees no graphics card, and what a person chose is made ready in the node's own process: without this the
following would be done on the processor, for minutes. So the queue (plugin_video_desk.do_follow) starts this, FreeVideo's own code and no line
of a plugin's, while it holds the card. `ask.json` in the folder is written by the queue. `masks`, there once every picture was followed: for each,
in the order they were followed, its number (4 bytes) and its mask, a bit for a pixel. `missing`: the file of the model that follows is not here.
"""
import argparse
import json
import os
import struct
import sys
from pathlib import Path

NUMBER = struct.Struct('<I')


def record(height, width):
    """Bytes of one picture's mask, its number before it."""
    return NUMBER.size + (height * width + 7) // 8


def read(path, height, width):
    """(number, mask) of every picture, one in memory at a time."""
    import numpy
    with open(path, 'rb') as file:
        while row := file.read(record(height, width)):
            bits = numpy.unpackbits(numpy.frombuffer(row, numpy.uint8, offset=NUMBER.size), count=height * width)
            yield NUMBER.unpack_from(row)[0], bits.reshape(height, width).astype(bool)


def follow(ask, target, tracker):
    import numpy
    pictures = numpy.memmap(ask['source'], numpy.uint8, 'r', shape=(*ask['shape'], 3))
    prompt = dict(frame=ask['frame'], points=[tuple(point[:2]) for point in ask['points']], labels=[point[2] for point in ask['points']])
    with open(target, 'wb') as file:
        def keep(number, mask):
            file.write(NUMBER.pack(number) + numpy.packbits(numpy.asarray(mask, dtype=bool)).tobytes())
            file.flush()      # the queue tells by its size how far it is
        tracker(pictures, [prompt], keep)


def main(argv=None):
    parser = argparse.ArgumentParser(prog='freevideo_engine.plugin_follow_run')
    parser.add_argument('--call', required=True)
    folder = Path(parser.parse_args(argv).call)
    from .image_gen.segment import point_tracker
    from .plugin_environment import ends_first
    from .plugin_node_run import memory_short
    ends_first()
    ask, part = json.loads((folder / 'ask.json').read_text(encoding='utf-8')), folder / 'masks.part'
    try:
        try:
            follow(ask, part, point_tracker())
        except Exception as error:   # noqa: BLE001
            if memory_short(error) != 'out_of_memory':
                raise
            print('The graphics card has no room to follow what was chosen: done on the processor', file=sys.stderr)
            follow(ask, part, point_tracker(device='cpu'))
    except FileNotFoundError as error:
        print(error, file=sys.stderr)
        (folder / 'missing').touch()
        return 0
    os.replace(part, folder / 'masks')
    return 0


if __name__ == '__main__':
    sys.exit(main())
