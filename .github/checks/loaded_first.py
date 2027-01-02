"""The first load of a big process after an installation: with its libraries compiled ahead, and as it was. Old and new side by side on one computer.

    python loaded_first.py <new work folder> <uv>

One environment is installed and copied six times, so that every copy has its own files which nothing has read yet: two stay as they are (old), of
two the libraries are compiled (compiled), of two also the list of transformers' models is written (listed). They are measured in this order and then
in the opposite one. Each copy is loaded four times: first, with nothing of any file in memory; again; after Windows let go of all files once more; and again.
On Windows its protection is on with nothing left out. Beside each load stand what the process itself calculated and read, what the protection calculated
meanwhile and what the drive gave. The last line is VERDICT: PASS, or FAIL where a first load was slower than the old one in both orders."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(HERE), str(Path(__file__).parent)]
import compiled_once
KINDS = 'old', 'compiled', 'listed'
TURNS = 'first', 'again', 'forgotten', 'again after it'
PROCESSES = {name: compiled_once.OTHERS[name] for name in ('text', 'pictures')}
LOAD = '''import sys,time,json;began=time.perf_counter();sys.path.insert(0,sys.argv[1]);opened=[]
sys.addaudithook(lambda what, about: opened.append(1) if what == 'open' else None)
import importlib
missing = []
for name in sys.argv[2].split(','):
    try: importlib.import_module(name)
    except Exception as error: missing.append('%s: %r' % (name, error))
seconds = time.perf_counter() - began
import psutil
read = psutil.Process().io_counters()
print('LOADED', json.dumps(dict(seconds=round(seconds, 2), own_cpu=round(time.process_time(), 2), opened=len(opened), reads=read.read_count, read_mb=round(read.read_bytes / 2**20), missing=missing)))'''


def protection():
    """Processor seconds of Windows' protection so far."""
    import psutil
    found = 0.
    for process in psutil.process_iter(['name']):
        if process.info['name'] == 'MsMpEng.exe':
            try:
                found += sum(process.cpu_times()[:2])
            except psutil.Error:
                return None
    return found


def copied(source, target):
    target.parent.mkdir(parents=True)
    if os.name == 'nt':
        done = subprocess.run(['robocopy', str(source), str(target), '/E', '/MT:8', '/NFL', '/NDL', '/NJH', '/NJS', '/NP'], capture_output=True, text=True)
        if done.returncode >= 8:
            raise RuntimeError('not copied: ' + done.stdout[-500:])
    else:
        shutil.copytree(source, target, symlinks=True)


def loaded(python, source, modules):
    import psutil
    before, drive = protection(), psutil.disk_io_counters()
    began = time.monotonic()
    done = subprocess.run([str(python), '-B', '-c', LOAD, str(source), modules], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600)
    wall, after, given = time.monotonic() - began, protection(), psutil.disk_io_counters()
    line = next((line for line in done.stdout.splitlines() if line.startswith('LOADED ')), None)
    if line is None:
        raise RuntimeError('it did not load: ' + (done.stdout + done.stderr)[-1500:])
    return dict(json.loads(line[7:]), whole=round(wall, 2), protection_cpu=None if before is None or after is None else round(after - before, 2),
                drive_mb=round((given.read_bytes - drive.read_bytes) / 2**20), memory_free_gb=round(psutil.virtual_memory().available / 2**30, 1))


def main(forget, install=compiled_once.installed):
    from freevideo_engine import library_index, source_bytecode
    from freevideo_engine.desktop_runtime import materialize_source
    work = Path(sys.argv[1]).resolve()
    made = install(work, sys.argv[2])
    if made is None:
        return ['the packages were not installed']
    roots = [(kind, turn, work / ('%d %s' % (turn, kind)) / 'FreeVideo-engine') for turn, kinds in enumerate((KINDS, KINDS[::-1]), 1) for kind in kinds]
    for kind, turn, root in roots:
        began = time.monotonic()
        copied(made / 'envs/unified', root / 'envs/unified')
        source = Path(materialize_source(HERE, root / 'launcher' / 'source'))
        python = root / 'envs/unified' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        copy, note = round(time.monotonic() - began, 1), None
        if kind != 'old':
            began = time.monotonic()
            done, _ = compiled_once.run(python, '-B', '-m', 'freevideo_engine.engine_bytecode', root, '2', env=dict(os.environ, PYTHONPATH=str(source)))
            note = round(time.monotonic() - began, 1)
            models = next(root.glob('envs/unified/**/site-packages/transformers')) / 'models'
            listed = source_bytecode.compiled(library_index._place(models))
            if done.returncode or not listed.is_file():
                return ['%s: the libraries were not compiled, or the list was not written (%s)' % (kind, listed.is_file())]
            if kind == 'compiled':
                listed.unlink()
        print('NOTE', turn, kind, 'copied in', copy, 's, compiled in', note, 's', flush=True)
    rows, bad = {}, []
    for name, modules in PROCESSES.items():
        for kind, turn, root in roots:
            source = next((root / 'launcher/source').iterdir())
            python = root / 'envs/unified' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
            for how in TURNS:
                if 'again' not in how:
                    said = forget()
                    if said is not True:
                        print('NOTE Windows let go of its files:', said, flush=True)
                row = rows[name, kind, turn, how] = loaded(python, source, modules)
                print('LOAD', name, '|', turn, kind, '|', how, '|', json.dumps(row), flush=True)
    for name in PROCESSES:
        for how in TURNS:
            print('SECONDS %-8s %-14s' % (name, how), *('%s %s' % (kind, [rows[name, kind, turn, how]['seconds'] for turn in (1, 2)]) for kind in KINDS), flush=True)
        for kind in KINDS[1:]:
            if all(rows[name, kind, turn, 'first']['seconds'] > rows[name, 'old', turn, 'first']['seconds'] for turn in (1, 2)):
                (bad if kind == KINDS[-1] else []).append('%s: its first load is slower than it was, in both orders' % name)
    return bad


if __name__ == '__main__':
    from kept_files import forget_files
    found = main(forget_files)
    for row in found:
        print('BAD', row)
    print('VERDICT:', 'FAIL' if found else 'PASS')
    sys.exit(bool(found))
