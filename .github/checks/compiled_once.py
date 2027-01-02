"""Everything an installation loads is compiled once: how long that takes, and that no process compiles anything itself afterwards.

    python compiled_once.py <new work folder> <uv>

An installation's folders are laid out as the installer does it: its own Python, the page's environment, the engine's environment (PyTorch for the
processor, as there is no card: the same Python files), the source. Then each process is started before and after, and Python itself says
which modules it had to compile. On Windows its protection is on with nothing left out, as people have it. The last line is VERDICT: PASS or FAIL."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(HERE), str(Path(__file__).parent)]
LOAD = '''import sys,time,importlib;began=time.perf_counter();sys.path.insert(0,sys.argv[1]);opened=[]
sys.addaudithook(lambda what, about: opened.append(1) if what == 'open' else None)
'''
PAGE = LOAD + '''
from freevideo_engine import page_service, route_groups, page_native, service_note, loopback
for name, _ in route_groups.GROUPS: importlib.import_module('freevideo_engine.' + name)
print('LOADED %.2f s, %d files opened' % (time.perf_counter() - began, len(opened)))'''
OTHER = LOAD + '''
missing = []
for name in sys.argv[2].split(','):
    try: importlib.import_module(name)
    except Exception as error: missing.append('%s: %s' % (name, type(error).__name__))
print('LOADED %.2f s, %d files opened' % (time.perf_counter() - began, len(opened)), missing or '')'''
OTHERS = dict(engine='freevideo_engine.worker', text='freevideo_engine.encode_worker,transformers.models.qwen3.modeling_qwen3', words='freevideo_engine.prompt_vlm.worker',
              pictures='freevideo_engine.image_gen.worker,diffusers.models.attention', decode='freevideo_engine.decode')


def run(*command, **options):
    began = time.monotonic()
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=1200, **options)
    if done.returncode:
        print('NOTE', done.returncode, (done.stdout + done.stderr)[-1500:], flush=True)
    return done, round(time.monotonic() - began, 1)


def started(python, code, *arguments):
    """(modules the process compiled itself by where they come from, seconds of two plain starts)"""
    told = run(python, '-B', '-v', '-c', code, *arguments)[0].stderr
    where = {}
    for name in re.findall(r"^# code object from '?(.+?\.py)'?\s*$", told, re.M):
        name = name.replace('\\\\', '/').replace('\\', '/')
        place = 'packages' if 'site-packages/' in name else 'freevideo' if '/source/' in name else 'python'
        where[place] = where.get(place, 0) + 1
    plain = [run(python, '-B', '-c', code, *arguments)[0].stdout for _ in range(2)]
    return where, [line for text in plain for line in text.splitlines() if line.startswith('LOADED')]


def installed(work, uv, environments=('pages', 'unified')):
    """The folder FreeVideo-engine with its own Python and these environments; None where that failed."""
    work.mkdir(parents=True)
    if os.name == 'nt':
        import first_click
        from scripts import scan_windows_release
        scan_windows_release.enable_realtime()
        print('NOTE', first_click.protection(), flush=True)
    from freevideo_engine import page_environment
    root = work / 'my FreeVideo' / 'FreeVideo-engine'
    env = dict(os.environ, UV_PYTHON_INSTALL_DIR=str(root / 'python'), UV_CACHE_DIR=str(work / 'cache'), UV_LINK_MODE='hardlink', UV_PYTHON_PREFERENCE='only-managed', PYTHONUTF8='1')
    env.pop('PYTHONPATH', None)
    run(uv, 'python', 'install', '--no-bin', '3.12', env=env)
    limits = HERE / 'constraints' / ('windows-unified.txt' if os.name == 'nt' else 'unified.txt')
    wanted = [line for line in limits.read_text(encoding='utf-8').splitlines() if re.match(r'(transformers|accelerate|peft|safetensors|huggingface-hub|omegaconf|pyyaml|einops|numpy|pillow|av|psutil|scipy|sentencepiece)==', line)]
    for name, rows in (('pages', page_environment.packages()), ('unified', ['torch==2.13.0', 'torchvision==0.28.0', 'diffusers', *wanted])):
        if name not in environments:
            continue
        folder = root / 'envs' / name
        run(uv, 'venv', '--seed', '--python', '3.12', folder, env=env)
        python = folder / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        more = [] if name == 'pages' else ['--extra-index-url', 'https://download.pytorch.org/whl/cpu', '--index-strategy', 'unsafe-best-match']
        done, seconds = run(uv, 'pip', 'install', '--python', python, *rows, *more, env=env)
        print('NOTE', name, 'installed in', seconds, 's', flush=True)
        if done.returncode:
            return None
    return root


def main():
    from freevideo_engine.desktop_runtime import materialize_source
    root = installed(Path(sys.argv[1]).resolve(), sys.argv[2])
    if root is None:
        return ['the packages were not installed']
    pythons = {name: root / 'envs' / name / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python') for name in ('pages', 'unified')}
    env = dict(os.environ, PYTHONUTF8='1')
    env.pop('PYTHONPATH', None)
    source = Path(materialize_source(HERE, root / 'launcher' / 'source'))
    count = lambda: sum(1 for folder in ('envs', 'python') for path in (root / folder).rglob('*.pyc'))
    print('NOTE compiled files an installation comes with:', count(), flush=True)

    def all_of_them(title):
        found = {'page service': started(pythons['pages'], PAGE, source)}
        found.update({name: started(pythons['unified'], OTHER, source, modules) for name, modules in OTHERS.items()})
        for name, (where, seconds) in found.items():
            print('PROCESS', title, '|', name, '| compiled itself', sum(where.values()), json.dumps(where), '|', *seconds, flush=True)
        return found
    before, bad = all_of_them('before'), []
    child = dict(env, PYTHONPATH=str(source))
    done, seconds = run(pythons['unified'], '-B', '-m', 'freevideo_engine.engine_bytecode', root, '2', env=child)
    print('NOTE libraries compiled in', seconds, 's:', (root / 'compiled-modules.json').read_text(encoding='utf-8').replace('\n', ' ') if (root / 'compiled-modules.json').is_file() else 'nothing written', flush=True)
    if done.returncode:
        bad.append('the libraries were not compiled')
    print('NOTE again, when nothing changed:', run(pythons['unified'], '-B', '-m', 'freevideo_engine.engine_bytecode', root, env=child)[1], 's', flush=True)
    code = 'import sys,time;from freevideo_engine import source_bytecode as s;t=time.time();print(s.compile_now(sys.argv[1],sys.executable),round(time.time()-t,1),"s",len(s.modules(sys.argv[1])),"modules")'
    said = run(pythons['pages'], '-B', '-c', code, source, env=child)[0].stdout.strip()
    print('NOTE its own source:', said, flush=True)
    if not said.startswith('True'):
        bad.append('the source was not compiled')
    after = all_of_them('after')
    bad += ['%s still compiled %d modules itself' % (name, sum(where.values())) for name, (where, _) in after.items() if where]
    bad += ['%s was not looked at' % name for name, (_, seconds) in after.items() if not seconds or not before[name][0]]
    return bad


if __name__ == '__main__':
    rows = main()
    for row in rows:
        print('BAD', row)
    print('VERDICT:', 'FAIL' if rows else 'PASS')
    sys.exit(bool(rows))
