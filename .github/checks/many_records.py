"""many_records.py NEW WORK [OLD]: how long a start takes to read many earlier task records, in the last release and in this source.

NEW is the source to check, WORK an empty folder. OLD is the source of the last release; without it that is downloaded. The records are finished
ones, written as FreeVideo writes them, and each start reads its own fresh copy. PASS: every start read every record, and this source took at
most half as long as the last release, in both rounds. Anything else says so and is red: the release then does not say that it starts faster.

Before that, the page service of this source is opened three times over a folder with 71 such records, as FreeVideo opens it: each time the page
answers, and not one record is written, taken away or added."""
import http.client, io, json, os, socket, subprocess, sys, time, urllib.request, zipfile
from pathlib import Path

LAST, RECORDS, LIMIT = 'v0.7.12', (500, 2000), 240
ONE = r'''
import json, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from freevideo_engine.agent import jobs
if len(sys.argv) > 4:
    jobs.windows = lambda *a, **k: True      # a trial on another system: the way Windows writes them
class Port:
    def __init__(self, root):
        self.input_root, self.output_root = root / 'input', root / 'output'
        self.input_root.mkdir(parents=True), self.output_root.mkdir()
    def has_queue(self): return False
    def queue_busy(self): return False
    def image_busy(self): return False
    def vlm_busy(self): return False
    def chain_runner(self): return None
    def capability_snapshot(self, query): return dict(status='unavailable')
    def snapshot(self): return [], []
root, count = Path(sys.argv[2]), int(sys.argv[3])
folder, port, now = root / 'jobs', Port(root), time.time()
folder.mkdir()
for n in range(count):
    row = dict(id='j%012x' % n, kind='generate', status='succeeded', spec=dict(prompt='a cat', single_max_frames=None), created_at=now - 100,
               updated_at=now - 100, finished_at=now - 90, result={}, _receipt_revision=n)
    with (folder / (row['id'] + '.json')).open('w', encoding='utf-8', newline='\r\n') as stream:      # as Windows writes them
        stream.write(json.dumps(row, indent=1))
before = {path.name: path.stat().st_mtime_ns for path in folder.glob('j*.json')}
began, used = time.monotonic(), time.process_time()
store = jobs.Jobs(port, folder)
took, used = time.monotonic() - began, time.process_time() - used
written = sum(path.stat().st_mtime_ns != before.get(path.name) for path in folder.glob('j*.json'))
print('READ ' + json.dumps(dict(read=len(store.jobs), written=written, seconds=round(took, 2), processor=round(used, 2))), flush=True)
import os
os._exit(0)
'''


def record(n, now):
    return dict(id='j%012x' % n, kind='generate', status='succeeded', spec=dict(prompt='a cat', single_max_frames=None), created_at=now - 100,
                updated_at=now - 100, finished_at=now - 90, result={}, _receipt_revision=n)


def opened(new, work, bad, count=71, times=3):
    base, home = work / 'opened/files', work / 'opened/engine'
    folder = base / 'output/FreeVideo/.agent/jobs'
    for one in (folder, base / 'input', base / 'user', base / 'models', home):
        one.mkdir(parents=True)
    now = time.time()
    for n in range(count):
        with (folder / ('j%012x.json' % n)).open('w', encoding='utf-8', newline='\r\n') as stream:
            stream.write(json.dumps(record(n, now), indent=1))
    look = lambda: {path.name: (path.stat().st_mtime_ns, path.read_bytes()) for path in folder.iterdir() if path.is_file()}
    for turn in range(times):
        before = look()
        with socket.socket() as one:
            one.bind(('127.0.0.1', 0))
            port = one.getsockname()[1]
        said = work / ('opened/%d.log' % turn)
        with said.open('wb') as log:
            page = subprocess.Popen([sys.executable, '-B', '-X', 'utf8', '-m', 'freevideo_engine.page_service', '--base', str(base), '--port', str(port)], cwd=new,
                                    env=dict(os.environ, FREEVIDEO_HOME=str(home), FREEVIDEO_BACKGROUND_COMPILE='0'), stdin=subprocess.DEVNULL, stdout=log, stderr=log)
        began, there = time.monotonic(), 0
        while time.monotonic() - began < 90 and page.poll() is None and not there:
            try:
                with urllib.request.urlopen('http://127.0.0.1:%d/freevideo/library' % port, timeout=20) as answer:
                    there = time.monotonic() - began if answer.status == 200 else 0
            except OSError:
                time.sleep(.3)
        if there:
            time.sleep(3)       # what a start still does right after it answers
        page.kill()
        page.wait(20)
        after = look()
        changed = sum(after.get(name) != row for name, row in before.items()) + len(set(after) - set(before))
        print('opening %d with %d records: %s; records written, gone or new: %d' % (turn + 1, count, 'answers after %.1f s' % there if there else 'DOES NOT ANSWER', changed), flush=True)
        if not there:
            print(said.read_text(encoding='utf-8', errors='replace')[-1200:])
            bad.append('it did not open')
        if changed:
            bad.append('an opening wrote unchanged records')


def release(work):
    address = 'https://codeload.github.com/FlashML-org/FreeVideo/zip/refs/tags/' + LAST
    for attempt in range(4):
        try:
            with urllib.request.urlopen(address, timeout=60) as answer:
                whole = zipfile.ZipFile(io.BytesIO(answer.read()))
            break
        except (OSError, http.client.HTTPException, zipfile.BadZipFile) as error:
            print('The last release did not arrive (%s)' % error, flush=True)
            time.sleep(5 * (attempt + 1))
    else:
        return None
    top = whole.namelist()[0].split('/')[0]
    whole.extractall(work, [name for name in whole.namelist() if name.startswith((top + '/freevideo_engine/', top + '/web/')) and '/app_dist/' not in name])
    return work / top


def main():
    new, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    old = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else release(work)
    if old is None:
        print('VERDICT: NOT MEASURED, the last release could not be fetched')
        return 1
    trial, bad = [] if os.name == 'nt' else ['as Windows'], []
    if trial:
        print('NOT WINDOWS: a trial of this script only')
    opened(new, work, bad)
    for count in RECORDS:
        took = dict(old=[], new=[])
        for turn, side in enumerate(('old', 'new', 'new', 'old')):
            try:
                ran = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', ONE, str(old if side == 'old' else new), str(work / ('%s-%d-%d' % (side, count, turn))),
                                      str(count), *trial], capture_output=True, encoding='utf-8', errors='replace', timeout=LIMIT)
                said = next((json.loads(line[5:]) for line in ran.stdout.splitlines() if line.startswith('READ ')), None)
            except subprocess.TimeoutExpired:
                ran, said = None, None
            print('%5d records, %s: %s' % (count, LAST if side == 'old' else 'this source', said or 'NO ANSWER ' + (ran.stderr[-600:] if ran else 'in %d s' % LIMIT)), flush=True)
            if not said or said['read'] != count:
                bad.append('a start did not read them all')
                continue
            took[side].append(said['seconds'])
            if side == 'new' and said['written']:
                bad.append('this source wrote %d unchanged records' % said['written'])
            if side == 'old' and not said['written']:
                bad.append('the last release wrote none: the comparison says nothing')
        if count == RECORDS[-1] and len(took['old']) == len(took['new']) == 2 and max(took['new']) > min(took['old']) / 2:
            bad.append('not faster')
    print('VERDICT: ' + ('PASS' if not bad else 'FAIL: ' + '; '.join(dict.fromkeys(bad))))
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
