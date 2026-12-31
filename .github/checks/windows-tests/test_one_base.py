"""Two sets of weight files that say the same become one: a file of the base goes only after it was compared, and a model stays whole at every moment."""
import contextlib
import io
import json
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import torch
from safetensors.torch import load_file, save_file

from freevideo_engine import beside_install, model_folder, one_base, shared_reading
from freevideo_engine.bootstrap import model_target
from freevideo_engine.locking import runtime_lock
from freevideo_engine.media_request import digest
from freevideo_engine.network import model_urls
from tests import test_beside_install as install, test_weight_own as own

FILES = own.ROOT, own.BLOCK


class Twice(install.Installed):
    """The base was fetched whole, and the installation's own whole weights came later."""
    def setUp(self):
        super().setUp()
        weights = own.WeightOwnTests('test_every_tensor_is_the_published_one_and_nothing_else_is_named')
        weights.setUp()
        self.addCleanup(weights.doCleanups)
        packages = self.spec['models']['second']['packages']
        self.files['base'] = {'cache/manifest.json': b'{}'} | {'cache/' + file: (weights.published / file).read_bytes() for file in FILES}
        self.files['upgrade'] = {'upgrade.safetensors': weights.change.read_bytes()}
        for package in ('base', 'upgrade'):
            packages[package]['files'] = [dict(file=file, bytes=len(data), sha256=install.sha(data), **({'group': True} if file.endswith('.safetensors') and package == 'base' else {}))
                                          for file, data in self.files[package].items()]
        packages['upgrade']['upgrade']['from'] = weights.hashes
        self.tensors = weights.tensors
        self.install('eight')
        self.cache = self.at('base', 'cache')
        self.bring(weights)
        self.change = self.at('upgrade', 'upgrade.safetensors')
        self.change.parent.mkdir(parents=True)
        self.change.write_bytes(self.files['upgrade']['upgrade.safetensors'])

    def bring(self, weights):
        for file in FILES:
            (self.root / 'own' / file).parent.mkdir(parents=True, exist_ok=True)
            (self.root / 'own' / file).write_bytes((weights.whole / file).read_bytes())
        (self.root / 'own/manifest.json').write_text(json.dumps(dict(groups=[
            dict(file=file, sha256=sha256, bytes=(self.root / 'own' / file).stat().st_size) for file, sha256 in weights.hashes.items()])))

    def spare(self):
        return one_base.spare(self.root, 'second', spec=self.spec)[2]

    def prove(self):
        return list(one_base.prove(self.root, 'second', spec=self.spec))

    def drop(self, proven, **more):
        return one_base.drop(self.root, 'second', proven, spec=self.spec, **more)

    def here(self):
        return [file for file in FILES if (self.cache / file).is_file()]

    def whole(self):
        """The model reads as it was published, and nothing of it has to be fetched."""
        places = shared_reading.Places(self.cache)
        for file, tensors in self.tensors.items():
            for name, value in tensors.items():
                self.assertTrue(torch.equal(places.tensor(file, name), value), name)
        look = self.look('eight')
        self.assertEqual((look['ready'], look['download_bytes']), (True, 0))
        self.assertIn('second', beside_install.named(self.root, spec=self.spec))


class OneBase(Twice):
    def test_the_base_goes_and_the_model_reads_as_before(self):
        size = sum((self.cache / file).stat().st_size for file in FILES)
        own_files = {path: digest(path) for path in (self.root / 'own').rglob('*') if path.is_file()}
        self.assertEqual(sorted(self.spare()), sorted(FILES))
        self.assertEqual(self.drop(self.prove()), size)
        self.assertEqual((self.here(), self.spare(), self.prove(), self.drop([])), ([], [], [], 0))
        self.whole()
        self.assertEqual({path: digest(path) for path in own_files}, own_files)
        self.repair()
        self.assertEqual((self.fetched, self.here()), ([], []))

    def test_one_at_a_time_and_whole_after_each(self):
        proven = self.prove()
        for n, row in enumerate(proven, 1):
            self.drop([row])
            self.assertEqual(len(self.here()), len(FILES) - n)
            self.whole()

    def test_a_file_another_program_holds_stays_and_goes_the_next_time(self):
        # On Windows the file is really held open; elsewhere an open file can be removed, and the refusal is made up.
        proven, held = self.prove(), self.cache / FILES[-1]
        from freevideo_engine import shared_file
        remove = shared_file.remove

        def refused(path, **more):
            if Path(path).name == held.name:
                raise PermissionError(13, 'held')
            return remove(path, **more)
        with open(held, 'rb') as reader, contextlib.nullcontext() if os.name == 'nt' else mock.patch('freevideo_engine.shared_file.remove', refused):
            reader.read(1)
            with self.assertRaises(one_base.Stopped) as stopped:
                self.drop(proven)
            self.assertEqual((stopped.exception.reason, self.here()), ('in_use', [FILES[-1]]))
            self.whole()
        self.assertGreater(self.drop(self.prove()), 0)
        self.assertEqual(self.here(), [])
        self.whole()

    def test_a_stop_between_the_note_and_the_removal_loses_nothing(self):
        class Off(BaseException):
            pass
        proven = self.prove()
        with mock.patch('freevideo_engine.shared_file.remove', side_effect=Off), self.assertRaises(Off):
            self.drop(proven)
        self.assertEqual(self.here(), list(FILES))
        self.whole()
        self.assertEqual(sorted(self.spare()), sorted(FILES))
        self.drop(self.prove()[:1])         # half of it, with both named
        self.whole()
        self.drop(self.prove())
        self.assertEqual(self.here(), [])
        self.whole()

    def test_a_file_that_differs_or_was_written_since_stays(self):
        path = self.cache / own.BLOCK
        good, proven = path.read_bytes(), self.prove()
        path.write_bytes(good)
        os.utime(path, ns=(1, 1))
        self.drop(proven)
        self.assertEqual(self.here(), [own.BLOCK])
        values = dict(load_file(path))
        name = next(name for name, value in values.items() if value.dtype == torch.int8)
        values[name] = values[name] + 1
        save_file(values, path)
        self.assertEqual((self.spare(), self.prove()), ([own.BLOCK], []))
        path.write_bytes(good)
        whole = self.root / 'own' / own.BLOCK
        whole.write_bytes(bytes(whole.stat().st_size))         # damaged, of the same size
        self.assertEqual(self.prove(), [])
        self.assertEqual(self.here(), [own.BLOCK])

    def test_a_damaged_or_missing_change_removes_nothing(self):
        self.change.write_bytes(bytes(self.change.stat().st_size))
        self.assertEqual(self.prove(), [])
        self.change.unlink()
        self.assertEqual(self.prove(), [])
        self.assertEqual(self.here(), list(FILES))

    def test_nothing_goes_while_a_video_is_made_or_an_engine_holds_it(self):
        proven = self.prove()
        with runtime_lock(self.root / 'engine.lock', inherit=False), self.assertRaisesRegex(beside_install.Stopped, 'in_use'):
            self.drop(proven)
        with self.assertRaisesRegex(beside_install.Stopped, 'in_use'):
            self.drop(proven, let_go=lambda: False)
        with runtime_lock(self.root / 'beside-download.lock', inherit=False), self.assertRaisesRegex(beside_install.Stopped, 'busy'):
            self.drop(proven)
        self.assertEqual((self.here(), model_folder.noted(self.cache)), (list(FILES), None))
        with mock.patch('freevideo_engine.shared_file.remove', side_effect=PermissionError), self.assertRaises(beside_install.Stopped) as stopped:
            self.drop(proven)
        self.assertEqual(stopped.exception.reason, 'in_use')
        self.whole()

    def test_what_is_not_ours_alone_is_left(self):
        os.link(self.cache / own.BLOCK, self.root / 'elsewhere')            # nothing would be free
        self.assertEqual(self.spare(), [own.ROOT])
        with mock.patch('freevideo_engine.other_installations.lent', return_value='another'):
            self.assertEqual(self.spare(), [])
        with mock.patch('freevideo_engine.beside_places.of_another', return_value=True):
            self.assertEqual(self.spare(), [])
        self.spec['models']['second']['packages']['upgrade']['upgrade']['from'][own.ROOT] = '0' * 64       # weights made on this computer
        self.assertEqual(self.spare(), [])

    def test_a_record_that_cannot_be_read_now_removes_nothing(self):
        (self.root / 'machine.json').write_text('{')
        self.assertEqual(self.spare(), [])

    def test_without_the_own_weights_the_base_is_fetched_again(self):
        self.drop(self.prove())
        (self.root / 'own' / own.BLOCK).unlink()
        self.assertFalse(self.look('eight')['ready'])
        self.install('eight')
        self.assertEqual(self.fetched, ['base/cache/' + own.BLOCK])
        self.whole()


class Along(Twice):
    """The change comes with the own weights, where those are downloaded because the person asked for them."""
    def setUp(self):
        super().setUp()
        self.change.unlink()
        self.change.parent.rmdir()
        self.prepared = dict(directory=str(self.root), cache=str(self.root / 'own'))
        groups = json.loads((self.root / 'own/manifest.json').read_text())['groups']
        self.rows = [dict(repo='own/repo', revision='b' * 40, prepared=True, file='own/' + row['file'], bytes=row['bytes'], sha256=row['sha256']) for row in groups]
        self.packed = next(row for row in self.spec['models']['second']['packages']['upgrade']['files'])
        # Here the change is a small file and the weights smaller still.
        self.packed['bytes'] = 1
        (self.root / 'own' / FILES[0]).unlink()     # still to come

    def along(self, rows=None, **more):
        return one_base.along(self.root, self.prepared, self.rows if rows is None else rows, spec=self.spec, **more)

    def test_it_comes_with_them_to_its_place(self):
        self.spec['modelscope'] = 'https://modelscope.cn/models/owner/copy/resolve/' + 'c' * 40
        row, = self.along()
        self.assertEqual(row, dict(file='upgrade/upgrade.safetensors', bytes=1, sha256=self.packed['sha256'], repo='owner/name', revision='a' * 40, prepared=True, at=str(self.change),
                                   modelscope=dict(repo='owner/copy', revision='c' * 40, file='upgrade/upgrade.safetensors')))
        self.assertEqual(model_target(row, self.root / 'models', self.root / 'encoder', self.root), self.change)
        self.assertEqual(model_urls(dict(mode='auto', sources={'models': [dict(id='official', reachable=True)]}), row)[-1][0], 'modelscope')
        self.spec['modelscope'] = None
        self.assertNotIn('modelscope', self.along()[0])

    def test_nobody_is_made_to_download_it(self):
        (self.root / 'own' / FILES[0]).write_bytes(b'x' * self.rows[0]['bytes'])
        self.assertEqual(self.along(), [])          # the own weights are here: a check, a repair of something else
        self.change.parent.mkdir()
        self.change.with_name(self.change.name + '.partial').write_bytes(b'x')
        self.assertEqual(len(self.along()), 1)      # begun with them, and stopped

    def test_only_what_the_person_was_told_is_fetched(self):
        self.assertEqual(self.along(planned=[]), [])
        self.assertEqual(self.along(planned=['/somewhere/else']), [])
        self.assertEqual([row['at'] for row in self.along(planned=[str(self.change)])], [str(self.change)])

    def test_not_where_it_is_of_no_use(self):
        self.assertEqual(one_base.along(self.root, None, self.rows, spec=self.spec), [])
        self.assertEqual(self.along([]), [])
        self.assertEqual(self.along([dict(row, prepared=False) for row in self.rows]), [])
        self.assertEqual(self.along([dict(row, sha256='0' * 64) for row in self.rows]), [])       # other weights than the change belongs to
        self.packed['bytes'] = 10 ** 9
        self.assertEqual(self.along(), [])          # more than it saves
        self.packed['bytes'] = 1
        for file in FILES:
            (self.cache / file).unlink()
        self.assertEqual(self.along(), [])          # there is no second copy


class Keeper(Twice):
    """By itself: reads while nothing is made, and the files go when no engine holds them."""
    def setUp(self):
        super().setUp()
        self.busy, self.engine, self.now, self.reads = False, False, 0., 0

    def keeper(self, lines=None, ends=True):
        case = self

        class Reading:
            """The engine's Python at work: says its lines, then ends, or is still there."""
            def __init__(self):
                case.reads += 1
                rows = [dict(total=len(FILES)), *(case.prove() if lines is None else lines)]
                self.stdout, self.code, self.pid = io.StringIO(''.join(json.dumps(row) + '\n' for row in rows)), 0 if ends else None, 0

            def poll(self):
                return self.code

            def stop_request(self, grace):
                self.code = -9
        return one_base.Keeper(self.root, spec=self.spec, working=lambda: self.busy, held=lambda: self.engine, reader=lambda root, name: Reading(), clock=lambda: self.now)

    def said(self, count):
        """The reading's lines are followed in a thread."""
        for _ in range(200):
            if len(one_base._read(self.root, 'second')) == count:
                return
            time.sleep(.01)
        self.fail('%d rows were expected' % count)

    def test_what_was_compared_goes_once_no_engine_holds_it(self):
        keeper, self.engine = self.keeper(), True
        self.assertEqual(keeper.look(), 0)
        self.said(len(FILES))
        self.assertEqual(keeper.look(), 0)
        self.assertEqual(self.here(), list(FILES))      # the engine has them
        self.engine = False
        self.assertGreater(keeper.look(), 0)
        self.assertEqual((self.here(), one_base._read(self.root, 'second'), self.reads), ([], [], 1))
        self.assertFalse((self.root / one_base.FILE).exists())
        self.assertEqual(keeper.look(), 0)
        self.whole()

    def test_the_next_start_goes_on_from_what_was_compared(self):
        first, self.engine = self.keeper(lines=self.prove()[:1]), True
        first.look()
        self.said(1)
        self.engine = False
        next_start = self.keeper()
        self.assertGreater(next_start.look(), 0)        # without reading it again
        self.assertEqual((len(self.here()), self.reads), (1, 1))
        self.whole()
        next_start.look()
        self.said(1)
        next_start.look()
        self.assertEqual((self.here(), self.reads), ([], 2))
        self.whole()

    def test_a_video_has_the_disk_and_the_files(self):
        keeper, self.busy = self.keeper(ends=False), True
        self.assertEqual((keeper.look(), self.reads), (0, 0))
        self.busy = False
        keeper.look()
        self.said(len(FILES))
        reading, self.busy = keeper.process, True
        self.assertEqual((keeper.look(), keeper.process, reading.code), (0, None, -9))
        self.assertEqual(self.here(), list(FILES))
        self.busy = False
        with runtime_lock(self.root / 'engine.lock', inherit=False):       # one that began since
            self.assertEqual(keeper.look(), 0)
        self.assertEqual(self.here(), list(FILES))
        self.assertGreater(keeper.look(), 0)
        self.whole()

    def test_a_file_written_since_is_read_again_and_a_wrong_one_not_all_the_time(self):
        keeper, self.engine = self.keeper(), True
        keeper.look()
        self.said(len(FILES))
        with (self.cache / FILES[0]).open('r+b') as file:
            file.seek(-1, os.SEEK_END)
            last = file.read(1)
            file.seek(-1, os.SEEK_END)
            file.write(bytes([last[0] ^ 1]))
        os.utime(self.cache / FILES[0], ns=(1, 1))
        self.engine = False
        self.assertGreater(keeper.look(), 0)
        self.assertEqual(self.here(), [FILES[0]])
        keeper.look()                                   # not before the wait is over
        self.assertEqual(self.reads, 1)
        self.now = one_base.AGAIN + 1
        keeper.look()
        self.assertEqual(self.reads, 2)
        keeper.look()
        self.now += one_base.AGAIN / 2
        keeper.look()
        self.assertEqual((self.here(), self.reads), ([FILES[0]], 2))

    def test_nothing_is_fetched_and_nothing_read_without_the_change(self):
        self.change.unlink()
        keeper = self.keeper()
        self.assertEqual((keeper.look(), self.reads, self.here(), self.change.exists()), (0, 0, list(FILES), False))

    def test_another_package_added_meanwhile_leaves_the_change(self):
        self.install('four')
        self.assertTrue(self.change.is_file())
        keeper = self.keeper()
        keeper.look()
        self.said(len(FILES))
        self.assertGreater(keeper.look(), 0)
        self.assertEqual(self.here(), [])
        self.whole()

    def test_a_record_that_is_not_ours_says_nothing(self):
        for text in ('', '[]', '{"second": 5}', '{"second": [{"file": 5}, {"file": "%s", "was": {}}, 7]}' % FILES[0]):
            (self.root / one_base.FILE).write_text(text)
            keeper = self.keeper(lines=[], ends=False)
            with self.subTest(text):
                self.assertEqual((keeper.look(), self.here()), (0, list(FILES)))

    def test_a_reading_that_was_stopped_goes_on_where_it_was(self):
        first, second = self.prove()
        one_base._write(self.root, 'second', [first])
        read, real = [], one_base.same
        def same(whole, change, own, file):
            read.append(file)
            return real(whole, change, own, file)

        def run():
            read.clear()
            out = io.StringIO()
            with mock.patch.object(beside_install, 'catalog', lambda: self.spec), mock.patch.object(one_base, 'same', same), mock.patch('sys.stdout', out):
                one_base.main(['--root', str(self.root), 'second'])
            return [json.loads(line).get('file') for line in out.getvalue().splitlines()[1:]]
        self.assertEqual((run(), read), ([second['file']], [second['file']]))
        os.utime(self.cache / first['file'], ns=(1, 1))         # written to since: it is read again
        self.assertEqual((sorted(run()), len(read)), (sorted(FILES), 2))
        one_base._write(self.root, 'second', self.prove())
        self.assertEqual((run(), read), ([], []))

    def test_the_disk_may_sleep_where_nothing_is_to_be_done(self):
        waits = []
        def sleep(seconds):
            waits.append(seconds)
            if len(waits) > 3:
                raise SystemExit
        def rests(keeper):
            waits.clear()
            with self.assertRaises(SystemExit):
                keeper.run(sleep)
            return waits[-1]
        self.engine = True
        one_base._write(self.root, 'second', self.prove())
        keeper = self.keeper()
        self.assertEqual(rests(keeper), one_base.REST)          # all compared, the engine has them
        with mock.patch.object(one_base, 'spare', side_effect=AssertionError('the disk was asked')):
            self.assertEqual(keeper.look(), 0)
        self.engine = False
        self.assertEqual(rests(keeper), one_base.NOTHING)       # they went
        self.busy = True
        self.assertEqual(rests(self.keeper()), one_base.REST)   # not looked at yet
        self.busy = False
        self.change.unlink()
        self.assertEqual(rests(self.keeper()), one_base.NOTHING)

    def test_the_reading_is_started_as_a_program_of_its_own(self):
        with mock.patch('freevideo_engine.engine_helper.engine_python', lambda key='python': sys.executable):
            process = one_base._reader(self.root, 'h3')
        with process.stdout:
            self.assertEqual(process.stdout.read(), '{"total": 0}\n')
        self.assertEqual(process.wait(60), 0)
        with mock.patch('freevideo_engine.engine_helper.engine_python', lambda key='python': None):
            self.assertIsNone(one_base._reader(self.root, 'h3'))

    def test_the_program_that_reads_says_what_was_compared(self):
        out = io.StringIO()
        with mock.patch.object(beside_install, 'catalog', lambda: self.spec), mock.patch('sys.stdout', out):
            self.assertEqual(one_base.main(['--root', str(self.root), 'second']), 0)
        rows = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual((rows[0], sorted(row['file'] for row in rows[1:])), (dict(total=len(FILES)), sorted(FILES)))


if __name__ == '__main__':
    unittest.main()
