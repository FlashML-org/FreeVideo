"""Reuse Comfy's registered libraries and provision a separate engine environment.

Import/GET discovery is read-only. Only explicit inspect/install actions start
children. The existing installer owns content checks, consent, download recovery,
resource locks and readiness; this module does not run pip in ComfyUI.
"""
from collections import deque
import asyncio
import contextlib
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import time
import uuid

from . import device_rights, request_paths, windows_names
from .base_model import none_installed
from .log_tail import tail as log_tail
from .long_paths import io_path, resolved, plain, plain_text, plain_errors
from .comfy_bridge import installation, installation_root, source_root
from .environments import ENVIRONMENTS
from .desktop_runtime import Runner, preflight_json
from .comfy_environment import isolated_environment
from .local_models import library_roots
from .monitoring import save
from .setup_progress import ProgressState

OTHER_INSTALLATION = 'FREEVIDEO_HOME selects another installation. Change it before starting FreeVideo.'


def discover_libraries(folder_paths, environ=None):
    env = os.environ if environ is None else environ
    from .launcher_settings import saved_model_libraries
    candidates = saved_model_libraries() + [str(folder_paths.models_dir)]
    # folder_paths already incorporates extra_model_paths.yaml, including paths
    # registered by other nodes. No second, subtly different YAML parser.
    for name in ('diffusion_models', 'unet', 'checkpoints', 'text_encoders', 'clip', 'vae'):
        try:
            candidates.extend(folder_paths.get_folder_paths(name))
        except KeyError:
            pass
    cache = env.get('HF_HUB_CACHE') or env.get('HUGGINGFACE_HUB_CACHE')
    if not cache and env.get('HF_HOME'):
        cache = str(Path(env['HF_HOME']) / 'hub')
    modelscope = env.get('MODELSCOPE_CACHE')
    if not cache or not modelscope:
        # Optional cache discovery must also work in portable/service Windows
        # environments without USERPROFILE. Evaluate defaults only if needed.
        try:
            home_cache = Path.home() / '.cache'
        except (OSError, RuntimeError):
            pass
        else:
            cache = cache or str(home_cache / 'huggingface/hub')
            modelscope = modelscope or str(home_cache / 'modelscope/hub')
    candidates.extend(value for value in (cache, modelscope) if value)
    existing = []
    for value in candidates:
        try:
            path = io_path(Path(value).expanduser())
            if path.is_dir():
                existing.append(plain(path))
        except (OSError, RuntimeError):
            pass
    # A folder registered under several model types is listed once; finding
    # more than 64 folders keeps the first 64 rather than failing setup.
    return library_roots(list(dict.fromkeys(existing)), keep_first=True)


# The calibration encodes this once and every variant reads it, so the
# comparison excludes text encoding and both halves see one input.
FIRST_DOWNLOAD_SECONDS = 30.
CALIBRATION_PROMPT = ('A neon-lit alley after heavy rain. The camera drifts forward past '
                      'reflected signage while distant thunder rolls and footsteps echo '
                      'on wet stone.')


def inspection_failed(value):
    """The first line of a failed inspection: what ran, how it ended and how much the child printed.

    Only integers, fixed words and an exception class name, so a report keeps it whole however the rest is cut."""
    code, failed = value.get('returncode'), value.get('failed_with')
    parts = [value.get('action') if value.get('action') in ('plan', 'setup') else 'other']
    if isinstance(code, int):
        # Windows reports a crash as a large unsigned code; its hex form is the one people search for
        parts.append('exit %d' % code + (' (0x%08X)' % code if 0xFFFF < code <= 0xFFFFFFFF else ''))
    else:
        parts.append('no exit code')
    parts.append('%d output lines' % int(value.get('lines') or 0))
    if type(value.get('winerror')) is int:
        parts.append('Windows error %d' % value['winerror'])
    # A cancelled run never gets here: only a complete or failed plan is read, so cancelling is not a failure to report.
    if failed in ('TimeoutExpired', 'TimeoutError'):
        parts.append('timed out')
    if isinstance(failed, str) and failed.isidentifier() and len(failed) <= 60:
        parts.append(failed)
    return 'Setup inspection failed (%s)' % ', '.join(parts)


def launcher_here():
    """Whether the launcher that opened this page is there to be asked for something."""
    from .launcher_bridge import ENV, read_status
    bridge = os.environ.get(ENV)
    return bool(bridge) and read_status(bridge) is not None


def open_launcher_models():
    """Ask the launcher for the step that adds model files; it comes to the front there."""
    from .launcher_bridge import ENV, request
    if not launcher_here():
        raise ValueError('The FreeVideo launcher is not open')
    request(os.environ[ENV], 'models')
    return dict(asked=True)


def fetched_beside(plan, root):
    """Whether this setup can download its model beside the installation in use, which goes on making videos meanwhile (bootstrap
    --prefetch-only). Not where the files in use are repaired or replaced, nor where nothing can be made yet."""
    prepared = plan.get('prepared_model')
    if not prepared or plan.get('reuse_cache') or plan.get('replace_models') or not plan.get('model_download_bytes'):
        return False
    try:
        machine = json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))
        if not isinstance(machine, dict) or machine.get('ready') is not True:
            return False
        if none_installed(machine):
            from . import video_needs
            return video_needs.least(root, machine) == ''
        return bool(machine.get('cache')) and Path(machine['cache']).resolve() != Path(prepared['cache']).resolve()
    except (KeyError, OSError, TypeError, ValueError):
        return False


def videos_made():
    """Whether a video is being made in this service. The queue does not know one in parts while its descriptions are written, between
    its parts and while they are joined; what waits in line and is held back is not counted."""
    from . import comfy_chain
    from .tasks.activity import ACTIVITY
    return ACTIVITY.busy('video') or comfy_chain.RUNNER is not None and comfy_chain.RUNNER.working()


def engine_held(root):
    """Whether a video or another task still works with the engine of this installation: setup would be refused."""
    from .locking import runtime_lock
    path = io_path(os.environ.get('FREEVIDEO_LOCK_PATH') or Path(root) / 'engine.lock')
    if not path.is_file():
        return False
    try:
        with runtime_lock(path, inherit=False):
            return False
    except BlockingIOError:
        return True
    except OSError:
        return False


class SetupRunner(Runner):
    token = ''

    def prepare(self, action, root, env, progress):
        if os.name == 'nt' and action in ('plan', 'setup'):
            from .curl_windows import ensure_or_none
            executable = ensure_or_none(root, env, progress=progress, cancelled=self.cancelled.is_set)
            if executable is None:
                return env
            env = dict(env, FREEVIDEO_CURL=executable)
            # The PowerShell bootstrap also needs curl before Python exists.
            env['PATH'] = str(Path(executable).parent) + os.pathsep + env.get('PATH', os.defpath)
        return env

    def command(self, root, arguments):
        if os.name == 'nt':
            return super().command(root, arguments)
        if sys.platform == 'darwin':
            if getattr(sys, 'frozen', False):
                return [sys.executable, '--managed', str(self.source), '--root', str(root), *arguments]
            return [sys.executable, '-B', '-X', 'utf8', '-m', 'freevideo_engine.managed',
                    '--root', str(root), *arguments]
        return ['/bin/bash', str(self.source / 'freevideo'), '--root', str(root), *arguments]

    def environment(self, root):
        from .hf_auth import environment
        return environment(self.token, isolated_environment(root, self.source))


class Events:
    """A closed browser must not block a worker or grow a queue indefinitely."""
    def __init__(self):
        self.lock = threading.Lock()
        self.rows = deque(maxlen=128)
        self.progress = ProgressState()

    def put(self, row):
        with self.lock:
            if row[0] == 'progress':
                self.progress.update(row[1])
            self.rows.append(row)

    def reset(self):
        with self.lock:
            self.rows.clear()
            self.progress = ProgressState()

    def snapshot(self):
        with self.lock:
            return self.progress.snapshot()

    def drain(self):
        with self.lock:
            rows = list(self.rows)
            self.rows.clear()
        return rows


def own_files(root, files):
    """./setup.sh keeps works, uploads and settings in <engine>/FreeVideo-files (in <engine>/ComfyUI when that version
    installed a ComfyUI): that folder is the engine's own. So is the one the installation's own record names: FreeVideo
    already runs on it, and refusing it here would only stop its updates and repairs."""
    from .installed_files import FOLDER, recorded
    if io_path(files) == io_path(root) / FOLDER:
        return True
    if io_path(files) == io_path(root) / 'ComfyUI' and (io_path(files) / '.freevideo-comfy-source.json').is_file():
        return True
    found = recorded(root)
    return found is not None and io_path(found['files']) == io_path(files)


class Setup:
    @plain_errors
    def __init__(self, source, folder_paths, runner_factory=SetupRunner):
        self.source = Path(plain(resolved(source)))
        self.folder_paths = folder_paths
        self.events = Events()
        self.logs = self.source / '.freevideo' / 'comfy-setup'
        self.runner = runner_factory(self.source, self.events, self.logs)
        self.state = {'status': 'idle'}
        self.read_error = None, False
        self.plan = self.selection = None
        self.follower = None    # what waits for the installation that is checked for (later.py), and agreed to it
        self.token = secrets.token_urlsafe(32)
        # An installation in two steps (fetched_beside): None, 'fetch' while the model is downloaded beside the one in use,
        # 'turn' while the video in hand is finished; then the setup itself begins, by `then`.
        self.step = self.then = None
        self.stopped = False                # Stop was asked for while it downloaded
        self.lock = threading.RLock()       # the page's requests and the thread that goes on to the second step
        self.making = lambda: False         # whether a video is being made: told by register()
        from . import setup_under_way
        setup_under_way.page_setup(self.working_on)
        from .download_settings import Probe
        self.download_probe = Probe()

    def working_on(self):
        """The folder an installation runs in now, None while none does (a check or a measurement changes nothing)."""
        return self.selection['root'] if self.runner.busy and self.step != 'fetch' and self.selection and self.state.get('action') == 'setup' else None

    @property
    def busy(self):
        return self.runner.busy or self.step is not None

    def discovery(self, download_root=None):
        root = Path(self.selection['root']) if self.runner.busy and self.selection else installation_root(self.source)
        ready, detail, machine = False, '', None
        try:
            machine = installation(self.source)[1]
            ready = True
        except (OSError, ValueError) as error:
            detail = str(error)
        from .sampling_assets import total_bytes
        from .launcher_settings import extra_model_directories
        # Ready without the video model: a first installation puts in the engine alone, and an installation can be for images only.
        from . import video_needs
        # While the model is fetched beside, what makes the videos now is still all there is to say.
        changing = self.runner.busy and self.step != 'fetch'
        lacks = 'own' if machine is None else '' if changing or not none_installed(machine) else video_needs.least(root, machine)
        return dict(root=str(root), ready=ready, detail=detail, video_installed=machine is not None and (not none_installed(machine) if changing else not lacks), video_needs=lacks or '',
                    libraries=discover_libraries(self.folder_paths), extra_libraries=extra_model_directories(), token=self.token,
                    environment='Managed FreeVideo environment; ComfyUI packages are kept',
                    restart_required=False, downloads=self.downloads(download_root or root),
                    resources=self.resource_settings(), resources_damaged=self.resources_damaged(),
                    sampling_cache_bytes=total_bytes(), video_model=self.video_model(machine),
                    first_download_bytes=None if self.busy else video_needs.left(root, lacks) if lacks == 'shared' else self.first_download_bytes(root, machine))

    _first_download = (None, 0., None)      # the folder, when it was counted, how much

    def first_download_bytes(self, root, machine):
        """About what the video model's first download takes; None where it is installed, or where other model folders were chosen
        and only the check can say what it finds in them. Some hundred files are looked at, so an answer is kept for a while."""
        from .launcher_settings import saved_model_libraries
        if machine is not None and not none_installed(machine) or saved_model_libraries():
            return None
        kept, at, left = self._first_download
        if kept == str(root) and time.monotonic() - at < FIRST_DOWNLOAD_SECONDS:
            return left
        try:
            from .bootstrap import first_download_bytes
            left = first_download_bytes(root) or None
        except (KeyError, OSError, TypeError, ValueError):
            left = None
        self._first_download = (str(root), time.monotonic(), left)
        return left

    @staticmethod
    def video_model(machine):
        """The installed video model: its name and what it takes on disk — its base and checkpoint files, the text
        encoder it reads and the prepared cache generation runs from (each file once); None when there is none (an
        image-only installation) or the base and checkpoint cannot be read."""
        if not isinstance(machine, dict) or none_installed(machine):
            return None
        seen, total = set(), 0

        def count(path):
            nonlocal total
            for item in ([path] if path.is_file() else path.rglob('*')):
                if item.is_file():
                    st = item.stat()
                    if (st.st_dev, st.st_ino) not in seen:
                        seen.add((st.st_dev, st.st_ino))
                        total += st.st_size
        try:
            for key in ('base', 'checkpoint'):
                count(io_path(Path(machine[key])))
            if total <= 0:
                return None
            name = Path(machine['checkpoint']).name
        except (KeyError, OSError, TypeError, ValueError):
            return None
        # The encoder file and the prepared cache: counted when they can be read; the size above stands otherwise.
        extras = []
        if isinstance(machine.get('encoder'), str) and isinstance(machine.get('encoder_model_root'), str):
            # Where the engine reads it (encoder_prewarm's path, text_encoders/<encoder>), not a search for the name.
            from .encoder_prewarm import startup_files
            extras.append(lambda: [io_path(path) for path in startup_files(machine)])
        if isinstance(machine.get('cache'), str):
            extras.append(lambda: [io_path(Path(machine['cache']))])
        for paths in extras:
            try:
                for path in paths():
                    if path.exists():
                        count(path)
            except (OSError, TypeError, ValueError):
                pass
        return dict(bytes=total, name=name)


    @plain_errors
    def model_directories(self, value):
        if self.busy:
            raise ValueError('Wait for setup to finish before saving model folders')
        from .launcher_settings import model_directory_store
        choices = model_directory_store().save_model_directories(value.get('extra_libraries'))
        missing = []
        for path in choices:
            try:
                exists = io_path(Path(path).expanduser()).is_dir()
            except (OSError, RuntimeError):
                exists = False
            if not exists:
                missing.append(path)
        self.plan = None
        self.state.pop('plan_id', None)
        self.state.pop('plan', None)
        return dict(saved=True, extra_libraries=choices, missing_libraries=missing)

    def resource_settings(self, value=None):
        from .resource_settings import read, write, setting
        root = installation_root(self.source)
        backend = 'mps' if sys.platform == 'darwin' else 'cuda'
        field, _, label = setting(backend)
        if value is None:
            return read(root, backend=backend)
        if field not in value:
            raise ValueError('Specify automatic (null) or ' + label + ' in GiB')
        return write(root, value[field], backend=backend)

    def resources_damaged(self):
        from .resource_settings import damaged
        return damaged(installation_root(self.source))

    def preview_style(self, value=None):
        from .preview_style import read, write
        root = installation_root(self.source)
        if value is None:
            return read(root)
        return write(root, value.get('style'))

    def output_settings(self, value=None):
        from .output_settings import available, read, write
        root = installation_root(self.source)
        if value is None:
            return dict(read(root), available=available())
        return dict(write(root, value.get('ten_bit'), value.get('image_copy')), available=available())

    def downloads(self, root=None):
        from . import download_mirror, proxy
        from .download_settings import read
        root = Path(root or installation_root(self.source))
        preferences = read(root/'download-settings.json')
        return dict(preferences=preferences, mirror_said=download_mirror.last(root) if download_mirror.address(preferences) else '',
                    proxy_address=proxy.shown(), probe=self.download_probe.snapshot(), hf_token_set=bool(getattr(self.runner, 'token', '')))

    def download_token(self, value):
        from .hf_auth import validate
        if self.busy:
            raise ValueError('Stop setup before changing the token, then resume with retained downloads.')
        self.runner.token = validate(value.get('hf_token', ''))
        self.plan = None
        self.state.pop('plan_id', None)
        self.state.pop('plan', None)
        return dict(hf_token_set=bool(self.runner.token))

    def network_settings(self, value, *, probe=False):
        root=self.validate_root(value.get('root'))
        if self.runner.busy and self.selection and root!=Path(self.selection['root']):
            raise ValueError('Choose the active installation folder to switch its download')
        if probe:
            self.download_probe.start(root, getattr(self.runner, 'token', ''))
        else:
            if 'proxy_address' in value:
                from . import proxy
                try:
                    proxy.choose(value['proxy_address'])
                except ValueError:
                    return dict(self.downloads(root), proxy_address_wrong=True)      # nothing is saved; the page has its own words for it
            from .download_mirror import Refused
            from .download_settings import NUMBERS, NotUsable
            numbers = {name: value[name] for name in NUMBERS if name in value}
            if numbers:
                try:
                    self.download_probe.set_numbers(root, **numbers)
                except NotUsable as error:
                    return dict(self.downloads(root), number_wrong=dict(field=error.field, reason=error.reason))      # as above
            # A number alone is no choice of a source: that would stop the download under way and ask the source anew.
            if not numbers or any(name in value for name in ('source', 'proxy_mode', 'mirror')):
                try:
                    self.download_probe.select(root,value.get('source'),proxy_mode=value.get('proxy_mode'),mirror=value.get('mirror'))
                except Refused as error:
                    return dict(self.downloads(root), mirror_wrong=error.reason)         # as with the proxy's address
        return self.downloads(root)

    def compatibility_settings(self, value, action):
        from .compatibility import Store, installed_identity, check_installation
        root = self.validate_root(value.get('root') or str(installation_root(self.source)))
        identity = installed_identity(root)
        store = Store(root)
        if action == 'compatibility-check':
            result = self.compatibility_shown = check_installation(root)
        elif action == 'compatibility-save':
            result = store.set(identity, value.get('level'), value.get('automatic'), shown=getattr(self, 'compatibility_shown', None))
            self.compatibility_shown = result
        elif action == 'compatibility-ack':
            result = store.acknowledge(identity, value.get('notice_id'))
        else:
            raise ValueError('Unknown compatibility action')
        return result

    def _is_installation(self, value):
        """Whether `value` is this installation's own folder, as it was chosen or as it is shown."""
        chosen = os.environ.get('FREEVIDEO_HOME')
        return any(request_paths.same_text(value, own) for own in (chosen, installation_root(self.source)) if own)

    @plain_errors
    def validate_root(self, value, asked=False):
        """The installation folder `value` names. asked: it came in an address (GET), not from the person's own choice."""
        if not isinstance(value, str) or not value.strip() or len(value) > 4096:
            raise ValueError('Choose an engine installation folder')
        selected = os.environ.get('FREEVIDEO_HOME')
        # A folder on another computer is judged by its text first: resolving it already connects to that computer.
        if (asked or selected) and request_paths.on_network(value) and not self._is_installation(value):
            raise ValueError(OTHER_INSTALLATION if selected else 'Choose an engine installation folder')
        windows_names.check(value)     # looks whether the folder is there
        root = resolved(Path(value).expanduser())
        host = resolved(self.folder_paths.base_path)
        if root == Path(root.anchor) or ((root == host or root in host.parents) and not own_files(root, host)):
            raise ValueError('Use a dedicated FreeVideo folder, not the folder of your works or its parent')
        prefix = resolved(sys.prefix)
        # Refuse to pip into the interpreter that is running, and nothing more.
        # The earlier test asked whether the live interpreter lived anywhere
        # under `root/envs`, which is true of every working installation the
        # product builds: comfy_host puts ComfyUI in `root/envs/comfyui-<key>`
        # beside the engine's own env. So updating an installed FreeVideo from
        # inside its own ComfyUI was refused as "the active environment", with
        # nothing wrong and nothing to change. Only the engine's own
        # environment names are its install target; a ComfyUI sibling is not.
        engine_envs = {(root / 'envs' / name).resolve() for name in ENVIRONMENTS}
        if root == prefix or prefix in root.parents or prefix in engine_envs:
            raise ValueError('FreeVideo cannot install packages into the environment it is '
                             'running in. Run setup from the FreeVideo launcher instead of this panel.')
        if selected and resolved(installation_root(self.source)) != root:
            raise ValueError(OTHER_INSTALLATION)
        return Path(plain(root))

    @plain_errors
    def inspect(self, value):
        self.status()
        if self.busy:
            raise ValueError('FreeVideo setup is already running')
        root = self.validate_root(value.get('root'))
        from .bootstrap import offline_installation
        if offline_installation(root):
            return self.inspect_offline(root)
        extra = value.get('extra_libraries', [])
        skipped = value.get('skip_libraries', [])
        if (not isinstance(extra, list) or not isinstance(value.get('copy', False), bool) or not isinstance(skipped, list)
                or any(not isinstance(path, str) for path in skipped)):
            raise ValueError('Invalid setup choices')
        # Folders the user chose are validated and kept first; folders found
        # automatically fill the remaining places. A folder the person chose to skip (it held too much to check) is
        # left out of this check only; nothing is saved.
        chosen = library_roots(extra, skip_missing=True)
        libraries = library_roots(chosen + discover_libraries(self.folder_paths), keep_first=True)
        if skipped:
            left_out = set(library_roots(skipped, skip_missing=True))
            libraries = [path for path in libraries if path not in left_out]
        io_path(self.logs).mkdir(parents=True, exist_ok=True)
        manifest = self.logs / ('libraries-' + uuid.uuid4().hex + '.json')
        # The plan worker adds the saved model folders itself, so the folders to skip travel in the manifest too; the
        # installation that follows this check runs with the same manifest.
        save(manifest, dict(version=1, roots=libraries, **({'skip': skipped} if skipped else {})))
        # A download that cannot resume (for example a Xet partial) starts again
        # instead of pausing every retry; the old partial is set aside.
        arguments = ['setup', '--reuse-models-manifest', str(manifest), '--allow-model-restart']
        if isinstance(value.get('sampling_caches'), bool):
            arguments.append('--sampling-caches' if value['sampling_caches'] else '--no-sampling-caches')
        if value.get('prepared_format') in ('int8', 'fp8'):
            arguments += ['--prepared-format', value['prepared_format']]
        if value.get('copy'):
            arguments.append('--copy-existing-models')
        if value.get('download_list'):
            arguments.append('--download-list')
        if value.get('only') in ('image', 'engine', 'shared'):
            arguments += ['--only', value['only']]
            if value['only'] == 'image' and value.get('image_choice') in ('h3', 'qwen'):
                arguments += ['--image-choice', value['image_choice']]
        self.selection = dict(root=str(root), arguments=arguments)
        self.follower = value['later'] if isinstance(value.get('later'), str) else None
        self.plan = None
        self.state = dict(status='running', action='plan', libraries=libraries)
        self.events.reset()
        self.runner.start('plan', root, [*arguments, '--plan', '--json'])
        return self.status()

    def inspect_offline(self, root):
        """An installation from offline packages is not installed over: its own list of files says what it lacks, and the launcher
        adds that. A model fetched here would not be in the list and would be gone at the next start."""
        from .bootstrap import OFFLINE_REFUSAL
        from .portable import lacking, manifest
        package = root.parent
        models, others = lacking(package)
        video = manifest(package).get('engine_only') is not True
        self.plan = None
        self.state = dict(status='complete', action='plan', plan_id=uuid.uuid4().hex)
        if video and not models and not others:
            self.state['ready'] = True
        else:
            self.state['plan'] = dict(errors=[OFFLINE_REFUSAL], offline=dict(
                video=video, models=len(models), bytes=sum(row['bytes'] for row in models), environment=len(others), launcher=launcher_here()))
        self.events.reset()
        return self.status()

    @plain_errors
    def bind(self, root):
        root = self.validate_root(root)
        installation(self.source, dict(os.environ, FREEVIDEO_HOME=str(root)))
        config = io_path(self.source) / 'comfyui.json'
        value = json.loads(config.read_text(encoding='utf-8')) if config.is_file() else {}
        value['installation'] = str(root)
        save(config, value)

    def install(self, value):
        self.status()
        if self.busy or not self.plan or value.get('plan_id') != self.state.get('plan_id'):
            raise ValueError('Inspect this installation again before installing')
        if value.get('accept_licenses') is not True or self.plan.get('errors'):
            raise ValueError('Review the plan and accept its model/toolkit licenses first')
        # Inputs are held server-side; the browser cannot swap paths after consent.
        receipt = self.logs / ('approved-' + uuid.uuid4().hex + '.json')
        save(receipt, self.plan)
        selection = self.selection
        arguments = [*selection['arguments'], '--plain', '--yes', '--accept-model-license', '--approved-plan', str(receipt)]
        beside = fetched_beside(self.plan, selection['root'])
        self.plan = None  # Consent cannot be replayed, even if a worker fails.
        with self.lock:
            if beside:
                self.state = dict(status='running', action='setup')
                self.events.reset()
                self.step, self.then, self.stopped = 'fetch', (selection['root'], arguments), False
                self.runner.start('setup', selection['root'], [*arguments, '--prefetch-only'])
                threading.Thread(target=self._go_on, name='freevideo-setup-second-step', daemon=True).start()
            else:
                self._set_up(selection['root'], arguments)
        return self.status()

    def downloads_beside(self):
        """Whether the setup that was reviewed downloads beside the installation in use: nothing has to stop for it yet."""
        return bool(self.plan and self.selection and fetched_beside(self.plan, self.selection['root']))

    def _set_up(self, root, arguments, released=None):
        # Setup replaces engine packages. The resident worker keeps the ones it loaded after a video (on Windows
        # SageAttention's .pyd files cannot then be removed or replaced, and uv stops with "failed to rename file"),
        # so it is closed first, as the launcher stops its idle ComfyUI before setup and as calibrate does.
        from . import setup_under_way
        setup_under_way.begins()
        released = self._release_workers() if released is None else released
        self.state = dict(status='running', action='setup', released=released)
        self.events.reset()
        self.runner.start('setup', root, arguments)

    def _go_on(self, sleep=time.sleep):
        """The second step, whether or not a page is open: when the files are there no other video begins, the one in hand is
        finished, and then the setup starts. Stop, or a download that failed, ends it with the installation as it was."""
        from . import setup_under_way
        with contextlib.ExitStack() as turn:
            self._second_step(turn, setup_under_way, sleep)

    def _second_step(self, turn, setup_under_way, sleep):
        said = False
        while True:
            sleep(1)
            with self.lock:
                self.status()
                if self.step is None:
                    return
                if self.step != 'turn':
                    continue
                try:
                    if not said:            # to the page's own process too, where this one is the launcher
                        said = True
                        with contextlib.suppress(OSError):
                            turn.enter_context(setup_under_way.turn(self.then[0]))
                        continue            # the queue asks once a second: what it had just let through is seen at the next look
                    if self.making():
                        continue
                    root, arguments = self.then
                    # At every look, not once: a worker that was started meanwhile would keep the packages loaded.
                    released = self._release_workers()
                    if engine_held(root):       # by a video on another card, or a worker that is still closing
                        continue
                    self._set_up(root, arguments, released)
                    self.state['stage'] = 'install'
                except Exception as error:      # noqa: BLE001 - nobody else would end the wait, or say why
                    self.state = dict(status='failed', action='setup', error=plain_text(error))
                self.step = self.then = None
                return

    def cancel(self, reason='stop'):
        with self.lock:
            if self.step == 'turn':         # nothing runs: the files stay for the next time
                self.step = self.then = None
                self.state = dict(self.state, status='cancelled')
            else:
                self.stopped = self.step == 'fetch'
                self.runner.cancel(reason)
            return self.status()

    def calibrate(self, value):
        """Start the placement sweep on the same worker the installer uses.

        It is a measurement, not a change: nothing it produces alters this
        installation's placement. It can run for hours, so it goes to the
        background runner and reports through the same status the panel already
        polls, and it refuses to start beside queued generation work rather
        than competing with it for the card.
        """
        if sys.platform == 'darwin':
            # The sweep measures NVIDIA cards; a Mac generates through its own backend and has nothing to measure here.
            raise ValueError('Needs an NVIDIA graphics card')
        state = self.status()
        # Order matters: a machine with no installation cannot calibrate no
        # matter how idle the worker is, and being told to wait for a task it
        # never started sends it looking for the wrong thing.
        root = installation_root(self.source)
        if not root or not Path(root).is_dir():
            raise ValueError('Install FreeVideo first. The placement test measures an '
                             'installed engine; it cannot run before setup finishes.')
        if self.busy:
            # Name what is running. The panel shows its progress, and a user
            # who reads only this message otherwise has nothing to wait for.
            running = {'plan': 'the installation check', 'setup': 'the installation',
                       'calibrate': 'a placement test'}.get(
                           state.get('action'), state.get('action') or 'a setup task')
            raise ValueError('Wait for %s to finish; its progress is in this panel.' % running)
        repeats = value.get('repeats', 1)
        if type(repeats) is not int or not 1 <= repeats <= 4:
            raise ValueError('Repeats must be a whole number from 1 to 4')
        prompt = str(value.get('prompt') or CALIBRATION_PROMPT).strip()
        if not prompt:
            raise ValueError('Enter a prompt for the calibration to encode')
        run = self.logs / ('calibration-' + uuid.uuid4().hex)
        run.mkdir(parents=True, exist_ok=True)
        (run / 'prompt.txt').write_text(prompt, encoding='utf-8')
        arguments = ['calibrate', '--prompt-file', str(run / 'prompt.txt'),
                     '--out', str(run / 'report'), '--repeats', str(repeats)]
        # Hand the child a free card and a free lease, exactly as generation
        # does. The resident worker holds the lease while it works and the idle
        # prewarmer takes it between requests, and ComfyUI keeps its own models
        # resident: releasing only the first two left a 16 GiB RTX 5060 Ti with
        # ComfyUI's weights still on the card, and the text encoder died in
        # dequantize_int8_embedding with CUDA out of memory before any
        # measurement ran. The same prompt encodes in two and a half minutes on
        # a card that size when it is actually free. Best effort and in this
        # order: the workers exit first, so emptying the cache afterwards
        # returns what they held.
        released = self._release_workers()
        self.state = dict(status='running', action='calibrate', run=str(run),
                          released=released)
        self.events.reset()
        self.runner.start('calibrate', str(root), arguments)
        return self.status()

    def _release_workers(self):
        """Stop the idle prewarm and close the resident worker, best effort. Returns what was released, and the
        type of any error."""
        released = []
        for name, release in (('idle_prewarm', self._stop_idle_prewarm),
                              ('resident_worker', self._close_resident_worker)):
            try:
                release()
                released.append(name)
            except Exception as error:
                released.append('%s failed: %s' % (name, type(error).__name__))
        return released

    def _stop_idle_prewarm(self):
        from . import source_bytecode
        from .background_compile import COMPILE
        from .encoder_prewarm import IDLE
        source_bytecode.give_way(lambda: self.runner.busy)
        COMPILE.stop()
        IDLE.stop()

    def _close_resident_worker(self):
        from .resident_process import OWNER
        from .video_part import PART
        PART.quit()
        OWNER.close()

    @plain_errors
    def status(self):
        with self.lock:
            return self._status()

    def _status(self):
        for kind, value in self.events.drain():
            if kind == 'done' and self.step == 'fetch' and self.stopped and value['status'] == 'complete':
                value = dict(value, status='cancelled')         # it ended in the moment Stop was pressed
            if kind == 'started':
                self.state['log'] = value
            elif kind == 'progress':
                self.state['progress'] = value
            elif kind == 'log':
                self.state['tail'] = log_tail(self.state.get('tail', '') + value, 8192)
            elif kind == 'done' and self.step == 'fetch' and value['status'] == 'complete':
                self.step = 'turn'
                from . import setup_under_way
                setup_under_way.begins()
            elif kind == 'done':
                self.step = self.then = None
                self.state.update({key: value[key] for key in ('status', 'action', 'error', 'wall_seconds', 'log')})
                if value['status'] == 'failed' and not value.get('error'):
                    # Older/bootstrap failures may not emit a structured error.
                    # Recover the complete retained output once, after exit.
                    try:
                        self.state['error'] = plain_text((io_path(value['log']) / 'launcher.log').read_text(encoding='utf-8', errors='replace'))
                    except OSError:
                        self.state['error'] = value.get('output') or self.state.get('tail', '')
                if value['action'] == 'plan' and value['status'] in ('complete', 'failed'):
                    try:
                        self.plan = preflight_json(value['output'])
                        self.state.update(plan=self.plan, plan_id=uuid.uuid4().hex)
                        if value['status'] == 'failed':
                            if (value.get('returncode') == 1 and not value.get('error') and not value.get('failed_with')
                                    and self.plan.get('errors')):
                                # The check ran to its end and listed what stands in the way of installing (it exits 1
                                # then): the page shows that list. The whole log is not an error to show or report.
                                self.state.update(status='complete', error=None)
                            else:
                                # A plan was printed, then the check failed anyway: say first how it ended.
                                self.state['error'] = inspection_failed(value) + '\n' + (self.state.get('error') or '')
                    except ValueError:
                        self.state.update(status='failed', error=inspection_failed(value) + '\n' +
                                          (self.state.get('error') or value.get('output', '')))
                elif value['action'] == 'setup' and value['status'] == 'complete':
                    try:
                        self.bind(value['root'])
                        self.state['ready'] = True
                    except (OSError, ValueError) as error:
                        self.state.update(status='failed', error=plain_text(error))
        return dict(self.state, **self.events.snapshot(), busy=self.busy, interrupted=self._interrupted(),
                    **({'stage': self.step} if self.step else {}))

    def _interrupted(self):
        """Whether the failure on show is only a broken download; read from the error's text once, as the page asks often."""
        error = self.state.get('error') if self.state.get('status') == 'failed' else None
        if not error:
            return False
        if self.read_error[0] != error:
            from .failure_details import download_interrupted
            self.read_error = error, download_interrupted(error)
        return self.read_error[1]


def register():
    from aiohttp import web
    from . import host
    folder_paths = host.folders()
    from .steward import STEWARD
    server = host.server()
    if server is None or getattr(server, '_freevideo_setup', None) is not None:
        return
    setup = Setup(source_root(), folder_paths)
    server._freevideo_setup = setup
    setup.making = videos_made
    from . import setup_under_way
    from .comfy_bridge import installation_root
    setup_under_way.tell(installation_root, videos_made)

    @server.routes.get('/freevideo/setup')
    async def info(request):
        here = device_rights.may_change(request)
        try:
            root=setup.validate_root(request.query['root'], asked=True) if here and request.query.get('root') else None
            # Some hundred files are looked at, and what the computer is may have to be asked for: other requests do not wait for it.
            value = dict(discovery=await asyncio.to_thread(setup.discovery, root), task=setup.status())
            return web.json_response(value if here else device_rights.setup_view(value))
        except (OSError, ValueError) as error:
            return web.json_response({'error': str(error)}, status=400)

    @server.routes.post('/freevideo/setup/{action}')
    async def action(request):
        # Same-origin clients must first read the per-process token. Blind
        # cross-site forms cannot trigger filesystem changes or installations.
        if not secrets.compare_digest(request.headers.get('X-FreeVideo-Setup', ''), setup.token):
            return web.json_response({'error': 'Reload the setup panel'}, status=403)
        if request.match_info['action'] in device_rights.SETUP and not device_rights.may_change(request):
            return device_rights.refused()
        try:
            value = await request.json()
            if not isinstance(value, dict):
                raise ValueError('Invalid setup request')
            if not device_rights.may_change(request):
                value.pop('root', None)     # another device names no folder of this computer
            name = request.match_info['action']
            if name == 'inspect':
                result = setup.inspect(value)
            elif name == 'model-directories':
                result = setup.model_directories(value)
            elif name in ('network-probe','network-source'):
                result = setup.network_settings(value,probe=name=='network-probe')
            elif name == 'network-token':
                result = setup.download_token(value)
            elif name == 'resources':
                result = setup.resource_settings(value)
            elif name == 'preview-style':
                result = setup.preview_style(value)
            elif name == 'keep-awake':
                from .keep_awake import choose
                result = choose(installation_root(setup.source), value.get('enabled'))
            elif name == 'idle-models':
                from .idle_release import choose
                result = choose(installation_root(setup.source), value.get('minutes'))
            elif name == 'cards':
                from .tasks.engine_pool import choose_card
                result = choose_card(value.get('device'), value.get('use'))
            elif name == 'output-settings':
                result = setup.output_settings(value)
            elif name == 'calibrate':
                if STEWARD.video_busy(server):
                    raise ValueError('Finish or cancel queued requests before calibrating')
                result = setup.calibrate(value)
            elif name in ('compatibility-check', 'compatibility-save', 'compatibility-ack'):
                # It waits for databases that another process may be writing, some seconds each: other requests do not wait for it.
                result = await asyncio.to_thread(setup.compatibility_settings, value, name)
            elif name == 'install':
                from . import setup_under_way
                # One that first downloads beside the model in use waits for its turn by itself (Setup._go_on).
                if (STEWARD.video_busy(server) and not setup_under_way.waiting()
                        and not setup.downloads_beside()):
                    raise ValueError('Finish or cancel queued requests before installing')
                result = setup.install(value)
            elif name == 'use':
                if setup.busy:
                    raise ValueError('Wait for setup to finish')
                setup.bind(value.get('root', ''))
                result = await asyncio.to_thread(setup.discovery)
            elif name == 'launcher-models':
                result = open_launcher_models()
            elif name == 'cancel':
                setup.cancel()
                waits = getattr(server, '_freevideo_later', None)
                if waits is not None:       # the videos that were to follow this download
                    from .later import brought
                    await asyncio.to_thread(waits.let_go, *brought((setup.selection or {}).get('arguments', ())))
                result = setup.status()
            else:
                raise ValueError('Unknown setup action')
            return web.json_response(result)
        except (OSError, ValueError, RuntimeError) as error:
            return web.json_response({'error': str(error)}, status=400)
