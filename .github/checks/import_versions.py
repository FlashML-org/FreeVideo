"""How long a new process of the engine takes to load its program in installations of several versions, one of them updated from an older version.

    python import_versions.py <new empty folder> <name>=<source of a launcher>[,<source of the version it is then updated to>] ...

Each installation is made whole and for real as whole_install.py makes it, without a graphics card and without models. An update does what the launcher
does at the first start of a new version: the source is put in place, the environment is bound to it, and the packages that changed are replaced.
Then all of them are measured in turns, on the same computer: after the system's cache of files was emptied, and at once once more. How many
compiled files of Python each has is counted before and after. It only measures and always ends with 0; import_time.py beside it says what is loaded."""
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import threading
import time

import import_time as one

ROUNDS = 3
MINUTES = 32                    # no new step after this
END = 35                        # and the end of everything, whatever still hangs: a longer one would make the job red
HERE = Path(__file__).resolve().parent
UPDATE = '''
import json, sys
from pathlib import Path
from freevideo_engine import engine_binding, package_updates
from freevideo_engine.desktop_runtime import materialize_source
engine, bundle = Path(sys.argv[1]), Path(sys.argv[2])
source = materialize_source(bundle, engine / 'launcher' / 'source')
machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
engine_binding.rebind(engine, machine, source)
print('packages that still wait:', package_updates.pending_at_start(engine))
'''


def indented(text):
    return '\n'.join('  ' + line for line in text.splitlines())


def environment(engine, source):
    env = dict(os.environ, FREEVIDEO_HOME=str(engine), PYTHONPATH=str(source), PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    for name in 'CUDA_VISIBLE_DEVICES', 'PYTHONDONTWRITEBYTECODE':
        env.pop(name, None)
    return env


class Installation:
    def __init__(self, name, folder, sources, until):
        self.name, self.engine, self.rows, self.until = name, folder / 'FreeVideo' / 'FreeVideo-engine', [], until
        self.engine.mkdir(parents=True)
        # Each version puts its own source in place, by its own code.
        put = 'import sys; from pathlib import Path; from freevideo_engine.desktop_runtime import materialize_source; print(materialize_source(Path(sys.argv[1]), Path(sys.argv[2])))'
        source = self.run('its source', [sys.executable, '-B', '-c', put, sources[0], self.engine / 'launcher/source'], sources[0]).strip().splitlines()[-1]
        self.run('setup', [sys.executable, '-B', HERE / 'whole_install.py', '--child', source, self.engine], source)
        for newer in sources[1:]:
            self.count('before the update')
            print(indented(self.run('the update', [sys.executable, '-B', '-c', UPDATE, self.engine, newer], newer).strip()[-600:]), flush=True)
        self.count('ready')

    def run(self, what, command, source):
        began = time.monotonic()
        done = subprocess.run([str(item) for item in command], env=environment(self.engine, source), cwd=str(self.engine.parent), stdin=subprocess.DEVNULL, capture_output=True,
                              encoding='utf-8', errors='replace', timeout=max(1, min(900, self.until - began)))
        print('%s: %s, exit code %d after %d s' % (self.name, what, done.returncode, time.monotonic() - began), flush=True)
        if done.returncode:
            raise RuntimeError('%s: %s\n%s' % (self.name, what, indented((done.stdout + done.stderr)[-3000:])))
        return done.stdout

    def machine(self):
        return json.loads((self.engine / 'machine.json').read_text(encoding='utf-8'))

    def count(self, when):
        machine = self.machine()
        where = subprocess.run([machine['python'], '-I', '-X', 'utf8', '-c', 'import sysconfig; print(sysconfig.get_path("purelib"))'], capture_output=True,
                               encoding='utf-8', errors='replace', timeout=120)
        packages = Path(where.stdout.strip()) if not where.returncode and where.stdout.strip() else None
        one.said(packages, Path(machine['source']), '%s, %s' % (self.name, when))

    def load(self, cold):
        machine = self.machine()
        env = environment(self.engine, machine['source'])
        if machine.get('vdn_root'):
            env['FREEVIDEO_VDN_ROOT'] = machine['vdn_root']
        if cold and not one.forget():
            raise RuntimeError('the cache was not emptied')
        done = subprocess.run([machine['python'], '-B', '-c', one.CHILD, *one.MODULES], env=env, cwd=machine['source'], stdin=subprocess.DEVNULL, capture_output=True,
                              encoding='utf-8', errors='replace', timeout=max(1, min(300, self.until - time.monotonic())))
        found = [line for line in done.stdout.splitlines() if line.startswith('LOADED ')]
        if not found:
            raise RuntimeError('exit code %d\n%s' % (done.returncode, indented(done.stderr[-1500:])))
        self.rows.append(dict(cold=cold, **json.loads(found[-1][7:])))
        print('ROW', json.dumps(dict(name=self.name, **self.rows[-1])), flush=True)


def ended():
    print('NOT MEASURED: the rest, %s minutes are over' % END, flush=True)
    os._exit(0)


def main():
    watch = threading.Timer(END * 60, ended)
    watch.daemon = True
    watch.start()
    base, until, there = Path(sys.argv[1]).resolve(), time.monotonic() + MINUTES * 60, []
    base.mkdir(parents=True)
    one.scanner()
    for number, text in enumerate(sys.argv[2:], 1):
        name, sources = text.split('=', 1)
        try:
            there.append(Installation(name, base / str(number), [Path(source).resolve() for source in sources.split(',')], until))
        except Exception as error:      # noqa: BLE001 - the others are still measured
            print('NOT MEASURED %s: %s: %s' % (name, type(error).__name__, error), flush=True)
    for turn in range(ROUNDS):
        for item in there[turn:] + there[:turn]:       # another one begins each time
            for cold in True, False:
                try:
                    item.load(cold)
                except Exception as error:      # noqa: BLE001
                    print('NOT MEASURED %s, %s: %s: %s' % (item.name, 'cold' if cold else 'warm', type(error).__name__, error), flush=True)
    for item in there:
        try:
            item.count('after these processes')
        except Exception as error:      # noqa: BLE001
            print('NOT MEASURED %s: %s: %s' % (item.name, type(error).__name__, error), flush=True)
    for cold in True, False:
        for item in there:
            these = [row for row in item.rows if row['cold'] == cold]
            if these:
                print('RESULT %s, %s: %.1f s (%s), of the processor %.1f s; %d of %d files compiled' % (
                    'cold' if cold else 'warm', item.name, statistics.median(row['seconds'] for row in these), ', '.join(str(row['seconds']) for row in these),
                    statistics.median(row['cpu'] for row in these), these[-1]['compiled'], these[-1]['files']), flush=True)
    print('MEASURED: %d of %d rows' % (sum(len(item.rows) for item in there), 2 * ROUNDS * len(sys.argv[2:])))
    sys.stdout.flush()
    os._exit(0)         # nothing is waited for; the computer is thrown away with what was installed


if __name__ == '__main__':
    sys.exit(main())
