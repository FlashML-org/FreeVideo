"""New models saved on another disk: where each package is found, what a disk that is not connected means, and which places there are."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from freevideo_engine import beside_install, beside_places, beside_use, chosen_model, disk_space, model_store
from freevideo_engine.image_gen.image_pack import PackError
from tests import test_accel_packages as packages

MODEL, PIKA, SPARSE = packages.MODEL, packages.PIKA, packages.SPARSE
BASE, TURBO = 'beside-h3-base', 'beside-h3-turbo-8step'

disk_there = beside_places._disk_there


class Saved(packages.Installation):
    """An installation and a second disk, `far`, with a folder for the models."""
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.disk = Path(folder.name) / 'Backup'
        self.disk.mkdir()
        self.enterContext(mock.patch('freevideo_engine.other_installations.opened', return_value=[]))
        # What is taken away here is a disk, unless a test says its folder was deleted.
        self.there = self.enterContext(mock.patch.object(beside_places, '_disk_there', return_value=False))

    def elsewhere(self, *again, path=None):
        beside_install.save_elsewhere(self.root, str(self.disk) if path is None else path, 'Backup', {('h3', name) for name in again})

    def install(self, *names):
        self.fetched.clear()
        return beside_install.install(self.root, 'h3', names, fetch_file=self.fetch)

    def at(self, name):
        return beside_install.whole_folder(self.root, self.spec, 'h3', name)

    def machine(self):
        return json.loads((self.root / 'machine.json').read_text())

    @property
    def far(self):
        return self.disk / beside_places.FOLDER

    def unplug(self):
        self.disk.rename(self.disk.with_name('away'))

    def plug(self):
        self.disk.with_name('away').rename(self.disk)


class Where(Saved):
    def test_new_packages_go_there_and_what_is_here_stays(self):
        self.install('turbo-8step')
        before = self.machine()['models']['h3']
        self.elsewhere()
        entry = self.install('turbo-8step', 'pika-8step', 'sparse-attention')
        self.assertEqual({file.split('/')[0] for file in self.fetched}, {'pika-8step', 'sparse-attention'})
        self.assertEqual((entry['cache'], entry['loras']['turbo-8step']), (before['cache'], before['loras']['turbo-8step']))
        for path in (entry['loras']['pika-8step']['change'], entry['sparse']['path']):
            self.assertTrue(Path(path).is_file())
            self.assertEqual(Path(path).parents[2], self.far)
        self.assertEqual(chosen_model.choose(self.machine(), 'h3', 'pika-8step')[1][3], entry['loras']['pika-8step']['change'])
        self.assertTrue(beside_install.look(self.root, 'h3', ['pika-8step', 'sparse-attention'])['ready'])
        self.elsewhere(path='')                                 # back to the installation: that one stays where it is, too
        self.assertEqual((self.at('pika-8step').parent, self.install('pika-8step')['loras']['pika-8step'], self.fetched),
                         (self.far, entry['loras']['pika-8step'], []))
        self.assertFalse(any(path.is_symlink() for path in (*self.far.rglob('*'), *(self.root / 'prepared').rglob('*'))))

    def test_a_file_that_went_missing_there_comes_back_while_the_disk_is_connected(self):
        from freevideo_engine import model_manifest
        self.elsewhere('base')
        cache = Path(self.install('turbo-8step')['cache'])
        self.assertEqual(cache.parents[2], self.far)
        with mock.patch.object(beside_install, 'catalog', return_value=dict(self.spec, repo='owner/name', revision='a' * 40)):
            self.assertEqual(model_manifest.incomplete(cache), {})
            file = next(path for path in sorted(cache.rglob('*.safetensors')))
            name = file.relative_to(cache).as_posix()
            size = file.stat().st_size
            file.write_bytes(b'\0' * size)
            self.assertEqual(list(model_manifest.damaged(cache)), [name])
            file.unlink()
            self.assertEqual({key: row['repo'] for key, row in model_manifest.incomplete(cache).items()}, {name: 'owner/name'})
            # Without the disk the same path may lie on the system's: nothing is said to be missing, so nothing is fetched there.
            self.unplug()
            self.assertIsNone(model_manifest.incomplete(cache))
            cache.mkdir(parents=True)
            self.assertIsNone(model_manifest.incomplete(cache))
        self.assertIsNone(model_manifest.prepared_files(self.root / 'a copy' / cache.parent.name / 'cache'))

    def test_nothing_chosen_is_as_it_was(self):
        self.install('turbo-8step')
        self.assertFalse((self.root / beside_places.FILE).exists())
        self.assertEqual({self.at(name).parent for name in packages.FILES}, {self.root / 'prepared'})
        self.assertEqual(beside_install.folders(self.root, 'h3'), [self.at(name).name for name in ('base', 'turbo-8step')])

    def test_a_download_that_was_begun_goes_on_there_with_what_it_has(self):
        def full(root, row, path, check, progress):
            if row['file'].endswith('00.safetensors'):
                raise PackError('disk_space')
            self.fetch(root, row, path, check, progress)
        with self.assertRaises(beside_install.Stopped):
            beside_install.install(self.root, 'h3', fetch_file=full)
        begun = self.at('base')
        self.assertTrue((begun / 'base/cache/manifest.json').is_file())
        self.elsewhere('base')
        entry = self.install()
        self.assertEqual(self.fetched, ['base/cache/blocks/00.safetensors'])           # the other one is copied, not fetched again
        self.assertTrue(Path(entry['cache']).is_relative_to(self.far))
        self.assertFalse(begun.exists())                                                # and nothing of it is left on the full disk

    def test_a_disk_that_is_not_connected_is_neither_missing_nor_fetched_again(self):
        self.elsewhere('base', 'turbo-8step')
        self.install('turbo-8step', 'pika-8step')
        entry = self.machine()['models']['h3']
        self.unplug()
        look = beside_install.look(self.root, 'h3', ['turbo-8step'])
        self.assertEqual((look['ready'], look['away']), (False, dict(path=str(self.far), name='Backup', missing=False)))
        for work in (lambda: self.install('turbo-8step'), lambda: beside_install.repair(self.root, 'h3', fetch_file=self.fetch),
                     lambda: beside_install.remove(self.root, 'h3', 'turbo-8step')):
            with self.assertRaises(beside_install.Stopped) as found:
                work()
            self.assertEqual((found.exception.reason, found.exception.details['name']), ('disk_away', 'Backup'))
        beside_install.put_back(self.root)
        self.assertEqual((self.fetched, self.machine()['models']['h3'], self.disk.exists()), ([], entry, False))
        self.plug()
        self.assertTrue(beside_install.look(self.root, 'h3', ['turbo-8step', 'pika-8step'])['ready'])

    def test_a_disk_that_comes_back_under_another_letter_is_found_and_nothing_is_fetched(self):
        self.install()
        self.elsewhere('pika-8step', 'sparse-attention')
        self.install('pika-8step', 'sparse-attention')
        before, note = self.machine(), beside_places.read(self.root)
        other, copy = self.disk.with_name('F'), self.disk.with_name('G')
        disk = lambda path: dict(key=path.name, mount=str(path), name=path.name, filesystem='ext4', free_bytes=10**12, read_only=False)
        disks = self.enterContext(mock.patch.object(disk_space, 'volumes', return_value=[]))
        self.enterContext(mock.patch.object(beside_places, '_inside', lambda place: Path(place).name))
        self.disk.rename(other)
        for there in ([], [dict(disk(other), disconnected=True)]):
            disks.return_value = there
            beside_install.put_back(self.root)
            self.assertEqual((self.machine(), beside_places.read(self.root)), (before, note))
        shutil.copytree(other, copy)
        disks.return_value = [disk(other), disk(copy)]          # two of them: nobody can tell which
        self.assertFalse(beside_install.follow(self.root))
        (copy / beside_places.FOLDER / beside_places.OWNER).write_text(json.dumps(dict(root=str(self.root), id='another')))
        with mock.patch.object(beside_places, 'write', side_effect=OSError('full')):        # stopped half-way: done the next time
            self.assertFalse(beside_install.follow(self.root))
        beside_places.Places(self.root).rows()                  # as when the page is asked where to save
        entry = self.machine()['models']['h3']
        for path in (entry['loras']['pika-8step']['change'], entry['sparse']['path']):
            self.assertTrue(Path(path).is_file() and other in Path(path).parents, path)
        self.assertEqual((entry['cache'], self.machine()['root']), (before['models']['h3']['cache'], before['root']))
        self.assertEqual((beside_places.read(self.root)['folders'], beside_places.read(self.root)['now']),
                         ([dict(note['folders'][0], path=str(other / beside_places.FOLDER), name='F')], str(other / beside_places.FOLDER)))
        look = beside_install.look(self.root, 'h3', ['pika-8step', 'sparse-attention'])
        self.assertEqual((look['ready'], look['away']), (True, None))
        self.install('pika-8step', 'sparse-attention')
        self.assertEqual(self.fetched, [])

    def test_of_two_disks_that_were_taken_away_each_is_known_by_itself(self):
        self.install()
        self.elsewhere('pika-8step')
        self.install('pika-8step')
        second = self.disk.with_name('Second')
        second.mkdir()
        beside_install.save_elsewhere(self.root, str(second), 'Second', {('h3', 'sparse-attention')})
        self.install('pika-8step', 'sparse-attention')
        rows = beside_places.read(self.root)['folders']
        self.assertEqual(len({row['id'] for row in rows} - {''}), 2)
        disk = lambda path: dict(key=path.name, mount=str(path), name=path.name, filesystem='ext4', free_bytes=10**12, read_only=False)
        disks = self.enterContext(mock.patch.object(disk_space, 'volumes', return_value=[]))
        self.enterContext(mock.patch.object(beside_places, '_inside', lambda place: Path(place).name))
        names = ['pika-8step', 'sparse-attention']
        self.disk.rename(self.disk.with_name('G')), second.rename(second.with_name('away'))
        disks.return_value = [disk(self.disk.with_name('G'))]                       # one of the two, under another letter
        self.assertTrue(beside_install.follow(self.root))
        look = beside_install.look(self.root, 'h3', names)
        self.assertEqual((look['away']['name'], look['away']['missing']), ('Second', False))
        with self.assertRaises(beside_install.Stopped) as found:
            self.install(*names)
        self.assertEqual((found.exception.reason, self.fetched), ('disk_away', []))         # the other is waited for, not fetched again
        self.assertEqual(self.at('pika-8step').parents[1].name, 'G')
        second.with_name('away').rename(second.with_name('H'))
        disks.return_value = [disk(self.disk.with_name(name)) for name in 'GH']
        self.assertTrue(beside_install.follow(self.root))
        self.assertEqual([Path(row['path']).parent.name for row in beside_places.read(self.root)['folders']], ['G', 'H'])
        self.assertTrue(beside_install.look(self.root, 'h3', names)['ready'])
        self.install(*names)
        self.assertEqual(self.fetched, [])

    def test_where_a_place_lies_on_its_disk(self):
        for system, place, inside in (('linux', '/media/me/Backup/FreeVideo models', 'FreeVideo models'), ('linux', '/run/media/me/B/a/FreeVideo models', 'a/FreeVideo models'),
                                      ('linux', '/mnt/B/FreeVideo models', 'FreeVideo models'), ('linux', '/home/me/FreeVideo models', None), ('linux', '/mnt/B', None),
                                      ('darwin', '/Volumes/B/FreeVideo models', 'FreeVideo models'), ('win32', 'E:\\a\\FreeVideo models', 'a\\FreeVideo models'),
                                      ('win32', 'E:\\', None)):
            with mock.patch.object(beside_places.sys, 'platform', system), mock.patch.object(beside_places, 'plain', str):
                self.assertEqual(beside_places._inside(place), inside, place)

    def test_a_small_package_on_a_disk_that_is_away_stays_named(self):
        self.install()
        self.elsewhere('pika-8step')
        self.install('pika-8step')
        self.elsewhere(path='')
        self.unplug()
        self.install('turbo-8step')
        self.assertEqual(set(self.machine()['models']['h3']['loras']), {'turbo-8step', 'pika-8step'})

    def test_a_disk_that_goes_while_it_is_written_to_gets_no_folder_in_its_place(self):
        self.elsewhere('base')
        def gone(root, row, path, check, progress):
            self.unplug()
            raise OSError(5, 'gone')
        with self.assertRaises(beside_install.Stopped) as found:
            beside_install.install(self.root, 'h3', fetch_file=gone)
        self.assertEqual((found.exception.reason, self.disk.exists()), ('disk_away', False))

    def test_each_disk_is_asked_for_its_own_part(self):
        self.install()
        shutil.rmtree(self.at('base') / 'base/cache/blocks')
        self.elsewhere()
        free = {str(self.root / 'prepared'): 10**12, str(self.far): 5}
        with mock.patch.object(beside_install, '_free', lambda folder: free[str(folder)]), \
                mock.patch.object(disk_space, 'disk_key', lambda path: str(path).startswith(str(self.disk))):
            with self.assertRaises(beside_install.NotEnoughDisk) as found:
                self.install('turbo-8step')
            self.assertEqual((found.exception.details['folder'], found.exception.details['free_bytes']), (str(self.far), 5))
        big = 10**11                    # an update and a long video are made on the installation's disk only
        self.assertEqual((beside_install.asked(big) - big, beside_install.asked(big, False) - big), (beside_install.RESERVE, beside_install.SMALL_RESERVE))

    def test_removing_and_what_is_not_in_use_see_both_places(self):
        self.install('turbo-8step')
        self.elsewhere('pika-8step')
        self.install('pika-8step')
        places = beside_install.folders(self.root, 'h3')
        self.assertEqual(places, [self.at('base').name, str(self.at('pika-8step')), self.at('turbo-8step').name])
        self.assertEqual(beside_use.held_bytes(self.root, places), sum(len(data) for name in ('base', 'turbo-8step', 'pika-8step') for data in packages.FILES[name].values()))
        machine = self.root / 'machine.json'
        with mock.patch.object(beside_use, 'used', return_value=False), mock.patch.object(chosen_model, 'is_own', return_value=False):
            (self.root / 'own').mkdir()
            self.assertEqual([row['model'] for row in beside_use.spare(self.root)], ['h3'])
            stamp = beside_use.stamp(self.root)
            self.unplug()
            self.assertEqual(beside_use.spare(self.root), [])           # only half of it could be deleted now
            self.assertNotEqual(beside_use.stamp(self.root), stamp)
            self.plug()
            beside_install.remove(self.root, 'h3', 'pika-8step')
            self.assertFalse(Path(places[1]).exists())
            self.elsewhere('pika-8step')
            self.install('pika-8step')
            beside_install.remove_model(self.root, 'h3')
        self.assertEqual([path for folder in (self.far, self.root / 'prepared') for path in folder.iterdir() if path.is_dir()], [])
        self.assertNotIn('models', json.loads(machine.read_text()))

    def test_the_installations_own_weights_stay_in_it(self):
        with mock.patch.object(chosen_model, 'is_own', lambda machine, name=None: name == 'h3'):
            self.elsewhere('base', 'turbo-8step')
        self.assertEqual((self.at('base').parent, self.at('turbo-8step').parent), (self.root / 'prepared', self.far))

    def test_two_installations_on_one_disk_have_a_folder_each(self):
        other = self.root / 'second'
        other.mkdir()
        self.assertEqual(beside_places.make(self.root, self.disk), self.far)
        second = beside_places.make(other, self.disk)
        self.assertEqual(second, self.disk / (beside_places.FOLDER + ' 2'))
        self.assertEqual((beside_places.make(self.root, self.far), beside_places.make(other, second)), (self.far, second))

    def test_a_copy_of_the_installation_never_deletes_what_the_first_one_uses(self):
        self.install()
        self.elsewhere('pika-8step')
        self.install('pika-8step')
        copy = self.root.with_name(self.root.name + '-copy')
        self.addCleanup(shutil.rmtree, copy, ignore_errors=True)
        shutil.copytree(self.root, copy)
        package = beside_install.whole_folder(copy, self.spec, 'h3', 'pika-8step')
        self.assertEqual(package, self.at('pika-8step'))
        self.assertTrue(beside_install.needed(copy, 'h3', spec=self.spec))
        with self.assertRaises(beside_install.Stopped) as found:
            beside_install.remove(copy, 'h3', 'pika-8step')
        self.assertEqual((found.exception.reason, package.is_dir(), beside_places.of_another(self.root, self.far)), ('in_use', True, False))
        first = self.root.with_name(self.root.name + '-first')
        self.root.rename(first)                                     # the first one is gone: moved, or deleted
        try:
            self.assertFalse(beside_places.of_another(copy, self.far))
            beside_install.remove(copy, 'h3', 'pika-8step')
        finally:
            first.rename(self.root)
        self.assertFalse(package.exists())

    def test_a_note_that_is_damaged_leaves_the_record_and_one_that_cannot_be_read_is_an_error(self):
        self.install()
        self.elsewhere('pika-8step', 'sparse-attention')
        self.install('pika-8step', 'sparse-attention')
        file = self.root / beside_places.FILE
        for text in ('{', '[]', '{"now": 1}'):
            with self.subTest(text):
                file.write_text(text)
                self.assertEqual([self.at(name).parent for name in ('base', 'pika-8step', 'sparse-attention', 'turbo-8step')],
                                 [self.root / 'prepared', self.far, self.far, self.root / 'prepared'])
                self.install('pika-8step', 'sparse-attention')
                self.assertEqual((self.fetched, beside_places.others(self.root)), ([], [self.far]))
        self.unplug()
        self.assertEqual(beside_install.look(self.root, 'h3', ['pika-8step'])['away']['path'], str(self.far))
        self.plug()
        with mock.patch('freevideo_engine.shared_file.read_text', side_effect=PermissionError()), self.assertRaises(OSError):
            self.at('base')             # or the model would be looked for, and fetched, in the wrong place


class Disks(Saved):
    def rows(self, *disks, now=None):
        row = lambda name, mount, free, **more: dict(dict(key=name, name=name, mount=str(mount), free_bytes=free, filesystem='ext4', read_only=False), **more)
        keys = {str(self.root): 'C:', str(self.disk): 'D:'}
        def key(path):
            return next((value for start, value in keys.items() if str(path).startswith(start)), 'home')
        with mock.patch.object(disk_space, 'volumes', lambda: [row(*disk[:3], **(disk[3] if len(disk) > 3 else {})) for disk in disks]), \
                mock.patch.object(disk_space, 'disk_key', key):
            return beside_places.here(self.root)

    def test_every_disk_with_its_room_and_why_it_cannot_be_used(self):
        rows = self.rows(('D:', self.disk, 212), ('C:', self.root, 4), ('E:', self.disk, 9, dict(filesystem='msdos')), ('F:', self.disk, 9, dict(read_only=True)),
                         ('N:', '/nowhere', None, dict(disconnected=True)), ('X:', self.disk, 9, dict(filesystem='exfat')))
        self.assertEqual([(row['name'], row['path'], row['here'], row['own_disk'], row['free'], row['problem']) for row in rows], [
            ('C:', '', True, True, 4, ''), ('D:', str(self.far), False, False, 212, ''), ('E:', str(self.far), False, False, 9, 'fat32'),
            ('F:', str(self.far), False, False, 9, 'read-only'), ('N:', str(Path('/nowhere') / beside_places.FOLDER), False, False, None, 'disconnected'),
            ('X:', str(self.far), False, False, 9, '')])                # holds large files, which is all that is asked of it

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'folders of others')
    def test_a_disk_this_person_cannot_write_to(self):
        self.disk.chmod(0o500)
        self.addCleanup(self.disk.chmod, 0o700)
        self.assertEqual([row['problem'] for row in self.rows(('C:', self.root, 4), ('D:', self.disk, 212))], ['', 'read-only'])
        with self.assertRaises(OSError):
            beside_places.make(self.root, self.disk)

    def test_the_chosen_one_is_the_present_one_also_when_it_is_away(self):
        self.elsewhere()
        disks = ('C:', self.root, 4), ('D:', self.disk, 212)
        self.assertEqual([(row['name'], row['path'], row['here']) for row in self.rows(*disks)], [('D:', str(self.far), True), ('C:', '', False)])
        self.unplug()
        self.assertEqual([(row['name'], row['here'], row['problem']) for row in self.rows(disks[0])], [('Backup', True, 'disconnected'), ('C:', False, '')])
        self.there.return_value = True              # only the folder was deleted
        self.assertEqual([(row['name'], row['here'], row['problem']) for row in self.rows(disks[0])], [('Backup', True, 'missing'), ('C:', False, '')])

    @unittest.skipUnless(sys.platform.startswith('linux'), 'Linux')
    def test_a_deleted_folder_and_a_disk_that_is_gone_are_told_apart(self):
        there = disk_there
        gone = self.disk / 'films' / beside_places.FOLDER
        (self.disk / 'one.txt').write_text('x')
        self.assertTrue(there(gone))
        (self.disk / 'one.txt').unlink()
        self.assertFalse(there(gone))                                       # an empty folder: where a disk was mounted
        for path in ('/media/nobody-here/Films', '/run/media/nobody-here/Films', '/mnt/nothing-here/Films'):
            self.assertFalse(there(path), path)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows')
    def test_a_drive_that_is_not_there_is_told_from_a_deleted_folder(self):
        self.assertTrue(disk_there(str(self.disk / 'films')))
        letter = next(letter for letter in 'QRSTUVWXYZ' if not os.path.exists(letter + ':\\'))
        self.assertFalse(disk_there(letter + ':\\films'))

    def test_the_disks_of_this_computer(self):
        found = disk_space.volumes()
        self.assertTrue(found)
        for disk in found:
            self.assertTrue(disk['name'] and disk['mount'] and (disk.get('disconnected') or disk['free_bytes'] >= 0), disk)
        self.assertEqual(len({disk['key'] for disk in found}), len(found))

    @unittest.skipUnless(os.path.exists('/proc/self/mountinfo'), 'Linux')
    def test_a_network_drive_that_does_not_answer_is_said_to_be_away(self):
        lines = ['30 1 259:1 / / rw - ext4 /dev/root rw', '31 30 0:9 / /mnt/nas rw - nfs4 nas:/films rw', '32 30 0:8 / /proc rw - proc proc rw',
                 '33 30 7:1 / /snap/core/1 ro - squashfs /dev/loop1 ro', '34 30 259:1 /x /mnt/again rw - ext4 /dev/root rw']
        real = disk_space.holding
        waits = lambda path: __import__('time').sleep(1) if str(path) == '/mnt/nas' else real(path)
        with mock.patch('builtins.open', mock.mock_open(read_data='\n'.join(lines))), mock.patch.object(disk_space, 'holding', waits):
            found = disk_space.volumes(seconds=.2)
        self.assertEqual([(disk['name'], bool(disk.get('disconnected'))) for disk in found], [('/', False), ('/mnt/nas', True)])


class LetterGone(Saved):
    """On Windows nothing is left of the path of a disk that was taken away, not even its first part: its free space cannot be asked for."""

    def setUp(self):
        super().setUp()
        real = disk_space.existing
        self.enterContext(mock.patch.object(disk_space, 'existing', lambda path: self.disk if not self.disk.exists() and Path(path).is_relative_to(self.disk) else real(path)))

    def test_the_list_goes_on_and_says_which_disk_is_away(self):
        self.install('turbo-8step')
        self.elsewhere()
        self.install('pika-8step')
        kept = self.rows()
        self.unplug()
        with self.assertRaises(FileNotFoundError):
            beside_install._free(self.far)
        look = beside_install.look(self.root, 'h3', ['pika-8step'])
        self.assertEqual((look['ready'], look['away']['name'], look['free_bytes'], look['needed_bytes']), (False, 'Backup', 0, 0))
        self.provider.looked.clear()
        rows = self.rows()
        self.assertEqual(rows.keys(), kept.keys())
        gone = {name: row['away']['name'] for name, row in rows.items() if row.get('away')}
        self.assertEqual(gone, {'beside-h3-pika-8step': 'Backup', 'beside-h3-sparse-attention': 'Backup'})       # the other would be saved there
        self.assertEqual({name: row for name, row in rows.items() if name not in gone}, {name: row for name, row in kept.items() if name not in gone})
        self.plug()
        self.provider.looked.clear()
        self.assertEqual(self.rows(), kept)


class OnThePage(Saved):
    """What the acceleration page says and does when the disk is too small."""
    def setUp(self):
        super().setUp()
        self.page.places = beside_places.Places(self.root)
        self.free = {'near': 7, 'far': 10**12}
        self.enterContext(mock.patch.object(beside_install, '_free', lambda folder: self.free['far' if str(folder).startswith(str(self.disk)) else 'near']))
        self.enterContext(mock.patch.object(disk_space, 'free_bytes', lambda folder: self.free['far' if str(folder).startswith(str(self.disk)) else 'near']))
        self.enterContext(mock.patch.object(disk_space, 'disk_key', lambda folder: 'far' if str(folder).startswith(str(self.disk)) else 'near'))
        self.page.room = lambda: self.free['near']
        self.page.places.room = lambda folder: self.free['far' if str(folder).startswith(str(self.disk)) else 'near']
        row = lambda name, path, disk, **more: dict(dict(name=name, path=path, here=False, own_disk=False, free=self.free[disk], problem=''), **more)
        self.page.places.rows = lambda: [row('C:', '', 'near', here=True, own_disk=True), row('Backup', str(self.disk), 'far'), row('Stick', '/stick', 'far', free=10**13, problem='fat32')]
        self.page.places.one = lambda path: row(path, path, 'far')
        self.assertTrue(self.page.act('put', 'model', MODEL))

    def apply(self):
        return self.page.view()['apply']

    def test_the_best_place_is_chosen_and_the_download_begins_there(self):
        self.assertEqual((self.apply()['state'], self.apply()['short'] > 0, self.apply()['elsewhere']), ('download', True, True))
        self.assertFalse(self.page.use())
        self.assertTrue(self.page.look_places())
        where = self.page.view()['where']
        self.assertEqual((where['looking'], where['chosen'], [row['enough'] for row in where['rows']]), (False, str(self.disk), [False, True, False]))
        self.assertFalse(self.page.choose_place('/stick'))
        self.assertTrue(self.page.choose_place(''))             # one without the room may be looked at, and nothing begins
        self.assertFalse(self.page.save_there())
        self.assertFalse((self.root / beside_places.FILE).exists())
        self.page.choose_place(str(self.disk))
        self.assertTrue(self.page.save_there())
        view = self.page.view()
        self.assertEqual((view['where'], view['apply']['state'], view['apply']['short'], view['apply']['elsewhere']), (None, 'downloading', None, False))
        self.download()
        self.page.poll()
        self.assertEqual((self.apply()['state'], self.stamped(base_steps=8)), ('same', 'h3/turbo-8step'))
        self.assertTrue(Path(self.machine()['models']['h3']['cache']).is_relative_to(self.far))
        self.page.act('put', 'sampler', PIKA)                   # the next one goes there without a question
        self.assertEqual((self.apply()['state'], self.apply()['short']), ('download', None))

    def test_a_download_that_stopped_for_want_of_room_goes_on_there(self):
        self.free['near'] = 10**12
        self.assertFalse(self.apply()['elsewhere'])             # there is room: nothing to choose
        self.assertTrue(self.page.use())
        self.free['near'] = 7
        self.download()
        self.assertEqual((self.apply()['state'], self.apply()['short'] > 0, self.apply()['elsewhere']), ('failed', True, True))
        self.page.look_places()
        self.assertTrue(self.page.save_there())
        self.download()
        self.page.poll()
        self.assertEqual(self.apply()['state'], 'same')

    def test_a_folder_of_ones_own(self):
        mine = self.disk / 'films'
        mine.mkdir()
        self.page.look_places()
        self.assertTrue(self.page.other_place(str(mine)))
        where = self.page.view()['where']
        self.assertEqual((where['chosen'], where['rows'][-1]['other'], where['rows'][-1]['enough']), (str(mine), True, True))
        self.page.look_places()                                 # looked at again: the choice stays
        self.assertEqual(self.page.view()['where']['chosen'], str(mine))
        self.assertTrue(self.page.save_there())
        self.download()
        self.assertTrue(Path(self.machine()['models']['h3']['cache']).is_relative_to(mine / beside_places.FOLDER))

    def test_a_place_that_takes_no_folder_after_all_says_so(self):
        self.page.look_places()
        with mock.patch.object(beside_places, 'make', side_effect=PermissionError()):
            self.assertFalse(self.page.save_there())
        where = self.page.view()['where']
        self.assertEqual((where['chosen'], where['rows'][1]['problem'], self.page.kept.get('wanted')), (None, 'read-only', None))

    def test_a_disk_that_is_away_is_named_and_comes_back(self):
        self.page.look_places()
        self.page.save_there()
        self.download()
        self.page.poll()
        self.assertFalse(self.page.poll())
        self.unplug()
        self.assertTrue(self.page.poll())
        self.assertEqual((self.apply()['state'], self.apply()['away'], self.apply()['missing'], self.apply()['elsewhere']), ('away', 'Backup', False, True))
        self.there.return_value = True                          # the disk is back, the folder is not
        self.assertTrue(self.page.poll())
        self.assertEqual((self.apply()['state'], self.apply()['away'], self.apply()['missing']), ('away', str(self.far), True))
        self.there.return_value = False
        self.assertTrue(self.page.poll())
        self.assertFalse(self.page.use())                       # it is not fetched again without a word
        self.assertFalse(type(self).there(self, self.stamped(base_steps=8)))        # and videos go on as recommended meanwhile (accel_use.settle)
        self.assertFalse(self.page.poll())
        self.plug()
        self.assertTrue(self.page.poll())
        self.assertEqual((self.apply()['state'], self.stamped(base_steps=8)), ('same', 'h3/turbo-8step'))

    def test_what_is_still_there_is_not_fetched_again_with_what_is_away(self):
        self.free['near'] = 10**12
        self.page.use()
        self.download()
        self.page.poll()
        self.elsewhere()
        beside_install.save_elsewhere(self.root, str(self.disk), 'Backup', {('h3', 'pika-8step')})
        self.page.act('put', 'sampler', PIKA)
        self.page.use()
        self.download()
        self.unplug()
        self.provider.looked.clear()
        self.fetched.clear()
        self.assertEqual(self.apply()['state'], 'away')
        self.page.places.rows = lambda: [dict(name='C:', path='', here=False, own_disk=True, free=10**12, problem='')]
        self.page.look_places()
        self.assertTrue(self.page.save_there())                 # chosen by hand: fetched once more, into the installation
        self.download()
        self.assertEqual({file.split('/')[0] for file in self.fetched}, {'pika-8step'})

    def test_another_folder_of_the_same_disk_shares_its_room(self):
        """Said together, as the installer asks for it: with that much free it begins, with a byte less it stops."""
        from freevideo_engine import fast_pack
        beside_install.whole_folder(self.root, self.spec, 'h3', 'base').mkdir(parents=True)        # begun, so it stays there
        self.elsewhere()
        self.enterContext(mock.patch.object(disk_space, 'disk_key', lambda folder: 'one'))
        room = [10**6]
        self.enterContext(mock.patch.object(beside_install, '_free', lambda folder: room[0]))
        self.page.room = lambda: room[0] - fast_pack.RESERVE
        self.page.places.room = lambda folder: room[0] - fast_pack.RESERVE
        rows = [row for row in self.rows().values() if row['id'] in ('beside-h3-base', 'beside-h3-turbo-8step')]
        self.assertEqual({Path(row['folder']).is_relative_to(self.disk) for row in rows}, {True, False})
        short = self.apply()['short']
        room[0] += short - 1
        with self.assertRaises(beside_install.NotEnoughDisk):
            self.install('turbo-8step')
        room[0] += 1
        self.install('turbo-8step')

    def test_no_other_place_is_offered_where_it_does_not_help(self):
        self.page.places = None
        self.assertEqual((self.apply()['short'] > 0, self.apply()['elsewhere'], self.page.look_places()), (True, False, False))


if __name__ == '__main__':
    unittest.main()
