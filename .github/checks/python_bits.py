"""The only Python of a computer is a 32-bit one: FreeVideo's setup must not use it. Real Windows, a real 32-bit Python.

    python python_bits.py new|old <engine source> <the 32-bit python.exe> <new empty folder>      (run by a 64-bit Python)

The setup script is started as the launcher starts it (desktop_runtime.Runner), and the programs it can find are Windows' own and the
32-bit Python. "new" is a source that refuses that Python: setup gets a Python of its own, 64-bit, and a 32-bit one named with
FREEVIDEO_PYTHON is refused with the reason; asked directly, that Python finds nvidia-smi. "old" is one from before: it takes the 32-bit Python, which is what was reported, and with
FREEVIDEO_FORCE_BOOTSTRAP=1 it gets its own too. With that own Python the whole installation is then made (whole_install.py; no
graphics card there, so what needs one is replaced). The last line is VERDICT: PASS, FAIL or CANNOT TELL."""
import os
from pathlib import Path
import queue
import subprocess
import sys

HERE, WHOLE = Path(__file__).resolve().parent, 3000
wrong = []


def check(text, good, said=''):
    print('OK ' if good else 'BAD', text, '' if good else '\n' + said[-2500:], flush=True)
    if not good:
        wrong.append(text)


def bits(python):
    done = subprocess.run([str(python), '-I', '-c', 'import struct, sys; print(8 * struct.calcsize("P"), sys.version.split()[0], sys.maxsize)'],
                          capture_output=True, text=True, timeout=60)
    return done.stdout.split() or ['did not start: ' + done.stderr[-300:]]


def own(root):
    """The Python setup installed for itself."""
    found = sorted((root / '.freevideo/bootstrap/python').glob('cpython-*/python.exe'))
    return found[0] if found else None


def begin(source, small, root, **more):
    """One harmless command through the setup script, as the launcher starts it."""
    from freevideo_engine.desktop_runtime import Runner
    root.mkdir(parents=True)
    windows = Path(os.environ['SystemRoot'])
    outside = {name: value for name, value in os.environ.items() if name.upper() not in ('PATH', 'FREEVIDEO_PYTHON', 'FREEVIDEO_FORCE_BOOTSTRAP', 'PSMODULEPATH')}
    before = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(outside, PATH=os.pathsep.join(map(str, (small.parent, windows / 'System32', windows / 'System32/WindowsPowerShell/v1.0'))), **more)
        runner = Runner(source, queue.Queue(), root.parent / (root.name + ' logs'))
        done = subprocess.run(runner.command(root, ['--help']), env=runner.environment(root), cwd=str(source), stdin=subprocess.DEVNULL,
                              capture_output=True, encoding='utf-8', errors='replace', timeout=900)
    finally:
        os.environ.clear()
        os.environ.update(before)
    said = (done.stdout + done.stderr).strip()
    print('-- %s: exit code %d, its own Python: %s\n   %s' % (root.name, done.returncode, own(root), '\n   '.join(said.splitlines()[:6])), flush=True)
    return done.returncode, said


def see(source, small):
    """nvidia-smi as a driver leaves it, in System32 (a stand-in: another program of Windows under that name): a 32-bit process is
    shown another folder under that name, and must find and start it all the same."""
    real = Path(os.environ['SystemRoot']) / 'System32/nvidia-smi.exe'
    own = real.exists()
    if own:
        print('-- this computer has nvidia-smi: its own is used', flush=True)
    else:
        real.write_bytes((real.parent / 'where.exe').read_bytes())
    ask = ("import os, subprocess, sys; sys.path.insert(0, sys.argv[1]); from freevideo_engine.system import nvidia_smi; found = nvidia_smi(); "
           "print(os.path.exists(sys.argv[2]), found, subprocess.run([found, '/?'], capture_output=True).returncode is not None)")
    env = dict(os.environ, PATH=str(small.parent))
    try:
        done = subprocess.run([str(small), '-B', '-c', ask, str(source), str(real)], env=env, capture_output=True, text=True, timeout=120)
    finally:
        if not own:
            real.unlink()       # the installation after this must not ask a stand-in
    said = done.stdout.strip() + done.stderr[-800:]
    check('a 32-bit process does not see it in System32, finds it and starts it',
          done.returncode == 0 and said.startswith('False ') and 'sysnative' in said.lower() and said.endswith('True'), said)


def main():
    case, source, small, work = sys.argv[1], *(Path(value).resolve() for value in sys.argv[2:5])
    sys.path.insert(0, str(source))
    print('the computer\'s Python:', *bits(small), '| the check\'s:', *bits(sys.executable), flush=True)
    if bits(small)[0] != '32' or bits(sys.executable)[0] != '64':
        print('VERDICT: CANNOT TELL, not a 32-bit Python there and a 64-bit one here', flush=True)
        return 2
    if case == 'old':
        code, said = begin(source, small, work / 'as reported')
        check('before: the 32-bit Python is taken, none of its own is installed', code == 0 and own(work / 'as reported') is None, said)
        chosen = work / 'with the switch'
        code, said = begin(source, small, chosen, FREEVIDEO_FORCE_BOOTSTRAP='1')
        check('with FREEVIDEO_FORCE_BOOTSTRAP=1 the command works', code == 0, said)
    else:
        code, said = begin(source, small, work / 'named', FREEVIDEO_PYTHON=str(small))
        check('a 32-bit Python that is named is refused, with the reason', code != 0 and '32-bit Python' in said and str(small) in said, said)
        check('and nothing is installed for it', own(work / 'named') is None)
        see(source, small)
        chosen = work / 'found'
        code, said = begin(source, small, chosen)
        check('with only a 32-bit Python there the command works', code == 0, said)
    python = own(chosen)
    check('setup has a Python of its own, and it is a 64-bit one', bool(python) and bits(python)[0] == '64', str(python))
    if python and not wrong:
        done = subprocess.run([str(python), '-B', str(HERE / 'whole_install.py'), str(source), str(work), 'space'], stdin=subprocess.DEVNULL, timeout=WHOLE,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding='utf-8', errors='replace')
        print(done.stdout[-6000:], flush=True)
        check('with that Python the whole installation is made', done.returncode == 0 and 'VERDICT: PASS' in done.stdout)
    print('VERDICT:', 'FAIL: ' + '; '.join(wrong) if wrong else 'PASS', flush=True)
    return 1 if wrong else 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, subprocess.SubprocessError, ImportError) as error:
        print('VERDICT: CANNOT TELL', type(error).__name__, error, flush=True)
        sys.exit(2)
