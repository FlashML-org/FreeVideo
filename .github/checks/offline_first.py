"""Release check: a first offline installation from the environment package alone installs and starts without a video model, all with
the network closed; the image model is downloaded whole before that first start and is known after it, and an acceleration asked for
then begins; it keeps a model added later over the next starts; Repair in the launcher brings files of its Python that were lost or
changed back from the package it was installed from; and an acceleration downloaded into it is still there, and
nothing of it is fetched again, when it is opened with the network closed once more.

    python offline_first.py <work folder> <new FreeVideo.exe> <environment package .zip, or its address> [<bytes> <SHA-256>]

OFFLINE_PART=starts leaves the acceleration out, OFFLINE_PART=acceleration does what it needs and then the acceleration; without it all is done.

The launcher's own functions from this run's FreeVideo.exe, with the published package and its own Python. No graphics card
here: the card and its kernel check are stand-ins (whether long paths are opened is really asked, and tried), and the added model is a few bytes. The acceleration is the published one, whole
(about 22 GB), fetched as the model page has it fetched: by the installation's own downloader, with its own Python and settings.
Repair is
pressed in the launcher's own session, without its window; the start it asks for then is the one above.
Not checked: a real card, a video, and the clicks in the launcher's window. Whether the page opens is told and only judged when it does.

The network is closed for the programs of this check only, never for the computer: on Windows by rules of its firewall, for each of
them and for every address but this computer's own (only on a computer that is thrown away afterwards: the rules are taken away at the
end, but not when the check is killed); on Linux each step gets a network of its own with nothing in it. That it is closed, and that
this computer still reaches itself, is tried each time before anything is judged by it.
"""
import hashlib, json, os, shutil, subprocess, sys, time, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Before anything else: it closes the network by the computer's own firewall.
if os.name == 'nt' and (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
    raise SystemExit('only on a machine that is thrown away')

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
        patch('freevideo_engine.prepared_model.preferred_format', return_value='fp8'):
    portable.initialize(root)
# Whether this Windows opens long paths for the process: `initialize` only asks it in a process that was started from a short folder, as deep
# installations are. So it is asked here as there, and a file is written and read far below, by its ordinary path.
from freevideo_engine import long_paths
before = os.environ.get(long_paths.VIEW_ENV)
os.environ[long_paths.VIEW_ENV] = before or str(root)
unavailable = long_paths.long_paths_unavailable()
if before is None: del os.environ[long_paths.VIEW_ENV]
deep = os.path.join(str(root), 'engine', 'check ' + 'd' * 120, 'e' * 120, 'f' * 60)
os.makedirs(deep)
with open(os.path.join(deep, 'long.txt'), 'w', encoding='utf-8') as file: file.write('far below')
with open(os.path.join(deep, 'long.txt'), encoding='utf-8') as file: read = file.read()
import shutil
shutil.rmtree(os.path.join(str(root), 'engine', 'check ' + 'd' * 120))
print('LONG PATHS', json.dumps(dict(unavailable=unavailable, letters=len(deep), read=read, system=long_paths.system_setting())))
if unavailable or read != 'far below': raise SystemExit('long paths are not opened')
if os.name == 'nt' and long_paths.system_setting() is not False: raise SystemExit('the switch of Windows is still on, so that this says nothing of most computers')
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
# What the acceleration page has the installation's own Python do when it is opened before the first start (accel_facts), with the card replaced.
RECORD = SOURCE + '''
import os
from unittest.mock import patch
from freevideo_engine import portable
from freevideo_engine.hardware import Hardware
GiB, root = 2**30, Path(sys.argv[2])
card = Hardware('NVIDIA GeForce RTX 4070', (8, 9), 12 * GiB, 10 * GiB, 32 * GiB, 20 * GiB, system='Windows',
                gpu_uuid='GPU-00000000-0000-0000-0000-000000000000')
with patch('freevideo_engine.hardware.detect', return_value=card):
    machine = portable.first_record(root)
print('ANSWER', json.dumps(dict(ready=machine.get('ready'), written=(root / 'engine/machine.json').is_file())))
'''
# Before the first start: what the launcher's own keys for the image model and for an acceleration begin. The program of a package never runs the
# downloader itself: it asks the installation for its Python, so the module that decides it is told that this is such a program. The image model
# (about 17 GB) is fetched whole; the acceleration is stopped once some of it is there, and fetched whole further below.
EARLY = SOURCE + '''
import os, time, types
from freevideo_engine import launcher_accel, launcher_session, model_downloader, model_store
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
model_downloader.sys = types.SimpleNamespace(**dict(vars(sys), frozen=True))
if os.name != 'nt':
    launcher_session.runtime_packages_supported = lambda: True      # packages of an environment are for Windows; a trial elsewhere has it stand in
    own = model_downloader.installed_python
    model_downloader.installed_python = lambda folder: (sys.executable, *own(folder)[1:])       # and another Python for the package's
root, wanted, engine = Path(sys.argv[2]), sys.argv[4:], Path(sys.argv[2]) / 'engine'
IMAGE_SECONDS = 35 * 60
ENDED = ('failed', 'ready', 'unsupported', 'absent')
listed = lambda: {str(path): path.stat().st_size for path in root.rglob('*') if path.is_file()}
session = Session(Path(sys.argv[1]), store=Store(Path(sys.argv[3])), smoke=True)

def fetched(name, begin, whole, seconds):
    """What it says, and the files of more than 1 MB that came meanwhile."""
    before, error = set(listed()), None
    try:
        begin()
    except Exception as failure:
        error = repr(failure)[:1500]
    began, row = time.monotonic(), {}
    while time.monotonic() < began + seconds:
        row = model_store.Store(engine).read()['rows'].get(name) or {}
        if row.get('state') in (None, *ENDED) or not whole and (row.get('done') or 0) > 8 * 2**20:
            break
        time.sleep(1)
    stopped = model_downloader.stop_and_wait(engine, 60)
    new = {path: size for path, size in listed().items() if path not in before and size > 2**20}
    return dict(error=error, state=row.get('state'), reason=row.get('reason'), said=str(row.get('more'))[:1500], done=row.get('done') or 0, seconds=round(time.monotonic() - began), stopped=stopped, files=new)

try:
    session.activate_offline(root)
    seen = dict(record=(engine / 'machine.json').is_file())
    if not wanted:
        image = session._image_download(False)
        seen.update(fetched(image.row_id, lambda: session.image_pack_action('install'), True, IMAGE_SECONDS))
        image.cancel()          # one that did not end is paused
    else:
        page = launcher_accel.installed_page(engine)
        def use():
            for name in wanted:
                page.queue.act(name, 'install')
            page.wake()
        seen.update(fetched(wanted[0], use, False, 600))
        for name in wanted:
            if (page.queue.read()['rows'].get(name) or {}).get('state') in model_store.LIVE:
                page.queue.act(name, 'pause')
    log = engine / 'model-downloader.log'
    seen['log'] = log.read_text(encoding='utf-8', errors='replace')[-1500:] if log.is_file() else ''
    print('ANSWER', json.dumps(seen))
finally:
    session.close()
'''
# Where the launcher looks for the image model now, whether it is whole there, and which of these files are under it.
LOOKS = SOURCE + '''
from freevideo_engine.image_gen import image_pack
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
session = Session(Path(sys.argv[1]), store=Store(Path(sys.argv[3])), smoke=True)
try:
    session.activate_offline(Path(sys.argv[2]))
    image = session._image_download(False)
    place, rows = image.root.resolve(), {row['id']: row for row in image.store().table()['models']}
    print('ANSWER', json.dumps(dict(place=str(place), ready=image_pack.ready(place), said=rows[image.row_id]['state'], there=[Path(path).is_file() and Path(path).resolve().is_relative_to(place) for path in sys.argv[4:]])))
finally:
    session.close()
'''
# What the model page does when the acceleration is chosen: both rows are asked for, and the installation's own downloader gets them
# with the settings the page of such an installation runs with.
ACCELERATE = SOURCE + '''
import os, subprocess
from freevideo_engine import model_downloader, portable, processes
from freevideo_engine.model_providers import default_providers
from freevideo_engine.model_store import Store
root, wanted = Path(sys.argv[2]), sys.argv[3:]
engine, value = root / 'engine', portable.manifest(root)
os.environ['FREEVIDEO_HOME'] = str(engine)
files = Path(portable.files_folder(root, value))
files.mkdir(parents=True, exist_ok=True)
store = Store(engine, default_providers(files, engine))
table = store.table()
rows = {row['id']: row for row in (table['models'] if isinstance(table, dict) else table)}
for name in wanted:
    store.act(name, 'install')
python, source, env = model_downloader.installed_python(engine)
python = python if os.name == 'nt' else sys.executable       # the package's Python is for Windows; a trial elsewhere has another stand in for it
command = processes.module_command('freevideo_engine.model_downloader', '--folder', str(engine), '--base', str(files), '--idle', '3', python=python, source=source)
done = subprocess.run(command, env=portable.environment(root, value, dict(env, FREEVIDEO_HOME=str(engine))), cwd=str(engine), capture_output=True, text=True,
                      encoding='utf-8', errors='replace')
print(done.stdout[-1500:], done.stderr[-2500:])
states = {name: {key: row.get(key) for key in ('state', 'error', 'reason') if row.get(key)} for name, row in store.read()['rows'].items()}
print('ANSWER', json.dumps(dict(offered=[name for name in wanted if name in rows], code=done.returncode, states=states)))
'''
# Is the acceleration named, inside this folder and whole, and would anything be fetched again?
NAMED = SOURCE + '''
from freevideo_engine import beside_install
root, model, package = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
machine = json.loads((root / 'engine/machine.json').read_text(encoding='utf-8'))
entry = (machine.get('models') or {}).get(model) or {}
lora = (entry.get('loras') or {}).get(package) or {}
inside = lambda path: bool(path) and Path(path).exists() and Path(path).resolve().is_relative_to(root.resolve())
left = beside_install.look(root / 'engine', model, [package])
print('ANSWER', json.dumps(dict(named=inside(entry.get('cache')) and inside(lora.get('change')), entry=entry, ready=left['ready'], fetch=left['download_bytes'])))
'''
# The launcher's own session, with settings of its own: first the package is imported in it, as at an installation; then, opened again
# after files were lost, Repair is pressed, or where that package is gone another one is chosen. The start that ended on `error` is told to it, and the start that it asks for is only
# noted: there is no card here.
SESSION = SOURCE + '''
import os
from freevideo_engine import launcher_session
from freevideo_engine.launcher_session import Session
from freevideo_engine.launcher_settings import Store
if os.name != 'nt':
    launcher_session.runtime_packages_supported = lambda: True      # packages of an environment are for Windows; a trial elsewhere has it stand in
root, folder, package, error, chosen = Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4], sys.argv[5], sys.argv[6:]
session, asked = Session(Path(sys.argv[1]), store=Store(folder), smoke=True), []
def finished():
    session.importer.thread.join()
    session.tick()
    return dict(status=session.importer.state.get('status'), error=str(session.importer.state.get('error') or session.error or '')[:1500])
try:
    session.activate_offline(root)
    if not error:
        session.import_packages([package])
        print('ANSWER', json.dumps(dict(finished(), known=session.offline_archive())))
    else:
        session.offline_consent().write_text('{}', encoding='utf-8')
        session.controller.run = lambda action, *rest, **more: asked.append(action)
        session.controller.state, session.page = dict(status='failed', action='launch', error=error), 'launcher'
        def told():
            seen = session.snapshot()
            return dict(kind=seen['failure'].get('kind'), said=str(seen['failure'].get('detail')), offered=seen['repair_offered'], page=session.page, asked=list(asked))
        steps = [told()]
        for choice in chosen or [None]:         # each package that is chosen, one after the other; with none, Repair is pressed
            session.restore_offline([choice]) if choice else session.action('repair')
            done = finished() if session.importer.thread else dict(status='not begun')
            steps.append(dict(told(), done=done))
        print('ANSWER', json.dumps(steps))
finally:
    session.close()
'''
# Which of these a program of its own can reach; the last is this computer itself.
REACH = '''
import json, socket, sys
def there(address):
    host, port = address.rsplit(':', 1)
    try:
        socket.create_connection((host, int(port)), 8).close()
        return True
    except OSError:
        return False
print('ANSWER', json.dumps([there(address) for address in sys.argv[1:]]))
'''
SITES = 'modelscope.cn:443', 'huggingface.co:443', 'github.com:443'
MODEL, PACKAGE = 'h3', 'pika-8step'
ACCELERATION_SECONDS = 40 * 60
failed = []


class Network:
    '''Open, or closed for the programs of this check.'''
    RULE = 'FreeVideo-check-offline'
    # Every address but 127.0.0.0/8 and ::1: a rule that blocks wins over one that allows, so this computer itself is left out here.
    ELSEWHERE = "'0.0.0.0-126.255.255.255','128.0.0.0-255.255.255.255','::2-ffff:ffff:ffff:ffff:ffff:ffff:ffff:ffff'"

    def __init__(self):
        self.closed = False
        self.programs = set()
        for program in (sys.executable, getattr(sys, '_base_executable', None), *map(shutil.which, ('curl', 'git', 'powershell', 'pwsh'))):
            if program:
                self.programs.add(str(Path(program).resolve()))

    def powershell(self, text):
        done = subprocess.run(['powershell', '-NoProfile', '-Command', "$ErrorActionPreference = 'Stop'; " + text], capture_output=True, text=True, errors='replace', timeout=300)
        if done.returncode:
            raise OSError('the firewall was not set: ' + done.stderr[-1500:])

    def block(self, programs):
        listed = ','.join("'%s'" % program.replace("'", "''") for program in sorted(programs))
        self.powershell('foreach ($program in @(%s)) { New-NetFirewallRule -DisplayName %s -Direction Outbound -Action Block -Program $program '
                        '-RemoteAddress @(%s) -Profile Any -Enabled True | Out-Null }' % (listed, self.RULE, self.ELSEWHERE))

    def add(self, folder):
        '''What the installation brings that can ask the network for something.'''
        new = {str(path) for path in Path(folder).rglob('*.exe') if path.stem.lower().startswith(('python', 'curl', 'git', 'uv', 'hf'))} - self.programs
        self.programs |= new
        if os.name == 'nt' and self.closed and new:
            self.block(new)

    def close(self):
        if os.name == 'nt':
            self.powershell('Set-NetFirewallProfile -Profile Domain,Private,Public -Enabled True')
            self.block(self.programs)
            time.sleep(3)
        self.closed = True

    def open(self):
        if os.name == 'nt':
            self.powershell('Get-NetFirewallRule -DisplayName %s -ErrorAction SilentlyContinue | Remove-NetFirewallRule' % self.RULE)
            time.sleep(3)
        self.closed = False

    def command(self, command):
        if self.closed and os.name != 'nt':
            return ['unshare', '-rn', 'sh', '-c', 'ip link set lo up && exec "$@"', 'sh', *command]
        return command

    def reached(self, python):
        '''[each site, this computer itself] from one program. Its own answer comes from a server inside the same network.'''
        code = REACH.replace('print(', 'server = socket.create_server(("127.0.0.1", 0)); sys.argv.append("127.0.0.1:%d" % server.getsockname()[1])\nprint(', 1)
        return ask(python, code, *SITES, limit=120)[0]

    def curl(self):
        done = subprocess.run(self.command(['curl', '-q', '-s', '-o', os.devnull, '-m', '15', 'https://' + SITES[1].split(':')[0] + '/robots.txt']), timeout=60)
        return done.returncode == 0


network = Network()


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
        done = subprocess.run(network.command([str(python), *(['-I'] if isolated else []), '-B', '-X', 'utf8', '-c', code, *map(str, arguments)]), capture_output=True,
                              text=True, encoding='utf-8', errors='replace', timeout=limit)
        text, line = done.stdout[-2000:] + done.stderr[-4000:], next((l for l in reversed(done.stdout.splitlines()) if l.startswith('ANSWER ')), None)
    except subprocess.TimeoutExpired as error:
        text, line = 'timed out: ' + str(error), None
    print('     %.0f s' % (time.monotonic() - began), *(row for row in text.splitlines() if row.startswith('LONG PATHS ')), flush=True)
    return (json.loads(line[7:]) if line else None), text


def small_models(folder, config, prefix):
    """Two model packages of a few bytes, laid out as the real ones (tests/test_offline_packages.py, components)."""
    common = {config['model_root'] + '/config.json': b'{}', config['encoder_root'] + '/weights.bin': b'encoder'}
    model = {'models/edge/rowwise/cache/manifest.json': b'{"groups": []}', 'models/edge/weights.bin': b'weights'}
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


def another_version(work, package):
    """An environment package as a later version would have it: the first few files of this one, one of them changed."""
    made = work / 'another-version.zip'
    with zipfile.ZipFile(package) as old, zipfile.ZipFile(made, 'w') as new:
        record = next(name for name in old.namelist() if name.endswith('/runtime.json'))
        prefix, value = record.removesuffix('runtime.json'), json.loads(old.read(record))
        rows = [row for row in value['files'] if row['path'] in ('python/python.exe', 'ComfyUI/main.py')]
        for row in rows:
            body = old.read(prefix + row['path']) + (b'\n# later' if row['path'].endswith('main.py') else b'')
            row.update(bytes=len(body), sha256=hashlib.sha256(body).hexdigest())
            new.writestr(prefix + row['path'], body)
        new.writestr(record, json.dumps(dict(value, files=rows)))
    return made


def repair(work, source, runtime, package, python):
    """One file of its Python is lost and another changed, neither of which the start's own program needs to run: once while the package
    is not where it was, and once while it is."""
    own, away = work / 'its-package.zip', work / 'its-package-moved.zip'
    if not own.exists():
        shutil.copy2(package, own)
    listed = {row['path']: row for row in json.loads((runtime / 'runtime.json').read_text(encoding='utf-8'))['files']}
    spare = [path for path, row in listed.items() if path.startswith('python/') and path.rsplit('/', 1)[-1] in ('turtle.py', 'cProfile.py', 'this.py') and row['bytes'] > 100][:2]
    session = lambda error, *chosen: ask(sys.executable, SESSION, source, runtime, work / 'launcher-settings', own, error, *chosen)
    known, text = session('')
    if not check('the launcher knows the package it was installed from', len(spare) == 2 and known and known['status'] == 'complete' and known['known'], spare, known, text):
        return
    whole = lambda: all((runtime / name).is_file() and hashlib.sha256((runtime / name).read_bytes()).hexdigest() == listed[name]['sha256'] for name in spare)
    models = lambda: [(path, path.stat().st_size, path.stat().st_mtime_ns) for path in sorted((runtime / 'models').rglob('*')) if path.is_file()]
    packages, held = lambda: sorted(path.name for path in runtime.parent.parent.iterdir()), models()
    began = packages()

    def damage(name):
        lost, changed = (runtime / path for path in spare)
        lost.unlink()
        body = changed.read_bytes()
        changed.write_bytes(body[:-1] + bytes([body[-1] ^ 1]))
        machine, text = ask(python, START, source, runtime)
        said = next((line.strip().removeprefix('ValueError: ') for line in reversed(text.splitlines()) if line.strip().startswith('ValueError: ')), '')
        return said if check(name + ': without them it does not start, and says which file it is', not machine and any(path in said for path in spare), machine, text) else None

    def repaired(name):
        check(name + ': both files are those of the package, and nothing else came or went', whole() and models() == held and packages() == began, packages(), began)
        machine, text = ask(python, START, source, runtime)
        check(name + ': it starts, with its model', machine and machine['ready'] is True and machine.get('cache'), machine, text)
    name = 'its package was moved'
    if said := damage(name):
        own.rename(away)
        steps, text = session(said, another_version(work, package), away)
        first, wrong, right = steps or ({},) * 3
        check(name + ': a package is asked for', (first.get('kind'), first.get('offered')) == ('offline-files', False), steps, text)
        check(name + ': that of another version is not taken, and it is said', (wrong.get('kind'), wrong.get('page'), wrong.get('asked')) == ('offline-files', 'launcher', [])
              and 'not the environment package this installation was made from' in wrong.get('said', ''), steps, text)
        check(name + ': its own is taken, and it is started', (right.get('done', {}).get('status'), right.get('page'), right.get('asked')) == ('complete', 'launcher', ['launch']), steps, text)
        repaired(name)
        away.rename(own)
    name = 'its package is there'
    if said := damage(name):
        steps, text = session(said)
        first, after = steps or ({},) * 2
        check(name + ': Repair is offered, brings them back with the network closed, and starts it', (first.get('kind'), first.get('offered')) == ('offline-files', True)
              and (after.get('done', {}).get('status'), after.get('page'), after.get('asked')) == ('complete', 'launcher', ['launch']), steps, text)
        repaired(name)


def room(work, name):
    print('     %s: %d GB free' % (name, shutil.disk_usage(work).free // 10**9), flush=True)


def begun_before_the_start(work, source, runtime, python):
    """The acceleration page is opened before the first start, and a download that begins there is stopped: it is gone on with much later."""
    record, text = ask(python, RECORD, source, runtime)
    check('before the first start, the installation says what its acceleration page asks', record and record['written'] and not record['ready'], record, text)
    other, text = ask(sys.executable, EARLY, source, runtime, work / 'launcher-settings-early', 'beside-%s-base' % MODEL, 'beside-%s-%s' % (MODEL, PACKAGE), limit=3600)
    check('before the first start, an acceleration begins to download, and stops when asked', other and not other['error'] and other['done'] > 0 and other['files'] and other['stopped'], other, text)


def before_the_start(work, source, runtime, python):
    """The keys for a model are there as soon as the package is imported; nobody has to start FreeVideo first."""
    early = lambda *wanted: ask(sys.executable, EARLY, source, runtime, work / 'launcher-settings-early', *wanted, limit=3600)
    room(work, 'before the image model')
    image, text = early()
    if image:
        print('     the installation %s which Python runs it; the image model: %s after %d s, %d MB' % (
            'said' if image['record'] else 'had no record yet of', image['state'], image['seconds'], sum(image['files'].values()) // 10**6), flush=True)
    check('before the first start, the image model is downloaded whole', image and not image['error'] and image['state'] == 'ready' and image['files'], image, text)
    begun_before_the_start(work, source, runtime, python)
    return sorted(image['files']) if image else []


def as_most_computers():
    """Long paths are off in Windows until somebody turns them on; the machines of the job have them on."""
    if os.name == 'nt':
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r'SYSTEM\CurrentControlSet\Control\FileSystem', 0, winreg.KEY_READ | winreg.KEY_WRITE) as key:
            print('     long paths in Windows: %s, now 0' % winreg.QueryValueEx(key, 'LongPathsEnabled')[0], flush=True)
            winreg.SetValueEx(key, 'LongPathsEnabled', 0, winreg.REG_DWORD, 0)


PART = os.environ.get('OFFLINE_PART') or None
if PART not in (None, 'starts', 'acceleration'):
    raise SystemExit('no such part: ' + PART)


def main():
    as_most_computers()
    work = Path(sys.argv[1]).resolve()
    work.mkdir(parents=True, exist_ok=True)
    room(work, 'to begin with')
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
    os.environ.update(FREEVIDEO_LAUNCHER_HOME=str(work / 'launcher-home'), FREEVIDEO_DOCUMENTS_HOME=str(work / 'documents'))      # and never this computer's own settings

    def closed(name, *pythons):
        check(name + ': the network is closed, and this computer still reaches itself',
              all(network.reached(python) == [False] * len(SITES) + [True] for python in pythons) and not network.curl())
        return not failed
    if not check('before it is closed, the network is there', network.reached(sys.executable)[-1] and any(network.reached(sys.executable)[:-1]) and network.curl()):
        return
    network.close()
    if not closed('the installation', sys.executable):
        return
    roots, text = ask(sys.executable, IMPORT, source, work / 'FreeVideo', package.resolve())
    if not check('the published environment package is imported by this launcher', roots, text):
        return
    runtime = Path(roots[0])
    network.add(runtime)
    state, text = ask(sys.executable, PREPARE, source, runtime)
    if not check('alone it is installed', state and state.get('status') == 'prepared', state, text):
        return
    record = lambda: json.loads((runtime / 'portable.json').read_text(encoding='utf-8'))
    check('its record says there is no video model yet', record().get('engine_only') is True and not [r for r in record()['files'] if r['path'].startswith('models/')])
    python = os.environ.get('OFFLINE_CHECK_PYTHON') or runtime / 'python/python.exe'
    if not closed('its own Python', python):
        return

    def start(name):
        machine, text = ask(python, START, source, runtime)
        good = machine and (machine['ready'], machine.get('video_model'), machine.get('engine_only')) == (True, False, True) and 'cache' not in machine
        check(name + ': it starts without a video model, in the package\'s own Python', good, machine, text)
        page, text = ask(sys.executable, OPEN, source, runtime, limit=240)
        if page:
            check(name + ': the page opens and says that there is no video model', page == dict(page=200, video=False), page)
        else:
            print('NOTE', name + ': the page was not opened on this computer without a graphics card:', text[-1500:], flush=True)
    if PART != 'acceleration':
        network.open()
        check('before the first start, the network is there', any((network.reached(python) or [False])[:-1]))
        early = before_the_start(work, source, runtime, python)
        network.close()
        if not closed('after it', python, sys.executable):
            return
        # A first start finds no record at all, unless the acceleration page was opened before it: both are started from, the latter below.
        machine, begun = runtime / 'engine/machine.json', work / 'machine-before-the-start.json'
        if machine.is_file():
            machine.replace(begun)
        start('first start')
        if early:
            looks, text = ask(sys.executable, LOOKS, source, runtime, work / 'launcher-settings-early', *early)
            check('after the first start the image model is known, whole, where it was downloaded to', looks and looks['ready'] and looks['said'] == 'ready' and all(looks['there']), looks, early, text)
        if begun.is_file():
            begun.replace(machine)
        start('next start')
    else:
        network.open()
        check('before the first start, the network is there', any((network.reached(python) or [False])[:-1]))
        begun_before_the_start(work, source, runtime, python)
        network.close()
        if not closed('after it', python, sys.executable):
            return
    packages = small_models(work, json.loads((runtime / 'runtime.json').read_text(encoding='utf-8')).get('configuration') or record(), prefix)
    models, text = ask(sys.executable, IMPORT, source, work / 'FreeVideo', *packages)
    state, more = ask(sys.executable, PREPARE, source, runtime, *(models or ()))
    check('a model added later is installed', models and state and state.get('status') == 'prepared' and 'engine_only' not in record(), state, text, more)
    for name in ('the start after it', 'and the one after that'):
        machine, text = ask(python, START, source, runtime)
        check(name + ': the model is there', machine and machine['ready'] is True and not {'video_model', 'engine_only'} & set(machine) and machine.get('cache')
              and (runtime / 'models/edge/weights.bin').is_file(), machine, text)

    if PART == 'acceleration':
        pass
    elif 'def restore_offline(' in (Path(source) / 'freevideo_engine/launcher_session.py').read_text(encoding='utf-8'):
        repair(work, source, runtime, package.resolve(), python)
    else:
        print('NOTE Repair of an offline installation is not in this version, and was not tried', flush=True)

    if PART == 'starts':
        return
    network.open()
    if not check('the network is there again', any((network.reached(python) or [False])[:-1])):
        return
    room(work, 'before the acceleration')
    began = time.monotonic()
    done, text = ask(python, ACCELERATE, source, runtime, 'beside-%s-base' % MODEL, 'beside-%s-%s' % (MODEL, PACKAGE), limit=ACCELERATION_SECONDS)
    named, more = ask(python, NAMED, source, runtime, MODEL, PACKAGE)
    if not check('an acceleration is offered to it, downloaded and known', done and len(done['offered']) == 2 and done['code'] == 0 and named and named['named']
                 and named['ready'] and named['fetch'] == 0, done, named, text, more):
        return
    print('     fetched in %.0f s' % (time.monotonic() - began), flush=True)
    network.close()
    if not closed('after the download', python, sys.executable):
        return
    for name in ('opened again without a network', 'and once more'):
        machine, text = ask(python, START, source, runtime)
        kept, more = ask(python, NAMED, source, runtime, MODEL, PACKAGE)
        check(name + ': it starts, the acceleration is still known, and nothing of it is to be fetched', machine and machine['ready'] is True and kept == named, machine, kept, text, more)
    page, text = ask(sys.executable, OPEN, source, runtime, limit=240)
    if page:
        check('the page opens with it', page.get('page') == 200, page)
    else:
        print('NOTE the page was not opened on this computer without a graphics card:', text[-1500:], flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:   # the log must say that the check did not finish
        check('the check runs to its end', False, repr(error))
        raise
    finally:
        try:
            network.open()
        except OSError as error:
            print('NOTE the rules of the firewall were not taken away:', error, flush=True)
        print('%d failed' % len(failed), flush=True)
    sys.exit(1 if failed else 0)
