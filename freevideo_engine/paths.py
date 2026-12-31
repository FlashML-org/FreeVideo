"""User paths; importing the CLI or planner never initializes CUDA."""
import importlib
import os
from pathlib import Path
import sys
from .system import install_root


def data_root():
    return install_root()


def vdn_root():
    if chosen := os.environ.get('FREEVIDEO_VDN_ROOT'):
        return Path(chosen).expanduser()
    from .model_code import folder
    return folder(data_root())


def model_root():
    return Path(os.environ.get('FREEVIDEO_MODEL_ROOT', data_root() / 'models')).expanduser()


def installed_model_root():
    """The model folder setup recorded (models/vdn), unless explicitly overridden.

    Engine processes only receive FREEVIDEO_HOME, where model_root() means
    models/. Files setup downloads, such as the latent upscaler and sampling
    tables, live in the recorded folder.
    """
    if not os.environ.get('FREEVIDEO_MODEL_ROOT'):
        import json
        try:
            return Path(json.loads((data_root() / 'machine.json').read_text(encoding='utf-8'))['model_root']).expanduser()
        except (OSError, ValueError, KeyError, TypeError):
            from .portable import first_places          # an offline installation has no record before its first start
            if found := first_places(data_root()):
                return Path(found['model_root'])
    return model_root()


# The lead of the error when a file the engine needs cannot be looked at; the failure kind and card match it.
INSTALL_UNREADABLE = 'INSTALL_FOLDER_UNREADABLE:'


def _unreadable(error, folder, call):
    code = getattr(error, 'winerror', None)
    return RuntimeError('%s %s a folder in the installation (%s failed, %s): %s' % (
        INSTALL_UNREADABLE, 'Windows does not let FreeVideo read' if code == 5 else 'FreeVideo could not read', call,
        'WinError %d' % code if code else 'errno %s' % error.errno, folder))


def _installed(path):
    """Whether this file of the installation is there; a refusal to look is said as one, not as a crash."""
    try:
        return path.is_file()
    except OSError as error:
        raise _unreadable(error, path.parent, 'stat') from error


def _model_code_folders(root):
    """The folders Python lists to find the model code add_vdn puts in reach, outermost first."""
    return root, root / 'src', root / 'src/models', root / 'diffusers/src', root / 'diffusers/src/diffusers'


def model_code_listed(root=None):
    """Raise the refusal (INSTALL_UNREADABLE) when a folder the model code is imported from may be entered but not listed.
    Python finds a module by listing its folder and takes a refusal for an empty one: the files are seen one by one, and
    the import still ends in "No module named 'src'". A folder that is missing is not said here."""
    from .install_permissions import denied
    root = (root or vdn_root()).resolve()
    for folder in _model_code_folders(root):
        try:
            with os.scandir(folder):
                pass
        except OSError as error:
            if denied(error):
                raise _unreadable(error, folder, 'list') from error


def model_code_readable(root=None):
    """Whether this process can look at both files add_vdn needs and list the folders they are in (a refusal counts as no)."""
    root = (root or vdn_root()).resolve()
    try:
        model_code_listed(root)
        return _installed(root / 'src/models/hybrid_attention.py') and _installed(root / 'diffusers/src/diffusers/__init__.py')
    except RuntimeError:
        return False


def repair_model_code_permissions():
    """The person pressed Continue on the card for a model-code folder Windows refuses (INSTALL_UNREADABLE): give it
    the installation's permissions with their permission, then look at it again from this process.

    'done' only when the files can be read now; otherwise 'declined', 'refused' (outside the installation or a link)
    or 'failed'. Only the model-code folder inside the installation is ever changed (install_permissions)."""
    from . import install_permissions
    root = vdn_root().resolve()
    # Outermost first: only one this process may not list is named, one prompt for each (in practice one, a folder setup
    # moved into place: network.clone's checkout or install.prepare_diffusers's; what is in it takes its permissions).
    # Never the same one twice.
    layers, named = sorted({root / 'diffusers', *_model_code_folders(root)}, key=lambda path: len(path.parts)), []
    while (folder := install_permissions.refused_folder(layers)) is not None and folder not in named:
        named.append(folder)
        outcome = install_permissions.repair(folder, install_root())
        if outcome != 'done':
            return outcome
    # A folder listed while it was refused is empty to Python until its caches are dropped: the repair does not change its time.
    importlib.invalidate_caches()
    return 'done' if model_code_readable(root) else 'failed'


def add_vdn(root=None):
    root = (root or vdn_root()).resolve()
    if not _installed(root / 'src/models/hybrid_attention.py'):
        raise RuntimeError('VDN dependency is missing. Run freevideo setup or set FREEVIDEO_VDN_ROOT.')
    # Editable-install .pth files retain the original absolute checkout path.
    # Resolve the pinned sibling source explicitly when a workspace is mounted
    # or moved under a different prefix (for example a capacity container).
    diffusers = root / 'diffusers' / 'src'
    if not _installed(diffusers / 'diffusers/__init__.py'):
        raise RuntimeError('Patched Diffusers dependency is missing. Run freevideo setup --install-packages.')
    model_code_listed(root)     # before the first path is added: see repair_model_code_permissions on Python's caches
    for path in (root, diffusers):
        if str(path) not in sys.path:
            importlib.invalidate_caches()
            sys.path.insert(0, str(path))
    from .app_control import tolerate_blocked_scipy
    tolerate_blocked_scipy()
    from .fa4_guard import activate
    activate()
    return root


def base_path():
    return model_root() / 'h3-base'


def checkpoint_path():
    return model_root() / 'stage-dmd-step-250'


def comfy_root():
    value = os.environ.get('FREEVIDEO_COMFY_ROOT')
    return Path(value).expanduser() if value else data_root() / 'vendor' / 'ComfyUI'
