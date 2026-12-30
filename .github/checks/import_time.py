"""How long a new process of the engine takes to load its program, with the compiled files of Python and without them.

    python import_time.py <folder with one installation in it>

After a whole installation (whole_install.py). It only measures and always ends with 0; the last line says how many of the rows are there.
The engine starts its processes with -B, so what is not compiled is compiled again by each of them. Here the same modules are loaded in new processes
    as it is      the installation as setup left it
    none          no compiled file is found: Python is told to look for them in an empty folder
    all           they are all found: in a folder that one process before filled
in turns, first with the files in the system's cache and then, on Windows, after that cache was emptied, which is about what a restart of the
computer does. Nothing in the installation is written. No graphics card is needed: the modules are loaded, nothing is made with them."""
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time

WINDOWS = os.name == 'nt'
MINUTES = 14                # no new row after this
MODULES = 'torch', 'freevideo_engine.resident_worker', 'freevideo_engine.worker', 'src.inference.render', 'freevideo_engine.encode_worker', 'transformers', 'diffusers'

CHILD = '''
import importlib, json, os, sys, time
started, steps, missing = time.perf_counter(), {}, {}
from freevideo_engine.paths import vdn_root
try:
    sys.path.insert(0, str(vdn_root()))
except Exception as error:
    missing['the video code'] = repr(error)[:200]
for name in sys.argv[1:]:
    began = time.perf_counter()
    try:
        importlib.import_module(name)
    except BaseException as error:
        missing[name] = repr(error)[:200]
    steps[name] = round(time.perf_counter() - began, 2)
seconds, cpu, files, compiled = time.perf_counter() - started, time.process_time(), 0, 0
for module in list(sys.modules.values()):
    spec = getattr(module, '__spec__', None)
    if spec is not None and str(getattr(spec, 'origin', None)).endswith('.py'):
        files += 1
        compiled += bool(spec.cached and os.path.isfile(spec.cached))
print('LOADED ' + json.dumps(dict(seconds=round(seconds, 2), cpu=round(cpu, 2), files=files, compiled=compiled, steps=steps, missing=missing)))
'''


def forget():
    """The system's cache of files is emptied, on a Windows machine of GitHub that is thrown away afterwards; False where that did not happen.
    It is the cache of the whole computer, so it is never done on one that somebody uses."""
    if not WINDOWS or os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        return False
    import ctypes
    from ctypes import wintypes
    kernel, advapi, ntdll = ctypes.WinDLL('kernel32', use_last_error=True), ctypes.WinDLL('advapi32', use_last_error=True), ctypes.WinDLL('ntdll')

    class Privilege(ctypes.Structure):
        _pack_ = 4
        _fields_ = [('count', wintypes.DWORD), ('luid', ctypes.c_int64), ('attributes', wintypes.DWORD)]
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    advapi.OpenProcessToken.argtypes = wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)
    advapi.LookupPrivilegeValueW.argtypes = wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int64)
    advapi.AdjustTokenPrivileges.argtypes = wintypes.HANDLE, wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p
    kernel.CloseHandle.argtypes = wintypes.HANDLE,
    token, luid = wintypes.HANDLE(), ctypes.c_int64()
    if not advapi.OpenProcessToken(kernel.GetCurrentProcess(), 0x28, ctypes.byref(token)):
        return False
    try:
        if not advapi.LookupPrivilegeValueW(None, 'SeProfileSingleProcessPrivilege', ctypes.byref(luid)):
            return False
        wanted = Privilege(1, luid.value, 2)
        ctypes.set_last_error(0)
        if not advapi.AdjustTokenPrivileges(token, False, ctypes.byref(wanted), 0, None, None) or ctypes.get_last_error():
            return False
    finally:
        kernel.CloseHandle(token)
    for command in 3, 4:        # what waits to be written is written; then the pages that no process uses are given up
        value = ctypes.c_int(command)
        if ntdll.NtSetSystemInformation(80, ctypes.byref(value), ctypes.sizeof(value)):
            return False
    return True


def counted(folder):
    """(.py files, .pyc files) under a folder."""
    names = [name for _, _, files in os.walk(folder) for name in files]
    return sum(name.endswith('.py') for name in names), sum(name.endswith('.pyc') for name in names)


def said(packages, source, when):
    if packages is None or not packages.is_dir():
        return print('NOT MEASURED, the folder of the packages is not known: %s' % packages, flush=True)
    places = [('all packages', packages), ('FreeVideo', source / 'freevideo_engine')] + [(name, packages / name) for name in ('torch', 'transformers', 'diffusers', 'scipy', 'sympy', 'peft')]
    print('COMPILED %s: ' % when + ', '.join('%s %d of %d' % (name, *reversed(counted(place))) for name, place in places if place.is_dir()), flush=True)


def scanner():
    if WINDOWS:
        ask = 'Get-MpComputerStatus | Select-Object RealTimeProtectionEnabled, AMServiceEnabled | ConvertTo-Json -Compress'
        try:
            answer = subprocess.run(['powershell', '-NoProfile', '-Command', ask], capture_output=True, text=True, errors='replace', timeout=60)
            print('SCANNER', (answer.stdout.strip() or answer.stderr.strip())[:300], flush=True)
        except (OSError, subprocess.TimeoutExpired) as error:
            print('SCANNER not known:', error, flush=True)


def measure(base):
    until = time.monotonic() + MINUTES * 60
    records = sorted(path for path in base.rglob('machine.json') if (path.parent / 'envs').is_dir())
    if not records:
        print('no installation here')
        return 0, 0
    engine, machine = records[0].parent, json.loads(records[0].read_text(encoding='utf-8'))
    python, source = Path(machine['python']), Path(machine.get('source') or max((engine / 'launcher/source').glob('*/freevideo_engine')).parent)
    env = dict(os.environ, FREEVIDEO_HOME=str(engine), PYTHONPATH=str(source), PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1')
    env.pop('PYTHONDONTWRITEBYTECODE', None)
    if machine.get('vdn_root'):
        env['FREEVIDEO_VDN_ROOT'] = machine['vdn_root']
    where = subprocess.run([str(python), '-I', '-X', 'utf8', '-c', 'import sysconfig; print(sysconfig.get_path("purelib"))'], capture_output=True, encoding='utf-8', errors='replace', timeout=120)
    packages = Path(where.stdout.strip()) if not where.returncode and where.stdout.strip() else None
    scanner()
    said(packages, source, 'after setup')
    work = base / 'pc'
    nothing, full = work / 'n', work / 'f'
    nothing.mkdir(parents=True), full.mkdir()
    rows = []

    def load(kind, cold=False, keep=True):
        if time.monotonic() > until:
            return print('NOT MEASURED, no time left: %s%s' % (kind, ', cold' if cold else ''), flush=True)
        if cold:
            try:
                emptied = forget()
            except Exception as error:      # noqa: BLE001 - the rows before it stay
                emptied = print('the cache:', repr(error), flush=True)
            if not emptied:
                return print('NOT MEASURED, the cache was not emptied: %s' % kind, flush=True)
        folder = dict(none=nothing, all=full, fill=full).get(kind)
        command = [str(python), *([] if kind == 'fill' else ['-B']), *(['-X', 'pycache_prefix=%s' % folder] if folder else []), '-c', CHILD, *MODULES]
        began = time.perf_counter()
        try:
            ended = subprocess.run(command, env=env, cwd=str(source), capture_output=True, encoding='utf-8', errors='replace', timeout=300)
        except subprocess.TimeoutExpired:
            return print('NOT MEASURED, over 300 s: %s' % kind, flush=True)
        whole, found = time.perf_counter() - began, [line for line in ended.stdout.splitlines() if line.startswith('LOADED ')]
        if not found:
            return print('NOT MEASURED %s: exit code %s\n%s' % (kind, ended.returncode, '\n'.join('  ' + line for line in ended.stderr[-1500:].splitlines())), flush=True)
        row = dict(kind=kind, cold=cold, whole=round(whole, 2), **json.loads(found[-1][7:]))
        print('ROW', json.dumps(row), flush=True)
        if keep:
            rows.append(row)
    load('as it is')
    load('as it is')
    load('fill', keep=False)
    print('COMPILED by one process: %d files' % counted(full)[1], flush=True)
    for kind in ('none', 'all', 'all', 'none', 'none', 'all'):
        load(kind)
    for kind in ('none', 'all', 'as it is', 'all', 'none'):
        load(kind, cold=True)
    said(packages, source, 'after these processes')
    if counted(nothing)[1]:
        print('NOTE the empty folder did not stay empty')
    for cold in False, True:
        for kind in 'as it is', 'none', 'all':
            these = [row for row in rows if row['kind'] == kind and row['cold'] == cold]
            if these:
                print('RESULT %s, %s: %.1f s (%s), of the processor %.1f s; %d of %d files compiled' % ('cold' if cold else 'warm', kind, statistics.median(row['seconds'] for row in these),
                      ', '.join(str(row['seconds']) for row in these), statistics.median(row['cpu'] for row in these), these[-1]['compiled'], these[-1]['files']), flush=True)
    shutil.rmtree(work, ignore_errors=True)
    return len(rows), 13


def main():
    try:
        print('MEASURED: %d of %d rows' % measure(Path(sys.argv[1]).resolve()))
    except Exception as error:      # noqa: BLE001 - a measurement; what is tried here is judged before it
        import traceback
        print('\n'.join('  ' + line for line in traceback.format_exc().splitlines()))
        print('MEASURED: not whole, %r' % error)
    return 0


if __name__ == '__main__':
    sys.exit(main())
