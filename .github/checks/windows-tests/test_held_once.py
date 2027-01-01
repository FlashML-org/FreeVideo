"""A saved setting or record that another program only looks at for a moment: Windows refuses to replace or open it then, and it is saved and read all the
same, a moment later. Each case is refused twice here."""
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from freevideo_engine import accel_sets, comfy_service, monitoring, proxy, shared_file, user_store
from freevideo_engine.tasks import feed


class HeldOnce(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    @contextmanager
    def held(self, *names, times=2):
        """What `names` says is refused `times` times, as on Windows: a new file in its place, or its own new name."""
        left, replace, read = [times], os.replace, Path.read_text

        def refused(*paths):
            if left[0] and any(Path(path).name.startswith(names) for path in paths):
                left[0] -= 1
                raise PermissionError(13, 'in use', str(paths[-1]))

        def replaced(source, target, **more):
            refused(source, target)
            return replace(source, target, **more)

        def opened(path, *words, **more):
            refused(path)
            return read(path, *words, **more)
        with patch.object(shared_file, 'windows', lambda: True), patch.object(shared_file, 'WAIT_SECONDS', .001), patch.object(os, 'replace', replaced), \
                patch.object(Path, 'read_text', opened):
            yield left
        self.assertEqual(left, [0], 'it was never refused')

    def queue(self):
        line = feed.Feed.__new__(feed.Feed)
        line.path, line.jobs, line.paused_at = self.root / 'queue.json', SimpleNamespace(paused=True), 5
        return line

    def test_the_paused_queue_is_still_paused_after_a_restart(self):
        line = self.queue()
        with self.held('queue.json'), self.assertNoLogs(level='WARNING'):
            line._write()
        with self.held('queue.json'):
            self.assertIs(line._read()['paused'], True)

    def test_the_key_of_the_service_stays_the_same(self):
        with self.held(comfy_service.TOKEN):
            key = comfy_service.token(self.root)
        with self.held(comfy_service.TOKEN):
            self.assertEqual(comfy_service.token(self.root), key)

    def test_the_typed_proxy_is_kept_and_used(self):
        with patch.object(proxy, '_chosen_file', lambda: self.root / 'proxy.json'):
            with self.held('proxy.json'):
                proxy.choose('http://127.0.0.1:8080')
            with self.held('proxy.json'):
                self.assertEqual(proxy.chosen(), 'http://127.0.0.1:8080')

    def test_a_change_of_the_acceleration_is_kept_beside_a_file_that_cannot_be_read(self):
        store = accel_sets.Sets(self.root)
        store.path.parent.mkdir(parents=True, exist_ok=True)
        store.path.write_text('{"half', encoding='utf-8')
        with self.held(store.path.name):
            store.change(lambda value: value.update(hinted=True))
        self.assertEqual(json.loads(store.path.read_text(encoding='utf-8')).get('hinted'), True)
        self.assertEqual((self.root / 'accel-unreadable-1.json').read_text(encoding='utf-8'), '{"half')

    def test_a_damaged_record_of_the_page_reads_as_nothing_and_is_kept_aside(self):
        path = self.root / 'record.json'
        path.write_text('{"half', encoding='utf-8')
        with self.held('record.json'), self.assertLogs(level='WARNING'):
            self.assertIsNone(user_store._load(path))
        self.assertFalse(path.exists())
        self.assertEqual(user_store._aside(path).read_text(encoding='utf-8'), '{"half')

    def test_bytes_take_the_place_of_a_file(self):
        path = self.root / 'kept.bin'
        path.write_bytes(b'before')
        with self.held('kept.bin'):
            monitoring.replace_bytes(path, b'after', temporary=self.root / 'kept.bin.new')
        self.assertEqual(path.read_bytes(), b'after')

    def test_one_that_stays_held_is_said_as_before_and_leaves_what_was_there(self):
        path = self.root / 'kept.bin'
        path.write_bytes(b'before')
        with self.assertRaises(PermissionError), self.held('kept.bin', times=shared_file.TRIES):
            monitoring.replace_bytes(path, b'after', temporary=self.root / 'kept.bin.new')
        self.assertEqual(path.read_bytes(), b'before')


if __name__ == '__main__':
    unittest.main()
