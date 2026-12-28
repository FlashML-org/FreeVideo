"""Windows: no curl on the computer starts and curl.se cannot be reached. A copy is made ready from the other address, and it works.

Nothing of the computer is changed. The curls it has are answered for as ones that do not start; the address of curl.se is one that
no name server knows. The file itself really comes from the second address and is really started.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from urllib.parse import urlsplit

from freevideo_engine import curl_windows as tool

NOWHERE = 'https://curl-nowhere.invalid/curl.zip'


@unittest.skipUnless(sys.platform == 'win32', 'the curl for Windows starts on Windows only')
class Repaired(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.env = {name: value for name, value in os.environ.items() if name.upper() not in ('FREEVIDEO_CURL', 'FREEVIDEO_BOOTSTRAP_ROOT', 'FREEVIDEO_HOME')}
        self.spec = tool.catalog()
        self.assertTrue(self.spec.get('mirrors'), 'there is only one address')
        self.enterContext(mock.patch.object(tool, 'catalog', lambda: dict(self.spec, url=NOWHERE)))

    def made_ready(self, env):
        said = []
        path = Path(tool.ensure(self.root, env, progress=said.append))
        report = said[-1]
        print(json.dumps(dict(report, candidates=[(row['origin'], row['status']) for row in report['candidates']]), indent=1), flush=True)
        self.assertEqual((report['status'], report['repair']), ('ready', 'complete'))
        self.assertTrue(path.is_relative_to(self.root) or path.is_relative_to(tool.cache_root(dict(env, FREEVIDEO_HOME=str(self.root)))), path)
        first, last = report['repair_attempts'][0], report['repair_attempts'][-1]
        self.assertEqual((first['source'], first['status']), (urlsplit(NOWHERE).hostname, 'CURL_REPAIR_DNS'))
        self.assertEqual((last['source'], last['status']), (urlsplit(self.spec['mirrors'][0]).hostname, 'ready'))
        # What an installation does next: this copy fetches something.
        got = self.root / 'fetched.txt'
        done = subprocess.run([str(path), '--disable', '--fail', '--silent', '--show-error', '--location', '--max-time', '120', '--range', '0-1023',
                               '--output', str(got), self.spec['mirrors'][0]], env=os.environ, capture_output=True, text=True, timeout=150)
        self.assertEqual((done.returncode, got.exists() and got.read_bytes()[:2]), (0, b'PK'), done.stderr)
        return path

    def test_every_curl_of_the_computer_fails_to_start(self):
        real, asked = tool.probe, []
        def probe(path, env, *seconds):
            if Path(path).is_relative_to(tool.cache_root(dict(env, FREEVIDEO_HOME=str(self.root)))):
                return real(path, env, *seconds)
            asked.append([part.lower() for part in Path(path).parts[-2:]])
            return dict(status='CURL_MISSING_DLL', returncode=0xc0000135, windows_exit_code='0xC0000135')
        with mock.patch.object(tool, 'probe', probe):
            path = self.made_ready(self.env)
            self.assertTrue(['system32', 'curl.exe'] in asked, asked)
            # The next start finds that copy and downloads nothing.
            with mock.patch.object(tool, 'download', side_effect=AssertionError('downloaded again')):
                self.assertEqual(Path(tool.ensure(self.root, self.env)), path)

    def test_there_is_no_curl_at_all(self):
        keep = [entry for entry in self.env.get('PATH', '').split(os.pathsep) if entry and not (Path(entry) / 'curl.exe').is_file() and not (Path(entry) / 'git.exe').is_file()]
        away = {'PATH': os.pathsep.join(keep), **{name: str(self.root / 'none') for name in ('ProgramW6432', 'ProgramFiles', 'ProgramFiles(x86)')}}
        env = {name: value for name, value in self.env.items() if name.upper() not in {one.upper() for one in away} | {'LOCALAPPDATA'}}
        found = list(tool.candidates(dict(env, FREEVIDEO_HOME=str(self.root), **away)))
        usual = [path for origin, path in found if origin.startswith('windows-')]
        with mock.patch.object(tool, 'candidates', lambda env, real=tool.candidates: ((origin, path) for origin, path in real(env) if path not in usual)):
            self.assertEqual(tool.inspect(dict(env, FREEVIDEO_HOME=str(self.root), **away))['status'], 'CURL_NOT_FOUND')
            self.made_ready({**env, **away})


if __name__ == '__main__':
    unittest.main(verbosity=2)
