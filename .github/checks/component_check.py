"""What changing a set of runtime packages costs on this computer, and whether it comes back whole. Measures; changes nothing
outside its own new folder.

    python component_check.py links --work W --uv UV --python PY [--packages small]   two sets that differ in one package
    python component_check.py load  --work W                                    the package kept outside its base
    python component_check.py busy  --work W                                    a second set beside one that is in use
    python component_check.py swap  --work W [--gpu GB]                         how long until the other set works
    python component_check.py kill  --work W                                    the switch stopped after every write
    python component_check.py power-write --work W    then cut the power by hand; after the start: power-check --work W

links comes first and makes the folder; load, busy and swap use what it made. The lines to keep start with FACT or VERDICT.
Standard library only.
"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

WINDOWS = os.name == 'nt'
SAGE = ('https://github.com/woct0rdho/SageAttention/releases/download/v2.2.0-windows.post6/'
        'sageattention-2.2.0%2Bcu130torch2.10.0andhigher.post6-cp310-abi3-win_amd64.whl'
        '#sha256=1635283f5c01ec3cda58a784d0d7eabbcaffaf9511d1b263db4750e1ed7958bb')
SETS = {   # what both sets hold, the one package that differs, the modules to load, the extra index; `twice`: in base and layer
    'full': dict(base=['torch==2.13.0', 'torchvision==0.28.0', 'packaging==25.0'], extra='sageattention @ ' + SAGE,
                 modules=['torch', 'sageattention._fused'], index='https://download.pytorch.org/whl/cu130'),
    'small': dict(base=['numpy==2.2.6', 'packaging==25.0'], extra='pyyaml==6.0.2', modules=['numpy', 'yaml._yaml'], index=None)}
TWICE = 'packaging==24.0'


def fact(name, value):
    print('FACT', name, value if isinstance(value, str) else json.dumps(value, ensure_ascii=False), flush=True)


def python_of(folder):
    return folder / ('Scripts/python.exe' if WINDOWS else 'bin/python')


def site_of(folder):
    return folder / 'Lib/site-packages' if WINDOWS else next((folder / 'lib').glob('python3*/site-packages'))


def files_of(folder):
    return [p for p in folder.rglob('*') if p.is_file() and not p.is_symlink()]


def run(command, **kwargs):
    began = time.monotonic()
    done = subprocess.run([str(c) for c in command], capture_output=True, text=True, encoding='utf-8', errors='replace', **kwargs)
    return done, round(time.monotonic() - began, 1)


def need(command, **kwargs):
    done, seconds = run(command, **kwargs)
    if done.returncode:
        raise SystemExit('FAILED %s\n%s' % (' '.join(map(str, command))[:300], (done.stdout + done.stderr)[-3000:]))
    return seconds


def settings(work):
    return json.loads((work / 'settings.json').read_text(encoding='utf-8'))


def free(work):
    return shutil.disk_usage(work).free


def clone(source, target):
    """The same set again as links; how many files had to be copied instead."""
    copied = 0
    for path in source.rglob('*'):
        to = target / path.relative_to(source)
        if path.is_dir() and not path.is_symlink():
            to.mkdir(parents=True, exist_ok=True)
            continue
        to.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(path, to, follow_symlinks=False)
        except OSError:
            shutil.copy2(path, to, follow_symlinks=False)
            copied += 1
    return copied


def links(work, uv, python, packages):
    if work.exists() and any(work.iterdir()):
        raise SystemExit('The folder must be new or empty: %s' % work)
    work.mkdir(parents=True, exist_ok=True)
    chosen = SETS[packages]
    env = dict(os.environ, UV_CACHE_DIR=str(work / 'cache'), UV_LINK_MODE='hardlink', UV_NO_CONFIG='1')
    index = ['--extra-index-url', chosen['index'], '--index-strategy', 'unsafe-best-match'] if chosen['index'] else []
    before = free(work)
    for name, wanted in (('A', chosen['base'] + [chosen['extra']]), ('B', chosen['base'])):
        need([uv, 'venv', '--python', python, work / name], env=env)
        seconds = need([uv, 'pip', 'install', '--python', python_of(work / name), *index, *wanted], env=env)
        now = free(work)
        rows = [p.stat() for p in files_of(site_of(work / name))]
        big = [r for r in rows if r.st_size >= 1 << 20]
        fact('install.%s' % name, dict(seconds=seconds, disk_used_mb=round((before - now) / 1e6), files=len(rows), size_mb=round(sum(r.st_size for r in rows) / 1e6),
                                       big_files=len(big), big_files_linked=sum(r.st_nlink > 1 for r in big), links_of_the_largest=max(rows, key=lambda r: r.st_size).st_nlink))
        before = now
    began = time.monotonic()
    copied = clone(work / 'A', work / 'C')
    fact('clone.C', dict(seconds=round(time.monotonic() - began, 1), files_copied=copied, disk_used_mb=round((before - free(work)) / 1e6)))
    longest = max((str(p.relative_to(site_of(work / 'A'))) for p in files_of(site_of(work / 'A'))), key=len)
    fact('longest_path', dict(characters=len(longest), path=longest))
    need([uv, 'pip', 'install', '--python', python_of(work / 'B'), '--target', work / 'layer', '--no-deps', *index, chosen['extra'], TWICE], env=env)
    (work / 'settings.json').write_text(json.dumps(dict(packages=packages)), encoding='utf-8')


LOAD = '''import importlib, importlib.metadata, json, sys, time
began, seen = time.monotonic(), {}
for name in %r:
    try: seen[name] = getattr(importlib.import_module(name), '__file__', None) or 'built in'
    except BaseException as error: seen[name] = 'FAILED %%s: %%s' %% (type(error).__name__, error)
print(json.dumps(dict(seconds=round(time.monotonic() - began, 2), modules=seen, packaging=importlib.metadata.version('packaging'))), flush=True)
'''


def loaded(python, modules, extra=None):
    env = dict(os.environ, PYTHONNOUSERSITE='1')
    env.pop('PYTHONPATH', None)
    if extra:
        env['PYTHONPATH'] = str(extra)
    done, seconds = run([python, '-c', LOAD % (modules,)], env=env)
    try:
        return dict(json.loads(done.stdout.strip().splitlines()[-1]), process_seconds=seconds)
    except (IndexError, ValueError):
        return dict(failed=(done.stdout + done.stderr)[-600:], process_seconds=seconds)


def load(work):
    modules, base = SETS[settings(work)['packages']]['modules'], python_of(work / 'B')
    fact('load.whole_set', loaded(python_of(work / 'A'), modules))
    fact('load.base_alone', loaded(base, modules))
    # In front of the base (PYTHONPATH) and behind it (a .pth file): packaging tells which copy wins.
    fact('load.layer_in_front', loaded(base, modules, work / 'layer'))
    pth = site_of(work / 'B') / 'layer.pth'
    pth.write_text(str(work / 'layer') + '\n', encoding='utf-8')
    fact('load.layer_behind', loaded(base, modules))
    pth.unlink()


def user_of(work, modules, gigabytes=0):
    """A process that uses set A until its input is closed."""
    hold = 'import torch; kept = torch.empty(int(%r * 2**30), dtype=torch.uint8, device="cuda")\n' % gigabytes if gigabytes else ''
    process = subprocess.Popen([str(python_of(work / 'A')), '-c', LOAD % (modules,) + hold + 'print("in use", flush=True)\nsys.stdin.read()'],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    for line in process.stdout:
        if line.startswith('in use'):
            return process
    raise SystemExit('FAILED: set A did not start')


def busy(work):
    modules = SETS[settings(work)['packages']]['modules']
    process = user_of(work, modules)
    try:
        def tried(name, action):
            began = time.monotonic()
            try:
                value = action()
                fact(name, dict(ok=True, seconds=round(time.monotonic() - began, 1), **(value if isinstance(value, dict) else {})))
            except OSError as error:
                fact(name, dict(ok=False, error='%s %s' % (getattr(error, 'winerror', None) or error.errno, error.strerror), file=str(error.filename)[-120:]))
        tried('busy.make_another_from_links', lambda: dict(copied=clone(work / 'A', work / 'D.part')))
        tried('busy.name_it', lambda: (work / 'D.part').rename(work / 'D'))
        tried('busy.load_the_other', lambda: dict(result=loaded(python_of(work / 'D'), modules)))
        # Names of files that set A has open: Windows may refuse to remove any name of a library that is loaded.
        tried('busy.remove_the_other', lambda: shutil.rmtree(work / 'D'))
        tried('busy.rename_the_one_in_use', lambda: (work / 'A').rename(work / 'A.moved'))
        if (work / 'A.moved').exists():
            (work / 'A.moved').rename(work / 'A')
    finally:
        process.stdin.close()
        process.wait(30)
    if (work / 'D').exists():
        shutil.rmtree(work / 'D')
        fact('busy.removed_after_it_ended', True)


def write(path, value, durable):
    temporary = path.with_name(path.name + '.tmp')
    with open(temporary, 'w', encoding='utf-8') as stream:
        stream.write(json.dumps(value))
        if durable:
            stream.flush()
            os.fsync(stream.fileno())
    os.replace(temporary, path)


def swap(work, gigabytes):
    modules = SETS[settings(work)['packages']]['modules']
    for name in ('first', 'second'):
        fact('swap.load_%s' % name, loaded(python_of(work / 'C'), modules))
    for durable in (False, True):
        times = []
        for n in range(20):
            began = time.monotonic()
            write(work / 'pointer.json', dict(n=n), durable)
            times.append((time.monotonic() - began) * 1000)
        fact('swap.write_ms_%s' % ('durable' if durable else 'plain'), dict(median=round(sorted(times)[10], 2), worst=round(max(times), 2)))
    if not gigabytes:
        return
    process = user_of(work, modules, gigabytes)
    code = '''import torch, time, json, sys
before = torch.cuda.mem_get_info()[0]; print('ready', flush=True); sys.stdin.readline(); began = time.monotonic()
while torch.cuda.mem_get_info()[0] < before + int(%r * .95 * 2**30) and time.monotonic() - began < 60: time.sleep(.02)
back = time.monotonic() - began; kept = torch.empty(int(%r * 2**30), dtype=torch.uint8, device='cuda'); kept.fill_(1); torch.cuda.synchronize()
print(json.dumps(dict(card_free_after=round(back, 2), new_one_has_it_after=round(time.monotonic() - began, 2))), flush=True)''' % (gigabytes, gigabytes)
    other = subprocess.Popen([str(python_of(work / 'C')), '-c', code], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    if other.stdout.readline().strip() != 'ready':
        raise SystemExit('FAILED: the new process did not reach the card')
    process.stdin.close()
    other.stdin.write('go\n'); other.stdin.flush()
    fact('swap.card', json.loads(other.stdout.readline()))
    process.wait(60); other.wait(60)


# A note of the switch first, and what opens next last.
ORDER = ('journal', 'source', 'machine', 'versions', 'opens')


def switch(folder, value, durable=True, stop=None):
    for n, name in enumerate(ORDER):
        write(folder / (name + '.json'), dict(value=value), durable)
        if n == stop:
            os._exit(9)
    (folder / 'journal.json').unlink()


def recovered(folder):
    """What the next start does: with a journal and the old launcher opening, everything goes back; else it is done."""
    read = lambda name: json.loads((folder / (name + '.json')).read_text(encoding='utf-8'))['value']
    if (folder / 'journal.json').exists():
        kept = read('opens')
        for name in ORDER[1:-1]:
            write(folder / (name + '.json'), dict(value=kept), True)
        (folder / 'journal.json').unlink()
    return {name: read(name) for name in ORDER[1:]}


def kill(work):
    """The order of the writes alone, on stand-in files."""
    bad = []
    for stop in range(len(ORDER)):
        folder = work / ('kill-%d-%d' % (os.getpid(), stop))
        folder.mkdir(parents=True)
        for name in ORDER[1:]:
            write(folder / (name + '.json'), dict(value='old'), True)
        done = subprocess.run([sys.executable, __file__, 'kill-child', '--work', str(folder), '--stop', str(stop)])
        after = recovered(folder)
        fact('kill.after_%s' % ORDER[stop], after)
        if done.returncode != 9 or len(set(after.values())) != 1:
            bad.append(ORDER[stop])
    print('VERDICT', 'FAIL ' + ', '.join(bad) if bad else 'PASS')


def power_write(work):
    for kind in ('plain', 'durable'):
        (work / 'power' / kind).mkdir(parents=True, exist_ok=True)
    print('Writing. Cut the power at the wall or hold the power key: not Restart, not Shut down.', flush=True)
    n = 0
    while True:
        n += 1
        for kind in ('plain', 'durable'):
            for name in ORDER:
                write(work / 'power' / kind / (name + '.json'), dict(n=n, fill='x' * 3000), kind == 'durable')
        with open(work / 'power/done.txt', 'a') as stream:
            stream.write('%d\n' % n); stream.flush(); os.fsync(stream.fileno())


def power_check(work):
    done = [int(x) for x in (work / 'power/done.txt').read_text(errors='replace').replace('\0', '').split() if x.isdigit()]
    last, bad = done[-1] if done else 0, []
    for kind in ('plain', 'durable'):
        seen = []
        for name in ORDER:
            raw = (work / 'power' / kind / (name + '.json')).read_bytes()
            try:
                seen.append(json.loads(raw)['n'])
            except ValueError:
                seen.append('zeros' if raw and not raw.strip(b'\0') else 'empty' if not raw else 'broken')
        fact('power.%s' % kind, dict(last_finished=last, files=dict(zip(ORDER, seen))))
        if kind == 'durable':
            whole = all(isinstance(n, int) for n in seen)
            # A later file may never be ahead of an earlier one, and a finished round is never lost.
            if not whole or seen != sorted(seen, reverse=True) or seen[0] - seen[-1] > 1 or seen[-1] < last:
                bad.append(str(seen))
    print('VERDICT', 'FAIL ' + '; '.join(bad) if bad else 'PASS', '(durable writes)')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('case', choices=['links', 'load', 'busy', 'swap', 'kill', 'kill-child', 'power-write', 'power-check'])
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--uv'); parser.add_argument('--python', default=sys.executable)
    parser.add_argument('--packages', choices=SETS, default='full')
    parser.add_argument('--gpu', type=float, default=0, help='gigabytes the old process holds on the card')
    parser.add_argument('--stop', type=int)
    args = parser.parse_args()
    work = args.work.absolute()
    if args.case == 'links':
        links(work, args.uv, args.python, args.packages)
    elif args.case == 'swap':
        swap(work, args.gpu)
    elif args.case == 'kill-child':
        switch(work, 'new', stop=args.stop)
    else:
        dict(load=load, busy=busy, kill=kill, **{'power-write': power_write, 'power-check': power_check})[args.case](work)
