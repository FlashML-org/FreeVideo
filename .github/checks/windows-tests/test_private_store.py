"""FreeVideo's own private files: names, the guarded delete, owners, pins and the scan of earlier files."""
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import time
import types
import unittest
from unittest import mock
import zlib

from freevideo_engine import private_refs, private_store as store

UUID = '0123abcd-4567-89ab-cdef-0123456789ab'
HEX = 'a' * 32
HEX2 = 'b' * 32


def png(path, colour_type):
    """A 1x1 PNG of the given colour type: 0 grey (a mask), 2 colour (a picture)."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    channels = {0: 1, 2: 3, 4: 2, 6: 4}[colour_type]

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    raw = b'\x00' + b'\x80' * channels
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, colour_type, 0, 0, 0))
                           + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b''))


def old(path, seconds=30 * 24 * 3600):
    then = time.time() - seconds
    os.utime(path, (then, then))


def tree(base):
    """Every file and folder under ``base``, for asserting what a call left alone."""
    rows = set()
    for parent, folders, files in os.walk(base):
        for leaf in folders + files:
            rows.add(os.path.relpath(os.path.join(parent, leaf), base))
    return rows


class Base(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.top = Path(self.temporary.name)
        self.input = self.top / 'input'
        self.input.mkdir()
        self.root = self.top / 'private-store'
        self.cache = self.top / 'input-cache'
        store._SALTS.clear()

    def upload(self, key=HEX, leaf='holiday photo.png', data=b'picture'):
        path = self.input / 'freevideo' / key / leaf
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path


class NameTests(Base):
    def test_keyed_hash_is_stable_per_installation_and_differs_between_installations(self):
        first = store.name('prompt', 'a cat on a roof', root=self.root)
        self.assertEqual(first, store.name('prompt', 'a cat on a roof', root=self.root))
        self.assertNotIn('cat', first)
        store._SALTS.clear()
        self.assertEqual(first, store.name('prompt', 'a cat on a roof', root=self.root))
        other = self.top / 'other-store'
        self.assertNotEqual(first, store.name('prompt', 'a cat on a roof', root=other))
        self.assertEqual(len((self.root / 'salt').read_bytes()), 32)

    def test_file_name_matches_bytes_name(self):
        path = self.upload(data=b'x' * 3_000_000)
        self.assertEqual(store.name_file('upload', path, root=self.root), store.name('upload', b'x' * 3_000_000, root=self.root))

    def test_only_freevideo_names_are_classified(self):
        ours = {
            'freevideo/%s/clip.mp4' % HEX: ('upload', HEX),
            'freevideo-image-ref/%s.png' % UUID: ('page', UUID),
            'freevideo-image-reference-%s.png' % UUID: ('page', UUID),
            'freevideo-image-mask-%s.png' % UUID: ('page', UUID),
            'freevideo-image/%s.png' % HEX: ('mask', HEX),
            'freevideo/agent/assets/%s.png' % ('c' * 64): ('asset', 'c' * 64),
            'freevideo/agent/assets/.%s.png.json' % ('c' * 64): ('asset', 'c' * 64),
        }
        for relative, expected in ours.items():
            self.assertEqual(store.classify(relative), expected, relative)
        for relative in ('example.png', 'holiday.png', 'freevideo-image/image-20261115-101010-01.jpg',
                         'FreeVideo/%s/clip.mp4' % HEX, 'freevideo/%s/sub/clip.mp4' % HEX, 'freevideo/%s/../x' % HEX,
                         'freevideo/%s' % HEX, '/freevideo/%s/a.png' % HEX, 'freevideo\\%s\\a.png' % HEX,
                         'freevideo/%s/clip.mp4' % HEX.upper(), 'freevideo-image-ref/%s.gif' % UUID,
                         'freevideo/agent/assets/x.png', 'freevideo-image-reference-%s.png.bak' % UUID):
            self.assertIsNone(store.classify(relative), relative)

    def test_redacted_hides_an_uploads_file_name(self):
        line = store.redacted('freevideo/%s/我的照片 holiday.png' % HEX, root=self.root)
        self.assertTrue(line.startswith('freevideo/%s/' % HEX) and line.endswith('.png'))
        self.assertNotIn('holiday', line)
        self.assertNotIn('照片', line)


class SafeRemoveTests(Base):
    def test_removes_one_of_our_files_and_its_empty_folder(self):
        self.upload()
        status, size = store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX)
        self.assertEqual((status, size), ('removed', 7))
        self.assertEqual(tree(self.input), {'freevideo'})

    def test_dry_run_removes_nothing(self):
        self.upload()
        before = tree(self.input)
        self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX, dry_run=True),
                         ('would-remove', 7))
        self.assertEqual(tree(self.input), before)

    def test_never_touches_other_names(self):
        for leaf in ('holiday.png', 'example.png', 'freevideo-image/image-20261115-101010-01.jpg', 'notes/a.txt'):
            path = self.input / leaf
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'user')
        before = tree(self.input)
        for leaf in ('holiday.png', 'example.png', 'freevideo-image/image-20261115-101010-01.jpg', 'notes/a.txt', '../x'):
            self.assertEqual(store.safe_remove(self.input, leaf)[0], 'not-ours')
        self.assertEqual(tree(self.input), before)

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_links_are_never_followed_or_removed(self):
        outside = self.top / 'outside'
        outside.mkdir()
        (outside / 'mine.png').write_bytes(b'user file')
        # A link as the file, and a link as the folder.
        (self.input / 'freevideo' / HEX).mkdir(parents=True)
        os.symlink(outside / 'mine.png', self.input / 'freevideo' / HEX / 'clip.png')
        os.symlink(outside, self.input / 'freevideo' / HEX2)
        self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/clip.png' % HEX)[0], 'link')
        self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/mine.png' % HEX2)[0], 'link')
        self.assertEqual(store.remove_upload(self.input, HEX2)[0], 'link')
        # The whole freevideo folder as a link.
        other = self.top / 'input2'
        other.mkdir()
        os.symlink(outside, other / 'freevideo-image-ref')
        (outside / ('%s.png' % UUID)).write_bytes(b'user')
        self.assertEqual(store.safe_remove(other, 'freevideo-image-ref/%s.png' % UUID)[0], 'link')
        self.assertTrue((outside / 'mine.png').is_file() and (outside / ('%s.png' % UUID)).is_file())
        self.assertTrue(os.path.lexists(self.input / 'freevideo' / HEX / 'clip.png'))

    def test_hard_links_stay(self):
        path = self.upload()
        os.link(path, self.top / 'elsewhere.png')
        self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX)[0], 'hard-link')
        self.assertTrue(path.is_file())

    def test_read_only_files_stay(self):
        path = self.upload()
        path.chmod(stat.S_IREAD)
        self.addCleanup(path.chmod, stat.S_IREAD | stat.S_IWRITE)
        self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX)[0], 'read-only')
        self.assertTrue(path.is_file())

    def test_other_volume_stays(self):
        path = self.upload()
        real = os.lstat

        def lstat(target, *args, **kwargs):
            info = real(target, *args, **kwargs)
            if Path(target) == path:
                values = list(info)
                values[stat.ST_DEV] = info.st_dev + 1
                return os.stat_result(values)
            return info
        with mock.patch.object(store.os, 'lstat', lstat):
            self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX)[0], 'other-volume')
        self.assertTrue(path.is_file())

    def test_in_use_file_stays(self):
        path = self.upload()
        with mock.patch.object(store.os, 'unlink', side_effect=PermissionError):
            self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX)[0], 'in-use')
        self.assertTrue(path.is_file())

    def test_resolving_outside_the_input_folder_stays(self):
        self.upload()
        with mock.patch.object(store.os.path, 'realpath', side_effect=lambda p: str(self.top / 'elsewhere' / Path(p).name)
                               if Path(p).name == 'holiday photo.png' else os.path.abspath(p)):
            self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX)[0], 'outside')

    def test_case_variants_of_our_folders_are_not_ours(self):
        upper = self.input / 'FreeVideo' / HEX / 'a.png'
        upper.parent.mkdir(parents=True)
        upper.write_bytes(b'x')
        if (self.input / 'freevideo').exists():
            self.skipTest('case-insensitive file system: the same folder')
        self.assertEqual(store.safe_remove(self.input, 'FreeVideo/%s/a.png' % HEX)[0], 'not-ours')
        self.assertEqual(store.remove_upload(self.input, HEX)[0], 'gone')
        self.assertTrue(upper.is_file())

    def test_custom_input_folder_with_the_users_pictures(self):
        # ComfyUI pointed at a folder of the user's own: only our folders and names are ever considered.
        pictures = self.top / 'My Pictures'
        for leaf in ('IMG_0001.jpg', 'freevideo-image-reference-x.png', 'freevideo/readme.txt',
                     'freevideo/%s/a.png' % HEX, 'freevideo/%s/b.png' % HEX, 'freevideo-image/%s.png' % HEX2):
            path = pictures / leaf
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'user')
            old(path)
        png(pictures / 'freevideo-image' / ('%s.png' % HEX2), 2)
        old(pictures / 'freevideo-image' / ('%s.png' % HEX2))
        before = tree(pictures)
        summary = store.sweep(pictures, set(), root=self.root, dry_run=False)
        self.assertEqual(summary['files'], 0)
        self.assertEqual(tree(pictures), before)

    def test_long_and_non_ascii_paths(self):
        deep = self.top / ('d' * 120) / ('e' * 120) / 'input'
        deep.mkdir(parents=True)
        leaf = '照片 ' + 'x' * 100 + '.png'
        path = deep / 'freevideo' / HEX / leaf
        path.parent.mkdir(parents=True)
        path.write_bytes(b'x')
        self.assertGreater(len(str(path)), 260)
        self.assertEqual(store.remove_upload(deep, HEX)[:2], ('removed', 1))
        self.assertFalse((deep / 'freevideo' / HEX).exists())

    def test_upload_folder_with_anything_else_is_left_whole(self):
        self.upload()
        (self.input / 'freevideo' / HEX / 'second.png').write_bytes(b'y')
        self.upload(HEX2)
        (self.input / 'freevideo' / HEX2 / 'inner').mkdir()
        before = tree(self.input)
        self.assertEqual(store.remove_upload(self.input, HEX)[0], 'unknown-content')
        self.assertEqual(store.remove_upload(self.input, HEX2)[0], 'unknown-content')
        self.assertEqual(tree(self.input), before)

    @unittest.skipUnless(os.name == 'nt', 'Windows keeps an open file from being deleted')
    def test_a_file_another_program_has_open_stays(self):
        path = self.upload()
        with open(path, 'rb'):
            self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/holiday photo.png' % HEX)[0], 'in-use')
        self.assertTrue(path.is_file())

    @unittest.skipUnless(os.name == 'nt', 'Windows file names ignore case')
    def test_case_variants_on_windows_name_the_same_files_and_nothing_else(self):
        path = self.upload(leaf='Photo.PNG')
        (self.input / 'HOLIDAY.png').write_bytes(b'user')
        self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/photo.png' % HEX)[0], 'removed')
        self.assertFalse(path.exists())
        self.assertEqual(store.safe_remove(self.input, 'holiday.png')[0], 'not-ours')
        self.assertTrue((self.input / 'HOLIDAY.png').is_file())

    @unittest.skipUnless(os.name == 'nt', 'junctions are a Windows feature')
    def test_a_junction_as_a_whole_folder_of_ours_is_never_followed(self):
        import subprocess
        outside = self.top / 'outside'
        (outside / HEX).mkdir(parents=True)
        (outside / HEX / 'mine.png').write_bytes(b'user')
        old(outside / HEX / 'mine.png')
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(self.input / 'freevideo'), str(outside)], check=True,
                       capture_output=True)
        summary = store.sweep(self.input, set(), root=self.root, dry_run=False)
        self.assertEqual(summary['files'], 0)
        self.assertEqual(store.remove_upload(self.input, HEX)[0], 'link')
        self.assertTrue((outside / HEX / 'mine.png').is_file())

    @unittest.skipUnless(os.name == 'nt', 'junctions are a Windows feature')
    def test_junction_is_never_followed(self):
        import subprocess
        outside = self.top / 'outside'
        outside.mkdir()
        (outside / 'mine.png').write_bytes(b'user')
        (self.input / 'freevideo').mkdir()
        subprocess.run(['cmd', '/c', 'mklink', '/J', str(self.input / 'freevideo' / HEX), str(outside)], check=True,
                       capture_output=True)
        self.assertEqual(store.safe_remove(self.input, 'freevideo/%s/mine.png' % HEX)[0], 'link')
        self.assertEqual(store.remove_upload(self.input, HEX)[0], 'link')
        self.assertTrue((outside / 'mine.png').is_file())


class OwnerTests(Base):
    def test_release_removes_only_what_no_one_else_holds(self):
        self.upload(HEX)
        self.upload(HEX2, 'b.png')
        a, b = 'freevideo/%s/holiday photo.png' % HEX, 'freevideo/%s/b.png' % HEX2
        store.hold('image:one', refs=[a, b], names={a: 'holiday photo.png'}, root=self.root)
        store.hold('image:two', refs=[b], root=self.root)
        self.assertEqual(store.owner('image:one', root=self.root)['names'], {a: 'holiday photo.png'})
        summary = store.release('image:one', input_root=self.input, root=self.root)
        self.assertEqual(len(summary['removed']), 1)
        self.assertFalse((self.input / 'freevideo' / HEX).exists())
        self.assertTrue((self.input / 'freevideo' / HEX2 / 'b.png').is_file())
        # Owner files are named by a keyed hash, never by the owner or a file name.
        names = os.listdir(self.root / 'owners')
        self.assertEqual(len(names), 1)
        self.assertNotIn('two', names[0])
        store.release('image:two', input_root=self.input, root=self.root)
        self.assertFalse((self.input / 'freevideo' / HEX2).exists())

    def test_release_keeps_what_other_records_use(self):
        self.upload()
        a = 'freevideo/%s/holiday photo.png' % HEX
        store.hold('cast:c1', refs=[a], root=self.root)
        store.release('cast:c1', input_root=self.input, keep={('upload', HEX)}, root=self.root)
        self.assertTrue((self.input / 'freevideo' / HEX).exists())

    def test_move_hands_a_jobs_files_to_its_work(self):
        a = 'freevideo-image-ref/%s.png' % UUID
        store.hold('job:1', refs=[a], derived=['conditioning/%s/%s.json' % ('1' * 64, '2' * 64)], root=self.root)
        store.move('job:1', 'image:freevideo-image/image-1.jpg', root=self.root)
        self.assertEqual(store.owner('job:1', root=self.root)['refs'], [])
        moved = store.owner('image:freevideo-image/image-1.jpg', root=self.root)
        self.assertEqual(moved['refs'], [a])
        self.assertEqual(len(moved['derived']), 1)

    def test_hold_ignores_names_that_are_not_ours(self):
        store.hold('x', refs=['holiday.png', '../../etc/passwd'], derived=['../x.json'], root=self.root)
        self.assertEqual(store.owner('x', root=self.root), dict(refs=[], derived=[], names={}))

    def test_evict_removes_a_receipt_and_its_payload_when_no_other_receipt_names_it(self):
        identity = '1' * 64
        folder = self.cache / 'conditioning' / identity
        folder.mkdir(parents=True)
        payload = '3' * 64 + '.pt'
        (folder / payload).write_bytes(b'tensor')
        for receipt in ('2' * 64, '4' * 64):
            (folder / (receipt + '.json')).write_text(json.dumps(dict(file=payload)))
        (folder / ('2' * 38 + '-' + '5' * 16 + '.previous.json')).write_text('{}')
        (folder / 'unrelated.txt').write_text('x')
        store.evict(self.cache, 'conditioning/%s/%s.json' % (identity, '2' * 64))
        self.assertEqual(sorted(os.listdir(folder)), sorted([payload, '4' * 64 + '.json', 'unrelated.txt']))
        store.evict(self.cache, 'conditioning/%s/%s.json' % (identity, '4' * 64))
        self.assertEqual(os.listdir(folder), ['unrelated.txt'])

    def test_release_evicts_derived_entries_no_one_else_holds(self):
        identity = '1' * 64
        folder = self.cache / 'refined-text' / identity
        folder.mkdir(parents=True)
        (folder / ('3' * 64 + '.pt')).write_bytes(b'x')
        (folder / ('2' * 64 + '.json')).write_text(json.dumps(dict(file='3' * 64 + '.pt')))
        receipt = 'refined-text/%s/%s.json' % (identity, '2' * 64)
        store.hold('video:a', derived=[receipt], root=self.root)
        store.hold('video:b', derived=[receipt], root=self.root)
        store.release('video:a', cache_root=self.cache, root=self.root)
        self.assertEqual(len(os.listdir(folder)), 2)
        store.release('video:b', cache_root=self.cache, root=self.root)
        self.assertFalse(folder.exists())


class SweepTests(Base):
    def setUp(self):
        super().setUp()
        self.kept = self.upload(HEX, 'kept.png')
        self.unused = self.upload(HEX2, 'unused.png')
        self.fresh = self.upload('c' * 32, 'fresh.png')
        self.page = self.input / 'freevideo-image-ref' / ('%s.png' % UUID)
        self.page.parent.mkdir()
        self.page.write_bytes(b'p')
        self.legacy_page = self.input / ('freevideo-image-mask-%s.png' % UUID.replace('0123', '9999'))
        self.legacy_page.write_bytes(b'p')
        self.mask = self.input / 'freevideo-image' / ('d' * 32 + '.png')
        png(self.mask, 0)
        self.picture = self.input / 'freevideo-image' / ('e' * 32 + '.png')
        png(self.picture, 2)
        self.work = self.input / 'freevideo-image' / 'image-20261115-101010-01.jpg'
        self.work.write_bytes(b'w')
        self.user = self.input / 'my picture.png'
        self.user.write_bytes(b'u')
        for path in (self.kept, self.unused, self.page, self.legacy_page, self.mask, self.picture, self.work, self.user):
            old(path)

    def test_dry_run_lists_without_removing(self):
        self.root.mkdir(exist_ok=True)
        (self.root / 'settings.json').write_text(json.dumps(dict(sweep_delete=False)))
        before = tree(self.input)
        summary = store.sweep(self.input, {('upload', HEX)}, root=self.root)
        self.assertTrue(summary['dry_run'])
        self.assertEqual(tree(self.input), before)
        listed = {row['kind'] for row in summary['items'] if row['status'] == 'would-remove'}
        self.assertEqual(listed, {'upload', 'page', 'mask'})
        self.assertEqual(summary['files'], 4)
        log = (self.root / 'sweep-log.json').read_text(encoding='utf-8')
        self.assertNotIn('unused.png', log)
        self.assertEqual(store.last_sweep(self.root)['files'], 4)

    def test_switched_on_it_removes_only_unreferenced_past_grace(self):
        (self.root).mkdir(exist_ok=True)
        (self.root / 'settings.json').write_text(json.dumps(dict(sweep_delete=True)))
        summary = store.sweep(self.input, {('upload', HEX)}, root=self.root)
        self.assertFalse(summary['dry_run'])
        self.assertTrue(self.kept.is_file() and self.fresh.is_file())
        self.assertFalse(self.unused.exists() or self.unused.parent.exists())
        self.assertFalse(self.page.exists() or self.legacy_page.exists() or self.mask.exists())
        # Works, old colour pictures of the same shape of name and the user's own files stay.
        self.assertTrue(self.picture.is_file() and self.work.is_file() and self.user.is_file())

    def test_pins_and_owners_hold_files(self):
        store.pin('page-0001', ['freevideo/%s/unused.png' % HEX2, 'holiday.png'], root=self.root)
        store.hold('cast:c1', refs=['freevideo-image-ref/%s.png' % UUID], root=self.root)
        summary = store.sweep(self.input, {('upload', HEX)}, root=self.root, dry_run=False)
        self.assertTrue(self.unused.is_file() and self.page.is_file())
        self.assertEqual(summary['files'], 2)
        # A page's newer list replaces its older one; a week-old list no longer holds anything.
        store.pin('page-0001', [], root=self.root)
        self.assertEqual(store.pinned(root=self.root), set())
        store.pin('page-0002', ['freevideo/%s/unused.png' % HEX2], root=self.root, now=time.time() - store.PIN_LIFETIME - 1)
        self.assertEqual(store.pinned(root=self.root), set())

    def test_released_owner_needs_no_grace(self):
        old(self.fresh, 0)
        summary = store.sweep(self.input, {('upload', HEX)}, root=self.root, dry_run=True,
                              released={('upload', 'c' * 32)})
        self.assertEqual([row['status'] for row in summary['items'] if row['path'].startswith('freevideo/' + 'c' * 32)],
                         ['would-remove'])
        self.assertEqual([row['status'] for row in store.sweep(self.input, {('upload', HEX)}, root=self.root)['items']
                          if row['path'].startswith('freevideo/' + 'c' * 32)], [])


class ReferenceScanTests(Base):
    def test_tokens_from_records_in_any_path_spelling(self):
        text = json.dumps({'a': 'C:\\FreeVideo\\ComfyUI\\input\\freevideo\\%s\\x.png' % HEX,
                           'b': '/home/u/input/freevideo/%s/clip.mp4' % HEX2,
                           'c': 'freevideo-image-ref/%s.png' % UUID, 'd': '%s.webp' % ('c' * 64),
                           'e': 'freevideo-image/%s.png' % ('d' * 32)})
        self.assertEqual(private_refs.tokens(text), {('upload', HEX), ('upload', HEX2), ('page', UUID),
                                                     ('asset', 'c' * 64), ('mask', 'd' * 32)})

    def test_scan_reads_works_jobs_cards_and_workflows_but_not_tombstones(self):
        output, user = self.top / 'output', self.top / 'user'
        rows = {output / 'FreeVideo' / '2026-11-15' / ('f' * 32) / 'comfy-request.json': 'freevideo/%s/a.png' % HEX,
                output / 'FreeVideo' / '.agent' / 'jobs' / 'cast' / 'c1.json': 'freevideo/%s/b.png' % HEX2,
                output / 'FreeVideo' / '.agent' / 'jobs' / 'cast' / '.deleted' / 'c2.json': 'freevideo/%s/c.png' % ('c' * 32),
                output / 'FreeVideo' / '.agent' / 'sessions' / 's.jsonl': '%s.png' % ('e' * 64),
                user / 'default' / 'workflows' / 'w.json': 'freevideo-image-ref/%s.png' % UUID}
        for path, text in rows.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({'x': text}))
        found = private_refs.scan(output_root=output, user_root=user)
        self.assertEqual(found, {('upload', HEX), ('upload', HEX2), ('asset', 'e' * 64), ('page', UUID)})

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_an_unreadable_record_fails_the_scan(self):
        output = self.top / 'output'
        (output / 'FreeVideo').mkdir(parents=True)
        os.symlink(self.top / 'nowhere.json', output / 'FreeVideo' / 'linked.json')
        with self.assertRaises(private_refs.ScanIncomplete):
            private_refs.scan(output_root=output)

    def test_queue_rows_hold_files(self):
        queue = mock.Mock()
        queue.get_current_queue_volatile.return_value = ([[0, 'p', {'1': {'inputs': {'image': 'freevideo/%s/a.png' % HEX}}}]], [])
        self.assertEqual(private_refs.scan(queue=queue), {('upload', HEX)})

    def test_run_sweep_keeps_everything_when_a_record_cannot_be_read(self):
        path = self.upload()
        old(path)
        self.root.mkdir(exist_ok=True)
        (self.root / 'settings.json').write_text(json.dumps(dict(sweep_delete=False)))
        with mock.patch.object(private_refs, 'scan', side_effect=private_refs.ScanIncomplete('x')):
            self.assertIsNone(private_refs.run_sweep(input_root=self.input, root=self.root))
        summary = private_refs.run_sweep(input_root=self.input, output_root=self.top / 'output', root=self.root)
        self.assertEqual((summary['files'], summary['dry_run']), (1, True))
        self.assertTrue(path.is_file())

    def test_a_file_named_only_on_a_message_stays_until_its_conversation_is_deleted(self):
        from freevideo_engine.agent.sessions import Sessions
        output = self.top / 'output'
        path = self.upload(leaf='dance.mp4')
        old(path)
        sessions = Sessions(output / 'FreeVideo' / '.agent' / 'sessions')
        sid = sessions.create(client='fixture')['id']
        sessions.append(sid, dict(type='message', text='Move like this.', mid='m1'), by='user',
                        context=dict(files=['input:freevideo/%s/dance.mp4' % HEX]))
        sweep = lambda: private_refs.run_sweep(input_root=self.input, output_root=output, user_root=self.top / 'user', root=self.root)
        self.assertEqual((sweep()['files'], path.is_file()), (0, True))
        sessions.delete(sid)
        self.assertEqual((sweep()['files'], path.exists()), (1, False))


class InstallationShapeTests(Base):
    """An installation shaped like a real one after a day of use (names and sizes only, no pictures): three
    library copies still on cards, eight whose cards the user deleted, four pictures in the input folder itself,
    a fresh upload no record names yet, and a kept video work's upload."""

    def setUp(self):
        super().setUp()
        self.output = self.top / 'output'
        self.cast = self.output / 'FreeVideo' / '.agent' / 'jobs' / 'cast'
        (self.cast / '.deleted').mkdir(parents=True)
        self.kept, self.gone = [], []
        for index in range(11):
            key = '%032x' % (index + 1)
            path = self.upload(key, 'image-20261115-0500%02d-01.jpg' % index, b'j' * (1000 + index))
            old(path, 15 * 3600)
            card = {'card': {'id': 'c%012x' % index, 'kind': 'image', 'name': 'private prompt words',
                             'images': [{'media': {'file': 'freevideo/%s/%s' % (key, path.name)}, 'label': 'other'}]}}
            if index < 3:
                (self.cast / ('c%012x.json' % index)).write_text(json.dumps(card))
                self.kept.append(path)
            else:
                (self.cast / '.deleted' / ('c%012x.json' % index)).write_text(json.dumps(card))
                self.gone.append(path)
        self.root_files = []
        for leaf in ('image-20261115-054244-01.jpg', 'image-20261115-192852-01.jpg', 'image-20261115-195153-01.jpg', 'images.webp'):
            path = self.input / leaf
            path.write_bytes(b'u')
            old(path, 3600)
            self.root_files.append(path)
        # Uploaded a few minutes ago and not yet named by any record: the page is still being used.
        self.fresh = self.upload('f' * 32, 'just-now.png')
        old(self.fresh, 180)
        work = self.output / 'FreeVideo' / '2026-11-15' / ('e' * 32)
        work.mkdir(parents=True)
        self.video = self.upload('d' * 32, 'clip.mp4')
        old(self.video)
        (work / 'comfy-request.json').write_text(json.dumps({'command': ['--media', str(self.input / 'freevideo' / ('d' * 32) / 'clip.mp4')]}))

    def test_the_dry_run_lists_exactly_the_eight_copies_of_deleted_cards(self):
        self.root.mkdir(exist_ok=True)
        (self.root / 'settings.json').write_text(json.dumps(dict(sweep_delete=False)))
        before = tree(self.input)
        summary = private_refs.run_sweep(input_root=self.input, output_root=self.output, user_root=self.top / 'user', root=self.root)
        self.assertTrue(summary['dry_run'])
        self.assertEqual(tree(self.input), before)
        listed = sorted(row['path'].split('/')[1] for row in summary['items'] if row['status'] == 'would-remove')
        self.assertEqual(listed, sorted(p.parent.name for p in self.gone))
        self.assertEqual(summary['files'], 8)
        self.assertEqual(summary['bytes'], sum(p.stat().st_size for p in self.gone))
        log = (self.root / 'sweep-log.json').read_text()
        for secret in ('private prompt', 'image-20261115', 'just-now', 'clip'):
            self.assertNotIn(secret, log)

    def test_switched_on_it_removes_those_eight_and_nothing_else(self):
        self.root.mkdir(exist_ok=True)
        (self.root / 'settings.json').write_text(json.dumps(dict(sweep_delete=True)))
        private_refs.run_sweep(input_root=self.input, output_root=self.output, user_root=self.top / 'user', root=self.root)
        self.assertFalse(any(p.exists() or p.parent.exists() for p in self.gone))
        for path in self.kept + self.root_files + [self.fresh, self.video]:
            self.assertTrue(path.is_file(), path)

    def test_reduced_tombstones_keep_the_same_answer(self):
        noted = {}
        for path in sorted((self.cast / '.deleted').glob('c*.json')):
            record = json.loads(path.read_text())
            noted['upload:' + record['card']['images'][0]['media']['file'].split('/')[1]] = 1
            path.write_text(json.dumps({'card': {'id': record['card']['id'], 'tombstone': True}, 'receipts': []}))
        (self.cast / '.deleted' / 'released.json').write_text(json.dumps(noted))  # agent.cast.RELEASED
        summary = private_refs.run_sweep(input_root=self.input, output_root=self.output, root=self.root)
        self.assertEqual(summary['files'], 8)


class SettingsCleanupTests(InstallationShapeTests):
    def context(self):
        return dict(input_root=self.input, output_root=self.output, user_root=self.top / 'user')

    def test_the_list_then_the_confirmed_clean_up_checks_each_file_again(self):
        listed = private_refs.review(self.context(), root=self.root)
        self.assertEqual(listed['files'], 8)
        tokens = [row['token'] for row in listed['items']]
        # Between the list and the click, a workflow starts using one of them: that one stays.
        held = self.gone[0]
        workflows = self.top / 'user' / 'default' / 'workflows'
        workflows.mkdir(parents=True)
        (workflows / 'w.json').write_text(json.dumps({'image': 'freevideo/%s/%s' % (held.parent.name, held.name)}))
        result = private_refs.clean(self.context(), tokens + ['upload:' + self.kept[0].parent.name, 'page:nonsense'],
                                    root=self.root)
        self.assertEqual(result['removed'], 7)
        self.assertTrue(held.is_file())
        self.assertFalse(any(p.exists() for p in self.gone[1:]))
        for path in self.kept + self.root_files + [self.fresh, self.video]:
            self.assertTrue(path.is_file(), path)
        with self.assertRaises(ValueError):
            private_refs.clean(self.context(), 'all', root=self.root)

    def test_pictures_in_the_input_folder_itself_go_one_by_one_and_only_when_unused(self):
        (self.input / 'example.png').write_bytes(b'comfy sample')
        (self.input / 'notes.txt').write_bytes(b'x')
        names = [row['name'] for row in private_refs.legacy(self.input)]
        self.assertEqual(names, sorted(p.name for p in self.root_files))
        workflows = self.top / 'user' / 'default' / 'workflows'
        workflows.mkdir(parents=True)
        (workflows / 'w.json').write_text(json.dumps({'widgets_values': ['images.webp']}))
        self.assertEqual(private_refs.legacy_delete(self.context(), 'images.webp'), dict(removed=False, reason='in-use'))
        self.assertTrue((self.input / 'images.webp').is_file())
        # One that no creation uses and that the system does not let go is told apart: it was not kept on purpose.
        with mock.patch.object(store.os, 'unlink', side_effect=PermissionError):
            self.assertEqual(private_refs.legacy_delete(self.context(), names[0]), dict(removed=False, reason='locked', freed_bytes=0))
        self.assertTrue((self.input / names[0]).is_file())
        # A canvas card that shows a picture from the input folder by its own name keeps it; an unreadable canvas file
        # keeps every picture.
        from freevideo_engine.canvas_store import CanvasStore
        name = 'image-20261115-192852-01.jpg'
        canvases = CanvasStore(self.top / 'canvas' / 'canvas.db')
        self.addCleanup(canvases.close)
        canvases.create(document=dict(cards=[dict(id='a', type='image', rect=dict(x=0, y=0, w=10, h=10), current='v1',
                                                  versions=[dict(id='v1', ref='input:' + name)])]))
        broken = self.top / 'canvas' / 'broken.db'
        broken.write_bytes(b'not a database' * 100)
        self.assertEqual(private_refs.legacy_delete(dict(self.context(), canvas=canvases.path), name), dict(removed=False, reason='in-use'))
        with self.assertRaises(OSError):
            private_refs.legacy_delete(dict(self.context(), canvas=broken), name)
        self.assertTrue((self.input / name).is_file())
        result = private_refs.legacy_delete(self.context(), 'image-20261115-192852-01.jpg')
        self.assertTrue(result['removed'])
        self.assertFalse((self.input / 'image-20261115-192852-01.jpg').exists())
        for name in ('../outside.png', 'freevideo/%s/x.png' % HEX, 'notes.txt', 'example.png', 'missing.png', None):
            with self.assertRaises(ValueError):
                private_refs.legacy_delete(self.context(), name)
        self.assertTrue((self.input / 'example.png').is_file() and (self.input / 'notes.txt').is_file())

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_a_linked_or_hard_linked_picture_is_not_offered(self):
        outside = self.top / 'mine.png'
        outside.write_bytes(b'user')
        os.symlink(outside, self.input / 'linked.png')
        os.link(self.root_files[0], self.top / 'second-name.jpg')
        names = [row['name'] for row in private_refs.legacy(self.input)]
        self.assertNotIn('linked.png', names)
        self.assertNotIn(self.root_files[0].name, names)
        with self.assertRaises(ValueError):
            private_refs.legacy_delete(self.context(), 'linked.png')
        self.assertTrue(outside.is_file())


    def test_settings_reads_only_the_listed_pictures_and_never_through_a_link(self):
        # What Settings shows of an old reference picture before it is deleted: the listed ones only, as legacy_delete
        # takes them, so the read-only route opens no other file of the input folder.
        (self.input / 'example.png').write_bytes(b'comfy sample')
        (self.input / 'notes.txt').write_bytes(b'x')
        name = self.root_files[0].name
        with private_refs.legacy_open(self.input, name) as (file, kind):
            self.assertEqual(file.read(), self.root_files[0].read_bytes())
        self.assertEqual(kind, private_refs.LEGACY_TYPES[Path(name).suffix.lower()])
        self.assertTrue(self.root_files[0].is_file(), 'reading takes nothing away')
        for other in ('../outside.png', 'freevideo/%s/x.png' % HEX, 'notes.txt', 'example.png', 'missing.png', '', '.', '..',
                      None, 5, name.upper() if name.upper() != name else 'X' + name):
            with self.assertRaises(LookupError, msg=repr(other)):
                with private_refs.legacy_open(self.input, other):
                    pass

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_a_picture_swapped_for_a_link_after_the_list_is_not_read(self):
        outside = self.top / 'mine.png'
        outside.write_bytes(b'user')
        os.symlink(outside, self.input / 'linked.png')
        with self.assertRaises(LookupError):
            with private_refs.legacy_open(self.input, 'linked.png'):
                pass
        # Listed a moment ago, a link now: the open does not follow it.
        name = self.root_files[0].name
        listed = private_refs.legacy(self.input)
        self.root_files[0].unlink()
        os.symlink(outside, self.input / name)
        with mock.patch.object(private_refs, 'legacy', return_value=listed), self.assertRaises(LookupError):
            with private_refs.legacy_open(self.input, name):
                pass
        # A hard link made after the list: two names, not read.
        other = self.root_files[1]
        listed = private_refs.legacy(self.input)
        os.link(other, self.top / 'second-name.jpg')
        with mock.patch.object(private_refs, 'legacy', return_value=listed), self.assertRaises(LookupError):
            with private_refs.legacy_open(self.input, other.name):
                pass


class AgentFileTests(Base):
    def setUp(self):
        super().setUp()
        self.output = self.top / 'output'
        self.sessions = self.output / 'FreeVideo' / '.agent' / 'sessions'
        self.sessions.mkdir(parents=True)
        self.name = 'c' * 64 + '.png'
        assets = self.input / 'freevideo' / 'agent' / 'assets'
        assets.mkdir(parents=True)
        (assets / self.name).write_bytes(b'chat picture')
        (assets / ('.' + self.name + '.json')).write_text(json.dumps({'original_name': '我的照片.png'}))
        (assets / ('d' * 64 + '.png')).write_bytes(b'other')

    def context(self):
        return dict(input_root=self.input, output_root=self.output)

    def test_a_deleted_conversations_pictures_go_once_no_other_record_names_them(self):
        (self.sessions / 's2.jsonl').write_text(json.dumps({'attachments': [{'name': self.name}]}) + '\n')
        with mock.patch.object(store, 'store_root', lambda root=None: self.root):
            self.assertEqual(private_refs.release_attachments(self.context(), [self.name, '../x.png']), 0)
            self.assertTrue((self.input / 'freevideo' / 'agent' / 'assets' / self.name).is_file())
            (self.sessions / 's2.jsonl').unlink()
            self.assertEqual(private_refs.release_attachments(self.context(), [self.name]), 2)
        assets = self.input / 'freevideo' / 'agent' / 'assets'
        self.assertEqual(sorted(os.listdir(assets)), ['d' * 64 + '.png'])

    def test_sessions_name_the_pictures_a_deleted_conversation_had(self):
        from freevideo_engine.agent.sessions import Sessions
        sessions = Sessions(self.sessions)
        sid = sessions.create(title='Work', client='writer')['id']
        sessions.append(sid, dict(type='message', text='see %s' % self.name), by='user')
        self.assertEqual(sessions.delete(sid), [self.name])

    def test_agent_folders_are_listed_by_card_and_kept_while_a_record_names_them(self):
        folder = self.input / 'freevideo' / 'agent' / 'c0123456789ab' / 'ref-j1'
        folder.mkdir(parents=True)
        (folder / 'front.png').write_bytes(b'x')
        old(folder / 'front.png')
        self.assertEqual(store.classify('freevideo/agent/c0123456789ab/ref-j1/front.png'), ('agent', 'c0123456789ab'))
        self.assertEqual(private_refs.tokens('"freevideo/agent/c0123456789ab/ref-j1/front.png"'), {('agent', 'c0123456789ab')})
        summary = store.sweep(self.input, {('agent', 'c0123456789ab')}, root=self.root, dry_run=False)
        self.assertTrue((folder / 'front.png').is_file())
        summary = store.sweep(self.input, set(), root=self.root, dry_run=False)
        self.assertFalse((folder / 'front.png').exists())
        self.assertFalse((self.input / 'freevideo' / 'agent' / 'c0123456789ab').exists())
        self.assertTrue((self.input / 'freevideo' / 'agent' / 'assets').is_dir())

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    def test_an_agent_folder_holding_a_link_is_left_whole(self):
        folder = self.input / 'freevideo' / 'agent' / 'j1'
        folder.mkdir(parents=True)
        (folder / 'a.png').write_bytes(b'x')
        old(folder / 'a.png')
        os.symlink(self.top, folder / 'out')
        store.sweep(self.input, set(), root=self.root, dry_run=False)
        self.assertTrue((folder / 'a.png').is_file())


class CacheTests(Base):
    def test_usage_and_clear_take_only_the_caches_own_files(self):
        cache = self.top / 'input-cache'
        (cache / 'conditioning' / ('1' * 64)).mkdir(parents=True)
        (cache / 'conditioning' / ('1' * 64) / 'a.pt').write_bytes(b'x' * 10)
        (cache / 'depth-cache' / 'k').mkdir(parents=True)
        (cache / 'depth-cache' / 'k' / 'depth.mp4').write_bytes(b'y' * 5)
        mine = self.top / 'mine.txt'
        mine.write_bytes(b'user')
        if os.name != 'nt':
            os.symlink(mine, cache / 'link.txt')
            os.symlink(self.top, cache / 'folder-link')
        os.link(mine, cache / 'hard.txt')
        self.assertEqual(store.cache_usage([cache, None]), dict(files=2, bytes=15))
        self.assertEqual(store.clear_cache([cache]), 15)
        self.assertTrue(mine.is_file())
        self.assertFalse((cache / 'conditioning').exists())
        self.assertTrue((cache / 'hard.txt').exists())

    def test_cached_encodings_holding_the_prompt_as_text_are_removed(self):
        torch = __import__('importlib').util.find_spec('torch') and __import__('torch')
        if not torch:
            self.skipTest('needs torch')
        cache, tuning = self.top / 'input-cache', self.top / 'tuning'
        folder = cache / 'conditioning' / ('1' * 64)
        folder.mkdir(parents=True)
        torch.save({'prompt_embeds': torch.zeros(1), 'prompt': 'a private prompt'}, folder / ('2' * 64 + '.pt'))
        (folder / ('3' * 64 + '.json')).write_text(json.dumps({'file': '2' * 64 + '.pt'}))
        torch.save({'prompt_embeds': torch.zeros(1)}, folder / ('4' * 64 + '.pt'))
        (folder / ('5' * 64 + '.json')).write_text(json.dumps({'file': '4' * 64 + '.pt'}))
        (tuning / 'conditioning').mkdir(parents=True)
        torch.save({'prompt': 'another'}, tuning / 'conditioning' / ('6' * 64 + '.pt'))
        torch.save({'prompt_embeds': torch.zeros(1)}, tuning / 'conditioning' / ('7' * 64 + '.pt'))
        self.assertEqual(store.purge_prompt_text(cache, tuning), 2)
        self.assertEqual(sorted(os.listdir(folder)), sorted(['4' * 64 + '.pt', '5' * 64 + '.json']))
        self.assertEqual(os.listdir(tuning / 'conditioning'), ['7' * 64 + '.pt'])
        for path in cache.rglob('*.pt'):
            self.assertNotIn(b'a private prompt', path.read_bytes())

    def test_prompts_of_deleted_works_are_named_back_to_the_page_by_hash_only(self):
        store.forget_prompts({store.name('prompt', 'a red kite', root=self.root)}, root=self.root)
        text = (self.root / 'forgotten.json').read_text()
        self.assertNotIn('kite', text)
        self.assertEqual(store.forgotten(['a red kite', 'other', ' a red kite ', None], root=self.root), [0, 2])
        later = time.time() + store.FORGOTTEN_DAYS * 86400 + 1
        self.assertEqual(store.forgotten(['a red kite'], root=self.root, now=later), [])


class FailedRunTests(Base):
    def run_folder(self, number, status, *, age=8 * 24 * 3600, extra=None, success=False):
        folder = self.top / 'output' / 'FreeVideo' / '2026-11-01' / ('%032x' % number)
        folder.mkdir(parents=True)
        (folder / 'comfy-request.json').write_text(json.dumps({'status': status}))
        (folder / 'prompt.txt').write_text('a private prompt')
        (folder / 'first.png').write_bytes(b'copy of a reference')
        if success:
            (folder / 'video.mp4').write_bytes(b'v')
            (folder / 'video.request.json').write_text(json.dumps({'success': True}))
        if extra:
            (folder / extra).write_text('not FreeVideo\'s')
        for path in [*folder.iterdir(), folder]:
            old(path, age)
        return folder

    def test_folders_of_failed_requests_are_listed_and_removed_only_when_confirmed(self):
        failed = self.run_folder(1, 'failed')
        cancelled = self.run_folder(2, 'cancelled')
        recent = self.run_folder(3, 'failed', age=3600)
        foreign = self.run_folder(4, 'failed', extra='notes.txt')
        saved = self.run_folder(5, 'failed', success=True)
        running = self.run_folder(6, 'running')
        context = dict(input_root=self.input, output_root=self.top / 'output')
        with mock.patch.object(store, 'store_root', lambda root=None: self.root):
            listed = private_refs.review(context)
            tokens = sorted(row['token'] for row in listed['items'] if row['kind'] == 'run')
            self.assertEqual(tokens, ['run:2026-11-01/%032x' % 1, 'run:2026-11-01/%032x' % 2])
            self.root.mkdir(exist_ok=True)
            (self.root / 'settings.json').write_text(json.dumps(dict(sweep_delete=False)))
            summary = private_refs.run_sweep(input_root=self.input, output_root=self.top / 'output')
            self.assertEqual(summary['files'], 2)
            self.assertTrue(failed.exists() and cancelled.exists())
            result = private_refs.clean(context, tokens[:1] + ['run:2026-11-01/%032x' % 3, 'run:../x'])
        self.assertEqual(result['removed'], 1)
        self.assertFalse(failed.exists())
        for folder in (cancelled, recent, foreign, saved, running):
            self.assertTrue(folder.is_dir(), folder)

    def test_the_cleanup_removes_failed_request_folders_on_its_own(self):
        failed = self.run_folder(1, 'failed')
        cancelled = self.run_folder(2, 'cancelled')
        recent = self.run_folder(3, 'failed', age=3600)
        saved = self.run_folder(5, 'failed', success=True)
        with mock.patch.object(store, 'store_root', lambda root=None: self.root):
            summary = private_refs.run_sweep(input_root=self.input, output_root=self.top / 'output')
        self.assertFalse(summary['dry_run'])
        self.assertFalse(failed.exists() or cancelled.exists())
        self.assertTrue(recent.is_dir() and saved.is_dir())


class AdoptTests(Base):
    def test_a_draft_becomes_one_kept_copy_and_its_name_goes(self):
        draft = 'freevideo-draft/%s.jpg' % UUID
        (self.input / 'freevideo-draft').mkdir()
        (self.input / draft).write_bytes(b'front view')
        kept = store.adopt(self.input, draft, root=self.root)
        self.assertEqual(kept, 'freevideo/%s/media.jpg' % store.name('upload.jpg', b'front view', root=self.root)[:32])
        self.assertEqual((self.input / kept).read_bytes(), b'front view')
        self.assertFalse((self.input / draft).exists())
        again = 'freevideo-draft/%s.jpg' % UUID.replace('0123', '4567')
        (self.input / again).write_bytes(b'front view')
        self.assertEqual(store.adopt(self.input, again, root=self.root), kept)
        self.assertFalse((self.input / again).exists())
        for bad in ('holiday.jpg', 'freevideo/%s/x.png' % HEX, '../x'):
            with self.assertRaises(ValueError):
                store.adopt(self.input, bad, root=self.root)


class TempTests(Base):
    def test_left_working_folders_go_after_an_hour_and_nothing_else(self):
        temp = self.top / 'tmp'
        temp.mkdir()
        stale = temp / 'freevideo-h3img-abc123'
        stale.mkdir()
        (stale / 'picture-1.png').write_bytes(b'p')
        (stale / 'prompt.txt').write_text('a private prompt')
        fresh = temp / 'freevideo-h3ref-def456'
        fresh.mkdir()
        (fresh / 'picture-1.png').write_bytes(b'p')
        other = temp / 'someone-else-h3img'
        other.mkdir()
        (other / 'x').write_bytes(b'x')
        for path in (stale / 'picture-1.png', stale / 'prompt.txt', stale, other / 'x', other):
            old(path, 2 * 3600)
        if os.name != 'nt':
            linked = temp / 'freevideo-h3ref-linked'
            linked.mkdir()
            mine = self.top / 'mine.png'
            mine.write_bytes(b'user')
            os.symlink(mine, linked / 'picture-1.png')
            old(linked, 2 * 3600)
        self.assertEqual(store.clean_temp(folder=temp), 1)
        self.assertFalse(stale.exists())
        self.assertTrue((fresh / 'picture-1.png').is_file() and (other / 'x').is_file())
        if os.name != 'nt':
            self.assertTrue(mine.is_file() and os.path.lexists(linked / 'picture-1.png'))


    def test_folders_of_a_prompts_rewriting_its_encoding_and_a_voice_sample_go_as_well(self):
        temp = self.top / 'tmp'
        temp.mkdir()
        def folder(name, *files):
            (temp / name).mkdir()
            for file in files:
                (temp / name / file).write_bytes(b'x')
                old(temp / name / file, 2 * 3600)
            old(temp / name, 2 * 3600)
            return name
        for name in ('freevideo-h3cond-ab12', 'freevideo-prompt-ab12', 'freevideo-helper-ab12', 'freevideo-voice-ab12'):
            folder(name, 'x.bin')
        folder('voice-clean-ab12cd34', 'dialogue.wav', 'music.wav')
        kept = {folder('voice-clean-ab12cd35', 'dialogue.wav', 'my notes.txt'), folder('voice-clean-of-mine', 'dialogue.wav'), folder('freevideo-films', 'x.mp4')}
        self.assertEqual(store.clean_temp(folder=temp), 5)
        self.assertEqual({path.name for path in temp.iterdir()}, kept)


@unittest.skipUnless(__import__('importlib').util.find_spec('aiohttp'), 'aiohttp comes with ComfyUI')
class ViewHeaderTests(unittest.IsolatedAsyncioTestCase):
    async def test_comfyui_views_are_checked_again_on_every_use(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        app = web.Application()
        server = types.SimpleNamespace(app=app, routes=web.RouteTableDef())

        async def view(request):
            return web.Response(body=b'picture')

        async def other(request):
            return web.Response(body=b'x', headers={'Cache-Control': 'public, max-age=60'})
        app.router.add_get('/view', view)
        app.router.add_get('/api/view', view)
        app.router.add_get('/other', other)
        private_refs.register_routes(server, web, None, lambda: {})
        app.add_routes(server.routes)
        client = TestClient(TestServer(app, host='127.0.0.1'))
        await client.start_server()
        try:
            for path in ('/view', '/api/view'):
                reply = await client.get(path, params={'filename': 'a.png', 'type': 'input'})
                self.assertEqual(reply.headers['Cache-Control'], 'private, no-cache')
            reply = await client.get('/other')
            self.assertEqual(reply.headers['Cache-Control'], 'public, max-age=60')
        finally:
            await client.close()


@unittest.skipUnless(__import__('importlib').util.find_spec('aiohttp'), 'aiohttp comes with ComfyUI')
class LegacyViewRouteTests(unittest.IsolatedAsyncioTestCase):
    """GET /freevideo/private/legacy-view?name=: an old reference picture for Settings to show, on either host (the page
    service has no /view). Read-only, the listed names only, never kept by the browser."""

    async def asyncSetUp(self):
        from aiohttp import web
        from aiohttp.test_utils import TestClient, TestServer
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.input = Path(self.temp.name) / 'input'
        (self.input / 'freevideo' / HEX).mkdir(parents=True)
        (self.input / 'holiday.jpg').write_bytes(b'\xff\xd8holiday')
        (self.input / 'cat.webp').write_bytes(b'RIFFcat')
        (self.input / 'example.png').write_bytes(b'comfy sample')
        (self.input / 'notes.txt').write_bytes(b'x')
        (self.input / 'freevideo' / HEX / 'media.png').write_bytes(b'upload')
        (Path(self.temp.name) / 'outside.png').write_bytes(b'outside')
        app = web.Application()
        server = types.SimpleNamespace(app=app, routes=web.RouteTableDef())
        private_refs.register_routes(server, web, None, lambda: dict(input_root=str(self.input)))
        app.add_routes(server.routes)
        self.client = TestClient(TestServer(app, host='127.0.0.1'))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_a_listed_picture_is_shown_and_not_kept(self):
        for name, body, kind in (('holiday.jpg', b'\xff\xd8holiday', 'image/jpeg'), ('cat.webp', b'RIFFcat', 'image/webp')):
            reply = await self.client.get('/freevideo/private/legacy-view', params={'name': name})
            self.assertEqual(reply.status, 200, name)
            self.assertEqual(await reply.read(), body)
            self.assertEqual(reply.headers['Content-Type'], kind)
            self.assertEqual(reply.headers['Cache-Control'], 'no-store')
            self.assertEqual(reply.headers['X-Content-Type-Options'], 'nosniff')
        self.assertTrue((self.input / 'holiday.jpg').is_file())

    async def test_nothing_else_in_the_input_folder(self):
        for name in ('example.png', 'notes.txt', 'missing.png', '../outside.png', 'freevideo/%s/media.png' % HEX,
                     'freevideo', '', '..'):
            reply = await self.client.get('/freevideo/private/legacy-view', params={'name': name})
            self.assertEqual(reply.status, 404, name)
            self.assertNotIn(b'outside', await reply.read())
        reply = await self.client.get('/freevideo/private/legacy-view')
        self.assertEqual(reply.status, 404)

    async def test_no_path_reaches_outside_the_listed_names(self):
        outside = Path(self.temp.name) / 'outside.png'
        raw = ('..%2foutside.png', '..%2Foutside.png', 'freevideo%2f' + HEX + '%2fmedia.png', '%2e%2e%2foutside.png',
               '..%5coutside.png', '..%5c..%5coutside.png')
        for name in ('../outside.png', '..\\outside.png', str(outside), outside.as_uri(), './holiday.jpg', 'holiday.jpg/',
                     'holiday.jpg\x00.png', 'HOLIDAY.JPG', ' holiday.jpg'):
            reply = await self.client.get('/freevideo/private/legacy-view', params={'name': name})
            self.assertEqual(reply.status, 404, repr(name))
            self.assertNotIn(b'outside', await reply.read())
        for query in raw:
            reply = await self.client.get('/freevideo/private/legacy-view?name=' + query)
            self.assertEqual(reply.status, 404, query)
            self.assertNotIn(b'outside', await reply.read())

    @unittest.skipIf(os.name == 'nt', 'symlinks need privileges on Windows')
    async def test_a_link_in_the_input_folder_is_not_followed(self):
        os.symlink(Path(self.temp.name) / 'outside.png', self.input / 'link.png')
        os.symlink(self.input / 'holiday.jpg', self.input / 'inner.jpg')
        for name in ('link.png', 'inner.jpg'):
            reply = await self.client.get('/freevideo/private/legacy-view', params={'name': name})
            self.assertEqual(reply.status, 404, name)
            self.assertNotIn(b'outside', await reply.read())

    async def test_an_answer_is_never_kept_by_a_shared_cache(self):
        for name, status in (('holiday.jpg', 200), ('missing.png', 404), ('notes.txt', 404)):
            reply = await self.client.get('/freevideo/private/legacy-view', params={'name': name})
            self.assertEqual(reply.status, status, name)
            self.assertEqual(reply.headers.get('Cache-Control'), 'no-store', name)
            self.assertNotIn('public', reply.headers.get('Cache-Control', ''))

    async def test_another_site_cannot_show_or_probe_a_picture(self):
        # Another site's page could put the address in an <img> and learn from it whether a name is there; the browser
        # says where a request comes from (Sec-Fetch-Site), and only the page's own requests (or a typed address) read.
        for site, status in (('cross-site', 403), ('same-site', 403), ('same-origin', 200), ('none', 200), (None, 200)):
            headers = {} if site is None else {'Sec-Fetch-Site': site}
            for name in ('holiday.jpg', 'missing.png'):
                reply = await self.client.get('/freevideo/private/legacy-view', params={'name': name}, headers=headers)
                expected = status if status == 403 or name == 'holiday.jpg' else 404
                self.assertEqual(reply.status, expected, (site, name))
                if expected != 200:
                    self.assertNotIn(b'holiday', await reply.read())

    async def test_another_device_is_not_offered_these_pictures(self):
        # Through the access proxy the three calls are not there, so Settings on that device leaves the group out.
        from freevideo_engine.proxy_identity import HEADER
        for headers, status in (({HEADER: 'x'}, 404), ({}, 200)):
            reply = await self.client.get('/freevideo/private/legacy', headers=headers)
            self.assertEqual(reply.status, status)
            self.assertEqual(reply.headers['Cache-Control'], 'no-store')
            reply = await self.client.get('/freevideo/private/legacy-view', params={'name': 'holiday.jpg'}, headers=headers)
            self.assertEqual(reply.status, status)
        reply = await self.client.post('/freevideo/private/legacy-delete', json=dict(name='holiday.jpg'), headers={HEADER: 'x'})
        self.assertEqual(reply.status, 404)
        self.assertTrue((self.input / 'holiday.jpg').is_file())

    async def test_it_only_reads(self):
        for method in ('POST', 'PUT', 'DELETE'):
            reply = await self.client.request(method, '/freevideo/private/legacy-view', params={'name': 'holiday.jpg'})
            self.assertEqual(reply.status, 405, method)
        self.assertTrue((self.input / 'holiday.jpg').is_file())


if __name__ == '__main__':
    unittest.main()
