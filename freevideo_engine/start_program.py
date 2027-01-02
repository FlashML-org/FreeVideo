"""What FreeVideo's icon starts, and the files FreeVideo.exe does not unpack a second time. (Windows)

FreeVideo.exe unpacks itself each time it is opened and shows nothing meanwhile. The icon on the desktop therefore starts a small program
(scripts/start_window/start.c) that shows a window at once and opens FreeVideo.exe with the files an earlier start unpacked. It lies
where every FreeVideo.exe behind an icon lies, in a folder named by its fingerprint, so every FreeVideo, an older one too, takes the
icon for its own and clears the program away once no icon starts it:

    launcher/application/<fingerprint of FreeVideo.exe>/FreeVideo.exe
    launcher/application/<fingerprint of the small program>/FreeVideo.exe
    launcher/opened/program.txt                      which of them it opens
    launcher/opened/tried.txt                        "<fingerprint of a small program> ok", "gone" or "away", one in a line
    launcher/opened/<first 16 of that>/files.txt     what was kept, written last; without it nothing was
    launcher/opened/<first 16 of that>/sums.txt      the fingerprint of each of them; its time says when they were last compared
    launcher/opened/<first 16 of that>/_MEI00000000/ the files: second names of the ones that were unpacked. Once that start
                                                     has cleared its own away they take the room of one unpacked FreeVideo.exe, 240 MB

Without the small program (no network, a read-only disk) the icon starts FreeVideo.exe itself, as before. Nothing here may stop a start,
and an icon whose program was taken away starts nothing. So the entry in the Start menu and freevideo:// links always start FreeVideo.exe
itself; the small program is started once to see that it may run, and the icon takes it only when it is still there the next time FreeVideo
opens; while FreeVideo is open it is looked at again and again. Where it has gone, every icon that starts it, a pinned copy too, is made to
start FreeVideo.exe itself again, and that small program is not brought a second time.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
import zlib

from .long_paths import io_path, plain
from .system import windows

EXE, HOME, NAME, LIST, KEPT, TRIED, SUMS = 'FreeVideo.exe', 'opened', 'program.txt', 'files.txt', '_MEI00000000', 'tried.txt', 'sums.txt'
NOTE = Path(__file__).with_name('start_program.json')       # {sha256, bytes, tag, name}: the one this FreeVideo takes (scripts/start_window.py)
FOLDER = re.compile(r'[0-9a-f]{64}(-[0-9a-f]{8})?')
SHORT = re.compile(r'([0-9a-f]{16})(\.[0-9a-f]{32})?')
_begun = []
ASKS, TRIAL, LOOK, TRIES = '/check', 30, 30, 20     # the word at which it ends at once; seconds it has for that; seconds between two looks at it; times an icon is tried
COOKIE, LINKS = b'MEI\014\013\012\013\016', '_freevideo-data-links.json'          # how the archive in FreeVideo.exe begins its last part, and its list of files that are there twice
UNPACKED = 400 << 20        # room for the files of one version, and some more: how much it is exactly is known only once they are read
SPARE = 2 << 30             # left free on the drive they are kept on: with less nothing is kept, and what was kept goes
LONGEST = 260               # FreeVideo.exe and Windows' own loader find no file whose whole name is as long as this
AGAIN, CALM = 86400, 60     # seconds until the kept files are compared again, and that FreeVideo is open before they are made or compared
WAITS = 'FREEVIDEO_START_WAITS'         # set by the small program: it starts FreeVideo.exe the usual way when this start ends without a window
FIRST = {'_PYI_ARCHIVE_FILE', '_PYI_APPLICATION_HOME_DIR', '_PYI_PARENT_PROCESS_LEVEL'}         # what the program's first process tells its second one
_shown = []


def given():
    """Which small program this FreeVideo takes, or None: none was made for it."""
    try:
        row = json.loads(NOTE.read_text(encoding='utf-8'))
        return row if FOLDER.fullmatch(row['sha256']) and row['bytes'] > 0 and row['tag'] and row['name'] else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def home_of(program):
    """The folder that holds `application` and `opened`; None for a program that lies anywhere else (a download, a portable copy)."""
    program = Path(program)
    parent = program.parent
    return parent.parent.parent if program.name == EXE and FOLDER.fullmatch(parent.name) and parent.parent.name == 'application' else None


def starter(home, *, whole=False):
    """The small program where it is ready below `home`. `whole`: read through and compared."""
    row = given()
    if row is None:
        return None
    path = io_path(home) / 'application' / row['sha256'] / EXE
    try:
        if path.stat().st_size != row['bytes']:
            return None
        if whole:
            from .desktop_shortcut import digest
            if digest(path) != row['sha256']:
                return None
    except OSError:
        return None
    return Path(plain(path))


def _write(path, text):
    """As it was, or wholly new."""
    path = io_path(path)
    try:
        if path.read_text(encoding='utf-8') == text:
            return
    except (OSError, ValueError):
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = path.with_name(path.name + '.' + uuid.uuid4().hex)
    try:
        stage.write_text(text, encoding='utf-8', newline='\n')
        os.replace(stage, path)
    finally:
        stage.unlink(missing_ok=True)


def _tried(home):
    """{fingerprint: 'ok', 'gone' or 'away'} of every small program that was ever tried here."""
    try:
        rows = [line.split() for line in (io_path(home) / HOME / TRIED).read_text(encoding='utf-8').splitlines()]
        return {row[0]: row[1] for row in rows if len(row) == 2 and FOLDER.fullmatch(row[0]) and row[1] in ('ok', 'gone', 'away')}
    except (OSError, ValueError):
        return {}


def tried(home):
    """'ok' once the small program of this FreeVideo ran here, 'gone' where it was taken away or may not run, 'away' where its folder went
    too, else ''. Only 'gone' keeps it from being brought again."""
    row = given()
    return _tried(home).get(row['sha256'], '') if row else ''


def _note(home, said):
    """`said` of the small program of this FreeVideo."""
    rows = dict(_tried(home), **{given()['sha256']: said})
    _write(Path(home) / HOME / TRIED, ''.join('%s %s\n' % row for row in rows.items()))


def missing(home):
    """Whether the small program that ran here is no longer there as it was; that is noted. With its folder it was cleared away by a
    FreeVideo that does not know it: that says nothing about it."""
    if tried(home) != 'ok':
        return False
    for pause in (.3, 1, 0):            # a program that reads it just now may keep others out for a moment
        if starter(home, whole=True):
            return False
        time.sleep(pause)
    try:
        _note(home, 'gone' if (io_path(home) / 'application' / given()['sha256']).is_dir() else 'away')
    except (OSError, ValueError) as error:
        _log(error)
    return True


def front(program):
    """What the desktop's icon of `program` starts: the small program once it ran here and opens this one, else `program` itself."""
    home = home_of(program) if windows() else None
    small = starter(home, whole=True) if home and not missing(home) and tried(home) == 'ok' else None
    if small is None:
        return program
    try:
        said = io_path(Path(program).parent) / 'launcher-build.json'
        if said.is_file():      # by this every FreeVideo tells whether the icon starts a newer one than itself
            _write(small.parent / 'launcher-build.json', said.read_text(encoding='utf-8'))
        _write(Path(home) / HOME / NAME, Path(program).parent.name + '\n')
    except (OSError, ValueError):
        return program
    return small


def behind(path):
    """The program an icon opens by way of the small one, or None where `path` is not that."""
    home = home_of(path)
    if home is None:
        return None
    try:
        name = (io_path(home) / HOME / NAME).read_text(encoding='utf-8').strip()
        found = io_path(home) / 'application' / name / EXE
        return Path(plain(found)) if FOLDER.fullmatch(name) and name != Path(path).parent.name and found.is_file() else None
    except (OSError, ValueError):
        return None


def beside(program):
    """The small program that waits in the same installation for the icon to take it, or None."""
    home = home_of(program)
    return starter(home) if home and tried(home) != 'gone' else None


def _runs(small):
    """Whether it may run: started with that word it ends at once and shows nothing."""
    try:
        return subprocess.run([plain(small), ASKS], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=TRIAL,
                              creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)).returncode == 0
    except (OSError, subprocess.SubprocessError) as error:
        _log(error)
        return False


def get(home):
    """Bring the small program there and start it once; whether the icon may take it. Half a megabyte, from where this FreeVideo came from."""
    row = given()
    if row is None or not windows() or missing(home) or tried(home) == 'gone':
        return False
    if not starter(home, whole=True) and not _fetched(home, row):
        return False
    if tried(home) != 'ok':             # only the very file is started, and it is still that one afterwards
        small = starter(home, whole=True)
        ran = small is not None and _runs(small) and starter(home, whole=True) is not None
        try:
            _note(home, 'ok' if ran else 'gone')
        except (OSError, ValueError):
            return False
    return tried(home) == 'ok'


def _fetched(home, row):
    from . import launcher_update as update
    from .desktop_runtime import launcher_root
    from .desktop_shortcut import digest
    stage = io_path(home) / HOME / (row['sha256'][:16] + '.' + uuid.uuid4().hex)        # tidy() clears one that was left
    sources = dict(github=update.asset_url(row['tag'], row['name']), mirror=update.mirror_url('releases/' + row['tag'] + '/' + row['name']))
    try:
        stage.mkdir(parents=True)
        update.fetch([(name, sources[name]) for name in update.source_order()], stage / EXE, row['sha256'], row['bytes'],
                     lambda *_, **__: None, launcher_root(), 'start-program', cancelled=lambda: None)
        if digest(stage / EXE) != row['sha256']:
            return False
        place = io_path(home) / 'application' / row['sha256']
        if place.is_dir():              # with another one under its name, which nobody starts, or without one: this one takes its place
            os.replace(stage / EXE, place / EXE)
        else:
            stage.rename(place)
    except Exception as error:          # whatever it was: the icon goes on starting FreeVideo.exe itself
        _log(error)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return starter(home) is not None


def _log(error):
    try:
        from .launcher_session import log_error
        log_error('The program behind the icon: %s: %s' % (type(error).__name__, error))
    except Exception:
        pass


def _unpacked():
    """The folder this FreeVideo.exe unpacked itself to just now; None when it uses files that were kept."""
    place = getattr(sys, '_MEIPASS', None)
    if not windows() or not getattr(sys, 'frozen', False) or not place or not Path(place).name.startswith('_MEI') or Path(place).name == KEPT:
        return None
    return Path(place)


def _rows(folder):
    """(name, bytes) of every file below it."""
    folder = os.fspath(folder)
    for parent, folders, names in os.walk(folder, onerror=_raise):
        if any(os.path.islink(path) or os.path.isjunction(path) for path in (os.path.join(parent, name) for name in folders)):
            raise OSError('a link among the files of FreeVideo')
        for name in names:
            path = os.path.join(parent, name)
            yield os.path.relpath(path, folder), os.stat(path).st_size


def contents(program, write=None):
    """What FreeVideo.exe itself says it unpacks: {name: (bytes, fingerprint)}, read from its own archive. What lies in a folder is no
    measure for that: where a security program had taken a file away, the folder would pass for whole ever after. `write` is given each
    file as it is read, (name, data), and for one that is there twice (name, None, the other's name)."""
    found = {}
    with io_path(program).open('rb') as stream:
        end = stream.seek(0, os.SEEK_END)
        stream.seek(max(0, end - (64 << 10)))         # a signature may stand behind it
        tail = stream.read()
        at = tail.rfind(COOKIE)
        if at < 0:
            raise ValueError('FreeVideo.exe has no archive')
        _, length, listed, size, _, _ = struct.unpack_from('!8sIIII64s', tail, at)
        start = end - len(tail) + at + 88 - length
        stream.seek(start + listed)
        table, place, links = stream.read(size), 0, ()
        while place < size:
            row, offset, packed, size_of, compressed, kind = struct.unpack_from('!IIIIBc', table, place)
            name = table[place + 18:place + row].rstrip(b'\0').decode('utf-8').replace('/', '\\')
            place += row
            if kind not in b'bxZ':          # the rest is read from the program and never lies in the folder
                continue
            stream.seek(start + offset)
            data = stream.read(packed)
            data = zlib.decompress(data) if compressed else data
            if len(data) != size_of:
                raise ValueError('FreeVideo.exe is not whole')
            found[name] = (size_of, hashlib.sha256(data).hexdigest())
            if write:
                write(name, data)
            if name == LINKS:
                links = json.loads(data)
        for row in links:           # files that are there twice are stored once (scripts/pyi_rth_bundle_data.py)
            name, source = (row[key].replace('/', '\\') for key in ('path', 'source'))
            found[name] = found[source]
            if write:
                write(name, None, source)
    return found


def _raise(error):
    raise error


def keep(program, unpacked=None):
    """Keep what this start unpacked for the next ones; whether it is kept now. `program`: the FreeVideo.exe the small program opens,
    which has to be the very one that runs."""
    unpacked = unpacked or _unpacked()
    home = home_of(program)
    if unpacked is None or home is None or starter(home) is None:
        return False
    from .desktop_shortcut import digest
    name = Path(program).parent.name
    place = io_path(home) / HOME / name[:16]
    try:
        if complete(place):
            return True
    except PermissionError:         # another person of this computer keeps them: that one's stay
        return False
    if digest(sys.executable) != name[:64]:
        return False
    stage = place.with_name(name[:16] + '.' + uuid.uuid4().hex)
    try:
        whole = contents(sys.executable)
        rows = sorted((name.replace('\\', os.sep), size) for name, (size, _) in whole.items())
        if _too_long(place, rows):
            return False
        (stage / KEPT).mkdir(parents=True)
        if shutil.disk_usage(stage).free - sum(size for _, size in rows) < SPARE:           # second names take it too, once the first ones have gone
            return False
        for relative, size in rows:
            old, new = io_path(unpacked) / relative, stage / KEPT / relative
            new.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.link(old, new)
            except OSError:             # another drive, or one without second names
                shutil.copyfile(old, new)
                with new.open('rb+') as stream:
                    os.fsync(stream.fileno())
        if sorted(_rows(stage / KEPT)) != rows:
            return False
        if any(digest(stage / KEPT / name.replace('\\', os.sep)) != known for name, (_, known) in whole.items()):
            return False
        return _in_place(stage, place, whole, rows)
    except (OSError, ValueError) as error:
        _log(error)
        return False
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _in_place(stage, place, whole, rows):
    """The files in `stage` are all there and right: with their lists they become the kept ones, in one step."""
    (stage / SUMS).write_text(''.join('%s\t%s\n' % (known, name) for name, (_, known) in sorted(whole.items())), encoding='utf-8', newline='\n')
    (stage / LIST).write_text(''.join('%d\t%s\n' % (size, relative.replace(os.sep, '\\')) for relative, size in rows) + 'all\t%d\n' % len(rows), encoding='utf-8', newline='\n')
    if complete(place):             # another FreeVideo was quicker, and somebody may use those
        return True
    if place.exists():              # what an earlier one left without its list
        _remove(place)
    stage.rename(place)
    return True


class _Stopped(Exception):
    pass


def _pace(making):
    """Called between two files. While a video is being made, which reads its model from the same drive, three quarters of the time go to
    that. The thread keeps its rank: one of a low rank that holds Python's lock holds up the window as well."""
    last, asked, slow = time.monotonic(), None, False

    def between():
        nonlocal last, asked, slow
        now = time.monotonic()
        if slow:
            time.sleep(min(.5, 3 * (now - last)))
        if asked is None or now - asked >= 2:
            slow = bool(making())
            asked = time.monotonic()
        last = time.monotonic()
    return between if making else lambda: None


def unpack(program, cancel=None, making=None):
    """Before a downloaded version runs for the first time: its files are unpacked where it finds them kept, while the version before it
    is still open. Whether they are there. Where they are not, it unpacks its own as it starts. `program` has been checked already.
    `making`: whether a video is being made just now."""
    place = _updated(program)
    if place is None or starter(place.parent.parent) is None:
        return False
    try:
        if complete(place):
            return True
    except PermissionError:
        return False
    stage, pace = place.with_name(place.name + '.' + uuid.uuid4().hex), _pace(making)

    def write(name, data, source=None):
        if cancel is not None and cancel.is_set():
            raise _Stopped
        if '..' in name or ':' in name or name.startswith('\\') or len(plain(place / KEPT / name.replace('\\', os.sep))) >= LONGEST:
            raise ValueError('a name that cannot be kept')
        pace()
        path = stage / KEPT / name.replace('\\', os.sep)
        path.parent.mkdir(parents=True, exist_ok=True)
        if data is not None:
            path.write_bytes(data)
            return
        other = stage / KEPT / source.replace('\\', os.sep)
        try:
            os.link(other, path)
        except OSError:
            shutil.copyfile(other, path)
    try:
        (stage / KEPT).mkdir(parents=True)
        if shutil.disk_usage(stage).free - UNPACKED < SPARE:
            return False
        whole = contents(program, write)
        rows = sorted((name.replace('\\', os.sep), size) for name, (size, _) in whole.items())
        return sorted(_rows(stage / KEPT)) == rows and _in_place(stage, place, whole, rows)
    except _Stopped:
        return False
    except Exception as error:          # whatever it is, the version opens without them
        _log(error)
        return False
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _updated(program):
    """Where the files of a downloaded version are kept that has not been put in `application` yet: <home>/updates/<fingerprint>/FreeVideo.exe."""
    program = Path(program)
    parent = program.parent
    return io_path(parent.parent.parent) / HOME / parent.name[:16] if (
        program.name == EXE and re.fullmatch('[0-9a-f]{64}', parent.name) and parent.parent.name == 'updates') else None


def used():
    """The folder of the kept files this start uses, or None: it unpacked its own."""
    place = getattr(sys, '_MEIPASS', None)
    return io_path(place).parent if place and Path(place).name == KEPT and Path(place).parent.parent.name == HOME else None


def shown():
    """The window is there: what goes wrong from now on is no failure to open."""
    _shown.append(True)
    if os.environ.pop(WAITS, None) == '1':          # nothing FreeVideo starts is to know of it
        _windows_speaks_again()


def _windows_speaks_again():
    """The small program had Windows tell FreeVideo alone, and not the person, of a library that cannot be loaded (start.c)."""
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
        kernel.SetErrorMode(kernel.GetErrorMode() & ~1)        # SEM_FAILCRITICALERRORS
    except (AttributeError, OSError):
        pass


def forget():
    """This start used kept files and did not get as far as its window: the next one unpacks its own."""
    place = used()
    if place is not None and not _shown:
        try:
            (place / LIST).unlink(missing_ok=True)
        except OSError:
            pass


def open_anew(popen=subprocess.Popen):
    """After forget(): has this start failed with kept files, FreeVideo opens with its own after all, from the same click. Whether that
    is under way: then nothing is said, and this process ends with an exit code that is not 0."""
    place = used()
    if place is None or _shown or (place / LIST).exists():
        return False
    if os.environ.get(WAITS) == '1':
        return True
    try:
        popen([sys.executable, *sys.argv[1:]], env=_its_own(os.environ), stdin=subprocess.DEVNULL, close_fds=True)
        return True
    except OSError as error:
        _log(error)
        return False


def _its_own(env):
    return dict({name: value for name, value in env.items() if name.upper() not in FIRST and name.upper() != WAITS}, PYINSTALLER_RESET_ENVIRONMENT='1')


def environment(program, env):
    """`env` for opening `program` again without the small program: with its kept files where they are whole, else it unpacks its own."""
    started, program = str(program), Path(plain(program))          # it compares the first with its own path, as it was started
    home = home_of(program) if windows() else None
    place = io_path(home) / HOME / program.parent.name[:16] if home else _updated(program) if windows() else None
    try:
        if place is None or _administrator() or not complete(place):
            return _its_own(env)
    except PermissionError:
        return _its_own(env)
    env = {name: value for name, value in _its_own(env).items() if name.upper() != 'PYINSTALLER_RESET_ENVIRONMENT'}
    return dict(env, _PYI_ARCHIVE_FILE=started, _PYI_APPLICATION_HOME_DIR=plain(place / KEPT), _PYI_PARENT_PROCESS_LEVEL='0')


def _administrator():
    """A program for which an administrator's rights were asked takes those files from its own first process alone. Told apart as the
    small program does it (start.c): an administrator for whom Windows never asks is as anyone else."""
    try:
        import ctypes
        kind, size = ctypes.c_uint32(), ctypes.c_uint32()
        told = ctypes.windll.advapi32.GetTokenInformation(ctypes.c_void_p(-4), 18, ctypes.byref(kind), 4, ctypes.byref(size))     # this process's own; TokenElevationType
        return not told or kind.value == 2          # TokenElevationTypeFull
    except (AttributeError, OSError):
        return True


def _too_long(place, rows):
    return any(len(plain(place / KEPT / name)) >= LONGEST for name, _ in rows)


def complete(place):
    """Whether what was kept is there, each file with its size, and no other file with it: as the small program looks at it. Raises
    PermissionError where it is another person's: second names keep the rights of the folder they were unpacked to."""
    try:
        *lines, last = (place / LIST).read_text(encoding='utf-8').splitlines()
        rows = sorted((name.replace('\\', os.sep), int(size)) for size, name in (line.split('\t') for line in lines))
        if not rows or last != 'all\t%d' % len(rows) or _too_long(place, rows) or sorted(_rows(place / KEPT)) != rows:
            return False
        with (place / KEPT / rows[0][0]).open('rb'):
            return True
    except PermissionError:
        raise
    except (OSError, ValueError):
        return False


def compare(home):
    """Read every kept file and compare its fingerprint, once a day at the most. What differs is not used again: the next start unpacks
    its own files and keeps those."""
    from .desktop_shortcut import digest
    for place in _places(home):
        try:
            if not (place / LIST).is_file():
                continue
            if shutil.disk_usage(place).free < SPARE:
                _give_back(place)
                continue
            if 0 <= time.time() - (place / SUMS).stat().st_mtime < AGAIN:
                continue
            sums = dict(reversed(line.split('\t')) for line in (place / SUMS).read_text(encoding='utf-8').splitlines())
            good = complete(place) and set(sums) == {name.replace(os.sep, '\\') for name, _ in _rows(place / KEPT)} and all(
                digest(place / KEPT / name.replace('\\', os.sep)) == value for name, value in sums.items())
            if good:
                os.utime(place / SUMS)
        except (OSError, ValueError) as error:
            _log(error)
            good = isinstance(error, PermissionError)       # held by another program just now: it is looked at another day
        if not good:
            try:
                (place / LIST).unlink(missing_ok=True)
            except OSError as error:
                _log(error)


def _give_back(place):
    """The drive is nearly full: the room of the kept files is worth more. Those this very FreeVideo uses go at a later opening (tidy)."""
    try:
        (place / LIST).unlink(missing_ok=True)
    except OSError as error:
        return _log(error)
    if used() != place:
        _remove(place)


def _places(home):
    """The folders of kept files, in the installation itself."""
    from .installation_cleanup import local_path
    home = io_path(home)
    try:
        if local_path(home.parent, home / HOME):
            return [place for place in sorted((home / HOME).iterdir()) if SHORT.fullmatch(place.name) and local_path(home, place) and place.is_dir()]
    except OSError:
        pass
    return []


def _remove(place):
    """Only what this module makes, in the installation itself: not through a link or junction, and not with anything else beside it (the
    folder of the files itself is FreeVideo's alone and goes with all that is in it). And only when no program uses it: Windows lets nobody
    write to a library that is loaded, and FreeVideo has Python's loaded from its first moment to its last."""
    from .installation_cleanup import local_path
    try:
        if not local_path(place.parent.parent.parent, place) or {path.name for path in place.iterdir()} - {LIST, KEPT, SUMS, EXE}:
            return False
        for library in (place / KEPT).glob('python*.dll'):
            with library.open('r+b'):
                pass
        gone = place.with_name(place.name[:16] + '.' + uuid.uuid4().hex)
        place.rename(gone)
    except OSError:
        return False
    shutil.rmtree(gone, ignore_errors=True)
    return True


def tidy(home):
    """Remove what was kept of a FreeVideo.exe that has gone, what a start that was ended left half done, and what is not used any more."""
    from .installation_cleanup import local_path
    home = io_path(home)
    try:
        if not all(local_path(home.parent, home / name) for name in (HOME, 'application')):
            return
        programs = {path.name[:16] for path in (home / 'application').iterdir() if FOLDER.fullmatch(path.name) and (path / EXE).is_file()}
        if local_path(home.parent, home / 'updates') and (home / 'updates').is_dir():         # fetched, and not opened yet
            programs |= {path.name[:16] for path in (home / 'updates').iterdir() if _updated(path / EXE) and (path / EXE).is_file()}
        places = sorted((home / HOME).iterdir())
    except OSError:
        return
    for place in places:
        named = SHORT.fullmatch(place.name)
        if named and place.is_dir() and place != used() and (named[1] not in programs or (named[2] or not (place / LIST).exists()) and _old(place)):
            _remove(place)


def _old(place):
    try:
        return time.time() - place.stat().st_mtime > 86400
    except OSError:
        return False


def ready(program):
    """After the window is there: the small program. Whether the icon may start it, from the next time FreeVideo opens."""
    home = home_of(program)
    if home is None or not windows():
        return False
    good = get(home)
    tidy(home)
    return good


def settle(program):
    """Once FreeVideo has read its own files and is calm: what was unpacked is kept, and what was kept is read again. Both read the disk."""
    try:
        keep(program)
        compare(home_of(program))
    except Exception as error:
        _log(error)


def _hang(home):
    """The small programs that ran here and are not there any more as they were: what starts one of them starts nothing."""
    from .desktop_shortcut import digest
    found, row = [], given()
    for name in {**_tried(home), **({row['sha256']: ''} if row else {})}:        # this one also where the list itself has gone
        path = io_path(home) / 'application' / name / EXE
        try:
            if digest(path) == name[:64]:
                continue
        except OSError:
            pass
        found.append(Path(plain(path)))
    return found


def mend(home, program, again):
    """Every icon, entry and pinned copy that starts a small program that has gone starts FreeVideo.exe itself. `again` writes the
    desktop's own icon, which is noted down. Whether none of them is left."""
    gone = {os.path.normcase(str(path)) for path in _hang(home)}
    if not gone:
        return True
    from .desktop_shortcut import start_instead
    from .version_cleanup import freevideo_links

    def left():
        return {path: target for path, target in freevideo_links(strict=False).items() if os.path.normcase(plain(target)) in gone}
    if not left():
        return True
    again()
    for path, target in left().items():
        try:
            start_instead(path, target, program)
        except OSError as error:
            _log(error)
    return not left()


def watch(home, program, again, wait=time.sleep):
    """While FreeVideo is open: has the small program gone, its icons start FreeVideo.exe itself, at once. One that cannot be written
    just now is tried again, TRIES times."""
    left = TRIES
    while True:
        if missing(home):
            left = TRIES
        if left:
            try:
                done = mend(home, program, again)
            except Exception as error:      # the desktop is away just now, or Windows does not say what an icon starts
                _log(error)
                done = False
            left = 0 if done else left - 1
        if not left and tried(home) != 'ok':
            return
        wait(LOOK)


def later(engine, source, again):
    """Beside the open window, once in a launcher's life: everything for the next start. `again` writes the icon once more."""
    if not windows() or not getattr(sys, 'frozen', False) or _begun:
        return None
    _begun.append(True)

    def work():
        try:
            from .desktop_shortcut import launcher_target
            program, arguments, _ = launcher_target(engine, source, prepare=False)
            if arguments or not Path(program).is_file() or home_of(program) is None:
                return
            try:
                ready(program)
            finally:                    # whatever it was: no icon is left that starts nothing
                calm = threading.Timer(CALM, settle, (program,))
                calm.daemon = True          # it holds no FreeVideo open that is being closed
                calm.start()
                watch(home_of(program), program, again)
        except Exception as error:
            _log(error)
    thread = threading.Thread(target=work, name='freevideo-next-start', daemon=True)
    thread.start()
    return thread
