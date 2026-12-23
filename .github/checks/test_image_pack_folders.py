"""The folders of an image model are made by its download, whatever became of them: a new model folder, one that was moved, and
one whose empty folders were cleaned away. Small files from 127.0.0.1 with the real curl."""
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import unittest
from unittest.mock import patch

from freevideo_engine import failure_details, network
from freevideo_engine.image_gen import image_pack

GROUPS = ('h3-image-core', 'h3-text-encoder', 'h3-image-dit-int8')


@unittest.skipUnless(shutil.which('curl'), 'needs curl')
class FolderTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name)
        self.engine = self.top / 'engine'
        self.engine.mkdir()
        self.enterContext(patch.dict(os.environ, FREEVIDEO_HOME=str(self.engine), no_proxy='127.0.0.1', NO_PROXY='127.0.0.1'))
        files = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                data = files[self.path.rsplit('/', 1)[1]]
                found = re.fullmatch(r'bytes=(\d+)-\d*', self.headers.get('Range') or '')
                start = int(found[1]) if found else 0
                self.send_response(206 if found else 200)
                if found:
                    self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, len(data) - 1, len(data)))
                self.send_header('Content-Length', str(len(data) - start))
                self.end_headers()
                self.wfile.write(data[start:])

            def log_message(self, *_):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        spec = image_pack.catalog()
        for group in GROUPS:
            for row in spec['groups'][group]:
                name = Path(row['file']).name
                files[name] = name.encode() * 100
                row.update(bytes=len(files[name]), sha256=hashlib.sha256(files[name]).hexdigest(),
                           sources=[dict(row['sources'][0], url='http://127.0.0.1:%d/%s' % (server.server_port, name))])
        self.enterContext(patch.object(image_pack, 'catalog', return_value=spec))

    def install(self, root):
        installer = image_pack.Installer(root, engine_root=self.engine, group='h3-image:int8')
        installer.start('install')
        installer.thread.join(60)
        return installer

    def test_a_new_a_moved_and_an_emptied_model_folder(self):
        first, second = self.top / 'chosen by hand' / 'models' / 'vdn', self.top / 'moved' / 'vdn'
        weights = Path('image_gen/h3-image/diffusion_models')
        self.assertEqual(self.install(first).state()['state'], 'done')
        second.parent.mkdir()
        shutil.move(first, second)
        for gone in (weights, weights.parent, Path('image_gen')):
            with self.subTest(gone=str(gone)):
                shutil.rmtree(second / gone)
                state = self.install(second).state()
                self.assertEqual((state['state'], state['reason']), ('done', None))
                self.assertTrue(list((second / weights).glob('*.safetensors')))

    def test_a_folder_that_cannot_be_made_is_named_on_the_card_and_in_the_line_of_the_report(self):
        missing = FileNotFoundError(2, 'The system cannot find the path specified')
        with patch.object(network, 'download', side_effect=missing):
            installer = self.install(self.top / 'models' / 'vdn')
        state = installer.state()
        self.assertEqual((state['state'], state['error']), ('failed', 'FileNotFoundError 2'))
        said = failure_details.image_pack_failure(state['reason'], **{key: state.get(key) for key in ('write', 'stage', 'error')})
        self.assertIn('(FileNotFoundError 2)', said['detail'])
        from freevideo_engine.launcher_session import Session
        self.assertEqual(Session._image_pack_report_line(None, installer).split(', ')[1:], ['failed', 'PackError', 'FileNotFoundError 2'])
        self.assertNotIn(str(self.top), json.dumps(said))


if __name__ == '__main__':
    unittest.main()
