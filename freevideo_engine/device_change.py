"""Whether the graphics card in this computer is still the one the installation was set up for."""
import json
import os
from pathlib import Path

from .long_paths import io_path


def selected_device(devices):
    """The card this computer's generation runs on among `devices`: the one CUDA_VISIBLE_DEVICES names, else the first.

    The same choice bootstrap.inventory makes when it can pick a card. Where the check cannot (nothing matches, or
    the name is not unique) it reports an error; here the first card is taken, only to be shown in the notice.
    """
    from .bootstrap import select_gpu, visible_device_selector
    rows = [dict(index=str(device.index), uuid=device.uuid, device=device) for device in devices]
    found = select_gpu(rows, visible_device_selector(os.environ.get('CUDA_VISIBLE_DEVICES')), True)
    return found[0]['device'] if len(found) == 1 else devices[0]


def changed_device(root, devices=None):
    """`{'before': name, 'after': name}` when machine.json names a card that no NVIDIA driver lists any more, else None.

    Only a card that is gone counts: a second card added next to the saved one, or the saved card among several, is
    no change. Without a readable driver, an installation set up for another kind of device, or a saved identity
    that is not a whole NVIDIA card, nothing is claimed.
    """
    try:
        machine = json.loads((io_path(root) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    saved = machine.get('gpu_uuid') if isinstance(machine, dict) else None
    if (not isinstance(saved, str) or not saved.startswith('GPU-') or machine.get('device_backend') == 'mps'
            or not machine.get('ready')):
        return None
    if devices is None:
        from .gpu_pool import enumerate_devices
        devices = enumerate_devices()
    if not devices or any(device.uuid == saved for device in devices):
        return None
    from .feedback import setup_hardware
    before = setup_hardware(machine).get('gpu_name')
    return dict(before=before if isinstance(before, str) else '', after=selected_device(devices).name)


# What a saved hardware record keeps: the card and the totals, never the free memory of the moment it was read.
KEPT_KEYS = ('gpu_name', 'gpu_uuid', 'capability', 'vram_total', 'ram_total', 'system', 'driver_version',
             'torch_version', 'cuda_version')


def refresh_device(root, snapshot=None, devices=None):
    """After the card was replaced, make machine.json describe the card that is in the computer now.

    Returns 'unchanged' (the saved card is still there, or nothing can be told), 'refreshed' (machine.json now names
    the new card and carries its totals, which the resolution limits and time estimates read) or 'check' (the saved
    model files were prepared for another kind of card, so only a new check can follow the change).
    Nothing is downloaded or probed here; the first run on the new card tests its kernels as any first run does.
    """
    from . import kept_records
    from .monitoring import save
    found = changed_device(root, devices)
    if found is None:
        return 'unchanged'
    path = io_path(root) / 'machine.json'
    try:
        text = path.read_text(encoding='utf-8')
        machine = json.loads(text)
        if snapshot is None:
            from .bootstrap import inventory
            snapshot = inventory()
        hardware = dict(snapshot['hardware'])
        uuid = snapshot['selected_gpu']['uuid']
        capability = tuple(hardware['capability'])
        if not isinstance(uuid, str) or not uuid.startswith('GPU-'):
            return 'check'
        if not str(machine.get('prepared_format', 'int8')).startswith('int8'):
            from .install_tuning import cache_compatible
            if not machine.get('cache') or not cache_compatible(machine['cache'], capability):
                return 'check'
        hardware = {key: hardware[key] for key in KEPT_KEYS if key in hardware}
        hardware['gpu_uuid'] = uuid
        # Asking the driver takes a while, and a check or an update may have written the file meanwhile (one that was
        # interrupted says it is not ready): theirs stays, and the card is looked at again when the file is read next.
        if path.read_text(encoding='utf-8') != text:
            return 'unchanged'
        save(path, dict(machine, gpu_uuid=uuid, hardware=hardware), durable=True)
        kept_records.mend(root)
        return 'refreshed'
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return 'check'
