"""Windows: a work is deleted, and what earlier videos left behind is cleared, while another program has one of their files open.

Another process opens a file as a player does. Windows then keeps that file and its folder in place. On a system that does not, the
first check of each case fails: a pass always means that the file was really held.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from freevideo_engine import comfy_library as library, page_state, stopped_run

DAY = '2026-09-29'
HOLD = "import sys, time\nstream = open(sys.argv[1], 'rb')\nstream.read(1)\nprint('open', flush=True)\ntime.sleep(float(sys.argv[2]))\nstream.close()\ntime.sleep(60)\n"
GONE, KEPT = {'rgb.npy': b'frames', 'audio.npy': b'sound'}, {'conditioning.pt': b'input', 'latents.pt': b'sampled'}


def name(number):
    return DAY + '/%032x' % number


def files(video):
    return {path.relative_to(video.parent).as_posix(): path.read_bytes() for path in video.parent.rglob('*') if path.is_file()}


class HeldWorks(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def work(self, number, preview=False):
        """A finished video made on the Create page, gone on from a stopped attempt, as an earlier version left it."""
        video = self.root / 'FreeVideo' / DAY / ('%032x' % number) / 'video.mp4'
        artifacts = video.with_suffix('.artifacts')
        artifacts.mkdir(parents=True)
        video.write_bytes(b'a finished video')
        video.with_suffix('.request.json').write_text(json.dumps(dict(
            success=True, prompt='a paper boat', preview=preview, geometry=dict(width=1344, height=768, frames=121))), encoding='utf-8')
        video.with_suffix('.debug.json').write_text('{}', encoding='utf-8')
        (video.parent / 'comfy-request.json').write_text(json.dumps(dict(status='complete')), encoding='utf-8')
        for log in stopped_run.LOGS:
            (video.parent / log).write_text('log', encoding='utf-8')
        stopped_run.set_aside(video.parent)
        page_state.write(video.parent, dict(display='loop'))
        self.assertTrue((video.parent / page_state.FILE).is_file())
        for item, data in {**GONE, **KEPT}.items():
            (artifacts / item).write_bytes(data)
        return video

    def hold(self, path, seconds=60):
        """The file open in another process for so many seconds; the call that ends it sooner."""
        other = subprocess.Popen([sys.executable, '-I', '-c', HOLD, str(path), str(seconds)], stdout=subprocess.PIPE, text=True)

        def let_go():
            other.kill()
            other.wait()
            other.stdout.close()
        self.addCleanup(let_go)
        self.assertEqual(other.stdout.readline().strip(), 'open')
        with self.assertRaises(OSError, msg='this system does not keep an open file in place'):
            path.rename(path.with_name('moved'))
        return let_go

    def test_a_work_in_use_is_left_whole_and_goes_once_it_is_let_go(self):
        first, second = self.work(1), self.work(2)
        whole, other = files(first), files(second)
        let_go = self.hold(first)
        began = time.monotonic()
        with self.assertRaises(library.DeleteRefused) as caught:
            library.delete_video(self.root, name(1))
        waited = time.monotonic() - began
        print('  tried for %.1f s, then: %s' % (waited, caught.exception.reason), flush=True)
        self.assertEqual(caught.exception.reason, 'in-use')
        self.assertTrue(2 <= waited < 20, waited)
        self.assertEqual(files(first), whole)
        result = library.delete_videos(self.root, [name(1), name(2)])
        self.assertEqual((result['deleted'], [(row['id'], row['reason']) for row in result['skipped']]), ([name(2)], [(name(1), 'in-use')]))
        self.assertEqual((files(first), second.exists()), (whole, False))
        library.undo_deleted(self.root, result['batch'])
        self.assertEqual(files(second), other)
        let_go()
        library.delete_video(self.root, name(1))
        self.assertFalse(first.parent.exists())

    def test_a_work_let_go_while_it_is_tried_again_is_deleted(self):
        work = self.work(3)
        whole = files(work)
        self.hold(work, 1)
        result = library.delete_videos(self.root, [name(3)])
        self.assertEqual((result['deleted'], work.exists()), ([name(3)], False))
        library.undo_deleted(self.root, result['batch'])
        self.assertEqual(files(work), whole)

    def test_what_earlier_videos_left_is_cleared_once_and_a_held_file_at_a_later_start(self):
        done, preview, held, noted = self.work(4), self.work(5, preview=True), self.work(6), self.work(7)
        (noted.parent / 'my notes.txt').write_text('mine', encoding='utf-8')
        before = {video: files(video) for video in (done, preview, held, noted)}
        inside = {video: {'video.artifacts/' + item for item in (GONE if video is preview else {**GONE, **KEPT})} for video in (done, preview, held)}
        marker = self.root / 'FreeVideo' / library._WORKING_RELEASED
        clear = lambda: library.clear_earlier_working_files(self.root, wait=lambda seconds: None)
        let_go = self.hold(held.with_suffix('.artifacts') / 'rgb.npy')
        offered = library.clear_working_files(self.root)['bytes']
        first = clear()
        print('  first start:', first, flush=True)
        self.assertEqual((first['left'], first['freed_bytes']), (1, offered - len(GONE['rgb.npy'])))
        self.assertTrue(json.loads(marker.read_text(encoding='utf-8'))['pending'])
        inside[held].remove('video.artifacts/rgb.npy')

        def expected():
            return {video: {path: data for path, data in had.items() if path not in inside.get(video, ())} for video, had in before.items()}
        self.assertEqual({video: files(video) for video in before}, expected())     # the videos and all else, byte for byte
        let_go()
        self.assertEqual((clear()['left'], json.loads(marker.read_text(encoding='utf-8'))['pending']), (0, False))
        inside[held].add('video.artifacts/rgb.npy')
        self.assertEqual({video: files(video) for video in before}, expected())
        # Every later start looks at the videos saved since, and there are none: a video that was cleared once is not looked at again.
        frames = done.with_suffix('.artifacts') / 'rgb.npy'
        frames.parent.mkdir(exist_ok=True)
        frames.write_bytes(GONE['rgb.npy'])
        self.assertEqual((clear(), frames.exists()), (dict(bytes=0, freed_bytes=0, left=0), True))
        for number in (4, 5, 6):        # and they can still be deleted
            library.delete_video(self.root, name(number))
        self.assertEqual([video.exists() for video in before], [False, False, False, True])


if __name__ == '__main__':
    unittest.main()
