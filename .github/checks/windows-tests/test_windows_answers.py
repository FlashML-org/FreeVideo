from collections import namedtuple
import os
import platform
import subprocess
import sys
import unittest
from unittest.mock import patch

from freevideo_engine import host_arch, windows_answers

Version = namedtuple('Version', 'major minor build platform service_pack')


class Found(Version):
    product_type, service_pack_major, service_pack_minor = 1, 0, 0


def hangs(*keys):
    raise AssertionError('the management service was asked')


@unittest.skipUnless(hasattr(platform, '_wmi_query'), 'this Python does not ask the service')
class WindowsAnswersTests(unittest.TestCase):
    def on_windows(self, code, build=26320):
        for each in (patch.object(platform, '_uname_cache', None), patch.object(platform, '_wmi_query', hangs),
                     patch.object(windows_answers.os, 'name', 'nt'), patch.object(sys, 'platform', 'win32'),
                     patch.object(platform.os, 'uname', side_effect=AttributeError, create=True),
                     patch.object(platform, '_syscmd_ver', side_effect=AssertionError('a command was started')),
                     patch.object(sys, 'getwindowsversion', lambda: Found(10, 0, build, 2, ''), create=True),
                     patch.object(host_arch, '_native_machine_code', return_value=code),
                     patch.dict(os.environ, PROCESSOR_ARCHITECTURE='AMD64', PROCESSOR_IDENTIFIER='AMD64 Family 23, AuthenticAMD')):
            each.start()
            self.addCleanup(each.stop)

    def test_platform_says_the_same_without_the_service(self):
        for code, build, release, machine in ((0x8664, 26320, '11', 'AMD64'), (0x8664, 19045, '10', 'AMD64'),
                                              (0xAA64, 26100, '11', 'ARM64'), (None, 26100, '11', 'AMD64')):
            with self.subTest(machine=machine, build=build, code=code):
                self.on_windows(code, build)
                windows_answers.install()
                found = platform.uname()
                self.assertEqual((found.system, found.release, found.version, found.machine),
                                 ('Windows', release, '10.0.%d' % build, machine))
                self.assertEqual(found.processor, 'AMD64 Family 23, AuthenticAMD')
                self.doCleanups()

    def test_what_is_not_known_is_the_error_platform_expects(self):
        self.on_windows(0x1234)
        for question in (('CPU', 'Architecture'), ('CPU', 'Manufacturer', 'Caption'), ('OS', 'Other'), ('Disk', 'Size')):
            with self.subTest(question=question), self.assertRaises(OSError):
                windows_answers.answer(*question)

    def test_elsewhere_nothing_is_changed(self):
        before = platform._wmi_query
        windows_answers.install()
        self.assertIs(platform._wmi_query, before)

    def test_it_is_in_place_before_the_package_imports_anything_that_asks(self):
        """As on Windows: the package's own first import, with a service that never answers."""
        code = ("import os,sys,platform;"
                "asked=[];platform._wmi_query=lambda *keys:asked.append(keys);"
                "real=os.name;import freevideo_engine.windows_answers as answers;"      # the package has run: nothing asked so far
                "os.name='nt';answers.install();os.name=real;"
                "assert platform._wmi_query is answers.answer;import freevideo_engine.page_service;assert not asked,asked")
        result = subprocess.run([sys.executable, '-B', '-c', code], capture_output=True, text=True, timeout=50)
        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
