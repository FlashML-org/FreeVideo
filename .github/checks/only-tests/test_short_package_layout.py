"""Real tiny imports and entry points; synthetic inventories model real lengths."""
import hashlib
import json
import os
import shutil
from pathlib import Path
import time
import tempfile
import unittest
from unittest.mock import patch

from freevideo_engine import offline_packages as packs, package_cleanup as cleanup
from freevideo_engine import package_layout as layout, package_paths as budgets
from freevideo_engine import runtime_alias as alias
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
from freevideo_engine.portable_launcher import PortableController
from tests import test_offline_packages as fixtures
from tests.test_runtime_alias import FakeBackend

ROOT = fixtures.ROOT


class ShortPackageLayoutTests(unittest.TestCase):
    def setUp(self):
        fixtures.OfflinePackageTests.setUp(self)
        # Imports answer with resolved paths; Windows may hand out a temporary folder by its 8.3 name.
        self.root = Path(os.path.realpath(self.root))

    archive = fixtures.OfflinePackageTests.archive
    components = fixtures.OfflinePackageTests.components

    def legacy(self, archive, destination):
        """Reproduce a pre-upgrade import, including its original receipt schema."""
        value = packs.inspect_archive(archive)
        root = destination / layout.LEGACY_PACKAGES / value['id'] / layout.LEGACY_INNER
        root.mkdir(parents=True)
        import zipfile
        with zipfile.ZipFile(archive) as source:
            for row in value['files']:
                path = root / row['path']
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(source.read(packs.PREFIX + row['path']))
        (root / value['marker']).write_bytes(value['raw'])
        (root / packs.VERIFIED).write_text(json.dumps({r['path']: packs.stamp(root / r['path'])
                                                     for r in value['files']}))
        return root

    def test_new_import_uses_short_root_and_full_id_in_existing_receipt(self):
        archive = self.archive('model.zip', {'models/a': b'A'})
        value = packs.inspect_archive(archive)
        row = packs.import_archive(archive, self.root / 'install')
        expected = self.root / 'install' / '.fv' / value['id'][:8] / 'w'
        self.assertEqual(Path(row['root']), expected)
        self.assertEqual((expected / 'models/a').read_bytes(), b'A')
        self.assertEqual(packs.stamps(expected)['package_id'], value['id'])
        self.assertEqual(layout.package_id(expected), value['id'])
        self.assertFalse((self.root / 'install' / '.freevideo-packages').exists())
        self.assertEqual(set(p.name for p in expected.iterdir()),
                         {'models', 'offline-package.json', 'import-verified.json'})

    def test_all_four_component_kinds_share_the_short_layout_and_assemble(self):
        runtime, encoder, video = self.components()
        cache = self.archive('cache.zip', {'models/base/sampling-cache/step-11.bin': b'table'})
        archives = (runtime, video, encoder, cache)
        rows = [packs.import_archive(p, self.root / 'install') for p in archives]
        for archive, row in zip(archives, rows):
            identity = packs.inspect_archive(archive)['id']
            self.assertEqual(Path(row['root']).relative_to(self.root / 'install').parts,
                             ('.fv', identity[:8], 'w'))
            self.assertEqual(packs.stamps(row['root'])['package_id'], identity)
        runtime_root = packs.assemble(rows[0]['root'], [r['root'] for r in rows[1:]], ROOT)
        self.assertEqual(runtime_root, Path(rows[0]['root']))
        self.assertEqual((runtime_root / 'models/encoder/weights.bin').read_bytes(), b'encoder')
        self.assertEqual((runtime_root / 'models/base/sampling-cache/step-11.bin').read_bytes(), b'table')

    def test_receipt_metadata_never_makes_a_same_named_payload_look_verified(self):
        archive = self.archive('runtime.zip', {'package_id': b'payload', 'python/python.exe': b'python'},
                               config=dict(python='python/python.exe', comfy='ComfyUI'))
        row = packs.import_archive(archive, self.root / 'install')
        self.assertEqual((Path(row['root']) / 'package_id').read_bytes(), b'payload')
        self.assertEqual(packs.import_archive(archive, self.root / 'install')['root'], row['root'])

    def test_disk_space_rejection_still_precedes_directory_or_receipt_writes(self):
        archive = self.archive('model.zip', {'models/a': b'A'})
        destination = self.root / 'install'
        with patch.object(packs.disk_space, 'free_bytes', return_value=0):
            with self.assertRaisesRegex(ValueError, '磁盘空间不足'):
                packs.import_archive(archive, destination)
        self.assertFalse(destination.exists())

    def test_prefix_collision_extends_without_changing_other_package(self):
        archive = self.archive('model.zip', {'models/a': b'A'})
        value = packs.inspect_archive(archive)
        occupied = self.root / 'install' / '.fv' / value['id'][:8] / 'w'
        occupied.mkdir(parents=True)
        (occupied / packs.VERIFIED).write_text(json.dumps(dict(package_id='f' * 64)))
        (occupied / 'keep').write_bytes(b'other package')
        before = {p.name: p.read_bytes() for p in occupied.iterdir()}
        row = packs.import_archive(archive, self.root / 'install')
        self.assertEqual(Path(row['root']).parent.name, value['id'][:12])
        self.assertEqual({p.name: p.read_bytes() for p in occupied.iterdir()}, before)
        self.assertEqual((Path(row['root']) / 'models/a').read_bytes(), b'A')

    def test_multiple_collisions_extend_in_steps_through_64(self):
        archive = self.archive('model.zip', {'models/a': b'A'})
        value = packs.inspect_archive(archive)
        for length in range(8, 64, 4):
            occupied = self.root / 'install' / '.fv' / value['id'][:length]
            occupied.mkdir(parents=True)
            (occupied / 'keep').write_bytes(bytes([length]))
        row = packs.import_archive(archive, self.root / 'install')
        self.assertEqual(Path(row['root']).parent.name, value['id'])
        for length in range(8, 64, 4):
            self.assertEqual((self.root / 'install/.fv' / value['id'][:length] / 'keep').read_bytes(), bytes([length]))
        self.assertEqual(packs.import_archive(archive, self.root / 'install')['root'], row['root'])

    def test_selection_retries_when_another_import_reserves_the_prefix(self):
        archive = self.archive('model.zip', {'models/a': b'A'})
        value = packs.inspect_archive(archive)
        mkdir = Path.mkdir
        def raced(path, *args, **kwargs):
            if path.name == value['id'][:8] and path.parent.name == '.fv':
                mkdir(path)
                (path / 'keep').write_bytes(b'other import')
                raise FileExistsError(str(path))
            return mkdir(path, *args, **kwargs)
        with patch.object(Path, 'mkdir', raced):
            row = packs.import_archive(archive, self.root / 'install')
        self.assertEqual(Path(row['root']).parent.name, value['id'][:12])
        self.assertEqual((self.root / 'install/.fv' / value['id'][:8] / 'keep').read_bytes(), b'other import')

    def test_prefix_occupied_during_preflight_is_rechecked_before_writing(self):
        archive = self.archive('model.zip', {'models/a': b'A'})
        value = packs.inspect_archive(archive)
        destination = self.root / 'install'
        free = packs.disk_space.free_bytes
        occupied = destination / '.fv' / value['id'][:8]
        first = [True]
        def raced(path):
            if first[0]:
                first[0] = False
                occupied.mkdir(parents=True)
                (occupied / 'keep').write_bytes(b'other import')
                (occupied / 'w/models').mkdir(parents=True)
                (occupied / 'w/models/a').write_bytes(b'foreign payload')
                (occupied / 'w' / packs.VERIFIED).write_text(json.dumps(dict(package_id='f' * 64)))
            return free(path)
        with patch.object(packs.disk_space, 'free_bytes', raced):
            row = packs.import_archive(archive, destination)
        self.assertEqual((occupied / 'w/models/a').read_bytes(), b'foreign payload')
        self.assertEqual(Path(row['root']).parent.name, value['id'][:12])
        self.assertEqual((occupied / 'keep').read_bytes(), b'other import')

    def test_old_completed_import_reused_without_payload_reads_or_move(self):
        archive = self.archive('old.zip', {'models/a': b'A'})
        root = self.legacy(archive, self.root / 'install')
        before = (root / 'models/a').stat().st_mtime_ns
        import zipfile
        original = zipfile.ZipFile.open
        def read_marker(instance, name, *args, **kwargs):
            # Only bounded manifest metadata may be read on complete reuse.
            self.assertNotIn('models/a', str(name))
            return original(instance, name, *args, **kwargs)
        with patch.object(zipfile.ZipFile, 'open', read_marker):
            row = packs.import_archive(archive, self.root / 'install')
        self.assertEqual(Path(row['root']), root)
        self.assertEqual((root / 'models/a').stat().st_mtime_ns, before)
        self.assertFalse((self.root / 'install/.fv').exists())

    def test_old_identity_comes_from_manifest_even_with_uninformative_name(self):
        archive = self.archive('old.zip', {'models/a': b'A'})
        root = self.legacy(archive, self.root / 'install')
        old = root.parent.with_name('old-package')
        root.parent.rename(old)
        self.assertEqual(Path(packs.import_archive(archive, self.root / 'install')['root']), old / layout.LEGACY_INNER)

    def test_new_identity_does_not_come_from_short_directory_name(self):
        archive = self.archive('new.zip', {'models/a': b'A'})
        root = Path(packs.import_archive(archive, self.root / 'install')['root'])
        moved = root.parent.with_name('unrelated-name')
        root.parent.rename(moved)
        self.assertEqual(Path(packs.import_archive(archive, self.root / 'install')['root']), moved / 'w')

    def test_new_and_old_packages_coexist_and_reimport_in_place(self):
        old_zip = self.archive('old.zip', {'models/a': b'A'})
        new_zip = self.archive('new.zip', {'models/b': b'B'})
        old = self.legacy(old_zip, self.root / 'install')
        new = Path(packs.import_archive(new_zip, self.root / 'install')['root'])
        for archive, root in ((old_zip, old), (new_zip, new)):
            self.assertEqual(Path(packs.import_archive(archive, self.root / 'install')['root']), root)
        self.assertEqual((old / 'models/a').read_bytes(), b'A')
        self.assertEqual((new / 'models/b').read_bytes(), b'B')

    def test_interrupted_short_import_has_full_id_and_resumes_in_same_root(self):
        archive = self.archive('new.zip', {'models/a': b'A', 'models/b': b'B'})
        value = packs.inspect_archive(archive)
        stopped = [False]
        def progress(**event):
            if event['done'] > 1:
                stopped[0] = True
        with self.assertRaises(InterruptedError):
            packs.import_archive(archive, self.root / 'install', progress, lambda: stopped[0])
        root = self.root / 'install/.fv' / value['id'][:8] / 'w'
        self.assertEqual(layout.package_id(root), value['id'])
        self.assertEqual((root / 'models/b.importing').read_bytes(), b'B')
        self.assertFalse((root / value['marker']).exists())
        stamp = (root / 'models/a').stat().st_mtime_ns
        row = packs.import_archive(archive, self.root / 'install')
        self.assertEqual(Path(row['root']), root)
        self.assertEqual((root / 'models/a').stat().st_mtime_ns, stamp)
        self.assertFalse((root / 'models/b.importing').exists())

    def test_legacy_partial_without_receipt_or_marker_resumes_in_place(self):
        archive = self.archive('old.zip', {'models/a': b'A', 'models/b': b'B'})
        value = packs.inspect_archive(archive)
        root = self.root / 'install' / '.freevideo-packages' / value['id'] / 'FreeVideo-Windows'
        (root / 'models').mkdir(parents=True)
        (root / 'models/a').write_bytes(b'A')
        (root / 'models/b.importing').write_bytes(b'fragment')
        stamp = (root / 'models/a').stat().st_mtime_ns
        row = packs.import_archive(archive, self.root / 'install')
        self.assertEqual(Path(row['root']), root)
        self.assertEqual((root / 'models/a').stat().st_mtime_ns, stamp)
        self.assertEqual((root / 'models/b').read_bytes(), b'B')
        self.assertFalse((root / 'models/b.importing').exists())

    def test_cleanup_discovers_both_layouts_from_either_runtime(self):
        for container, inner in (('.fv', 'w'), ('.freevideo-packages', 'FreeVideo-Windows')):
            runtime = self.root / 'install' / container / 'runtime' / inner
            (runtime / 'engine').mkdir(parents=True)
            (runtime / 'runtime.json').write_text('{}')
        expected = {self.root / 'install' / name for name in ('.fv', '.freevideo-packages')}
        for container, inner in (('.fv', 'w'), ('.freevideo-packages', 'FreeVideo-Windows')):
            self.assertEqual(set(cleanup.package_roots(self.root / 'install' / container / 'runtime' / inner / 'engine')), expected)

    def test_cleanup_lists_and_deletes_verified_models_in_both_layouts(self):
        engine = self.root / 'install/FreeVideo-engine'
        engine.mkdir(parents=True)
        archive = self.archive('old.zip', {'models/a': b'A'})
        old = self.legacy(archive, self.root / 'install')
        other = self.archive('new.zip', {'models/b': b'B'})
        new = Path(packs.import_archive(other, self.root / 'install')['root'])
        installed = engine / 'model'
        installed.write_bytes(b'installed')
        index = {hashlib.sha256(data).hexdigest(): [installed] for data in (b'A', b'B')}
        plan = cleanup.prune_packages(engine, index=index, running=[], dry_run=True)
        expected = {str(old.parent), str(new.parent)}
        self.assertEqual({r['path'] for r in plan['removed']}, expected)
        self.assertTrue(old.exists()); self.assertTrue(new.exists())
        result = cleanup.prune_packages(engine, index=index, running=[])
        self.assertEqual({r['path'] for r in result['removed']}, expected)
        self.assertFalse(old.exists()); self.assertFalse(new.exists())
        self.assertTrue(installed.exists())

    def test_cleanup_keeps_runtime_and_running_models_in_both_layouts(self):
        runtime_zip, model_zip, _ = self.components()
        for legacy in (False, True):
            destination = self.root / ('old' if legacy else 'new')
            runtime = (self.legacy(runtime_zip, destination) if legacy else
                       Path(packs.import_archive(runtime_zip, destination)['root']))
            models = (self.legacy(model_zip, destination) if legacy else
                      Path(packs.import_archive(model_zip, destination)['root']))
            (runtime / 'engine').mkdir(exist_ok=True)
            (runtime / 'engine/machine.json').write_text('{}')
            future = time.time() + 60
            os.utime(runtime / 'engine/machine.json', (future, future))
            result = cleanup.prune_packages(runtime / 'engine', running=[str(models / 'models')])
            self.assertEqual({r['path'] for r in result['kept']}, {str(runtime.parent), str(models.parent)})
            self.assertTrue(runtime.exists()); self.assertTrue(models.exists())

    def test_unrecorded_partials_are_kept_in_both_layouts(self):
        engine = self.root / 'install/FreeVideo-engine'
        engine.mkdir(parents=True)
        (engine / 'machine.json').write_text('{}')
        future = time.time() + 60
        os.utime(engine / 'machine.json', (future, future))
        fragments = []
        for container, inner in (('.fv', 'w'), ('.freevideo-packages', 'FreeVideo-Windows')):
            root = self.root / 'install' / container / ('a' * 64 if container.startswith('.free') else '12345678') / inner
            (root / 'models').mkdir(parents=True)
            fragment = root / 'models/a.importing'
            fragment.write_bytes(b'fragment')
            fragments.append(fragment)
            if container == '.fv':
                (root / packs.VERIFIED).write_text(json.dumps(dict(package_id='a' * 64)))
        plan = cleanup.prune_packages(engine, running=[], dry_run=True)
        self.assertEqual(plan['removed'], [])
        result = cleanup.prune_packages(engine, running=[])
        self.assertEqual(result['removed'], [])
        self.assertEqual(set((self.root / 'install').rglob('*.importing')), set(fragments))
        self.assertTrue(all(path.read_bytes() == b'fragment' for path in fragments))

    def test_cleanup_does_not_delete_unknown_occupied_short_prefix(self):
        engine = self.root / 'install/FreeVideo-engine'
        engine.mkdir(parents=True)
        (engine / 'machine.json').write_text('{}')
        foreign = self.root / 'install/.fv/12345678'
        foreign.mkdir(parents=True)
        (foreign / 'keep').write_bytes(b'foreign')
        result = cleanup.prune_packages(engine, running=[])
        self.assertEqual(result['removed'], [])
        self.assertEqual((foreign / 'keep').read_bytes(), b'foreign')

    def test_old_and_new_installations_restore_update_and_reimport_in_place(self):
        for legacy in (False, True):
            destination = self.root / ('old-install' if legacy else 'new-install')
            archives = self.components()
            roots = [(self.legacy(p, destination) if legacy else Path(packs.import_archive(p, destination)['root']))
                     for p in archives]
            runtime = packs.assemble(roots[0], roots[1:], ROOT)
            before = (runtime / 'models/encoder/weights.bin').stat().st_mtime_ns
            controller = PortableController(runtime, bundled=ROOT)
            self.addCleanup(controller.close)
            self.assertTrue(controller.restore({}))
            self.assertEqual(controller.selection['engine'], str(runtime / 'engine'))
            store = Store(destination / 'launcher')
            session = Session(ROOT, controller=controller, store=store, smoke=True)
            session.activate_offline(runtime)
            self.addCleanup(session.close)
            self.assertEqual(session.selected['engine'], str(runtime / 'engine'))
            self.assertEqual(store.read()['offline_runtime'], str(runtime))
            updated = session.controller
            updated.update_values = dict(url=session.form['url'])
            with patch.object(updated, '_launch') as launch:
                updated._install(True)
            launch.assert_called_once()
            # The selected installation sends imports to engine.parent (the
            # runtime root), rather than the original user-selected folder.
            session.import_packages(list(map(str, archives)))
            session.importer.thread.join(15)
            session.tick()
            self.assertEqual(session.importer.state['status'], 'complete')
            self.assertEqual([Path(r['root']) for r in session.importer.state['packages']], roots)
            self.assertEqual((runtime / 'models/encoder/weights.bin').stat().st_mtime_ns, before)
            # A new component also stays beside those original packages; the
            # selected runtime must not grow another nested import container.
            cache = self.archive('new-cache.zip', {'models/base/sampling-cache/new.bin': b'cache'})
            session.import_packages([str(cache)])
            session.importer.thread.join(15)
            session.tick()
            self.assertEqual(session.importer.state['status'], 'complete')
            identity = packs.inspect_archive(cache)['id']
            self.assertEqual(Path(session.importer.state['packages'][0]['root']),
                             destination / '.fv' / identity[:8] / 'w')

    def test_zip_deletion_offer_works_for_old_and_new_installations(self):
        for legacy in (False, True):
            destination = self.root / ('old' if legacy else 'new')
            runtime_zip, encoder, model = self.components()
            archives = (runtime_zip, encoder, model)
            roots = [(self.legacy(p, destination) if legacy else Path(packs.import_archive(p, destination)['root']))
                     for p in archives]
            runtime = packs.assemble(roots[0], roots[1:], ROOT)
            records = [dict(path=str(p), root=str(r), kind='runtime' if i == 0 else 'models',
                            bytes=p.stat().st_size, mtime_ns=p.stat().st_mtime_ns)
                       for i, (p, r) in enumerate(zip(archives, roots))]
            if legacy:
                # The old size/time-only environment receipt cannot justify deleting
                # its ZIP. Reimport verifies its digests before the offer is made.
                self.assertNotIn(str(runtime_zip), cleanup.archives(records, runtime / 'engine')['paths'])
                packs.import_archive(runtime_zip, destination)
                packs.assemble(roots[0], roots[1:], ROOT)
            self.assertEqual(set(cleanup.archives(records, runtime / 'engine')['paths']), set(map(str, archives)))
            freed, removed, failures = cleanup.delete_archives(records, runtime / 'engine')
            self.assertEqual(failures, [])
            self.assertGreater(freed, 0)
            self.assertEqual(set(removed), set(map(str, archives)))
            self.assertTrue((runtime / 'portable.json').exists())

    def test_budget_measures_new_old_and_collision_roots(self):
        runtime, _, _ = self.components()
        value = packs.inspect_archive(runtime)
        destination = self.root / 'install'
        new = packs.import_budget([value], destination)
        self.assertEqual(new['runtime_root_length'], len(str(destination)) + 15)
        occupied = destination / '.fv' / value['id'][:8]
        occupied.mkdir(parents=True)
        (occupied / 'keep').write_bytes(b'occupied by user content')
        self.assertEqual(packs.import_budget([value], destination)['runtime_root_length'], len(str(destination)) + 19)
        old_root = self.legacy(runtime, destination)
        old = packs.import_budget([value], destination)
        self.assertEqual(old['runtime_root_length'], len(str(old_root)))
        self.assertEqual(old['runtime_root_length'] - new['runtime_root_length'], 88)
        explicit = packs.import_budget([value], destination, runtime_root_length=40)
        self.assertEqual(explicit['runtime_root_length'], 40)

    def test_packaging_budget_preserves_alias_fallback_and_utf16(self):
        self.assertEqual(budgets.SHORT_PACKAGE_ROOT_CHARS, 15)
        self.assertEqual(budgets.LEGACY_PACKAGE_ROOT_CHARS, 103)
        self.assertEqual(budgets.PACKAGE_PATH_BUDGET, 218)
        budgets.check_package_paths(['a' * 218])
        with self.assertRaises(ValueError):
            budgets.check_package_paths(['a' * 219])
        with self.assertRaises(ValueError):
            budgets.check_package_paths(['😀' * 110])

    def test_budget_accounts_for_collisions_between_plans_before_any_write(self):
        destination = self.root / 'install'
        common = dict(kind='models', id='01234567' + 'a' * 56, files=[dict(path='models/a')])
        runtime = dict(kind='runtime', id='01234567' + 'b' * 56, files=[dict(path='python/python.exe')])
        result = packs.import_budget([common, runtime], destination)
        self.assertEqual(result['runtime_root_length'], len(str(destination)) + 19)
        self.assertFalse(destination.exists())
        reverse = packs.import_budget([runtime, common], destination)
        self.assertEqual(reverse['runtime_root_length'], len(str(destination)) + 15)

    def test_needs_view_import_to_synthetic_manifest_at_59_60_and_150_151(self):
        backend = FakeBackend(self.root)
        alias._manifest_longest.cache_clear(); alias.system_long_paths.cache_clear()
        self.addCleanup(alias._manifest_longest.cache_clear)
        self.addCleanup(alias.system_long_paths.cache_clear)
        archive = self.archive('model.zip', {'models/a': b'A'})
        anchor = self.root
        if alias.path_chars(anchor) > 50:
            # These one-byte imports need a base shorter than the 59-character boundary;
            # a temporary folder alone can be longer, as a Windows runner's is.
            anchor = Path(os.path.realpath(tempfile.mkdtemp(
                prefix='fvb', dir=self.root.anchor if os.name == 'nt' else '/tmp')))
            self.addCleanup(lambda: shutil.rmtree(packs.io_path(anchor), ignore_errors=True))
        with patch.object(alias, '_backend', backend), patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS=''):
            for enabled, length, expected in ((False, 59, False), (False, 60, True),
                                              (True, 150, False), (True, 151, True)):
                with self.subTest(enabled=enabled, length=length):
                    backend.enabled = enabled
                    alias.system_long_paths.cache_clear()
                    destination = anchor / ('d' * (length - len(str(anchor)) - 1))
                    self.assertEqual(alias.path_chars(destination), length)
                    root = Path(packs.import_archive(archive, destination)['root'])
                    self.assertEqual(alias.path_chars(root), length + 15)
                    (root / 'portable.json').write_text(json.dumps(dict(files=[
                        dict(path='x' * 141 + '.py'), dict(path='y' * 89 + '.dll'),
                        dict(path='python/a.dist-info/licenses/' + 'z' * 170)])))
                    self.assertEqual(alias._longest(root), 144)
                    self.assertEqual(alias._longest(root, alias.LOADED), 93)
                    self.assertEqual(alias.needs_view(root), expected)

    def test_held_package_folders_allow_files_to_be_renamed_into_them(self):
        # Windows opens the destination folder for write to rename a file into it, so a held
        # handle that refuses write sharing made every import fail on its first rename.
        calls = []

        class Recording(FakeBackend):
            def parent(self, path, writers=False):
                calls.append((path, writers))
                return super().parent(path, writers)

        folder = self.root / 'held' / 'w'
        folder.mkdir(parents=True)
        with patch.object(alias, '_backend', Recording(self.root)), \
                patch.object(layout.long_paths, 'is_windows', return_value=True):
            with layout.DirectoryGuard() as guard:
                guard.pin(folder)
                (folder / 'sub').mkdir()
                with guard.parent(folder / 'sub' / 'file', folder):
                    pass
        self.assertEqual(sorted(path.name for path, _ in calls), ['sub', 'w'])
        self.assertTrue(all(writers for _, writers in calls), calls)

    def test_files_landing_in_the_same_folders_open_each_folder_once(self):
        # A runtime has tens of thousands of files; holding and re-reading every folder above
        # each of them made the import several times slower than writing the files.
        calls = []

        class Recording(FakeBackend):
            def parent(self, path, writers=False):
                calls.append(path.name)
                return super().parent(path, writers)

        folder = self.root / 'held' / 'w'
        folder.mkdir(parents=True)
        with patch.object(alias, '_backend', Recording(self.root)), \
                patch.object(layout.long_paths, 'is_windows', return_value=True):
            with layout.DirectoryGuard() as guard:
                guard.pin(folder)
                for name in ('a/b/one', 'a/b/two', 'a/b/three', 'a/c/one', 'a/c/two', 'a/d', 'e/f/one'):
                    with guard.parent(folder / name, folder) as check:
                        check()
        self.assertEqual(calls, ['w', 'a', 'b', 'c', 'e', 'f'])
        self.assertTrue(all((folder / name).is_dir() for name in ('a/b', 'a/c', 'e/f')))

    def test_lookups_per_file_do_not_grow_with_how_deep_the_file_is(self):
        folder = self.root / 'deep' / 'w'
        folder.mkdir(parents=True)
        counted = []
        real = {name: getattr(os, name) for name in ('stat', 'lstat')}

        def counting(name):
            def inner(*args, **kwargs):
                counted.append(name)
                return real[name](*args, **kwargs)
            return inner

        with layout.DirectoryGuard() as guard:
            guard.pin(folder)
            with patch.object(os, 'stat', counting('stat')), patch.object(os, 'lstat', counting('lstat')):
                for index in range(40):
                    with guard.parent(folder / 'p/q/r/s/t/u/v/w' / ('file%d' % index), folder) as check:
                        check()
        self.assertLess(len(counted) / 40, 16, len(counted))

    @unittest.skipIf(os.name == 'nt', 'Windows holds the folders, so they cannot be renamed at all')
    def test_folder_replaced_between_two_files_is_refused(self):
        folder = self.root / 'swap' / 'w'
        folder.mkdir(parents=True)
        with layout.DirectoryGuard() as guard:
            guard.pin(folder)
            with guard.parent(folder / 'sub' / 'one', folder) as check:
                check()
            (folder / 'sub').rename(folder / 'sub-moved')
            (folder / 'sub').mkdir()
            with self.assertRaisesRegex(ValueError, 'changed during import'):
                with guard.parent(folder / 'sub' / 'two', folder):
                    pass
            self.assertEqual(guard.chain, [])

    @unittest.skipIf(os.name == 'nt', 'Windows holds the folders, so they cannot be renamed at all')
    def test_folder_swapped_right_after_it_was_made_is_refused_before_the_first_write(self):
        folder = self.root / 'race' / 'w'
        folder.mkdir(parents=True)
        target = folder / 'deep' / 'a'
        swapped = []
        real = layout.redirected

        def swapping(path):
            if Path(path) == target and not swapped:
                swapped.append(True)
                (folder / 'deep').rename(folder / 'deep-moved')
                (folder / 'deep').mkdir()
                (folder / 'deep' / 'a.importing').write_bytes(b'irreplaceable')
            return real(path)

        with layout.DirectoryGuard() as guard, patch.object(layout, 'redirected', swapping):
            guard.pin(folder)
            with self.assertRaisesRegex(ValueError, 'changed during import'):
                with guard.parent(target, folder):
                    self.fail('the first write must not be reached')
        self.assertEqual((folder / 'deep' / 'a.importing').read_bytes(), b'irreplaceable')

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink creation does not require privileges')
    def test_folder_moved_away_and_linked_back_is_refused_for_the_next_file(self):
        folder = self.root / 'link' / 'w'
        outside = self.root / 'outside'
        folder.mkdir(parents=True)
        outside.mkdir()
        with layout.DirectoryGuard() as guard:
            guard.pin(folder)
            with guard.parent(folder / 'deep' / 'one', folder) as check:
                check()
            (folder / 'deep').rename(outside / 'deep')
            (folder / 'deep').symlink_to(outside / 'deep', target_is_directory=True)
            with self.assertRaisesRegex(ValueError, 'changed during import|must not redirect'):
                with guard.parent(folder / 'deep' / 'two', folder):
                    self.fail('a second file must not be written through the link')
        self.assertFalse((outside / 'deep' / 'two').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX symlink creation does not require privileges')
    def test_occupied_symlink_prefix_is_skipped_and_container_redirect_is_refused(self):
        archive = self.archive('model.zip', {'models/a': b'A'})
        value = packs.inspect_archive(archive)
        destination = self.root / 'install'
        (destination / '.fv').mkdir(parents=True)
        elsewhere = self.root / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'keep').write_bytes(b'keep')
        (destination / '.fv' / value['id'][:8]).symlink_to(elsewhere, target_is_directory=True)
        row = packs.import_archive(archive, destination)
        self.assertEqual(Path(row['root']).parent.name, value['id'][:12])
        self.assertEqual(list(elsewhere.iterdir()), [elsewhere / 'keep'])
        other = self.root / 'other'
        other.mkdir()
        (other / '.fv').symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'must not redirect'):
            packs.import_archive(archive, other)
