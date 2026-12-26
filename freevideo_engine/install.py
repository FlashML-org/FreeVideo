"""Install model code at a pinned commit without changing the user's models."""
import json
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
import time
from . import build_temp, execution_paths, model_code
from .log_tail import tail as log_tail
from .environments import uv_build_environment, uv_file_arguments
from .long_paths import io_path
from .paths import data_root, vdn_root
from . import network, subprocess_output


# The model code needs everything but the repository's example prompt files (about 70 of its 72 MB); FreeVideo reads none
# of them. Kept here, not in dependencies.json, whose vdn entry also names the offline runtime package.
VDN_SPARSE = ('/*', '!/prompts/')
# Diffusers is installed from src/, with setup.py and the other files at its top; the folders named here are more than half
# of the download. Both patches change files under src/ only. The last two are links into docs/, and would lead nowhere.
DIFFUSERS_SPARSE = ('/*', '!/docs/', '!/examples/', '!/tests/', '!/scripts/', '!/benchmarks/', '!/docker/', '!/.github/',
                    '!/CONTRIBUTING.md', '!/PHILOSOPHY.md')


def install(root=None, *, packages=False):
    dependencies = json.loads((Path(__file__).resolve().parent / 'dependencies.json').read_text(encoding='utf-8'))
    spec = dependencies['vdn']
    root = (root or vdn_root()).expanduser().resolve()
    vendor = data_root().expanduser().resolve() / 'vendor'
    if model_code.package() and root.parent == vendor and model_code.folder(data_root()).name != 'vdn':
        # The installation's own folder: the checked package, without Git.
        root = model_code.prepare(data_root()).resolve()
        head, diffusers = spec['commit'], root / spec['diffusers_subdirectory']
    else:
        network.clone(root, spec['url'], spec['commit'], sparse=list(VDN_SPARSE), partial=True)
        head, dirty = network.repository_state(root, 'git', None)
        if head != spec['commit'] or dirty:
            raise RuntimeError('Existing VDN checkout does not match the clean pinned dependency; use another --vdn-root.')
        diffusers = prepare_diffusers(root, dependencies, sparse=DIFFUSERS_SPARSE)
    if packages:
        # Install Torch explicitly first; preserve that CUDA build here.
        if not os.environ.get('FREEVIDEO_UV') and importlib.util.find_spec('pip') is None:
            execution_paths.run([sys.executable, '-m', 'ensurepip', '--upgrade'], check=True)
        def install_packages(env, source):
            # The managed installer already has uv, including native SOCKS
            # support; avoid pip's optional PySocks dependency during bootstrap.
            command = ([env['FREEVIDEO_UV'], 'pip', 'install', '--python', sys.executable]
                       if env.get('FREEVIDEO_UV') else [sys.executable, '-m', 'pip', 'install'])
            # uv is a native program; pip runs in this interpreter's own Python.
            run = subprocess_output.run_external if env.get('FREEVIDEO_UV') else subprocess_output.run_python
            if pth_spellable(diffusers):
                target = ['-e', str(diffusers)]
            else:
                # A regular copy carries no path; replace any copy from an older tree.
                target = [str(diffusers), *(['--reinstall-package', 'diffusers'] if env.get('FREEVIDEO_UV')
                                            else ['--force-reinstall'])]
            command = [*command, *target, '--no-deps']
            # Windows can hold a file the build has just written: the build runs again in a new temporary folder.
            arguments, folder = uv_file_arguments(command)
            for attempt in range(build_temp.TRIES):
                result = run(arguments, cwd=folder, env=uv_build_environment(command, data_root(), env), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
                print(result.stdout, flush=True)
                if not result.returncode:
                    return
                if attempt + 1 == build_temp.TRIES or not build_temp.cleanup_failure(result.stdout):
                    raise RuntimeError(log_tail(result.stdout, 2500))
                time.sleep(2 * (attempt + 1))
                build_temp.sweep(data_root())
                env, _ = build_temp.fresh(data_root(), env)
        network.package_command(network.installed_plan(), 'pypi', install_packages)
        # src is imported from this pinned checkout by paths.add_vdn(). Its
        # training-package metadata unconditionally requires FA4, whereas the
        # Engine also runs without that optional attention backend.
    print(json.dumps({'vdn_root': str(root), 'commit': head, 'packages_installed': packages,
                      'diffusers_tree': dependencies['diffusers']['patched_tree'],
                      'models_downloaded': False, 'environment_variable': 'FREEVIDEO_VDN_ROOT'}))


def pth_spellable(path, *, windows=None, encoding=None):
    """Whether an editable install may name this folder in a .pth file.

    setuptools writes a src-layout folder into the .pth in the locale code page,
    and Python 3.12 reads it the same way; UTF-8 mode changes neither. Where the
    Windows code page cannot spell the folder, a regular copy is installed
    instead: add_vdn() puts the pinned source first on sys.path either way.
    """
    if not (sys.platform == 'win32' if windows is None else windows):
        return True
    if encoding is None:
        import locale
        encoding = locale.getencoding() if hasattr(locale, 'getencoding') else locale.getpreferredencoding(False)
    try:
        str(path).encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return False
    return True


# The launcher's folder-denied card reads the first line, and shows the folder named on the second.
FOLDER_DENIED = 'FreeVideo could not move a folder in the installation'
FOLDER_DENIED_PATH = 'INSTALL_FOLDER_PATH'


def prepare_diffusers(root, dependencies, *, sparse=None):
    """Build the official two-patch tree atomically; never reset a user checkout.

    With `sparse` only the files these patterns keep are downloaded. The scripts that make the offline packages read every
    file of the commit from this checkout, so they leave it out.
    """
    spec = dependencies['diffusers']
    target = root / dependencies['vdn']['diffusers_subdirectory']
    built = False
    state = None
    if io_path(target).exists():
        try:
            state = network.repository_state(target, 'git', None, 'HEAD^{tree}')
        except (subprocess.CalledProcessError, OSError) as error:
            # Git that cannot start is a problem of this machine, not of the folder.
            if not isinstance(error, subprocess.CalledProcessError) and io_path(target / '.git' / 'HEAD').exists():
                raise
            print('Git could not read %s: %s' % (target.name, error), file=sys.stderr, flush=True)
            # A folder Git cannot read (its .git removed by a cleaner or a sync
            # tool, objects lost) can never pass the check below, so every retry
            # would fail the same way. Keep it beside the new one and build again.
            # Rename only: both names are in the same folder, so where Windows refuses the rename a copy cannot
            # work either, and its error would be about reading the folder, not about moving it.
            # A virus scanner or the search indexer holds files for a moment: try three times within two seconds.
            for wait in (0.5, 1.5, None):
                try:
                    io_path(target).rename(io_path(root / ('engine-diffusers-unreadable-' + str(time.time_ns()))))
                    break
                except OSError as refused:
                    if wait is None:
                        raise RuntimeError('%s\n%s: %s\n%s' % (FOLDER_DENIED, FOLDER_DENIED_PATH, target, refused)) from refused
                    time.sleep(wait)
    if state is None:
        # Where the folder is too deep for Git to work in, build in a short real one.
        scratch = network.git_scratch_folder() if network.git_folder_too_deep(root / 'engine-diffusers-0') else None
        checkout = scratch / 'repo' if scratch else root / ('engine-diffusers-' + str(time.time_ns()))
        try:
            network.clone(checkout, spec['url'], spec['base'], sparse=list(sparse) if sparse else None, partial=bool(sparse))
            patches = sorted(io_path(root / 'diffusers_patches').glob('*.patch'))
            if len(patches) != 2:
                raise RuntimeError('Expected the two pinned VDN Diffusers patches')
            for path in patches:
                # The patch path carries the long-path prefix, which Git cannot open; pass the content instead.
                network.own_git(checkout, 'apply', '--index', '-', input=path.read_bytes())
            tree = network.own_git(checkout, 'write-tree').strip()
            if tree != spec['patched_tree']:
                raise RuntimeError('Patched Diffusers source tree does not match the tested dependency')
            network.own_git(checkout, '-c', 'user.name=VDN Engine dependency setup', '-c', 'user.email=engine@localhost',
                            'commit', '--quiet', '-m', 'Apply pinned OpenVDN MiniMax H3 patches')
            if scratch:
                partial = root / ('engine-diffusers-' + str(time.time_ns()))
                network.relocate(checkout, partial)
                checkout = partial
            io_path(checkout).rename(io_path(target))
            built = True
        finally:
            if scratch and scratch.exists():
                network.remove_tree(scratch)
    if not built:
        tree, dirty = state
        if tree != spec['patched_tree'] or dirty:
            raise RuntimeError('Existing Diffusers differs from the clean tested tree; use another VDN dependency directory.')
    return target
