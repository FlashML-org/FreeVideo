"""A model installed beside the installation's own: the base once, small packages beside it, read through the installation's own weights where it can be."""
import contextlib
import copy
import errno
import hashlib
import io
import json
import os
import re
import shutil
from pathlib import Path, PurePosixPath
import tempfile
import threading
import time
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

from freevideo_engine import accel_known, beside_install, chosen_model, model_folder, monitoring, sampling_assets, shared_file
from freevideo_engine.image_gen.image_pack import PackError
from freevideo_engine.locking import runtime_lock

FILES = {'base': {'LICENSE': b'terms', 'cache/manifest.json': b'{}', 'cache/blocks/00.safetensors': b'weights 0', 'cache/blocks/01.safetensors': b'weights 1'},
         'changes/eight': {'change.safetensors': b'difference'}, 'changes/four': {'change.safetensors': b'another'},
         'sparse': {'sparse.json': b'{"path": "selector.safetensors"}', 'selector.safetensors': b'selector'}, 'upgrade': {'upgrade.safetensors': b'up'}}
sha = lambda data: hashlib.sha256(data).hexdigest()
BLOCKS = ('blocks/00.safetensors', 'blocks/01.safetensors')
OWN = {name: b'own weights ' + name.encode() for name in BLOCKS}        # of the installation's own model, whole


class Installed(unittest.TestCase):
    """A small installation, a catalogue and its files; nothing is asked of the network."""
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / 'engine'
        self.root.mkdir()
        self.write(dict(cache=str(self.root / 'own'), models={'other': dict(cache='kept')}))
        rows = lambda folder: [dict(file=name, bytes=len(data), sha256=sha(data), **({'group': True} if 'blocks/' in name else {}))
                               for name, data in FILES[folder].items()]
        package = lambda folder, **about: dict(about, folder=folder, files=rows(folder))
        self.spec = dict(repo='owner/name', revision='a' * 40, modelscope=None, models=dict(second=dict(cache='cache', packages={
            'base': package('base'), 'eight': package('changes/eight', lora=dict(change='change.safetensors', shifts=[6, 3])),
            'four': package('changes/four', lora=dict(change='change.safetensors', shifts=[12, 2], renoise='first')),
            'sparse': package('sparse', sparse=dict(settings='sparse.json', frames=[200, 300])),
            'upgrade': package('upgrade', upgrade=dict(change='upgrade.safetensors', **{'from': {name: sha(data) for name, data in OWN.items()}}))})))
        one = mock.patch.object(beside_install, 'AT_ONCE', (1, 1))      # so that the order is known
        one.start()
        self.addCleanup(one.stop)
        self.fetched, self.seen, self.files = [], [], copy.deepcopy(FILES)

    def write(self, value):
        (self.root / 'machine.json').write_text(json.dumps(value))

    def machine(self):
        return json.loads((self.root / 'machine.json').read_text())

    def fetch(self, root, row, path, check, progress):
        self.assertEqual((row['repo'], row['revision']), ('owner/name', self.spec['revision']))
        folder = next(name for name in FILES if row['file'].startswith(name + '/'))
        self.fetched.append(row['file'])
        self.assertFalse(Path(path).exists())       # a download never writes over a file
        Path(path).write_bytes(self.files[folder][row['file'][len(folder) + 1:]])
        progress(row['bytes'])

    def install(self, *packages, fetch=None, **more):
        self.fetched, self.seen = [], []
        return beside_install.install(self.root, 'second', packages, fetch_file=fetch or self.fetch, spec=self.spec,
                                      progress=lambda done, total: self.seen.append((done, total)), **more)

    def repair(self, fetch=None):
        self.fetched, self.seen = [], []
        return beside_install.repair(self.root, 'second', fetch_file=fetch or self.fetch, spec=self.spec)

    def at(self, package, file):
        return beside_install.place(self.root, self.spec, 'second', package) / file

    def look(self, *packages):
        return beside_install.look(self.root, 'second', packages, spec=self.spec)

    def offline(self, *_):
        raise PackError('offline')

    def published(self, folder, file, data):
        """The file as another publication has it."""
        self.files[folder][file] = data
        package = next(each for each in self.spec['models']['second']['packages'].values() if each['folder'] == folder)
        next(row for row in package['files'] if row['file'] == file).update(bytes=len(data), sha256=sha(data))
        self.spec['revision'] = sha(data)[:40]

    def own(self, **other):
        """The whole weights of the installation's own model; `other`: {name of a block: other contents}."""
        data = OWN | {'blocks/%s.safetensors' % name[1:]: value for name, value in other.items()}
        (self.root / 'own/blocks').mkdir(parents=True, exist_ok=True)
        (self.root / 'own/manifest.json').write_text(json.dumps(dict(groups=[dict(file=name, sha256=sha(value), bytes=len(value)) for name, value in data.items()])))
        for name, value in data.items():
            (self.root / 'own' / name).write_bytes(value)
        return {path: (path.stat().st_mtime_ns, path.read_bytes()) for path in (self.root / 'own').rglob('*') if path.is_file()}

    def through(self):
        """{weight file of the base: whether it is read through the change}."""
        cache = self.at('base', 'cache')
        return {name: bool(model_folder.held(cache, name)) for name in BLOCKS}


class BesideInstallTest(Installed):
    def test_a_source_that_gave_nothing_is_not_waited_for_by_every_file(self):
        """All files of one installation go by one plan, so what the first found out holds for the next."""
        from freevideo_engine import network
        from freevideo_engine.image_gen import image_pack
        first, plans = [], []

        def planned(root):
            plans.append(dict(sources={image_pack.FAMILY: [dict(id='official'), dict(id='modelscope')]}, chosen={}))
            return plans[-1]

        def transfer(plan, row, path, progress, check):
            first.append(plan['sources'][image_pack.FAMILY][0]['id'])
            network.source_health(plan, image_pack.FAMILY, first[-1], first[-1] != 'official')      # it does not answer
            Path(path).write_bytes(b'')
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(image_pack, '_download_plan', planned), \
                mock.patch.object(image_pack, '_transfer', transfer), mock.patch('freevideo_engine.fast_pack.remote', lambda row, spec: row):
            fetch = beside_install._transfers(folder)
            for name in 'abc':
                fetch(folder, dict(file=name), Path(folder) / name, lambda: None, lambda done: None)
        self.assertEqual((first, len(plans)), (['official', 'modelscope', 'modelscope'], 1))

    def test_an_antivirus_that_looks_at_a_large_new_file_for_long_does_not_end_the_download(self):
        """Windows lets nobody open it for writing meanwhile, which is how it is brought to the disk."""
        refused = []

        def opened(path, mode='r', *args, **kwargs):
            if mode == 'r+b' and Path(path).name == '00.safetensors' and len(refused) < 2 * shared_file.TRIES:
                refused.append(path)
                raise PermissionError(errno.EACCES, 'Permission denied', str(path))
            return open(path, mode, *args, **kwargs)
        with mock.patch.object(shared_file, 'windows', return_value=True), mock.patch.object(monitoring, 'windows', return_value=True), \
                mock.patch.object(shared_file, 'WAIT_SECONDS', .001), mock.patch.object(monitoring, 'open', opened, create=True):
            self.install()
        self.assertEqual((len(refused), self.look()['ready']), (2 * shared_file.TRIES, True))

    def test_the_base_once_and_each_lora_small_beside_it(self):
        entry = self.install()
        total = sum(map(len, FILES['base'].values()))
        self.assertEqual((self.seen[0], self.seen[-1]), ((0, total), (total, total)))
        self.assertEqual(set(entry), {'cache'})
        machine = self.machine()
        self.assertEqual((machine['cache'], machine['models']), (str(self.root / 'own'), {'other': {'cache': 'kept'}, 'second': entry}))
        self.assertEqual(chosen_model.choose(machine, 'second')[1], ['--cache', entry['cache']])
        entry = self.install('eight')
        self.assertEqual(self.fetched, ['changes/eight/change.safetensors'])
        self.assertEqual((self.seen[0], self.seen[-1]), ((total, total + 10), (total + 10, total + 10)))
        entry = self.install('four', 'sparse')
        self.assertEqual(set(entry['loras']), {'eight', 'four'})
        for name, more in (('eight', ['--shifts', '6', '3']), ('four', ['--shifts', '12', '2', '--renoise', 'first'])):
            arguments = chosen_model.choose(self.machine(), 'second', name)[1]
            self.assertEqual(arguments[2], '--weight-delta')
            self.assertEqual(sha(Path(arguments[3]).read_bytes()), arguments[4])
            self.assertEqual(arguments[5:], more)
            self.assertEqual(chosen_model.names(self.machine(), arguments), ('second', name))
        self.assertEqual((entry['sparse']['frames'], Path(entry['sparse']['path']).read_bytes()), ([200, 300], FILES['sparse']['sparse.json']))
        self.assertEqual((self.install('eight'), self.fetched), (entry, []))
        self.assertEqual((self.install(), self.fetched), (entry, []))

    def test_what_was_put_there_by_hand_stays_and_what_is_gone_is_no_longer_named(self):
        entry = self.install('eight', 'sparse')
        machine = self.machine()
        machine['models']['second']['loras']['mine'] = dict(path='my file')
        self.write(machine)
        Path(entry['loras']['eight']['change']).unlink()
        Path(entry['sparse']['path']).unlink()
        entry = self.install()
        self.assertEqual((entry['loras'], 'sparse' in entry), ({'mine': {'path': 'my file'}}, False))

    def test_an_interrupted_installation_names_nothing_and_goes_on(self):
        def broken(root, row, path, check, progress):
            if row['file'].endswith('01.safetensors'):
                raise OSError('gone')
            self.fetch(root, row, path, check, progress)
        with self.assertRaises(OSError):
            self.install('eight', fetch=broken)
        self.assertNotIn('second', self.machine()['models'])
        self.write(dict(self.machine(), added=1))       # written by something else meanwhile
        self.install('eight')
        self.assertEqual(self.fetched, ['base/cache/blocks/01.safetensors', 'changes/eight/change.safetensors'])
        self.assertEqual(self.machine()['added'], 1)

    def test_the_base_is_read_through_the_own_weights_and_only_the_change_is_fetched(self):
        before = self.own()
        look = self.look('eight')
        entry = self.install('eight')
        self.assertEqual(self.fetched, ['upgrade/upgrade.safetensors', 'base/LICENSE', 'base/cache/manifest.json', 'changes/eight/change.safetensors'])
        self.assertEqual(look['download_bytes'], sum(len(FILES[folder][name]) for folder, name in (
            ('upgrade', 'upgrade.safetensors'), ('base', 'LICENSE'), ('base', 'cache/manifest.json'), ('changes/eight', 'change.safetensors'))))
        self.assertEqual((self.through(), self.seen, self.seen[-1][0]), (dict.fromkeys(BLOCKS, True), sorted(self.seen), self.seen[-1][1]))
        self.assertEqual({path: (path.stat().st_mtime_ns, path.read_bytes()) for path in (self.root / 'own').rglob('*') if path.is_file()}, before)
        self.assertEqual(self.machine()['models']['second'], entry)
        self.assertTrue(self.look('eight')['ready'])
        self.install('eight', 'four')           # the second one brings itself alone
        self.assertEqual(self.fetched, ['changes/four/change.safetensors'])
        self.write(dict(cache=self.machine()['cache']))         # as an earlier version writes it: the next start names it again
        self.assertEqual(set(beside_install.named(self.root, self.spec)['second']['loras']), {'eight', 'four'})
        self.assertEqual(beside_install.again_bytes(self.root, self.spec, 'second'), look['download_bytes'] - len(FILES['changes/eight']['change.safetensors']))
        said = beside_install.state(self.root, spec=self.spec)
        self.assertEqual(said, dict(files=2, whole=2, models=dict(second=dict(files=2, own=0, through=2, lacking=0, note='read'))))

    def test_what_is_installed_stays_named_while_one_more_is_fetched(self):
        self.own()
        entry, seen = self.install('eight'), []

        def fetch(root, row, path, check, progress):
            seen.append(self.machine()['models']['second'])
            self.fetch(root, row, path, check, progress)
        self.install('four', fetch=fetch)                       # another maker, while videos are made with the first
        self.assertEqual((self.fetched, seen), (['changes/four/change.safetensors'], [entry]))
        for point in range(3):                                  # ended in the middle, at its beginning or before it is written down
            with self.subTest(point):
                shutil.rmtree(self.root / 'prepared')
                self.write(dict(self.machine(), models={}))
                self.install()
                base = self.machine()['models']['second']

                def stop(*arguments):
                    if point == 1:
                        self.fetch(*arguments)
                    raise PackError('offline')
                with self.assertRaises(beside_install.Stopped) if point < 2 else mock.patch.object(beside_install, '_not_needed', side_effect=KeyboardInterrupt) as _:
                    if point == 2:
                        with self.assertRaises(KeyboardInterrupt):
                            self.install('eight')
                    else:
                        self.install('eight', fetch=stop)
                self.assertEqual(self.machine()['models']['second'], base)
                self.assertTrue(self.look()['ready'])
                self.install('eight')
                self.assertIn('eight', self.machine()['models']['second']['loras'])

    def test_a_damaged_own_weight_is_not_named_while_a_repair_replaces_it(self):
        self.own()
        self.install('eight')
        path, seen = self.root / 'own' / BLOCKS[0], []
        kept = path.stat()
        path.write_bytes(b'x' * len(OWN[BLOCKS[0]]))
        os.utime(path, ns=(kept.st_atime_ns, kept.st_mtime_ns))

        def fetch(root, row, path, check, progress):
            seen.append('cache' in self.machine()['models']['second'])
            self.fetch(root, row, path, check, progress)
        self.repair(fetch)
        self.assertEqual((seen, 'cache' in self.machine()['models']['second']), ([False], True))

    def test_one_more_maker_is_one_file_and_one_entry(self):
        self.own()
        with mock.patch.dict(FILES, {'changes/of nobody': {'theirs.safetensors': b'made up'}}):
            self.files = copy.deepcopy(FILES)
            self.spec['models']['second']['packages']['nobody'] = dict(folder='changes/of nobody', lora=dict(change='theirs.safetensors', shifts=[7, 2]), files=[
                dict(file='theirs.safetensors', bytes=7, sha256=sha(b'made up'))])
            self.install('nobody')
            self.assertEqual((self.through(), self.fetched[0], self.fetched[-1]), (dict.fromkeys(BLOCKS, True), 'upgrade/upgrade.safetensors', 'changes/of nobody/theirs.safetensors'))
            arguments = chosen_model.choose(self.machine(), 'second', 'nobody')[1]
            self.assertEqual((Path(arguments[3]).read_bytes(), arguments[2], arguments[5:]), (b'made up', '--weight-delta', ['--shifts', '7', '2']))
            self.install('eight')
            self.assertEqual(self.fetched, ['changes/eight/change.safetensors'])
            self.assertTrue(self.look('nobody', 'eight')['ready'])

    def test_a_change_that_is_gone_cut_or_damaged_is_fetched_again_alone(self):
        self.own()
        entry = self.install('eight')
        change = self.at('upgrade', 'upgrade.safetensors')
        for name, damage in (('gone', change.unlink), ('cut', lambda: change.write_bytes(b'u'))):
            damage()
            with self.subTest(name):
                self.assertEqual((self.look('eight')['ready'], self.look('eight')['download_bytes']), (False, 2))
                self.assertNotIn('second', beside_install.named(self.root, self.spec) if self.write(dict(self.machine(), models={})) is None else {})
                self.assertEqual((self.install('eight'), self.fetched, self.look('eight')['ready']), (entry, ['upgrade/upgrade.safetensors'], True))
        kept = change.stat()
        change.write_bytes(b'pu')               # nothing shows it: a repair reads all
        os.utime(change, ns=(kept.st_atime_ns, kept.st_mtime_ns))
        self.assertEqual((self.repair(), self.fetched, change.read_bytes()), (entry, ['upgrade/upgrade.safetensors'], b'up'))

    def test_the_own_weights_are_read_once_and_then_known_by_size_and_time(self):
        self.own()
        with mock.patch.object(beside_install, '_right', wraps=beside_install._right) as read:
            self.install('eight')
            whole = lambda: [call.args[0].name for call in read.call_args_list if call.args[0].is_relative_to(self.root / 'own')]
            self.assertEqual(whole(), ['00.safetensors', '01.safetensors'])
            self.look('eight')
            self.install('four')
            self.assertEqual(len(whole()), 2)

    def test_a_repair_reads_the_own_weights_again_and_leaves_a_damaged_one_out(self):
        self.own()
        self.install('eight')
        path = self.root / 'own' / BLOCKS[0]
        kept = path.stat()
        path.write_bytes(b'x' * len(OWN[BLOCKS[0]]))        # nothing shows it
        os.utime(path, ns=(kept.st_atime_ns, kept.st_mtime_ns))
        self.assertTrue(self.look('eight')['ready'])
        self.repair()
        self.assertEqual((self.fetched, self.through(), path.read_bytes()), (['base/cache/' + BLOCKS[0]], {BLOCKS[0]: False, BLOCKS[1]: True}, b'x' * len(OWN[BLOCKS[0]])))
        self.assertTrue(self.look('eight')['ready'])

    def test_other_own_weights_later_make_the_change_useless(self):
        self.own()
        self.install('eight')
        self.own(b00=b'own weights of a later version!!', b01=b'and of this')
        self.assertEqual((self.through(), self.look('eight')['ready']), (dict.fromkeys(BLOCKS, False), False))
        self.install('eight')
        self.assertEqual(self.fetched, ['base/cache/' + name for name in BLOCKS])
        self.assertFalse(self.at('upgrade', '').is_dir())
        self.assertIsNone(model_folder.noted(self.at('base', 'cache')))
        self.assertTrue(self.look('eight')['ready'])

    def test_a_drive_that_fills_or_a_stop_leaves_the_own_weights_and_goes_on(self):
        before = self.own()

        def full(root, row, path, check, progress):
            if row['file'].startswith('changes/'):
                raise OSError(errno.ENOSPC, 'full')
            self.fetch(root, row, path, check, progress)
        with self.assertRaises(beside_install.Stopped):
            self.install('eight', fetch=full)
        self.assertNotIn('second', self.machine()['models'])
        beside_install.give_up(self.root, 'second', 'eight', spec=self.spec)
        self.assertFalse(self.at('eight', '').is_dir())
        self.install('eight')
        self.assertEqual(self.fetched, ['changes/eight/change.safetensors'])
        self.assertEqual({path: (path.stat().st_mtime_ns, path.read_bytes()) for path in (self.root / 'own').rglob('*') if path.is_file()}, before)
        beside_install.remove_model(self.root, 'second', spec=self.spec)            # with the change it was read through
        self.assertEqual([path for path in (self.root / 'prepared').iterdir() if path.is_dir()], [])

    def test_other_own_weights_or_little_that_is_missing_need_no_change(self):
        self.own(b00=b'others', b01=b'others too')
        self.install()
        self.assertEqual(([name for name in self.fetched if 'blocks' in name], self.look()['ready']), (['base/cache/' + name for name in BLOCKS], True))
        self.own()
        self.spec['models']['second']['packages']['upgrade']['files'][0]['bytes'] = 1000      # more than is missing
        self.at('base', 'cache/' + BLOCKS[0]).unlink()
        self.install()
        self.assertEqual(self.fetched, ['base/cache/blocks/00.safetensors'])
        with self.assertRaises(ValueError):
            self.install('upgrade')

    def test_nothing_is_fetched_without_room_or_a_published_place(self):
        with mock.patch.object(beside_install.shutil, 'disk_usage', return_value=mock.Mock(free=beside_install.SMALL_RESERVE)):
            with self.assertRaises(beside_install.NotEnoughDisk) as raised:
                self.install()
            self.assertEqual((raised.exception.reason, raised.exception.details['needed_bytes']), ('disk_space', self.look()['needed_bytes']))
        self.spec['revision'] = None
        with self.assertRaises(beside_install.Stopped) as raised:
            self.install()
        self.assertEqual(raised.exception.reason, 'not_published')
        self.assertEqual((self.fetched, beside_install.banks(self.spec)), ([], []))

    def test_the_list_of_a_package_is_read_once_and_not_for_each_of_its_files(self):
        """The base has more than a thousand files: opening the settings took 11 to 14 s of one core."""
        lacks = {name: list(package['files']) for name, package in self.spec['models']['second']['packages'].items() if name != 'upgrade'}
        files = beside_install._Files(self.root, 'second')
        with mock.patch.object(beside_install, 'place', wraps=beside_install.place) as place:
            beside_install._left_of(self.root, self.spec, 'second', lacks, files)
            asked = place.call_count
            for rows in lacks.values():
                rows += [dict(rows[0], file='%d.json' % index) for index in range(50)]
            beside_install._left_of(self.root, self.spec, 'second', lacks, files)
        self.assertEqual(place.call_count, 2 * asked)

    def test_a_later_publication_leaves_the_weights_that_are_there(self):
        first = self.install('eight')
        self.published('base', 'LICENSE', b'terms, with a line more')
        with self.assertRaises(beside_install.Stopped):
            self.install('eight', fetch=self.offline)
        self.assertEqual(self.machine()['models']['second'], first)         # a text that is not here yet stops no video
        entry = self.install('eight', 'sparse')
        self.assertEqual(self.fetched, ['base/LICENSE', 'sparse/sparse.json', 'sparse/selector.safetensors'])
        self.assertEqual((entry['cache'], entry['loras']), (first['cache'], first['loras']))
        # One block is another one: the rest of the new folder is made of the files of the old one.
        self.published('base', 'cache/' + BLOCKS[1], b'weights 1, corrected')
        self.assertEqual((self.look('eight')['ready'], self.look('eight')['download_bytes']), (False, 20))
        entry = self.install('eight')
        self.assertEqual(self.fetched, ['base/cache/' + BLOCKS[1]])
        self.assertNotEqual(entry['cache'], first['cache'])
        self.assertEqual([(Path(where) / BLOCKS[1]).read_bytes() for where in (first['cache'], entry['cache'])], [b'weights 1', b'weights 1, corrected'])
        self.assertEqual(self.repair(), self.machine()['models']['second'])
        self.assertEqual(self.fetched, [])

    def test_a_damaged_file_is_replaced_alone_and_nothing_is_made_with_it_meanwhile(self):
        entry = self.install('eight')
        block, change = self.at('base', 'cache/' + BLOCKS[0]), self.at('eight', 'change.safetensors')
        kept = block.stat()
        block.write_bytes(b'weighty 0')
        os.utime(block, ns=(kept.st_atime_ns, kept.st_mtime_ns))
        self.assertEqual((self.install(), self.fetched), (entry, []))       # nothing shows it: only a repair reads all
        change.write_bytes(b'cut')
        self.assertFalse(self.look('eight')['ready'])
        with self.assertRaises(beside_install.Stopped) as raised:
            self.repair(self.offline)
        self.assertEqual(raised.exception.reason, 'offline')
        self.assertEqual(self.machine()['models']['second'], {})
        with self.assertRaises(chosen_model.NotInstalled):
            chosen_model.choose(self.machine(), 'second')
        self.assertEqual((self.repair(), self.fetched), (entry, ['base/cache/' + BLOCKS[0], 'changes/eight/change.safetensors']))
        self.assertEqual(self.machine()['models']['second'], entry)
        # A file that only looks changed is read and stays.
        os.utime(block)
        self.assertEqual((self.install('eight'), self.fetched), (entry, []))

    def test_only_the_own_files_the_change_was_made_for_are_read_through_it(self):
        for other, how in ((dict(b00=b'another version'), 'manifest'), ({}, 'damaged')):
            self.own(**other)
            if how == 'damaged':
                (self.root / 'own' / BLOCKS[0]).write_bytes(b'x' * len(OWN[BLOCKS[0]]))       # the manifest still says it is right
            with self.subTest(how):
                self.install('eight')
                self.assertEqual([name for name in self.fetched if 'blocks' in name], ['base/cache/' + BLOCKS[0]])
                self.assertEqual((self.through(), self.look('eight')['ready']), ({BLOCKS[0]: False, BLOCKS[1]: True}, True))
                beside_install.remove_model(self.root, 'second', spec=self.spec)

    def test_a_full_drive_says_how_much_is_missing_whoever_found_it(self):
        from freevideo_engine.image_gen.image_pack import PackError
        from freevideo_engine.model_store import ModelError
        for error in (PackError('disk_space', need=5, free=3, folder='x'), ModelError('disk_space', dict(need=5, free=3, folder='x'))):
            with self.subTest(type(error).__name__), self.assertRaises(beside_install.Stopped) as raised, beside_install._worded():
                raise error
            self.assertEqual(raised.exception.details, dict(needed_bytes=5, free_bytes=3, folder='x'))

    def test_what_stops_it_has_a_word_and_the_next_call_goes_on(self):
        def full(root, row, path, check, progress):
            if row['file'].endswith(BLOCKS[1]):
                raise OSError(errno.ENOSPC, 'full')
            self.fetch(root, row, path, check, progress)
        for fetch, reason in ((full, 'disk_space'), (self.offline, 'offline')):
            with self.subTest(reason), self.assertRaises(beside_install.Stopped) as raised:
                self.install(fetch=fetch)
            self.assertEqual(raised.exception.reason, reason)
        with runtime_lock(self.root / 'beside-download.lock', inherit=False), self.assertRaises(beside_install.Stopped) as raised:
            self.install()
        self.assertEqual(raised.exception.reason, 'busy')
        self.assertNotIn('second', self.machine()['models'])
        self.install()
        self.assertEqual(self.fetched, ['base/cache/' + BLOCKS[1]])
        self.assertTrue(self.look()['ready'])
        self.assertEqual((self.look()['needed_bytes'], self.look('eight')['download_bytes']), (0, 10))

    def test_small_files_are_fetched_side_by_side_and_one_failure_ends_the_others(self):
        together, waits = threading.Barrier(2, timeout=10), []

        def slow(root, row, path, check, progress):
            if 'blocks' in row['file']:
                together.wait()             # neither goes on without the other
            self.fetch(root, row, path, check, progress)

        def fails(root, row, path, check, progress):
            together.wait()
            if row['file'].endswith(BLOCKS[0]):
                raise PackError('offline')
            for _ in range(1000):
                waits.append(1)
                check()
                time.sleep(.01)
        with mock.patch.object(beside_install, 'AT_ONCE', (4, 1)):
            self.install(fetch=slow)
            self.assertEqual((self.seen, self.seen[-1][0]), (sorted(self.seen), self.seen[-1][1]))
            for name in BLOCKS:
                self.at('base', 'cache/' + name).unlink()
            with self.assertRaises(beside_install.Stopped) as raised:
                self.install(fetch=fails)
        self.assertEqual((raised.exception.reason, len(waits) < 1000), ('offline', True))

    def test_the_models_stay_named_through_a_setup_and_after_an_earlier_version(self):
        from freevideo_engine import bootstrap
        entry = self.install('eight')
        machine = self.machine()
        self.assertEqual(bootstrap.installed_beside(self.root), dict(models=machine['models']))
        self.write(dict(cache=machine['cache']))            # as an earlier version writes it
        self.assertEqual(bootstrap.installed_beside(self.root), {})
        self.assertEqual(beside_install.named(self.root, self.spec), dict(second=entry))
        self.at('eight', 'change.safetensors').write_bytes(b'cut')
        with mock.patch.object(beside_install, 'catalog', return_value=self.spec):
            beside_install.put_back(self.root)
            self.assertEqual(self.machine(), dict(cache=machine['cache'], models=dict(second=dict(cache=entry['cache']))))
            self.at('base', 'cache/' + BLOCKS[0]).unlink()
            self.write(dict(cache=machine['cache']))
            beside_install.put_back(self.root)
            self.assertEqual(self.machine(), dict(cache=machine['cache']))
            (self.root / 'machine.json').write_text('{')
            with contextlib.redirect_stderr(io.StringIO()) as said:
                beside_install.put_back(self.root)
        self.assertIn('not looked up', said.getvalue())
        self.assertEqual(bootstrap.installed_beside(self.root), {})

    def test_a_folder_that_was_moved_or_copied_is_named_where_it_is(self):
        from freevideo_engine import bootstrap
        elsewhere = str(self.root.parent / 'a drive of my own' / 'mine.safetensors')
        self.install('eight')
        entry = self.machine()['models']['second']
        entry['loras']['mine'] = dict(path=elsewhere, steps=8, gone=str(self.root / 'taken away'))
        self.write(dict(self.machine(), root=str(self.root), models=dict(second=entry)))
        self.assertEqual(bootstrap.installed_beside(self.root), dict(models=dict(second=entry)))
        with tempfile.TemporaryDirectory() as folder:
            new = Path(folder) / 'moved here'
            shutil.copytree(self.root, new)
            moved = bootstrap.installed_beside(new)['models']['second']
            self.assertEqual(moved['cache'], str(new / Path(entry['cache']).relative_to(self.root)))
            self.assertTrue((Path(moved['cache']) / BLOCKS[0]).is_file())
            self.assertEqual(moved['loras']['mine'], entry['loras']['mine'])        # not of this folder, or not there
            self.assertNotIn(str(self.root) + os.sep, json.dumps(dict(moved, loras=dict(moved['loras'], mine=None))))

    def test_setting_up_a_moved_folder_again_names_the_second_model_where_it_is(self):
        """The setup writes the new root before the installation is done: what tells that the folder was moved is gone then."""
        from types import SimpleNamespace
        from freevideo_engine import bootstrap
        self.install('eight')
        self.write(dict(self.machine(), root=str(self.root)))
        with tempfile.TemporaryDirectory() as folder:
            new = Path(folder) / 'moved here'
            shutil.copytree(self.root, new)
            saved = json.loads((new / 'machine.json').read_text())
            bootstrap.Installer.mark_unfinished(SimpleNamespace(plan=dict(model_dir=str(new / 'models')), saved=saved, root=new, run_dir=new / 'run', layout='unified'))
            for models in (json.loads((new / 'machine.json').read_text())['models'], bootstrap.installed_beside(new)['models']):
                self.assertEqual(Path(models['second']['cache']).parents[-len(new.parents) - 1], new)
                self.assertNotIn(str(self.root) + os.sep, json.dumps(models))

    def tree(self):
        return self.machine(), {str(path) for path in (self.root / 'prepared').rglob('*') if path.is_file() and 'checked' not in path.name}

    def test_a_whole_model_is_deleted_and_can_be_installed_again(self):
        for default in (None, dict(model='second', lora='eight')):
            with self.subTest(default=default), mock.patch('freevideo_engine.other_installations.opened', return_value=[]):
                self.spec['default'] = default
                self.install('eight', 'four', 'sparse')
                earlier = self.root / 'prepared' / ('second-base-' + '0' * 16)      # another publication's
                other = self.root / 'prepared' / ('second-hand-' + '0' * 16)
                for folder in (earlier, other):
                    folder.mkdir()
                beside_install.remove_model(self.root, 'second', spec=self.spec)
                self.assertEqual(self.machine(), dict(cache=str(self.root / 'own'), models={'other': dict(cache='kept')}))
                self.assertEqual([path for path in (self.root / 'prepared').iterdir() if path.is_dir()], [other])
                self.assertEqual(beside_install.named(self.root, self.spec), {'other': dict(cache='kept')})
                beside_install.remove_model(self.root, 'second', spec=self.spec)            # there is none: nothing to do
                other.rmdir()
                self.assertFalse(self.look()['ready'])
                self.install('eight')
                self.assertEqual(len(self.fetched), len(FILES['base']) + 1)
                self.assertTrue(self.look('eight')['ready'])

    def test_a_stop_while_a_whole_model_is_deleted_leaves_no_half_of_it_named(self):
        self.enterContext(mock.patch('freevideo_engine.other_installations.opened', return_value=[]))
        remove = lambda: beside_install.remove_model(self.root, 'second', spec=self.spec)
        self.install('eight', 'sparse')
        before, real, renamed = self.tree(), Path.rename, []

        def held(path, to):             # the third folder is held by a program
            renamed.append(path.name)
            if len(renamed) == 3:
                raise PermissionError()
            return real(path, to)
        with mock.patch.object(Path, 'rename', held), self.assertRaises(beside_install.Stopped) as found:
            remove()
        self.assertEqual((found.exception.reason, self.tree(), renamed[0].startswith('second-base-')), ('in_use', before, True))
        with mock.patch.object(beside_install, '_forgotten', side_effect=OSError('full')), self.assertRaises(OSError):
            remove()
        self.assertEqual(self.tree(), before)
        # The process ends once the folders are aside: what machine.json names has no file any more, which no video takes.
        for folder in list((self.root / 'prepared').glob('second-*-????????????????')):
            folder.rename(folder.with_name(folder.name + '.removing'))
        with self.assertRaises(chosen_model.NotInstalled):
            chosen_model.choose(self.machine(), 'second')
        self.assertFalse(self.look()['ready'])
        remove()
        self.assertNotIn('second', self.machine()['models'])
        with mock.patch.object(beside_install, 'catalog', lambda: self.spec):
            beside_install.put_back(self.root)                  # the next start takes the rest
        # And once machine.json was written.
        self.install('eight')
        with mock.patch.object(beside_install.shutil, 'rmtree', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            remove()
        self.assertNotIn('second', self.machine()['models'])
        with mock.patch.object(beside_install, 'catalog', lambda: self.spec):
            beside_install.put_back(self.root)
        self.assertNotIn('second', self.machine()['models'])
        self.assertEqual([path for path in (self.root / 'prepared').iterdir() if path.is_dir()], [])

    def test_a_model_that_something_reads_is_not_deleted(self):
        opened = []
        self.enterContext(mock.patch('freevideo_engine.other_installations.opened', lambda: opened))
        self.install('eight')
        machine, base, before = self.machine(), self.at('base', 'cache'), self.tree()

        def refused(**more):
            seen = self.tree()
            with self.assertRaises(beside_install.Stopped) as found:
                beside_install.remove_model(self.root, 'second', spec=self.spec, **more)
            self.assertEqual((found.exception.reason, self.tree()), ('in_use', seen))
        with mock.patch.object(chosen_model, 'is_own', lambda machine, name=None: name == 'second'):
            refused()                                           # the installation's own
        for changed in (dict(cache=str(base)), dict(models=dict(machine['models'], other=dict(cache=str(base)))), dict(cache=None)):
            self.write(dict(machine, **changed))
            refused()
        self.write(machine)
        own = self.root / 'own'
        own.mkdir()
        shared = lambda folder: dict(version=2, whole=str(folder), change=dict(folder=str(own), file='c', sha256='2', bytes=1, written=1), files={'a': dict(sha256='1', bytes=1, written=1)})
        for text in (json.dumps(shared(base)), '{'):
            (own / 'shared.json').write_text(text)              # its weights are read from these files, or nobody can say
            refused()
        (own / 'shared.json').write_text(json.dumps(shared(self.root / 'elsewhere')))
        other = self.root / 'another'
        other.mkdir()
        (other / 'machine.json').write_text(json.dumps(dict(cache=str(base))))
        opened.append(str(other))
        refused()                                               # another installation uses them
        opened.clear()
        with runtime_lock(self.root / 'engine.lock', inherit=False):
            refused()                                           # a video is being made
        refused(let_go=lambda: False)
        refused(unused=lambda: False)
        self.assertEqual(self.tree(), before)
        beside_install.remove_model(self.root, 'second', spec=self.spec, let_go=lambda: True, unused=lambda: True)
        self.assertNotIn('second', self.machine()['models'])

    def test_what_an_earlier_version_downloads_again_where_only_the_second_model_is(self):
        from freevideo_engine import disk_space, prepared_model
        value = json.loads(prepared_model.CATALOG.read_text(encoding='utf-8'))
        known = value['variants']['int8_convrot']
        sizes = {'manifest.json': 7, 'blocks/00.safetensors': 1000, 'blocks/01.safetensors': 3000}
        known['files'] = [dict(file='%s/%s' % (known['cache_prefix'], name), bytes=size, sha256='0' * 64) for name, size in sizes.items()]
        short = self.root / 'prepared_models.json'
        short.write_text(json.dumps(value))
        cache = self.at('base', 'cache')
        spec = dict(self.spec, default=dict(model='second', lora='eight'), since='0.8.1')
        needs = lambda version, **more: prepared_model.fetched_by(self.root, version, **more)
        with mock.patch.object(prepared_model, 'CATALOG', short), mock.patch.object(beside_install, 'catalog', return_value=spec):
            original = Path(prepared_model.select((12, 0), self.root, scale_granularity='int8_convrot', variant='int8_convrot')['cache'])
            self.assertEqual(needs('0.8.0'), 0)                 # nothing installed
            for own in (original, self.root / 'elsewhere'):     # the model every version knows, or one of the person's own
                self.write(dict(root=str(self.root), cache=str(own), models={'second': dict(cache=str(cache))}))
                self.assertEqual(needs('0.8.0'), 0)
            self.write(dict(root=str(self.root), cache=str(cache), models={'second': dict(cache=str(cache))}))
            self.assertEqual([needs(version) for version in ('0.7.9', '0.8.0', None, '0.8.1', '0.9.0')], [4007, 4007, 4007, 0, 0])
            # An older program does not have the second model in its own list: it is told by that of the version in use.
            with mock.patch.object(beside_install, 'catalog', return_value=dict(self.spec, default=None, since=None, repo='')):
                self.assertEqual((needs('0.8.0'), needs('0.8.0', spec=spec), needs('0.8.1', spec=spec)), (0, 4007, 0))
            # What is there whole is left out; a file that was begun is not whole.
            (original / 'blocks').mkdir(parents=True)
            for name, there, left in (('blocks/01.safetensors', 3000, 1007), ('blocks/00.safetensors', 999, 1007),
                                      ('blocks/00.safetensors', 1000, 7), ('manifest.json', 7, 0)):
                (original / name).write_bytes(b'x' * there)
                self.assertEqual(needs('0.8.0'), left)
        with mock.patch.object(disk_space, 'free_bytes', return_value=5000):
            self.assertEqual(prepared_model.short_of(self.root, 4007), 0)
            self.assertEqual(prepared_model.short_of(self.root, 4007, 2000, self.root / 'updates'), 1007)
            with mock.patch.object(disk_space, 'disk_key', side_effect=str):        # the program goes to another disk
                self.assertEqual(prepared_model.short_of(self.root, 4007, 2000, self.root / 'updates'), 0)

    def test_an_earlier_version_reads_the_second_model_as_no_video_model_yet(self):
        from freevideo_engine import base_model, bootstrap, comfy_launcher_api
        self.install()
        known = json.loads(Path(bootstrap.__file__).with_name('dependencies.json').read_text(encoding='utf-8'))['models']['vdn_revision']
        with mock.patch.object(beside_install, 'catalog', return_value=self.spec):
            record = base_model.own_record(self.root, self.at('base', 'cache'))
            # What versions from before that model go by: no video model, and a revision that none of them reuses.
            self.assertEqual((record['video_model'], record['engine_only']), (False, True))
            self.assertNotIn(record['model_revision'], (known, None, ''))
            self.assertEqual(record['own_model'], 'second')
            for other in (self.root / 'elsewhere', self.root / 'prepared', None):
                self.assertEqual(base_model.own_record(self.root, other), {})
        # This version has a video model there; the image model alone or the engine alone has none.
        self.write(dict(record, ready=True, cache=str(self.at('base', 'cache'))))
        self.assertTrue(comfy_launcher_api.video_model_installed(self.root))
        from freevideo_engine.comfy_setup import Setup
        with mock.patch('freevideo_engine.launcher_settings.saved_model_libraries', return_value=[]), \
                mock.patch('freevideo_engine.bootstrap.first_download_bytes', return_value=5):
            self.assertIsNone(Setup.first_download_bytes(mock.Mock(_first_download=(None, 0., None)), self.root, record))   # nothing left to download
        for machine, none in ((record, False), (dict(video_model=False), True), (dict(video_model=False, engine_only=True), True), ({}, False)):
            self.assertEqual(base_model.none_installed(machine), none)

    def test_nothing_reads_the_record_of_the_video_model_past_its_one_place(self):
        # `video_model: False` alone also stands for an installation whose own weights are the second model.
        # A request, a video and their reports have a field of that name too: which model a video is made with. Those are read by
        # these names (`literal`: a workflow's node, `settings`: a card on the canvas, `video`: the shot a prompt card writes for); whatever else is asked for it counts as the record.
        videos = {'bridge', 'inputs', 'item', 'literal', 'model', 'report', 'request', 'result', 'said', 'settings', 'spec', 'state', 'summary', 'value', 'values', 'video', "row['spec']"}
        # A plugin's node says in a field of that name that it borrows the video model: read in the plugin files only, by these names.
        plugins = {'node', 'declared', 'keywords'}
        package, asks = Path(beside_install.__file__).parent, []
        for path in sorted(package.rglob('*.py')):
            for name in re.findall(r"""(row\['spec'\]|[\w)\]]+)(?:\.get\(['"]video_model['"]\)|\[['"]video_model['"]\])""", path.read_text(encoding='utf-8')):
                if name not in videos and not (name in plugins and path.name.startswith('plugin_')):
                    asks.append((path.name, name))
        self.assertEqual(asks, [('base_model.py', 'machine')])

    def test_only_a_first_installation_takes_the_usual_model_for_its_own(self):
        from freevideo_engine import model_manifest, prepared_model, variant_cleanup
        pick = lambda root, capability=(12, 0), **more: prepared_model.select(capability, root, scale_granularity='int8_convrot', **more)
        fresh = self.root / 'fresh'
        fresh.mkdir()
        self.spec['default'] = dict(model='second', lora='eight')
        cache = self.at('base', 'cache')
        with mock.patch.object(beside_install, 'catalog', return_value=self.spec):
            chosen = pick(fresh)
            self.assertEqual((chosen['variant'], chosen['repo'], chosen['revision']), ('second', 'owner/name', 'a' * 40))
            self.assertEqual(Path(chosen['cache']).relative_to(fresh), cache.relative_to(self.root))      # one folder for both ways
            rows = prepared_model.files(chosen)
            self.assertEqual({row['file'] for row in rows}, {'base/' + name for name in FILES['base']})
            self.assertEqual({row['repo'] for row in rows}, {'owner/name'})
            # An interrupted first installation goes on with it; any that has a model of its own keeps that.
            (fresh / 'machine.json').write_text(json.dumps(dict(ready=False)))
            self.assertEqual(pick(fresh)['variant'], 'second')
            # One that an earlier version began goes on with the model it has much of; a little of it is not worth that.
            begun = Path(pick(fresh, variant='int8_convrot')['directory']) / 'cache/blocks.safetensors.partial'
            begun.parent.mkdir(parents=True)
            for size, variant in ((10**8, 'second'), (5 * 10**9, None)):
                with begun.open('wb') as stream:
                    stream.truncate(size)
                self.assertEqual(pick(fresh).get('variant'), variant)
            ours = Path(pick(fresh, variant='second')['directory']) / 'more.partial'
            ours.parent.mkdir(parents=True)
            with ours.open('wb') as stream:
                stream.truncate(6 * 10**9)
            self.assertEqual(pick(fresh)['variant'], 'second')
            ours.unlink()
            begun.unlink()
            for own in ('elsewhere', pick(fresh, variant='int8_convrot')['cache'], prepared_model.select((12, 0), fresh, scale_granularity='per_tensor')['cache']):
                (fresh / 'machine.json').write_text(json.dumps(dict(cache=str(own))))
                self.assertNotIn('variant', pick(fresh))
            self.assertNotIn('variant', pick(self.root / 'mac', capability=None))
            self.assertNotIn('variant', prepared_model.select((12, 0), self.root / 'other', scale_granularity='per_tensor'))
            # Once taken it stays, whatever is the usual one later; a file of it that is gone comes back from its own place.
            self.install()
            self.write(dict(root=str(self.root), cache=str(cache)))
            self.spec['default'] = None
            self.assertEqual(pick(self.root)['variant'], 'second')
            self.at('base', 'cache/' + BLOCKS[0]).unlink()
            self.assertEqual([row['repo'] for row in model_manifest.incomplete(cache).values()], ['owner/name'])
            # Cleaning up after a move to another model leaves the one that was installed beside.
            catalog = prepared_model.catalog()
            with mock.patch.object(variant_cleanup, 'active_variant', return_value=('int8_convrot', self.root / 'own')), \
                    mock.patch.object(variant_cleanup, 'complete', return_value=True), \
                    mock.patch.object(variant_cleanup, 'retire', side_effect=AssertionError('retired')):
                self.assertEqual(variant_cleanup.scan(self.root, catalog)['retired'], [])
        with mock.patch.object(beside_install, 'catalog', return_value=dict(self.spec, repo='')):
            self.assertNotIn('second', prepared_model.catalog()['variants'])

    def test_the_usual_model_without_its_lora_makes_no_video(self):
        self.spec['default'] = dict(model='second', lora='eight')
        entry = self.install('eight')
        machine = dict(self.machine(), root=str(self.root))
        with mock.patch.object(beside_install, 'catalog', return_value=self.spec):
            self.assertEqual(chosen_model.usual(machine), ('second', 'eight'))
            self.assertEqual((chosen_model.usual(machine, own=True), chosen_model.is_own(machine)), (('', ''), False))
            self.assertEqual(chosen_model.usual(dict(machine, cache=entry['cache']), own=True), ('second', 'eight'))
            Path(entry['loras']['eight']['change']).unlink()
            self.write(machine)
            self.assertEqual(chosen_model.usual(machine), ('', ''))         # the installation's own model makes it
            machine['cache'] = entry['cache']
            self.write(machine)
            self.assertTrue(chosen_model.is_own(machine) and chosen_model.is_own(machine, 'second'))
            for own in (False, True):       # it has no other weights to fall back to
                with self.assertRaises(chosen_model.NotInstalled):
                    chosen_model.usual(machine, own)

    def test_a_second_pass_count_is_checked_as_the_catalogue_is_read_and_kept_in_the_record(self):
        lora = self.spec['models']['second']['packages']['eight']['lora']
        def read():
            with mock.patch.object(Path, 'read_text', return_value=json.dumps(self.spec)):
                return beside_install.catalog()
        self.assertNotIn('refine_steps', self.install('eight')['loras']['eight'])       # one that names none is as it was
        self.assertEqual(read(), self.spec)
        lora['refine_steps'] = 1
        self.assertEqual(read(), self.spec)
        entry = self.install('eight')
        self.assertEqual((entry['loras']['eight']['refine_steps'], chosen_model.second_pass(self.machine(), 'second', 'eight')), (1, 1))
        self.assertEqual(beside_install.instead(self.spec, 'second', 'four'), [])       # no LoRA for the usual 8 + 3 steps
        for count, steps in ((0, 8), (8, 8), (4, 4), ('1', 8), (True, 8)):
            lora.update(refine_steps=count, steps=steps)
            with self.subTest(count=count), self.assertRaisesRegex(ValueError, 'second/eight: The second-pass step count'):
                read()

    def test_an_update_that_cannot_fetch_the_usual_lora_goes_on_with_the_one_that_is_here(self):
        import contextlib
        import io
        packages = self.spec['models']['second']['packages']
        entry = self.install('four')
        self.write(dict(self.machine(), root=str(self.root), cache=entry['cache']))
        self.spec['default'] = dict(model='second', lora='eight')       # a later version's: not on this computer
        run = ['--root', str(self.root), 'second', 'eight']

        def update(*more):
            said = io.StringIO()
            with contextlib.redirect_stdout(said), mock.patch.object(beside_install, 'install', side_effect=beside_install.Stopped('offline')):
                try:
                    beside_install.main([*run, *more])
                    code = 0
                except SystemExit as error:
                    code = error.code
            return code, json.loads(said.getvalue().splitlines()[-1])
        for steps, here in ((8, True), (4, False)):         # one for another count makes no usual video
            packages['four']['lora']['steps'] = steps
            with self.subTest(steps=steps), mock.patch.object(beside_install, 'catalog', return_value=self.spec):
                self.assertEqual(update(), (1, dict(stopped='offline')))        # asked for by a person: it says so
                self.assertEqual(update('--or-earlier'), (0, dict(stopped='offline', kept='four')) if here else (1, dict(stopped='offline')))
                if here:
                    self.assertEqual(chosen_model.usual(self.machine(), own=True), ('second', 'four'))
                    self.assertEqual(chosen_model.usual(dict(self.machine(), cache=str(self.root / 'own'))), ('', ''))
                else:
                    with self.assertRaises(chosen_model.NotInstalled):
                        chosen_model.usual(self.machine(), own=True)
        packages['four']['lora']['steps'] = 8
        Path(entry['loras']['four']['change']).unlink()
        with mock.patch.object(beside_install, 'catalog', return_value=self.spec):
            self.assertEqual(update('--or-earlier'), (1, dict(stopped='offline')))      # not whole: nothing here would do

    def test_what_was_fetched_of_a_file_needs_no_room_again(self):
        path = self.at('base', 'cache/' + BLOCKS[0])
        path.parent.mkdir(parents=True)
        whole = self.look()['download_bytes']
        path.with_name(path.name + '.partial').write_bytes(b'weig')
        self.assertEqual(self.look()['download_bytes'], whole - 4)

    def test_the_catalog_lists_each_file_once_and_what_the_record_names(self):
        spec = dict(beside_install.catalog(), repo='owner/name', revision='b' * 40)
        self.assertEqual(bool(beside_install.catalog()['repo']), bool(spec['since']))       # the two are filled in together
        if spec['default']:
            self.assertIn('lora', spec['models'][spec['default']['model']]['packages'][spec['default']['lora']])
        for name, model in spec['models'].items():
            for package, row in model['packages'].items():
                with self.subTest(name, package=package):
                    files = {each['file']: each for each in row['files']}
                    self.assertEqual(len(files), len(row['files']))
                    for file, each in files.items():
                        self.assertFalse(PurePosixPath(file).is_absolute() or '..' in file or '\\' in file or ':' in file, file)
                        self.assertRegex(each['sha256'], '^[0-9a-f]{64}$')
                        self.assertGreater(each['bytes'], 0)
                    self.assertLessEqual({'LICENSE', 'NOTICE', 'README.md'}, set(files))
                    kinds = [kind for kind in ('lora', 'sparse', 'upgrade') if row.get(kind)]
                    self.assertEqual(len(kinds), package != 'base')
                    for kind in kinds:
                        self.assertIn(row[kind].get('change') or row[kind]['settings'], files)
            base = {each['file'] for each in model['packages']['base']['files']}
            self.assertIn(model['cache'] + '/manifest.json', base)
            chosen_model.choose(dict(models={}), '')
            # A table is in the base or fetched on demand, never both; each names the weights it belongs to.
            for table in model['tables']['sets']:
                self.assertFalse(any(table['directory'] in file for file in base))
                self.assertEqual([each['index'] for each in table['files']], list(range(50)))

    def test_what_a_request_or_a_first_installation_fetches_has_the_copy_on_modelscope_too(self):
        from freevideo_engine import network, prepared_model
        there = 'https://modelscope.cn/models/our/copy/resolve/' + 'c' * 40
        shipped = beside_install.catalog().get('modelscope')
        self.assertEqual(bool(shipped), bool(beside_install.catalog().get('repo')))       # published in both places at once
        self.assertTrue(shipped is None or beside_install.copied(dict(modelscope=shipped)))      # an address the two below cannot read
        for modelscope, count in ((there, 1), (None, 0)):
            spec = dict(beside_install.catalog(), repo='owner/name', revision='b' * 40, modelscope=modelscope)
            with self.subTest(modelscope), mock.patch.object(beside_install, 'catalog', return_value=spec):
                table = next(table for table in sampling_assets.tables() if table['download']['repo'] == 'owner/name')
                row = sampling_assets.mirrored(table['download'], table['files'][0])
                base = next(row for row in prepared_model.catalog()['variants']['h3']['files'] if row['file'].endswith('manifest.json'))
                plan = dict(sources={'vdn-models': [dict(id='modelscope'), dict(id='official')], 'models': [dict(id='official')]})
                for each in (row, dict(base, repo='owner/name', revision='b' * 40)):
                    urls = dict(network.model_urls(plan, each, {}))
                    self.assertEqual(sorted(urls), ['modelscope', 'official'][1 - count:], each['file'])
                    if count:
                        self.assertEqual(parse_qs(urlparse(urls['modelscope']).query), dict(Revision=['c' * 40], FilePath=[each['file']]))
                        self.assertIn('/our/copy/', urls['modelscope'])

    def test_a_table_few_requests_use_is_fetched_by_the_request_that_needs_it(self):
        spec = dict(beside_install.catalog(), repo='owner/name', revision='b' * 40, modelscope=None)
        with mock.patch.object(beside_install, 'catalog', return_value=spec):
            tables = [table for table in sampling_assets.tables() if table['download']['repo'] == 'owner/name']
        self.assertEqual(len(tables), sum(len(model['tables']['sets']) for model in spec['models'].values()))
        for table in tables:
            self.assertFalse(sampling_assets.required(table) or sampling_assets.preset(table))
            row = sampling_assets.mirrored(table['download'], table['files'][0])
            self.assertEqual(row, dict(repo='owner/name', revision='b' * 40, file='base/cache/' + table['files'][0]['file']))
        weights = tables[0]['identity']['weights']
        with mock.patch('freevideo_engine.adaln_assets.weight_identity', return_value=weights):
            # The usual eight steps came with the base; an acceleration LoRA with time shifts of its own samples other times.
            for found, sampling in ((1, dict(base_steps=20)), (1, dict(base_steps=20, shifts=[12., 3.])), (0, dict(base_steps=8, shifts=[6., 3.])),
                                    (1, dict(base_steps=8, shifts=[12., 2.])), (1, dict(base_steps=4, shifts=[6., 3.])), (0, dict(base_steps=6, shifts=[6., 3.])), (0, dict(base_steps=20, shifts=[6., 3.])), (0, dict(base_steps=20, shifts=[12., 2.]))):
                self.assertEqual(len(sampling_assets.select({}, sampling, 't2va', tables)[1]), found, sampling)
        # One whose whole training is another has tables of its own, for the noise levels it names; they are nobody else's.
        lora = spec['models']['h3']['packages']['fasth3-8step']['lora']
        own, = {table['identity']['weights'] for table in tables if table.get('package') == 'fasth3-8step'}
        self.assertNotEqual(own, weights)
        asked = dict(base_steps=8, shifts=[*map(float, lora['shifts'])], points=[*map(float, lora['points'])], modulation='a' * 64)
        with mock.patch('freevideo_engine.weight_delta.tables_manifest', side_effect=lambda manifest, sampling: sampling.get('modulation')), \
                mock.patch('freevideo_engine.adaln_assets.weight_identity', side_effect=lambda modulation: own if modulation else weights):
            for task in ('t2va', 'i2va', 'fl2va', 'ref2va_audio', 'ref2va_av'):
                for found, sampling in ((1, asked), (0, dict(asked, modulation=None)), (0, dict(asked, points=[1., .9, *asked['points'][2:]])),
                                        (0, dict(asked, shifts=[12., 3.]))):
                    self.assertEqual(len(sampling_assets.select({}, sampling, task, tables)[1]), found, (task, sampling))
        self.assertNotIn((8, (10, 3)), accel_known.tables())
        self.assertEqual(chosen_model.shifts(['--cache', 'x', '--shifts', '6', '3', '--renoise', 'first']), dict(shifts=[6., 3.]))
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / 'change.safetensors'
            head = json.dumps({'__metadata__': dict(modulation='a' * 64)}).encode()
            file.write_bytes(len(head).to_bytes(8, 'little') + head)
            self.assertEqual(chosen_model.shifts(['--weight-delta', str(file), 'b' * 64, '--shifts', '10', '3', '--step-points', '1,0.5,0']),
                             dict(shifts=[10., 3.], points=[1., .5, 0.], modulation='a' * 64))
            self.assertEqual(chosen_model.shifts(['--weight-delta', str(file) + '.gone', 'b' * 64]), {})
        self.assertEqual(chosen_model.shifts(['--cache', 'x']), {})
        self.assertFalse([table for table in sampling_assets.tables() if not table['download']['repo']])


if __name__ == '__main__':
    unittest.main()
