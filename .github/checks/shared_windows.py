"""Real Windows: H3 is read from this installation's own whole weights and one small file, byte for byte the published H3 (freevideo_engine/shared_reading.py).

    python shared_windows.py SOURCE WORK        SOURCE: the folder that has freevideo_engine; WORK: a new folder; Python: one with PyTorch (its processor
                                                build does), NumPy and safetensors. FILES: how many weight files, 6 when it is not set (51 are all)

The published files are fetched, about 6 GB. Everything is done by the product's own code; only the list of weight files is shorter. Prints OK or BAD for each
check. The last line is VERDICT: PASS, FAIL or CANNOT TELL (it did not get to its end); the exit code is 0 for PASS alone."""
import copy, hashlib, json, os, struct, subprocess, sys, time, traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

SOURCE, WORK = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
sys.path.insert(0, str(SOURCE))
import torch
torch.set_num_threads(2)
from safetensors import safe_open
from freevideo_engine import beside_install, model_folder, prepared_model, shared_reading, weight_delta, weight_own
from freevideo_engine.long_paths import io_path

NAME, LORA, WAY = 'h3', 'pika-8step', 'upgrade-0.7'
ROOT = WORK / 'my FreeVideo \u6d4b\u8bd5' / 'engine'
BAD, DONE = [], []
CHILD = '''import json, sys
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from freevideo_engine import beside_install
beside_install.install(sys.argv[2], sys.argv[3], [sys.argv[4]], spec=json.loads(Path(sys.argv[5]).read_text(encoding='utf-8')))
print('ENDED BY ITSELF', flush=True)'''


class CannotTell(Exception):
    pass


def say(good, what, more=''):
    (DONE if good else BAD).append(what)
    print('OK ' if good else 'BAD', what, '' if good else more, flush=True)


def digest(path):
    with io_path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def shorter(files):
    """The product's own catalogue, for these weight files only."""
    spec = copy.deepcopy(beside_install.catalog())
    packages, inside = spec['models'][NAME]['packages'], spec['models'][NAME]['cache'] + '/'
    every = packages[WAY]['upgrade']['from']
    packages[WAY]['upgrade']['from'] = {name: every[name] for name in files}
    packages['base']['files'] = [row for row in packages['base']['files'] if row['file'].removeprefix(inside) not in every or row['file'].removeprefix(inside) in files]
    return spec


def put_there(files):
    """An installation with today's whole weights, as a first installation leaves them."""
    ROOT.mkdir(parents=True)
    selection = prepared_model.select(None, ROOT, scale_granularity='int8_convrot') or {}
    cache, prefix = Path(selection['cache']), 'int8-convrot/cache/'
    rows = [row for row in prepared_model.catalog()['variants']['int8_convrot']['files'] if row['file'] in {prefix + name for name in ('manifest.json', *files)}]
    if len(rows) != len(files) + 1:
        raise CannotTell('the list of whole weights has other names')
    began = time.monotonic()

    def one(row):
        path = cache / row['file'].removeprefix(prefix)
        io_path(path.parent).mkdir(parents=True, exist_ok=True)
        beside_install.transfer(ROOT, dict(row, repo=selection['repo'], revision=selection['revision']), io_path(path), lambda: None, lambda current: None)
        if digest(path) != row['sha256']:
            raise CannotTell('not the published file: ' + row['file'])
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(one, rows))
    print('%d whole weight files, %.1f GB, in %d s' % (len(files), sum(row['bytes'] for row in rows) / 1e9, time.monotonic() - began), flush=True)
    (ROOT / 'machine.json').write_text(json.dumps(dict(cache=str(cache), python=sys.executable)), encoding='utf-8')
    return cache


def as_it_is(folder, whole=True):
    """{file: size, time, SHA-256}. The time of a file that a check put back is set back with it."""
    return {path.relative_to(folder).as_posix(): (path.stat().st_size, path.stat().st_mtime_ns, digest(path) if whole else '')
            for path in sorted(Path(folder).rglob('*')) if path.is_file()}


class Here:
    def __init__(self, files, cache, spec):
        self.files, self.usual, self.spec = files, cache, spec
        packages = spec['models'][NAME]['packages']
        self.base = beside_install.place(ROOT, spec, NAME, 'base') / spec['models'][NAME]['cache']
        self.change = beside_install.place(ROOT, spec, NAME, WAY) / packages[WAY]['upgrade']['change']
        self.row = next(row for row in packages[WAY]['files'] if row['file'] == packages[WAY]['upgrade']['change'])
        inside = spec['models'][NAME]['cache'] + '/'
        self.right = {row['file'].removeprefix(inside): row for row in packages['base']['files'] if row['file'].removeprefix(inside) in files}
        self.fetched, self.first, self.kept = [], {}, None

    def install(self, work=None, **more):
        """The product's install or repair; what it fetches is noted, and the change comes from the copy that was kept once there is one."""
        self.fetched, self.first = [], {}

        def fetch(root, row, path, check, progress):
            name = row['file'].rpartition('/')[2]
            self.fetched.append(row['file'])

            def tell(current):
                self.first.setdefault(name, current)
                progress(current)
            if self.kept is not None and row['sha256'] == self.row['sha256']:
                io_path(path).write_bytes(io_path(self.kept).read_bytes())
                return
            beside_install.transfer(root, row, path, check, tell)
        return (beside_install.repair(ROOT, NAME, spec=self.spec, fetch_file=fetch) if work == 'repair'
                else beside_install.install(ROOT, NAME, [LORA], spec=self.spec, fetch_file=fetch, **more))

    def look(self):
        return beside_install.look(ROOT, NAME, [LORA], spec=self.spec)

    def made(self, file, write=None):
        """The weight file as the model reads it, tensor by tensor, put together again: its SHA-256 and size."""
        places = shared_reading.Places(self.base)
        found = places.of(file)
        if len(found) == 1:
            return digest(found[0]), io_path(found[0]).stat().st_size
        with weight_own.Weights(found[1]) as mine:
            head = bytes(mine.raw(weight_own.HEAD + file))
        rows = sorted(((name, row['data_offsets']) for name, row in json.loads(head).items() if name != '__metadata__'), key=lambda each: each[1])
        total, at, out = hashlib.sha256(), 0, None if write is None else io_path(write).open('wb')

        def put(data):
            total.update(data)
            if out is not None:
                out.write(data)
        try:
            put(struct.pack('<Q', len(head)) + head)
            for name, (begin, end) in rows:
                data = memoryview(places.tensor(file, name).contiguous().reshape(-1).view(torch.uint8).numpy())
                if begin != at or data.nbytes != end - begin:
                    raise ValueError('another size than the published one: ' + name)
                put(data)
                at = end
        finally:
            if out is not None:
                out.close()
        return total.hexdigest(), 8 + len(head) + at

    def same(self, files, what):
        """These files read as the published H3."""
        wrong = [file for file in files if self.made(file) != (self.right[file]['sha256'], self.right[file]['bytes'])]
        say(not wrong, what, ', '.join(wrong))

    def refused(self, what):
        """Nothing is read as H3, and the usual model goes on."""
        try:
            self.made(self.files[1])
            said = 'it was read'
        except (ValueError, OSError) as error:
            said = ''
            print('    it says: %s: %s' % (type(error).__name__, str(error)[:120]), flush=True)
        say(not said, what + ': not read as H3', said)
        say(self.usual_reads(), what + ': the usual model is read all the while')

    def usual_reads(self):
        """The usual model, read without opening the change even once."""
        file, places = self.files[1], shared_reading.Places(self.usual)
        with mock.patch.object(weight_own, 'Weights', side_effect=AssertionError('the change was opened')), safe_open(str(io_path(self.usual / file)), 'pt') as opened:
            name = sorted(opened.keys())[0]
            return places.entry(file) == self.usual / file and torch.equal(places.tensor(file, name), opened.get_tensor(name))


def end_all(child):
    """The process and the curl it started, as when the power goes."""
    if child.poll() is None:
        if os.name == 'nt':
            subprocess.run(['taskkill', '/T', '/F', '/PID', str(child.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        else:
            os.killpg(child.pid, 9)
    child.kill()
    child.wait()


def begun(here, part, alone=False):
    """An installation in a process of its own is ended once that part of the change has come: with its curl, or `alone`, as the task manager
    ends one program, which leaves curl writing. The size of what is there then."""
    listed = WORK / 'catalogue.json'
    listed.write_text(json.dumps(here.spec), encoding='utf-8')
    log = (WORK / 'child.log').open('wb')
    child = subprocess.Popen([sys.executable, '-B', '-c', CHILD, str(SOURCE), str(ROOT), NAME, LORA, str(listed)], stdout=log, stderr=subprocess.STDOUT,
                             start_new_session=os.name != 'nt')
    until, size = time.monotonic() + 900, 0
    try:
        while child.poll() is None and time.monotonic() < until:
            size = arrived(here)
            if size > here.row['bytes'] * part:
                break
            time.sleep(.02)
        ended = child.poll() is not None
        if alone and not ended:
            child.kill()
            child.wait()
    finally:
        if not alone or child.poll() is None:
            end_all(child)
        log.close()
    if ended or not size:
        raise CannotTell('it was not ended in the middle: ' + (WORK / 'child.log').read_text(encoding='utf-8', errors='replace')[-600:])
    return size


def arrived(here):
    folder = io_path(here.change.parent)
    return max((path.stat().st_size for path in folder.glob(here.change.name + '*partial') if path.is_file()), default=0) if folder.is_dir() else 0


def cut_short(here):
    """The first installation of the acceleration is ended in the middle of the change; the next one goes on. Then, with the change taken
    away, once more, and only the installer is ended: its curl goes on writing beside the one that comes next."""
    gone_on(here, 'ended in the middle')
    if 'def end_writer(' in (SOURCE / 'freevideo_engine/network.py').read_text(encoding='utf-8'):
        io_path(here.change).unlink()
        here.first.clear()
        gone_on(here, 'only the installer ended', alone=True)
    else:
        print('NOT TRIED: only the installer ended. This source has no end_writer.', flush=True)


def gone_on(here, words, alone=False):
    size = begun(here, .15, alone)
    print('    ended with %.2f of %.2f GB of the change%s' % (size / 1e9, here.row['bytes'] / 1e9, '; a little later there are %.2f' % (arrived(here) / 1e9) if alone else ''), flush=True)
    say(not here.look()['ready'], words + ': it is not taken for installed')
    say(here.usual_reads(), words + ': the usual model is read')
    until = time.monotonic() + 30        # the system may take a moment to let go of what an ended process held
    while True:
        try:
            here.install()
            break
        except beside_install.Stopped as error:
            if error.reason not in ('busy', 'in_use') or time.monotonic() > until:
                raise
            time.sleep(1)
    came = here.first.get(here.change.name, 0)
    say(came >= size * .9, words + ': it goes on where it was', 'the change began again at %d of %d' % (came, size))
    left = [path.name for path in io_path(here.change.parent).iterdir() if 'reject' in path.name or '.partial' in path.name and not path.name.endswith('.source.json')]
    say(here.look()['ready'] and not left, words + ': it is installed, and nothing is left beside it', str(left))


def accelerated(here):
    """An acceleration on top: from the whole weights by both changes, and from the published H3 file by its own alone."""
    packages = here.spec['models'][NAME]['packages']
    file_of = beside_install.place(ROOT, here.spec, NAME, LORA) / packages[LORA]['lora']['change']
    delta, flat, bad, changed, looked = weight_delta.WeightDelta(file_of), lambda value: value.clone().reshape(-1), [], 0, 0
    plain = lambda value: value.reshape(-1).view(torch.uint8)
    written = {}
    for layer, change in delta.layers.items():
        file = weight_delta.layer_file(layer)
        if file not in here.files:
            continue
        if file not in written:
            written[file] = WORK / ('published-%d.safetensors' % len(written))
            if here.made(file, written[file])[0] != here.right[file]['sha256'] or digest(written[file]) != here.right[file]['sha256']:
                raise CannotTell('the H3 file to compare with is not the published one')
        found = here.places.of(file)
        inner = [name for name in weight_own.layout(*found, file) if name.startswith(layer + '.')]
        with safe_open(str(io_path(written[file])), 'pt') as opened:
            right = {name.removeprefix(layer + '.'): flat(opened.get_tensor(name)) for name in inner}
        before = {name: value.clone() for name, value in right.items()}
        # As the engine has it: what lies in the files, then what leads back to H3, then the acceleration.
        lies = weight_own.layout(*found, file)
        ours = {}
        for path in found:
            with safe_open(str(io_path(path)), 'pt') as opened:
                ours.update({name.removeprefix(layer + '.'): flat(opened.get_tensor(lies[name][1])) for name in inner if lies[name][0] == path})
        shared_reading.Own(found[1], layer + '.').settle({name: value for name, value in ours.items()})
        change.put({name: right[name] for name in (*change.changes, *change.whole)})
        change.sizes = {}
        change.put({name: ours[name] for name in (*change.changes, *change.whole)})
        looked += len(inner)
        bad += [layer + '.' + name for name in right if not torch.equal(plain(right[name]), plain(ours[name]))]
        changed += sum(not torch.equal(plain(before[name]), plain(ours[name])) for name in right)
    print('    %d tensors, %d of them changed by the acceleration' % (looked, changed), flush=True)
    say(looked and changed and not bad, 'with an acceleration on top each tensor is that of the published H3 with it', ', '.join(bad[:5]))
    for path in written.values():
        path.unlink()


def flip(path, keep_time):
    """One part in the middle becomes another; the size stays, and the time when asked."""
    path = io_path(path)
    was = path.stat()
    with path.open('r+b') as stream:
        stream.seek(was.st_size // 2)
        part = stream.read(4096)
        stream.seek(was.st_size // 2)
        stream.write(bytes(255 - value for value in part))
    if keep_time:
        os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))


def damaged(here):
    some, change = here.files[1:3], io_path(here.change)
    here.kept = WORK / 'kept.safetensors'
    here.kept.write_bytes(change.read_bytes())
    only_change = lambda: len(here.fetched) == 1 and here.fetched[0].endswith('/' + here.change.name)

    change.unlink()
    told = here.look()
    say(not told['ready'] and told['download_bytes'] == here.row['bytes'], 'the change is gone: it is said, with its size', str(told))
    here.refused('the change is gone')
    here.install()
    say(only_change() and here.look()['ready'], 'the change is gone: it alone comes again', str(here.fetched))
    here.same(some, 'the change is gone: afterwards H3 is read again')

    with change.open('r+b') as stream:
        stream.truncate(here.row['bytes'] // 2)
    say(not here.look()['ready'], 'half of the change: it is said')
    here.refused('half of the change')
    here.install()
    say(only_change() and here.look()['ready'], 'half of the change: it alone comes again', str(here.fetched))
    here.same(some, 'half of the change: afterwards H3 is read again')

    flip(change, keep_time=False)
    here.refused('the change is damaged')
    here.install('repair')
    say(only_change(), 'the change is damaged: a repair fetches it alone', str(here.fetched))
    here.same(some, 'the change is damaged: afterwards H3 is read again')
    flip(change, keep_time=True)
    here.install('repair')
    say(only_change(), 'the change is damaged and nothing shows it: a repair fetches it alone', str(here.fetched))
    here.same(some, 'the change is damaged and nothing shows it: afterwards H3 is read again')

    # The whole file is another one than the change was made for: nothing is worked out of it; that file of H3 is fetched.
    file = here.files[1]
    path = io_path(here.usual / file)
    was, right = path.stat(), WORK / 'whole.safetensors'
    right.write_bytes(path.read_bytes())
    flip(path, keep_time=False)
    try:
        try:
            here.made(file)
            say(False, 'the whole file is another one: it is not worked with', 'it was read')
        except ValueError as error:
            say(True, 'the whole file is another one: it is not worked with')
            print('    it says: %s' % str(error)[:120], flush=True)
        here.install('repair')
        say([name.rpartition('cache/')[2] for name in here.fetched] == [file], 'the whole file is another one: that file of H3 is fetched, and no other', str(here.fetched))
        here.same(some, 'the whole file is another one: H3 is read right')
    finally:
        with path.open('r+b') as stream:
            stream.write(right.read_bytes())
        os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))


def main():
    count = int(os.environ.get('FILES') or 6)
    every = sorted(beside_install.catalog()['models'][NAME]['packages'][WAY]['upgrade']['from'])
    blocks = [name for name in every if name.startswith('blocks/')]
    step = (len(blocks) - 1) / max(1, count - 2)
    files = ['root.safetensors', *sorted({blocks[round(index * step)] for index in range(count - 1)})] if count < len(every) else ['root.safetensors', *blocks]
    if len(files) < 3 or not set(files) <= set(every):
        raise CannotTell('at least 3 weight files are needed: ' + str(files))
    print('Python %s, PyTorch %s, %s; weight files: %s' % (sys.version.split()[0], torch.__version__, sys.platform, ', '.join(files)), flush=True)
    spec = shorter(files)
    usual = put_there(files)
    here, before = Here(files, usual, spec), as_it_is(usual)
    told, rows = here.look(), spec['models'][NAME]['packages']
    small = sum(row['bytes'] for package in ('base', LORA, WAY) for row in rows[package]['files']) - sum(row['bytes'] for row in here.right.values())
    say(not told['ready'] and told['download_bytes'] == small, 'the first time, what is told to be fetched is the change, the tables and the acceleration', '%s, not %d' % (told, small))
    cut_short(here)
    if here.look()['download_bytes']:
        raise CannotTell('something is still to be fetched')
    here.places = shared_reading.Places(here.base)
    say(all(len(here.places.of(file)) == 2 for file in files) and not list(io_path(here.base).rglob('blocks/*')), 'no weight file of H3 lies on the disk')
    began = time.monotonic()
    here.same(files, '%d weight files are, byte for byte, the published H3' % len(files))
    print('    %d s' % (time.monotonic() - began), flush=True)
    with mock.patch.object(shared_reading, 'own_changes', lambda *args, **more: {}):
        say(here.made(files[1])[0] != here.right[files[1]]['sha256'], 'the other way round: without the change this check says so')
    say(here.usual_reads(), 'the usual model is read, and the change is not opened')
    accelerated(here)
    say(as_it_is(usual) == before, 'the whole files are as they were: size, time and content')
    damaged(here)
    say(as_it_is(usual) == before, 'after all that the whole files are as they were, and there is no other')
    del here.places
    if not beside_install.last_of(ROOT, NAME, LORA, spec=spec):
        say(False, 'the last acceleration is known to be the last')
    beside_install.remove_model(ROOT, NAME, spec=spec)
    left = [each for each in beside_install.folders(ROOT, NAME, spec=spec)]
    say(not left and not io_path(here.change).exists(), 'with the last acceleration the change goes too', str(left))
    say(as_it_is(usual) == before, 'and the whole files stay as they are')


if __name__ == '__main__':
    verdict = 'CANNOT TELL'
    try:
        main()
        verdict = 'FAIL' if BAD else 'PASS'
    except CannotTell as error:
        print('STOPPED', error, flush=True)
    except Exception:
        traceback.print_exc()
        verdict = 'FAIL' if BAD else verdict
    print('%d OK, %d BAD' % (len(DONE), len(BAD)), flush=True)
    print('VERDICT:', verdict, flush=True)
    sys.exit(verdict != 'PASS')
