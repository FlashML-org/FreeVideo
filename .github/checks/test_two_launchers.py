"""Two launchers of one installation are open, one of them stuck and answering again: the update is fetched once, and the icon never goes
back to the older version. Two processes, each with the source's own update client; only the transfer itself is a stand-in, which writes the
real partial file slowly. If both fetched, both would write that file and the count below would say 2."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

SOURCE = Path(sys.modules['freevideo_engine'].__file__).parents[1] if 'freevideo_engine' in sys.modules else Path(sys.path[0])
BODY = b'MZ' + bytes(range(256)) * 4000
LAUNCHER = '''
import json, sys, time
from pathlib import Path
from unittest.mock import patch
source, root, candidate, current = sys.argv[1:5]
sys.path.insert(0, source); root = Path(root)
from freevideo_engine import keep_awake, launcher_update as update
body = b'MZ' + bytes(range(256)) * 4000
def transfer(candidates, path, expected, progress=None, **options):
    with open(root / 'fetched.txt', 'a') as note: note.write('one\\n')
    partial = path.with_suffix(path.suffix + '.partial')
    with open(partial, 'wb') as stream:
        for at in range(0, len(body), 40000):
            stream.write(body[at:at + 40000]); stream.flush(); time.sleep(.12)
            progress(min(at + 40000, len(body)), len(body), 1000)
    partial.replace(path)
client = update.UpdateClient(json.loads(current), root)
print('open', flush=True); sys.stdin.readline()
seen = set()
with patch.object(update.network, 'download', side_effect=transfer), patch.object(update, 'withdrawn', return_value=False), \\
        patch.object(update, '_signature_verifier', return_value=None), patch.object(keep_awake.KEEPER, 'take', return_value=None):
    client.run('download', json.loads(candidate))
    while client.busy:
        seen.add((client.state.get('progress') or {}).get('done'))
        time.sleep(.02)
    row = client.state
    there = update.overtaken(client, row) if row['status'] == 'ready' else None
print(json.dumps(dict(status=row['status'], error=row.get('error'), steps=len(seen - {None}), overtaken=there and there['revision'])), flush=True)
'''


class TwoLaunchers(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='FreeVideo two 中文 ')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        from freevideo_engine import launcher_update as update
        self.update = update
        self.current = dict(schema=1, repository=update.REPOSITORY, channel=update.CHANNEL, revision='1' * 40, built_at=100, version='0.7.9')
        self.next = dict(self.current, revision='2' * 40, built_at=200,
                         asset=dict(id=42, bytes=len(BODY), sha256=hashlib.sha256(BODY).hexdigest()))
        self.newest = dict(self.next, revision='4' * 40, built_at=300)

    def launcher(self):
        process = subprocess.Popen([sys.executable, '-B', '-c', LAUNCHER, str(SOURCE), str(self.root), json.dumps(self.next), json.dumps(self.current)],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (process.poll() is None and process.kill(), process.wait(20), process.stdin.close(), process.stdout.close(), process.stderr.close()))
        self.assertEqual(process.stdout.readline().strip(), 'open')
        return process

    def go(self, process):
        process.stdin.write('\n'); process.stdin.flush()

    def answer(self, process):
        line = process.stdout.readline()
        self.assertTrue(line.startswith('{'), line + (process.stderr.read() if not line else ''))
        return json.loads(line)

    def test_both_press_update_at_the_same_time_and_the_file_comes_once(self):
        two = [self.launcher(), self.launcher()]
        for process in two:
            self.go(process)
        rows = [self.answer(process) for process in two]
        self.assertEqual([row['status'] for row in rows], ['ready', 'ready'], rows)
        self.assertEqual((self.root / 'fetched.txt').read_text().split(), ['one'])
        self.assertGreater(min(row['steps'] for row in rows), 3, 'the one that waits shows how far the other one is')
        target = self.update.executable_path(self.root, self.next)
        self.assertTrue(self.update.verified(target, self.next['asset']))
        self.assertEqual(sorted(path.name for path in target.parent.iterdir()), [target.name])

    def test_a_launcher_that_is_ended_while_it_fetches_leaves_the_way_free(self):
        first, second = self.launcher(), self.launcher()
        self.go(first)
        until = time.monotonic() + 20
        while not (self.root / 'fetched.txt').is_file() and time.monotonic() < until:
            time.sleep(.02)
        self.go(second); time.sleep(.6)
        first.kill(); first.wait(20)
        self.assertEqual(self.answer(second)['status'], 'ready')

    def test_the_one_that_answers_again_goes_on_with_the_version_the_other_started(self):
        stuck = self.launcher()
        self.update.save(self.root / 'updates/active.json', dict(approved=True, candidate=self.newest))
        self.go(stuck); row = self.answer(stuck)
        self.assertEqual((row['status'], row['overtaken']), ('ready', self.newest['revision']))
        later = self.launcher()     # opened after that: it was the icon's version from the start, so its update is left alone
        self.go(later)
        self.assertEqual(self.answer(later)['overtaken'], None)


if __name__ == '__main__':
    unittest.main()
