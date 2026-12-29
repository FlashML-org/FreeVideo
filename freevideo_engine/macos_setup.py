"""Native package/source steps inside the shared installer lifecycle."""
import json

from .bootstrap import Installer as SharedInstaller, SOURCE
from . import macos_bootstrap as native, prebuilt_wheels
from .monitoring import save
from .runtime_libraries import missing_packages, reinstall_arguments


class Installer(SharedInstaller):
    def __init__(self, value, ui=None):
        native.require_native()
        super().__init__(value, ui)

    def device_environment(self, env):
        env = native.environment(self.root, env)
        links = native.probe_links(self.root)
        if links == 'blocked':
            raise RuntimeError(native.LOCATION_UNSUPPORTED)
        if links == 'copy':
            env['UV_LINK_MODE'] = 'copy'
        return env

    def device_configuration(self):
        return dict(device_backend='mps', device_identity=self.plan['inventory']['selected_device'])

    def prepare_tools(self):
        return native.prepare_uv(self.root, self.network, self.env, self.fetch)

    def install_git(self):
        """The system Git when it runs; otherwise Git from conda-forge in FreeVideo's own folder."""
        git = native.available_git()
        if git:
            return
        try:
            self.install_git_conda('git_macos.json', 'git-macos',
                                   lambda spec: self.fetch_conda_lock(spec, 'git-macos', 'Git'), wrapper=True)
        except Exception as error:
            if self.cancel.is_set():
                raise
            raise RuntimeError(native.git_unavailable(error)) from error

    def check_portable_git(self, git, prefix):
        try:
            return super().check_portable_git(git, prefix)
        except RuntimeError as error:
            # Exit code 137 is a Git that macOS killed at launch, which is what an invalid
            # code signature does. Re-sign the environment's executables once and run it again.
            if self.cancel.is_set() or 'exit code 137' not in str(error):
                raise
            summary = native.resign_environment(prefix)
            try:
                super().check_portable_git(git, prefix)
            except RuntimeError as again:
                raise RuntimeError(summary + ' ' + str(again)) from again

    def component_tasks(self, uv):
        tasks = {}
        def task(name, run, after=(), writes=()):
            tasks[name] = dict(run=run, after=tuple(after), writes=tuple(writes))
        python = self.pythons['engine']
        writer = ('environment:unified',)
        task('python', lambda: self.python_install(uv))
        task('git', self.install_git)
        task('unified-venv', lambda: None if python.is_file() else
             self.command('unified-venv', [uv, 'venv', '--python', native.PYTHON_VERSION, self.root / 'envs/unified']),
             ('python',), writer)
        def runtime():
            # uv takes a package at the pinned version as installed even when its files are gone; PyTorch is one of
            # them here, so every missing package is named, unlike Installer.repairing.
            fresh = reinstall_arguments(missing_packages(python, native.constraints()))
            return self.packages('unified-packages', [uv, 'pip', 'install', '--python', python, *fresh,
                '-r', SOURCE / 'constraints/macos-runtime-requirements.txt', '-c', native.constraints(),
                *prebuilt_wheels.arguments(self.root), *prebuilt_wheels.ONLY_WHEELS])
        task('runtime', runtime, ('unified-venv',), writer)
        task('engine', lambda: self.packages('unified-engine', [uv, 'pip', 'install', '--python', python,
            '--no-deps', *prebuilt_wheels.ONLY_WHEELS, '-e', SOURCE]), ('runtime',), writer)
        task('vdn-source', lambda: self.command('vdn-source', [python, '-c',
            'from freevideo_engine.install import install; install()']), ('unified-venv', 'git'))
        task('vdn-install', lambda: self.packages('vdn', [uv, 'pip', 'install', '--python', python,
            *prebuilt_wheels.diffusers(self.root)]),
            ('engine', 'vdn-source'), writer)
        # As on the other systems: a first start installs no model file, an image model alone nothing of the video model.
        only = self.plan.get('only')
        task('models', self.install_engine_only if only == 'engine' else self.install_image_only if only == 'image' else
             lambda: self.command('models', [python, '-m', 'freevideo_engine.provision',
                 '--plan', self.run_dir / 'plan.json']), ('engine',))
        return tasks, {'unified': python}, self.root / 'vendor/h3-text-encoder'

    def check_kernels(self, python, kernel_report):
        # A cheap native execution check is repeated on repair. Do not reuse
        # a CUDA receipt or claim a full model benchmark from this probe.
        self.command('kernels', [python, '-m', 'freevideo_engine.macos_doctor',
            '--probe', '--require-paths', *(['--without-video-models'] if self.plan.get('only') in ('image', 'engine') else []),
            '--out', kernel_report])
        result = json.loads(kernel_report.read_text(encoding='utf-8'))
        if not result.get('ready') or result.get('device_backend') != 'mps':
            # launcher_failure turns this line into the card; the report lives in this run's folder.
            raise RuntimeError('Mac GPU check did not pass (backend %s). Report: %s' %
                               (result.get('device_backend') or 'none', kernel_report))
        save(self.root / 'kernel-capabilities.json', result)

    def record_kernel_validation(self, results, kernel_report):
        pass  # Native checks have no optional CUDA package build receipt.
