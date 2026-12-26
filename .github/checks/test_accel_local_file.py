"""A LoRA file of this computer is put into the LoRA folder, on real drives: a second name on the same one, a copy from another one,
on one whose files have one name only, and of a read-only file. The person's own file is never changed.

    FV_OTHER_DRIVE=<a folder on another drive with hard links> FV_NO_LINKS=<one on a drive without them> python unit_check.py <source> test_accel_local_file

Only the installed model's own check of the finished file is a stand-in: no model is here. Not shown: the window that chooses the file,
a file OneDrive has put away (its folder is only named by the variable OneDrive sets), and a video made with the LoRA."""
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from freevideo_engine import accel_file, accel_link
from freevideo_engine.lora_add import STAGING, AddError
from freevideo_engine.long_paths import io_path

LAYERS = {'diffusion_model.blocks.0.attn.out_proj.lora_A.weight': (16, 7168), 'diffusion_model.blocks.0.attn.out_proj.lora_B.weight': (5376, 16)}
NAME = 'swift-4steps.safetensors'
# Opened so that others may read it and nobody may delete it, as players and synchronising programs do; `alone`: nobody may even read it.
HOLD = '''import ctypes, sys, time
from ctypes import wintypes as w
kernel = ctypes.WinDLL('kernel32', use_last_error=True)
kernel.CreateFileW.argtypes, kernel.CreateFileW.restype = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE], w.HANDLE
handle = kernel.CreateFileW(sys.argv[1], 0x80000000, 0 if sys.argv[2] == 'alone' else 1, None, 3, 0x80, None)
print('no' if handle in (None, w.HANDLE(-1).value) else 'held', flush=True)
time.sleep(600)'''


def lora():
    data = os.urandom(3 * 2**20)
    names = list(LAYERS)
    head = json.dumps({name: dict(dtype='BF16', shape=list(LAYERS[name]), data_offsets=[0, len(data)] if name == names[-1] else [0, 0]) for name in names}).encode()
    return struct.pack('<Q', len(head)) + head + data


class LocalFile(unittest.TestCase):
    def setUp(self):
        self.home = self.room(None)
        self.body = lora()
        self.usable = mock.Mock(return_value=dict(usable=True))
        self.enterContext(mock.patch('freevideo_engine.lora_check.check_installed_file', self.usable))
        self.enterContext(mock.patch.dict(os.environ))
        for name in ('OneDrive', 'OneDriveConsumer', 'OneDriveCommercial'):
            os.environ.pop(name, None)

    def room(self, variable):
        place = os.environ.get(variable) if variable else None
        if variable and not place:
            self.fail('%s names no drive' % variable)
        folder = tempfile.TemporaryDirectory(dir=place, ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        return Path(folder.name).resolve()

    def file(self, folder, name=NAME):
        path = folder / 'mine' / name
        io_path(path.parent).mkdir(parents=True)
        io_path(path).write_bytes(self.body)
        os.utime(io_path(path), (1700000000, 1700000000))
        return path

    def loras(self, folder):
        path = folder / 'loras'
        io_path(path).mkdir(parents=True)
        return path

    def add(self, path, folder):
        """As the page does it: looked at, then put there."""
        links = accel_link.Links(self.home, None, lambda: folder)
        found = links.look_file(str(path))
        row, = found['files']
        self.assertEqual((row['usable'], row['sha256']), (True, hashlib.sha256(self.body).hexdigest()), row)
        return folder / links.place(found, accel_file.Adding())['file']

    def there(self, path, ours, *, same):
        """Theirs as it was, ours whole, one file or two of them, and nothing half-made beside it."""
        self.assertEqual((io_path(path).read_bytes() == self.body, int(io_path(path).stat().st_mtime)), (True, 1700000000), 'their own file was changed')
        self.assertTrue(io_path(ours).read_bytes() == self.body)
        self.assertEqual(os.path.samefile(io_path(path), io_path(ours)), same, 'a second name was %sexpected' % ('' if same else 'not '))
        self.assertEqual([one.name for one in io_path(ours.parent).iterdir()], [ours.name])

    def test_on_the_same_drive_it_takes_no_room_and_stays_when_theirs_is_deleted(self):
        path = self.file(self.home)
        ours = self.add(path, self.loras(self.home))
        self.there(path, ours, same=True)
        path.unlink()
        self.assertTrue(ours.read_bytes() == self.body)

    def test_from_another_drive_it_is_copied(self):
        path = self.file(self.room('FV_OTHER_DRIVE'))
        folder = self.loras(self.home)
        with self.assertRaises(OSError, msg='this is no other drive'):
            os.link(path, folder / 'trial')
        ours = self.add(path, folder)
        self.there(path, ours, same=False)
        path.unlink()
        self.assertTrue(ours.read_bytes() == self.body)

    def test_on_a_drive_whose_files_have_one_name_it_is_copied(self):
        drive = self.room('FV_NO_LINKS')
        path, folder = self.file(drive), self.loras(drive)
        with self.assertRaises(OSError, msg='this drive gives files a second name'):
            os.link(path, folder / 'trial')
        self.there(path, self.add(path, folder), same=False)

    def test_a_read_only_file_is_copied_and_one_that_is_refused_leaves_nothing(self):
        path, folder = self.file(self.home), self.loras(self.home)
        os.chmod(path, stat.S_IREAD)
        self.addCleanup(lambda: path.exists() and os.chmod(path, stat.S_IREAD | stat.S_IWRITE))
        ours = self.add(path, folder)
        self.there(path, ours, same=False)
        self.assertFalse(path.stat().st_mode & stat.S_IWRITE, 'their file is not read-only any more')
        ours.unlink()                                       # a person can delete ours
        self.usable.return_value = dict(usable=False, reason='x')
        with self.assertRaises(AddError) as caught:
            self.add(path, folder)
        self.assertEqual((caught.exception.reason, (folder / STAGING).exists(), list(folder.iterdir())), ('unusable', False, []))
        self.assertTrue(path.read_bytes() == self.body)

    def test_in_a_folder_onedrive_keeps_it_is_copied(self):
        path = self.file(self.home)
        with mock.patch.dict(os.environ, OneDrive=str(path.parent)):
            ours = self.add(path, self.loras(self.home))
        self.there(path, ours, same=False)

    def test_one_another_program_has_open(self):
        path, folder = self.file(self.home), self.loras(self.home)
        for how in ('alone', 'reading'):
            other = subprocess.Popen([sys.executable, '-I', '-c', HOLD, str(path), how], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(other.stdout.readline().strip(), 'held')
                if how == 'alone':
                    with self.assertRaises(AddError) as caught:
                        self.add(path, folder)
                    self.assertEqual((caught.exception.reason, list(folder.iterdir())), ('unreadable', []))
                else:
                    ours = self.add(path, folder)
                    self.assertTrue(ours.read_bytes() == self.body)
            finally:
                other.kill()
                other.wait()
                other.stdout.close()
        self.assertTrue(path.read_bytes() == self.body)
        self.assertFalse((folder / STAGING).exists())

    def test_in_folders_deeper_than_most_programs_reach(self):
        deep = self.home.joinpath(*['a long folder name of forty characters ' + str(number) for number in range(7)])
        path = self.file(deep)
        self.assertGreater(len(str(path)), 260)
        self.there(path, self.add(path, self.loras(deep)), same=True)


if __name__ == '__main__':
    unittest.main()
