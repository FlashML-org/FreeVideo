"""An acceleration a person chose is the one their videos are made with, on a computer where FreeVideo was really installed.

    python chosen_accel.py <engine source> <folder of whole_install.py> <new work folder> [the version before the repair]

The installation is a real one, made by whole_install.py beside this file: its environment, its Python and its code. It is asked what
computer it is on as the launcher and the page service ask it; nothing takes the place of that question. Then its own page service is
started, and over its address, as the page does it:
 1. the levels are known: the answer holds no `unknown`;
 2. a level of one's own with another acceleration, and "Light" changed to another one, can be used;
 3. what they need and this computer does not have is listed, with its size;
 4. that is downloaded as the page downloads it (about 22 GB), and nothing is listed any more;
 5. a video is asked for with each of the two, and the command the engine was started with names the chosen acceleration, not another,
    and as many steps as that one was made for.
 6. two LoRA files a person has put into the folder of their own are listed, and looked into as Create does it: the one made for this model can
    be used, and of the one that is made for another size it is said which layer does not fit.
With the last argument it looks at a version that has the fault: Windows is given one of its options twice, so the question fails before
anything is started, and another acceleration cannot be chosen, or not be used. The check passes when it sees both.

What stands in: there is no graphics card, so the reading of the card (hardware.detect) in the installation's own Python answers with one
that is not there. The files every video needs beside its model are empty files of the right size: they are only looked at by their size
before the engine is started. The engine ends without a card: no video is made, and that is not judged.
Needs: PyInstaller's launcher packages, 50 GB of room. The last line is VERDICT: PASS or FAIL.
"""
import json
import os
import re
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import import_time          # beside this file

# It writes into the installation it is given, so that one must be of no use to anybody.
if os.name == 'nt' and (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
    raise SystemExit('only on a machine that is thrown away')

LISTED, FETCHED, STARTED = 120, 60 * int(os.environ.get('CHECK_FETCH_MINUTES') or 45), 240       # seconds
TOLD = 30                   # seconds between two lines of how far a download is
CUTS = [tuple(map(float, one.split(':'))) for one in (os.environ.get('CHECK_CUTS') or '').split()]      # "0.2:8 8:10": without a network for 8 seconds once 0.2 GB have come, ...
STILL = 64 * 10**6          # bytes: what is on its way when the line goes may still be written; a download that goes on brings many times as much
TOLD = 5 if CUTS else TOLD       # so that it is seen whether bytes still come while the line is gone
SOURCE = os.environ.get('CHECK_SOURCE') or ''        # the place a person chose for downloads, in the settings; '' for none chosen
OWN, LIGHT = ('sampler/h3-pika', 'pika-8step'), ('sampler/h3-fasth3', 'fasth3-8step')
CARD = '''"""A graphics card that is not there, for a check on a computer without one: only what hardware.detect answers is replaced."""
import importlib.util, sys

class Finder:
    busy = False
    def find_spec(self, name, path=None, target=None):
        if name != 'freevideo_engine.hardware' or self.busy:
            return None
        self.busy = True
        try:
            spec = importlib.util.find_spec(name)
        finally:
            self.busy = False
        load = spec.loader.exec_module
        def loaded(module):
            load(module)
            size = 2**30
            module.detect = lambda *rest, **more: module.Hardware('NVIDIA GeForce RTX 4080', (8, 9), 16 * size, 15 * size, 32 * size, 24 * size, system='Windows',
                                                                  gpu_uuid='GPU-00000000-0000-0000-0000-000000000000')
        spec.loader.exec_module = loaded
        return spec
sys.meta_path.insert(0, Finder())
'''
# In the installation's own Python: where its packages are, and the shared files of every video as empty ones of their size.
PLACE = 'import sysconfig; print("ANSWER", sysconfig.get_paths()["purelib"])'
TORCH = 'import time; began = time.monotonic(); import torch; print("ANSWER", round(time.monotonic() - began, 1))'
SHARED = '''
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from freevideo_engine import video_needs
root = Path(sys.argv[2])
def sized(file, size):
    """As long as it has to be, without writing it out: Python's own way fills it with zeros on Windows, 22 GB of them."""
    if sys.platform == 'win32':
        try:
            import ctypes, msvcrt
            from ctypes import wintypes
            kernel, given = ctypes.WinDLL('kernel32', use_last_error=True), wintypes.DWORD()
            handle = wintypes.HANDLE(msvcrt.get_osfhandle(file.fileno()))
            sparse = kernel.DeviceIoControl(handle, 0x900C4, None, 0, None, 0, ctypes.byref(given), None)       # FSCTL_SET_SPARSE
            if sparse and kernel.SetFilePointerEx(handle, ctypes.c_longlong(size), None, 0) and kernel.SetEndOfFile(handle):
                return
        except Exception as error:      # then the slow way
            print('NOTE', type(error).__name__, error)
    file.truncate(size)

rows = video_needs.shared_rows(root, json.loads((root / 'machine.json').read_text(encoding='utf-8')))
for row, path, there in rows:
    if not there:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('wb') as file:
            sized(file, row['bytes'])
        if path.stat().st_size != row['bytes']:
            raise SystemExit('not as long as it has to be: ' + path.name)
print('ANSWER', len(rows))
'''
wrong, failures, before = [], [], len(sys.argv) > 4


def check(name, good, *seen):
    good = bool(good)
    print(('PASS' if good else 'FAIL') if not before else ('AS IT SHOULD BE' if good else 'THE FAULT'), name, *([] if good else [str(one)[-1500:] for one in seen]), flush=True)
    if not good:
        wrong.append(name)
    return good


def inside(python, code, *arguments):
    done = subprocess.run([str(python), '-I', '-B', '-X', 'utf8', '-c', code, *map(str, arguments)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=600)
    line = next((line for line in done.stdout.splitlines() if line.startswith('ANSWER ')), None)
    if line is None:
        raise RuntimeError('the installation did not answer: ' + done.stderr[-2000:])
    return line[7:]


def asked(engine, name, frozen):
    """The question itself, by the function the launcher's page and the page service both have for it."""
    from freevideo_engine import launcher_accel
    said, stops, error = {}, [], None
    late = threading.Timer(120, lambda: [stop() for stop in stops])
    late.daemon = True
    late.start()
    began = time.monotonic()
    if frozen:
        sys.frozen = True           # FreeVideo.exe starts its programs another way than the page service does
    try:
        launcher_accel.facts(engine, said.update, stops, 'machine')
    except Exception as problem:    # noqa: BLE001 - this is what is looked for
        error = '%s: %s' % (type(problem).__name__, problem)
    finally:
        taken = time.monotonic() - began
        late.cancel()
        if frozen:
            del sys.frozen
    failures.append(error or '')
    print('SECONDS %.1f, %s (the reading of the card, which loads PyTorch the first time, is not in it)' % (taken, name), flush=True)
    check('the installation says what computer this is, asked by %s' % name, (said.get('machine') or {}).get('vendor') == 'nvidia', error, said)


class Service:
    def __init__(self, engine, machine, work):
        from freevideo_engine import comfy_launcher_runtime as runtime, page_environment, processes
        with socket.create_server(('127.0.0.1', 0)) as held:
            self.port = held.getsockname()[1]
        self.address, self.log, self.files = 'http://127.0.0.1:%d' % self.port, work / 'service.log', work / 'files'
        self.files.mkdir()
        self.engine, self.events = Path(engine), work / 'network.jsonl'
        python = page_environment.python(engine, current=True) or page_environment.ensure(engine)
        print('     the page runs in', Path(python).relative_to(engine) if Path(python).is_relative_to(engine) else python, flush=True)
        selected = dict(root=str(self.files), engine=str(engine), source=machine['source'], python=str(python))
        env = dict(runtime.isolated_environment(engine, machine['source']), PYTHONPATH=machine['source'], FREEVIDEO_HOME=str(engine), PYTHONUTF8='1', PYTHONIOENCODING='utf-8', PYTHONUNBUFFERED='1',
                   FREEVIDEO_NETWORK_EVENTS=str(self.events), FREEVIDEO_KEEP_MODELS='off', FREEVIDEO_ENCODER_PREWARM='off', FREEVIDEO_MULTI_GPU='off')
        env.update(runtime.page_service_install_environment(dict(selected, install_python=machine['python'])))
        with self.log.open('wb') as log:
            self.process = processes.popen(runtime.page_service_command(selected, '127.0.0.1', self.port), cwd=machine['source'], env=env,
                                           stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, supervise=True)

    def ask(self, method, path, body=None, token=None):
        headers = {'Content-Type': 'application/json', 'X-FreeVideo-Canvas': '1', **({'Authorization': 'Bearer ' + token, 'Idempotency-Key': secrets.token_hex(8)} if token else {})}
        request = urllib.request.Request(self.address + path, method=method, headers=headers, data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=180) as answer:
                return answer.status, json.loads(answer.read())
        except urllib.error.HTTPError as error:
            text = error.read().decode('utf-8', 'replace')
            return error.code, text[:1500]

    def text(self):
        return self.log.read_text(encoding='utf-8', errors='replace')

    def opened(self):
        until = time.monotonic() + 180
        while time.monotonic() < until:
            try:
                return self.ask('GET', '/freevideo/levels')[0] == 200
            except OSError:
                if self.process.poll() is not None:
                    break
                time.sleep(1)
        return False

    def end(self):
        from freevideo_engine import processes
        processes.stop(self.process)


def levels(service):
    """The levels once it is known what computer this is, or as they are when that takes too long."""
    until = time.monotonic() + LISTED
    while True:
        status, said = service.ask('GET', '/freevideo/levels')
        if status != 200 or not said.get('unknown') or time.monotonic() > until:
            return said if status == 200 else dict(levels=[], error=said)
        time.sleep(2)


def row_of(said, identity):
    return next((row for row in said.get('levels', []) if row['id'] == identity), {})


def short(row):
    return {name: row.get(name) for name in ('id', 'usable', 'why', 'missing', 'values')}


def told(text, lines=None):
    """A log as it may be shown: of an address only its host stays, for what follows may be signed."""
    rows = re.sub(r'(https?://[^/\s"\'?]+)[^\s"\'<>]*', r'\1/...', text).splitlines()
    return rows if lines is None else rows[-lines:]


def written(service):
    """What was written down while it was downloaded: the downloader's log, its queue, a line for each try of a source, and the service's log."""
    return [path for path in (*(service.engine / name for name in ('model-downloader.log', 'model-queue.json', 'downloads.jsonl')), service.events, service.log) if path.is_file()]


def stopped(service, said):
    """Why a download is not done: what its row says, the last lines of what was written down, the files as they are, and the room there is."""
    status, shelf = service.ask('GET', '/freevideo/models')
    rows = [one for one in (shelf.get('models') or [] if status == 200 else []) if one.get('state') not in ('ready', 'absent')]
    for one in rows or [shelf, said]:
        print('     THE PAGE IS TOLD', json.dumps(one, ensure_ascii=False, default=str)[:1500], flush=True)
    for path in written(service):
        if path.name == 'model-queue.json':
            for name, one in json.loads(path.read_text(encoding='utf-8')).get('rows', {}).items():
                if one.get('state') != 'ready':
                    print('     ROW', name, *told(json.dumps(one, ensure_ascii=False))[:1], flush=True)
            continue
        text = '\n'.join(line for line in path.read_text(encoding='utf-8', errors='replace').splitlines() if '"Python-urllib' not in line)
        for line in told(text, 200 if path.name == 'model-downloader.log' else 50):
            print('     %s: %s' % (path.name, line[:600]), flush=True)
    log = service.engine / 'model-downloader.log'
    ends = [line for line in told(log.read_text(encoding='utf-8', errors='replace')) if re.match(r'[\w.]*(Error|Exception|Stopped|Ended)\b', line)] if log.is_file() else []
    for line in ends[-5:]:
        print('     %s %s' % ('A FILE WAS HELD OR REFUSED:' if 'PermissionError' in line or 'WinError 5]' in line or 'WinError 32]' in line else 'ENDED WITH', line[:600]), flush=True)
    for path in sorted((service.engine / 'prepared').rglob('*')):
        try:
            about = path.stat()
        except OSError as error:
            print('     FILE %s: %r' % (path.relative_to(service.engine), error), flush=True)
            continue
        if path.is_file() and ('.partial' in path.name or about.st_size >= 2**26):
            print('     FILE %s, %d bytes, written %s' % (path.relative_to(service.engine), about.st_size, time.strftime('%H:%M:%S', time.gmtime(about.st_mtime))), flush=True)
    print('     ROOM %.1f GB' % (shutil.disk_usage(service.engine).free / 1e9), flush=True)
    return rows


def cut(service, begun):
    """Nothing of this computer reaches a web address for a while, as when its line is gone: a rule of its firewall more, which is taken out
    again. It counts only where the download really stood still meanwhile, by what is written on the disk."""
    name, held = 'the line is gone for a moment', service.cuts

    def shell(words):
        try:
            return subprocess.run(['powershell', '-NoProfile', '-Command', words], capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError) as error:          # the rule has to go whatever happens
            return subprocess.CompletedProcess(words, 1, '', repr(error))
    free = lambda: shutil.disk_usage(service.engine).free
    first = free()
    for come, seconds in CUTS:
        while first - free() < come * 1e9:
            if time.monotonic() > begun + FETCHED or service.process.poll() is not None:
                break
            time.sleep(.25)
        said = ''
        try:
            made = shell("New-NetFirewallRule -DisplayName '%s' -Direction Outbound -Protocol TCP -RemotePort 443 -Action Block -ErrorAction Stop | Out-Null" % name)
            gone = time.monotonic()
            if made.returncode:
                said = 'the rule was not made: ' + made.stderr.strip()[:300]
            try:
                socket.create_connection(('huggingface.co', 443), 2).close()
                said = said or 'an address could be reached'
            except OSError:
                pass
            time.sleep(max(0, gone + 3 - time.monotonic()))
            before = free()
            time.sleep(max(0, gone + seconds - time.monotonic()))
            wrote = before - free()
            said = said or ('%d bytes were written all the same' % wrote if wrote > STILL else '')
        finally:
            for turn in range(5):
                left = shell("Remove-NetFirewallRule -DisplayName '%s' -ErrorAction SilentlyContinue; @(Get-NetFirewallRule -DisplayName '%s' -ErrorAction SilentlyContinue).Count" % (name, name))
                if left.stdout.strip() == '0':
                    break
                print('     THE RULE IS STILL THERE, try %d: %s %s' % (turn + 1, left.stdout.strip()[:100], left.stderr.strip()[:300]), flush=True)
                time.sleep(1)
            else:
                said = (said + '; ' if said else '') + 'the rule could not be taken out: whatever follows is its doing'
        held.append(not said)
        print('     THE LINE WAS GONE from %.0f s to %.0f s, %.1f GB had come, %.1f MB were written after the third second%s' % (
            gone - begun, time.monotonic() - begun, (first - before) / 1e9, wrote / 1e6, '' if not said else '. NOT AS MEANT: ' + said), flush=True)


def waited(service, body, status, said, begun):
    """How it stands once all of it is here, one of them has failed (what waits behind that one would wait for ever), or the time is over."""
    from freevideo_engine.model_store import LIVE
    shown = None
    while status == 200 and said['missing'] and time.monotonic() < begun + FETCHED:
        states = [one['state'] for one in said['missing']]
        if 'failed' in states or not any(state in LIVE for state in states):
            break
        if shown is None or time.monotonic() - shown >= TOLD:
            shown = time.monotonic()
            print('     %5.0f s, %.1f GB of room: %s' % (shown - begun, shutil.disk_usage(service.engine).free / 1e9, ', '.join(
                '%s %s, %d bytes to come' % (one['id'], one['state'], one['bytes']) for one in said['missing'])), flush=True)
        time.sleep(5)
        status, said = service.ask('POST', '/freevideo/accel/v1/again', body)
    return status, said


def fetched(service, row):
    """What is missing of a level is downloaded as the page has it downloaded; how it stands is asked as the page asks. One that fails is
    told with its reason, and then asked for once more as the page's own key does."""
    body, begun = dict(values=row['request'], pieces=row['missing']), time.monotonic()
    asked = service.ask('POST', '/freevideo/accel/v1/again', dict(body, fetch=True))
    service.cuts, wrongs = [], []

    def gone(*words):
        try:
            cut(*words)
        except BaseException as error:      # noqa: BLE001 - in a thread of its own: said, and judged below
            wrongs.append(repr(error)[:600])
    line = threading.Thread(target=gone, args=(service, time.monotonic())) if CUTS and row['missing'][0]['id'].startswith('model/') else None
    if line:
        line.start()
    status, said = waited(service, body, *asked, begun)
    if line:
        line.join()
        check('the line was really gone on the way, %d times' % len(CUTS), len(service.cuts) == len(CUTS) and all(service.cuts) and not wrongs, service.cuts, wrongs)
    if status != 200 or said['missing']:
        print('     STOPPED after %.0f s, at %s' % (time.monotonic() - begun, time.strftime('%H:%M:%S', time.gmtime())), flush=True)
        failed = [one['id'] for one in stopped(service, said) if one['state'] == 'failed']
        check('it is downloaded without being asked for once more', False, failed)
        for identity in failed:
            print('     ONCE MORE', identity, *service.ask('POST', '/freevideo/models/%s/resume' % urllib.parse.quote(identity, safe='')), flush=True)
        if failed:
            status, said = waited(service, body, *service.ask('POST', '/freevideo/accel/v1/again', body), begun)
            done = status == 200 and not said['missing']
            print('     ONCE MORE: %s, %.0f s after the first asking' % ('it went on, and all of it is here' if done else 'it is not here', time.monotonic() - begun), flush=True)
            if not done:
                stopped(service, said)
    print('     %.0f s' % (time.monotonic() - begun), flush=True)
    return status == 200 and not said['missing'] and bool(said['request']), said


def command_of(service, token, body, known):
    """The command the engine was started with for this request: it is written beside the video before the engine is started."""
    status, said = service.ask('POST', '/freevideo/agent/v1/jobs', dict(kind='generate', prompt='A red kite rises over a quiet beach in the morning.', seconds=2, width=640, height=384, seed=7, **body), token)
    if status != 201:
        return None, said
    until = time.monotonic() + STARTED
    while time.monotonic() < until:
        for path in set(service.files.rglob('comfy-request.json')) - known:
            try:
                state = json.loads(path.read_text(encoding='utf-8'))
            except ValueError:
                continue            # being written
            if state.get('command'):
                known.add(path)
                return state, said
        time.sleep(1)
    return None, service.ask('GET', '/freevideo/agent/v1/jobs/' + said['job']['id'], token=token)[1]


def video(name, service, engine, token, body, package, other, known):
    state, said = command_of(service, token, body, known)
    machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
    model = (machine.get('models') or {}).get('h3') or {}
    same = lambda one, two: os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(two))
    command = [str(part) for part in (state or {}).get('command', [])]
    named = lambda path: bool(path) and any(os.path.isabs(part) and same(part, path) for part in command)
    changes = {key: (row or {}).get('change') for key, row in (model.get('loras') or {}).items()}
    good = named(model.get('cache')) and named(changes.get(package)) and not named(changes.get(other))
    check('%s: the engine is started with the chosen acceleration, and no other' % name, good, said, command, changes, service.text())
    # As many steps as its maker made it for: with another number the same files give no picture.
    rows = json.loads((Path(machine['source']) / 'freevideo_engine/schemes/loras.json').read_text(encoding='utf-8'))['rows']
    steps, own = command[command.index('--base-steps') + 1] if '--base-steps' in command[:-1] else None, next(row['steps'] for row in rows if row.get('package') == package)
    check('%s: it is started with the steps of that acceleration, %d' % (name, own), steps == str(own), steps, command)
    if good:
        print('     ' + ' '.join(Path(part).name if os.path.isabs(part) else part for part in command[command.index('generate'):])[:900], flush=True)


def lora(path, layer, rows, columns, rank=4):
    """A small LoRA file for one layer, of zeros."""
    sizes, tensors, at = {'A': (rank, columns), 'B': (rows, rank)}, {}, 0
    for half, shape in sizes.items():
        size = shape[0] * shape[1] * 4
        tensors['diffusion_model.%s.lora_%s.weight' % (layer, half)], at = dict(dtype='F32', shape=shape, data_offsets=[at, at + size]), at + size
    head = json.dumps(tensors).encode()
    path.write_bytes(struct.pack('<Q', len(head)) + head + bytes(at))


def own_loras(service):
    from freevideo_engine.lora_check import LAYOUT
    layer, (rows, columns) = 'transformer_blocks.0.attn.orig.to_k', LAYOUT['transformer_blocks.0.attn.orig.to_k']
    folder, fits, other = service.files / 'models/loras', '我的 LoRA 1.safetensors', 'made for another size.safetensors'
    folder.mkdir(parents=True, exist_ok=True)
    lora(folder / fits, layer, rows, columns)
    lora(folder / other, layer, rows + 8, columns)
    status, listed = service.ask('GET', '/freevideo/lora/files')
    check('two LoRA files put into the folder are listed', status == 200 and {fits, other} <= set(listed['files']), status, listed, folder)
    status, good = service.ask('GET', '/freevideo/lora/check?' + urllib.parse.urlencode(dict(name=fits)))
    check('the LoRA made for this model can be used', status == 200 and good.get('usable') is True, status, good, service.text())
    status, bad = service.ask('GET', '/freevideo/lora/check?' + urllib.parse.urlencode(dict(name=other)))
    check('the LoRA of another size is refused, with the layer that does not fit', status == 200 and bad.get('usable') is False and bad.get('reason') == 'shape' and bad.get('layer') == layer,
          status, bad, service.text())
    print('     compared with %s' % ('the installed model, %s' % good['precision'] if isinstance(good, dict) and good.get('precision') else 'the sizes every one of these models has'), flush=True)


def walk(engine, work):
    machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
    packages = Path(inside(machine['python'], PLACE))
    (packages / 'card_that_is_not_there.py').write_text(CARD, encoding='utf-8')
    (packages / 'card_that_is_not_there.pth').write_text('import card_that_is_not_there\n', encoding='utf-8')
    import_time.scanner()           # whether Windows looks into every file that is read; it is left as it is
    for words in 'with the files not read before', 'once more':
        cold = words != 'once more' and import_time.forget()
        words = words if cold or words == 'once more' else 'as the computer was'
        print('SECONDS %s to load PyTorch alone, %s' % (inside(machine['python'], TORCH), words), flush=True)
        if cold:
            import_time.forget()
        asked(engine, 'the page service, ' + words, False)
    if os.name == 'nt':
        asked(engine, 'the launcher', True)
    if SOURCE:
        from freevideo_engine import download_settings
        print('     downloads from %s' % download_settings.preference(engine, SOURCE)['source'], flush=True)
    service = Service(engine, machine, work)
    try:
        if not service.opened():
            raise RuntimeError('the page service did not open: ' + service.text()[-3000:])
        said = levels(service)
        check('the levels say nothing of a computer that is not known', said.get('levels') and not said.get('unknown'), {key: value for key, value in said.items() if key != 'levels'}, service.text())
        status, made = service.ask('POST', '/freevideo/levels', {'name': '我的 1', 'from': 'light', 'changes': dict(acceleration=OWN[0])})
        changed, light = service.ask('PATCH', '/freevideo/levels/light', dict(changes=dict(acceleration=LIGHT[0])))
        if not check('a level of one\'s own is saved, and Light is changed', (status, changed) == (200, 200), made, light):
            return
        said = levels(service)
        own = next((row for row in said['levels'] if row['own']), {})
        rows = ('a level of one\'s own', own), ('the changed Light', row_of(said, 'light'))
        for name, row in rows:
            check('%s can be used' % name, row.get('usable') is True and not row.get('why') and not said.get('unknown'), dict(unknown=said.get('unknown')), short(row))
            lacks = row.get('missing') or []
            print('     %s lacks: %s' % (name, ', '.join('%s (%s, %.2f GB)' % (one['id'], one['kind'], one['bytes'] / 1e9) for one in lacks) or 'nothing'), flush=True)
        check('what is not on this computer is listed, and can be downloaded', all(any(one['id'] == piece and one['bytes'] > 0 and one['can'] for one in row.get('missing') or [])
                                                                                    for (_, row), (piece, _) in zip(rows, (OWN, LIGHT))), [short(row) for _, row in rows])
        if before or wrong:
            return
        print('     files that every video needs, empty: ' + inside(machine['python'], SHARED, machine['source'], engine), flush=True)
        for name, row in rows:
            good, now = fetched(service, row)
            if not check('%s: what it lacks is downloaded' % name, good, now, service.text()):
                return
        said, token = levels(service), None
        rows = [row_of(said, own['id']), row_of(said, 'light')]
        check('nothing is missing any more, and both can be used', all(row.get('usable') and not row.get('missing') for row in rows) and not said.get('unknown'), [short(row) for row in rows])
        from freevideo_engine.agent.routes import ensure_token
        token, known = ensure_token(engine), set()
        video('a level of one\'s own', service, engine, token, dict(level=own['id']), OWN[1], LIGHT[1], known)
        video('the changed Light', service, engine, token, dict(quality='light'), LIGHT[1], OWN[1], known)
        own_loras(service)
    finally:
        service.end()
        (work / 'kept').mkdir()
        for path in written(service):
            (work / 'kept' / path.name).write_text('\n'.join(told(path.read_text(encoding='utf-8', errors='replace'))) + '\n', encoding='utf-8')


def main():
    source, base, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), Path(sys.argv[3]).resolve()
    work.mkdir(parents=True)
    found = [path.parent for path in base.glob('*/FreeVideo/FreeVideo-engine/machine.json')] or [base]
    os.environ.update(FREEVIDEO_LAUNCHER_HOME=str(work / 'launcher-home'), FREEVIDEO_DOCUMENTS_HOME=str(work / 'documents'))      # and never this computer's own settings
    sys.path.insert(0, str(source))
    if (Path(json.loads((found[0] / 'machine.json').read_text(encoding='utf-8'))['source']) / 'freevideo_engine' / 'launcher_accel.py').read_bytes() != (source / 'freevideo_engine/launcher_accel.py').read_bytes():
        raise SystemExit('the installation is of another version than this source')
    try:
        walk(found[0], work)
    except Exception as error:      # noqa: BLE001 - the log must say that the check did not finish
        wrong.append('the check does not run to its end')
        print('FAIL the check does not run to its end:', type(error).__name__, str(error)[-3000:], flush=True)
        print('VERDICT: FAIL', flush=True)
        return 1
    # Before the repair: every question ended on that error, and something that was chosen was refused or cannot be used.
    good = all('creationflags' in error for error in failures) and any(name.endswith(('is changed', 'can be used')) for name in wrong) if before else not wrong
    print('VERDICT:', 'PASS' if good else 'FAIL', 'the fault of the earlier version %s' % ('is seen' if good else 'is not seen') if before else '; '.join(wrong), flush=True)
    return 0 if good else 1


if __name__ == '__main__':
    code = main()
    sys.stdout.flush()
    os._exit(code)
