"""Real Windows: whole weight files go once a base and small files stand for them, and come back (freevideo_engine/shared_weights.py).

    python shared_windows.py SOURCE        SOURCE: the folder that has freevideo_engine; Python: one with PyTorch (its processor build does), NumPy and safetensors

Small weights, made here, in a new temporary folder that stays. Prints OK or BAD for each check; what cannot be told is BAD. The last
line is VERDICT: PASS, FAIL or CANNOT TELL (it did not get to its end); the exit code is 0 for PASS alone. The drive is not filled and no network is used. Only what stands for the drive or the crash is replaced."""
import collections, ctypes, errno, hashlib, io, json, os, shutil, stat, struct, subprocess, sys, tempfile, threading, time, traceback
from pathlib import Path
from unittest import mock

FILES = 'blocks/00.safetensors', 'blocks/01.safetensors', 'root.safetensors'
CACHE = 'prepared/usual/cache'
CHECKS = 26
LIMIT = 600           # seconds for one check; the longest took 70 on Windows
IN, NOTE = 'usual/cache/', 'usual/cache/shared.json'        # names in a tree_of
HOLD = 'import sys, time; held = open(sys.argv[1], "rb"); print(1, flush=True); time.sleep(float(sys.argv[2]))'      # shares reading and writing, not deleting
LEASE = ('import sys, time; sys.path.insert(0, sys.argv[1]); from freevideo_engine.locking import runtime_lock; '
         'held = runtime_lock(sys.argv[2], inherit=False, shared=sys.argv[3] == "shared"); held.__enter__(); print(1, flush=True); time.sleep(600)')


def deep(path):
    """This script's own way to a path of any length."""
    return Path('\\\\?\\' + os.path.abspath(path))


# ---- small weights, laid out as the real ones

def pack(tensors, metadata):
    width, head, data = {'I32': 4, 'F32': 4, 'BF16': 2}, {'__metadata__': metadata}, b''
    for name, (kind, shape, raw) in sorted(tensors.items(), key=lambda item: -width.get(item[1][0], 1)):
        head[name] = dict(dtype=kind, shape=shape, data_offsets=[len(data), len(data) + len(raw)])
        data += raw
    head = json.dumps(head).encode()
    head += b' ' * (-len(head) % 8)
    return struct.pack('<Q', len(head)) + head + data


def make(root):
    """An installation in `root`: the usual model whole, the base and the small files beside it, and the change that makes the
    base from the whole ones. What the catalog says of them."""
    import numpy, torch
    from freevideo_engine import beside_install, weight_delta, weight_own, weight_upgrade
    random, change, rows, under, small = numpy.random.default_rng(7), {}, [], [], []

    def real(count, kind='F32'):
        return kind, [1, count], random.random(count * (4 if kind == 'F32' else 2) // 4, 'f4').tobytes()

    def put(place, data):
        place.parent.mkdir(parents=True, exist_ok=True)
        place.write_bytes(data)
        return dict(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
    for number, file in enumerate(FILES):
        layer, inside = ('transformer_blocks.%d.' % number, 'attn.orig.') if file.startswith('blocks') else ('token_refiner.refiner_blocks.0.', 'attn.')
        before, same, norm = random.integers(-128, 128, (96, 112), 'i1'), real(500), real(64, 'BF16')
        step = (random.random(before.shape) < .04) * random.choice([-1, 1], before.shape) + (random.random(before.shape) < .001) * 9
        step.flat[7], step.flat[1000:1400] = 9, 0       # a change of more than one, and a long way to the next
        after = before + step.astype('i1')              # wraps, as the real change does
        old = {layer + inside + 'to_k.weight_int8': ('I8', [96, 112], before.tobytes()), layer + inside + 'to_k.weight_scale': real(96),
               layer + inside + 'to_q.weight': same, layer + 'norm1.weight': norm, layer + 'attn.linear_attention.alpha.up.weight': real(192, 'BF16')}
        new = {layer + 'attn.to_k.weight_int8': ('I8', [96, 112], after.tobytes()), layer + 'attn.to_k.weight_scale': real(96),
               layer + 'attn.to_q.weight': same, layer + 'norm1.weight': norm}
        change[layer + 'attn.to_k.weight_scale'] = new[layer + 'attn.to_k.weight_scale']
        for part, value in weight_delta.encode(torch.from_numpy(after - before)).items():
            change[layer + 'attn.to_k.weight_int8.' + part] = {'code': 'U8', 'at': 'I32', 'by': 'I8'}[part], list(value.shape), value.numpy().tobytes()
        data = pack(new, dict(d='4', e='5'))
        size = struct.unpack('<Q', data[:8])[0]
        change[weight_upgrade.HEAD + file] = 'U8', [size], data[8:8 + size]
        rows.append(dict(put(root / CACHE / file, pack(old, dict(a='1', b='2', c='3'))), file=file))
        under.append(dict(put(root / 'made/base/cache' / file, data), file='cache/' + file))
        size, digest = weight_own.make(root / CACHE, root / 'made/base/cache', file, root / 'made/small' / file, base_sha256=under[-1]['sha256'])
        small.append(dict(file=file, bytes=size, sha256=digest))
    (root / CACHE / 'manifest.json').write_text(json.dumps(dict(groups=rows)))
    (root / 'change.safetensors').write_bytes(pack(change, dict(format=weight_upgrade.FORMAT)))
    spec = dict(repo='owner/name', revision='a' * 40, since='9.0.0', models=dict(second=dict(cache='cache', packages=dict(
        base=dict(folder='base', files=under), usual=dict(folder='small', files=small, own=dict(whole={row['file']: row['sha256'] for row in rows}))))))
    for package, folder in (('base', 'base'), ('usual', 'small')):
        place = beside_install.place(root, spec, 'second', package)
        place.parent.mkdir(parents=True)
        (root / 'made' / folder).replace(place)
    return spec


# ---- the work, and what has to be there afterwards

def do(work, state, **more):
    from freevideo_engine import shared_weights
    if work == 'collect':
        return shared_weights.collect(state, 'second', 'usual', spec=SPEC, **more)
    return shared_weights.give_back(state / CACHE, **more)


def tree_of(folder):
    """{file: SHA-256}. Not the locks, nor a .tmp: what is left of a note whose writing was ended."""
    folder = deep(folder)
    return {path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in folder.rglob('*') if path.is_file() and path.suffix not in ('.lock', '.tmp')}


def differs(state, right):
    """'' when every file, of the base and the small ones too, is `right` bit for bit, and there is no other."""
    found = {name for name, _ in set(tree_of(state / 'prepared').items()) ^ set(right.items())}
    return 'other than expected: ' + ', '.join(sorted(found)) if found else ''


def goes_on(work, state):
    """'' when the work, called now, ends right. The system may take a moment to let go of what an ended process held."""
    until = time.monotonic() + 10
    while True:
        try:
            do(work, state)
            return differs(state, AFTER[work])
        except Exception as error:
            let_go(error)
            if reason(error) not in ('busy', 'in_use') or time.monotonic() > until:
                return work + ' raised ' + said(error)
        time.sleep(.2)


def let_go(error):
    """The calls an error remembers may still have files open."""
    while error is not None:
        traceback.clear_frames(error.__traceback__)
        error = error.__cause__ or error.__context__


def reason(error):
    return getattr(error, 'reason', None)


def said(error):
    return '%s: %s %s' % (type(error).__name__, error, getattr(error, 'details', ''))


def dated(source, target):
    """A copy with its time, which tells whole files that came back from those that never went, but not read-only."""
    shutil.copyfile(source, target)
    when = os.stat(source)
    os.utime(target, ns=(when.st_atime_ns, when.st_mtime_ns))


def fresh(first, name):
    state = ROOT / name
    shutil.copytree(deep(first), deep(state), ignore=shutil.ignore_patterns('*.lock'), copy_function=dated)
    deep(state / 'machine.json').write_text(json.dumps(dict(cache=str(state / CACHE), python=sys.executable)), encoding='utf-8')
    return state


def lost(state):
    """'' when each weight file is there whole and right, or can be made from the base and the small one: tried on a copy."""
    there = tree_of(state / 'prepared')
    found = ['a wrong %s is in use' % file for file in FILES if there.get(IN + file, WHOLE[IN + file]) != WHOLE[IN + file]]
    found += filter(None, [goes_on('give_back', fresh(state, state.name + ' tried'))])
    return found and 'NOT READABLE, ' + ', '.join(found)


def other(code, *given):
    """Another process that holds something now."""
    process = subprocess.Popen([sys.executable, '-B', '-c', code, *map(str, given)], stdout=subprocess.PIPE)
    if not process.stdout.readline():
        raise RuntimeError('the other process holds nothing')
    return process


def end(process):
    process.kill()              # TerminateProcess
    process.wait()
    process.stdout.read()       # a virtual environment's python.exe has the real one below it: gone when the pipe is


# ---- a process that waits before file operation number `stop`, to be ended there

def child(stop, work, state):
    import torch
    from freevideo_engine import shared_weights, weight_own
    count, real_open, real_sync = 0, io.open, os.fsync

    def step(name):
        nonlocal count
        count += 1
        if count == stop:
            print(name, flush=True)
            time.sleep(600)

    class Torn(io.BufferedWriter):
        writes = 0

        def write(self, data):
            self.writes += 1
            if self.writes != 3:
                return super().write(data)
            data = memoryview(data).cast('B')
            super().write(data[:len(data) // 2])
            self.flush()
            step('half written')
            return super().write(data[len(data) // 2:])

    def seen(event, given):
        if event in ('os.remove', 'os.rename', 'os.rmdir') and str(state) in str(given[0]) \
                or event == 'open' and str(state) in str(given[0]) and set('wa+') & set(str(given[1])):
            step(event)
    io.open = lambda file, mode='r', *more, **named: Torn(io.FileIO(file, mode)) if mode == 'wb' else real_open(file, mode, *more, **named)
    os.fsync = lambda number: (step('flush'), real_sync(number))[1]
    sys.addaudithook(seen)
    do(work, state)
    print('finished', flush=True)


def killed(work, first, places):
    """Ended before each file operation in turn, each time from the start; then done again, and the other way on a copy."""
    bad, names = [], []
    for stop in range(1, 400):
        state = fresh(first, 'killed %s %d' % (work, stop))
        with (state / 'errors.txt').open('wb') as errors:
            process = subprocess.Popen([sys.executable, '-B', __file__, SOURCE, str(stop), work, str(state), json.dumps(SPEC)],
                                       stdout=subprocess.PIPE, stderr=errors)
            limit = threading.Timer(300, process.kill)
            limit.start()
            name = process.stdout.readline().decode().strip()
            limit.cancel()
            end(process)
        if name == 'finished':
            break
        if not name:
            bad.append('stop %d: ended by itself, see %s' % (stop, state / 'errors.txt'))
            break
        names.append(name)
        bad += ['stop %d (%s): %s' % (stop, name, found) for found in
                (lost(state), goes_on('collect', fresh(state, state.name + ' turned')), goes_on(work, state)) if found]
    return (not bad and name == 'finished' and places <= set(names),
            '; '.join(bad[:4]) or 'ended at %d places (%s), %s' % (len(names), ', '.join(sorted(set(names))), 'then finished' if name == 'finished' else 'no end'))


# ---- something in the way

def stops(work, state, why, *, holder=lambda: None, before=None, file='', **more):
    """The work has to stop with the reason `why`. `before`: the files as they have to be then. Afterwards it goes on."""
    holding, error = holder(), None
    try:
        do(work, state, **more)
    except Exception as caught:
        error = caught
        let_go(error)
    found = [error is None and 'went ahead', error and reason(error) != why and 'not said as ' + why,
             error and file and file not in said(error) and 'the file is not named', before is not None and differs(state, before), lost(state)]
    for process in HELD + [holding]:
        if process:
            end(process)
    HELD.clear()
    found = [text for text in [*found, goes_on(work, state)] if text]
    return not found, '; '.join(found + [said(error) if error else ''])


def held_whole():
    """The last whole file is held: the others are gone by then."""
    state, last = fresh(FIRST, 'held whole'), FILES[-1]
    right = dict(AFTER['collect'], **{IN + last: WHOLE[IN + last]})
    return stops('collect', state, 'in_use', holder=lambda: other(HOLD, state / CACHE / last, 600), before=right, file=last)


def at_the_end(*held):
    """A progress that lets another process hold a file when all is made, before the first one is put in its place: once, for
    the same is said again with each file that is put there."""
    return lambda done, total: done == total and not HELD and HELD.append(other(HOLD, *held))


def held_back(name, place, seconds):
    state = fresh(FOLDED, name)
    progress = at_the_end(state / CACHE / place, seconds)
    if seconds > 60:
        return stops('give_back', state, 'in_use', file=Path(place).name, progress=progress)
    began = time.monotonic()
    try:
        do('give_back', state, progress=progress)
        found = differs(state, WHOLE) or (time.monotonic() - began < 1 and 'cannot tell: it did not wait')
    except Exception as error:
        let_go(error)
        found = said(error)
    for process in HELD:
        end(process)
    later = '' if not HELD else lost(state) or goes_on('give_back', state)
    met = bool(HELD)
    HELD.clear()
    return met and not found and not later, '; '.join(filter(None, (not met and 'cannot tell: nothing was held', found, later and 'and later ' + later))) or 'waited, all right'


def leased(work, lease, kind='alone', late=False):
    """`late`: taken when all is read, before the first file goes."""
    first = FIRST if work == 'collect' else FOLDED
    state = fresh(first, ' '.join(('lease', work, Path(lease).stem, kind, 'late' * late)).strip())
    take = lambda: other(LEASE, SOURCE, state / lease, kind)
    before = tree_of(state / 'prepared')
    if late:
        return stops(work, state, 'busy', before=before, let_go=lambda: HELD.append(take()))
    return stops(work, state, 'busy', before=before, holder=take)


def linked():
    state = fresh(FIRST, 'linked')
    os.link(state / CACHE / FILES[1], state / 'another name')
    found = []
    try:
        do('collect', state)
        found.append('went ahead')
    except Exception as error:
        found += [reason(error) != 'linked' and said(error)]
    found += [differs(state, WHOLE), hashlib.sha256((state / 'another name').read_bytes()).hexdigest() != WHOLE[IN + FILES[1]] and 'the other name changed']
    return not any(found), '; '.join(filter(None, found)) or 'refused as linked, nothing changed'


def lent():
    """Another installation is set to use the model in this one's folder, which it writes in other letters."""
    from freevideo_engine import shared_weights
    state, another = fresh(FIRST, 'lent'), ROOT / 'Another installation'
    another.mkdir()
    cache = str(state / CACHE)
    deep(another / 'machine.json').write_text(json.dumps(dict(cache=cache.upper() if os.name == 'nt' else cache)), encoding='utf-8')
    shared_weights.say_used(another)
    notes = [name for name in tree_of(state / 'prepared') if 'used-by' in name]
    found = [len(notes) != 1 and 'cannot tell: %d notes' % len(notes)]
    try:
        do('collect', state)
        found.append('went ahead')
    except Exception as error:
        let_go(error)
        found.append(reason(error) != 'lent' and said(error))
    for name in notes:
        os.remove(deep(state / 'prepared' / name))      # it uses its own now
    found += [differs(state, WHOLE), goes_on('collect', state)]
    return not any(found), '; '.join(filter(None, found)) or 'refused as lent, nothing changed; went once it was not'


def came_back():
    """An earlier version downloaded a whole file again."""
    state, file = fresh(FOLDED, 'came back'), FILES[1]
    shutil.copyfile(deep(FIRST / CACHE / file), deep(state / CACHE / file))
    before, found = tree_of(state / 'prepared'), []
    try:
        do('collect', state)
        found.append('went ahead')
    except Exception as error:
        let_go(error)
        found += [reason(error) != 'came_back' and said(error), Path(file).name not in said(error) and 'the file is not named']
    found += [differs(state, before), goes_on('give_back', state)]
    return not any(found), '; '.join(filter(None, found)) or 'stays, and is named; the way back makes the others'


def read_only(work, first):
    """Every file of the models, as after copying them from a read-only place."""
    state, error = fresh(first, 'read-only ' + work), None
    files = [path for path in (state / 'prepared').rglob('*') if path.is_file()]
    for path in files:
        os.chmod(path, stat.S_IREAD)
    try:
        do(work, state)
    except Exception as caught:
        error = caught
        let_go(error)
    found = [lost(state)] + ([reason(error) is None and 'not said as a Stopped', not getattr(error, 'details', {}).get('file') and 'the file is not named']
                             if error else [differs(state, AFTER[work])])
    for path in files:
        if path.exists():
            os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    found = [text for text in [*found, goes_on(work, state)] if text]
    return not found, '; '.join(found + [said(error) if error else 'done'])


# ---- the drive

def room():
    from freevideo_engine import beside_install
    need, asked = sum((FIRST / CACHE / file).stat().st_size for file in FILES) + beside_install.SMALL_RESERVE, []

    def drive(free):
        usage = collections.namedtuple('usage', 'total used free')(10**12, 10**12 - free, free)
        return mock.patch('shutil.disk_usage', lambda path: asked.append(path) or usage)
    state = fresh(FOLDED, 'room')
    before, found = tree_of(state / 'prepared'), []
    for free in (0, need - 1):
        try:
            with drive(free):
                do('give_back', state)
            found.append('went ahead with %d free' % free)
        except Exception as error:
            let_go(error)
            found += [reason(error) != 'disk_space' and said(error), differs(state, before), (state / CACHE / 'whole.part').exists() and 'whole.part is left']
    with drive(need):
        found.append(goes_on('give_back', state))
    found.append(not asked and 'never asked for the free space')
    return not any(found), '; '.join(filter(None, found)) or 'refused below %d bytes, went at that' % need


def fills_up(work, first):
    """The drive says it is full at each flush in turn."""
    bad, real = [], os.fsync
    for stop in range(1, 200):
        state, count = fresh(first, 'full %s %d' % (work, stop)), 0
        before = tree_of(state / 'prepared')

        def full(number):
            nonlocal count
            count += 1
            if count == stop:
                raise OSError(errno.ENOSPC, 'No space left on device')
            real(number)
        try:
            with mock.patch('os.fsync', full):
                do(work, state)
            if count >= stop:
                bad.append('flush %d: went on as if nothing had happened' % stop)
            break
        except Exception as error:
            let_go(error)
            begun = any((state / CACHE / file).exists() for file in FILES) and work == 'give_back'      # from there it only goes forward
            bad += ['flush %d: %s' % (stop, text) for text in (
                errno.ENOSPC != getattr(error, 'errno', 0) and reason(error) not in ('disk_space', 'unreachable') and said(error),
                not begun and differs(state, before) and differs(state, dict(before, **{NOTE: note})), lost(state), goes_on(work, state)) if text]
    return not bad and stop > 1, '; '.join(bad[:4]) or 'full at %d places' % (stop - 1)


# ---- there and back, and where

def round_trip(state):
    for turn, work in enumerate(('collect', 'collect', 'give_back', 'give_back', 'collect', 'give_back')):
        if found := goes_on(work, state):
            return False, 'step %d: %s' % (turn + 1, found)
    return True, 'all right'


def upgrade(state):
    from freevideo_engine import weight_upgrade
    out, rows = state / 'new/cache', [dict(row, file=row['file'][len('cache/'):]) for row in SPEC['models']['second']['packages']['base']['files']]
    weight_upgrade.upgrade(state / CACHE, state / 'change.safetensors', rows, out)
    found = tree_of(out) != {row['file']: row['sha256'] for row in rows}
    return not found, 'other files than expected' if found else 'all right'


def far_down(work, name):
    """As on most computers: this process takes no path of more than 260 characters that is not written \\\\?\\."""
    state = fresh(FIRST, '/'.join([name + ' 很长 的 文件夹 ' + 'x' * 60] * 4))
    ntdll = ctypes.WinDLL('ntdll')
    ntdll.RtlGetCurrentPeb.restype = ctypes.c_void_p
    ctypes.c_ubyte.from_address(ntdll.RtlGetCurrentPeb() + 3).value &= 0x7f        # IsLongPathAwareProcess
    try:
        os.mkdir(state / 'probe')
        return False, 'cannot tell: this process still takes long paths'
    except OSError:
        return work(state)


def way_back():
    """As the launcher goes back to an earlier version: by a process of its own, and nothing goes until that version is open."""
    from freevideo_engine import shared_weights
    state, found = fresh(FOLDED, 'way back'), []
    back = lambda **more: shared_weights.before_going_back(state, '8.0.0', source=Path(SOURCE), spec=SPEC, **more)
    try:
        back(cancelled=lambda: True)
        found.append('went ahead though cancelled')
    except Exception as error:
        let_go(error)
        found += [reason(error) != 'cancelled' and said(error), lost(state)]
    with back():
        found.append(differs(state, WHOLE))
        try:
            do('collect', state)
            found.append('files went while the earlier version opens')
        except Exception as error:
            let_go(error)
            found += [reason(error) != 'busy' and said(error), differs(state, WHOLE)]
    found.append(goes_on('collect', state))
    return not any(found), '; '.join(filter(None, found)) or 'all right'


def check(name, expected, work, *given, **named):
    global BAD, TOLD

    def late():
        """It hangs: said by name, and where, instead of nothing until the whole job is ended."""
        print('BAD  %s\n      expected: %s\n      found:    no end in %d s, it stands at:' % (name, expected, LIMIT), flush=True)
        for number, frame in sys._current_frames().items():
            print(''.join(traceback.format_stack(frame)) if number == threading.main_thread().ident else '', end='', flush=True)
        print('VERDICT: FAIL', flush=True)
        os._exit(1)
    limit = threading.Timer(LIMIT, late)
    limit.daemon = True
    limit.start()
    try:
        ok, found = work(*given, **named)
    except Exception as error:
        ok, found = False, 'raised ' + said(error)
    limit.cancel()
    BAD, TOLD = BAD + (not ok), TOLD + 1
    print('%s  %s\n      expected: %s\n      found:    %s' % ('OK ' if ok else 'BAD', name, expected, found.replace('\n', ' ')), flush=True)


def verdict():
    said = 'FAIL' if BAD else 'PASS' if TOLD == CHECKS else 'CANNOT TELL (%d of %d checks were made)' % (TOLD, CHECKS)
    print('VERDICT:', said, flush=True)
    sys.exit(said != 'PASS')


if __name__ == '__main__':
    if os.name != 'nt' or len(sys.argv) < 2:
        print('BAD  needs Windows, and the folder that has freevideo_engine\nVERDICT: CANNOT TELL')
        sys.exit(1)
    SOURCE, BAD, TOLD, HELD, sys.dont_write_bytecode = os.path.abspath(sys.argv[1]), 0, 0, [], True
    sys.path.insert(0, SOURCE)
    os.environ.pop('FREEVIDEO_LOCK_PATH', None)
    if len(sys.argv) > 2:
        SPEC = json.loads(sys.argv[5])
        child(int(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
        sys.exit()
    try:
        sys.stdout.reconfigure(encoding='utf-8')
        ROOT = Path(tempfile.mkdtemp(prefix='shared-weights-'))
        os.environ['FREEVIDEO_HOME'] = str(ROOT / 'home')       # nothing of an installation here is touched
        print('Files stay in', ROOT, flush=True)
        FIRST = ROOT / 'first'
        SPEC = make(FIRST)
        WHOLE = tree_of(FIRST / 'prepared')
        FOLDED = fresh(FIRST, 'folded')
        freed = do('collect', FOLDED)
        note = tree_of(FOLDED / 'prepared').get(NOTE)
        AFTER = dict(give_back=WHOLE, collect=dict({name: value for name, value in WHOLE.items() if name not in [IN + file for file in FILES]}, **{NOTE: note}))
        if found := differs(FOLDED, AFTER['collect']) or freed != sum((FIRST / CACHE / file).stat().st_size for file in FILES) and 'freed %s bytes' % freed:
            BAD = 1
            print('BAD  the plain way: ' + found)
            verdict()

        whole = 'at every stop each weight file whole or to be made from base and small file; done again, or the other way, all bit for bit right'
        check('ended by TerminateProcess while whole files go', whole, killed, 'collect', FIRST, {'open', 'flush', 'os.rename', 'os.remove'})
        check('ended by TerminateProcess while they come back', whole, killed, 'give_back', FOLDED, {'open', 'half written', 'flush', 'os.rename', 'os.remove'})

        check('a whole file is held while they go', 'in_use, naming it; those before it are gone; goes on once it is free', held_whole)
        check('a file made again is held for a moment', 'waits, then right', held_back, 'held a moment', 'whole.part/' + FILES[1], 1.5)
        check('a file made again is held on and on', 'in_use, naming it; nothing lost; goes on once it is free', held_back, 'held on', 'whole.part/' + FILES[1], 600)
        check('shared.json is held for a moment at the end', 'waits, then right', held_back, 'note a moment', 'shared.json', 2.5)

        busy = 'busy, and no file changed; goes on afterwards'
        for lease, kind, what in (('engine.lock', 'shared', 'a video'), ('engine.lock', 'alone', 'the whole machine'), ('setup.lock', 'alone', 'a setup'),
                                  ('launcher/host-setup.lock', 'alone', 'the launcher\'s setup'), ('launcher/whole-weights.lock', 'alone', 'a way back'),
                                  (CACHE + '/shared-weights.lock', 'alone', 'the other of the two')):
            check('files go, %s holds %s' % (what, lease), busy, leased, 'collect', lease, kind)
        check('files go, a video begins when all is read', busy, leased, 'collect', 'engine.lock', 'shared', late=True)
        check('files come back, the other of the two is at work', busy, leased, 'give_back', CACHE + '/shared-weights.lock')

        check('too little room for the way back', 'disk_space with one byte less than the whole size and the reserve, all as before; goes with that byte', room)
        for work, first in (('collect', FIRST), ('give_back', FOLDED)):
            check('the drive fills up meanwhile: ' + work, 'says so; as before, or forward once files are put in place; goes on later', fills_up, work, first)

        check('hard-linked whole files', 'refused as linked, nothing changed under either name', linked)
        check('another installation uses the model here', 'lent, nothing changed; goes once it does not', lent)
        check('a whole file was downloaded again', 'came_back, naming it, nothing changed; the way back still ends right', came_back)
        for work, first in (('collect', FIRST), ('give_back', FOLDED)):
            check('every file is read-only: ' + work, 'done, or a Stopped that names the file, nothing lost, and goes on once it is not', read_only, work, first)
        check('the launcher\'s way back', 'cancelled: nothing lost; else whole files, and none goes until the earlier version is open', way_back)

        check('Chinese letters and spaces', 'there and back twice, bit for bit', round_trip, fresh(FIRST, '模型 文件夹 一份'))
        check('a path of more than 260 characters', 'the same', far_down, round_trip, 'a')
        check('the base made from the whole files, in such a path', 'bit for bit the published files', far_down, upgrade, 'b')

        print('%d BAD of %d; files stay in %s' % (BAD, TOLD, ROOT))
    except Exception:        # SystemExit goes on
        traceback.print_exc(file=sys.stdout)
    verdict()
