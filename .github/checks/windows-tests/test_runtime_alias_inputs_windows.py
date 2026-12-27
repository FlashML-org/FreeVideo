"""Native alias identity/refusal tests. All junctions belong to TEMP fixtures."""
import ctypes
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from freevideo_engine import runtime_alias as alias, variant_cleanup as vc, version_cleanup as version
from tests.test_variant_cleanup import make_catalog, install, ACTIVE, OLD


@unittest.skipUnless(os.name == 'nt', 'Windows 原生联接和 8.3 身份检查')
class AliasInputsWindowsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='af3-native-')
        self.addCleanup(temporary.cleanup)
        self.base = Path(alias.plain(alias.resolved(temporary.name), windows=True))
        self.junctions = []
        # Registered after TemporaryDirectory so junctions are disposed first.
        self.addCleanup(self.remove_junctions)
        self.profile = self.base / 'Long Profile Directory'
        self.profile.mkdir()
        self.profile_link = self.base / 'ProfileLink'
        self.junction(self.profile, self.profile_link)
        self.parent = self.profile_link / 'FV'
        self.root = self.base / 'real'
        self.root.mkdir()
        (self.root / 'portable.json').write_text('{}')
        self.foreign = self.base / 'foreign'
        self.foreign.mkdir()
        self.enterContext(patch.object(alias._backend, 'locations', return_value=[self.parent]))
        self.enterContext(patch.object(alias, 'ALIAS_ROOT_RESERVE', 259))
        self.enterContext(patch.dict(os.environ, FREEVIDEO_RUNTIME_ALIAS='1'))

    def junction(self, target, path):
        # This is the production backend, never mklink or a privilege-dependent symlink.
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = alias._backend.create(target, path)
        self.junctions.append((path, target))
        alias._backend.close(handle)

    def remove_junctions(self):
        for path, target in reversed(self.junctions):
            if os.path.lexists(path) and alias.is_junction(path):
                self.assertTrue(alias._backend.remove(path, target), 'Could not dispose fixture junction: ' + str(path))

    def make_view(self):
        view = alias.runtime_view(self.root)
        self.junctions.append((view, self.root))
        return view

    def short_parent(self):
        parent = self.profile / 'FV'
        function = ctypes.WinDLL('kernel32', use_last_error=True).GetShortPathNameW
        function.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        function.restype = ctypes.c_uint32
        count = function(str(parent), None, 0)
        if not count:
            reason = 'GetShortPathNameW unavailable: winerror=' + str(ctypes.get_last_error())
            print(reason, flush=True)
            self.skipTest(reason)
        buffer = ctypes.create_unicode_buffer(count + 1)
        if not function(str(parent), buffer, len(buffer)):
            reason = 'GetShortPathNameW failed: winerror=' + str(ctypes.get_last_error())
            print(reason, flush=True)
            self.skipTest(reason)
        short = Path(buffer.value)
        if alias._normal(short) == alias._normal(parent):
            reason = 'FV parent has no distinct 8.3 spelling (8.3 names may be disabled)'
            print(reason, flush=True)
            self.skipTest(reason)
        return short

    def check_r1(self, use_short=False):
        view = self.make_view()
        other_parent = self.short_parent() if use_short else self.profile / 'FV'
        for spelling in (view, other_parent / view.name):
            self.assertEqual(alias.checked_real_path(spelling / 'engine'), self.root / 'engine')
            self.assertTrue(alias.is_view(spelling))
        self.assertTrue(alias._backend.remove(view, self.root))
        self.junction(self.foreign, view)
        old = self.foreign / 'engine/old'
        old.mkdir(parents=True)
        precious = old / 'precious'
        precious.write_bytes(b'owned')
        for spelling in (view, other_parent / view.name):
            with self.subTest(spelling=str(spelling)):
                self.assertEqual(alias.real_path(spelling / 'engine'), spelling / 'engine')
                self.assertFalse(alias.is_view(spelling))
                with self.assertRaises(alias.AliasUnavailable) as error:
                    alias.checked_real_path(spelling / 'engine')
                self.assertEqual(error.exception.reason, 'invalid')
                self.assertEqual(version.remove(spelling / 'engine/old', spelling / 'engine', []), 0)
                self.assertEqual(precious.read_bytes(), b'owned')
        self.assertTrue(alias._backend.remove(view, self.foreign))
        view.mkdir()
        for spelling in (view, other_parent / view.name):
            with self.assertRaises(alias.AliasUnavailable):
                alias.checked_real_path(spelling / 'engine')
        view.rmdir()
        missing = self.base / 'missing'
        missing.mkdir()
        self.junction(missing, view)
        missing.rmdir()
        for spelling in (view, other_parent / view.name):
            with self.assertRaises(alias.AliasUnavailable):
                alias.checked_real_path(spelling / 'engine')

    def test_r1_parent_junction_alternate_spelling(self):
        self.check_r1()

    def test_r1_get_short_path_parent_spelling(self):
        self.check_r1(use_short=True)

    def test_another_junction_to_the_alias_folder_is_never_ordinary_input(self):
        view = self.make_view()
        shortcut = self.base / 'Elsewhere' / 'Shortcut'
        self.junction(self.profile / 'FV', shortcut)
        spelling = shortcut / view.name
        # Even a valid alias is neither translated nor accepted through the user's own junction.
        self.assertEqual(alias.real_path(spelling / 'engine'), spelling / 'engine')
        self.assertFalse(alias.is_view(spelling))
        with self.assertRaises(alias.AliasUnavailable):
            alias.checked_real_path(spelling / 'engine')
        self.assertTrue(alias._backend.remove(view, self.root))
        self.junction(self.foreign, view)
        old = self.foreign / 'engine/old'
        old.mkdir(parents=True)
        precious = old / 'precious'
        precious.write_bytes(b'owned')
        with self.assertRaises(alias.AliasUnavailable) as error:
            alias.checked_real_path(spelling / 'engine')
        self.assertEqual(error.exception.reason, 'invalid')
        self.assertEqual(version.remove(spelling / 'engine/old', spelling / 'engine', []), 0)
        self.assertEqual(precious.read_bytes(), b'owned')
        # A folder elsewhere that happens to carry the same name stays ordinary.
        ordinary = self.base / 'Models' / view.name / 'engine'
        ordinary.mkdir(parents=True)
        self.assertEqual(alias.checked_real_path(ordinary), ordinary)
        self.assertEqual(alias.real_path(ordinary), ordinary)

    def test_r2_invalid_ordinary_slot_scan_and_clean_leave_no_locks(self):
        view = self.make_view()
        self.assertTrue(alias._backend.remove(view, self.root))
        view.mkdir()
        engine = view / 'engine'
        engine.mkdir()
        catalog = make_catalog()
        active = install(engine, catalog, ACTIVE)
        old = vc.variant_folder(engine, catalog, OLD)
        old.mkdir(parents=True)
        (engine / 'machine.json').write_text(json.dumps({'cache': str(active / catalog['variants'][ACTIVE]['cache_prefix'])}))
        before = {str(p.relative_to(engine)): p.read_bytes() if p.is_file() else None for p in engine.rglob('*')}
        for spelling in (view, self.profile / 'FV' / view.name):
            plan = vc.scan(spelling / 'engine', catalog)
            self.assertEqual(plan['blockers'], ['invalid runtime alias'])
            with self.assertRaises(alias.AliasUnavailable):
                vc.clean(plan, catalog)
        after = {str(p.relative_to(engine)): p.read_bytes() if p.is_file() else None for p in engine.rglob('*')}
        self.assertEqual(before, after)
        self.assertTrue(old.exists())
