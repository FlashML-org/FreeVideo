"""Where an installation's works, uploads, settings and models are, and which FreeVideo it runs.

The engine folder (FreeVideo-engine) holds programs and engine models. Beside it is the files folder: FreeVideo-files,
or the ComfyUI folder of an installation made when FreeVideo ran inside ComfyUI, where everything stays in place.
"""
import errno
import json
import os
from pathlib import Path
import secrets
import shutil
import threading
import time

from . import disk_space, kept_records, windows_names
from .finished_records import _settled
from .long_paths import io_path, is_windows, plain, plain_errors, resolved
from .monitoring import save

PROTOCOL = 1
FOLDER = 'FreeVideo-files'
ENGINE = 'FreeVideo-engine'
RECORD = 'installation.json'
PICTURE_RECORDS = ('image-records.json', 'image-models.json')   # image_gen.service: one row for each picture


def is_comfyui(path):
    path = io_path(path)
    return (path / 'main.py').is_file() and (path / 'folder_paths.py').is_file()


@plain_errors
def existing(path):
    """The files folder of the installation in `path`: that folder, or the one it has for it."""
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise ValueError('Choose an installation folder')
    selected = Path(plain(resolved(Path(path).expanduser())))
    if is_comfyui(selected) or selected.name == FOLDER:
        return selected
    for name in (FOLDER, 'ComfyUI'):
        if (io_path(selected) / name).is_dir():
            return selected / name
    return selected


@plain_errors
def chosen(directory):
    """(files folder, engine folder) of an installation in `directory`. One that is already there keeps its folders."""
    if not isinstance(directory, str) or not directory.strip():
        raise ValueError('Choose an installation folder')
    windows_names.check(directory)
    parent = Path(plain(resolved(Path(directory).expanduser())))
    if io_path(parent).exists() and not io_path(parent).is_dir():
        raise ValueError('The installation folder is a file: ' + plain(parent))
    beside = io_path(parent.parent / ENGINE).is_dir()
    if parent.name == ENGINE and (io_path(parent) / 'machine.json').is_file() or parent.name == FOLDER and beside:
        parent = parent.parent   # one of the installation's own folders was chosen
    elif is_comfyui(parent) and beside and not io_path(parent / ENGINE).is_dir() and not io_path(parent.parent / FOLDER).is_dir():
        return parent, parent.parent / ENGINE
    for files in (parent, parent / 'ComfyUI'):
        # FreeVideo in a ComfyUI: its engine is in that folder, or beside the ComfyUI FreeVideo downloaded.
        for engine in (files / ENGINE, parent / ENGINE):
            if is_comfyui(files) and not io_path(parent / FOLDER).is_dir() and io_path(engine).is_dir():
                return files, engine
    files = parent / FOLDER
    if io_path(files).exists() and not io_path(files).is_dir():
        raise ValueError('The installation folder is a file: ' + plain(files))
    return files, parent / ENGINE


def location_problem(engine):
    """Why nothing can be installed in the engine folder `engine`, '' when it can: 'number-sign' (a '#' anywhere in its path:
    uv takes it for the start of a URL's fragment, on every system, and does not find the engine's source, which it is
    given only after PyTorch was downloaded), 'fat32' (no file over 4 GB) or 'away' (disk_space.away: its disk is not there).
    An installation that is there already works and is never named."""
    engine = resolved(Path(engine).expanduser())
    if (io_path(engine) / 'machine.json').is_file():
        return ''
    if disk_space.away(engine):
        return 'away'
    if '#' in plain(engine):
        return 'number-sign'
    return 'fat32' if disk_space.problem(engine) == 'fat32' else ''


TRIAL = '.freevideo-write-check-'
_trying = threading.Lock()


def refused(engine, wanted=lambda: True):
    """Whether nothing new may be made where the engine folder `engine` is to be. It is really tried: the folders up to it that
    are not there, one more in it, and a file in that. What a system says of its permissions is no answer: on Windows os.access does
    not read them. Only what was made here is removed again, and only while it is empty. An installation that is there already is
    never asked. `wanted`: asked once it is this one's turn; an installation may have begun meanwhile, which needs those folders."""
    engine, made, file = resolved(Path(engine).expanduser()), [], None
    with _trying:
        if not wanted():
            return False
        try:
            folder, missing = io_path(engine), []
            if (folder / 'machine.json').is_file():
                return False
            while not folder.exists() and folder.parent != folder:
                missing.append(folder)
                folder = folder.parent
            for each in (*reversed(missing), io_path(engine) / (TRIAL + secrets.token_hex(6))):
                try:
                    each.mkdir()
                except FileExistsError:
                    continue            # made by somebody else meanwhile: not ours to take away
                made.append(each)
            with open(made[-1] / 'file', 'xb'):
                file = made[-1] / 'file'
        except FileNotFoundError as error:
            # Controlled folder access answers so, while the folder that something was to be made in is there.
            return is_windows() and isinstance(error.filename, str) and os.path.isdir(os.path.dirname(error.filename))
        except OSError as error:
            return isinstance(error, PermissionError) or error.errno in (errno.EACCES, errno.EPERM, errno.EROFS)
        finally:
            if file is not None:
                _take_away(os.unlink, file)
            for each in reversed(made):
                _take_away(os.rmdir, each)
    return False


def settled(seconds):
    """Wait until a trial that has begun has taken away what it made. False: it is still at it, as on a drive that does not answer."""
    done = _trying.acquire(timeout=seconds)
    if done:
        _trying.release()
    return done


def _take_away(remove, path):
    for wait in (0, .1, .3):            # a scanner may just be looking at it
        time.sleep(wait)
        try:
            return remove(path)
        except FileNotFoundError:
            return
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST):      # something of another program's is in it: it stays
                return


def engine_beside(files):
    """The engine folder that goes with a files folder."""
    files = Path(files)
    if files.name == FOLDER or not io_path(files / ENGINE).is_dir() and io_path(files.parent / ENGINE).is_dir():
        return files.parent / ENGINE
    return files / ENGINE


def model_folders(files, python=None):
    """Where models may already be: the files folder's own, and those its extra_model_paths.yaml names."""
    from . import host
    files = io_path(files)
    names = ('diffusion_models', 'checkpoints', 'text_encoders', 'vae')
    folders = host.Folders(files)
    if folders.extra_paths_error and python:
        # This Python cannot read YAML (the packaged launcher): the installation's can.
        from . import execution_paths
        from .installed_entry import INSTALLED_ONLY
        code = (INSTALLED_ONLY + "import json,sys;sys.path.insert(0,sys.argv[1]);from freevideo_engine.host import Folders;"
                "f=Folders(sys.argv[2]);print(json.dumps([p for n in sys.argv[3:] for p in f.get_folder_paths(n)]))")
        try:
            result = execution_paths.run([str(python), '-I', '-B', '-c', code, str(Path(__file__).resolve().parents[1]),
                                          plain(files), *names], capture_output=True, text=True, encoding='utf-8',
                                         errors='replace', timeout=45)
            found = json.loads(result.stdout.strip().splitlines()[-1])
        except Exception:  # noqa: BLE001 - only places to look in
            found = []
    else:
        found = [path for name in names for path in folders.get_folder_paths(name)]
    return list(dict.fromkeys([plain(files / 'models'), *map(plain, found)]))


def record(files, source, engine):
    """Write what this installation runs, where the next start reads it; its files folder is there afterwards."""
    files, source, engine = map(resolved, (files, source, engine))
    io_path(files).mkdir(parents=True, exist_ok=True)
    save(io_path(source) / 'comfyui.json', dict(installation=plain(engine)), durable=True)
    save(io_path(engine) / 'launcher' / RECORD, dict(protocol=PROTOCOL, files=plain(files), source=plain(source),
                                                     engine_root=plain(engine)), durable=True)
    kept_records.mend(engine)


def recorded(engine, files=None):
    """dict(files, source) of the installation in `engine`, or None. An installation from when FreeVideo ran inside
    ComfyUI is read from what the launcher left in that ComfyUI's custom_nodes (`files`)."""
    engine = resolved(engine)
    for path in (io_path(engine) / 'launcher' / RECORD, _node_receipt(files)):
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
            if value.get('protocol') == PROTOCOL and resolved(value['engine_root']) == engine:
                return dict(files=plain(_launchers_own(engine, resolved(value.get('files') or files))), source=plain(resolved(value['source'])))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return None


def _launchers_own(engine, files):
    """`files`, or the folder the desktop launcher made for this installation when `files` is the one the freevideo command
    of 0.7.6 and earlier made in its engine: the launcher's is beside the engine, never in it. A ComfyUI counts only when
    it holds this installation's own receipt."""
    if files != engine / FOLDER:
        return files
    if engine.name == ENGINE and io_path(engine.parent / FOLDER).is_dir():
        return resolved(engine.parent / FOLDER)
    for comfy in (engine.parent / 'ComfyUI', engine.parent):
        try:
            if is_comfyui(comfy) and resolved(json.loads(_node_receipt(comfy).read_text(encoding='utf-8'))['engine_root']) == engine:
                return resolved(comfy)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return files


def bring_back(engine, files):
    """Works made in the folder the freevideo command of 0.7.6 and earlier put in the engine join the others in `files`.

    Called before the page starts, while nothing of the installation runs. Nothing is overwritten or deleted: what `files`
    has under the same name stays there and the other one is kept in the engine as FreeVideo-files-kept. A link takes the
    old folder's place, for records with full paths and for an earlier version. An error leaves the rest for the next start.
    True when there was something to bring back."""
    engine, files = resolved(engine), resolved(files)
    stray = engine / FOLDER
    if stray.is_symlink() or not io_path(stray).is_dir() or files == stray or stray in files.parents or not io_path(files).is_dir():
        return False
    _join(stray, files)
    for folder, _, _ in os.walk(stray, topdown=False):
        if not os.listdir(folder):
            os.rmdir(folder)
    if stray.exists():   # a file under a name that is taken, or a link to another place: kept whole
        kept, number = engine / (FOLDER + '-kept'), 1
        while kept.exists():
            number += 1
            kept = engine / ('%s-kept-%d' % (FOLDER, number))
        stray.rename(kept)
    try:
        stray.symlink_to(files, target_is_directory=True)
    except OSError:
        pass
    return True


def _join(folder, into):
    """Move what `into` does not have. Picture records are one file for all pictures: theirs are added to it."""
    stays = set()
    for path in sorted(folder.iterdir()):
        target = into / path.name
        main = path.name
        for end in ('-wal', '-shm', '-journal'):
            main = main.removesuffix(end)
        if main in stays:
            continue   # a database's own notes, which must never be beside another database
        if not os.path.lexists(target):
            _move(path, target)
        elif path.is_dir() and not path.is_symlink() and target.is_dir():
            _join(path, target)
        elif folder.name == 'freevideo-image' and path.name in PICTURE_RECORDS:
            try:
                rows, there = (json.loads(p.read_text(encoding='utf-8')) for p in (path, target))
            except (OSError, ValueError):
                continue
            if isinstance(rows, dict) and isinstance(there, dict):
                save(target, {**rows, **there}, durable=True)
                path.unlink()
        else:
            stays.add(path.name)


def _move(path, target):
    """Move to a name that is free; on another disk the name appears only when the copy is complete."""
    try:
        path.rename(target)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        partial = target.with_name('.%s.moving' % target.name)
        shutil.rmtree(partial) if partial.is_dir() else partial.unlink(missing_ok=True)
        try:
            shutil.copytree(path, partial, symlinks=True) if path.is_dir() else shutil.copy2(path, partial)
            _on_disk(partial)
            partial.rename(target)
        except BaseException:
            # The works are still where they were; a part of a copy would only fill the disk that had no room for it.
            shutil.rmtree(partial, ignore_errors=True) if partial.is_dir() else partial.unlink(missing_ok=True)
            raise
        try:
            _settled(target.parent)
        except OSError:
            pass        # some network folders have no such thing
        shutil.rmtree(path) if path.is_dir() else path.unlink()


def _on_disk(copy):
    """Return once the other disk holds the copy: what it was made from is removed next, and a power loss must not take both."""
    from .monitoring import on_disk
    for folder, _, names in os.walk(copy) if copy.is_dir() else [(copy.parent, (), (copy.name,))]:
        files = [Path(folder) / name for name in names]
        # A link has nothing of its own to write, and Windows does this only for a file that may be written to.
        try:
            on_disk(*(file for file in files if not file.is_symlink() and (os.name != 'nt' or os.access(file, os.W_OK))))
        except OSError as error:
            if error.errno not in (errno.EINVAL, errno.ENOTSUP):        # some network folders cannot say it; the copy is whole
                raise


def _node_receipt(files):
    if not files:
        return None
    from .comfy_launcher_runtime import node_target
    try:
        return io_path(node_target(files)) / 'freevideo-launcher.json'
    except (OSError, ValueError):
        return None


def node_source(files):
    """The FreeVideo source a ComfyUI loads as a node: what an earlier launcher left in its custom_nodes, or None."""
    try:
        value = json.loads(_node_receipt(files).read_text(encoding='utf-8'))
        return value['source'] if isinstance(value.get('source'), str) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def runs_alone(source):
    """Whether a FreeVideo source opens on its own page service; an earlier one runs only inside ComfyUI."""
    return io_path(Path(source) / 'freevideo_engine' / 'page_environment.py').is_file()
