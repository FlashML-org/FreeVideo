"""What the acceleration page has to know of an installation, read by the installation's own Python: the launcher's has none of
the engine's packages, so it cannot say which attention is installed. Read only; the graphics card is at most asked what it is.

Started by processes.module_command, it answers one JSON object a line: {machine}, then {estimate}.
What could not be read is null, with the exception's type beside it and nothing else of it.
"""
import json
import sys


def machine_facts():
    """The machine as schemes.resolve takes it."""
    from .comfy_bridge import installation
    from .hardware import detect
    from .kernel_capabilities import available_backends
    from .long_paths import io_path
    root, saved = installation()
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
    """What capabilities.request_seconds works from: the machine and the videos made before."""
    from . import swap_lora
    from .comfy_capabilities import _context
    folders = swap_lora.installation_folders()
    if folders is None:
        return None
    machine, records = _context(folders.get_output_directory())
    return dict(machine=machine, records=records)


def main(out=None):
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
    say('machine', machine_facts)
    say('estimate', estimate_facts)


if __name__ == '__main__':
    main()
