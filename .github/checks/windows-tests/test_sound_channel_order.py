"""Sound whose file names its channels one by one (a MOV can: right before left, three in an order of their own).

The page service reads such a file when it is added. That one file is read or refused; the service itself goes on, and
what is added next works. The service runs in a process of its own here, so its end is seen as what it is.
"""
from fractions import Fraction
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

import numpy as np

from freevideo_engine import original_audio

ROOT = Path(__file__).resolve().parents[1]
RATE = 32000
LEFT, RIGHT, CENTER = 1, 2, 3   # a MOV's channel labels
PARENTS = (b'moov', b'trak', b'mdia', b'minf', b'stbl', b'stsd', b'sowt')

SERVICE = '''
import asyncio, ctypes, json, sys
from pathlib import Path
from urllib.parse import quote
from aiohttp import FormData
from aiohttp.test_utils import TestClient, TestServer
from freevideo_engine import page_service

if sys.platform == 'linux':
    ctypes.CDLL(None).prctl(4, 0)   # no core file: an end is seen at once

async def main(folder, files):
    said = {}
    async with TestClient(TestServer(page_service.build(Path(folder, 'data')).app, host='127.0.0.1')) as client:
        for name in files:
            data, row = Path(folder, name).read_bytes(), {}
            answer = await client.post('/freevideo/editor/import', data=data, headers={'X-FreeVideo-Filename': quote(name)})
            made = (await answer.json())['import']['id']
            for _ in range(400):
                items = (await (await client.get('/freevideo/editor/imports')).json())['items']
                row['edit'] = next(item['state'] for item in items if item['id'] == made)
                if row['edit'] != 'preparing':
                    break
                await asyncio.sleep(.05)
            if row['edit'] == 'ready':
                row['waveform'] = (await client.get('/freevideo/editor/waveform', params=dict(key='import:' + made))).status
            form = FormData()
            form.add_field('file', data, filename=name)
            answer = await client.post('/freevideo/media/upload', data=form)
            row['upload'] = answer.status
            sent = dict(file=(await answer.json()).get('file'), use='original')
            row['as_is'] = (await client.post('/freevideo/media/audio-use', json=sent)).status
            said[name] = row
    print('SAID ' + json.dumps(said))

asyncio.run(main(sys.argv[1], sys.argv[2:]))
'''


def recording(path, labels=None, seconds=2):
    """A MOV with one tone per channel (each half as loud as the one before); `labels` names its channels one by one."""
    import av
    count = len(labels or (LEFT, RIGHT))
    layout = {2: 'stereo', 3: '3.0'}[count]
    clock = np.arange(RATE * seconds) / RATE
    data = np.stack([12000 / 2 ** n * np.sin(2 * np.pi * 220 * (n + 1) * clock) for n in range(count)]).astype(np.int16)
    with av.open(str(path), 'w', format='mov') as output:
        stream = output.add_stream('pcm_s16le', rate=RATE, layout=layout)
        frame = av.AudioFrame.from_ndarray(np.ascontiguousarray(data.T.reshape(1, -1)), format='s16', layout=layout)
        frame.sample_rate, frame.pts, frame.time_base = RATE, 0, Fraction(1, RATE)
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            output.mux(packet)
    if labels:
        path.write_bytes(named(path.read_bytes(), labels))
    return data


def named(data, labels):
    """The file with its channel layout written as a list of channels instead of the number of a usual one."""
    place = data.index(b'chan') - 4
    size, = struct.unpack('>I', data[place:place + 4])
    atom = b'chan' + struct.pack('>IIII', 0, 0, 0, len(labels)) + b''.join(
        struct.pack('>IIfff', label, 0, 0, 0, 0) for label in labels)
    assert data.index(b'moov') > data.index(b'mdat')   # the samples lie before: their places stay right
    data = bytearray(data[:place] + struct.pack('>I', len(atom) + 4) + atom + data[place + size:])
    for name in PARENTS:
        at = data.rindex(name, 0, place) - 4
        data[at:at + 4] = struct.pack('>I', struct.unpack('>I', data[at:at + 4])[0] + len(atom) + 4 - size)
    return bytes(data)


class ChannelOrderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)

    def test_the_page_service_reads_or_refuses_each_file_and_goes_on(self):
        recording(self.folder / 'swapped.mov', (RIGHT, LEFT))
        recording(self.folder / 'three.mov', (CENTER, LEFT, RIGHT))
        recording(self.folder / 'usual.mov')
        whole = (self.folder / 'swapped.mov').read_bytes()
        (self.folder / 'broken.mov').write_bytes(whole[:len(whole) // 2])   # its index is gone
        names = ['swapped.mov', 'three.mov', 'broken.mov', 'usual.mov']
        run = subprocess.run([sys.executable, '-B', '-c', SERVICE, str(self.folder), *names], cwd=ROOT, capture_output=True, text=True, timeout=110,
                             env=dict(os.environ, FREEVIDEO_HOME=str(self.folder / 'home'), PYTHONPATH=str(ROOT)))
        self.assertEqual(run.returncode, 0, 'the service ended: ' + run.stderr[-2000:])
        said = json.loads(next(line for line in run.stdout.splitlines() if line.startswith('SAID '))[5:])
        read = dict(edit='ready', waveform=200, upload=200, as_is=200)
        self.assertEqual(said['swapped.mov'], read)
        self.assertEqual(said['three.mov'], dict(read, as_is=400))   # only mono and stereo are used as they are
        self.assertEqual(said['broken.mov'], dict(edit='failed', upload=200, as_is=400))
        self.assertEqual(said['usual.mov'], read)

    def test_right_before_left_is_used_as_left_and_right(self):
        wrote = recording(self.folder / 'swapped.mov', (RIGHT, LEFT))
        info = original_audio.inspect(dict(kind='audio', use='original', path=str(self.folder / 'swapped.mov')))
        np.testing.assert_array_equal(original_audio.selected_samples(info), wrote[::-1])
        wrote = recording(self.folder / 'usual.mov')
        info = original_audio.inspect(dict(kind='audio', use='original', path=str(self.folder / 'usual.mov')))
        np.testing.assert_array_equal(original_audio.selected_samples(info), wrote)


if __name__ == '__main__':
    unittest.main()
