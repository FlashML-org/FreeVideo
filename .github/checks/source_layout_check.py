"""An installation made in a source folder (engine and source in one folder X), opened with the launcher and updated, with the packages
themselves (Windows and Linux).

    python source_layout_check.py <own|comfyui|inside> <work folder> <source folder of the earlier version> <earlier> <newer>

earlier, newer: folders as for back_check.py. The engine is a stand-in; the source, the launchers, the page service and the
update are real. X/freevideo's own code writes the first record, as `freevideo open` does.

  own      nothing else is in X: the works go to X/FreeVideo-files
  comfyui  X has a ComfyUI of the person's own: the works go to X/ComfyUI
  inside   the record names a works folder further down in X

It must open, take the update, and open again on the same works folder. When the update is refused, it is also said whether
"Launch current version" still opens the earlier one. The last line is VERDICT: PASS, FAIL or CANNOT TELL; with CHECK_FACTS=1
there is no verdict: red only when the check itself did not work."""
import json
import os
from pathlib import Path
import shutil
import sys

from back_check import FACTS, FROZEN, CannotTell, Computer, Version, free_port

RECORD = '''import sys; sys.path.insert(0, sys.argv[1])
from freevideo_engine import comfy_service, installed_files
from pathlib import Path
x, inside, port = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
root, source, record = comfy_service.ensure_installed(x, port, out=lambda *a, **k: None)
files = record['root']
if inside == 'yes':
    files = str(x / 'my works' / 'films'); installed_files.record(files, x, x)
print(files)'''
# What a launcher does with it: `first` chooses X as the engine folder, `update` installs this version's engine code, `open`
# opens what is installed. Prints where it stands.
STEP = FROZEN + '''
import time
manifest, step, x, port = sys.argv[4:8]
from freevideo_engine import comfy_launcher_runtime as runtime
from freevideo_engine.desktop_runtime import source_release
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
now, store = build(manifest), Store(home)
u.current_build = lambda: now
as_launcher()
if os.name != 'nt': sys.executable = str(Path(bundle).parent / 'FreeVideo')
def session(): return Session(runs, controller=runtime.Controller(runs), store=store, updater=u.UpdateClient(now, Path(home)), smoke=True)
def settled(s, seconds=280):
    end = time.monotonic() + seconds
    while s.controller.busy and time.monotonic() < end: time.sleep(.1)
    return dict(s.controller.state)
s = session()
if step == 'first':
    s.edit('url', 'http://127.0.0.1:' + port)
    s.edit('engine', x)
    s.edit('python', python)         # FREEVIDEO_PAGE_ENVIRONMENT=off: the page runs in the Python of this check
    s = session()                     # chosen, closed and opened again
opened = dict(page=s.page, status=s.controller.state.get('status'))
if step == 'update':
    s._queue_busy = lambda any_server=False: False
    offered = s.engine_update_pending()
    s._update_engine_when_idle()
    row = settled(s)
    if row.get('status') == 'review' and not row.get('errors'):
        s.controller.run('install', True); row = settled(s)
else:
    offered = None
    if s.page == 'launcher': s.action('primary')
    row = settled(s)
engine = json.loads((Path(x) / 'machine.json').read_text(encoding='utf-8'))
source = (s.controller.selection or {}).get('source')
print(json.dumps(dict(opened, offered=offered, then=row.get('status'), error=str(row.get('error') or s.error or '')[:900], works=(s.controller.selection or {}).get('root'),
                      engine='the source folder' if source and Path(source).resolve() == Path(x).resolve() else source_release(source).get('product_version') if source else None)))
s.controller.stop_owned_server(grace=5)
'''


def main():
    if not (os.environ.get('GITHUB_ACTIONS') or os.environ.get('CHECK_OWN_PYTHON') == '1'):
        raise SystemExit('An update installs FreeVideo into the Python that runs this check. Use an environment of your own and set CHECK_OWN_PYTHON=1.')
    case, work, source = sys.argv[1], Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    if case not in ('own', 'comfyui', 'inside') or work.exists() and any(work.iterdir()):
        raise SystemExit('own, comfyui or inside, and a new work folder')
    work.mkdir(parents=True, exist_ok=True)
    first, newest = (Version(Path(folder).resolve(), work) for folder in sys.argv[4:6])
    if os.environ.get('CHECK_OVER'):     # changes not packaged yet, tried in the newer version's own source
        shutil.copytree(os.environ['CHECK_OVER'], newest.bundle / 'engine-source', dirs_exist_ok=True)
        print('with changes that are not in this package', flush=True)
    computer, port, verdict = Computer(work), free_port(), 'CANNOT TELL'
    print('%s: %s in a source folder -> %s' % (case, first.name, newest.name), flush=True)
    try:
        x = work / 'disk' / 'FreeVideo'
        shutil.copytree(source, x)
        machine = dict.fromkeys(('cache', 'base', 'checkpoint', 'comfy_root', 'vdn_root', 'model_paths', 'model_root', 'encoder', 'gpu_uuid'), 'stand-in')
        machine.update(ready=True, root=str(x), source=str(x), python=sys.executable, comfy_python=sys.executable)
        (x / 'machine.json').write_text(json.dumps(machine), encoding='utf-8')
        if case == 'comfyui':
            (x / 'ComfyUI').mkdir()
            for name in ('main.py', 'folder_paths.py'):
                (x / 'ComfyUI' / name).write_text('')
        # Its own process and its own source: what the freevideo command in that folder runs.
        import subprocess
        made = subprocess.run([sys.executable, '-X', 'utf8', '-B', '-c', RECORD, str(x), 'yes' if case == 'inside' else 'no', str(port)],
                              env=dict(computer.env, PYTHONPATH=str(x)), cwd=str(work), capture_output=True, text=True, encoding='utf-8', timeout=300)
        if made.returncode:
            raise CannotTell('the command did not record the installation: ' + made.stderr[-1500:])
        works = made.stdout.splitlines()[-1]
        print('the works folder is', Path(works).relative_to(x).as_posix(), flush=True)

        def step(version, name):
            done = computer.code(version, STEP, version.update, name, x, port)
            if done.returncode or not done.stdout.strip():
                raise CannotTell('%s with %s: %s' % (name, version.name, done.stderr[-1800:]))
            row = json.loads(done.stdout.splitlines()[-1])
            row['same'] = bool(row.get('works')) and os.path.normcase(row['works']) == os.path.normcase(works)
            return row
        row = step(first, 'first')
        if not computer.check('the launcher of %s opens it' % first.name, row['then'] == 'open' and row['same'], row):
            raise CannotTell('it did not open before the update')
        row = step(newest, 'update')
        taken = computer.check('%s updates it and opens it, on the same works folder' % newest.name,
                               row['then'] == 'open' and row['same'] and row['engine'] == newest.name, row)
        print('   the update ended', row['then'], '|', row['error'].splitlines()[0] if row['error'] else 'no error', flush=True)
        row = step(newest, 'open')
        wanted = newest.name if taken else 'the source folder'
        computer.check('opened again, it runs %s' % wanted, row['then'] == 'open' and row['same'] and row['engine'] == wanted, row)
        verdict = 'FAIL' if computer.failed else 'PASS'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
    finally:
        try:
            computer.close()
        except CannotTell as error:
            print(error)
            verdict = 'CANNOT TELL'
    if FACTS and verdict != 'CANNOT TELL':
        verdict = 'none, a trial'
    print('VERDICT:', verdict, flush=True)
    raise SystemExit(verdict not in ('PASS', 'none, a trial'))


if __name__ == '__main__':
    main()
