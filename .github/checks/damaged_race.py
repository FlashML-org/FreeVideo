"""damaged_race.py NEW WORK [v0.8.1=FOLDER]: three programs find the same damaged settings file at one moment, 300 times over, and each saves its own
setting. Windows gives no file a new name while another program has it open, even one that only looks.

Judged: with the source NEW every setting is there afterwards, every time, and the damaged file is kept once. The release before is walked too: it must
lose some, or this computer showed nothing."""
import io, json, os, subprocess, sys, time, urllib.request, zipfile
from pathlib import Path

LAST, ROUNDS, PROGRAMS = 'v0.8.1', int(os.environ.get('RACE_ROUNDS') or 300), 3
WORKER = """
import json, sys
from freevideo_engine.compatibility import Store
print('ready', flush=True)
for line in sys.stdin:
    root, mine = json.loads(line)
    try:
        Store(root).set(dict(gpu=dict(uuid='GPU-%d' % mine), system='this'), 1 + mine % 3, True)
        said = ''
    except Exception as error:
        said = '%s: %s' % (type(error).__name__, error)
    print(json.dumps(said), flush=True)
"""
READ = """
import json, sys
from freevideo_engine.compatibility import Store
for line in sys.stdin:
    print(json.dumps([Store(json.loads(line)).status(dict(gpu=dict(uuid='GPU-%d' % n), system='this')).get('level') for n in range(3)]), flush=True)
"""


def walked(name, tree, work):
    start = lambda code: subprocess.Popen([sys.executable, '-B', '-X', 'utf8', '-c', code], cwd=tree, env=dict(os.environ, PYTHONPATH=str(tree)),
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding='utf-8')
    programs, reader, lost, several, said, began, longest = [start(WORKER) for _ in range(PROGRAMS)], start(READ), 0, 0, {}, time.monotonic(), 0
    for one in programs:
        assert one.stdout.readline().strip() == 'ready', name + ' did not start'
    try:
        for number in range(ROUNDS):
            root = work / name / str(number)
            root.mkdir(parents=True)
            (root / 'compatibility.sqlite3').write_bytes(b'this is no database at all, whatever its name says\n' * 200)
            since = time.monotonic()
            for mine, one in enumerate(programs):
                one.stdin.write(json.dumps([str(root), mine]) + '\n')
            for one in programs:
                one.stdin.flush()
            for one in programs:
                if answer := json.loads(one.stdout.readline()):
                    said[answer] = said.get(answer, 0) + 1
            longest = max(longest, time.monotonic() - since)
            reader.stdin.write(json.dumps(str(root)) + '\n')
            reader.stdin.flush()
            lost += json.loads(reader.stdout.readline()) != [1, 2, 3]
            several += len(list(root.glob('compatibility.sqlite3.damaged-*'))) != 1
    finally:
        for one in (*programs, reader):
            one.kill()
            one.wait(30)
    print('%s: %d rounds in %.0f s, the longest %.1f s; settings lost in %d; the damaged file not kept exactly once in %d; said: %s'
          % (name, ROUNDS, time.monotonic() - began, longest, lost, several, json.dumps(said)), flush=True)
    return lost, several


def main():
    new, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    given = dict(one.split('=', 1) for one in sys.argv[3:])
    before = given.get(LAST)
    for attempt in range(4):
        if before:
            break
        try:
            with urllib.request.urlopen('https://codeload.github.com/FlashML-org/FreeVideo/zip/refs/tags/' + LAST, timeout=90) as answer:
                whole = zipfile.ZipFile(io.BytesIO(answer.read()))
            top = whole.namelist()[0].split('/')[0]
            whole.extractall(work, [one for one in whole.namelist() if one.startswith(top + '/freevideo_engine/') and '/app_dist/' not in one])
            before = work / top
        except (OSError, zipfile.BadZipFile) as error:
            print('%s did not arrive: %s' % (LAST, error), flush=True)
            time.sleep(5 * (attempt + 1))
    if not before:
        print('VERDICT: CANNOT TELL, the release before could not be fetched')
        return 1
    old, now = walked(LAST, Path(before).resolve(), work), walked('new', new, work)
    bad = [words for words, right in (('with this source every setting is kept, every time', now == (0, 0)),
                                      ('%s loses some here, so this computer shows the fault' % LAST, old != (0, 0) or os.name != 'nt')) if not right]
    print('VERDICT:', 'FAIL, not: ' + '; '.join(bad) if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
