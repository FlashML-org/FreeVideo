"""Independent review of fd793a36..ad162192, retained as safety regressions.

Tiny ZIPs only. Temporary data uses the default tempfile location. The mocks below
control interruption/race timing, not package identity or selection results.
Windows-only checks are runnable unchanged in a checkout on Windows.
"""
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import zipfile

from freevideo_engine import offline_packages as packs
from freevideo_engine import package_cleanup as cleanup
from freevideo_engine import package_layout as layout
from freevideo_engine.long_paths import io_path, path_chars, plain
from tests import test_short_package_layout as layout_fixtures

REPO = Path(__file__).resolve().parents[1]


class ReviewShortLayoutTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='review-short-')
        self.addCleanup(directory.cleanup)
        # Imports resolve paths; Windows may supply a temporary folder by its 8.3 name.
        self.root = Path(os.path.realpath(directory.name))
        self.destination = self.root / 'chosen'

    def parent_module(self, name):
        """History is optional only for assertions about the parent's behavior."""
        try:
            source = subprocess.check_output(
                ['git', 'show', 'fd793a36:freevideo_engine/' + name + '.py'],
                cwd=REPO, stderr=subprocess.PIPE)
        except (OSError, subprocess.CalledProcessError):
            self.skipTest('needs the repository history')
        module = types.ModuleType('freevideo_engine.review_parent_' + name)
        module.__package__ = 'freevideo_engine'
        module.__file__ = str(REPO / 'freevideo_engine' / (name + '.py'))
        # The parent's own module still names what the current portable.py no longer has (ad71aca82e dropped the copy of
        # ComfyUI's library): give it the parent's constant for the import, then take it away again.
        from freevideo_engine import portable
        given = not hasattr(portable, 'ENCODER_LIBRARY')
        if given:
            portable.ENCODER_LIBRARY = ('comfy/', 'utils/', 'folder_paths.py', 'node_helpers.py', 'LICENSE')
        try:
            exec(compile(source, 'fd793a36:' + name + '.py', 'exec'), module.__dict__)
        finally:
            if given:
                del portable.ENCODER_LIBRARY
        return module

    def archive(self, contents=None, *, runtime=False, raw_transform=lambda raw: raw,
                name='tiny.zip'):
        contents = contents or {'models/a': b'A'}
        rows = [dict(path=key, bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
                for key, body in contents.items()]
        value = (dict(schema_version=2, runtime_id=packs.runtime_id(), files=rows,
                      configuration=dict(python='python/python.exe', comfy='ComfyUI'))
                 if runtime else dict(schema_version=1, kind='models', variant='common', files=rows))
        marker = 'runtime.json' if runtime else 'offline-package.json'
        raw = raw_transform(json.dumps(value, indent=2).encode('utf-8'))
        out = self.root / name
        with zipfile.ZipFile(io_path(out), 'w') as archive:
            for key, body in {**contents, marker: raw}.items():
                archive.writestr(packs.PREFIX + key, body)
        return out

    def legacy(self, archive):
        return layout_fixtures.ShortPackageLayoutTests.legacy(self, archive, self.destination)

    def engine_after(self, *paths):
        engine = self.destination / 'engine'
        io_path(engine).mkdir(parents=True, exist_ok=True)
        machine = io_path(engine) / 'machine.json'
        machine.write_text('{}', encoding='utf-8')
        for path in paths:
            os.utime(io_path(path), (100, 100))
        os.utime(machine, (200, 200))
        return engine

    def test_foreign_manifest_is_not_package_ownership(self):
        foreign = self.destination / '.fv' / 'customer-project'
        inner = foreign / 'w'
        inner.mkdir(parents=True)
        (inner / 'offline-package.json').write_text('{}', encoding='utf-8')
        user_file = foreign / 'irreplaceable.txt'
        user_file.write_bytes(b'personal data')
        engine = self.engine_after(foreign, inner)
        with self.subTest(version='parent'):
            parent_cleanup = self.parent_module('package_cleanup')
            self.assertEqual(parent_cleanup.prune_packages(engine, running=[])['removed'], [])
        listed = list(cleanup.packages(foreign.parent))
        preview = cleanup.prune_packages(engine, running=[], dry_run=True)
        result = cleanup.prune_packages(engine, running=[])
        self.assertEqual(listed, [])
        self.assertEqual(preview['removed'], [])
        self.assertEqual(result['removed'], [])
        self.assertTrue(user_file.exists(),
                        'Foreign project was listed, previewed and deleted: %r / %r / %r'
                        % (listed, preview['removed'], result['removed']))

    def test_unknown_foreign_prefix_is_skipped_and_never_cleaned(self):
        archive = self.archive()
        identity = packs.inspect_archive(archive)['id']
        foreign = self.destination / '.fv' / identity[:8]
        foreign.mkdir(parents=True)
        (foreign / 'keep').write_bytes(b'foreign content')
        imported = Path(packs.import_archive(archive, self.destination)['root'])
        self.assertEqual(imported.parent.name, identity[:12])
        engine = self.engine_after(foreign)
        cleanup.prune_packages(engine, running=[])
        self.assertEqual((foreign / 'keep').read_bytes(), b'foreign content')

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink; Windows junction checks differ')
    def test_cleanup_does_not_follow_short_container_symlink(self):
        foreign = self.root / 'other-program' / 'customer-project'
        inner = foreign / 'w'
        inner.mkdir(parents=True)
        (inner / 'offline-package.json').write_text('{}', encoding='utf-8')
        user_file = foreign / 'keep.txt'
        user_file.write_bytes(b'outside the chosen folder')
        self.destination.mkdir()
        (self.destination / '.fv').symlink_to(foreign.parent, target_is_directory=True)
        engine = self.engine_after(foreign, inner)
        with self.subTest(version='parent'):
            parent_cleanup = self.parent_module('package_cleanup')
            self.assertEqual(parent_cleanup.prune_packages(engine, running=[])['removed'], [])
        preview = cleanup.prune_packages(engine, running=[], dry_run=True)
        result = cleanup.prune_packages(engine, running=[])
        self.assertTrue(user_file.exists(), 'Deleted through .fv symlink: %r / %r'
                        % (preview['removed'], result['removed']))

    def test_regular_file_container_terminates_without_retry_loop(self):
        archive = self.archive()
        self.destination.mkdir()
        (self.destination / '.fv').write_bytes(b'customer file')
        attempts = []
        reserve = packs.reserve_root
        class StopReviewLoop(Exception):
            pass
        def bounded(root, value):
            attempts.append(plain(root))
            if len(attempts) == 5:
                raise StopReviewLoop()
            return reserve(root, value)
        with patch.object(packs, 'reserve_root', bounded):
            try:
                packs.import_archive(archive, self.destination, cancelled=lambda: True)
            except (ValueError, InterruptedError, FileExistsError, StopReviewLoop):
                pass
        self.assertEqual((self.destination / '.fv').read_bytes(), b'customer file')
        self.assertLessEqual(len(attempts), 1,
                             'Same root retried even after cancellation: %r' % attempts)

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink timing; see Windows instructions in REVIEW.md')
    def test_failed_import_does_not_append_log_through_foreign_symlink(self):
        archive = self.archive()
        outside = self.root / 'other-program'
        outside.mkdir()
        log = outside / 'import-errors.log'
        log.write_bytes(b'customer log\n')
        self.destination.mkdir()
        (self.destination / '.fv').symlink_to(outside, target_is_directory=True)
        importer = packs.Importer()
        importer.start([archive], self.destination)
        importer.thread.join(5)
        self.assertFalse(importer.busy)
        self.assertEqual(importer.state['status'], 'error')
        self.assertIn('must not redirect', importer.state['error'])
        self.assertEqual(log.read_bytes(), b'customer log\n',
                         'The rejected redirect was nevertheless used by the error writer')

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink timing; use a junction on Windows')
    def test_container_redirect_after_preflight_does_not_write_outside(self):
        archive = self.archive()
        outside = self.root / 'other-program'
        outside.mkdir()
        reserve = packs.reserve_root
        def switch(root, value):
            root.parent.parent.parent.mkdir(parents=True, exist_ok=True)
            if root.parent.parent.exists():
                root.parent.parent.rename(self.destination / 'preflight-container')
            root.parent.parent.symlink_to(outside, target_is_directory=True)
            return reserve(root, value)
        with patch.object(packs, 'reserve_root', switch):
            try:
                packs.import_archive(archive, self.destination)
            except (ValueError, OSError):
                pass
        self.assertEqual(list(outside.iterdir()), [],
                         'Reservation and extraction followed a container swapped after selection')

    def test_failed_identity_receipt_does_not_exhaust_all_prefixes(self):
        archive = self.archive()
        identity = packs.inspect_archive(archive)['id']
        for _ in range(15):
            with patch.object(packs, 'save', side_effect=OSError(errno.ENOSPC, 'full during reservation')):
                with self.assertRaises(OSError):
                    packs.import_archive(archive, self.destination)
        try:
            row = packs.import_archive(archive, self.destination)
        except ValueError as error:
            self.fail('Space restored, but 15 failed receipt writes permanently occupied all prefixes: %s; %r'
                      % (error, sorted(p.name for p in (self.destination / '.fv').iterdir())))
        self.assertEqual((io_path(row['root']) / 'models/a').read_bytes(), b'A')
        self.assertEqual(Path(row['root']).parent.name, identity[:8])

    def test_killed_before_receipt_resumes_same_empty_reservation(self):
        archive = self.archive()
        expected = layout.select_root(self.destination, packs.inspect_archive(archive)['id'])
        expected.mkdir(parents=True)  # Process died after mkdir(w), before saving identity.
        resumed = Path(packs.import_archive(archive, self.destination)['root'])
        self.assertEqual(resumed, expected,
                         'Empty unidentified reservation leaked; retry allocates another prefix')

    def test_same_package_race_before_identity_receipt_does_not_duplicate(self):
        archive = self.archive()
        save = packs.save
        waiting, resume, second_attempting, second_acquired = (threading.Event() for _ in range(4))
        roots, errors = [], []
        first = [True]
        def pause_first_receipt(path, value, **options):
            if first[0] and value == {'package_id': packs.inspect_archive(archive)['id']}:
                first[0] = False
                waiting.set()
                if not resume.wait(5):
                    raise TimeoutError('review scheduling timeout')
            return save(path, value, **options)
        def importing():
            try:
                roots.append(packs.import_archive(archive, self.destination)['root'])
            except Exception as error:
                errors.append(error)
        # Separate launchers can wait for the lease; same-thread recursion cannot.
        with patch.object(packs, 'save', pause_first_receipt):
            first_thread = threading.Thread(target=importing)
            first_thread.start()
            try:
                self.assertTrue(waiting.wait(5))
                lease = packs.runtime_lock
                from contextlib import contextmanager
                @contextmanager
                def attempting(*args, **kwargs):
                    second_attempting.set()
                    with lease(*args, **kwargs) as descriptor:
                        second_acquired.set()
                        yield descriptor
                with patch.object(packs, 'runtime_lock', attempting):
                    second_thread = threading.Thread(target=importing)
                    second_thread.start()
                    try:
                        self.assertTrue(second_attempting.wait(5))
                        self.assertFalse(second_acquired.wait(.1), 'Second importer acquired a live full-id lease')
                        self.assertEqual(roots, [])
                    finally:
                        resume.set()
                        second_thread.join(5)
            finally:
                resume.set()
                first_thread.join(5)
        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(roots), 2)
        self.assertEqual(roots[0], roots[1])
        self.assertEqual((io_path(roots[0]) / 'models/a').read_bytes(), b'A')
        self.assertEqual(len(list((self.destination / '.fv').glob('*/w/offline-package.json'))), 1)

    def test_budget_bounds_legacy_model_extraction_beside_new_runtime(self):
        # The destination and longest model path put the old extraction above 259,
        # while the new runtime and its assembly target remain below that number.
        base = str(self.destination)
        self.destination /= 'd' * max(1, 158 - path_chars(base) - 1)
        model = self.archive({'models/' + 'x' * 30: b'A'}, name='model.zip')
        old = self.legacy(model)
        runtime = self.archive({'python/python.exe': b'P'}, runtime=True, name='runtime.zip')
        batch = [packs.inspect_archive(model), packs.inspect_archive(runtime)]
        budget = packs.import_budget(batch, self.destination)
        actual = max(path_chars(plain(layout.select_root(self.destination, value['id']) / row['path']))
                     for value in batch for row in value['files'])
        self.assertGreater(path_chars(old), path_chars(layout.select_root(self.destination, batch[1]['id'])))
        self.assertLessEqual(budget['assembly_path_chars'], budget['limit'])
        self.assertGreater(actual, budget['limit'])
        self.assertTrue(budget['exceeds_limit'])
        self.assertGreaterEqual(budget['longest_path_chars'], actual,
                                'Reported %d, actual extraction needs %d; budget=%r'
                                % (budget['longest_path_chars'], actual, budget))

    def test_models_first_four_pack_batch_and_legacy_runtime_budget(self):
        archives = [self.archive({'models/' + 'a' * n: b'A'}, name='model%d.zip' % n)
                    for n in (1, 3, 5)]
        runtime = self.archive({'python/python.exe': b'P'}, runtime=True, name='runtime.zip')
        archives.append(runtime)
        values = [packs.inspect_archive(path) for path in archives]
        budget = packs.import_budget(values, self.destination)
        for value in values:
            for row in value['files']:
                actual = path_chars(plain(layout.select_root(self.destination, value['id']) / row['path']))
                self.assertLessEqual(actual, budget['longest_path_chars'])
        for archive in archives[:3]:
            packs.import_archive(archive, self.destination)
        planned = layout.select_root(self.destination, values[-1]['id'])
        self.assertEqual(packs.import_budget([values[-1]], self.destination)['runtime_root_length'], path_chars(plain(planned)))
        old = self.legacy(runtime)
        self.assertEqual(packs.import_budget(values, self.destination)['runtime_root_length'], path_chars(plain(old)))

    def test_corrupt_short_receipt_preserves_files_but_allocates_duplicate(self):
        archive = self.archive({'models/a': b'A', 'models/b': b'B'})
        identity = packs.inspect_archive(archive)['id']
        short = layout.select_root(self.destination, identity)
        packs.reserve_root(short, {'id': identity})
        (short / 'models').mkdir()
        (short / 'models/a').write_bytes(b'A')
        (short / layout.VERIFIED).write_bytes(b'{broken')
        row = packs.import_archive(archive, self.destination)
        self.assertEqual(Path(row['root']).parent.name, identity[:12])
        self.assertEqual((short / 'models/a').read_bytes(), b'A')

    def test_changed_partial_receipt_requires_review_before_claiming_another_package(self):
        archive = self.archive({'models/a': b'A'})
        identity = packs.inspect_archive(archive)['id']
        other = self.destination / '.fv' / 'ffffffff' / 'w'
        (other / 'models').mkdir(parents=True)
        (other / 'models/a').write_bytes(b'Z')
        (other / layout.VERIFIED).write_text(json.dumps({'package_id': identity}), encoding='utf-8')
        with self.assertRaises(packs.ReviewRequired) as review:
            packs.import_archive(archive, self.destination)
        self.assertEqual([Path(row['path']) for row in review.exception.replace_models], [other / 'models/a'])
        self.assertEqual((other / 'models/a').read_bytes(), b'Z')
        self.assertFalse((other / 'offline-package.json').exists())

    def test_old_manifest_bom_and_crlf_are_reused_when_original_zip_matches(self):
        for name, transform in [('bom.zip', lambda raw: b'\xef\xbb\xbf' + raw),
                                ('crlf.zip', lambda raw: raw.replace(b'\n', b'\r\n'))]:
            with self.subTest(name=name):
                archive = self.archive(raw_transform=transform, name=name)
                old = self.legacy(archive)
                self.assertEqual(layout.package_id(old), old.parent.name)
                self.assertEqual(Path(packs.import_archive(archive, self.destination)['root']), old)

    def test_externally_reformatted_old_manifest_duplicates_where_parent_repairs(self):
        archive = self.archive()
        old = self.legacy(archive)
        marker = old / 'offline-package.json'
        marker.write_bytes(marker.read_bytes().replace(b'\n', b'\r\n'))
        changed = layout.package_id(old)
        self.assertNotEqual(changed, old.parent.name)
        row = packs.import_archive(archive, self.destination)
        self.assertNotEqual(Path(row['root']), old)
        self.assertTrue(old.exists())
        with self.subTest(version='parent'):
            parent_packs = self.parent_module('offline_packages')
            self.assertEqual(Path(parent_packs.import_archive(archive, self.destination)['root']), old)
            self.assertEqual(layout.package_id(old), old.parent.name)

    def test_legacy_partial_without_marker_or_receipt_reuses_full_name(self):
        archive = self.archive({'models/a': b'A', 'models/b': b'B'})
        identity = packs.inspect_archive(archive)['id']
        old = self.destination / layout.LEGACY_PACKAGES / identity / layout.LEGACY_INNER
        (old / 'models').mkdir(parents=True)
        (old / 'models/a').write_bytes(b'A')
        self.assertEqual(Path(packs.import_archive(archive, self.destination)['root']), old)
        self.assertEqual((old / 'models/b').read_bytes(), b'B')

    def test_two_layout_copies_prefer_legacy_and_cleanup_counts_both(self):
        archive = self.archive()
        short = Path(packs.import_archive(archive, self.destination)['root'])
        old = self.legacy(archive)
        self.assertEqual(layout.select_root(self.destination, old.parent.name), old)
        self.assertEqual(layout.select_root(short, old.parent.name), short)
        engine = self.engine_after(old.parent, old, short.parent, short)
        preview = cleanup.prune_packages(engine, index={}, running=[], dry_run=True)
        self.assertEqual({r['path'] for r in preview['removed']}, {str(old.parent), str(short.parent)})

    def test_damaged_legacy_copy_shadows_healthy_short_copy(self):
        archive = self.archive()
        short = Path(packs.import_archive(archive, self.destination)['root'])
        old = self.legacy(archive)
        (old / 'models/a').write_bytes(b'damaged old payload')
        with self.assertRaises(packs.ReviewRequired):
            packs.import_archive(archive, self.destination)
        self.assertEqual((old / 'models/a').read_bytes(), b'damaged old payload')
        self.assertEqual((short / 'models/a').read_bytes(), b'A')

    def test_cancelled_short_import_with_good_receipt_resumes_in_place(self):
        archive = self.archive()
        identity = packs.inspect_archive(archive)['id']
        with self.assertRaises(InterruptedError):
            packs.import_archive(archive, self.destination, cancelled=lambda: True)
        expected = self.destination / '.fv' / identity[:8] / 'w'
        self.assertEqual(layout.package_id(expected), identity)
        self.assertEqual(Path(packs.import_archive(archive, self.destination)['root']), expected)

    def test_same_package_concurrent_imports_share_partial_name_as_parent_did(self):
        archive = self.archive()
        for label in ('parent', 'head'):
            with self.subTest(version=label):
                module = self.parent_module('offline_packages') if label == 'parent' else packs
                destination = self.destination / label
                first_waiting, finish_first, second_attempting = threading.Event(), threading.Event(), threading.Event()
                errors, roots = [], []
                def progress(**event):
                    if event['done'] == 1:
                        first_waiting.set()
                        if not finish_first.wait(5):
                            raise TimeoutError('review scheduling timeout')
                def importing(progress=lambda **kw: None):
                    try:
                        roots.append(module.import_archive(archive, destination, progress)['root'])
                    except Exception as error:
                        errors.append(error)
                thread = threading.Thread(target=importing, args=(progress,))
                thread.start()
                try:
                    self.assertTrue(first_waiting.wait(5))
                    if label == 'parent':
                        importing()
                    else:
                        lease = packs.runtime_lock
                        def attempting(*args, **kwargs):
                            second_attempting.set()
                            return lease(*args, **kwargs)
                        with patch.object(packs, 'runtime_lock', attempting):
                            second = threading.Thread(target=importing)
                            second.start()
                            try:
                                self.assertTrue(second_attempting.wait(5))
                                self.assertEqual(roots, [])
                            finally:
                                finish_first.set()
                                second.join(5)
                        self.assertFalse(second.is_alive())
                finally:
                    finish_first.set()
                    thread.join(5)
                self.assertFalse(thread.is_alive())
                if label == 'parent':
                    self.assertEqual(len(roots), 1)
                    self.assertEqual(len(errors), 1)
                    self.assertIsInstance(errors[0], FileNotFoundError)
                else:
                    self.assertEqual(errors, [])
                    self.assertEqual(len(roots), 2)
                    self.assertEqual(roots[0], roots[1])
                self.assertEqual((io_path(roots[0]) / 'models/a').read_bytes(), b'A')

    def test_retired_residue_is_never_imported_and_is_freed_once_it_can_be(self):
        archive = self.archive()
        short = Path(packs.import_archive(archive, self.destination)['root'])
        engine = self.engine_after(short.parent, short)
        # The files cannot be removed (in use): the package stays under its retired name and frees nothing.
        refused = OSError(errno.EACCES, 'in use')
        with patch.object(cleanup.os, 'unlink', side_effect=refused):
            result = cleanup.prune_packages(engine, running=[])
            retired = next((self.destination / '.fv').glob('*.retired-*'))
            self.assertEqual(result['released_bytes'], 0)
            # While they still cannot be removed, a later cleanup reports nothing again.
            self.assertEqual(cleanup.prune_packages(engine, running=[])['removed'], [])
        self.assertTrue((retired / 'w/models/a').exists())
        # An import never takes the retired copy as a package.
        self.assertNotEqual(layout.select_root(self.destination, packs.inspect_archive(archive)['id']).parent, retired)
        # Once they can be removed, the residue (files with no other name) is freed and its folder goes.
        again = cleanup.prune_packages(engine, running=[])
        self.assertFalse(retired.exists())
        self.assertGreater(again['released_bytes'], 0)
        self.assertEqual([row['reason'] for row in again['removed']], ['no longer linked to the installation'])

    def test_downgrade_parent_reimports_but_does_not_clean_short_copy(self):
        parent_packs = self.parent_module('offline_packages')
        parent_cleanup = self.parent_module('package_cleanup')
        archive = self.archive()
        short = Path(packs.import_archive(archive, self.destination)['root'])
        engine = self.engine_after(short.parent, short)
        self.assertEqual(parent_cleanup.prune_packages(engine, running=[])['removed'], [])
        old = Path(parent_packs.import_archive(archive, self.destination)['root'])
        self.assertNotEqual(old, short)
        self.assertTrue((short / 'models/a').exists())
        self.assertTrue((old / 'models/a').exists())

    @unittest.skipUnless(os.name == 'nt', 'Native Windows case-insensitive filesystem required')
    def test_windows_capitalized_container_reuses_selected_runtime_and_siblings(self):
        runtime = self.archive({'python/python.exe': b'P'}, runtime=True, name='runtime.zip')
        model = self.archive(name='model.zip')
        old_root = Path(packs.import_archive(runtime, self.destination)['root'])
        model_root = Path(packs.import_archive(model, self.destination)['root'])
        container = self.destination / '.fv'
        # A two-step rename makes the stored spelling deterministic on Windows.
        container.rename(self.destination / 'case-temporary')
        (self.destination / 'case-temporary').rename(self.destination / '.FV')
        upper_root = self.destination / '.FV' / old_root.parent.name / 'w'
        upper_model = self.destination / '.FV' / model_root.parent.name / 'w'
        (upper_root / 'engine').mkdir()
        selected = layout.select_root(upper_root, packs.inspect_archive(runtime)['id'])
        selected_model = layout.select_root(upper_root, packs.inspect_archive(model)['id'])
        discovered = cleanup.package_roots(upper_root / 'engine')
        self.assertEqual(selected, io_path(upper_root), 'Own runtime was missed: %r' % selected)
        self.assertEqual(selected_model, io_path(upper_model), 'Sibling model was missed')
        self.assertIn(self.destination / '.FV', discovered)

    @unittest.skipUnless(os.name == 'nt', 'Native Windows case-insensitive filesystem required')
    def test_windows_uppercase_legacy_partial_id_is_reused(self):
        archive = self.archive()
        identity = packs.inspect_archive(archive)['id']
        old = self.destination / layout.LEGACY_PACKAGES / identity.upper() / layout.LEGACY_INNER
        (old / 'models').mkdir(parents=True)
        (old / 'models/a').write_bytes(b'A')
        selected = layout.select_root(self.destination, identity)
        self.assertEqual(selected, io_path(old), 'Uppercase spelling of an old partial was missed')

    @unittest.skipUnless(os.name == 'nt', 'Native Windows extended-path I/O required')
    def test_windows_deep_import_reuse_and_cleanup_use_extended_io(self):
        while path_chars(self.destination) < 280:
            self.destination /= 'deep-' + 'x' * 40
        archive = self.archive()
        root = Path(packs.import_archive(archive, self.destination)['root'])
        self.assertGreater(path_chars(root), 259)
        self.assertEqual(Path(packs.import_archive(archive, self.destination)['root']), root)
        engine = self.engine_after(root.parent, root)
        self.assertEqual(len(cleanup.prune_packages(engine, running=[], dry_run=True)['removed']), 1)
        self.assertEqual(len(cleanup.prune_packages(engine, running=[])['removed']), 1)
        self.assertFalse(io_path(root).exists())
        # Remove deep fixtures with the same namespace before TemporaryDirectory cleanup.
        shallow = next(p for p in io_path(root).parents if p.parent == io_path(self.root / 'chosen'))
        shutil.rmtree(io_path(shallow))


if __name__ == '__main__':
    unittest.main()
