"""Models saved on another disk, on a real Windows: a letter that changes, a folder that was deleted, a file another program has open,
and a disk of FAT32. tests/test_beside_places.py has the same cases with stand-ins for the disks."""
import os
from pathlib import Path
import string
import subprocess
import sys
import tempfile
import unittest

from freevideo_engine import beside_install, beside_places
from tests.test_beside_places import Saved, disk_there

PACKAGES = 'pika-8step', 'sparse-attention'


def free_letters():
    return [letter + ':' for letter in reversed(string.ascii_uppercase) if not os.path.exists(letter + ':\\')]


@unittest.skipUnless(sys.platform == 'win32', 'Drive letters need Windows')
class Letters(Saved):
    def setUp(self):
        super().setUp()
        self.there.side_effect = disk_there         # asked of Windows here
        self.first, self.second = free_letters()[:2]

    def connect(self, drive):
        subprocess.run(['subst', drive, str(self.disk)], check=True)
        self.addCleanup(self.disconnect, drive, check=False)

    def disconnect(self, drive, check=True):
        subprocess.run(['subst', drive, '/d'], check=check, capture_output=True)

    def saved_there(self):
        self.install()
        self.connect(self.first)
        self.elsewhere(*PACKAGES, path=self.first + '\\')
        self.install(*PACKAGES)
        self.assertTrue(self.fetched)
        self.assertEqual([str(self.at(name).parent) for name in PACKAGES], [self.first + '\\' + beside_places.FOLDER] * 2)
        self.assertTrue(beside_install.look(self.root, 'h3', PACKAGES)['ready'])

    def paths(self):
        entry = self.machine()['models']['h3']
        return [Path(path) for path in (entry['loras']['pika-8step']['change'], entry['sparse']['path'])]

    def test_a_disk_that_comes_back_under_another_letter_is_found_and_nothing_is_fetched(self):
        self.saved_there()
        self.disconnect(self.first)
        gone = beside_install.look(self.root, 'h3', PACKAGES)
        self.assertEqual((gone['ready'], gone['away']['missing']), (False, False))
        self.connect(self.second)
        beside_install.put_back(self.root)          # as when the program starts
        self.assertEqual([(path.drive, path.is_file()) for path in self.paths()], [(self.second, True)] * 2)
        self.assertEqual(beside_places.read(self.root)['now'], self.second + '\\' + beside_places.FOLDER)
        look = beside_install.look(self.root, 'h3', PACKAGES)
        self.assertEqual((look['ready'], look['away']), (True, None))
        self.install(*PACKAGES)
        self.assertEqual(self.fetched, [])

    def test_a_deleted_folder_is_told_from_a_disk_that_is_not_there(self):
        self.saved_there()
        self.far.rename(self.disk / 'elsewhere')
        place = Path(self.first + '\\' + beside_places.FOLDER)
        self.assertTrue(beside_places.away(self.root, place)['missing'])
        self.disconnect(self.first)
        self.assertFalse(beside_places.away(self.root, place)['missing'])

    def test_a_package_with_an_open_file_stays_whole_and_goes_once_it_is_closed(self):
        self.saved_there()
        before = self.machine()
        with self.paths()[0].open('rb'):
            with self.assertRaises(beside_install.Stopped) as stopped:
                beside_install.remove(self.root, 'h3', 'pika-8step')
        self.assertEqual((stopped.exception.reason, self.machine()), ('in_use', before))
        self.assertTrue(beside_install.look(self.root, 'h3', PACKAGES)['ready'])
        beside_install.remove(self.root, 'h3', 'pika-8step')
        self.assertNotIn('pika-8step', self.machine()['models']['h3'].get('loras') or {})
        self.assertEqual([path.name for path in self.far.iterdir() if 'pika' in path.name], [])


@unittest.skipUnless(sys.platform == 'win32', 'Windows makes and connects this disk')
class SmallFilesOnly(Saved):
    def setUp(self):
        super().setUp()
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)     # Windows may hold the image for a while after it was detached
        self.addCleanup(folder.cleanup)
        self.image, self.drive = Path(folder.name) / 'disk.vhd', free_letters()[0]
        self.addCleanup(self.diskpart, 'detach vdisk', check=False)
        self.diskpart('attach vdisk', 'create partition primary', 'format fs=fat32 quick label=FILMS', 'assign letter=' + self.drive[0],
                      first='create vdisk file="%s" maximum=64 type=expandable')

    def diskpart(self, *lines, first=None, check=True):
        script = self.image.with_suffix('.txt')
        script.write_text('\n'.join([*([first % self.image] if first else []), 'select vdisk file="%s"' % self.image, *lines, 'exit', '']), encoding='ascii')
        done = subprocess.run(['diskpart', '/s', str(script)], capture_output=True, text=True, errors='replace')
        if check and done.returncode:
            raise AssertionError(done.stdout + done.stderr)

    def test_a_disk_that_takes_no_large_files_is_shown_and_cannot_be_chosen(self):
        rows = {row['path'][:2]: row for row in beside_places.here(self.root)}
        self.assertEqual((rows[self.drive]['problem'], rows[self.drive]['here'], rows[self.drive]['own_disk']), ('fat32', False, False))
        self.assertIn('FILMS', rows[self.drive]['name'])
        self.assertEqual(beside_places.one(self.root, self.drive + '\\')['problem'], 'fat32')


if __name__ == '__main__':
    unittest.main()
