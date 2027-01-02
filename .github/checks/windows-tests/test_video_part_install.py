"""A video model of its own: its files fetched, put together from slices, its program unpacked, and all of it deleted again."""
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from freevideo_engine import component_licenses, disk_space, model_downloader, model_providers, model_reuse, model_shelf, network, video_models, video_part, video_part_pack as pack
from freevideo_engine.beside_install import SMALL_RESERVE, Stopped
from freevideo_engine.locking import runtime_lock
from freevideo_engine.model_store import ModelError, Paused, Store
from freevideo_engine.video_part_setup import go_back, not_refused, program_row, settled

ROOT = Path(__file__).resolve().parents[1]
sha = lambda data: hashlib.sha256(data).hexdigest()
WEIGHTS = bytes(range(256)) * 40
CUTS = (4096, 4096, 2048)
SLICES = ['weights.bin.part-%02d' % number for number in (1, 2, 3)]


def archive(files, kind=tarfile.REGTYPE):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as packed:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size, info.type = len(body), kind
            if kind == tarfile.SYMTYPE:
                info.size, info.linkname = 0, '/etc/passwd'
            packed.addfile(info, io.BytesIO(body))
    return data.getvalue()


class Site:
    """What the model's repositories hold, and what was asked of them."""

    def __init__(self, program=None, version='1'):
        self.asked, self.breaks = [], {}
        program = program or archive({'serve.py': b'print(1)\n', 'LICENSE': b'the agreement', 'magi2/model.py': b'x = 1\n'})
        slices, at = [], 0
        for number, size in enumerate(CUTS, 1):
            slices.append(dict(file='weights.bin.part-%02d' % number, bytes=size, sha256=sha(WEIGHTS[at:at + size])))
            at += size
        self.spec = dict(version=version, weights='weights', program='program.tar.gz', command=['{python}', '-B', '{program}/serve.py', '--models', '{weights}'],
                         files=[dict(file='program.tar.gz', bytes=len(program), sha256=sha(program)), dict(file='small.bin', bytes=5, sha256=sha(b'small')),
                                dict(file='weights.bin', bytes=len(WEIGHTS), sha256=sha(WEIGHTS), slices=slices)])
        self.holds = {'program.tar.gz': program, 'small.bin': b'small',
                      **{one['file']: WEIGHTS[sum(CUTS[:n]):sum(CUTS[:n + 1])] for n, one in enumerate(slices)}}

    def fetch(self, plan, row, path, progress, check):
        self.asked.append(row['file'])
        data = self.holds[row['file']]
        if row['file'] in self.breaks:
            path.with_name(path.name + '.partial').write_bytes(data[:self.breaks[row['file']]])
            raise ConnectionError('gone')
        if sha(data) != row['sha256']:
            raise ValueError('not the published file')
        progress(len(data), len(data), 1)
        path.with_name(path.name + '.partial').unlink(missing_ok=True)
        path.write_bytes(data)


def program_name(site):
    return 'program-' + program_row(site.spec)['sha256'][:12]


class InstallTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.base, self.model = Path(folder.name) / 'Free Video 中文', Path(folder.name) / 'models', video_models.row('magi-2')
        self.root.mkdir()
        (self.root / 'machine.json').write_text('{"device_backend": "cuda", "comfy_python": "/env/python"}')
        self.weights, self.home = video_models.weights(self.base, self.model), video_models.folder(self.root, self.model)
        self.site, self.fixed = Site(), False        # fixed: the model has the files of the made-up repository
        for one in (patch.object(model_reuse, 'bring_in', lambda rows, check=None, **more: set()),
                    patch('freevideo_engine.comfy_bridge.engine_model_root', lambda *_, **__: self.base),
                    patch.object(pack, 'catalogue', lambda part, real=pack.catalogue: self.site.spec if part == 'magi-2' and self.fixed else real(part)),
                    patch('freevideo_engine.image_gen.image_pack._download_plan', lambda root: {})):
            one.start()
            self.addCleanup(one.stop)

    def pack(self, site=None):
        site = site or self.site
        return pack.PartPack(self.base, self.root, self.model, site.spec, site.fetch)

    def install(self, site=None, progress=lambda done, total: None, check=lambda: None):
        self.pack(site).run('magi-2', progress, check)

    def look(self, site=None):
        return self.pack(site).rows()[0]

    def whole(self):
        """The slices are left as they were fetched: putting them together would write all of it once more."""
        self.assertEqual(b''.join((self.weights / name).read_bytes() for name in SLICES), WEIGHTS)

    def version(self):
        return video_models.part(self.root, self.model)['version']

    def test_the_files_are_whole_and_the_model_says_that_it_is_here(self):
        self.assertFalse(self.look()['ready'])
        self.assertFalse(video_models.installed(self.root, self.model))
        told = []
        self.install(progress=lambda done, total: told.append((done, total)))
        self.whole()
        self.assertEqual(sorted(path.name for path in self.weights.iterdir()), ['program.tar.gz', 'small.bin', *SLICES, pack.RECEIPT])
        said = json.loads((self.home / 'part.json').read_text())
        self.assertEqual([name for name, _ in said.pop('files')], ['program.tar.gz', 'small.bin', *SLICES])
        self.assertEqual(said, dict(version='1', weights='weights', command=['{python}', '-B', program_name(self.site) + '/serve.py', '--models', '{weights}']))
        self.assertEqual((self.home / program_name(self.site) / 'magi2/model.py').read_bytes(), b'x = 1\n')
        row = self.look()
        self.assertEqual((told[-1], row['have_bytes'], row['ready']), ((row['bytes'],) * 2, row['bytes'], True))
        self.assertEqual([done for done, _ in told], sorted(done for done, _ in told))
        self.site.asked.clear()
        self.install()
        self.assertEqual(self.site.asked, [])

    def test_its_command_runs_with_the_python_of_the_installation(self):
        self.install()
        program = self.home / program_name(self.site) / 'serve.py'
        first = str(Path(video_part.__file__).with_name('video_part_start.py'))
        for windows, before in ((False, []), (True, [first])):        # on Windows something goes before the program
            with self.subTest(windows=windows), patch.object(video_part, 'is_windows', lambda: windows), \
                    patch('freevideo_engine.comfy_bridge.engine_model_root', lambda *args, **more: self.base):
                words, folder, environment = video_part._command(self.model, self.root, dict(comfy_python='/env/python'), dict(PYTHONPATH='/engine', PATH='/bin'))
                self.assertEqual((words, folder), (['/env/python', '-B', *before, str(program), '--models', str(self.weights)], self.home))
                self.assertEqual(environment, dict(PATH='/bin', FREEVIDEO_PART_WEIGHTS=str(self.weights), FREEVIDEO_ROOM=str(Path(video_part.__file__).with_name('room'))))

    def test_a_download_that_ended_goes_on_with_the_slice_it_was_at(self):
        self.site.breaks['weights.bin.part-02'] = 1000
        with self.assertRaises(ConnectionError):
            self.install()
        have = self.look()
        self.assertFalse(have['ready'])
        self.assertEqual(have['bytes'] - have['have_bytes'], len(WEIGHTS) - CUTS[0] - 1000)
        self.site.breaks.clear()
        self.site.asked.clear()
        self.install()
        self.assertEqual(self.site.asked, SLICES[1:])
        self.whole()

    def test_a_damaged_slice_is_the_only_one_that_is_fetched_again(self):
        self.install()
        (self.weights / SLICES[1]).write_bytes(bytes(CUTS[1]))
        self.assertFalse(self.look()['ready'])
        self.site.asked.clear()
        self.install()
        self.assertEqual(self.site.asked, SLICES[1:2])
        self.whole()
        self.assertEqual(list(self.weights.glob('*.rejected-*')), [])

    def test_a_whole_file_of_the_person_takes_the_place_of_the_slices(self):
        self.site.breaks[SLICES[1]] = 1000
        with self.assertRaises(ConnectionError):
            self.install()
        self.site.asked.clear()
        (self.weights / 'weights.bin').write_bytes(WEIGHTS)
        self.install()
        self.assertEqual(self.site.asked, [])
        self.assertTrue(self.look()['ready'])
        self.assertEqual([path.name for path in self.weights.glob('weights.bin*')], ['weights.bin'])

    def test_a_file_of_the_person_that_is_another_one_is_set_aside_and_never_deleted(self):
        # Not left under the name, where the program would read it.
        self.weights.mkdir(parents=True, exist_ok=True)
        for name, body in (('weights.bin', WEIGHTS), ('small.bin', b'small')):
            wrong = [bytes(len(body)), b'converted']
            for one in wrong:
                (self.weights / name).write_bytes(one)
                self.install()
                self.assertTrue(self.look()['ready'])
                self.whole()
            self.assertEqual({path.read_bytes() for path in self.weights.glob(name + '.set-aside-*')}, set(wrong))
        self.assertFalse((self.weights / 'weights.bin').exists())
        self.assertEqual((self.weights / 'small.bin').read_bytes(), b'small')
        self.pack().remove('magi-2')
        self.assertEqual(len(list(self.weights.iterdir())), 4)

    def test_the_room_is_that_of_the_files(self):
        need = self.look()['bytes'] + SMALL_RESERVE
        with patch.object(disk_space, 'free_bytes', lambda path: need - 1), self.assertRaises(Stopped) as raised:
            self.install()
        self.assertEqual((raised.exception.reason, self.site.asked, raised.exception.details['needed_bytes']), ('disk_space', [], need))
        with patch.object(disk_space, 'free_bytes', lambda path: need):
            self.install()

    def test_a_disk_without_room_is_said_with_what_it_needs_and_has(self):
        provider = self.pack()
        need, store = provider.rows()[0]['bytes'] + SMALL_RESERVE, Store(self.root, [provider])
        listed = lambda: next(row for row in video_models.listed(self.root, store.table()['models'])['models'] if row['id'] == 'magi-2')
        self.assertNotIn('short', listed())
        store.act('magi-2', 'install')
        with patch.object(disk_space, 'free_bytes', lambda path: 7), contextlib.redirect_stderr(io.StringIO()):
            model_downloader.run_one(store, store.claim())
        self.assertEqual((listed()['state'], listed()['reason'], listed()['short']), ('failed', 'disk_space', dict(need=need, free=7)))
        store.act('magi-2', 'install')              # tried again: nothing of the last time is left
        self.assertNotIn('short', listed())
        store.claim()
        store.finish('magi-2', 'failed', 'offline', dict(need=need, free=7))
        self.assertNotIn('short', listed())

    def test_a_newer_version_fetches_what_changed_and_the_earlier_one_stays_until_then(self):
        self.install()
        newer = Site(archive({'serve.py': b'print(2)\n'}), version='2')
        newer.breaks['program.tar.gz'] = 3
        with self.assertRaises(ConnectionError):
            self.install(newer)
        self.assertEqual(self.version(), '1')
        self.assertFalse(self.look(newer)['ready'])
        newer.breaks.clear()
        newer.asked.clear()
        self.install(newer)
        self.assertEqual((newer.asked, self.version()), (['program.tar.gz'], '2'))
        self.assertEqual(self.programs(), {program_name(self.site), program_name(newer)})
        settled(self.root, self.model)              # the new one has made a video
        self.assertEqual(self.programs(), {program_name(newer)})
        self.assertEqual(list(self.weights.glob('program.tar.gz.*')), [])       # the earlier one was fetched here: it goes

    def programs(self):
        return {path.name for path in self.home.iterdir() if path.is_dir()}

    def bring(self, site, **more):
        pack._missed.clear()
        self.fixed = True
        return pack.bring_program(self.root, self.model, pack=self.pack(site), **more)

    def test_the_program_of_an_update_comes_when_a_video_is_wanted(self):
        # After an update the model is there as before, with the program from before: nothing else would ever fetch the newer one.
        self.install()
        newer = Site(archive({'serve.py': b'print(2)\n'}), version='2')
        self.assertTrue(video_models.installed(self.root, self.model))
        self.assertTrue(self.bring(newer))
        self.assertEqual((newer.asked, self.version(), self.look(newer)['ready']), (['program.tar.gz'], '2', True))
        self.whole()
        self.assertFalse(self.bring(newer))             # it is set up: nothing is asked
        self.assertEqual(newer.asked, ['program.tar.gz'])

    def test_without_it_the_video_is_made_with_the_program_from_before(self):
        self.install()
        newer, before = Site(archive({'serve.py': b'print(2)\n'}), version='2'), video_models.part(self.root, self.model)
        newer.breaks['program.tar.gz'] = 3
        self.assertFalse(self.bring(newer))
        self.assertFalse(pack.bring_program(self.root, self.model, pack=self.pack(newer)))      # not once more for each video
        self.assertEqual((newer.asked, video_models.part(self.root, self.model)), (['program.tar.gz'], before))
        self.assertTrue(video_models.installed(self.root, self.model))
        hangs, go = Site(archive({'serve.py': b'print(2)\n'}), version='2'), threading.Event()
        self.addCleanup(go.set)
        hangs.fetch = lambda *_: go.wait(20)
        began = time.monotonic()
        self.assertFalse(self.bring(hangs, seconds=.3))
        self.assertFalse(self.bring(hangs, stopped=lambda: True))
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(video_models.part(self.root, self.model), before)
        self.assertTrue(video_models.installed(self.root, self.model))

    def test_a_program_that_is_not_the_published_one_is_not_used(self):
        self.install()
        newer, before = Site(archive({'serve.py': b'print(2)\n'}), version='2'), video_models.part(self.root, self.model)
        newer.holds['program.tar.gz'] = archive({'serve.py': b'print(4)\n'})
        self.assertFalse(self.bring(newer))
        self.assertEqual((video_models.part(self.root, self.model), self.programs()), (before, {program_name(self.site)}))
        self.assertTrue(video_models.installed(self.root, self.model))

    def test_one_that_comes_slowly_goes_on_for_the_next_video(self):
        self.install()
        newer, parts = Site(archive({'serve.py': b'print(2)\n'}), version='2'), []

        def slowly(plan, row, path, progress, check):
            parts.append(1)
            for done in range(1, 200):
                time.sleep(.05)
                progress(done, row['bytes'], 1)         # which looks whether it is to go on
        newer.fetch = slowly
        self.assertFalse(self.bring(newer, seconds=.4))
        for one in threading.enumerate():
            if one.name == 'freevideo-part-program':
                one.join(5)
        self.assertFalse(pack.bring_program(self.root, self.model, pack=self.pack(newer), seconds=.4))
        self.assertEqual(len(parts), 2)
        with patch.object(pack, 'STILL_SECONDS', .2):           # and one from which nothing comes is let go sooner
            newer.fetch, began = lambda *_: time.sleep(3), time.monotonic()
            self.assertFalse(self.bring(newer))
            self.assertLess(time.monotonic() - began, 2)
        for one in threading.enumerate():           # it still holds the lock: Windows cannot take the folder away meanwhile
            if one.name == 'freevideo-part-program':
                one.join(5)

    def test_one_that_does_not_start_gives_way_to_the_one_before(self):
        self.install()
        newer, before = Site(archive({'serve.py': b'print(2)\n'}), version='2'), video_models.part(self.root, self.model)
        self.assertFalse(go_back(self.root, self.model))
        self.assertTrue(self.bring(newer))
        self.assertTrue(go_back(self.root, self.model))
        self.assertEqual(video_models.part(self.root, self.model), dict(before, refused='2'))
        self.assertTrue(video_models.installed(self.root, self.model))
        self.assertFalse(self.bring(newer))             # not this one again
        self.assertFalse(go_back(self.root, self.model))
        last = Site(archive({'serve.py': b'print(3)\n'}), version='3')
        self.assertTrue(self.bring(last))
        self.assertEqual((self.version(), self.programs()), ('3', {program_name(self.site), program_name(last)}))
        self.assertTrue(go_back(self.root, self.model))
        not_refused(self.root, self.model)              # the one before did not start either
        self.assertEqual(video_models.part(self.root, self.model), before)
        self.assertTrue(self.bring(last))

    def test_only_the_program_is_fetched_without_being_asked_for(self):
        self.install()
        newer = Site(archive({'serve.py': b'print(2)\n'}), version='2')
        next(row for row in newer.spec['files'] if row['file'] == 'small.bin').update(sha256=sha(b'other'))
        newer.holds['small.bin'] = b'other'
        self.assertFalse(self.bring(newer))
        newer = Site(archive({'serve.py': b'print(2)\n'}), version='2')
        with patch.object(pack, 'PROGRAM_BYTES', 10):
            self.assertFalse(self.bring(newer))
        self.assertEqual((newer.asked, self.version()), ([], '1'))
        self.pack().remove('magi-2')
        self.assertFalse(self.bring(newer))             # and nothing where the model is not installed
        self.assertEqual(newer.asked, [])

    def test_a_newer_version_leaves_the_program_a_video_is_made_with(self):
        self.install()
        newer = Site(archive({'serve.py': b'print(2)\n'}), version='2')
        with runtime_lock(self.root / 'engine.lock', inherit=False):
            self.install(newer)
        self.assertEqual(self.version(), '2')
        self.assertEqual({path.name for path in self.home.iterdir() if path.is_dir()}, {program_name(self.site), program_name(newer)})
        last = Site(archive({'serve.py': b'print(3)\n'}), version='3')
        self.install(last)          # the second never made a video: the first is the one to go back to
        self.assertEqual(self.programs(), {program_name(self.site), program_name(last)})
        with runtime_lock(self.root / 'engine.lock', inherit=False):
            settled(self.root, self.model)
        self.assertEqual(self.programs(), {program_name(self.site), program_name(last)})
        self.assertNotIn('before', video_models.part(self.root, self.model))

    def test_files_that_were_deleted_or_left_in_another_folder_are_offered_again(self):
        self.install()
        state = lambda: next(one for one in video_models.listed(self.root)['models'] if one['id'] == 'magi-2')['state']
        self.assertEqual(state(), 'ready')
        with patch('freevideo_engine.comfy_bridge.engine_model_root', lambda *_, **__: self.base / 'elsewhere'):
            self.assertEqual(state(), 'missing')
        (self.weights / SLICES[1]).unlink()
        self.assertEqual((state(), self.look()['ready']), ('missing', False))
        self.site.asked.clear()
        self.install()
        self.assertEqual((self.site.asked, state()), ([SLICES[1]], 'ready'))

    def test_a_program_that_was_deleted_is_set_up_again_without_a_download(self):
        self.install()
        for gone in (self.home / program_name(self.site) / 'serve.py', self.home / program_name(self.site)):
            shutil.rmtree(gone) if gone.is_dir() else gone.unlink()
            self.assertFalse(video_models.installed(self.root, self.model) or self.look()['ready'])
            self.site.asked.clear()
            self.install()
            self.assertEqual((self.site.asked, self.look()['ready']), ([], True))
            self.assertTrue((self.home / program_name(self.site) / 'magi2/model.py').is_file())

    def test_an_archive_with_anything_but_plain_files_below_its_folder_is_refused(self):
        for files, kind in (({'../out.py': b'x'}, tarfile.REGTYPE), ({'/out.py': b'x'}, tarfile.REGTYPE), ({'C:/out.py': b'x'}, tarfile.REGTYPE),
                            ({'a\\..\\out.py': b'x'}, tarfile.REGTYPE), ({'link': b''}, tarfile.SYMTYPE)):
            with self.subTest(files), self.assertRaises(Stopped) as raised:
                self.install(Site(archive(files, kind)))
            self.assertEqual(raised.exception.reason, 'integrity_failed')
            self.assertFalse((self.home / 'part.json').exists())

    def test_deleting_takes_what_was_begun_and_leaves_what_is_not_ours(self):
        self.site.breaks['weights.bin.part-03'] = 100
        with self.assertRaises(ConnectionError):
            self.install()
        (self.weights / 'my own.safetensors').write_bytes(b'mine')
        self.pack().remove('magi-2')
        self.assertEqual([path.name for path in self.weights.iterdir()], ['my own.safetensors'])

    def test_nothing_is_deleted_while_a_video_is_made(self):
        self.install()
        with runtime_lock(self.root / 'engine.lock', inherit=False), self.assertRaises(ModelError) as raised:
            self.pack().remove('magi-2')
        self.assertEqual(raised.exception.args[0], 'in_use')
        self.assertTrue(self.look()['ready'])

    def refused(self, name, word, times):
        """`os.<name>` as Windows refuses it, so many times, for a path with this word in it."""
        real, left = getattr(os, name), [times]

        def refuse(source, *more, **also):
            if word in str(source) and left[0]:
                left[0] -= 1
                raise PermissionError(13, 'held')
            return real(source, *more, **also)
        return (patch('freevideo_engine.shared_file.windows', return_value=True), patch.object(os, name, refuse),
                patch('freevideo_engine.shared_file.time.sleep'))

    def test_a_scanner_that_reads_the_unpacked_program_does_not_end_the_installation(self):
        with contextlib.ExitStack() as held:
            for one in self.refused('replace', '.making', 3):
                held.enter_context(one)
            self.install()
        self.assertTrue(self.look()['ready'])
        self.assertEqual([path.name for path in self.home.iterdir() if path.is_dir()], [program_name(self.site)])

    def test_all_of_it_stays_while_a_program_holds_one_file(self):
        self.install()
        before = sorted(path.name for path in self.weights.iterdir())
        with contextlib.ExitStack() as held:
            for one in self.refused('rename', SLICES[1], 1000):
                held.enter_context(one)
            with self.assertRaises(ModelError) as raised:
                self.pack().remove('magi-2')
        self.assertEqual((raised.exception.args[0], self.look()['ready']), ('in_use', True))
        self.assertEqual(sorted(path.name for path in self.weights.iterdir()), before)
        self.pack().remove('magi-2')
        self.assertEqual((self.weights.exists(), self.home.exists()), (False, False))

    def test_nothing_is_deleted_while_it_is_fetched(self):
        def check():
            if not said and SLICES[0] in self.site.asked:
                with self.assertRaises(ModelError) as raised:
                    self.pack().remove('magi-2')
                said.append(raised.exception.args[0])
        said = []
        self.install(check=check)
        self.assertEqual(said, ['in_use'])
        self.whole()

    def test_an_update_of_the_program_is_not_held_up_by_the_download(self):
        def check():
            with runtime_lock(self.root / 'setup.lock', inherit=False):
                pass
        self.install(check=check)

    def test_a_file_the_person_has_is_not_fetched(self):
        def bring_in(rows, check=None, **more):
            row = next(row for row in rows if row['file'] == 'weights.bin')
            Path(row['target']).write_bytes(WEIGHTS)
            return {'weights.bin'}
        for row in self.site.spec['files']:
            row.update(repo='Some/Model', revision='a' * 40)
        with patch.object(model_reuse, 'bring_in', bring_in):
            self.install()
        self.assertEqual(self.site.asked, ['program.tar.gz', 'small.bin'])
        self.assertTrue(self.look()['ready'])

    def test_the_queue_pauses_and_deletes_it(self):
        provider = self.pack()
        store = Store(self.root, [provider])

        def check():
            if 'weights.bin.part-01' in self.site.asked:
                raise Paused()
        with self.assertRaises(Paused):
            provider.run('magi-2', lambda *told: None, check)
        provider.run('magi-2', lambda *told: None, lambda: None)
        self.assertEqual(store.table()['models'][0]['state'], 'ready')
        store.act('magi-2', 'delete')
        self.assertEqual(store.table()['models'][0]['state'], 'absent')
        self.assertFalse(self.home.exists() or self.weights.exists())

    def test_the_list_of_model_files_names_it_with_what_it_takes(self):
        self.install()
        with patch.object(model_providers, 'video_part_providers', lambda base, root: [self.pack()]), patch.object(model_shelf, '_levels', lambda root: ([], {})):
            row = next(row for row in model_shelf._packs(self.root, model_shelf._Seen()) if row['id'] == 'magi-2')
            self.assertEqual((row['name'], row['kind']), ('MAGI-2', 'part'))
            self.assertGreaterEqual(row['bytes'], self.look()['bytes'])
            self.assertIs(row['now'], False)
            with patch.object(video_models, 'chosen', lambda root: 'magi-2'):       # the one videos are made with now
                self.assertIs(next(row for row in model_shelf._packs(self.root, model_shelf._Seen()) if row['id'] == 'magi-2')['now'], True)
            model_shelf._pack(self.root, 'magi-2')
        self.assertFalse(self.home.exists() or self.weights.exists())


class CatalogTests(unittest.TestCase):
    def catalogues(self):
        for model in video_models.ROWS:
            path = ROOT / 'freevideo_engine/video_parts' / ((model['part'] or '') + '.json')
            if path.is_file():
                yield model['part'], json.loads(path.read_text(encoding='utf-8'))

    def test_every_file_is_named_once_and_its_slices_are_all_of_it(self):
        for part, value in self.catalogues():
            names = [one['file'] for row in value['files'] for one in (row, *row.get('slices', ()))]
            self.assertEqual(len(set(names)), len(names))
            self.assertIn(value['program'], names)
            for row in value['files']:
                self.assertLessEqual(max([piece['bytes'] for piece in row.get('slices', ())] or [row['bytes']]), 20 * 10**9, 'larger than the sites take')
                self.assertEqual(sum(piece['bytes'] for piece in row.get('slices', [row])), row['bytes'])
                # Read past the system's cache, a file is read in whole blocks: a slice begins at one of the file it is of.
                self.assertEqual([piece['bytes'] % 4096 for piece in row.get('slices', ())[:-1]], [0] * max(0, len(row.get('slices', ())) - 1))

    def test_a_model_has_a_row_once_all_of_it_is_published(self):
        for part, value in self.catalogues():
            published = value['revision'] and all(one['sha256'] for row in value['files'] for one in (row, *row.get('slices', ())))
            self.assertIs(pack.catalogue(part) is not None, bool(published))
            value.update(revision='a' * 40, modelscope=dict(repo='Some/Copy', revision='v1'))
            for one in (one for row in value['files'] for one in (row, *row.get('slices', ()))):
                one['sha256'] = '0' * 64
            with patch.object(Path, 'read_text', lambda self, **more: json.dumps(value)):
                found = pack.catalogue(part)
            own = {row['file']: row for row in value['files'] if 'repo' in row}
            for one in (one for row in found['files'] for one in (row, *row.get('slices', ()))):
                if one['file'] in own:          # from the repository it names
                    self.assertEqual(one, own[one['file']])
                    continue
                self.assertEqual((one['repo'], one['revision']), (value['repo'], 'a' * 40))
                self.assertEqual(one['modelscope'], dict(repo='Some/Copy', revision='v1', file=one.get('remote_file', one['file'])))
                self.assertTrue(network.model_urls({}, one))

    def test_a_newer_program_has_an_address_of_its_own_and_the_weights_keep_theirs(self):
        """Its file is beside the earlier one, in a later state of the repository; every other file is named as it was when people fetched it."""
        found = pack.catalogue('magi-2')
        pieces = [one for row in found['files'] for one in (row, *row.get('slices', ()))]
        program = next(one for one in pieces if one['file'] == found['program'])
        self.assertEqual((program['repo'], program['modelscope']['repo'], program['modelscope']['file']), (found['repo'], found['modelscope']['repo'], program['remote_file']))
        self.assertNotIn(program['revision'], (found['revision'], program['modelscope']['revision']))
        self.assertEqual((found['revision'], found['modelscope']['revision']), ('d50525fd87f195399e9dd7303e60a809bca566e2', 'a0cbee3e1af69e365e038eba3f79a9793ca1bfd9'))
        for one in pieces:
            if one is not program and one['repo'] == found['repo']:
                self.assertEqual((one['revision'], one['modelscope']['revision']), (found['revision'], found['modelscope']['revision']), one['file'])

    def test_the_model_that_finds_speech_is_the_one_the_music_files_have(self):
        music = json.loads((ROOT / 'freevideo_engine/image_gen/image_models.json').read_text(encoding='utf-8'))
        theirs = next(row for row in music['groups']['music'] if row['file'] == 'music/silero-vad/model.onnx')
        for _, value in self.catalogues():
            row = next(row for row in value['files'] if row['file'] == 'silero-vad/model.onnx')
            self.assertEqual([row[key] for key in ('bytes', 'sha256', 'repo', 'revision')], [theirs[key] for key in ('bytes', 'sha256', 'repo', 'revision')])
            links = {source['id']: source['url'] for source in theirs['sources']}
            self.assertEqual({name: network.model_url(row, name) for name in ('official', 'hf-mirror')}, {name: links[name] for name in ('official', 'hf-mirror')})
            copy = row['modelscope']
            self.assertEqual('https://www.modelscope.cn/models/%s/resolve/%s/%s' % (copy['repo'], copy['revision'], copy['file']), links['modelscope'])
            self.assertIn(copy['revision'], network.model_url(row, 'modelscope'))

    def test_the_program_runs_with_the_packages_both_systems_install(self):
        number = lambda text: tuple(int(part) for part in re.findall(r'\d+', text)[:3])
        for name in ('unified.txt', 'windows-unified.txt'):
            have = dict(line.split('==') for line in (ROOT / 'constraints' / name).read_text(encoding='utf-8').splitlines() if re.match(r'[\w.-]+==', line))
            for _, value in self.catalogues():
                for package, least in value['needs'].items():
                    with self.subTest(name, package=package):
                        self.assertGreaterEqual(number(have[package]), number(least))

    def test_its_licence_opens_from_this_computer(self):
        row = component_licenses.magi_license()
        self.assertTrue(Path(row['link']).read_text(encoding='utf-8').lstrip().startswith('MAGI'), row['link'])

    def test_the_list_is_packaged(self):
        self.assertIn('video_parts/*.json', (ROOT / 'pyproject.toml').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
