"""Release check: videos of other shapes join into one, as the canvas and the library join them.

    python video_join.py <FreeVideo source> <work folder>

A clip of another shape stands whole in the middle, unchanged; the room beside it is filled by the same picture, enlarged, blurred and
darkened. The second clip has four colours, one in each quarter, so that all of this can be seen in the frame that was made. At the end
fills that must not pass are painted into a good frame: black bars, noise, a fill as bright as the picture, one that is not blurred, one
turned round. Each has to be refused."""
import struct, sys, traceback
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import av
import numpy as np
from freevideo_engine import video_concat

root = Path(sys.argv[2]).resolve() / 'Free Video \u4e2d\u6587 (1)'
failed = []
ORANGE, GREEN, BLUE, PINK = (200, 90, 40), (60, 170, 80), (50, 80, 200), (190, 70, 170)
QUARTERS = ((ORANGE, GREEN), (BLUE, PINK))      # above, below


def check(name, good, *facts):
    print('PASS' if good else 'FAIL', name, *([] if good else [str(fact)[-1500:] for fact in facts]), flush=True)
    if not good:
        failed.append(name)


def quarters(width, height, colours):
    picture = np.empty((height, width, 3), np.uint8)
    for down, row in enumerate(colours):
        for across, colour in enumerate(row):
            picture[(height // 2 if down else 0):(None if down else height // 2), (width // 2 if across else 0):(None if across else width // 2)] = colour
    return picture


def clip(number, picture):
    path = root / 'input' / 'freevideo' / ('%032x' % number) / 'media.mp4'
    path.parent.mkdir(parents=True)
    with av.open(str(path), 'w', format='mp4') as output:
        video = output.add_stream('libx264', rate=24)
        video.height, video.width, video.pix_fmt = *picture.shape[:2], 'yuv420p'
        for _ in range(4):
            output.mux(video.encode(av.VideoFrame.from_ndarray(picture, format='rgb24')))
        output.mux(video.encode(None))
    return dict(upload=path.relative_to(root / 'input').as_posix())


def wrong_with(frame, size, colours=QUARTERS):
    """What is wrong with a frame that should show a picture of `size` (width, height) with these four colours; empty when nothing is."""
    height, width = frame.shape[:2]
    scale = min(width / size[0], height / size[1])
    w, h = size[0] * scale, size[1] * scale
    x, y = (width - w) / 2, (height - h) / 2
    rows, columns = np.arange(height) + .5, np.arange(width) + .5
    out = []

    def near(colour, line):
        return np.abs(line - colour).max(axis=1) <= 16

    # The picture: each of its quarters has its own colour, up to 6 pixels from an edge, and it ends where it should, on both sides alike.
    for down in (0, 1):
        for across in (0, 1):
            a, b = (y + h / 2 + 6, y + h - 6) if down else (y + 6, y + h / 2 - 6)
            c, d = (x + w / 2 + 6, x + w - 6) if across else (x + 6, x + w / 2 - 6)
            part = frame[(rows > a) & (rows < b)][:, (columns > c) & (columns < d)].reshape(-1, 3)
            share = near(colours[down][across], part).mean() if len(part) else 0
            if share < .995:
                out.append('the picture is changed: quarter %d%d, %.3f of it as it was' % (down, across, share))
    for name, line, pair, side in (('across', frame[int(y + h / 4)], colours[0], w), ('down', frame[:, int(x + w / 4)], (colours[0][0], colours[1][0]), h)):
        inside = np.flatnonzero(near(pair[0], line) | near(pair[1], line))
        if not len(inside) or abs(inside[-1] - inside[0] + 1 - side) > 6 or abs(inside[0] - (len(line) - 1 - inside[-1])) > 4:
            out.append('the picture is not in the middle at its size, %s: %s of %d, meant %.1f' % (name, (inside[0], inside[-1]) if len(inside) else None, len(line), side))

    # The room beside it, on each side that has any: the picture's own colours, darker; never black; no edge as sharp as the picture's.
    sigma = min(width, height) / 20
    for name, room, flip in (('above', frame[:max(0, int(y - 4))], False), ('below', frame[int(y + h + 4):], False),
                             ('left', frame[:, :max(0, int(x - 4))], True), ('right', frame[:, int(x + w + 4):], True)):
        room = room.transpose(1, 0, 2) if flip else room        # the long way is the second one now
        if room.shape[0] < 4:
            continue
        first, second = {'above': colours[0], 'below': colours[1], 'left': (colours[0][0], colours[1][0]), 'right': (colours[0][1], colours[1][1])}[name]
        long = room.shape[1]
        if room.max(axis=2).min() < 45:
            out.append('%s: black, %.2f of it' % (name, (room.max(axis=2) < 45).mean()))
        middle = np.abs(np.arange(long) + .5 - long / 2)
        for half, colour in ((0, first), (1, second)):
            here = room[:, (middle > 3 * sigma) & ((np.arange(long) >= long / 2) == bool(half))].reshape(-1, 3)
            light = here.mean(axis=0) / colour
            if not ((light > .5) & (light < .88)).all() or light.max() - light.min() > .2:
                out.append('%s: not the same colour, darker: %s for %s' % (name, here.mean(axis=0).round(), colour))
            if here.std(axis=0).max() > 7:
                out.append('%s: not even: %s' % (name, here.std(axis=0).round(1)))
        if first != second:
            line = room.mean(axis=0)
            channel = int(np.abs(np.subtract(first, second)).argmax())
            a, b = line[int(long / 2 - 3 * sigma) - 1, channel], line[min(long - 1, int(long / 2 + 3 * sigma) + 1), channel]
            way = (line[:, channel] - a) / (b - a if abs(b - a) > 1 else 1)
            wide = int(((way > .1) & (way < .9)).sum())
            if wide < 1.7 * sigma:
                out.append('%s: not blurred: the colours change over %d pixels, meant about %.0f' % (name, wide, 2.6 * sigma))
    return out


def joined(sources):
    made = video_concat.concat_videos(sources, output_root=root / 'output', input_root=root / 'input')
    with av.open(str(root / 'output' / made['output'])) as saved:
        return [(frame.to_ndarray(format='rgb24').astype(int), frame.rotation) for frame in saved.decode(video=0)]


PAIRS = [((768, 1344), (1344, 768)), ((1344, 768), (768, 1344)), ((544, 960), (960, 544)), ((960, 544), (544, 960)),
         ((352, 640), (640, 352)), ((720, 1280), (1280, 720)), ((1920, 1080), (1080, 1920)), ((480, 832), (854, 480)),
         ((1024, 576), (406, 720)), ((538, 960), (1024, 1024)), ((90, 160), (160, 90)), ((102, 180), (180, 102)), ((640, 352), (640, 352))]
good_frames = {}
for number, (first, second) in enumerate(PAIRS):
    name = '%dx%d, then %dx%d' % (*first, *second)
    try:
        frames = [frame for frame, _ in joined([clip(2 * number, np.full((first[1], first[0], 3), 60, np.uint8)), clip(2 * number + 1, quarters(*second, QUARTERS))])]
        width, height = first
        wrong = [] if len(frames) == 8 and all(frame.shape == (height, width, 3) for frame in frames) else ['%d frames, %s' % (len(frames), frames[0].shape)]
        wrong += ['the first clip is changed'] if not wrong and any(np.abs(frame - 60).max() > 14 for frame in frames[:4]) else []
        wrong += sum((wrong_with(frame, second) for frame in frames[4:]), []) if not wrong else []
        check(name, not wrong, wrong[:6])
        if not wrong:
            good_frames[first, second] = frames[-1]
    except Exception:
        check(name, False, traceback.format_exc())


def phone(number, size, degrees):
    """A clip as a phone held upright saves it: the picture lies on its side in the file (its left half is the top one,
    orange above blue), and the track's matrix says by how much a player turns it."""
    picture = np.full((size[1], size[0], 3), ORANGE, np.uint8)
    picture[:, size[0] // 2:] = BLUE
    if degrees == 270:
        picture = np.ascontiguousarray(picture[::-1, ::-1])
    source = clip(number, picture)
    path = root / 'input' / source['upload']
    data = bytearray(path.read_bytes())
    at = data.index(b'tkhd') + 4
    at += 52 if data[at] else 40
    one, turn = 1 << 16, 1 if degrees == 90 else -1
    matrix = (0, turn * one, 0, -turn * one, 0, 0, size[1] * one if turn == 1 else 0, 0 if turn == 1 else size[0] * one, 1 << 30)
    assert data[at:at + 36] == struct.pack('>9i', one, 0, 0, 0, one, 0, 0, 0, 1 << 30), 'the matrix is not where it was looked for'
    data[at:at + 36] = struct.pack('>9i', *matrix)
    path.write_bytes(data)
    return source


UPRIGHT = ((ORANGE, ORANGE), (BLUE, BLUE))
for number, (name, size, degrees, first) in enumerate((('a phone clip held upright, then a wide one', (640, 352), 90, True),
        ('a phone clip held upright the other way round, then a wide one', (640, 352), 270, True),
        ('a wide clip, then a phone clip held upright', (640, 352), 90, False),
        ('two phone clips held upright', (640, 352), 90, None))):
    try:
        turned = phone(100 + 2 * number, size, degrees)
        other = phone(101 + 2 * number, size, degrees) if first is None else clip(101 + 2 * number, quarters(*size, QUARTERS))
        frames = [np.rot90(frame, round(turn / 90)) for frame, turn in joined([other, turned] if first is False else [turned, other])]      # as a player shows them
        shape = (352, 640, 3) if first is False else (640, 352, 3)
        wrong = [] if len(frames) == 8 and all(frame.shape == shape for frame in frames) else ['%d frames, %s' % (len(frames), frames[0].shape)]
        for at, frame in enumerate(frames if not wrong else ()):
            is_phone = first is None or (at < 4) == bool(first)
            wrong += wrong_with(frame, (352, 640) if is_phone else size, UPRIGHT if is_phone else QUARTERS)
        check(name, not wrong, wrong[:6])
    except Exception:
        check(name, False, traceback.format_exc())

# What must be refused, painted into the room of a frame that was good; the picture itself stays.
for pair in (((768, 1344), (1344, 768)), ((1344, 768), (768, 1344))):
    frame = good_frames.get(pair)
    if frame is None:
        check('fills that must be refused, %dx%d' % pair[0], False, 'there is no good frame of this size to paint them into')
        continue
    (width, height), (own_w, own_h) = pair
    scale = min(width / own_w, height / own_h)
    w, h = round(own_w * scale), round(own_h * scale)
    beside = np.ones((height, width), bool)
    beside[(height - h) // 2:(height + h) // 2, (width - w) // 2:(width + w) // 2] = False
    sharp = quarters(width, height, QUARTERS).astype(int)
    for name, fill in (('black bars', np.zeros_like(sharp)), ('noise', np.random.default_rng(1).integers(0, 256, sharp.shape)),
                       ('a fill as bright as the picture', (frame / .7).clip(0, 255).astype(int)), ('a fill that is not blurred', (sharp * .7).astype(int)),
                       ('a fill turned round', frame[::-1, ::-1])):
        painted = np.where(beside[..., None], fill, frame)
        found = wrong_with(painted, pair[1])
        check('%s would be seen, %dx%d' % (name, width, height), found, 'nothing was found wrong with it')
print('%d failed' % len(failed), flush=True)
sys.exit(1 if failed else 0)
