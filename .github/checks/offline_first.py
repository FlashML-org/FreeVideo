"""Release check: a first offline installation from the environment package alone installs, starts without a video model, and
keeps a model added later over the next starts.

    python offline_first.py <work folder> <new FreeVideo.exe> <environment package .zip, or its address> [<bytes> <SHA-256>]

The launcher's own functions from the published FreeVideo.exe, with the published package and its own Python. No graphics card
here: the card and its kernel check are stand-ins, and the added model is a few bytes. Not checked: a real card, a real
model, a video, and the clicks in the launcher's window. Whether the page opens is told and only judged when it does.
"""
import hashlib, json, os, subprocess, sys, time, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

SOURCE = 'import json, sys; from pathlib import Path; sys.path.insert(0, sys.argv[1])\n'
IMPORT = SOURCE + '''
from freevideo_engine import offline_packages as packs
print('ANSWER', json.dumps([str(packs.import_archive(Path(path), Path(sys.argv[2]))['root']) for path in sys.argv[3:]]))
'''
PREPARE = SOURCE + '''
from freevideo_engine import offline_packages as packs
importer = packs.Importer()
importer.prepare(Path(sys.argv[2]), [Path(path) for path in sys.argv[3:]], Path(sys.argv[1]))
importer.thread.join()
print('ANSWER', json.dumps({key: str(value)[:3000] for key, value in importer.state.items()}))
'''
# The start's own check (portable.initialize), in the package's own Python, with the card and its kernels replaced.
START = SOURCE + '''
import os
from unittest.mock import patch
from freevideo_engine import portable
from freevideo_engine.hardware import Hardware
GiB, root = 2**30, Path(sys.argv[2])
card = Hardware('NVIDIA GeForce RTX 4070', (8, 9), 12 * GiB, 10 * GiB, 32 * GiB, 20 * GiB, system='Windows',
                gpu_uuid='GPU-00000000-0000-0000-0000-000000000000')
receipt = root / 'engine/check-receipt.json'
receipt.parent.mkdir(exist_ok=True)
receipt.write_text(json.dumps(dict(kernel_probes=[])), encoding='utf-8')
kernels = 'freevideo_engine.kernel_capabilities.'
with patch('freevideo_engine.hardware.driver_reading', return_value=None), patch('freevideo_engine.hardware.driver_too_old', return_value=None), \\
        patch('freevideo_engine.hardware.detect', return_value=card), patch(kernels + 'available_backends'), \\
        patch(kernels + 'receipt_path', return_value=receipt), patch(kernels + 'readiness', return_value=dict(int8_ready=False)), \\
        patch('freevideo_engine.long_paths.long_paths_unavailable', return_value=False), \\
        patch('freevideo_engine.prepared_model.preferred_format', return_value='fp8'):
    portable.initialize(root)
print('ANSWER', json.dumps(json.loads((root / 'engine/machine.json').read_text(encoding='utf-8'))))
'''
OPEN = SOURCE + '''
import urllib.request
from freevideo_engine import portable
root, kept = Path(sys.argv[2]), []
machine = json.loads((root / 'engine/machine.json').read_text(encoding='utf-8'))
try:
    url = portable.connect(root, portable.manifest(root), machine, on_controller=kept.append)
    base = url.split('/app')[0].split('?')[0].rstrip('/')
    page = urllib.request.urlopen(url, timeout=60).status
    models = json.load(urllib.request.urlopen(base + '/freevideo/launcher/models', timeout=60))
    print('ANSWER', json.dumps(dict(page=page, video=models.get('video'))))
finally:
    for controller in kept:
        controller.close()
'''
failed = []


def check(name, good, *facts):
    print('PASS' if good else 'FAIL', name, *([] if good else [str(fact)[-3000:] for fact in facts]), flush=True)
    if not good:
        failed.append(name)
    return good


def unpack(launcher, folder):
    from PyInstaller.archive.readers import CArchiveReader
    archive = CArchiveReader(str(launcher))
    for name in archive.toc:
        plain = name.replace('\\', '/')
        if plain.startswith('engine-source/'):
            (folder / plain).parent.mkdir(parents=True, exist_ok=True)
            (folder / plain).write_bytes(archive.extract(name))
    return folder / 'engine-source'


def fetch(address, size, target):
    """The published package, in parts side by side; each part is asked for again where it stopped."""
    step = 32 * 2**20
    with target.open('wb') as file:
        file.truncate(size)

    def part(start):
        at, end = start, min(start + step, size)
        for attempt in range(8):
            try:
                request = urllib.request.Request(address, headers={'Range': 'bytes=%d-%d' % (at, end - 1), 'User-Agent': 'curl/8'})
                with urllib.request.urlopen(request, timeout=30) as answer, target.open('r+b') as file:
                    if answer.status != 206:
                        raise OSError('no part, but status %d' % answer.status)
                    file.seek(at)
                    while at < end and (body := answer.read(min(2**20, end - at))):
                        file.write(body)
                        at += len(body)
                if at >= end:
                    return
            except OSError as error:
                last = error
                time.sleep(2 * attempt)
        raise SystemExit('the package was not downloaded: part %d stopped at %d (%s)' % (start, at, locals().get('last')))
    began = time.monotonic()
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(part, range(0, size, step)))
    print('     %d MB in %.0f s' % (size // 10**6, time.monotonic() - began), flush=True)


def ask(python, code, *arguments, limit=600, isolated=True):
    """The answer of one step in a process of its own, and its text."""
    began = time.monotonic()
    try:
        done = subprocess.run([str(python), *(['-I'] if isolated else []), '-B', '-X', 'utf8', '-c', code, *map(str, arguments)], capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=limit)
        text, line = done.stdout[-2000:] + done.stderr[-4000:], next((l for l in reversed(done.stdout.splitlines()) if l.startswith('ANSWER ')), None)
    except subprocess.TimeoutExpired as error:
        text, line = 'timed out: ' + str(error), None
    print('     %.0f s' % (time.monotonic() - began), flush=True)
    return (json.loads(line[7:]) if line else None), text


def small_models(folder, config, prefix):
    """Two model packages of a few bytes, laid out as the real ones (tests/test_offline_packages.py, components)."""
    common = {config['model_root'] + '/config.json': b'{}', config['encoder_root'] + '/weights.bin': b'encoder'}
    model = {'models/edge/rowwise/cache/manifest.json': b'{}', 'models/edge/weights.bin': b'weights'}
    rows = lambda files: [dict(path=name, bytes=len(body), sha256=hashlib.sha256(body).hexdigest()) for name, body in files.items()]
    model['models/model-pack.json'] = json.dumps(dict(schema_version=1, variant='rowwise', files=rows(dict(common, **model)))).encode()
    made = []
    for name, variant, files in (('common', 'common', common), ('card', 'rowwise', model)):
        record = dict(schema_version=1, kind='models', variant=variant, files=rows(files))
        with zipfile.ZipFile(folder / (name + '.zip'), 'w') as archive:
            for path, body in dict(files, **{'offline-package.json': json.dumps(record).encode()}).items():
                archive.writestr(prefix + path, body)
        made.append(folder / (name + '.zip'))
    return made


def main():
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    package = Path(sys.argv[3])
    if len(sys.argv) > 4:
        package = work / 'environment.zip'
        fetch(sys.argv[3], int(sys.argv[4]), package)
        with package.open('rb') as file:
            if not check('the published package is the one of this check', hashlib.file_digest(file, 'sha256').hexdigest() == sys.argv[5]):
                return
    with zipfile.ZipFile(package) as archive:
        prefix = archive.namelist()[0].split('/')[0] + '/'
    source = unpack(sys.argv[2], work) if Path(sys.argv[2]).is_file() else Path(sys.argv[2]).resolve()
    os.environ.update(FREEVIDEO_LAUNCHER_HOME=str(work / 'launcher-home'))
    roots, text = ask(sys.executable, IMPORT, source, work / 'FreeVideo', package.resolve())
    if not check('the published environment package is imported by this launcher', roots, text):
        return
    runtime = Path(roots[0])
    state, text = ask(sys.executable, PREPARE, source, runtime)
    if not check('alone it is installed', state and state.get('status') == 'prepared', state, text):
        return
    record = lambda: json.loads((runtime / 'portable.json').read_text(encoding='utf-8'))
    check('its record says there is no video model yet', record().get('engine_only') is True and not [r for r in record()['files'] if r['path'].startswith('models/')])
    python = os.environ.get('OFFLINE_CHECK_PYTHON') or runtime / 'python/python.exe'

    def start(name):
        machine, text = ask(python, START, source, runtime)
        good = machine and (machine['ready'], machine.get('video_model'), machine.get('engine_only')) == (True, False, True) and 'cache' not in machine
        check(name + ': it starts without a video model, in the package\'s own Python', good, machine, text)
        page, text = ask(sys.executable, OPEN, source, runtime, limit=240)
        if page:
            check(name + ': the page opens and says that there is no video model', page == dict(page=200, video=False), page)
        else:
            print('NOTE', name + ': the page was not opened on this computer without a graphics card:', text[-1500:], flush=True)
    start('first start')
    start('next start')
    packages = small_models(work, json.loads((runtime / 'runtime.json').read_text(encoding='utf-8')).get('configuration') or record(), prefix)
    models, text = ask(sys.executable, IMPORT, source, work / 'FreeVideo', *packages)
    state, more = ask(sys.executable, PREPARE, source, runtime, *(models or ()))
    check('a model added later is installed', models and state and state.get('status') == 'prepared' and 'engine_only' not in record(), state, text, more)
    for name in ('the start after it', 'and the one after that'):
        machine, text = ask(python, START, source, runtime)
        check(name + ': the model is there', machine and machine['ready'] is True and not {'video_model', 'engine_only'} & set(machine) and machine.get('cache')
              and (runtime / 'models/edge/weights.bin').is_file(), machine, text)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:   # the log must say that the check did not finish
        check('the check runs to its end', False, repr(error))
        raise
    finally:
        print('%d failed' % len(failed), flush=True)
    sys.exit(1 if failed else 0)
