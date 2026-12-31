"""Move an existing installation to the faster prepared model, then release the old one.

One consent covers the whole move, and each step starts only after the
previous one succeeded:

1. download: setup --prepared-format int8 --prefetch-only, planned and approved
   first, so the download cannot grow beyond what the user was shown. Only the
   setup lease is held, so the installed FP8 model keeps generating.
2. switch: the launcher's normal setup run with --prepared-format int8, which
   the session starts once the queue is idle. int8 kernels must pass on the
   GPU, and machine.json changes only when every step succeeded.
3. release: variant_cleanup removes the retired FP8 files one by one, only once
   the int8 model is in use and complete, retrying while a request holds the
   engine lease. Fused LoRA variants keep the old model whole.

Model files no longer in use - the old model left after the switch (the
launcher closed before the release, or a file was in use), or an int8 download
the GPU then failed to run - are offered for removal, and removed only on
request. So is a model that was installed beside the installation's own once
nothing is made with it any more (beside_use).
"""
from contextlib import suppress
import errno
import json
from pathlib import Path
import shutil
import threading
import time
from .long_paths import io_path, resolved, plain_errors
from . import disk_space

GiB = 1 << 30
MARGIN = 2 * GiB
TARGET = 'int8_convrot'
RETRY_SECONDS = 30


def failure_cause(error):
    """disk / network / '' for the page to explain; the raw text stays in `error` for the report."""
    text = str(error).lower()
    if (isinstance(error, OSError) and error.errno == errno.ENOSPC) or 'no space left' in text or 'not enough disk' in text:
        return 'disk'
    if isinstance(error, (ConnectionError, TimeoutError)) or any(k in text for k in (
            'connection reset', 'connection refused', 'connection aborted', 'connection error', 'timed out',
            'name or service not known', 'temporary failure in name resolution', 'network is unreachable')):
        return 'network'
    return ''


@plain_errors
def offer(root, graphs=None):
    """Whether this installation should move to int8 and what that costs, or which
    model files it no longer uses. Reads only. `graphs`: beside_use.spare."""
    from .hardware import Hardware
    from .kernel_capabilities import readiness
    from .prepared_model import catalog as load_catalog, files, preferred_format, select
    from . import variant_cleanup
    root = io_path(root)
    try:
        machine = json.loads((root / 'machine.json').read_text(encoding='utf-8'))
        stamp = kernel_receipt(root)
        receipt = json.loads((root / 'kernel-capabilities.json').read_text(encoding='utf-8'))
        hardware = Hardware.from_dict(receipt['hardware'])
    except (OSError, ValueError, KeyError, TypeError):
        return dict(status='unavailable', reason='installation-unknown')
    if not machine.get('ready') or machine.get('device_backend') == 'mps':
        return dict(status='unavailable', reason='not-applicable')
    catalog = load_catalog()
    if machine.get('prepared_format') == TARGET:
        return unused(root, catalog, TARGET, graphs) or dict(status='unavailable', reason='current')
    current, _ = variant_cleanup.active_variant(root, catalog)
    if current is None or current == TARGET:
        # A reused or custom cache outside the prepared folders: never offered.
        return dict(status='unavailable', reason='custom-model')
    # A failed int8 probe on this GPU offers nothing. A receipt without one
    # comes from an engine before int8 (an engine update does not run setup):
    # the move is offered, and setup checks the int8 kernels before it changes
    # anything.
    try:
        rows = receipt.get('kernel_probes') or []
        checked = any(row.get('backend') == 'linear-int8' for row in rows)
        int8_ready = bool(readiness(rows).get('int8_ready'))
    except (KeyError, TypeError, AttributeError):
        checked = int8_ready = False
    # Where FP8 is the faster arithmetic (workstation and datacenter Ada and Blackwell) the move is still offered, because
    # only the int8 model runs the fastest mode; the card then says what it costs on this GPU (purpose 'fast-level').
    purpose = 'faster' if preferred_format(hardware) == TARGET else 'fast-level'
    reason = 'int8-kernels' if checked and not int8_ready else None
    if reason:
        # For example an int8 download this GPU then failed to run.
        return unused(root, catalog, current, graphs) or dict(status='unavailable', reason=reason, receipt=stamp)
    selection = select(hardware.capability, root, scale_granularity=TARGET)
    download = setup_download(root, machine, selection)
    fused = variant_cleanup.fused_lora_variants(root, catalog, current)
    release = 0 if fused else variant_cleanup.retire(root, catalog, current)['bytes']
    free = disk_space.free_bytes(root)
    try:
        from . import fast_pack
        fast_bytes = sum(row['bytes'] for row in fast_pack.rows()) if purpose == 'fast-level' else 0
    except (OSError, ValueError, KeyError):
        fast_bytes = 0
    return dict(status='available' if free >= download + MARGIN else 'low-disk', purpose=purpose, fast_bytes=fast_bytes,
                architecture=hardware.architecture, gpu=hardware.gpu_name, current=current,
                download_bytes=download, release_bytes=release, free_bytes=free,
                required_bytes=download + MARGIN, lora_variants=fused, int8_checked=checked)


@plain_errors
def setup_download(root, machine, selection):
    """Bytes the int8 setup run will download, counted as bootstrap.plan counts them.

    Besides the int8 model, setup installs every model file the installation
    lacks: for example the latent upscaler and the sampling tables, which an
    engine update never installs, so older installations fetch them here too.
    """
    from .bootstrap import PACKAGE, model_target
    from .install_tuning import required_models
    from .prepared_model import files
    from .sampling_assets import install_files
    rows = required_models(json.loads((io_path(PACKAGE) / 'model_files.json').read_text(encoding='utf-8')), selection)
    rows += files(selection)
    prior = {}
    if machine.get('setup_run'):
        try:
            prior = json.loads((io_path(machine['setup_run']) / 'plan.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            prior = {}
    # The same choice setup makes without --sampling-caches: the previous
    # setup's, otherwise none for an installation that is already ready.
    everything = prior['sampling_caches'] if isinstance(prior.get('sampling_caches'), bool) else not machine.get('ready')
    rows += install_files(bool(everything))
    model_dir = resolved(Path(machine.get('model_root') or root / 'models' / 'vdn').expanduser())
    encoder_dir = resolved(Path(machine.get('encoder_model_root') or prior.get('encoder_dir')
                       or root / 'models' / 'encoder').expanduser())
    from . import vae_files
    rows = vae_files.select(rows, model_dir)[0]    # decoder shards: FP16 only, or converted here from FP32 (no download)
    if selection.get('cache'):
        from .model_folder import without_held
        with suppress(OSError):
            rows = without_held(rows, selection)
        from . import one_base, whole_from_base
        rows = whole_from_base.fetched(root, selection, rows) + one_base.along(root, selection, rows)
    present = 0
    for row in rows:
        try:
            path = io_path(model_target(row, model_dir, encoder_dir, selection['directory']))
            if path.is_file() and path.stat().st_size == row['bytes']:
                present += row['bytes']
        except (OSError, ValueError):
            pass
    return sum(row['bytes'] for row in rows) - present


def kernel_receipt(root):
    """Identifies the GPU check receipt as written; it changes when the checks run again."""
    try:
        info = (io_path(root) / 'kernel-capabilities.json').stat()
        return [info.st_mtime_ns, info.st_size]
    except OSError:
        return None


def unused(root, catalog, in_use, graphs=None):
    """Prepared variants on disk beside the one in use, removed only when the user asks; or None.

    The same scan and blockers as the release: the variant in use must be
    complete, and fused LoRA variants keep theirs whole. A model installed
    beside the installation's own that nothing uses counts with them: `beside`
    names it, and `sets` the sets that would download it again; both only when
    there is one.
    """
    from . import beside_use, variant_cleanup
    plan = variant_cleanup.scan(root, catalog, expect_active=in_use)
    if plan['blockers']:
        return None
    others = beside_use.spare(root, graphs)
    if not plan['bytes'] and not others:
        return None
    sets = [each for row in others for each in row['sets']]
    return dict(status='releasable', in_use=in_use, release_bytes=plan['bytes'] + sum(row['bytes'] for row in others),
                variants=[retired['variant'] for retired in plan['retired']],
                lora_variants=[path for kept in plan['kept_variants'] for path in kept['lora_variants']],
                **(dict(beside=[row['model'] for row in others],
                        sets=[each for at, each in enumerate(sets) if each not in sets[:at]]) if others else {}))


def default_runner(source, logs):
    from .comfy_setup import Events, SetupRunner
    events = Events()
    return SetupRunner(source, events, logs), events


class ModelUpgrade:
    def __init__(self, source, runner_factory=default_runner, address=None):
        """`address()`: where this installation's service answers while it runs."""
        self.source, self.address = Path(source), address
        self.runner_factory = runner_factory
        self.state = dict(status='idle')
        self.thread = None
        self.runner = None
        self.closing = threading.Event()

    @property
    def busy(self):
        return self.thread is not None and self.thread.is_alive()

    @property
    def active(self):
        """Downloading or releasing: holding the setup lease or about to remove files."""
        return self.busy and self.state.get('status') in ('downloading', 'releasing')

    def _start(self, work):
        if self.busy:
            return False
        self.thread = threading.Thread(target=work, name='freevideo-model-upgrade')
        self.thread.start()
        return True

    def inspect(self, root):
        def work():
            before = self.state
            try:
                found = offer(root, self.graphs)
                # Put away with "Later": looked at again, it stays away.
                self.state = dict(found, dismissed=True) if before.get('dismissed') and before.get('status') == found['status'] else found
            except Exception as error:
                self.state = dict(status='unavailable', reason='error', error=str(error))
        return self._start(work)

    def room_again(self, root):
        """Something was deleted from the disk: an offer that did not fit is there again when it fits now."""
        state = self.state
        if state.get('status') != 'low-disk' or self.busy:
            return
        free = disk_space.free_bytes(root)
        self.state = dict(state, free_bytes=free, status='available' if free >= state['required_bytes'] else 'low-disk')

    def graphs(self):
        """What the running service has in its queue; [] when none runs."""
        from .comfy_launcher_runtime import queued_graphs
        return queued_graphs(self.address()) if self.address else []

    def let_go(self):
        """Whether no engine of the running service holds a model any more."""
        from .comfy_launcher_runtime import models_let_go
        return models_let_go(self.address()) if self.address else True

    @staticmethod
    def progress(snapshot, phase):
        """The whole model download, never just the file being fetched at the moment."""
        view = snapshot.get('progress') or {}
        if phase != 'download':
            return {key: view.get(key) for key in ('label', 'done', 'total', 'unit', 'fraction')}
        groups = snapshot.get('model_groups') or []
        total = sum(group.get('download_bytes') or 0 for group in groups)
        if total <= 0:
            # Until the download reports its files, show no numbers rather than one file's.
            return dict(label=view.get('label'), done=None, total=None, unit=None, fraction=None)
        done = min(total, sum(group.get('downloaded_bytes') or 0 for group in groups))
        return dict(label=view.get('label'), done=done, total=total, unit='bytes', fraction=done / total)

    def _run(self, runner, events, action, root, arguments, phase):
        """Run one setup command and follow its progress until it ends."""
        runner.start(action, root, arguments)
        result = None
        while result is None:
            for kind, value in events.drain():
                if kind == 'done':
                    result = value
            self.state = dict(self.state, phase=phase, progress=self.progress(events.snapshot(), phase))
            if result is None:
                time.sleep(.25)
        return result

    def download(self, root, offered):
        """Plan, approve exactly what was offered, then prefetch beside the model in use."""
        from .desktop_runtime import preflight_json
        from .monitoring import save
        root = Path(root)
        def work():
            runner, events = self.runner_factory(self.source, root / 'launcher' / 'runs')
            self.runner = runner
            base = dict(offered, status='downloading')
            self.state = dict(base, phase='plan')
            try:
                planned = self._run(runner, events, 'plan', root,
                                    ['setup', '--prepared-format', 'int8', '--plan', '--json',
                                     '--allow-model-restart'], 'plan')
                if planned['status'] == 'cancelled':
                    self.state = dict(offered)
                    return
                value = preflight_json(planned.get('output', ''))
                if value.get('errors'):
                    raise ValueError('\n'.join(value['errors']))
                if value.get('prepared_format') != TARGET or not value.get('prepared_model'):
                    raise ValueError('The setup plan does not move this installation to int8.')
                # Nothing beyond what the user agreed to: the approval receipt
                # makes the run refuse a larger download or a changed model. A
                # larger plan is shown on the card and confirmed again first.
                # A partial file that cannot resume is set aside, never deleted,
                # and downloaded again: as with every other setup the launcher
                # starts, so Try again never stops at the same file. The plan
                # and the download carry the same setting, or the receipt
                # would not match.
                planned_bytes = value['model_download_bytes']
                if planned_bytes > offered['download_bytes'] + 64 * (1 << 20):
                    free = disk_space.free_bytes(root)
                    self.state = dict(offered, status='available' if free >= planned_bytes + MARGIN else 'low-disk',
                                      download_bytes=planned_bytes, required_bytes=planned_bytes + MARGIN,
                                      free_bytes=free, resized=True)
                    return
                receipt = root / 'launcher' / 'model-upgrade-plan.json'
                save(receipt, value)
                fetched = self._run(runner, events, 'setup', root,
                                    ['setup', '--prepared-format', 'int8', '--prefetch-only', '--yes',
                                     '--accept-model-license', '--approved-plan', str(receipt),
                                     '--allow-model-restart'], 'download')
                if fetched['status'] == 'cancelled':
                    self.state = dict(offered, status='available')
                    return
                if fetched['status'] != 'complete':
                    raise RuntimeError(fetched.get('error') or 'The model download stopped; downloaded files are kept.')
                self.state = dict(self.state, status='downloaded', phase='switch')
            except Exception as error:
                self.state = dict(offered, status='failed', step='download', error=str(error), cause=failure_cause(error))
            finally:
                self.runner = None
        return self._start(work)

    def cancel(self):
        runner = self.runner
        if runner is not None:
            runner.cancel()

    def waiting_for(self, reason):
        """Downloaded, and the switch waits for this (a ComfyUI the launcher cannot restart)."""
        if self.state.get('status') == 'downloaded' and self.state.get('waiting') != reason:
            self.state = dict(self.state, waiting=reason)

    def switching(self):
        if self.state.get('status') == 'downloaded':
            self.state = dict(self.state, status='switching', waiting=None)

    def switch_failed(self, error, kept):
        """kept: machine.json still describes the previous model, which keeps working."""
        self.state = dict(self.state, status='failed', step='switch', error=error, cause='', kept=kept, waiting=None)

    def release(self, root, expect=TARGET, beside=()):
        """Remove the variants not in use once `expect` is in use and complete, and the models `beside` it that the user was
        shown, waiting out running requests."""
        from . import variant_cleanup
        root = Path(root)
        def work():
            self.state = dict(self.state, status='releasing', waiting=False)
            left, freed = list(beside), 0
            while not self.closing.is_set():
                try:
                    plan = variant_cleanup.scan(root, expect_active=expect)
                    if plan['blockers']:
                        # Nothing was removed; the page explains each reason.
                        self.state = dict(self.state, status='failed', step='release', blockers=plan['blockers'],
                                          error='', waiting=False)
                        return
                    while left:
                        gone = self._remove_beside(root, left[0])
                        if gone is None:
                            # A set or a video took it into use since: what is left to remove is offered again.
                            self.state = offer(root, self.graphs)
                            return
                        freed += gone
                        left.pop(0)
                    if beside and not plan['bytes']:
                        self.state = dict(self.state, status='complete', released_bytes=freed, kept_bytes=0, skipped=0,
                                          lora_variants=[], waiting=False)
                        return
                    receipt = root / 'logs' / ('retired-models-' + time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '.json')
                    result = variant_cleanup.clean(plan, receipt=receipt)
                    self.state = dict(self.state, status='complete', released_bytes=result['released_bytes'] + freed,
                                      kept_bytes=result['kept_bytes'], skipped=len(result['skipped']),
                                      lora_variants=[path for kept in plan['kept_variants'] for path in kept['lora_variants']],
                                      receipt=str(receipt), waiting=False)
                    return
                except BlockingIOError:
                    # A request or another setup holds a lease; try again after it.
                    self.state = dict(self.state, waiting=True)
                    self.closing.wait(RETRY_SECONDS)
                except Exception as error:
                    self.state = dict(self.state, status='failed', step='release', error=str(error), cause=failure_cause(error), waiting=False)
                    return
        return self._start(work)

    def _remove_beside(self, root, name):
        """The bytes that deleting this model gave back; None when it is in use by now. BlockingIOError: a video is being made, or
        a program holds a file of it."""
        from . import beside_install, beside_use
        row = next((row for row in beside_use.spare(root, self.graphs) if row['model'] == name), None)
        if row is None:
            return None
        try:
            beside_install.remove_model(root, name, let_go=self.let_go, unused=lambda: not beside_use.used(root, name, self.graphs))
        except beside_install.Stopped as error:
            raise BlockingIOError(error.reason) from error
        return row['bytes']

    def close(self):
        self.closing.set()
        self.cancel()
