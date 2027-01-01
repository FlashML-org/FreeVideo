import ctypes
import os
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import macos_power


class MacPowerTests(unittest.TestCase):
    def libraries(self, *, status=0, strings=(101, 102)):
        cf, io = Mock(), Mock()
        cf.CFStringCreateWithCString.side_effect = strings
        def create(kind, level, reason, output):
            self.assertEqual((kind, level, reason), (101, 255, 102))
            ctypes.cast(output, ctypes.POINTER(ctypes.c_uint32))[0] = 47
            return status
        io.IOPMAssertionCreateWithName.side_effect = create
        return cf, io

    def test_native_binding_and_release(self):
        cf, io = self.libraries()
        with patch.object(macos_power.sys, 'platform', 'darwin'), \
                patch.object(macos_power.ctypes, 'CDLL', side_effect=[cf, io]):
            with macos_power.awake() as held:
                self.assertTrue(held)
                io.IOPMAssertionRelease.assert_not_called()
                self.assertEqual([call.args[1] for call in cf.CFStringCreateWithCString.call_args_list],
                                 [b'PreventUserIdleSystemSleep', b'FreeVideo generation'])
                self.assertEqual([call.args[0] for call in cf.CFRelease.call_args_list], [102, 101])
            io.IOPMAssertionRelease.assert_called_once_with(47)

    def test_body_failure_and_interrupt_release_once(self):
        for error in (RuntimeError('worker failed'), KeyboardInterrupt()):
            release = Mock()
            with patch.object(macos_power.sys, 'platform', 'darwin'), \
                    patch.object(macos_power, '_create', return_value=(release, 7)):
                with self.assertRaises(type(error)) as raised:
                    with macos_power.awake():
                        raise error
                self.assertIs(raised.exception, error)
                release.assert_called_once_with(7)

    def test_failure_is_optional_and_strings_are_released(self):
        for options, releases in ((dict(status=5), [102, 101]), (dict(strings=(101, None)), [101])):
            cf, io = self.libraries(**options)
            with patch.object(macos_power.sys, 'platform', 'darwin'), \
                    patch.object(macos_power.ctypes, 'CDLL', side_effect=[cf, io]):
                with macos_power.awake() as held:
                    self.assertFalse(held)
            io.IOPMAssertionRelease.assert_not_called()
            self.assertEqual([call.args[0] for call in cf.CFRelease.call_args_list], releases)
        with patch.object(macos_power.sys, 'platform', 'darwin'), \
                patch.object(macos_power, '_create', side_effect=OSError('unavailable')):
            with macos_power.awake() as held:
                self.assertFalse(held)

    def test_other_platforms_do_not_load_frameworks(self):
        for platform in ('linux', 'win32'):
            with patch.object(macos_power.sys, 'platform', platform), \
                    patch.object(macos_power, '_create') as create:
                with macos_power.awake() as held:
                    self.assertFalse(held)
                create.assert_not_called()

    def test_nested_requests_release_their_own_assertions(self):
        release = Mock()
        with patch.object(macos_power.sys, 'platform', 'darwin'), \
                patch.object(macos_power, '_create', side_effect=[(release, 1), (release, 2)]):
            with macos_power.awake():
                with macos_power.awake():
                    pass
                release.assert_called_once_with(2)
        self.assertEqual([call.args[0] for call in release.call_args_list], [2, 1])

    @unittest.skipUnless(sys.platform == 'darwin', 'Native macOS required')
    def test_native_assertion_lifetime(self):
        def owned():
            value = subprocess.check_output(['/usr/bin/pmset', '-g', 'assertions'], text=True)
            return [line for line in value.splitlines()
                    if 'pid %s(' % os.getpid() in line and 'FreeVideo generation' in line]
        self.assertEqual(owned(), [])
        with macos_power.awake() as held:
            self.assertTrue(held)
            rows = owned()
            self.assertEqual(len(rows), 1)
            self.assertIn('PreventUserIdleSystemSleep', rows[0])
        self.assertEqual(owned(), [])


if __name__ == '__main__':
    unittest.main()
