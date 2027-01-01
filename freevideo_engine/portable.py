"""Relocatable offline bundle initialization; the GUI never imports Torch."""
import argparse
from contextlib import contextmanager
import functools
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import time
import traceback

from . import kept_records
from .monitoring import save
from .long_paths import io_path, resolved, plain, plain_data, plain_text
from .runtime_alias import checked_real_path


@contextmanager
def child_lease(descriptor):
    from .locking import LOCK_ENV
    previous = os.environ.get(LOCK_ENV)
    os.environ[LOCK_ENV] = str(descriptor)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(LOCK_ENV, None)
        else:
            os.environ[LOCK_ENV] = previous


def bundle_name(name):
    """The lexical rules for a file inside a bundle, without touching the disk.

    Inventories list ~58,000 files; resolving each (inside) opens it on Windows.
    """
    if (not isinstance(name, str) or not name or '\\' in name or ':' in name
            or PurePosixPath(name).is_absolute() or any(p in ('', '.', '..') for p in name.split('/'))):
        raise ValueError('Invalid bundle path: ' + str(name))
    return name


def inside(root, name):
    bundle_name(name)
    root = resolved(root)
    path = root / name
    if any(p.is_symlink() or (hasattr(p, 'is_junction') and p.is_junction())
           for p in [path, *path.parents] if p != root and root in p.parents):
        raise ValueError('Bundle files must not redirect outside their directory: ' + name)
    if root not in resolved(path).parents:
        raise ValueError('Bundle path escapes its directory: ' + name)
    return Path(plain(path))


def listing(root):
    """Size and modification time of every file under root, from one directory walk.

    Directory entries carry both, so on Windows no file is opened; opening
    each of ~58,000 files (for stat or its NTFS change time) took minutes under
    real-time scanning. Links are refused.
    """
    root = os.path.join(str(resolved(checked_real_path(root))), '')
    found, pending = {}, [root]
    while pending:
        current = pending.pop()
        try:
            entries = os.scandir(current)
        except FileNotFoundError:
            continue
        with entries:
            for entry in entries:
                if entry.is_symlink() or entry.is_junction():
                    raise ValueError('Bundle files must not redirect outside their directory: ' + plain_text(entry.path))
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    info = entry.stat(follow_symlinks=False)
                    found[entry.path[len(root):].replace(os.sep, '/')] = [info.st_size, info.st_mtime_ns]
    return found


def manifest(root):
    value = json.loads((io_path(root) / 'portable.json').read_text(encoding='utf-8'))
    if value.get('schema_version') != 1 or value.get('variant') not in ('rowwise', 'per_tensor', 'int8_convrot'):
        raise ValueError('Invalid FreeVideo portable bundle')
    seen = set()
    for row in value['files']:
        # Links anywhere in the bundle are refused by the directory walk in verify.
        bundle_name(row['path'])
        if row['path'].casefold() in seen or type(row['bytes']) is not int or row['bytes'] < 0:
            raise ValueError('Invalid or duplicate bundle file')
        seen.add(row['path'].casefold())
        if len(row['sha256']) != 64 or any(c not in '0123456789abcdef' for c in row['sha256']):
            raise ValueError('Invalid bundle checksum')
    files_folder(root, value)
    for name in ('python', 'source', 'vdn', 'model_root', 'encoder_root', 'cache'):
        inside(root, value[name])
    return value


def verify(root, value, progress=lambda **kw: None):
    """Hash a file only when it is not as last verified (size, modification time)."""
    from .network import hash_file
    root = resolved(checked_real_path(root))
    ledger = root / 'engine' / 'portable-verified.json'
    try:
        prior = json.loads(ledger.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        prior = {}
    present = listing(root)
    stamps = {}
    total = sum(r['bytes'] for r in value['files'])
    done, started, last_event = 0, time.monotonic(), [0.]
    def report(detail, current=0):
        elapsed = time.monotonic()-started
        if elapsed-last_event[0] >= .2:
            last_event[0] = elapsed
            progress(stage='verify', done=done+current, total=total, detail=detail,
                     elapsed_seconds=elapsed, bytes_per_second=(done+current)/max(.001, elapsed))
    for row in value['files']:
        found = present.get(row['path'])
        if found is None or found[0] != row['bytes']:
            if found is not None and row['path'].startswith('models/'):
                raise ValueError('Bundled model file has incorrect size: ' + row['path'])
            raise ValueError('Missing or incomplete bundled file: ' + row['path'])
        stamp = dict(bytes=found[0], mtime_ns=found[1], sha256=row['sha256'])
        entry = prior.get(row['path'])
        # Earlier ledgers kept more fields; size, time and digest decide.
        known = isinstance(entry, dict) and all(entry.get(k) == v for k, v in stamp.items())
        if not known or found[1] >= time.time_ns()-10**9:
            path = io_path(inside(root, row['path']))
            if hash_file(path, discard_cache=True, progress=lambda current, length: report(row['path'], current)) != row['sha256']:
                raise ValueError('Bundled file failed verification: ' + row['path'])
            info = path.stat()
            if [info.st_size, info.st_mtime_ns] != found:
                raise ValueError('Bundled file changed during verification: ' + row['path'])
        stamps[row['path']] = stamp
        done += row['bytes']
        report(row['path'])
    save(ledger, stamps, durable=True)
    progress(stage='verify', done=total, total=total, detail='All bundled files verified')


def environment(root, value, environ=None):
    from .comfy_environment import isolated_environment
    root = resolved(root)
    env = isolated_environment(Path(plain(root/'engine')), Path(plain(inside(root, value['source']))), environ)
    env.update(FREEVIDEO_MODEL_ROOT=plain(inside(root, value['model_root'])),
               FREEVIDEO_VDN_ROOT=plain(inside(root, value['vdn'])),
               FREEVIDEO_COMFY_ROOT=plain(files_folder(root, value)),
               FREEVIDEO_COMPILER_CACHE=plain(root/'engine/cache'),   # where this package has always kept compiled kernels
               HF_HOME=plain(root/'engine/cache/huggingface'),
               HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1')
    # Bundled Python/Triton provide their DLLs and compiler. An unrelated CUDA
    # installation or build compiler must not override this sealed runtime.
    for key in ('PYTHONHOME', 'CUDA_HOME', 'CUDA_PATH', 'CC', 'CXX'):
        env.pop(key, None)
    python = inside(root, value['python']).parent
    env['PATH'] = os.pathsep.join([plain(python), plain(python/'Scripts'), plain(python/'Lib/site-packages/bin'), env.get('PATH', '')])
    from .triton_compat import environment as compiler_environment
    return compiler_environment(Path(plain(root/'engine')), env)


def own_environment(root, value):
    """environment() for the process that sets it on itself.

    A process started from the runtime's short folder (launch_view) names the
    runtime through that folder, as the environment it was started with did:
    what it starts with the inherited environment imports and loads from there.
    """
    from .triton_compat import own_temporary_environment
    own_temporary_environment(Path(plain(root)) / 'engine')
    from .execution_paths import execution_environment
    return execution_environment(environment(root, value))


def video_part(root, value):
    """What an installation's record says of the video model of this package's list: where it is, or that there is none yet."""
    if value.get('engine_only') is True:
        return dict(video_model=False, engine_only=True)
    return dict(cache=str(inside(root, value['cache'])))


def follow_list(engine):
    """Let the installation's record name the video model that came into this package after its last start. Until the next start wrote
    the record anew, it said that there is none, and the model was offered for download once more. True when that was changed. Never
    raises: the next start writes the same."""
    from .base_model import none_installed
    engine = Path(engine)
    try:
        if engine.name != 'engine' or not kept_records.offline(engine.parent):
            return False
        file = engine / 'machine.json'

        def without_video():
            saved = json.loads(io_path(file).read_text(encoding='utf-8'))
            # One whose own model is another's says the same two things of it, for earlier versions (own_record): it is left alone.
            return saved if saved.get('portable') is True and saved.get('engine_only') is True and none_installed(saved) else None
        if without_video() is None:
            return False
        root = resolved(engine.parent)
        value = manifest(root)
        if value.get('engine_only') is True or lacking(root)[0]:
            return False
        said = plain_data(dict(video_part(root, value), prepared_format='int8_convrot' if value['variant'] == 'int8_convrot' else 'fp8'))
        # Read again right before it is written: a download may have named another model meanwhile, which stays.
        saved = without_video()
        if saved is None:
            return False
        for name in ('video_model', 'engine_only'):
            saved.pop(name, None)
        save(file, dict(saved, **said), durable=True)
        kept_records.mend(engine)
        return True
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def configuration(root, value, hardware):
    root = resolved(root)
    from .prepared_model import preferred_format
    # The GPU's own FP8 granularity, and int8 where it is the faster format.
    allowed = {'per_tensor' if hardware.capability[0] >= 10 else 'rowwise'}
    if preferred_format(hardware) == 'int8_convrot':
        allowed.add('int8_convrot')
    engine_only = value.get('engine_only') is True  # no video model yet: nothing here has to match this GPU's format
    if hardware.capability < (8, 0) or (value['variant'] not in allowed and not engine_only):
        raise ValueError('This GPU needs the %s bundle; this archive contains %s. No models were downloaded or changed.'
                         % (' or '.join(sorted(allowed)), value['variant']))
    from . import __version__
    spec = json.loads((io_path(__file__).with_name('dependencies.json')).read_text(encoding='utf-8'))
    models = inside(root, value['model_root'])
    prepared_format = 'int8_convrot' if (preferred_format(hardware) if engine_only else value['variant']) == 'int8_convrot' else 'fp8'
    return plain_data(dict(schema_version=1, root=str(root/'engine'), source=str(inside(root, value['source'])),
        environment_layout='unified', system=hardware.system, engine_version=__version__,
        python=str(inside(root, value['python'])), comfy_python=str(inside(root, value['python'])),
        comfy_root=plain(files_folder(root, value)), vdn_root=plain(inside(root, value['vdn'])),
        model_root=str(models), encoder_model_root=str(inside(root, value['encoder_root'])),
        base=str(models/'h3-base'), checkpoint=str(models/'stage-dmd-step-250'),
        **video_part(root, value), encoder=spec['models']['encoder_file'].split('/')[-1],
        prepared_format=prepared_format,
        model_paths=str(root/'engine/encoder-paths.yaml'), kernel_capabilities=str(root/'engine/kernel-capabilities.json'),
        gpu_uuid=hardware.gpu_uuid, gpu_name=hardware.gpu_name, model_revision=spec['models']['vdn_revision'],
        vram_gib=None, ram_gib=None, ready=False, portable=True,
        portable_revision=value['source_commit'], setup_run=str(root/'engine/portable-runs'),
        platform_validation='Local kernel checks only; full-video diagnostics remain separate.'))


def kernel_receipt():
    from .kernel_capabilities import receipt_path
    try:
        receipt = json.loads(io_path(receipt_path()).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}   # none yet, or cut off while it was written: the checks are made again
    return receipt if isinstance(receipt, dict) else {}


def int8_passed(receipt):
    """Whether the saved checks let the int8 kernels run here: True, False, or None when they did not find out.

    As for the other kernels, one that passed before stays in use when this check only ran out of memory or time."""
    from .kernel_capabilities import import_failed, stands, undecided
    row = next((row for row in receipt.get('kernel_probes', []) if row.get('backend') == 'linear-int8'), None)
    if row is None:
        return None
    if row.get('status') == 'complete' or stands(row, receipt):
        return True
    return None if undecided(row) or import_failed(row) else False


def moved_models(root, record):
    """The models named beside, when the whole package was copied elsewhere since `record` was written: their paths
    follow it. One whose weights did not come along is not named any more."""
    models, engine = record.get('models'), record.get('root')     # configuration() writes the package's engine folder
    if not models or not engine:
        return {}
    was, root = Path(engine).parent, Path(plain(root))      # the record's paths are written without the long-path prefix
    if was == root:
        return {}

    def follow(entry):
        if isinstance(entry, dict):
            return {key: follow(item) for key, item in entry.items()}
        if isinstance(entry, str) and Path(entry).is_absolute() and Path(entry).is_relative_to(was):
            return str(root / Path(entry).relative_to(was))
        return entry
    moved = {name: follow(entry) for name, entry in models.items()}
    def came(entry):
        return isinstance(entry, dict) and io_path(Path(entry.get('cache') or '', 'manifest.json')).is_file()
    return dict(models={name: entry for name, entry in moved.items() if entry == models[name] or came(entry)})


def unopened(engine):
    """The package whose engine folder this is, while no start of it has finished; else None."""
    root = Path(engine).parent
    if Path(engine).name != 'engine' or not kept_records.offline(root):
        return None
    try:
        saved = json.loads(io_path(Path(engine) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return root
    return None if isinstance(saved, dict) and saved.get('ready') else root


def lacking(root):
    """The rows of a package's list whose files are not there or are cut short: (of its models, of its environment). By size alone,
    as the first look of a start; what is inside a file is checked there."""
    models, others = [], []
    for row in manifest(root)['files']:
        try:
            there = io_path(inside(root, row['path'])).stat().st_size == row['bytes']
        except OSError:
            there = False
        if not there:
            (models if row['path'].startswith('models/') else others).append(row)
    return models, others


def runtime(root):
    """(python, source) of a package, as its own list of files names them."""
    value = manifest(root)
    return inside(root, value['python']), inside(root, value['source'])


@functools.lru_cache(maxsize=4)
def _list_places(root, written):
    """What `configuration` will say of these places. Of the list itself nothing else is read: it names every file of the package."""
    value = json.loads((io_path(root) / 'portable.json').read_text(encoding='utf-8'))
    return {said: plain(inside(root, value[name])) for said, name in
            (('python', 'python'), ('source', 'source'), ('model_root', 'model_root'), ('encoder_model_root', 'encoder_root'))}


def first_places(engine):
    """The places that the record of this installation will name after its first start, while a package was never opened: what is
    downloaded before that start goes there, where it is looked for afterwards. {} for any other installation. Nothing is written."""
    try:
        package = unopened(engine)
        if package is None:
            return {}
        written = io_path(package / 'portable.json').stat()
        return dict(_list_places(package, (written.st_mtime_ns, written.st_size)))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def first_record(root):
    """The installation's record for a package that was never opened, so that acceleration can be looked at and downloaded before the
    first video. It is the one a start writes before it has checked anything: not ready, and the start writes it anew. Run by the
    package's own Python. While a start is under way the record is the start's, and nothing is written here."""
    root = resolved(root)
    value = manifest(root)
    from .bootstrap import installed_beside
    from .hardware import detect
    from .locking import runtime_lock
    hardware = detect()
    engine = root / 'engine'
    io_path(engine).mkdir(parents=True, exist_ok=True)

    def record():
        return dict(configuration(root, value, hardware), **installed_beside(engine))
    try:
        # The second lock is the one the downloads name what has arrived under.
        with runtime_lock(engine / 'engine.lock', inherit=False), runtime_lock(engine / 'beside-download.lock', inherit=False):
            if unopened(engine):
                save(engine / 'machine.json', record(), durable=True)
            return json.loads(io_path(engine / 'machine.json').read_text(encoding='utf-8'))
    except BlockingIOError:
        return record()


SMALL = 1024 * 1024         # no file of a model, nor a part of one that is worth keeping, is as small as this


def bring_home(engine, models):
    """A picture model that came before the first start into the folder of an ordinary installation is moved as a whole to where this
    package looks for it: else it is downloaded again, and the first one only takes room. No model that is there is replaced: a
    folder with nothing but locks and notes in it goes along inside. Each step is one rename, so a start that is cut off anywhere
    leaves every file in one of the two folders, and the next start goes on."""
    old, new = Path(engine) / 'models/image_gen', Path(models) / 'image_gen'
    try:
        from .model_downloader import running
        if old.is_symlink() or new.is_symlink() or not io_path(old).is_dir() or running(engine):
            return
        if os.path.lexists(io_path(new)):
            if not io_path(new).is_dir() or any(size > SMALL for size, _ in listing(new).values()):
                return
            os.rename(io_path(new), io_path(old / ('empty-%d' % time.time_ns())))
        io_path(new.parent).mkdir(parents=True, exist_ok=True)
        os.rename(io_path(old), io_path(new))
    except (OSError, ValueError):
        pass            # held by another program, a link in it, or on another drive: it stays as it is, and the next start tries again


def initialize(root, progress=lambda **kw: None):
    root = resolved(root)
    value = manifest(root)
    os.environ.update(own_environment(root, value))
    from .long_paths import long_paths_unavailable
    if long_paths_unavailable():
        # Generating would stop at the first file under the real folder; say so before anything is prepared.
        from .runtime_alias import AliasUnavailable
        raise AliasUnavailable('other', OSError('This Windows does not open long paths for the process'))
    from .locking import runtime_lock
    with runtime_lock(root/'engine/engine.lock', inherit=False) as descriptor, child_lease(descriptor):
        # A driver too old for CUDA 13 is named in seconds, before the files (tens of GB) are checked. Only that: a
        # missing nvidia-smi does not prove CUDA is missing, so the GPU check below decides then.
        from .hardware import driver_reading, driver_too_old
        old = driver_too_old(driver_reading())
        if old:
            raise RuntimeError(old)
        verify(root, value, progress)
        progress(stage='gpu', detail='Detecting the GPU', done=0, total=1)
        from .hardware import detect
        hardware = detect()
        from .bootstrap import installed_beside
        beside = installed_beside(root/'engine')
        if beside:
            record = json.loads(io_path(root/'engine/machine.json').read_text(encoding='utf-8'))
            beside.update(moved_models(root, record))
        machine = dict(configuration(root, value, hardware), **beside)      # written anew at each start
        save(root/'engine/machine.json', machine, durable=True)
        save(root/'engine/encoder-paths.yaml', {'freevideo': {
            'base_path': machine['encoder_model_root'], 'text_encoders': 'text_encoders/'}}, durable=True)
        # Reuse only this device/driver/runtime's local kernel receipt. No
        # foreign ready machine.json or precompiled GPU cache ships in a ZIP.
        from .kernel_capabilities import available_backends, receipt_path
        progress(stage='gpu', detail='Testing acceleration', done=0, total=1)
        before = kernel_receipt()
        try:
            available_backends(hardware)
        except RuntimeError as error:
            # A launcher error arrives as pasted text: it names each failed check and its last line, as a request's does.
            from .failure_details import with_kernel_check_lines
            raise with_kernel_check_lines(error, hardware) from None
        # Without a video model there is none that needs these kernels yet; the start after one was added asks.
        if machine['prepared_format'] == 'int8_convrot' and 'cache' in machine:
            passed = int8_passed(kernel_receipt())
            if passed is None and kernel_receipt() == before:
                # The saved check says nothing about these kernels (another program had the card, a library was
                # missing): check again, or every later start stops on it. One made just now is not repeated at once.
                from .doctor import doctor
                doctor(probe=True, hardware=hardware)
                passed = int8_passed(kernel_receipt())
            if not passed:
                raise ValueError('The int8 model needs int8 GPU kernels, and they did not pass on this GPU. '
                                 'No models were changed. Details: ' + plain(receipt_path()))
        machine['ready'] = True
        save(root/'engine/machine.json', machine, durable=True)
        if 'cache' in machine:
            save(root/'engine/prepared-cache.json', dict(cache=machine['cache'],
                 model_revision=machine['model_revision'], verified_at_epoch=time.time()), durable=True)
        from .beside_install import put_back
        put_back(root/'engine')
        bring_home(root/'engine', machine['model_root'])
        kept_records.mend(root/'engine')
        progress(stage='gpu', detail=hardware.gpu_name, done=1, total=1)
    return machine


def files_name(value):
    """The package's files folder, relative to it: as it names it, or in one made when FreeVideo ran inside ComfyUI,
    that ComfyUI folder. Runtime packages built without the ComfyUI tree (12-16 to the 0.7.3 build) name neither, and
    their works, uploads and settings go where any installation keeps them, FreeVideo-files."""
    from .installed_files import FOLDER
    return value.get('files_folder') or value.get('comfy') or FOLDER


def files_folder(root, value):
    """Where a package's works, uploads and settings are (files_name)."""
    return inside(root, files_name(value))


def connect(root, value, machine, progress=lambda **kw: None, cancelled=None, *, url='http://127.0.0.1:8188',
            on_controller=None, previous=None, lan_access=False, lan_port=None, lan_host=None):
    """Open FreeVideo as any installation does, without installing.

    previous: the controller of an earlier attempt, whose page service may still run.
    """
    from . import installed_files
    from .comfy_launcher_runtime import Controller, StartStopped, shield_engine
    files = files_folder(root, value)
    shield_engine(machine['root'])
    installed_files.record(files, machine['source'], machine['root'])
    controller = Controller(machine['source'], child_environment=lambda: environment(root, value))
    controller.shortcut_root = Path(plain(root))
    controller.own_page_environment = False
    if not machine['gpu_uuid'].startswith(('GPU-', 'MIG-')):
        raise ValueError('The CUDA device did not provide a valid GPU identity; rerun the GPU check.')
    # CUDA UUIDs survive a Windows display-adapter order change. The host and
    # its engine children must see the same device that passed initialization, in bus order. The user's own
    # choice of devices and device order, if any, stays known to the multi-GPU pool.
    from .gpu_pool import pin_visible_device
    pin_visible_device(os.environ, machine['gpu_uuid'])
    if cancelled is not None:
        controller.cancelled = cancelled
        if cancelled.is_set():
            raise StartStopped('Startup cancelled')
    if previous is not None and previous.owns_server():
        # A ComfyUI this launcher started for an earlier attempt, e.g. one that
        # came up without FreeVideo: connecting restarts it instead of asking to.
        controller.server, controller.server_log = previous.server, previous.server_log
        if isinstance(previous, Controller):
            for name in ('server_address', 'server_url', 'access_proxy', 'access_configuration', 'access_links', 'access_polled'):
                setattr(controller, name, getattr(previous, name))
            previous.server = previous.access_proxy = None
    controller.selection = dict(ready=True, root=plain(files), engine=machine['root'],
        source=machine['source'], python=machine['python'], url=url,
        portable=False, separate=False, lan_access=lan_access is True, lan_port=lan_port,
        **(dict(lan_host=lan_host) if lan_host else {}))
    controller.restore_terminal(machine['root'])
    if on_controller:
        on_controller(controller)
    controller.stage = lambda name, **kw: progress(stage='comfy', detail=kw.get('label', name))
    controller._connect()
    if controller.state.get('status') != 'open':
        raise RuntimeError(controller.state.get('error', 'FreeVideo could not open'))
    return controller.state['url']


def gui(root):
    from .portable_launcher import gui as launcher_gui
    launcher_gui(root)


def main(root=None, argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--initialize', action='store_true')
    parser.add_argument('--smoke', action='store_true', help='Check native imports and GUI without touching a GPU or downloading models')
    args = parser.parse_args(argv)
    root = Path(root or Path(sys.argv[0]).resolve().parent)
    if args.smoke:
        value = manifest(root)
        os.environ.update(own_environment(root,value))
        os.environ['CUDA_VISIBLE_DEVICES']=''
        import importlib
        import importlib.metadata
        packages={}
        for name in ('torch','torchvision','torchaudio','triton','sageattention','av','numpy','safetensors','tkinter'):
            importlib.import_module(name)
            packages[name]='imported'
        import torch
        if torch.cuda.is_initialized():raise RuntimeError('Smoke check must not initialize CUDA')
        from .paths import add_vdn
        add_vdn()
        from diffusers import MiniMaxH3Transformer3DModel
        import tkinter as tk
        from . import branding
        window=tk.Tk();branding.theme(window);branding.wordmark(window).pack();window.update();window.destroy()
        save(root/'engine/portable-smoke.json',dict(success=True,python=sys.version,executable=sys.executable,
             system=sys.platform,root=str(root.resolve()),imports=packages,cuda_initialized=False,
             scope='Native imports and Tk window only; no models or GPU generation'))
        return 0
    if args.initialize:
        try:
            initialize(root, lambda **kw: print(json.dumps(kw), flush=True))
        except BaseException:
            traceback.print_exc(); return 1
        return 0
    gui(root)
    return 0
