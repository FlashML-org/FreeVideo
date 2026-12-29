"""uv installs the packages this source ships already built, from an installation folder of any name, and builds nothing.

    python shipped_packages.py <source of the release before> <this source> <new empty folder>

In each folder, with the lines setup itself gives uv: an environment is made; a package whose only wheel is the shipped one goes in with
omegaconf, which needs it; then the patched Diffusers, from its shipped wheel alone. Both are imported afterwards. uv may build nothing.

  control   the release before offers nothing in a folder with # or a comma in its name, and uv then stops where it may not build. Were
            that not so, this would show nothing: CANNOT TELL. The same without the wheel in a plain folder

No installation can be put into a folder with # in its name: uv does not find the program's own folder there. The launcher must say so, and
must take every other name here. The packages are tried there all the same.

Needs: a network (a few small packages), uv 0.9.0 as a package of this Python. The last line is VERDICT: PASS, FAIL or CANNOT TELL; 0 for PASS alone."""
import json
import os
from pathlib import Path
import subprocess
import sys

WINDOWS = os.name == 'nt'
NAMES = ('plain', 'Free Video 中文 (1)', "a%41 & b's;=@~x", 'a#b', 'a,b', '测试 a#b, c%23 (2)')
CUT = [name for name in NAMES if '#' in name or ',' in name]
LINES = '''import json, sys
sys.path.insert(0, sys.argv[1])
from freevideo_engine import installed_files, prebuilt_wheels as p
print(json.dumps([[p.arguments(root), p.diffusers(root) if hasattr(p, 'diffusers') else None, installed_files.location_problem(root)] for root in sys.argv[2:]]))'''
WORKS = '''import antlr4, importlib.metadata as m, json
from omegaconf import OmegaConf
from pathlib import Path
one = m.distribution('diffusers')
print(json.dumps([OmegaConf.create('a: 1\\nb: ${a}').b, one.version, Path(one.locate_file('diffusers/__init__.py')).is_file(), one.read_text('direct_url.json') or '']))'''
ONLY = ('--only-binary', ':all:')
bad = []


def say(good, text, *facts):
    print('PASS' if good else 'FAIL', text, *([] if good else [str(fact)[-2500:] for fact in facts]), flush=True)
    if not good:
        bad.append(text)
    return good


def lines(source, roots):
    done = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-c', LINES, str(source), *map(str, roots)], capture_output=True, encoding='utf-8', check=True, timeout=120)
    return json.loads(done.stdout)


def install(source, root, offered, diffusers=None):
    """(whether each step ended well, what uv said, what the environment answers)"""
    env = {k: v for k, v in os.environ.items() if not k.startswith('UV_') and k != 'VIRTUAL_ENV'}
    env.update(UV_CACHE_DIR=str(root / 'downloads/uv-cache'), PYTHONUTF8='1')
    python = root / 'envs/unified' / ('Scripts/python.exe' if WINDOWS else 'bin/python')
    uv = [sys.executable, '-m', 'uv', '--no-config']
    steps = [['venv', '--python', sys.executable, root / 'envs/unified'],
             ['pip', 'install', '--python', python, *ONLY, 'omegaconf==2.3.1', '-c', source / 'constraints/windows-unified.txt', *offered]]
    if diffusers is not None:
        steps.append(['pip', 'install', '--python', python, *diffusers])
    went, said = [], ''
    for step in steps:
        done = subprocess.run([*uv, *map(str, step)], env=env, capture_output=True, encoding='utf-8', errors='replace', timeout=300)
        went.append(done.returncode == 0)
        said += done.stderr + done.stdout
    done = subprocess.run([str(python), '-I', '-X', 'utf8', '-c', WORKS], capture_output=True, encoding='utf-8', errors='replace', timeout=120)
    return went, said, json.loads(done.stdout) if done.returncode == 0 else done.stderr[-600:]


def main():
    before, now, work = (Path(path).resolve() for path in sys.argv[1:4])
    work.mkdir(parents=True, exist_ok=True)
    # Control: as the release before does it.
    roots = [work / 'before' / name for name in CUT]
    for name, root, (offered, _, _) in zip(CUT, roots, lines(before, roots)):
        went, said, _ = install(before, root, offered)
        print('the release before, %s: offers %s; %s' % (name, offered, 'INSTALLED' if went[1] else 'uv stops: ' + ' '.join(said.split())[-200:]), flush=True)
        if went != [True, False] or 'antlr4' not in said:
            print('VERDICT: CANNOT TELL, the release before does not stop there')
            return 2
    went, said, _ = install(now, work / 'without', [])
    if went != [True, False] or 'antlr4' not in said:
        print(said[-800:])
        print('VERDICT: CANNOT TELL, without the shipped wheel uv does not stop')
        return 2
    roots = [work / name for name in NAMES]
    for name, root, (offered, diffusers, refused) in zip(NAMES, roots, lines(now, roots)):
        say(refused == ('number-sign' if '#' in name else ''), name + (': the launcher takes no such folder' if '#' in name else ': the launcher takes it'), refused)
        say(offered[:1] == ['--find-links'], name + ': the shipped wheels are offered', offered)
        went, said, works = install(now, root, offered, diffusers)
        say(went == [True] * 3 and 'antlr4-python3-runtime==4.9.3' in said and 'diffusers==' in said, name + ': both steps go in, and nothing is built', went, said)
        say(isinstance(works, list) and works[0] == 1 and works[2] is True and '"editable": true' not in works[3], name + ': both work', works)
        print('     %s %s' % (offered[-1:], works), flush=True)
    print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
