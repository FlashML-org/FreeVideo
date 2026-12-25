"""FreeVideo.exe itself takes a small update, goes back by itself, and works; then every way to open it, twice (Windows).

    python self_back_check.py <case> <new work folder> <earlier> [<newer>]

earlier, newer: folders as for back_check.py (`describe` makes the one of a package that is not published). A small update keeps the
one-file program and brings only its source, so going back starts the very file that runs. Started with that process's _PYI_
variables it takes over the folder that one unpacked, and the folder is deleted when that one ends. Here the program that runs is the
packaged one, not an ordinary Python: nothing else has these variables.

  small    earlier was installed by hand, newer came to it as a small update. The way back starts update_rollback._start. Where newer
           is offered as a whole package only (another runtime), its own next version, as in `package`, but installed by hand.
  package  newer came to earlier as a whole package, and its next version, the same source under a later number, as a small update.
           The way back starts launcher_update.launch_download.
  before   the control: earlier with its own next version, so earlier's own code goes back.
  real     earlier, the official file with nothing changed, fetches newer from the real addresses by itself and asks first, as it does the
           first time; "Restart & update" is pressed in its window, as a person does, and newer goes back.

An update that is not released yet has no release signature, and FreeVideo.exe takes no other. So in all but `real` the small update is
made and signed here, and one constant in a copy of FreeVideo.exe, the public key, is the one of this check; every other byte is as packaged,
also those of the program's start, which decide what this is about. The update is put in place by the code of the version that takes
it, not fetched. Everything after that is done by the running FreeVideo.exe.

Going back is asked for as the window of an older version does ("go back" there): updates/go-back.json, which the running launcher
reads each second and answers with change_version('back', revision), what the key on the version page calls too, without the revision.

What must hold: the version gone back to opens, from files it unpacked itself, all of them still there after the earlier process ended and
30 more seconds; its window shows other pages when they are clicked; FreeVideo is open again and answers. Then the downloaded file, the
desktop icon and the Start menu open that version, twice each, with their files whole.

A version whose code has no PYINSTALLER_RESET_ENVIRONMENT there cannot pass `before` or `real`: those two then only say what happened, and
whether the fault was seen, and the last line is DONE. Otherwise the last line is VERDICT: PASS, FAIL, NOT PRESSED (real: the key of the offered version was not
found), NOT CLOSED (an earlier launcher still ran) or CANNOT TELL; 0 for PASS or DONE."""
import json
import os
from http.client import HTTPException
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
import urllib.request
import zlib

import back_check
from back_check import AUTO, FROZEN, OPENS, CannotTell, NotClosed, Version, name_of, sha, take
import clicks
from clicks import Person, Red, new_folder, throwaway

HERE = Path(__file__).resolve().parent
RESET = 'PYINSTALLER_RESET_ENVIRONMENT'
KEYS = 'freevideo_update_keys'
UNPACKED = re.compile(r'[\\/](_MEI[^\\/]+)(?=[\\/]|$)')
LATEST = 'https://github.com/FlashML-org/FreeVideo/releases/latest/download/update-windows.json'
ADDRESSES = ('/', '/freevideo/service', '/freevideo/capabilities', '/api/freevideo/library')
PAGES = 'Models,Terminal,Launch'      # the entries on the left, by the words they have in English

# Puts a signed small update in place, by the code of the version that takes it; `public` is the key its program trusts here.
GROW = '''import json, os, sys; from pathlib import Path
bundle, launcher, home, public, made, update = sys.argv[1:7]
sys.path.insert(0, str(Path(bundle) / 'engine-source'))
import freevideo_update_keys as keys
keys.ED25519_PUBLIC_KEY, keys.ED25519_RELEASE_KEY_ENABLED = bytes.fromhex(public), True
import freevideo_source_bootstrap as source
sys.frozen, sys._MEIPASS, sys.executable = True, bundle, launcher
from freevideo_engine import launcher_update as u, source_update
base, files = source.bundle_context()
made = Path(made)
value = source.read_manifest(made)
new = u.manifest(json.loads(Path(update).read_text(encoding='utf-8')))
if not source_update.same_build(value['build'], new): sys.exit('the small update belongs to another version')
folder = source.prepare(value, base, files, files, made.with_name(value['delta']['name']), home, base)
source.atomic_json(source_update.pending_path(home, new), {'overlay': folder.name, 'identity': value['identity']})
class Started:
    pid = 0
    def poll(self): return None
u.launch_download(new, home, popen=lambda *a, **k: Started())
print(json.dumps(folder.name))'''
WHERE = FROZEN + '''
from freevideo_engine.launcher_settings import Store
print(json.dumps(Store(home).read()['installation']['url']))'''


# --- the packages ------------------------------------------------------------------------------------------------------------------

def trusting(exe, copy):
    """`copy`: this launcher, trusting a key made here. Returns the key's seed. The module with the release key is a packed entry of the
    program; the new one is written into its place, with the length and the place of every other byte as they were."""
    from PyInstaller.archive.readers import CArchiveReader
    import freevideo_ed25519
    archive = CArchiveReader(str(exe))
    packed = [name for name, row in archive.toc.items() if row[4] == 'z']
    if len(packed) != 1 or archive.toc[packed[0]][3]:
        raise CannotTell('the modules of %s are not packed as known here: %s' % (exe, packed))
    modules = archive.open_embedded_archive(packed[0])
    _, offset, length = modules.toc[KEYS]
    code = modules.extract(KEYS, raw=True)
    own = [text for text in set(re.findall(rb'[0-9a-f]{64}', code)) if not text.startswith(b'd75a980182b10ab7')]      # the other is RFC 8032's
    if len(own) != 1 or code.count(own[0]) != 1:
        raise CannotTell('the release key is not found in %s: %d' % (exe, len(own)))
    for _ in range(300):
        seed = os.urandom(32)
        text = zlib.compress(code.replace(own[0], freevideo_ed25519.public_key(seed).hex().encode()), 9)
        if len(text) <= length:       # what follows the end of the packed text is not read
            break
    else:
        raise CannotTell('no key fits into the place of the release key')
    shutil.copyfile(exe, copy)
    with open(copy, 'r+b') as stream:
        stream.seek(modules._start_offset + offset)
        stream.write(text.ljust(length, b'\0'))
    again = CArchiveReader(str(copy)).open_embedded_archive(packed[0])
    names = [name for name in again.toc if modules.extract(name, raw=True) != again.extract(name, raw=True)]
    if names != [KEYS] or os.path.getsize(copy) != os.path.getsize(exe):
        raise CannotTell('more than the key has changed: %s' % names[:5])
    return seed


def with_key(folder, work):
    """The version of `folder` in a program that trusts this check's key, described as a published one."""
    original = json.loads((folder / back_check.UPDATE).read_text(encoding='utf-8'))
    if sha(folder / back_check.LAUNCHER) != original['asset']['sha256']:
        raise CannotTell('%s is not the launcher its update file names' % folder)
    here = work / 'packages' / original['product_version']
    here.mkdir(parents=True)
    seed = trusting(folder / back_check.LAUNCHER, here / back_check.LAUNCHER)
    original['asset'] = dict(original['asset'], sha256=sha(here / back_check.LAUNCHER))
    original['asset'].pop('url', None)
    (here / back_check.UPDATE).write_text(json.dumps(original), encoding='utf-8')
    version = Version(here, work)
    version.seed = seed
    return version


def manifest_of(version):
    import freevideo_source_bootstrap as source
    return source.read_manifest(version.bundle / 'source-base.json')


def next_of(version, work):
    """The version after this one: the same source, but for the file that says which version it is."""
    import freevideo_source_bootstrap as source
    tree = work / 'next-source'
    shutil.copytree(version.bundle / 'engine-source', tree)
    value = manifest_of(version)
    major, minor, patch = map(int, version.name.split('.'))
    number, built = '%d.%d.%d' % (major, minor, patch + 1), value['build']['built_at'] + 1
    stamp = tree / 'freevideo_engine/build-identity.json'
    text = json.loads(stamp.read_text(encoding='utf-8'))
    if text.get('built_at') != value['build']['built_at']:
        raise CannotTell('the source of %s does not say when it was built: %s' % (version.name, text))
    stamp.write_text(json.dumps(dict(text, product_version=number, built_at=built)), encoding='utf-8')
    value = {key: row for key, row in value.items() if key not in ('delta', 'signature')}
    value['build'] = dict(value['build'], product_version=number, revision='0' * 39 + '1', built_at=built)
    value['files'] = dict(value['files'], **{'freevideo_engine/build-identity.json': dict(bytes=stamp.stat().st_size, sha256=sha(stamp))})
    value['identity'] = source.source_identity(value)
    # Its package is never fetched, so it only has to be one that is not here.
    update = dict(json.loads(version.update.read_text(encoding='utf-8')), product_version=number, revision='0' * 39 + '1', built_at=built,
                  asset=dict(id=1, bytes=1000, sha256='0' * 64))
    path = work / 'next-update.json'
    path.write_text(json.dumps(update), encoding='utf-8')
    return SimpleNamespace(name=number, revision=update['revision'], update=path), tree, value


def small_update(base, tree, value, work):
    """From `base` to the source `tree`, made as a release makes it and signed with the key that base trusts here."""
    import build_source_delta
    import sign_update_manifest
    made = build_source_delta.generate(manifest_of(base), tree, value, work / 'small')
    key = work / 'key'
    key.write_bytes(base.seed)
    sign_update_manifest.sign_manifest(made, key)
    key.unlink()
    delta = json.loads(made.read_text(encoding='utf-8'))['delta']
    print('the small update: %.2f MB, %d files changed, %d gone' % (delta['bytes'] / 1e6, len(delta['files']), len(delta['deleted'])), flush=True)
    return made


def fits(base, value):
    """Whether this version can come to `base` as a small update at all: the same runtime, and its launcher in the source."""
    import freevideo_source_bootstrap as source
    return value['gui'] and source.compatible(value, manifest_of(base))


def resets(folder):
    """Whether the code that goes back tells the program it starts to unpack its own files."""
    code = Path(folder) / 'freevideo_engine'
    return all(RESET in part for part in (
        (code / 'update_rollback.py').read_text(encoding='utf-8').partition('\ndef _start(')[2].partition('\ndef ')[0],
        (code / 'launcher_update.py').read_text(encoding='utf-8').partition('\ndef launch_download(')[2].partition('\ndef ')[0]))


class NotPressed(CannotTell):
    """The key that takes the offered version was not there, or belongs to another version: what comes after it was not tried."""


# --- the computer ------------------------------------------------------------------------------------------------------------------

def files_in(folder):
    return {str(path.relative_to(folder)) for path in Path(folder).rglob('*') if path.is_file()}


class Watcher(Person):
    def launchers(self):
        """As back_check's and clicks', and those a small update started: they are given the launcher folder in Windows' long form."""
        import psutil
        rows, mine = [], {os.getpid(), *(process.pid for process in psutil.Process().parents())}
        for process in psutil.process_iter():
            try:
                if process.pid not in mine and back_check.plain(process.environ().get('FREEVIDEO_LAUNCHER_HOME', '')) == back_check.plain(self.home):
                    self.recorded.setdefault((process.pid, process.create_time()), process.exe())
                    rows.append(process)
            except (psutil.Error, OSError):
                pass
        return rows

    def table(self):
        """Every process of FreeVideo.exe here: when it began, and the folders with unpacked files it was told of and has loaded from."""
        import psutil
        rows = {}
        for process in self.launchers():
            try:
                path = process.exe()
                if not Path(path).name.lower().startswith('freevideo'):
                    continue
                around = process.environ()
                told = UNPACKED.search(around.get('_PYI_APPLICATION_HOME_DIR', '') + os.sep)
                try:
                    loaded = sorted({found[1] for row in process.memory_maps() for found in [UNPACKED.search(row.path)] if found})
                except (psutil.Error, OSError):
                    loaded = []
                rows[process.pid, process.create_time()] = dict(exe=path, parent=process.ppid(), told=told and told[1], loaded=loaded,
                                                                level=around.get('_PYI_PARENT_PROCESS_LEVEL'))
            except (psutil.Error, OSError):
                pass
        return rows

    def show(self, words, rows):
        print('   ' + words, *('\n      process %d of %d, level %s, told %s, loaded from %s, %s' % (
            pid, row['parent'], row['level'], row['told'], row['loaded'], row['exe'].replace(str(self.work), '...')) for (pid, _), row in rows.items()), flush=True)

    def unpacked(self, rows):
        """The folders these processes use."""
        return {name for row in rows.values() for name in [row['told'], *row['loaded']] if name}

    def whole(self, how, rows):
        """Every file of the program is in the folder it uses: those a first start of the same program had."""
        used = self.unpacked(rows)
        missing = {name: sorted(self.first - files_in(self.work / 'Temp' / name)) for name in used}
        return self.check('%s: all its %d unpacked files are there' % (how, len(self.first)), len(used) == 1 and not any(missing.values()),
                          '; '.join('%s: %d missing, such as %s' % (name, len(gone), gone[:3]) for name, gone in missing.items()) or 'no folder is known')

    def window(self, how, rows, press=''):
        """The launcher's window, and `press` clicked in it one after the other; each must change what is shown."""
        self.step += 1
        out, picture = self.logs / ('window %02d.json' % self.step), self.screens / ('%02d %s.png' % (self.step, how))
        env = {key: value for key, value in os.environ.items() if key.upper() not in ('PSMODULEPATH', 'FREEVIDEO_LAUNCHER_HOME')}
        program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(HERE / 'window.ps1'),
                                   '-Ids', ','.join(str(pid) for pid, _ in rows) or '0', '-Has', PAGES, '-Press', press, '-Picture', str(picture), '-Result', str(out),
                                   '-Seconds', '60'], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=180)
            row = json.loads(out.read_text(encoding='utf-8'))
            good = done.returncode == 0 and row.get('done') is True
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            row, good = 'window.ps1 left no answer: %s' % error, False
        return self.check('%s: its window is there%s' % (how, ', and shows %s when they are clicked' % press.replace(',', ', ') if press else ''), good, row)

    def offered(self, how, version, look=False, seconds=420):
        """The window of `version` offers a downloaded one: the key is found, and pressed unless this only looks."""
        self.step += 1
        out, picture = self.logs / ('offer %02d.json' % self.step), self.screens / ('%02d %s.png' % (self.step, how))
        env = {key: value for key, value in os.environ.items() if key.upper() not in ('PSMODULEPATH', 'FREEVIDEO_LAUNCHER_HOME')}
        program = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            done = subprocess.run([str(program), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(HERE / 'restart.ps1'), '-Exe', str(version.runs),
                                   '-Key', 'Restart & update', '-Beside', 'Later', '-Picture', str(picture), '-Result', str(out), '-Seconds', str(seconds), *(['-Look'] if look else [])],
                                  env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=seconds + 120)
            row = json.loads(out.read_text(encoding='utf-8'))
            good = done.returncode == 0 and row.get('done') is True
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            row, good = 'restart.ps1 left no answer: %s' % error, False
        if not good:
            raise NotPressed('%s: %s' % (how, row))
        print('   %s: after %s s, %s' % (how, row.get('waited'), 'in the panel' if row.get('panel') else 'on the page'), flush=True)
        return row

    # --- FreeVideo itself ---

    def url(self, version):
        done = self.code(version, WHERE)
        if done.returncode:
            raise CannotTell('the address of FreeVideo was not read: ' + done.stderr[-800:])
        return json.loads(done.stdout.splitlines()[-1]).rstrip('/')

    def answers(self, url):
        """Which addresses of FreeVideo are answered, and the files its page names."""
        open_ = urllib.request.build_opener(urllib.request.ProxyHandler({})).open
        good, more = [], []
        for path in ADDRESSES:
            try:
                with open_(url + path, timeout=20) as reply:
                    text = reply.read()
                    if reply.status == 200 and text:
                        good.append(path)
                        more = re.findall(r'(?:src|href)="(?:\./|/)?([^":?#]+\.(?:js|css))', text.decode('utf-8', 'replace')) if path == '/' else more
            except (OSError, ValueError, HTTPException):
                pass
        for name in more[:6]:
            try:
                with open_(url + '/' + name, timeout=20) as reply:
                    good += ['a file of the page'] if reply.status == 200 and reply.read(1) else []
            except (OSError, ValueError, HTTPException):
                pass
        return sorted(good)


def until(seconds, good, every=.5):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        found = good()
        if found:
            return found
        time.sleep(every)
    return good()


def remember_files(person, version, file):
    """What the program unpacks at an ordinary start."""
    person.click(file)
    person.runs('%s, opened once more' % version.name, version, file)
    rows = person.table()
    used = person.unpacked(rows)
    if len(used) != 1:
        person.show('processes', rows)
        raise CannotTell('one start of the program should use one folder of unpacked files: %s' % used)
    person.first = files_in(person.work / 'Temp' / used.pop())
    if len(person.first) < 100:
        raise CannotTell('only %d unpacked files were found' % len(person.first))
    person.close()


def back(person, versions, base, newer, file, way):
    """newer runs from `file` with FreeVideo open, is asked to go back, and does it itself."""
    updates = person.home / 'updates'
    person.click(file)
    person.runs('after the small update', newer, file)      # the engine is bound to this version now
    person.close()
    url = person.url(base)
    # The note a launcher leaves for the one it starts (launcher_update.leave_start_note): FreeVideo is opened without a click.
    (person.home / 'relaunch.json').write_text(json.dumps(dict(reason='version-switch', at=time.time(), pid=0)), encoding='utf-8')
    person.click(file)
    person.runs('before going back', newer, file)
    if not until(240, lambda: '/' in person.answers(url), 3):
        person.picture('FreeVideo did not open')
        raise CannotTell('FreeVideo did not open at %s before going back' % url)
    time.sleep(10)
    had, earlier = person.answers(url), person.table()
    person.show('before', earlier)
    old = person.unpacked(earlier)
    if len(old) != 1:
        raise CannotTell('the launcher should use one folder of unpacked files: %s' % old)
    print('   FreeVideo answers', had, flush=True)

    noted, seen, wish = person.noted_at(), {}, updates / 'go-back.json'

    def ask():
        # In place at once: it is read each second.
        stage = updates / 'go-back.new'
        stage.write_text(json.dumps(dict(revision=base.revision, at=time.time())), encoding='utf-8')
        os.replace(stage, wish)
    ask()
    began = asked = time.monotonic()
    tries, opened = 1, False
    while time.monotonic() - began < OPENS:
        now = person.table()
        seen.update({key: row for key, row in now.items() if key not in earlier})
        opened = person.noted_at() > noted and person.ledger().get('last') == base.revision
        if opened or not now and seen:
            break
        if not seen and tries < 4 and time.monotonic() - asked > 45:      # refused while something was still under way: that wish is gone
            ask()
            asked, tries = time.monotonic(), tries + 1
        time.sleep(.3)
    print('   asked %d times, %d s' % (tries, time.monotonic() - began), flush=True)
    person.show('opened by it', seen)
    try:
        receipt = json.loads((updates / 'active.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        receipt = {}
    went = 'launch_download' if receipt.get('approved') is True else '_start'
    if not seen and not wish.exists() and set(person.table()) & set(earlier):
        person.picture('did not go back')
        raise CannotTell('%s read the wish and opened nothing: look at the picture' % newer.name)
    print('   it went by', went, flush=True)
    if receipt.get('rollback') is not True or went != way:
        raise CannotTell('it should have gone by %s: %s' % (way, {key: receipt.get(key) for key in ('approved', 'rollback', 'opened')}))
    how = 'gone back to ' + base.name
    person.check('%s opens by itself' % base.name, opened, 'last ran', name_of(versions, person.ledger().get('last')))
    left = lambda: {key: row for key, row in person.table().items() if key in earlier}
    ended = until(90, lambda: not left())
    person.check('%s has ended' % newer.name, ended, 'still there: %s' % list(left()))
    time.sleep(30)
    after = {key: row for key, row in person.table().items() if key not in earlier}
    person.show('30 s later', after)
    used = person.unpacked(after) or person.unpacked(seen)
    own = person.check('%s: it unpacked its own files' % how, bool(used) and not used & old, 'it uses %s, and the one before it %s' % (used, old))
    print('   NOTE the folder of the one before is %s' % ('still there' if any((person.work / 'Temp' / name).exists() for name in old) else 'gone, as it should be'), flush=True)
    whole = person.whole(how, after)
    person.window(how, after, PAGES)
    again = until(120, lambda: set(had) <= set(person.answers(url)), 3)
    person.check('%s: FreeVideo is open again and answers as before' % how, again, 'before %s, now %s' % (had, person.answers(url)))
    person.check('%s: it still runs' % how, bool(after) and set(after) <= set(person.table()), 'before %s, now %s' % (list(after), list(person.table())))
    person.picture(how + ', in the end')
    person.close()
    return not (opened and own and whole)


def afterwards(person, versions, base):
    ways = [('the downloaded file', person.runs_first)] + [(Path(path).parent.name, path) for path in person.icons]
    for again in ('', ', once more'):
        for name, path in ways:
            how = 'afterwards ' + name + again
            person.click(path)
            opened = until(OPENS, lambda: person.noted_at() > person.noted)
            time.sleep(10)              # it may still hand over to another one
            until(30, lambda: len(person.unpacked(person.table())) == 1)
            last, rows = person.ledger().get('last'), person.table()
            person.check('%s opens %s' % (how, base.name), opened and last == base.revision, 'it opened', name_of(versions, last) if opened else 'nothing')
            person.whole(how, rows)
            person.window(how, rows)
            person.close()


# --- the cases ---------------------------------------------------------------------------------------------------------------------

def made_here(case, person, work, folders, versions):
    """The versions of all cases but `real`, and their small update in place. Returns the base, the newer one and the newer source."""
    first = with_key(folders[0], work)
    new = with_key(folders[1], work) if len(folders) == 2 else None
    if case == 'small' and not fits(first, manifest_of(new)):
        print('NOTE %s is no small update for %s (another runtime): it is installed by hand, and its own next version comes to it' % (new.name, first.name), flush=True)
        first, new = new, None
    versions += [version for version in (first, new) if version]
    person.install(first, person.download(first, 'FreeVideo.exe'))
    person.runs_first, base = first.runs, first
    if case == 'package':
        take(person, first, new)
        person.click(first.runs)
        person.runs('after the update to %s' % new.name, new, new.runs)
        person.close()
        base = new
    if case == 'small' and new:
        newer, tree, value = SimpleNamespace(name=new.name, revision=new.revision, update=new.update), new.bundle / 'engine-source', manifest_of(new)
    else:
        newer, tree, value = next_of(base, work)
    remember_files(person, base, base.runs)
    made = small_update(base, tree, value, work)
    done = person.code(base, GROW, public(base.seed), made, newer.update)
    if done.returncode:
        raise CannotTell('the small update was not put in place: ' + done.stderr[-1500:])
    newer.sha, newer.runs, newer.launcher = base.sha, base.runs, base.launcher
    versions.append(newer)
    return base, newer, tree


def public(seed):
    import freevideo_ed25519
    return freevideo_ed25519.public_key(seed).hex()


def official(person, work, folders, versions):
    """The official file updates itself, with nobody pressing anything."""
    first, new = (Version(folder, work) for folder in folders)
    versions += [first, new]
    for _ in range(4):
        try:
            with urllib.request.urlopen(LATEST, timeout=60) as reply:
                offered = json.load(reply)
            break
        except (OSError, ValueError) as error:
            offered, failure = None, error
            time.sleep(10)
    if offered is None:
        raise CannotTell('the version offered now was not read: %s' % failure)
    if offered['revision'] != new.revision:
        raise CannotTell('%s is offered now, not %s' % (offered['product_version'], new.name))
    person.install(first, person.download(first, 'FreeVideo.exe'))
    person.runs_first = first.runs
    remember_files(person, first, first.runs)
    if person.code(first, AUTO, 'on').returncode:
        raise CannotTell('automatic updates could not be switched on')
    person.click(first.runs)
    row = person.offered('the new version is offered', first, look=True)
    updates = person.home / 'updates'
    try:
        shown = json.loads((updates / 'available.json').read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        shown = {'why': repr(error)}
    shown = shown.get('candidate') or shown
    if shown.get('revision') != new.revision:
        raise NotPressed('the version the window offers is not %s: %s' % (new.name, str(shown)[:600]))
    text = (row.get('text') or '').lower()
    # As it stands, and with the spaces taken out that a reader may put into a number.
    named = {name for words in (text, re.sub(r'\s+', '', text)) for name in re.findall(r'(?<![\d.])[o0-9]+\.[o0-9]+\.[o0-9]+(?![\d.])', words)}
    named = {name.replace('o', '0') for name in named} - {first.name}
    named = {name for name in named if name.split('.')[0] == new.name.split('.')[0]}       # other programs' numbers may stand around the window
    if new.name in named:
        print('   the window says v' + new.name, flush=True)
    elif row.get('reader') == 'read' and named:
        raise NotPressed('the window names %s, not %s: look at the picture' % (sorted(named), new.name))
    else:
        print('   NOTE v%s was not read from the window itself (%s); the version it offers, by its own record, is that one: look at the picture' % (new.name, row.get('reader')), flush=True)
    time.sleep(20)
    person.check('%s asks first: it is not changed before the key is pressed' % first.name, person.ledger().get('last') == first.revision and bool(person.running()), person.ledger())
    person.offered('Restart & update is pressed', first)
    came = until(300, lambda: person.ledger().get('last') == new.revision, 2)
    person.picture('after its own update')
    if not person.check('pressed, %s became %s' % (first.name, new.name), came, person.ledger().get('last'), person.running()):
        raise Red('the press')
    small = [path.name for path in (person.home / 'overlay').glob(new.name + '-*')]
    if not small or not all(clicks.same(path, first.runs) for path in person.running()):
        raise CannotTell('%s came as a whole package, not as a small update: %s' % (new.name, list(person.running())))
    print('   it took the small update by itself:', small, flush=True)
    time.sleep(20)
    person.close()
    newer = SimpleNamespace(name=new.name, revision=new.revision, sha=first.sha, runs=first.runs, launcher=first.launcher)
    return first, newer, new.bundle / 'engine-source'


def main():
    cases = dict(small=2, package=2, before=1, real=2)
    if len(sys.argv) < 4 or len(sys.argv) != 3 + cases.get(sys.argv[1], 0):
        raise SystemExit(__doc__)
    throwaway()
    case, work, folders = sys.argv[1], new_folder(sys.argv[2]), [Path(value).resolve() for value in sys.argv[3:]]
    root = Path(os.environ['GITHUB_WORKSPACE'])
    sys.path[:0] = [str(root / 'scripts'), str(root)]       # how a release makes and signs a small update
    person, versions = Watcher(work, 'en'), []
    verdict, seen, facts = 'CANNOT TELL', None, False
    try:
        base, newer, tree = official(person, work, folders, versions) if case == 'real' else made_here(case, person, work, folders, versions)
        cured = resets(tree)
        facts = case in ('before', 'real') and not cured
        print('%s: %s -> %s and back; the code that goes back %s' % (case, base.name, newer.name, 'has the repair' if cured else 'is from before the repair'), flush=True)
        back_check.FACTS = facts
        seen = back(person, versions, base, newer, base.runs, 'launch_download' if case == 'package' else '_start')
        afterwards(person, versions, base)
        verdict = 'FAIL' if person.failed else 'PASS'
    except Red as error:
        print('STOPPED after', error, flush=True)
        verdict = 'CANNOT TELL' if seen is None and case != 'real' else 'FAIL'      # before going back nothing of what the others ask was tried
    except CannotTell as error:
        print('STOPPED', error, flush=True)
        verdict = 'NOT PRESSED' if isinstance(error, NotPressed) else 'NOT CLOSED' if isinstance(error, NotClosed) else verdict
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        try:
            person.close()
        except CannotTell as error:
            print(error, flush=True)
            verdict = 'NOT CLOSED'
    for text in person.failed:
        print('failed:', text)
    if facts and verdict in ('PASS', 'FAIL'):
        print('DONE, only told: with the code from before the repair the fault is %s' % (
            'seen' if seen else 'NOT seen, so a PASS of the other cases says nothing about it'), flush=True)
        return 0
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
