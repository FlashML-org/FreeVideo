"""An installation of the release before this one gets the packages this version's page is held to, and nothing else is touched.

    python page_packages.py closed|held <source of the release before> <this source> <new empty folder>

The release's own code makes the environment its page runs in, as its launcher does at the first start: FreeVideo's own Python and
every package, downloaded. Its page service is opened from it. Then this version's code brings the environment up to date, and its
page service opens from it.

  closed  as the launcher does it: the earlier service is closed first
  held    the earlier service still runs and has the packages open. What comes of that is only told; after it is closed the
          environment must be brought up to date all the same

What must hold: each package has the version this source names; the files of a package whose version stays are the same files, not
written again; the page opens from it before and after; asked once more, nothing is done; and this source's cases about sound files
that name their channels one by one pass in it (tests/test_sound_channel_order.py). The last line is VERDICT: PASS, FAIL or, when the
packages of both versions are the same, so that there is nothing to see, CANNOT TELL."""
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

ENSURE = '''import json, sys, time
sys.path.insert(0, sys.argv[1])
from freevideo_engine import page_environment
began = time.time()
python = page_environment.ensure(sys.argv[2])
print('MADE ' + json.dumps(dict(python=str(python), seconds=round(time.time() - began, 1), packages=page_environment.packages())))'''
LOOK = '''import importlib.metadata as m, json, os
rows = {}
for one in m.distributions():
    files = [str(one.locate_file(f)) for f in one.files or [] if '__pycache__' not in str(f)]
    rows[one.metadata['Name'].lower().replace('_', '-')] = [one.version, sorted([f, *(lambda s: (s.st_size, s.st_mtime_ns, s.st_ino))(os.stat(f))] for f in files if os.path.exists(f))]
print(json.dumps(rows))'''
bad = []


def say(good, text):
    print('PASS' if good else 'FAIL', text, flush=True)
    if not good:
        bad.append(text)
    return good


def clean(**more):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('FREEVIDEO_', 'PYTHONPATH', 'UV_', 'VIRTUAL_ENV'))}
    return dict(env, PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', **more)


def ensure(source, engine):
    """What page_environment.ensure of that source gives, in a process of its own; None and what it said where it fails."""
    done = subprocess.run([sys.executable, '-B', '-c', ENSURE, str(source), str(engine)], env=clean(FREEVIDEO_HOME=str(engine)), cwd=str(engine.parent),
                          capture_output=True, encoding='utf-8', errors='replace', timeout=1200)
    made = next((json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith('MADE ')), None)
    return made, (done.stderr or done.stdout)[-1500:]


def look(python):
    return json.loads(subprocess.run([python, '-I', '-X', 'utf8', '-c', LOOK], capture_output=True, encoding='utf-8', check=True, timeout=120).stdout)


class Service:
    def __init__(self, python, source, base, engine, log):
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            self.port = free.getsockname()[1]
        self.log = open(log, 'wb')
        self.process = subprocess.Popen([python, '-u', '-m', 'freevideo_engine.page_service', '--base', str(base), '--port', str(self.port)],
                                        env=clean(FREEVIDEO_HOME=str(engine), PYTHONPATH=str(source)), cwd=str(source), stdout=self.log, stderr=subprocess.STDOUT)

    def opens(self):
        until = time.time() + 120
        while time.time() < until and self.process.poll() is None:
            # Not with urllib: it reads the certificates of this computer even for a page like this one, and this must work whatever they are.
            asked = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
            try:
                asked.request('GET', '/app/create')
                reply = asked.getresponse()
                return reply.status == 200 and b'<script' in reply.read()
            except (OSError, http.client.HTTPException):
                time.sleep(.5)
            finally:
                asked.close()
        return False

    def close(self):
        if self.process.poll() is None:
            if os.name == 'nt':     # what it started too: a file one of them has open cannot be replaced
                subprocess.run(['taskkill', '/T', '/F', '/PID', str(self.process.pid)], capture_output=True)
            self.process.kill()
        self.process.wait(30)
        self.log.close()


def main():
    case, before, now, work = sys.argv[1], *(Path(path).resolve() for path in sys.argv[2:5])
    engine, base = work / '测试 1' / 'FreeVideo-engine', work / '测试 1' / 'FreeVideo-files'
    for folder in (engine, *(base / name for name in ('output', 'input', 'user', 'models'))):
        folder.mkdir(parents=True)
    made, said = ensure(before, engine)
    if not made:
        print(said)
        print('VERDICT: CANNOT TELL, the release before did not make its environment')
        return 2
    print('the release before: %s s, %s' % (made['seconds'], ' '.join(made['packages'])), flush=True)
    first, python = look(made['python']), made['python']
    held = dict(row.split('==') for row in made['packages'])
    say(all(first[name][0] == version for name, version in held.items()), 'its packages are the ones it names')
    service = Service(python, before, base, engine, work / 'before.log')
    say(service.opens(), 'its page opens')
    if case == 'held':
        subprocess.run([python, '-I', '-c', 'import av'], check=True)
        user = subprocess.Popen([python, '-I', '-c', 'import av, av.audio, time; time.sleep(900)'])     # like a video being read there
        time.sleep(3)
        made, said = ensure(now, engine)
        print('NOTE while a program has it open: %s' % (made or 'not brought up to date: ' + said[-600:]), flush=True)
        after = {name: row[0] for name, row in look(python).items()}
        print('NOTE the packages there then: %s' % {name: (version, after.get(name)) for name, version in held.items() if after.get(name) != version}, flush=True)
        user.kill()
        user.wait(30)
    service.close()
    made, said = ensure(now, engine)
    if not say(bool(made), 'this version brings it up to date'):
        print(said)
        print('VERDICT: FAIL')
        return 1
    print('this version: %s s' % made['seconds'], flush=True)
    wanted, second = dict(row.split('==') for row in made['packages']), look(python)
    changed = sorted(name for name in wanted if held.get(name) != wanted[name])
    print('changed: %s' % {name: (held.get(name), wanted[name]) for name in changed}, flush=True)
    if not changed:
        print('VERDICT: CANNOT TELL, both versions name the same packages')
        return 2
    say(made['python'] == python, 'it is the same environment')
    say(all(second.get(name, [None])[0] == version for name, version in wanted.items()), 'each package has the version this source names')
    if case == 'closed':
        again = [name for name in wanted if name not in changed and first[name] != second[name]]
        say(not again, 'the files of every other package are as they were' + (': not ' + ', '.join(again) if again else ''))
    service = Service(python, now, base, engine, work / 'after.log')
    say(service.opens(), "this version's page opens")
    service.close()
    once_more, _ = ensure(now, engine)
    say(bool(once_more) and look(python) == second, 'asked once more, nothing is done (%s s)' % (once_more or {}).get('seconds'))
    cases = now / 'tests/test_sound_channel_order.py'
    if not cases.is_file():         # the published source has it among the checks
        cases.parent.mkdir(exist_ok=True)
        shutil.copyfile(Path(__file__).with_name('windows-tests') / cases.name, cases)
    done = subprocess.run([python, '-B', '-m', 'unittest', '-v', 'tests.test_sound_channel_order'], env=clean(), cwd=str(now), capture_output=True, encoding='utf-8', errors='replace', timeout=300)
    print(done.stderr[-2500:], flush=True)
    say(done.returncode == 0 and 'Ran 2 tests' in done.stderr and 'skipped' not in done.stderr, 'the cases about sound files pass in it')
    for name in ('before.log', 'after.log'):
        if bad:
            print('--- %s\n%s' % (name, (work / name).read_text(encoding='utf-8', errors='replace')[-2000:]))
    print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
