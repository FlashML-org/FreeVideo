"""Where an installation's works, uploads, settings and models are, and which FreeVideo it runs.

The engine folder (FreeVideo-engine) holds programs and engine models. Beside it is the files folder: FreeVideo-files,
or the ComfyUI folder of an installation made when FreeVideo ran inside ComfyUI, where everything stays in place.
"""
import json
from pathlib import Path

from . import windows_names
from .long_paths import io_path, plain, plain_errors, resolved
from .monitoring import save

PROTOCOL = 1
FOLDER = 'FreeVideo-files'
ENGINE = 'FreeVideo-engine'
RECORD = 'installation.json'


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
    save(io_path(source) / 'comfyui.json', dict(installation=plain(engine)))
    save(io_path(engine) / 'launcher' / RECORD, dict(protocol=PROTOCOL, files=plain(files), source=plain(source),
                                                     engine_root=plain(engine)))


def recorded(engine, files=None):
    """dict(files, source) of the installation in `engine`, or None. An installation from when FreeVideo ran inside
    ComfyUI is read from what the launcher left in that ComfyUI's custom_nodes (`files`)."""
    engine = resolved(engine)
    for path in (io_path(engine) / 'launcher' / RECORD, _node_receipt(files)):
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
            if value.get('protocol') == PROTOCOL and resolved(value['engine_root']) == engine:
                return dict(files=plain(resolved(value.get('files') or files)), source=plain(resolved(value['source'])))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return None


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
