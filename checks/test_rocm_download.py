import contextlib
import hashlib
import http.server
import io
import json
import pathlib
import tempfile
import threading
import unittest
from unittest.mock import patch
from scripts import download_rocm_models


class ModelDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.temporary.name)
        (self.root/'containers/rocm').mkdir(parents=True)
        payload = b'hello\n'
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
            def log_message(self, *_):
                pass
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.row = {'path':'model.bin', 'bytes':6, 'sha256':hashlib.sha256(payload).hexdigest(),
                    'url':f'http://127.0.0.1:{self.server.server_port}/model.bin'}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.temporary.cleanup()

    def run_download(self):
        (self.root/'containers/rocm/models.json').write_text(json.dumps({'total_bytes':6,'files':[self.row]}))
        with patch.object(download_rocm_models,'__file__',str(self.root/'scripts/download.py')), \
             patch.dict('os.environ',{'FREEVIDEO_MODEL_ROOT':str(self.root/'models')}), \
             contextlib.redirect_stdout(io.StringIO()):
            download_rocm_models.main()

    def test_download_and_reuse_verified_file(self):
        self.run_download()
        self.assertEqual((self.root/'models/model.bin').read_bytes(),b'hello\n')
        self.assertFalse((self.root/'models/model.bin.part').exists())
        self.run_download()
        self.assertEqual((self.root/'models/model.bin').read_bytes(),b'hello\n')

    def test_reject_same_size_corruption_without_overwriting(self):
        self.run_download()
        path=self.root/'models/model.bin'
        path.write_bytes(b'HELLO\n')
        with self.assertRaisesRegex(RuntimeError,'checksum mismatch'):
            self.run_download()
        self.assertEqual(path.read_bytes(),b'HELLO\n')

    def test_git_blob_identity_for_small_metadata(self):
        self.row['sha256']=None
        self.row['git_blob']='ce013625030ba8dba906f756967f9e9ca394464a'
        self.run_download()
        self.assertEqual((self.root/'models/model.bin').read_bytes(),b'hello\n')


if __name__=='__main__':
    unittest.main()
