"""What the acceleration page has to know of an installation, read by the installation's own Python: the launcher's has none of
the engine's packages, so it cannot say which attention is installed. The graphics card is at most asked what it is, and nothing
is written but the first record of an installation from offline packages that was never opened.

Started by processes.module_command, it answers one JSON object a line: {machine}, then {estimate}; only those named, when any are.
What could not be read is null, with the exception's type beside it and nothing else of it.
"""
import json
import sys


def installed_record():
    """The installation's record. An installation from offline packages that was never opened has none yet: it is made here, so
    that nobody has to open FreeVideo first."""
    from . import portable
    from .comfy_bridge import installation, installation_root
    package = portable.unopened(installation_root())
    return installation()[1] if package is None else portable.first_record(package)


def machine_facts():
    """The machine as schemes.resolve takes it."""
    from .hardware import detect
    from .kernel_capabilities import available_backends
    from .long_paths import io_path
    saved = installed_record()
    mac = saved.get('device_backend') == 'mps'
    precision = str(saved.get('prepared_format') or '').split('_')[0] or None
    try:
        precision = json.loads((io_path(saved['cache']) / 'manifest.json').read_text(encoding='utf-8')).get('precision') or precision
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    if mac:
        return dict(vendor='apple', arch=None, installed=precision, kernels=[])
    hardware = detect()
    return dict(vendor='nvidia', arch=hardware.architecture, installed=precision or 'bf16',
                kernels=sorted(available_backends(hardware, probe_missing=False)))


def estimate_facts():
    """What capabilities.set_seconds works from: the machine, the videos made before, and what those with each model say."""
    from . import swap_lora
    from .chosen_model import runs_of
    from .comfy_capabilities import _machine_context
    from .effort_forecast import local_records
    folders = swap_lora.installation_folders()
    if folders is None:
        return None
    machine = _machine_context()
    device = machine.get('device_identity') if machine.get('device_backend') == 'mps' else machine.get('gpu_uuid')
    records = local_records(folders.get_output_directory(), device, system=machine.get('system'), stage_details=True, refresh=True, sets=True)
    for row in records:
        if row['made_with']['cache'] == machine.get('cache'):
            row['made_with']['cache'] = None        # a command names the installation's own model or does not
    return dict(machine=machine, records=records, models=runs_of(machine), others=runs_of_others(folders.get_output_directory()))


def runs_of_others(output, most=300):
    """{model: [{steps, seconds, work}]} of the videos other video models made here, the newest first: `work` is the pixels of a
    frame by the seconds of the video. Only the newest folders are looked into, and none where no such model was installed."""
    from pathlib import Path
    from .comfy_bridge import installation_root
    from .long_paths import io_path
    found = {}
    if not io_path(Path(installation_root()) / 'video-models').is_dir():
        return found
    paths = []
    for path in io_path(Path(output) / 'FreeVideo').glob('*/*/comfy-request.json'):
        try:
            paths.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue
    for _, path in sorted(paths, reverse=True)[:most]:
        try:
            said = json.loads(path.read_text(encoding='utf-8'))
            model, shape = said.get('video_model'), said.get('geometry')
            if said.get('status') != 'complete' or not isinstance(model, dict):
                continue
            row = dict(steps=int(said['steps']), seconds=float(said['request_seconds']), work=shape['width'] * shape['height'] * shape['seconds'])
            if row['seconds'] > 0 and row['work'] > 0:
                found.setdefault(str(model['id']), []).append(row)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return found


def main(out=None, wanted=()):
    out = out or sys.stdout
    # Anything a library prints goes to the other stream: a line here is an answer.
    sys.stdout = sys.stderr

    def say(name, ask):
        try:
            row = {name: ask()}
        except Exception as error:      # noqa: BLE001 - said by its type: the text may hold a path or a file's name
            row = {name: None, 'error': type(error).__name__}
        out.write(json.dumps(row, ensure_ascii=True) + '\n')
        out.flush()
    for name, ask in (('machine', machine_facts), ('estimate', estimate_facts)):
        if not wanted or name in wanted:
            say(name, ask)


if __name__ == '__main__':
    main(wanted=sys.argv[1:])
