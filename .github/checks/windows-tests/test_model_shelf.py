"""What each model takes on the disk, and deleting one, on a small installation."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
import time
import unittest
from unittest import mock

from freevideo_engine import accel_use, adaln_assets, beside_install, beside_use, disk_others, env_clean, installation_cleanup, lora_repo, update_rollback, vae_files, model_providers, model_shelf, model_store, other_installations
from freevideo_engine.schemes import read
from tests import test_beside_install
from tests.test_beside_install import FILES

LEVELS = [(dict(id='light'), [dict(id='sampler/usual')]), (dict(id='fast'), [dict(id='sampler/eight'), dict(id='model/second')]), (dict(name='mine'), [dict(id='sampler/eight')])]
PIECES = {'model/vdn': dict(show=dict(name='First')), 'model/second': dict(package=dict(model='second', name='base'), show=dict(name='Second')),
          'sampler/usual': dict(show=dict(name='Steps')), 'sampler/eight': dict(package=dict(model='second', name='eight'), show=dict(name='Eight'))}

EARLIER, KINDS = model_shelf._earlier, model_shelf._kinds


class Shelf(test_beside_install.Installed):
    def setUp(self):
        super().setUp()
        self.write(dict(cache=str(self.root / 'own')))
        self.usual = self.own()
        self.gone, self.works, self.packs = True, False, []
        for each in (mock.patch.object(beside_install, 'catalog', lambda: self.spec), mock.patch.object(model_shelf, '_levels', lambda root: (LEVELS, PIECES)),
                     mock.patch.object(beside_use, '_usual', lambda root: ''), mock.patch.object(beside_use, 'at_work', lambda *rest, **more: self.works),
                     mock.patch.object(model_providers.Beside, 'let_go', lambda provider: self.gone), mock.patch.object(model_shelf, '_kinds', lambda root: self.packs),
                     mock.patch.object(model_shelf, '_earlier', lambda root: []), mock.patch.dict(os.environ, FREEVIDEO_LAUNCHER_HOME=str(self.root / 'launcher home')), mock.patch.object(model_shelf, 'AGAIN', .01)):
            each.start()
            self.addCleanup(each.stop)
        self.install('eight')

    def shelf(self, value=None):
        return {row['id']: row for row in (value or model_shelf.view(self.root))['rows']}

    def over(self):
        for _ in range(1000):
            thread = model_shelf._workers.get(str(self.root))
            if thread is None or not thread.is_alive():
                return
            thread.join(.02)
        self.fail('it did not end')

    def readable(self):
        """The installation's own weights are as they were, and nothing that is named is missing."""
        self.assertEqual({path: (path.stat().st_mtime_ns, path.read_bytes()) for path in (self.root / 'own').rglob('*') if path.is_file()}, self.usual)
        self.assertEqual(beside_install.named(self.root, self.spec), self.models())

    def models(self):
        return self.machine().get('models') or {}

    def prepared(self):
        return sorted(path.name[:-17] for path in (self.root / 'prepared').iterdir() if path.is_dir())

    def taken(self):
        return sum(path.stat().st_size for path in (self.root / 'prepared').rglob('*') if path.is_file() and 'checked' not in path.name)

    def note(self):
        return (self.at('base', 'cache') / 'shared.json').stat().st_size

    BASE = len(FILES['base']['LICENSE']) + len(FILES['base']['cache/manifest.json']) + len(FILES['upgrade']['upgrade.safetensors'])

    def test_the_rows_add_up_and_say_who_uses_them(self):
        said = model_shelf.view(self.root)
        rows = self.shelf(said)
        self.assertEqual(rows.pop('parts')['bytes'], next((self.root / 'prepared').rglob('second.checked-files.json')).stat().st_size)
        self.assertEqual(list(rows), ['usual', 'usual-own', 'beside-second-eight'])
        self.assertEqual((said['total'], sum(row['bytes'] for row in rows.values())),
                         (sum(row['bytes'] for row in said['rows']), self.taken() + sum(len(data) for _, data in self.usual.values())))
        model, own, eight = rows.values()
        self.assertEqual((model['can'], model['why'], model['used']['levels'], model['name'], model['bytes']),
                         (None, 'usual', [label for label, _ in LEVELS], 'MiniMax H3', sum(len(data) for _, data in self.usual.values())))
        self.assertEqual((own['can'], own['why'], own['used']['levels'], own['name'], own['within'], own['bytes']), (None, 'usual', [dict(id='light')], 'VDN', True, 0))
        # The only one: what it is read through goes with it, and is counted with it.
        size = 10 + self.BASE
        self.assertEqual((eight['can'], eight['resets'], eight['again'], eight['frees'], eight['bytes'], eight['name']),
                         ('delete', [dict(id='fast'), dict(name='mine')], size, size + self.note(), size + self.note(), 'Eight'))
        with mock.patch('freevideo_engine.chosen_model.is_own', return_value=True):     # an installation of the model itself
            self.assertNotIn('usual-own', self.shelf())

    def test_what_two_are_read_through_counts_with_the_model_and_goes_with_the_last(self):
        self.install('four')
        said = model_shelf.view(self.root)
        rows, start = self.shelf(said), self.taken()
        self.assertEqual([rows[name][key] for name in ('beside-second-eight', 'beside-second-four') for key in ('bytes', 'frees', 'again')],
                         [size for size in map(len, (FILES['changes/eight']['change.safetensors'], FILES['changes/four']['change.safetensors'])) for _ in range(3)])
        self.assertEqual(rows['usual']['bytes'], sum(len(data) for _, data in self.usual.values()) + self.BASE + self.note())
        self.assertEqual(said['total'], sum(row['bytes'] for row in rows.values()))
        for name in ('eight', 'four'):
            row, before = self.shelf()['beside-second-' + name], self.taken()
            model_shelf.act(self.root, row['id'], 'delete')
            self.over()
            self.assertEqual((before - self.taken(), model_shelf.view(self.root)['done']['bytes']), (row['bytes'], row['bytes']))
            self.readable()
        self.assertEqual((self.models(), self.prepared(), start > 0, self.taken()), ({}, [], True, 0))

    def test_the_last_piece_deleted_on_the_acceleration_page_takes_what_it_stood_on_along(self):
        page = model_providers.Beside(self.root, self.spec)
        self.install('four')
        page.remove(page.row_id('second', 'four'))
        self.assertEqual(self.prepared(), ['second-base', 'second-eight', 'second-upgrade'])
        page.remove(page.row_id('second', 'eight'))
        self.assertEqual((self.models(), self.prepared()), ({}, []))
        self.readable()

    def test_it_stays_while_another_that_is_made_with_it_waits_to_be_downloaded(self):
        (self.root / 'model-queue.json').write_text(json.dumps(dict(version=model_store.VERSION, queue=['beside-second-four'], rows={'beside-second-four': dict(state='queued')})), encoding='utf-8')
        page = model_providers.Beside(self.root, self.spec)
        page.remove(page.row_id('second', 'eight'))
        self.assertEqual(self.prepared(), ['second-base', 'second-upgrade'])
        rows = self.shelf()
        self.assertEqual(rows['usual']['bytes'], sum(len(data) for _, data in self.usual.values()) + self.BASE + self.note())
        self.readable()

    def test_the_last_with_a_stopped_download_of_its_own_takes_the_base_along(self):
        for state in ('paused', 'failed'):
            with self.subTest(state):
                self.install('eight')
                queue = lambda **rows: (self.root / 'model-queue.json').write_text(json.dumps(dict(version=model_store.VERSION, queue=[], rows=rows)), encoding='utf-8')
                queue(**{'beside-second-eight': dict(state=state), 'beside-second-four': dict(state=state)})
                self.assertEqual(self.shelf()['beside-second-eight']['frees'], 10)       # another one's: the base stays
                queue(**{'beside-second-eight': dict(state=state)})
                self.assertEqual(self.shelf()['beside-second-eight']['frees'], 10 + self.BASE + self.note())
                model_shelf.act(self.root, 'beside-second-eight', 'delete')
                self.over()
                self.assertEqual((self.models(), self.prepared()), ({}, []))
                self.readable()
                (self.root / 'model-queue.json').unlink()

    def test_all_weights_of_its_own_are_a_row_of_their_own(self):
        """An installation in another precision, or with a LoRA merged into its weights, has nothing the model could be read through."""
        beside_install.remove_model(self.root, 'second', spec=self.spec)
        self.usual = self.own(b00=b'another precision', b01=b'another one too')
        self.install('eight')
        said = model_shelf.view(self.root)
        rows = self.shelf(said)
        whole, base = rows['whole-second'], sum(map(len, FILES['base'].values()))
        self.assertEqual((whole['bytes'], whole['frees'], whole['again'], whole['can'], whole['name'], whole['used'], whole['resets']),
                         (base, base, base, 'delete', 'MiniMax H3', dict(pieces=['beside-second-eight']), [dict(id='fast'), dict(name='mine')]))
        self.assertEqual((rows['beside-second-eight']['bytes'], said['total']), (10, sum(row['bytes'] for row in rows.values())))
        self.assertEqual(list(rows)[:4], ['usual', 'usual-own', 'whole-second', 'beside-second-eight'])
        self.works = True
        model_shelf.act(self.root, 'whole-second', 'delete')
        threading.Event().wait(.1)
        self.assertEqual(self.prepared(), ['second-base', 'second-eight'])          # a video waits that is to be made with it
        self.works = False
        self.over()
        self.assertEqual((self.prepared(), 'cache' in self.models()['second'], self.look('eight')['download_bytes']), (['second-eight'], False, base))
        self.assertEqual((self.shelf()['beside-second-eight']['bytes'], 'whole-second' in self.shelf()), (10, False))
        self.install('eight')
        self.assertEqual((sum(1 for name in self.fetched if name.startswith('base/')), self.look('eight')['ready']), (len(FILES['base']), True))
        model_shelf.act(self.root, 'beside-second-eight', 'delete')             # the last: nothing is made with the other any more
        self.over()
        self.assertEqual((self.models(), self.prepared()), ({}, []))
        self.readable()

    def test_a_base_that_nothing_is_made_with_is_a_row_with_a_key_and_never_goes_by_itself(self):
        beside_install.remove(self.root, 'second', 'eight', spec=self.spec)
        for state in ('queued', 'downloading', 'checking', 'paused', 'failed'):       # something is on its way: it counts with the model
            (self.root / 'model-queue.json').write_text(json.dumps(dict(version=model_store.VERSION, queue=[], rows={'beside-second-four': dict(state=state)})), encoding='utf-8')
            self.assertNotIn('whole-second', self.shelf(), state)
        (self.root / 'model-queue.json').unlink()
        model_shelf.tidy(self.root)
        self.over()
        said = model_shelf.view(self.root)
        row = self.shelf(said)['whole-second']
        self.assertEqual((row['can'], row['bytes'], row['frees'], row['used'], row['resets']),
                         ('delete', self.BASE + self.note(), self.BASE + self.note(), dict(levels=[dict(id='fast'), dict(name='mine')]), [dict(id='fast'), dict(name='mine')]))
        self.assertEqual((said['total'], 'alone' in row), (sum(each['bytes'] for each in said['rows']), False))
        model_shelf.act(self.root, 'whole-second', 'delete')
        self.over()
        self.assertEqual((self.models(), self.prepared()), ({}, []))
        self.readable()

    def lora(self, sha256=None, identity='sampler/h3-lightx2v-8'):
        """lightx2v as a person adds it, with a file of its maker's repository: no package of the catalogue is installed for it."""
        source = read.load()['pieces'][identity]['source']
        source = dict(source, sha256=sha256 or source['sha256'])
        folder = self.root / 'files/models/loras'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'eight.safetensors').write_bytes(b'theirs')
        key = 'lora-' + source['sha256'][:12]
        (self.root / 'added-loras.json').write_text(json.dumps(dict(version=1, loras={key: dict(id='user/' + key, name='eight.safetensors', folder=str(folder), file='eight.safetensors', source=source)})))
        self.assertEqual(list(lora_repo.Added(self.root).read()), [key])
        places = mock.patch('freevideo_engine.swap_lora.installation_folders', lambda root: mock.Mock(get_folder_paths=lambda kind: [str(folder)]))
        places.start()
        self.addCleanup(places.stop)
        return folder / 'eight.safetensors', model_shelf._lora_id(folder, 'eight.safetensors')

    def test_a_lora_that_brings_no_package_keeps_the_base_and_takes_it_along_as_the_last(self):
        path, identity = self.lora()
        rows = self.shelf()
        self.assertEqual((rows['beside-second-eight']['bytes'], rows[identity]['bytes']), (10, 6))      # two: the rest counts with the model
        page = model_providers.Beside(self.root, self.spec)
        page.remove(page.row_id('second', 'eight'))
        kept = ['second-base', 'second-upgrade']
        self.assertEqual(self.prepared(), kept)
        model_shelf.tidy(self.root)
        self.over()
        self.assertEqual((self.prepared(), 'cache' in self.models()['second']), (kept, True))
        said = model_shelf.view(self.root)
        row, before, base = self.shelf(said)[identity], self.taken(), self.BASE + self.note()
        self.assertEqual((row['bytes'], row['frees']), (6 + base,) * 2)
        self.assertEqual((said['total'], 'whole-second' in self.shelf(said)), (sum(each['bytes'] for each in said['rows']), False))
        self.works = True
        model_shelf.act(self.root, identity, 'delete')
        threading.Event().wait(.1)
        self.assertEqual((self.prepared(), path.is_file()), (kept, True))           # a video waits that is to be made with it
        self.works = False
        self.over()
        self.assertEqual((self.models(), self.prepared(), path.is_file(), before - self.taken()), ({}, [], False, base))
        self.readable()

    def test_the_last_lora_with_a_stopped_download_of_its_own_takes_the_base_along(self):
        for state in ('paused', 'failed'):
            with self.subTest(state):
                self.install('eight')
                path, identity = self.lora()
                model_shelf.act(self.root, 'beside-second-eight', 'delete')
                self.over()
                own = next(iter(lora_repo.Added(self.root).read()))
                queue = lambda *rows: (self.root / 'model-queue.json').write_text(json.dumps(dict(version=model_store.VERSION, queue=[], rows={row: dict(state=state) for row in rows})), encoding='utf-8')
                size = path.stat().st_size
                for others in (['lora-0123456789ab'], ['beside-second-four']):         # another one's: the base stays
                    queue(own, *others)
                    self.assertEqual(self.shelf()[identity]['frees'], size)
                state, stopped = 'downloading', state
                queue(own)                          # it is on its way again
                self.assertEqual(self.shelf()[identity]['frees'], size)
                state = stopped
                queue(own)
                self.assertEqual(self.shelf()[identity]['frees'], size + self.BASE + self.note())
                model_shelf.act(self.root, identity, 'delete')
                self.over()
                self.assertEqual((path.exists(), self.models(), self.prepared()), (False, {}, []))
                self.readable()
                (self.root / 'model-queue.json').unlink()
                (self.root / 'added-loras.json').unlink()

    def test_a_lora_deleted_by_hand_leaves_a_row_for_the_base(self):
        path, _ = self.lora()
        beside_install.remove(self.root, 'second', 'eight', spec=self.spec)
        path.unlink()
        self.assertEqual(self.shelf()['whole-second']['can'], 'delete')

    def test_every_maker_there_is_and_the_plain_model_keep_the_base(self):
        """By the list that ships, so that the next one is asked about without a word here."""
        pieces = read.load()['pieces']
        makers = [identity for identity, piece in pieces.items() if piece.get('source') and 'h3' in ((piece.get('fits') or {}).get('model') or ['h3'])]
        self.assertGreater(len(makers), 5)
        added, last = self.root / 'added-loras.json', lambda: beside_install.last_of(self.root, 'second', 'eight', spec=self.spec)
        for identity in makers:
            with self.subTest(identity):
                path, _ = self.lora(identity=identity)
                self.assertFalse(last())
                path.unlink()
                added.unlink()
                self.assertTrue(last())
                key = 'lora-' + pieces[identity]['source']['sha256'][:12]
                for state in ('queued', 'downloading', 'checking', 'paused', 'failed'):
                    (self.root / 'model-queue.json').write_text(json.dumps(dict(version=model_store.VERSION, queue=[], rows={key: dict(state=state)})), encoding='utf-8')
                    self.assertFalse(last(), state)
                (self.root / 'model-queue.json').unlink()
        plain = [dict(id='model/h3'), dict(id='sampler/h3-plain')]
        for kept in (dict(schema=1, using=dict(stack=plain)), dict(schema=1, sets=[dict(uid='set-1', name='slow', stack=plain)])):
            (self.root / 'accel.json').write_text(json.dumps(kept), encoding='utf-8')
            self.assertEqual((model_shelf.bare(self.root, 'h3'), model_shelf.bare(self.root, 'second')), (True, False), kept)

    def test_the_page_being_switched_off_deletes_nothing_more(self):
        from freevideo_engine import accel_link, accel_sets
        path = self.root / 'mine.safetensors'
        path.write_bytes(b'mine')
        made = dict(source=dict(sha256=hashlib.sha256(b'mine').hexdigest()))
        kept = dict(accel_sets.Sets(self.root).read(), added=[dict(file='mine.safetensors')])
        with mock.patch.object(accel_sets.Sets, 'read', lambda sets: kept), mock.patch.object(accel_link, 'readable', return_value=dict(mine=made)), \
                mock.patch.object(accel_link, 'local', return_value=True), mock.patch.object(accel_link, 'path_of', return_value=path), \
                mock.patch.object(accel_link, 'row_id', return_value='mine'):
            for switch in ('1', '0'):
                with mock.patch.dict('os.environ', FREEVIDEO_ACCEL_PAGE=switch):
                    self.assertFalse(beside_install.last_of(self.root, 'second', 'eight', spec=self.spec), switch)

    def test_a_lora_for_a_style_keeps_no_base(self):
        self.lora('5' * 64)
        self.assertTrue(beside_install.last_of(self.root, 'second', 'eight', spec=self.spec))

    def test_the_base_stays_where_it_cannot_be_said_what_is_made_with_it(self):
        path, _ = self.lora()
        away, added, levels = path.parent.with_name('away'), self.root / 'added-loras.json', self.root / 'accel.json'
        self.assertFalse(beside_install.last_of(self.root, 'second', 'eight', spec=self.spec))
        path.parent.rename(away)            # a disk that is not there now
        self.assertFalse(beside_install.last_of(self.root, 'second', 'eight', spec=self.spec))
        for file in (added, levels):
            kept = file.read_bytes() if file.exists() else None
            file.write_text('{"version": 1, "lor')
            self.assertFalse(beside_install.last_of(self.root, 'second', 'eight', spec=self.spec), file.name)
            file.unlink()
            if file == levels:
                self.assertTrue(beside_install.last_of(self.root, 'second', 'eight', spec=self.spec))
            self.assertTrue(kept is None or file == added)

    def test_a_level_made_with_the_base_alone_keeps_it(self):
        with mock.patch.object(model_shelf, '_all_levels', lambda root: ([(dict(name='slow'), [dict(id='sampler/usual'), dict(id='model/second')])], PIECES)):
            page = model_providers.Beside(self.root, self.spec)
            page.remove(page.row_id('second', 'eight'))
            self.assertEqual(self.prepared(), ['second-base', 'second-upgrade'])
            self.assertEqual(self.shelf()['whole-second']['can'], 'delete')
        with mock.patch.object(model_shelf, '_all_levels', lambda root: (LEVELS, PIECES)):         # made with a piece as well: known by that
            self.assertFalse(model_shelf.bare(self.root, 'second'))

    def test_what_a_piece_on_a_disk_that_is_not_connected_stands_on_stays(self):
        disk, pulled = self.root.parent / 'disk', self.root.parent / 'pulled'
        disk.mkdir()
        beside_install.save_elsewhere(self.root, disk, 'E', ())
        self.install('four')
        self.assertTrue(self.at('four', '').is_relative_to(disk))
        self.assertEqual(set(self.models()['second']['loras']), {'eight', 'four'})
        base = self.at('base', '')
        disk.rename(pulled)
        eight = self.shelf()['beside-second-eight']
        with self.subTest('and says no more than goes'):
            self.assertEqual((eight['can'], eight['frees'], eight['bytes']), ('delete', 10, 10))
        model_shelf.act(self.root, 'beside-second-eight', 'delete')
        self.over()
        pulled.rename(disk)
        self.assertTrue(base.is_dir())
        self.assertEqual(set(self.models()['second']['loras']), {'four'})
        self.readable()

    def a_model_of_its_own(self, state):
        """A video model with a folder of its own, of which the queue says `state`."""
        from freevideo_engine.model_store import Store
        folder = self.root / 'apart'
        folder.mkdir()
        (folder / 'weights').write_bytes(b'x' * 50)
        provider = mock.Mock(model=dict(id='magi-2', label='MAGI-2'), rows=lambda: [dict(id='magi-2', bytes=80, ready=state == 'ready')], remove=lambda _: shutil.rmtree(folder))
        self.packs.append(('magi-2', 'part', provider, lambda: [folder], 'provider'))
        queue = Store(self.root, [])
        queue.update(lambda value: value['rows'].update({'magi-2': dict(state=state, done=50, total=80, reason='disk_space', more=dict(need=9, free=1))}))
        return queue

    def test_deleting_the_video_model_in_use_goes_back_to_the_usual_one(self):
        from freevideo_engine import chosen_video_model
        for used in ('magi-2', chosen_video_model.OWN):
            with self.subTest(used=used), mock.patch.object(accel_use, 'shown', lambda: True):
                chosen_video_model.choose(self.root, used)
                self.a_model_of_its_own('ready')
                self.assertEqual(self.shelf()['magi-2']['can'], 'delete')
                model_shelf.act(self.root, 'magi-2', 'delete')
                self.over()
                self.assertNotIn('magi-2', self.shelf())
                self.assertEqual(chosen_video_model.current(self.root), chosen_video_model.OWN)
                self.packs.clear()

    def test_what_a_stopped_download_had_goes_and_the_queue_says_nothing_of_it(self):
        for state in ('paused', 'failed'):
            with self.subTest(state=state):
                queue = self.a_model_of_its_own(state)
                model_shelf.act(self.root, 'magi-2', 'delete')
                self.over()
                said = queue.read()['rows']['magi-2']
                self.assertEqual((said['state'], said['done'], said['reason'], 'more' in said), ('absent', 0, None, False))
                self.packs.clear()

    def test_a_video_that_waits_for_it_is_made_first_and_half_a_model_goes_at_once(self):
        from freevideo_engine import beside_use
        jobs = self.root / 'out' / 'FreeVideo' / '.agent' / 'jobs'
        jobs.mkdir(parents=True)
        video = jobs / ('j' + '1' * 32 + '.json')
        with mock.patch.object(beside_use, '_output', lambda root: self.root / 'out'), mock.patch('freevideo_engine.installed_files.recorded', lambda root: {}):
            for state in ('ready', 'paused'):
                with self.subTest(state=state):
                    video.write_text(json.dumps(dict(id='j1', status='waiting', kind='generate', spec=dict(prompt='x', video_model='magi-2'))))
                    self.a_model_of_its_own(state)
                    model_shelf.act(self.root, 'magi-2', 'delete')
                    if state == 'ready':
                        for _ in range(100):
                            if self.shelf()['magi-2']['state'] == 'waiting':
                                break
                            time.sleep(.05)
                        self.assertEqual(((self.root / 'apart' / 'weights').is_file(), self.shelf()['magi-2']['state']), (True, 'waiting'))
                        video.unlink()
                    self.over()
                    self.assertFalse((self.root / 'apart').exists())
                    self.packs.clear()

    def test_deleting_a_piece_leaves_the_rest(self):
        from freevideo_engine.model_store import Store
        queue = Store(self.root, [model_providers.Beside(self.root, self.spec)])
        for name in ('base', 'eight'):
            queue.finish('beside-second-' + name, 'ready')
        before = self.shelf()['beside-second-eight']['bytes']
        model_shelf.act(self.root, 'beside-second-eight', 'delete')
        self.over()
        self.assertEqual([queue.dropped('beside-second-' + name) for name in ('base', 'eight')], [True, True])     # nothing that waits for them has them fetched again
        said = model_shelf.view(self.root)
        self.assertNotIn('beside-second-eight', self.shelf(said))
        self.assertEqual((said['done']['id'], said['done']['name'], said['done']['bytes']), ('beside-second-eight', 'Eight', before))
        self.assertEqual(self.models(), {})
        self.readable()

    def test_nothing_goes_while_a_video_is_made(self):
        self.gone = False
        said = self.shelf(model_shelf.act(self.root, 'beside-second-eight', 'delete'))
        for _ in range(500):
            if self.shelf()['beside-second-eight']['state'] == 'waiting':
                break
            threading.Event().wait(.01)
        self.assertEqual(self.shelf()['beside-second-eight']['state'], 'waiting')
        self.assertIn('eight', self.models()['second']['loras'])
        model_shelf.act(self.root, 'beside-second-eight', 'keep')
        self.over()
        self.assertEqual(self.shelf()['beside-second-eight']['state'], 'here')
        self.works = True
        self.gone = True
        model_shelf.act(self.root, 'beside-second-eight', 'delete')
        threading.Event().wait(.1)
        self.assertIn('beside-second-eight', self.shelf())
        self.works = False
        self.over()
        self.assertNotIn('beside-second-eight', self.shelf())

    def test_what_was_asked_goes_on_in_another_process(self):
        with mock.patch.object(model_shelf, '_wake'):
            model_shelf.act(self.root, 'beside-second-eight', 'delete')
        self.assertIn('eight', self.models()['second']['loras'])
        model_shelf.go_on(self.root)
        self.over()
        self.assertNotIn('beside-second-eight', self.shelf())

    def test_the_usual_model_and_what_is_not_there_are_refused(self):
        for identity, reason in (('usual', 'usual'), ('beside-second-more', 'gone'), ('../machine.json', 'gone')):
            with self.assertRaises(model_shelf.Refused) as refused:
                model_shelf.act(self.root, identity, 'delete')
            self.assertEqual(refused.exception.reason, reason)
        with self.assertRaises(ValueError):
            model_shelf.act(self.root, 'beside-second-eight', 'burn')

    def test_a_file_with_a_name_elsewhere_is_not_offered(self):
        folder = self.root / 'models/words'
        folder.mkdir(parents=True)
        (folder / 'a').write_bytes(b'w' * 5000)
        os.link(folder / 'a', self.root.parent / 'theirs')
        self.packs = [('words', 'prompt', mock.Mock(rows=lambda: [dict(id='words', bytes=5000)]), lambda: [folder], 'folder')]
        row = self.shelf()['words']
        self.assertEqual((row['bytes'], row['frees'], row['can'], row['why']), (5000, 0, None, 'linked'))
        (self.root.parent / 'theirs').unlink()
        self.assertEqual((self.shelf()['words']['can'], self.shelf()['words']['again']), ('delete', 5000))
        with mock.patch.object(Path, 'rename', side_effect=PermissionError(13, 'open')):
            model_shelf.act(self.root, 'words', 'delete')
            self.over()
        self.assertEqual((self.shelf()['words']['state'], self.shelf()['words']['reason']), ('failed', 'no_permission'))
        self.assertTrue((folder / 'a').is_file())
        model_shelf.act(self.root, 'words', 'delete')
        self.over()
        self.assertFalse(folder.exists() or folder.with_name('words.removing').exists())

    def test_the_levels_made_with_the_fast_files_are_named(self):
        self.assertIn(model_shelf.FAST, accel_use._data({})['pieces'])
        target = self.root / 'fast'
        target.write_bytes(b'f' * 60)
        self.packs = [('fast-pack', 'fast', mock.Mock(rows=lambda: [dict(id='fast-pack', bytes=60)]), lambda: [target], 'files')]
        with mock.patch.object(model_shelf, '_levels', lambda root: ([(dict(id='fast'), [dict(id=model_shelf.FAST)])], PIECES)):
            self.assertEqual(self.shelf()['fast-pack']['resets'], [dict(id='fast')])

    def test_what_is_left_over_is_cleaned_at_once(self):
        left = [env_clean.Item('downloads/a.partial', 700, 'partial', ''), env_clean.Item('setup-runs/old', 30, 'setup_run', '')]
        removed = []

        def remove(root, items):
            removed.extend(item.rel for item in items)
            left[:] = [item for item in left if item not in items]
            return [env_clean.Result(item.rel, item.bytes, True) for item in items]
        with mock.patch.object(env_clean, 'leftovers', lambda root: list(left)), mock.patch.object(env_clean, 'remove', remove):
            (self.root / 'model-queue.json').write_text(json.dumps(dict(version=1, rows={'image-qwen': dict(state='paused')}, queue=[])))
            self.assertEqual([row['id'] for row in model_shelf.view(self.root)['others']], ['logs'])        # it goes on from its part
            (self.root / 'model-queue.json').unlink()
            self.gone = False                       # a video is being made: none of it is read by one
            said = model_shelf.view(self.root)
            self.assertEqual([(row['id'], row['kind'], row['bytes']) for row in said['others']], [('unfinished', 'partial', 700), ('logs', 'logs', 30)])
            self.assertNotIn(730, [said['total']])
            model_shelf.clean(self.root, 'unfinished')
            self.over()
            self.assertEqual(removed, ['downloads/a.partial'])
            model_shelf.clean(self.root, 'all')
            self.over()
            self.assertEqual(model_shelf.view(self.root)['others'], [])

    def others(self):
        return {row['id']: row for row in model_shelf.view(self.root)['others']}

    def test_compiled_kernels_go_as_whole_folders_once_no_video_is_made(self):
        kernels = self.root / 'kernel-cache'
        for name in ('triton/one', 'triton/two', 'inductor'):
            (kernels / name).mkdir(parents=True)
            (kernels / name / 'k').write_bytes(b'k' * 100)
        self.assertEqual((self.others()['compiled']['bytes'], self.others()['compiled']['can']), (300, 'delete'))
        self.gone = False
        model_shelf.clean(self.root, 'compiled')
        threading.Event().wait(.1)
        self.assertEqual(self.others()['compiled']['state'], 'waiting')
        self.gone = True
        self.over()
        self.assertNotIn('compiled', self.others())
        self.assertEqual(sorted(path.name for path in kernels.iterdir()), ['inductor', 'triton'])

    def test_the_published_decoder_goes_where_it_is_ours_and_unchanged(self):
        import hashlib
        rows = json.loads((Path(vae_files.__file__).parent / 'model_files.json').read_text())
        small = [dict(file='h3-base/vae/a.safetensors', bytes=9, sha256=hashlib.sha256(b'published').hexdigest(), superseded_by='h3-base/vae/a.fp16.safetensors'),
                 dict(file='h3-base/vae/a.fp16.safetensors', bytes=4, sha256='x')]
        self.assertEqual(len(vae_files._pairs(rows)), 3)
        value = json.loads((self.root / 'machine.json').read_text())
        for place, whole, why, state in (('models/vdn', b'published', None, None), ('models/vdn', b'my own 9!', None, 'changed'), ('../elsewhere', b'published', 'elsewhere', None)):
            with self.subTest(place=place, whole=whole), mock.patch.object(vae_files, '_pairs', lambda rows: [tuple(small)]):
                folder = (self.root / place / 'h3-base/vae').resolve()
                folder.mkdir(parents=True, exist_ok=True)
                (folder / 'a.safetensors').write_bytes(whole)
                (folder / 'a.fp16.safetensors').write_bytes(b'half')
                (self.root / 'machine.json').write_text(json.dumps(dict(value, model_root=str(self.root / place))))
                row = self.others()['decoder']
                self.assertEqual((row['bytes'], row['why'], row['place']), (9, why, str(folder) if why else None))
                model_shelf.clean(self.root, 'all')
                self.over()
                left = self.others().get('decoder')
                self.assertEqual((left or {}).get('reason'), state)
                self.assertEqual((folder / 'a.safetensors').exists(), bool(why or state))
                self.assertTrue((folder / 'a.fp16.safetensors').is_file())

    def test_the_published_decoder_goes_by_itself_only_where_it_is_ours_whole_and_nobody_elses(self):
        """Its smaller files are what is read. A day after both are there, and where both are what was published, byte for byte."""
        import time
        from freevideo_engine import launcher_settings, network, other_installations
        from freevideo_engine.locking import runtime_lock
        old, new = b'published', b'half'
        rows = dict(file='h3-base/vae/a.safetensors', bytes=9, sha256=hashlib.sha256(old).hexdigest(), superseded_by='h3-base/vae/a.fp16.safetensors'), dict(
            file='h3-base/vae/a.fp16.safetensors', bytes=4, sha256=hashlib.sha256(new).hexdigest())
        value, other, soon = json.loads((self.root / 'machine.json').read_text()), self.root.parent / (self.root.name + '-other'), time.time() + 2 * 86400
        other.mkdir()
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        asked, read_ = [], network.hash_file

        def tidy(now=soon):
            self.hashed = []
            with mock.patch.object(network, 'hash_file', lambda path, *rest, **more: self.hashed.append(path.name) or read_(path, *rest, **more)), mock.patch.object(time, 'time', lambda: now):
                model_shelf.tidy_decoder(self.root, lambda: asked.append(1))
        cases = ['goes', 'young', 'linked', 'elsewhere', 'changed', 'damaged', 'read by another', 'cannot be asked', 'settings damaged', 'being installed',
                 'h3-base', 'vae']          # the last two: a link to a person's own folder
        for case in cases:
            place = '../' + other.name if case == 'elsewhere' else 'models/vdn'
            folder = (self.root / place / 'h3-base/vae').resolve()
            with self.subTest(case=case), mock.patch.object(vae_files, '_pairs', lambda _: [rows]), contextlib.ExitStack() as stack:
                shutil.rmtree(folder, ignore_errors=True)
                folder.mkdir(parents=True)
                (folder / 'a.safetensors').write_bytes(b'my own 9!' if case == 'changed' else old)
                (folder / 'a.fp16.safetensors').write_bytes(b'hurt' if case == 'damaged' else new)
                (self.root / 'machine.json').write_text(json.dumps(dict(value, model_root=str(self.root / place))))
                if case in ('h3-base', 'vae'):
                    link = next(each for each in (folder, *folder.parents) if each.name == case)
                    shutil.rmtree(other / case, ignore_errors=True)
                    link.rename(other / case)
                    if os.name == 'nt':         # a junction, as people make them there: it needs no rights
                        import _winapi
                        _winapi.CreateJunction(str(other / case), str(link))
                    else:
                        link.symlink_to(other / case, target_is_directory=True)
                    stack.callback(os.unlink, link)
                    row = self.others()['decoder']
                    self.assertEqual((row['why'], row['can']), ('elsewhere', None), 'nor is there a key')
                if case == 'settings damaged':
                    settings = launcher_settings.model_directory_store().paths[0]
                    settings.parent.mkdir(parents=True, exist_ok=True)
                    settings.write_text('{"installation": ')
                    stack.callback(settings.unlink)
                if case == 'linked':
                    os.link(folder / 'a.safetensors', folder / 'a person has it too')
                if case in ('read by another', 'cannot be asked'):
                    (other / 'machine.json').write_text(json.dumps(dict(model_root=str(self.root / 'models/vdn'))) if case == 'read by another' else '{"model_ro')
                    stack.enter_context(mock.patch.object(other_installations, 'opened', lambda strict: [str(self.root), str(other)]))
                if case == 'being installed':
                    stack.enter_context(runtime_lock(self.root / 'setup.lock', inherit=False))
                    with self.assertRaises(BlockingIOError):
                        tidy()
                else:
                    tidy(time.time() if case == 'young' else soon)
                self.assertEqual((folder / 'a.safetensors').exists(), case != 'goes')
                self.assertTrue((folder / 'a.fp16.safetensors').is_file())
                self.assertEqual(bool(self.hashed), case in ('goes', 'changed', 'damaged', 'being installed'), 'gigabytes are read only where it may go')
                if case in ('changed', 'damaged'):
                    model_shelf._write(self.root, lambda value: value['asked'].clear())     # another change of the record keeps it
                    tidy()
                    self.assertEqual(self.hashed, [], 'nothing of it is read again at each start')
                    self.assertIsNone(self.others()['decoder']['reason'], 'nobody asked for it: no failure is shown')
        self.assertTrue(asked, 'a video that begins has the disk')

    def test_the_decoder_waits_until_nothing_is_made(self):
        from freevideo_engine import comfy_bridge, startup_work
        turns, waited = iter([True, True, False]), []
        with mock.patch.object(comfy_bridge, 'installation', lambda: (self.root, {})), mock.patch.object(startup_work, 'busy', lambda: next(turns)), \
                mock.patch.object(model_shelf, 'tidy_decoder') as tidied:
            startup_work.tidy_models(wait=waited.append)
        self.assertEqual(waited, [startup_work.WEIGHTS_DELAY, 5., 5.])
        self.assertEqual(tidied.call_args.args[0], self.root)

    def test_the_sources_of_computed_tables_go_and_a_part_of_the_model_stays(self):
        cache = self.root / 'own'
        manifest = json.loads((cache / 'manifest.json').read_text())
        (cache / 'adaln').mkdir()
        rows = [dict(file='adaln/%02d.safetensors' % number, bytes=5, sha256='x', group='adaln/%02d' % number) for number in range(50)]
        for row in rows:
            (cache / row['file']).write_bytes(b'large')
        slim = next(iter(adaln_assets.SLIM_FORMATS))
        for format, listed in (('whole', False), (slim, True)):
            (cache / 'manifest.json').write_text(json.dumps(dict(manifest, format=format)))
            with mock.patch('freevideo_engine.adaln_assets.projection_groups', lambda value: rows):
                self.assertEqual('sources' in self.others(), listed)
                if listed:
                    self.assertEqual((self.others()['sources']['bytes'], self.others()['sources']['again']), (250, 250))
                    model_shelf.clean(self.root, 'sources')
                    self.over()
                    self.assertNotIn('sources', self.others())
        self.assertFalse((cache / 'adaln').exists())
        (cache / 'manifest.json').write_text(json.dumps(manifest))
        self.usual = {path: (path.stat().st_mtime_ns, data) for path, (_, data) in self.usual.items()}
        self.readable()

    def test_what_a_repair_put_aside_is_listed_and_goes_only_when_asked(self):
        folder = self.root / 'models/vdn'
        folder.mkdir(parents=True)
        (folder / 'a.safetensors.replaced-20261201').write_bytes(b'theirs')
        (folder / 'a.safetensors.set-aside-1798790400123456789').write_bytes(b'another')
        (folder / 'c.set-aside-by-me').write_bytes(b'mine')
        (folder / 'a.safetensors').write_bytes(b'new')
        (folder / 'b.replaced-notes').write_bytes(b'mine')
        self.assertEqual(self.others()['replaced']['bytes'], 13)
        model_shelf.tidy(self.root)
        self.assertTrue((folder / 'a.safetensors.replaced-20261201').is_file() and (folder / 'a.safetensors.set-aside-1798790400123456789').is_file())
        model_shelf.clean(self.root, 'all')
        self.over()
        self.assertEqual(self.others()['replaced']['bytes'], 13)      # perhaps a person's own
        model_shelf.clean(self.root, 'replaced')
        self.over()
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ['a.safetensors', 'b.replaced-notes', 'c.set-aside-by-me'])

    def test_the_programs_of_earlier_versions_go_and_can_be_gone_back_to(self):
        home, rows = self.root / 'launcher home', []
        for number, asset in ((1, dict(bytes=70)), (2, None), (3, dict(bytes=90))):
            exe = home / 'updates' / (str(number) * 64) / 'FreeVideo.exe'
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b'x' * number * 10)
            rows.append(dict(revision='r%d' % number, built_at=number, exe=str(exe), source=str(home / 'source'), **(dict(candidate=dict(asset=asset)) if asset else {})))
        (home / 'updates' / update_rollback.LEDGER).write_text(json.dumps(dict(entries=rows, last='r3')))
        row = self.others()['versions']
        self.assertEqual((row['bytes'], row['again']), (10, 70))        # not the one that runs, nor one that nothing could give again
        model_shelf.clean(self.root, 'versions')
        self.over()
        self.assertNotIn('versions', self.others())
        self.assertEqual(sorted(path.name[0] for path in (home / 'updates').iterdir() if path.is_dir()), ['2', '3'])
        self.assertIn('package', update_rollback.entries(home)[0])

    def test_only_what_the_later_precision_took_the_place_of_goes_by_itself(self):
        from freevideo_engine import prepared_model, variant_cleanup
        from freevideo_engine.locking import runtime_lock
        from tests.test_variant_cleanup import PREFIXES, install, make_catalog, tree
        for number, (used, goes) in enumerate((('rowwise', False), ('int8_convrot', True))):
            for busy in (False, True):
                root = self.root.parent / ('%s %s' % (used, busy))
                (root / 'launcher').mkdir(parents=True)
                catalog, asked = make_catalog(), []
                folders = {name: install(root, catalog, name) for name in ('rowwise', 'int8_convrot')}
                other = folders['int8_convrot' if used == 'rowwise' else 'rowwise']
                (root / 'machine.json').write_text(json.dumps(dict(cache=str(folders[used] / PREFIXES[used]), ready=True)))
                before = len(tree(other))
                with self.subTest(used=used, busy=busy), mock.patch.object(prepared_model, 'catalog', lambda: catalog), mock.patch.object(model_shelf, '_earlier', EARLIER), \
                        mock.patch.object(model_providers.Beside, 'let_go', lambda provider: asked.append(1) or True):
                    with runtime_lock(root / 'setup.lock', inherit=False) if busy else contextlib.nullcontext():
                        model_shelf.tidy(root)
                        threading.Event().wait(.15 if busy else 0)
                        if busy:
                            self.assertEqual((len(tree(other)), asked), (before, []))       # no engine lets go for nothing
                    thread = model_shelf._workers.get(str(root))
                    if thread is not None:
                        thread.join(10)
                    self.assertEqual(len(tree(other)) if other.exists() else 0, 0 if goes else before)
                    self.assertEqual(model_shelf._read(root)['asked'], {})

    def test_a_persons_file_under_the_name_of_ours_stays(self):
        import hashlib
        from freevideo_engine import swap_lora
        from freevideo_engine.host import Folders
        files = Folders(self.root / 'FreeVideo-files')
        loras = Path(files.get_folder_paths('loras')[0])
        (loras / 'mine').mkdir(parents=True)
        spec = dict(name='ours.safetensors', files=[dict(file='x', target='ours.safetensors', bytes=9, sha256=hashlib.sha256(b'published').hexdigest())])
        (loras / 'mine/ours.safetensors').write_bytes(b'published')
        with mock.patch.object(swap_lora, 'catalog', lambda: spec), mock.patch.object(swap_lora, 'installation_folders', lambda root=None: files), \
                mock.patch.object(model_shelf, '_kinds', lambda root: [each for each in KINDS(root) if each[0] == 'swap-lora']):
            self.assertNotIn('swap-lora', self.shelf())
            for data, state, left in ((b'my own 9!', 'failed', True), (b'published', None, False)):
                (loras / 'ours.safetensors').write_bytes(data)
                model_shelf.act(self.root, 'swap-lora', 'delete')
                self.over()
                self.assertEqual((self.shelf().get('swap-lora') or {}).get('state'), state)
                self.assertEqual((loras / 'ours.safetensors').is_file(), left)
        self.assertTrue((loras / 'mine/ours.safetensors').is_file())

    def test_the_models_listed_are_those_of_the_installation_that_was_asked_for(self):
        from freevideo_engine import paths
        other = self.root.parent / 'other installation'
        for root, data in ((other, b'theirs' * 9), (self.root, b'ours' * 9)):
            for name in ('subtitles', 'words'):
                (root / 'models' / name).mkdir(parents=True)
                (root / 'models' / name / 'a.bin').write_bytes(data)
        with mock.patch.object(paths, 'data_root', lambda: other), mock.patch.object(model_shelf, '_kinds', KINDS):
            self.assertEqual(self.shelf()['captions']['bytes'], 36)
            model_shelf.act(self.root, 'captions', 'delete')
            self.over()
            self.assertNotIn('captions', self.shelf())
        self.assertTrue((other / 'models/subtitles/a.bin').is_file())
        self.assertFalse((self.root / 'models/subtitles').exists())

    def test_a_model_folder_that_another_installation_reads_is_not_offered(self):
        other = self.root.parent / 'other installation'
        other.mkdir()
        (self.root / 'models/subtitles').mkdir(parents=True)
        (self.root / 'models/subtitles/a.bin').write_bytes(b'x' * 9)
        with mock.patch.object(model_shelf, '_kinds', KINDS), mock.patch.object(other_installations, 'opened', lambda: [str(self.root), str(other), str(other / 'gone')]):
            for folder, why in ((other / 'models', None), (self.root / 'models', 'linked')):
                folder.mkdir(exist_ok=True)
                (other / 'machine.json').write_text(json.dumps(dict(model_root=str(folder))))
                self.assertEqual(self.shelf()['captions']['why'], why)

    def test_the_text_encoder_that_videos_need_is_no_part_of_a_picture_model(self):
        from freevideo_engine.image_gen import image_pack
        rows = image_pack.rows(group='h3-image:int8')
        shared = [row for row in rows if row.get('shared')]
        self.assertTrue(shared)
        with mock.patch.object(model_shelf, '_kinds', KINDS):
            for row in shared:
                path = Path(image_pack.target(row, str(self.root / 'models')))
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b'e' * 70)
            self.assertNotIn('image-int8', self.shelf())
            own = next(row for row in rows if not row.get('shared') and row['file'].endswith('.safetensors'))
            path = Path(image_pack.target(own, str(self.root / 'models')))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'p' * 50)
            row = self.shelf()['image-int8']
        self.assertEqual((row['bytes'], row['name'], row['again']), (50, 'MiniMax H3 Image', sum(row['bytes'] for row in rows if not row.get('shared'))))

    def words(self):
        folder = self.root / 'models/words'
        folder.mkdir(parents=True)
        for name in 'abc':
            (folder / name).write_bytes(b'w' * 50)
        self.packs = [('words', 'prompt', mock.Mock(rows=lambda: [dict(id='words', bytes=150)]), lambda: [folder], 'folder')]
        return folder

    def test_one_that_was_stopped_halfway_is_still_listed_and_goes_the_next_time(self):
        folder, rmtree = self.words(), shutil.rmtree

        def stopped(path, *rest, **more):
            if str(path).endswith('words.removing'):
                (Path(path) / 'a').unlink()
                raise PermissionError(13, 'held')
            return rmtree(path, *rest, **more)
        with mock.patch.object(model_shelf.shutil, 'rmtree', stopped):
            model_shelf.act(self.root, 'words', 'delete')
            self.over()
        row = self.shelf()['words']
        self.assertEqual((row['bytes'], row['state'], row['can']), (100, 'failed', 'delete'))
        self.assertIsNone(model_shelf.view(self.root)['done'])
        model_shelf.act(self.root, 'words', 'delete')
        self.over()
        self.assertNotIn('words', self.shelf())
        self.assertEqual(list(folder.parent.iterdir()), [])

    def test_a_disk_without_a_byte_left_can_be_cleaned(self):
        import errno
        from freevideo_engine import monitoring
        folder, save = self.words(), monitoring.save

        def full(path, *rest, **more):
            if Path(path).name == model_shelf.FILE and folder.exists():
                raise OSError(errno.ENOSPC, 'No space left on device')
            return save(path, *rest, **more)
        with mock.patch.object(monitoring, 'save', full):
            model_shelf.act(self.root, 'words', 'delete')
            self.over()
            self.assertEqual(model_shelf.view(self.root)['done']['bytes'], 150)
        self.assertFalse(folder.exists())
        self.assertEqual(json.loads((self.root / model_shelf.FILE).read_text())['done']['id'], 'words')

    @unittest.skipIf(os.name == 'nt', 'a symbolic link needs a right there')
    def test_what_lies_behind_a_link_in_the_lora_folder_is_not_listed(self):
        from freevideo_engine import swap_lora
        from freevideo_engine.host import Folders
        files = Folders(self.root / 'FreeVideo-files')
        loras, library = Path(files.get_folder_paths('loras')[0]), self.root.parent / 'library'
        for folder in (loras, library):
            folder.mkdir(parents=True)
            (folder / 'one.safetensors').write_bytes(b'l' * 40)
        (loras / 'mine').symlink_to(library, target_is_directory=True)
        with mock.patch.object(swap_lora, 'installation_folders', lambda root=None: files), \
                mock.patch.object(Path, 'rglob', lambda path, pattern: [path / 'one.safetensors', path / 'mine/one.safetensors']):     # as Windows goes through a junction
            self.assertEqual([row['name'] for row in self.shelf().values() if row['kind'] == 'lora'], ['one'])

    def test_a_model_that_was_a_persons_own_is_not_offered(self):
        folder = self.root / 'models/words'
        folder.mkdir(parents=True)
        (folder / 'a').write_bytes(b'w' * 50)
        self.packs = [('prompt-vlm', 'prompt', mock.Mock(rows=lambda: [dict(id='prompt-vlm', bytes=50)]), lambda: [folder], 'folder')]
        (self.root / 'model-queue.json').write_text(json.dumps(dict(version=1, queue=[], rows={'prompt-vlm': dict(reused=['a'])})))
        self.assertEqual((self.shelf()['prompt-vlm']['can'], self.shelf()['prompt-vlm']['why']), (None, 'reused'))

    def test_a_persons_lora_goes_only_when_asked_and_its_level_is_named(self):
        from freevideo_engine.host import Folders
        loras = Path(Folders(self.root / 'FreeVideo-files').get_folder_paths('loras')[0])
        (loras / 'mine').mkdir(parents=True)
        (loras / 'mine/look.safetensors').write_bytes(b'own')
        with mock.patch('freevideo_engine.swap_lora.installation_folders', lambda root: Folders(self.root / 'FreeVideo-files')):
            row = next(row for row in self.shelf().values() if row['kind'] == 'lora')
            self.assertEqual((row['name'], row['bytes'], row['again'], row['can']), ('mine/look', 3, 0, 'delete'))
            model_shelf.clean(self.root, 'all')
            model_shelf.tidy(self.root)
            self.over()
            self.assertTrue((loras / 'mine/look.safetensors').is_file())
            model_shelf.act(self.root, row['id'], 'delete')
            self.over()
            self.assertFalse((loras / 'mine/look.safetensors').exists())

    def test_a_lora_that_a_waiting_video_asks_for_stays_until_that_is_over(self):
        from freevideo_engine import installed_files
        from freevideo_engine.host import Folders
        files, asked = self.root / 'FreeVideo-files', []
        folder = Path(Folders(files).get_folder_paths('loras')[0]) / 'mine'
        folder.mkdir(parents=True)
        jobs, chains = files / 'output/FreeVideo/.agent/jobs', self.root / 'chains'
        jobs.mkdir(parents=True)
        chains.mkdir()
        own = lambda name: json.dumps([dict(name='mine\\' + name, strength=1., enabled=True)])
        waiting = {jobs / ('j' + '0' * 16 + '.json'): lambda name: dict(id='j' + '0' * 16, kind='generate', status='waiting', spec=dict(loras=[dict(name='mine/' + name)])),
                   chains / ('c-' + '1' * 12 + '.json'): lambda name: dict(state='running', snapshot=dict(prompt={'2': dict(inputs=dict(adapters=own(name)))}))}
        with mock.patch('freevideo_engine.swap_lora.installation_folders', lambda root: Folders(files)), mock.patch.object(installed_files, 'recorded', lambda root: dict(files=str(files))), \
                mock.patch.object(model_providers.Beside, 'let_go', lambda provider: asked.append(1) or True):
            for path, record in waiting.items():
                with self.subTest(path.parent.name):
                    lora = folder / 'Film é.safetensors'
                    lora.write_bytes(b'own')
                    row = next(row for row in self.shelf().values() if row['kind'] == 'lora')
                    self.assertNotIn('called', row)
                    path.write_text(json.dumps(record('another.safetensors')))
                    self.assertFalse(beside_use.asks_for(self.root, [lora.name]))
                    path.write_text(json.dumps(record(lora.name)))
                    asked.clear()
                    model_shelf.act(self.root, row['id'], 'delete')
                    threading.Event().wait(.3)
                    self.assertEqual((lora.is_file(), self.shelf()[row['id']]['state'], asked), (True, 'waiting', []))
                    path.unlink()
                    self.over()
                    self.assertFalse(lora.exists())

    def test_the_words_of_the_requests_are_those_of_the_service(self):
        from freevideo_engine.agent.spec import FAST_MODE
        self.assertEqual(FAST_MODE, 'fast2')

    def test_a_makers_file_names_the_levels_made_with_it(self):
        """The level says the maker's name (sampler/…), the download is kept under what is in the file (user/…)."""
        from freevideo_engine.host import Folders
        from freevideo_engine.lora_repo import Added
        from freevideo_engine.schemes import read
        folder = Path(Folders(self.root / 'FreeVideo-files').get_folder_paths('loras')[0])
        folder.mkdir(parents=True, exist_ok=True)
        pieces = read.load()['pieces']
        eight, four, own = pieces['sampler/h3-lightx2v-8']['source'], pieces['sampler/h3-lightx2v-4']['source'], 'user/' + 'a' * 12
        also = next(row for row in read.loras() if row['id'] == 'sampler/h3-dmad-8')
        rows = {}
        for name, digest in (('eight', eight['sha256']), ('four', four['sha256']), ('converted', also['also'][0])):
            (folder / (name + '.safetensors')).write_bytes(name.encode())
            rows['lora-' + digest[:12]] = dict(id='user/' + digest[:12], folder=str(folder), file=name + '.safetensors', source=dict(eight, sha256=digest))
        (folder / 'here.safetensors').write_bytes(b'mine')
        pieces = dict(pieces, **{own: dict(source=dict(file='here.safetensors', bytes=4, sha256='a' * 64))})
        chosen = [(dict(id='fast'), [dict(id='sampler/h3-lightx2v-8')]), (dict(name='D'), [dict(id='sampler/h3-dmad-8')]), (dict(name='M'), [dict(id=own)])]
        with mock.patch('freevideo_engine.swap_lora.installation_folders', lambda root: Folders(self.root / 'FreeVideo-files')), \
                mock.patch.object(Added, 'read', lambda *_, **more: rows), mock.patch.object(model_shelf, '_levels', lambda root: (chosen, pieces)):
            found = {row['name']: row['used']['levels'] for row in self.shelf().values() if row['kind'] == 'lora'}
        self.assertEqual(found, dict(eight=[dict(id='fast')], four=[], converted=[dict(name='D')], here=[dict(name='M')]))

    def test_an_earlier_model_with_a_persons_lora_in_it_says_so(self):
        from freevideo_engine import variant_cleanup
        folder = self.root / 'prepared/old'
        (folder / 'cache').mkdir(parents=True)
        (folder / 'cache/a').write_bytes(b'a' * 800)
        plan = lambda root: dict(active='int8_convrot', bytes=0, blockers=[], kept_variants=[dict(variant='int8', folder=str(folder), reason='fused-lora-variants')] if folder.is_dir() else [])
        with mock.patch.object(variant_cleanup, 'scan', plan), mock.patch.object(model_shelf, '_earlier', EARLIER):
            row = self.shelf()['earlier-int8']
            self.assertEqual((row['bytes'], row['state'], row['reason'], row['can']), (800, 'failed', 'merged', 'delete'))
            model_shelf.tidy(self.root)
            self.over()
            self.assertTrue(folder.is_dir())
            model_shelf.act(self.root, 'earlier-int8', 'delete')
            self.over()
            self.assertNotIn('earlier-int8', self.shelf())
        self.assertFalse(folder.exists())

    def test_the_rest_of_earlier_weights_that_were_being_deleted_is_listed(self):
        from freevideo_engine import prepared_model, variant_cleanup
        folder = variant_cleanup.variant_folder(self.root, prepared_model.catalog(), 'rowwise')
        for place in (folder, self.root / 'prepared/second-eight-0123456789abcdef.removing'):
            place.mkdir(parents=True)
            (place / 'a').write_bytes(b'x' * 800)
        plan = lambda root: dict(active='int8_convrot', bytes=0, blockers=[], kept_variants=[dict(variant='rowwise', folder=str(folder), reason='fused-lora-variants')] if folder.is_dir() else [])
        with mock.patch.object(variant_cleanup, 'scan', plan), mock.patch.object(model_shelf, '_earlier', EARLIER):
            with mock.patch.object(model_shelf.shutil, 'rmtree', side_effect=PermissionError(13, 'held')):
                model_shelf.act(self.root, 'earlier-rowwise', 'delete')
                self.over()
            self.assertFalse(folder.exists())
            self.assertEqual([(row['id'], row['bytes'], row['can']) for row in self.shelf().values() if row['kind'] == 'earlier'], [('earlier-rowwise', 800, 'delete')])
            model_shelf.act(self.root, 'earlier-rowwise', 'delete')
            self.over()
            self.assertNotIn('earlier-rowwise', self.shelf())
        self.assertFalse(folder.with_name(folder.name + '.removing').exists())

    def test_package_downloads_wait_for_an_installation(self):
        plan = [dict(bytes=40)]
        busy = [BlockingIOError(), None]

        def clean(value):
            if (error := busy.pop(0)) is not None:
                raise error
            plan[0] = dict(bytes=0)
            return dict(released_bytes=40, skipped=0)
        with mock.patch.object(installation_cleanup, 'scan', lambda root: plan[0]), mock.patch.object(installation_cleanup, 'clean', clean):
            self.assertEqual(self.others()['downloads']['bytes'], 40)
            model_shelf.clean(self.root, 'downloads')
            self.over()
            self.assertEqual((self.others(), busy), ({}, []))

    def test_earlier_weights_go_by_themselves_and_are_listed_only_where_they_could_not(self):
        there, tries = [model_shelf._row('earlier', 'earlier', None, (900, 900))], []

        def delete(root, row):
            tries.append(row['id'])
            if len(tries) == 1:
                raise PermissionError(13, 'no')
            there.clear()
        with mock.patch.object(model_shelf, '_earlier', lambda root: list(there)), mock.patch.object(model_shelf, '_delete', delete):
            self.assertNotIn('earlier', self.shelf())
            model_shelf.tidy(self.root)
            self.over()
            self.assertEqual((self.shelf()['earlier']['state'], self.shelf()['earlier']['reason']), ('failed', 'no_permission'))
            model_shelf.act(self.root, 'earlier', 'delete')
            self.over()
            self.assertNotIn('earlier', self.shelf())


if __name__ == '__main__':
    unittest.main()
