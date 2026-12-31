"""The installation's own whole weights made from those a model beside it brought (freevideo_engine/whole_from_base.py)."""
import contextlib
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

import torch
from safetensors.torch import load, save

from freevideo_engine import processes, provision, whole_from_base as made
from freevideo_engine.local_models import key
from freevideo_engine.weight_delta import encode
from freevideo_engine.weight_upgrade import Damaged

FILES = 'root.safetensors', 'blocks/00.safetensors'
PARTS = dict(code='U8', at='I32', by='I8')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def small_of(whole, base):
    """The small file as it is published: whole tensors the base lacks, changes of INT8 ones, and the whole file's header."""
    length = struct.unpack('<Q', whole[:8])[0]
    mine, there, found = load(whole), load(base), [('head/x', 'U8', [length], whole[8:8 + length])]
    for name, value in mine.items():
        other = there.get(name.replace('.attn.orig.', '.attn.'))
        if other is None or other.dtype != value.dtype:
            found.append((name, 'F32', list(value.shape), value.numpy().tobytes()))
        elif not torch.equal(value, other):
            parts = encode((value - other).view(-1))
            found += [('change/%s.%s' % (name, part), PARTS[part], list(parts[part].shape), parts[part].numpy().tobytes()) for part in PARTS if part in parts]
    head, at = {'__metadata__': dict(format=made.FORMAT)}, 0
    for name, kind, shape, data in sorted(found, key=lambda row: (row[1] not in ('F32', 'I32'), row[0])):
        head[name] = dict(dtype=kind, shape=shape, data_offsets=[at, at + len(data)])
        at += len(data)
    text = json.dumps(head).encode()
    text += b' ' * (-len(text) % 8)
    return struct.pack('<Q', len(text)) + text + b''.join(data for *_, data in sorted(found, key=lambda row: (row[1] not in ('F32', 'I32'), row[0])))


class WholeFromBase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='FreeVideo made 中文 ')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        torch.manual_seed(1)
        self.whole, self.base, self.small = {}, {}, {}
        for file in FILES:
            weight, near = torch.randint(-100, 100, (64, 32), dtype=torch.int8), torch.zeros(64, 32, dtype=torch.int8)
            near.view(-1)[::7] = 1
            near[3, 4] = 90
            scale = torch.rand(8)
            self.base[file] = save({'a.attn.weight': weight, 'a.scale': scale})
            self.whole[file] = save({'a.attn.orig.weight': weight + near, 'a.scale': scale, 'a.attn.gate': torch.rand(4)})
            self.small[file] = small_of(self.whole[file], self.base[file])
        self.cache = self.root / 'beside/base/cache'
        for file, data in self.base.items():
            (self.cache / file).parent.mkdir(parents=True, exist_ok=True)
            (self.cache / file).write_bytes(data)
        row = lambda file, data, **more: dict(file=file, bytes=len(data), sha256=sha(data), **more)
        self.spec = dict(repo='FreeVideoAI/h3', revision='b' * 40, modelscope=None, models=dict(h3=dict(cache='cache', packages={
            'base': dict(folder='', files=[row('cache/' + file, data) for file, data in self.base.items()]),
            'upgrade': dict(folder='upgrade', files=[], upgrade={'change': 'x', 'from': {file: sha(data) for file, data in self.whole.items()}})})))
        self.catalog = dict(model='h3', folder='vdn', files=[row(file, data) for file, data in self.small.items()])
        own = self.root / 'own'
        self.prepared = dict(directory=str(own), cache=str(own / 'int8'), variant='int8')
        self.rows = [row('int8/' + file, data, repo='FreeVideoAI/own', revision='a' * 40, prepared=True) for file, data in self.whole.items()]
        self.python = sys.executable
        from freevideo_engine import beside_install, disk_space
        for target, name, value in ((beside_install, 'catalog', lambda: self.spec), (beside_install, 'away', lambda *a: False),
                                    (beside_install, 'place', lambda root, spec, name, package: self.root / 'beside' / package),
                                    (made, 'catalog', lambda: self.catalog), (disk_space, 'free_bytes', lambda path: 1 << 50)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch('freevideo_engine.engine_helper.engine_python', lambda *a: self.python)
        patcher.start()
        self.addCleanup(patcher.stop)

    def instead(self, **more):
        return made.instead(self.root, self.prepared, self.rows, **more)

    def test_the_small_files_are_fetched_where_the_base_is_here(self):
        found = self.instead()
        self.assertEqual([(row['file'], small['file'], base) for row, small, base in found],
                         [('int8/' + file, 'vdn/' + file, str(self.cache / file)) for file in FILES])
        self.assertEqual(found[0][1]['at'], str(self.root / 'own' / made.FOLDER / FILES[0]))
        self.assertEqual([row['bytes'] for row in made.fetched(self.root, self.prepared, self.rows)], [len(data) for data in self.small.values()])

    def test_going_on_after_a_stop_does_not_ask_for_the_same_room_again(self):
        whole, small = sum(row['bytes'] for row in self.rows), sum(len(data) for data in self.small.values())
        free = [whole + small + made.ROOM]
        with mock.patch('freevideo_engine.disk_space.free_bytes', lambda path: free[0]):
            for name, bytes_here in (('', len(self.small[FILES[0]])), ('.partial', 5)):         # one is here, the other one begun
                piece = Path(self.instead()[bool(name)][1]['at'] + name)
                piece.parent.mkdir(parents=True, exist_ok=True)
                piece.write_bytes(b'x' * bytes_here)
                free[0] -= bytes_here
                self.assertEqual(len(self.instead()), 2)
            free[0] -= 1
            self.assertEqual(self.instead(), [])
            self.assertEqual(len(self.instead(only=[row['file'] for row in self.rows])), 2)     # setup has begun: it stays with what was told

    def test_what_is_no_reason_to_make_one(self):
        self.assertEqual(len(self.instead(but={key(self.rows[0]): {}})), 1)                 # it lies in another folder of this computer
        self.assertEqual(len(self.instead(only=[self.rows[1]['file']])), 1)
        self.assertEqual(self.instead(only=[]), [])
        (self.cache / FILES[0]).write_bytes(b'cut')
        self.assertEqual(len(self.instead()), 1)
        target = self.root / 'own/int8' / FILES[1]
        target.parent.mkdir(parents=True)
        target.write_bytes(b'something')                                                    # setup checks and repairs it as ever
        self.assertEqual(self.instead(), [])
        target.unlink()
        self.assertEqual(len(self.instead()), 1)
        with mock.patch('freevideo_engine.disk_space.free_bytes', lambda path: made.ROOM):
            self.assertEqual(self.instead(), [])
        self.rows[1]['sha256'] = '0' * 64                                                   # weights of another version
        self.assertEqual(self.instead(), [])
        self.rows[1]['sha256'], self.python = sha(self.whole[FILES[1]]), None
        self.assertEqual(self.instead(), [])

    def put(self):
        asked = []
        for row, small, base in self.instead():
            Path(small['at']).parent.mkdir(parents=True, exist_ok=True)
            Path(small['at']).write_bytes(self.small[small['file'][4:]])
            asked.append((row, self.root / 'own' / row['file'], Path(small['at']), base))
        return asked

    def test_the_published_bytes_come_out_and_the_small_file_goes(self):
        seen, asked = [], self.put()
        self.assertEqual(made.make(asked, made=lambda row, index: seen.append((row['file'], index))), [])
        self.assertEqual(seen, [('int8/' + file, index) for index, file in enumerate(FILES, 1)])
        for (row, path, small, _), file in zip(asked, FILES):
            self.assertEqual(path.read_bytes(), self.whole[file])
            self.assertFalse(small.exists())
        self.assertEqual([(self.cache / file).read_bytes() for file in FILES], list(self.base.values()))

    def test_one_that_cannot_be_made_is_named_and_leaves_nothing(self):
        asked = self.put()
        data = bytearray(self.base[FILES[0]])
        data[-1] ^= 1
        (self.cache / FILES[0]).write_bytes(data)
        self.assertEqual([row['file'] for row in made.make(asked)], ['int8/' + FILES[0]])
        self.assertEqual([path.name for path in (self.root / 'own/int8').rglob('*') if path.is_file()], ['00.safetensors'])
        for small in (b'', b'\x08' + b'\0' * 7 + b'{}      ', self.small[FILES[1]]):
            asked[0][2].parent.mkdir(parents=True, exist_ok=True)
            asked[0][2].write_bytes(small)
            with self.assertRaises((Damaged, ValueError)):
                made.whole(self.cache / FILES[0], asked[0][2], asked[0][0], asked[0][1])
        self.assertEqual([path.name for path in (self.root / 'own/int8').rglob('*') if path.is_file()], ['00.safetensors'])

    def run_held(self, refused, wait=30.):
        """main() on Windows, where another program lets nobody rename the first file for so many tries: ([what it said], tries)."""
        from freevideo_engine import shared_file
        from freevideo_engine.long_paths import plain
        asked, tries, real, now = self.put(), [], shared_file.os.replace, [0.]
        first = asked[0][1]

        def replace(source, target):
            if Path(plain(target)) == first:         # on Windows it is given with the long-path prefix
                tries.append(now[0])
                if len(tries) <= refused:
                    raise PermissionError(13, 'in use')
            real(source, target)
        rows = [dict(row, path=str(path), small=str(small), base=str(base)) for row, path, small, base in asked]
        said = io.StringIO()

        def sleep(seconds):
            now[0] += seconds
        with mock.patch.object(shared_file.os, 'replace', replace), mock.patch.object(shared_file, 'windows', lambda: True), \
                mock.patch.object(made, 'windows', lambda: True), mock.patch.object(made, 'time', types.SimpleNamespace(sleep=sleep, monotonic=lambda: now[0])), \
                mock.patch.object(shared_file, 'WAIT_SECONDS', 0.), mock.patch.object(sys, 'stdin', io.StringIO(json.dumps(rows))), contextlib.redirect_stdout(said):
            self.assertEqual(made.main(), 0)
        return [json.loads(line) for line in said.getvalue().splitlines()], tries

    def test_a_finished_file_another_program_holds_is_waited_for_after_the_others(self):
        said, tries = self.run_held(12)
        self.assertEqual(said, [dict(made='int8/' + FILES[1]), dict(made='int8/' + FILES[0])])
        self.assertEqual([(self.root / 'own/int8' / file).read_bytes() for file in FILES], [self.whole[file] for file in FILES])
        self.assertEqual([path.name for path in (self.root / 'own/int8').rglob('*.part')], [])

    def test_one_that_is_never_let_go_is_downloaded_and_what_was_made_of_it_goes(self):
        said, tries = self.run_held(10 ** 6)
        self.assertEqual(said, [dict(made='int8/' + FILES[1]), dict(file='int8/' + FILES[0], reason='PermissionError')])
        self.assertEqual((tries[-1], [path.name for path in (self.root / 'own/int8').rglob('*') if path.is_file()]), (made.HELD_SECONDS, ['00.safetensors']))
        left = self.root / 'own/int8' / (FILES[0] + '.part')            # as where Windows did not let it be removed either
        left.write_bytes(b'x')
        made.tidy(self.prepared, self.rows[:1])
        self.assertTrue(left.exists())
        made.tidy(self.prepared, self.rows)
        self.assertFalse(left.exists())

    def test_a_stop_ends_it_and_keeps_what_is_made(self):
        asked, seen, real = self.put(), [], processes.popen
        slow = lambda **more: real([sys.executable, '-c', 'import time; time.sleep(60)'], **more)
        def check():
            raise InterruptedError
        with self.assertRaises(InterruptedError):
            with mock.patch('freevideo_engine.processes.popen', side_effect=lambda command, **more: slow(**more)):
                made.make(asked, check=check, made=lambda *a: seen.append(a))
        self.assertEqual((seen, [small.exists() for *_, small, _ in asked]), ([], [True, True]))

    def test_it_leaves_the_disk_to_a_video_and_goes_on_after_it(self):
        """A video begins while the first file is made: the program ends at once, the file is begun again, and none is lost or told twice."""
        asked, seen, waited, real, runs, slept = self.put(), [], [], processes.popen, [], []
        making = [False]

        def popen(command, **more):
            runs.append(real([sys.executable, '-c', 'import time; time.sleep(60)'] if not runs else command, **more))
            making[0] = len(runs) == 1
            return runs[-1]

        def sleep(seconds):
            slept.append(runs[0].poll() is not None)        # nothing runs while the video is made
            making[0] = len(slept) < 3
        with mock.patch('freevideo_engine.processes.popen', side_effect=popen):
            self.assertEqual(made.make(asked, made=lambda row, index: seen.append((row['file'], index)), way=lambda: making[0], waits=lambda *said: waited.append(said), sleep=sleep), [])
        self.assertEqual((len(runs), slept, waited), (2, [True] * 3, [(0, True), (0, False)]))
        self.assertEqual(seen, [('int8/' + file, index) for index, file in enumerate(FILES, 1)])
        self.assertEqual([path.read_bytes() for _, path, _, _ in asked], [self.whole[file] for file in FILES])

    def test_what_was_made_before_the_video_is_not_made_again(self):
        asked, seen, waited, making = self.put(), [], [], [False]

        def told(row, index):
            seen.append((row['file'], index))
            making[0] = index == 1
            if making[0]:
                time.sleep(.5)                              # until it was seen that it has to give way
        self.assertEqual(made.make(asked, made=told, way=lambda: making[0], waits=lambda *said: waited.append(said), sleep=lambda seconds: making.__setitem__(0, False)), [])
        self.assertEqual(seen, [('int8/' + file, index) for index, file in enumerate(FILES, 1)])
        self.assertIn(waited, ([], [(1, True), (1, False)]))

    def test_a_stop_counts_while_it_waits_for_a_video(self):
        def check():
            raise InterruptedError
        with self.assertRaises(InterruptedError):
            made.make(self.put(), check=check, way=lambda: True, sleep=lambda seconds: self.fail('it went on waiting'))

    def test_only_the_step_beside_the_installation_in_use_gives_way(self):
        """A setup proper changes the installation: a video that begins then waits for it, and must not be waited for."""
        from freevideo_engine import setup_under_way
        ways = []
        with mock.patch.object(setup_under_way, 'video_made', return_value=True), \
                mock.patch.object(made, 'make', side_effect=lambda asked, *, way, waits, **more: ways.append(way()) or waits(1, True) or [row for row, *_ in asked]):
            for beside in (False, True):
                _, events = self.setup_run(beside=beside)
                self.assertIn(dict(event='model_making', index=1, total=2, file='', waits=True), [{k: v for k, v in event.items() if k in ('event', 'index', 'total', 'file', 'waits')} for event in events])
                for row in self.rows:
                    (self.root / 'own' / row['file']).unlink()
        self.assertEqual(ways, [False, True])

    def setup_run(self, fail=(), beside=False, **plan):
        """The model step of setup, with a download that hands out these files."""
        (self.root / 'models').mkdir(exist_ok=True)
        plan = dict(root=str(self.root), model_dir=str(self.root / 'models'), encoder_dir=str(self.root / 'encoder'), verification='auto',
                    prepared_model=self.prepared, from_base=[row['file'] for row in self.rows], **plan)
        data = {'vdn/' + file: value for file, value in self.small.items()} | {'int8/' + file: value for file, value in self.whole.items()}
        fetched = []
        def download(row, path, plan, progress, headers, **more):
            fetched.append(row['file'])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data[row['file']])
        with mock.patch('freevideo_engine.bootstrap.required_models', return_value=[]), mock.patch('freevideo_engine.prepared_model.files', return_value=list(self.rows)), \
                mock.patch.object(provision.model_transfer, 'download', side_effect=download), contextlib.redirect_stdout(io.StringIO()) as output:
            provision.models(plan, beside=beside)
        return fetched, [json.loads(line) for line in output.getvalue().splitlines() if line.startswith('{')]

    def test_what_the_person_is_told_is_what_is_fetched(self):
        from freevideo_engine import bootstrap, model_upgrade
        small = sum(len(data) for data in self.small.values())
        with mock.patch('freevideo_engine.install_tuning.required_models', side_effect=lambda *a: []), mock.patch('freevideo_engine.prepared_model.files', return_value=list(self.rows)), \
                mock.patch('freevideo_engine.sampling_assets.install_files', return_value=[]), mock.patch('freevideo_engine.vae_files.select', side_effect=lambda rows, at: (rows, [])):
            self.assertEqual(model_upgrade.setup_download(self.root, {}, self.prepared), small)
            self.python = None                                  # no engine to make them with: the whole ones
            self.assertEqual(model_upgrade.setup_download(self.root, {}, self.prepared), sum(row['bytes'] for row in self.rows))
        self.python = sys.executable
        with mock.patch.object(bootstrap, 'installation_model_files', return_value=list(self.rows)), \
                mock.patch('freevideo_engine.prepared_model.select', return_value=self.prepared):
            self.assertEqual(bootstrap.first_download_bytes(self.root), small)

    def test_setup_fetches_the_small_ones_and_has_the_whole_ones(self):
        fetched, events = self.setup_run()
        self.assertEqual(sorted(fetched), sorted('vdn/' + file for file in FILES))
        self.assertEqual([(self.root / 'own/int8' / file).read_bytes() for file in FILES], [self.whole[file] for file in FILES])
        self.assertFalse((self.root / 'own' / made.FOLDER).exists())
        self.assertEqual([event['index'] for event in events if event['event'] == 'model_making'], [0, 1, 2])
        self.assertEqual([event for event in events if event['event'] == 'model_ready'][-1]['index'], 4)
        self.assertEqual([event for event in events if event['event'] == 'model_groups'][-1]['groups'][0]['state'], 'ready')
        ledger = json.loads((self.root / 'verified-models.json').read_text(encoding='utf-8'))
        self.assertIn(str(self.root / 'own/int8' / FILES[0]), ledger)
        self.assertEqual(self.setup_run()[0], [])                                            # nothing more to do

    def test_small_ones_left_from_a_stop_go_when_the_whole_ones_came_by_download(self):
        self.put()
        kept = self.root / 'own' / made.FOLDER
        made.tidy(self.prepared, self.rows[:1])                                             # not all of the weights: they are still of use
        self.assertTrue(kept.is_dir())
        self.python = None
        fetched, _ = self.setup_run()
        self.assertEqual(sorted(fetched), sorted('int8/' + file for file in FILES))
        self.assertFalse(kept.exists())

    def test_weights_in_another_folder_than_the_downloads_are_left_as_they_are(self):
        self.prepared['directory'] = str(self.root / 'elsewhere')
        self.assertEqual(self.instead(), [])
        self.assertEqual(made.fetched(self.root, self.prepared, self.rows), self.rows)
        made.tidy(self.prepared, self.rows)

    def test_setup_downloads_the_one_that_cannot_be_made(self):
        data = bytearray(self.base[FILES[1]])
        data[-1] ^= 1
        (self.cache / FILES[1]).write_bytes(data)
        fetched, _ = self.setup_run()
        self.assertEqual(sorted(fetched), sorted(['vdn/' + file for file in FILES] + ['int8/' + FILES[1]]))
        self.assertEqual([(self.root / 'own/int8' / file).read_bytes() for file in FILES], [self.whole[file] for file in FILES])
        self.assertFalse((self.root / 'own' / made.FOLDER).exists())


class Published(unittest.TestCase):
    def test_every_whole_file_the_change_starts_from_has_its_small_one(self):
        from freevideo_engine import beside_install
        model, small = beside_install.catalog()['models']['h3'], made.catalog()
        self.assertEqual({row['file'] for row in small['files']}, set(model['packages']['upgrade-0.7']['upgrade']['from']))
        self.assertTrue(all(len(row['sha256']) == 64 and row['bytes'] > 0 for row in small['files']))
        self.assertLess(sum(row['bytes'] for row in small['files']), 3.5e9)


if __name__ == '__main__':
    unittest.main()
