"""The process FreeVideo's pages and routes live in.

FreeVideo's own page service (page_service.py) installs itself here: its routes, app and folders. Route groups and
media code ask this module for them. Before one is installed (tests, the CLI) there is none.
"""
import logging
import os
from pathlib import Path

_installed = None


def install(server, folders):
    """Make `server` (routes, app, send_sync) and `folders` (FreeVideo's folders) the host for this process."""
    global _installed
    _installed = (server, folders)


def own():
    """True when FreeVideo's own page service is the host."""
    return _installed is not None


def server(load=True):
    """The HTTP host: its `routes`, `app` and `send_sync`. None when there is none yet (tests, the CLI).

    `load` is kept for callers that ask without waiting for a host; nothing is imported either way."""
    return _installed[0] if _installed is not None else None


def on_loop(server, callback):
    """Call callback(loop) with the event loop the host serves on: now when it is known (a route group registered from
    inside a running loop), else when aiohttp starts the host's app, as FreeVideo's own page service makes its loop only then. A loop taken at registration there would be one that never
    runs. Returns False when there is no loop to call it on and no app to wait for."""
    import asyncio
    loop = getattr(server, 'loop', None)
    if loop is None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
    if loop is not None:
        callback(loop)
        return True
    app = getattr(server, 'app', None)
    if app is None or app.frozen:
        return False

    async def started(app):
        callback(asyncio.get_running_loop())
    app.on_startup.append(started)
    return True


def background(server, factory, done=None):
    """Run the coroutine factory() as a task on the host's loop for as long as it serves (see on_loop); done(task)
    is called with the task once it is made, to keep it or cancel it later. Returns on_loop's answer."""
    def start(loop):
        task = loop.create_task(factory())
        if done is not None:
            done(task)
    return on_loop(server, start)


def folders():
    """Output, input, user and model folders; raises ImportError when there is no host yet."""
    if _installed is None:
        raise ImportError('no FreeVideo page service is installed')
    return _installed[1]


# The folders as the layout the works already sit in (ComfyUI's, kept so nothing moves): each under models/ unless named here with its own default
# folders; custom_nodes and datasets are in the ComfyUI folder itself. And ComfyUI's old names for two of them.
MODEL_FOLDERS = dict({name: (name,) for name in (
    'checkpoints', 'configs', 'loras', 'vae', 'clip_vision', 'style_models', 'embeddings', 'diffusers', 'vae_approx',
    'gligen', 'upscale_models', 'latent_upscale_models', 'hypernetworks', 'photomaker', 'classifiers', 'model_patches',
    'audio_encoders', 'background_removal', 'frame_interpolation', 'geometry_estimation', 'optical_flow', 'detection')},
    text_encoders=('text_encoders', 'clip'), diffusion_models=('unet', 'diffusion_models'),
    controlnet=('controlnet', 't2i_adapter'))
BASE_FOLDERS = ('custom_nodes', 'datasets')
LEGACY = {'unet': 'diffusion_models', 'clip': 'text_encoders'}
EXTRA_PATHS = 'extra_model_paths.yaml'


class Folders:
    """FreeVideo's folders under one base folder, laid out as ComfyUI lays them out so existing works stay where they are.

    Only what FreeVideo's routes read is here: output, input, user and the model folders it looks up by name. The model
    folders are ComfyUI's: its defaults (models/unet and models/clip too), and the folders the base folder's own
    extra_model_paths.yaml adds, as ComfyUI's main.py reads that file when the launcher starts ComfyUI there.
    """
    def __init__(self, base, models=None):
        self.base_path = str(Path(base).resolve())
        self.models_dir = str(Path(models).resolve() if models else Path(self.base_path) / 'models')
        self.folder_names_and_paths = {name: ([os.path.join(self.models_dir, part) for part in parts], set())
                                       for name, parts in MODEL_FOLDERS.items()}
        self.folder_names_and_paths.update({name: ([os.path.join(self.base_path, name)], set()) for name in BASE_FOLDERS})
        self.__file__ = str(Path(self.base_path) / 'folder_paths.py')
        self.extra_paths_error = None
        extra = Path(self.base_path) / EXTRA_PATHS
        if extra.is_file():
            try:
                self.add_extra_paths(extra)
            except Exception as error:  # noqa: BLE001 - a file ComfyUI itself may refuse: the defaults stay
                self.extra_paths_error = '%s: %s' % (type(error).__name__, error)
                logging.getLogger(__name__).warning('[FreeVideo] %s could not be read (%s); the default model folders are used.',
                                                    EXTRA_PATHS, type(error).__name__)

    def add_model_folder_path(self, name, path, is_default=False):
        """ComfyUI's folder_paths.add_model_folder_path: after the defaults, or first when `is_default`."""
        name = LEGACY.get(name, name)
        if name not in self.folder_names_and_paths:
            # A kind ComfyUI does not know: only the folders the file names, as in ComfyUI.
            self.folder_names_and_paths[name] = ([path], set())
            return
        paths = self.folder_names_and_paths[name][0]
        if path in paths:
            if is_default and paths[0] != path:
                paths.remove(path)
                paths.insert(0, path)
        elif is_default:
            paths.insert(0, path)
        else:
            paths.append(path)

    def add_extra_paths(self, config):
        """ComfyUI's utils/extra_config.load_extra_path_config, for one file."""
        import yaml
        with open(config, encoding='utf-8') as stream:
            value = yaml.safe_load(stream)
        here = os.path.dirname(os.path.abspath(config))
        for section in (value or {}).values() if isinstance(value, dict) else ():
            if not isinstance(section, dict):
                continue
            section = dict(section)
            base = section.pop('base_path', None)
            if isinstance(base, str):
                base = os.path.expandvars(os.path.expanduser(base))
                if not os.path.isabs(base):
                    base = os.path.abspath(os.path.join(here, base))
            else:
                base = None
            is_default = section.pop('is_default', False) is True
            for name, listed in section.items():
                lines = listed.split('\n') if isinstance(listed, str) else listed if isinstance(listed, list) else ()
                for line in lines:
                    if not isinstance(line, str) or not line:
                        continue
                    path = os.path.join(base, line) if base else line if os.path.isabs(line) else os.path.abspath(os.path.join(here, line))
                    self.add_model_folder_path(str(name), os.path.normpath(path), is_default)

    def ensure_folders(self):
        """Make the folders the pages write into (a new installation has none of them); a folder that cannot be made
        stays missing and the route that needs it says so."""
        for folder in (self.get_input_directory(), self.get_output_directory(), self.get_user_directory()):
            try:
                os.makedirs(folder, exist_ok=True)
            except OSError:
                pass

    def get_output_directory(self):
        return os.path.join(self.base_path, 'output')

    def get_input_directory(self):
        return os.path.join(self.base_path, 'input')

    def get_user_directory(self):
        return os.path.join(self.base_path, 'user')

    def get_folder_paths(self, name):
        known = self.folder_names_and_paths.get(LEGACY.get(name, name))
        return list(known[0]) if known else [os.path.join(self.models_dir, name)]

    def get_filename_list(self, name):
        found = []
        for folder in self.get_folder_paths(name):
            if not os.path.isdir(folder):
                continue
            for parent, _, files in os.walk(folder, followlinks=True):
                found += [os.path.relpath(os.path.join(parent, file), folder).replace(os.sep, '/') for file in files]
        return sorted(set(found))

    def get_full_path(self, name, filename):
        """The file of this name in one of the folders. Only the name must stay inside: a link or junction in the folder
        (models kept on another drive) is followed, as get_filename_list and ComfyUI follow it."""
        for folder in self.get_folder_paths(name):
            folder = os.path.abspath(folder)
            path = os.path.abspath(os.path.join(folder, filename))
            if path.startswith(os.path.join(folder, '')) and os.path.isfile(path):
                return os.path.realpath(path)
        return None

    def get_full_path_or_raise(self, name, filename):
        path = self.get_full_path(name, filename)
        if path is None:
            raise FileNotFoundError(f'Model in folder {name!r} with filename {filename!r} not found.')
        return path


def cli_args():
    """The host's listen address, port and TLS files (`listen`, `port`, `tls_keyfile`, `disable_metadata`)."""
    if _installed is None:
        raise ImportError('no FreeVideo page service is installed')
    return _installed[0].args
