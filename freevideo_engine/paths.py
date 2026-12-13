"""User paths; importing the CLI or planner never initializes CUDA."""
import os
from pathlib import Path
import sys
from .system import install_root


def data_root():
    return install_root()


def vdn_root():
    return Path(os.environ.get('FREEVIDEO_VDN_ROOT', data_root() / 'vendor' / 'vdn')).expanduser()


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
            pass
    return model_root()


# The lead of the error when a file the engine needs cannot be looked at; the failure kind and card match it.
INSTALL_UNREADABLE = 'INSTALL_FOLDER_UNREADABLE:'


def _installed(path):
    """Whether this file of the installation is there; a refusal to look is said as one, not as a crash."""
    try:
        return path.is_file()
    except OSError as error:
        code = getattr(error, 'winerror', None)
        raise RuntimeError('%s %s a folder in the installation (stat failed, %s): %s' % (
            INSTALL_UNREADABLE, 'Windows does not let FreeVideo read' if code == 5 else 'FreeVideo could not read',
            'WinError %d' % code if code else 'errno %s' % error.errno, path.parent)) from error


def add_vdn(root=None):
    root = (root or vdn_root()).resolve()
    if not _installed(root / 'src/models/hybrid_attention.py'):
        raise RuntimeError('VDN dependency is missing. Run freevideo setup or set FREEVIDEO_VDN_ROOT.')
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    # Editable-install .pth files retain the original absolute checkout path.
    # Resolve the pinned sibling source explicitly when a workspace is mounted
    # or moved under a different prefix (for example a capacity container).
    diffusers = root / 'diffusers' / 'src'
    if not _installed(diffusers / 'diffusers/__init__.py'):
        raise RuntimeError('Patched Diffusers dependency is missing. Run freevideo setup --install-packages.')
    if str(diffusers) not in sys.path:
        sys.path.insert(0, str(diffusers))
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
