"""Cases that mean something on a real Windows alone, in a file of their own: the computers that make the packages run it, and take no more of the tests
along than that. Everywhere else they are skipped."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == 'nt', 'Only a real Windows can say')
class OnlyWindows(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def test_the_token_of_an_assistant_is_for_this_user_alone(self):
        """Nothing inherited from the folder: this user, the system and administrators only."""
        from freevideo_engine.agent.routes import ensure_token, token_path
        token, saved = ensure_token(self.root), self.root / 'acl.txt'
        who = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], check=True, capture_output=True).stdout
        user = re.search(rb'S-1-\d+(?:-\d+)+', who)[0].decode('ascii')

        def assert_private():
            subprocess.run(['icacls', str(token_path(self.root)), '/save', str(saved), '/q'], check=True, capture_output=True)
            dacl = saved.read_bytes().decode('utf-16').split('D:', 1)[1].split('S:', 1)[0]
            if user.endswith('-500'):           # Windows writes the built-in administrator of the computer in two letters
                dacl = dacl.replace(';LA)', ';' + user + ')')
            self.assertTrue(dacl.startswith('P'), dacl)
            self.assertEqual(sorted(re.findall(r'\(([^()]*)\)', dacl)), sorted('A;;FA;;;' + who for who in (user, 'SY', 'BA')))
        assert_private()
        # An old or copied token that every account may read.
        subprocess.run(['icacls', str(token_path(self.root)), '/grant', '*S-1-1-0:(R)', '/q'], check=True, capture_output=True)
        self.assertEqual(ensure_token(self.root), token)
        assert_private()

    def test_a_shortcut_is_written_in_a_folder_that_is_not_english_without_powershell(self):
        from freevideo_engine.desktop_shortcut import write_link
        path = self.root / 'FreeVideo 中文.lnk'
        write_link(path, Path(sys.executable), ['-c', "print('中文')"], self.root, SOURCE / 'freevideo_engine/assets/icon.ico')
        self.assertEqual(path.read_bytes()[:4], b'\x4c\0\0\0')
        self.assertGreater(path.stat().st_size, 76)

    def test_a_video_stays_while_a_file_of_it_is_open_and_goes_once_it_is_closed(self):
        from freevideo_engine import comfy_library
        names = ['2026-09-29/%032x' % number for number in (1, 2)]
        first, second = (self.root / 'FreeVideo' / name / 'video.mp4' for name in names)
        for path in (first, second):
            path.parent.mkdir(parents=True)
            path.write_bytes(b'completed video fixture')
            path.with_suffix('.request.json').write_text(json.dumps(dict(success=True, prompt='a prompt', geometry=dict(width=1344, height=768, frames=243))), encoding='utf-8')
        with open(first, 'rb'), mock.patch.object(comfy_library, '_HELD_WAITS', (.05,)), self.assertRaises(comfy_library.DeleteRefused) as refused:
            comfy_library.delete_video(self.root, names[0])
        self.assertTrue(comfy_library._held_open(refused.exception), repr(refused.exception.__cause__))
        self.assertTrue(first.is_file())
        stream = open(second, 'rb')
        closing = threading.Timer(.4, stream.close)
        closing.start()
        try:
            self.assertEqual(comfy_library.delete_video(self.root, names[1])['left'], 0)
        finally:
            closing.join()
        self.assertFalse(second.exists())


if __name__ == '__main__':
    unittest.main()
