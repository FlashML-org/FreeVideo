"""Names of the graphics adapters the operating system lists, without any vendor driver.

Used only to say what was seen on a setup card. None means the lookup itself failed,
which is different from a computer that lists no NVIDIA adapter.
"""
import os
import re
import subprocess
import sys
from pathlib import Path

DISPLAY_CLASS = r'SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}'
PCI_ENUM = r'SYSTEM\CurrentControlSet\Enum\PCI'
PCI_DEVICES = Path('/sys/bus/pci/devices')
NVIDIA_VENDOR = '10de'
# PCI vendors whose cards are never NVIDIA's, for naming a driverless card the display class lists without a vendor.
OTHER_VENDOR_IDS = {'1002': 'AMD graphics', '8086': 'Intel graphics'}
# Why the last adapters() call could not tell; the report line carries it so a report says which step failed.
LAST_FAILURE = ''
BASIC = re.compile(r'basic (?:display|render)', re.I)
NVIDIA = 'NVIDIA'
NVIDIA_NAME = re.compile(r'nvidia|geforce|quadro|rtx|tesla', re.I)
OTHER_VENDOR = re.compile(r'\bamd\b|radeon|\bati\b|intel', re.I)
VIRTUAL = re.compile(r'basic (?:display|render)|remote|virtual|indirect|mirror|hyper-v|vmware|parsec', re.I)


def windows_names():
    import winreg
    names = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DISPLAY_CLASS) as head:
        index = 0
        while True:
            try:
                slot = winreg.EnumKey(head, index)
            except OSError:
                break
            index += 1
            if not slot.isdigit():
                continue
            try:
                with winreg.OpenKey(head, slot) as key:
                    value, _ = winreg.QueryValueEx(key, 'DriverDesc')
                    try:
                        ids, _ = winreg.QueryValueEx(key, 'MatchingDeviceId')
                    except OSError:
                        ids = None
            except OSError:
                continue
            names.append((str(value), None if ids is None else str(ids)))
    return names


ERROR_NO_MORE_ITEMS = 259
CR_SUCCESS, CR_NO_SUCH_DEVNODE = 0, 13


def _keys(winreg, key):
    """Every subkey name of an open key. Only "no more items" ends the list; any other failure raises OSError."""
    names, index = [], 0
    while True:
        try:
            names.append(winreg.EnumKey(key, index))
        except OSError as error:
            if getattr(error, 'winerror', None) == ERROR_NO_MORE_ITEMS or error.errno == ERROR_NO_MORE_ITEMS:
                return names
            raise
        index += 1


def device_present(instance_id):
    """True when the device is in the device tree now, False when only a record of a removed device is left.

    Raises OSError when the system cannot say, so the caller treats the answer as unknown.
    """
    import ctypes
    try:
        locate = ctypes.windll.cfgmgr32.CM_Locate_DevNodeW
    except (AttributeError, OSError) as error:
        raise OSError('device tree not available') from error
    handle = ctypes.c_uint32(0)
    # Flags 0: only a device that is currently configured is found; the registry keeps removed ones as well.
    status = locate(ctypes.byref(handle), ctypes.c_wchar_p(instance_id), 0)
    if status == CR_SUCCESS:
        return True
    if status == CR_NO_SUCH_DEVNODE:
        return False
    raise OSError('device lookup failed (%s)' % status)


def pci_display_vendors():
    """PCI vendor IDs (lower case, four digits) of the display devices present now, driver or not.

    A card without a driver is listed here by its hardware IDs even when the display class names it only as
    "Basic Display Adapter" with no vendor. Read-only. The answer is a complete one or an OSError: a key that
    cannot be read is never skipped, because a partial list could make an unreadable NVIDIA card look absent.
    Records of removed devices are left out.
    """
    import winreg
    vendors = set()
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PCI_ENUM) as head:
        for device in _keys(winreg, head):
            match = re.match(r'ven_([0-9a-f]{4})&', device, re.I)
            if not match:
                continue
            with winreg.OpenKey(head, device) as parent:
                for slot in _keys(winreg, parent):
                    with winreg.OpenKey(parent, slot) as key:
                        ids = []
                        for name in ('HardwareID', 'CompatibleIDs'):
                            try:
                                value, _ = winreg.QueryValueEx(key, name)
                            except FileNotFoundError:
                                continue
                            ids.extend([value] if isinstance(value, str) else list(value or ()))
                    # PCI class 03 is a display controller (0300 VGA, 0302 3D).
                    if any(re.search(r'cc_03', str(item), re.I) for item in ids) \
                            and device_present('PCI\\' + device + '\\' + slot):
                        vendors.add(match.group(1).lower())
    return vendors


def vendor_of_unknown_adapter():
    """NVIDIA, a name for the other vendors, or None when it cannot be told from the system's PCI list.

    A complete list that holds a display device but no NVIDIA one means no NVIDIA card is present, whoever made the
    device (a virtual machine's graphics has its own vendor ID). An empty list stays unknown.
    """
    global LAST_FAILURE
    try:
        vendors = pci_display_vendors() if os.name == 'nt' else set()
    except Exception as error:
        # Any surprise from the registry or the device tree (ctypes.ArgumentError is not an OSError) means unknown;
        # this lookup only refines a card note and must never stop the launcher.
        LAST_FAILURE = 'PCI list unreadable: ' + type(error).__name__
        return None
    if NVIDIA_VENDOR in vendors:
        return NVIDIA
    if not vendors:
        LAST_FAILURE = 'no display device in the PCI list'
        return None
    return ' / '.join(OTHER_VENDOR_IDS.get(item, 'Other graphics ' + item) for item in sorted(vendors))


def sysfs_names():
    """The display devices the Linux kernel itself lists, named by vendor only, for a computer without lspci.

    A device that cannot be read raises OSError: a partial list could make an unreadable NVIDIA card look absent. The
    graphics device Windows gives its Linux subsystem (vendor 1414) says nothing of the card behind it: not answered.
    Nor does a list of vendors none of which is known here (the display chip of a virtual machine or a server board).
    """
    vendors = set()
    for device in PCI_DEVICES.iterdir():
        if int((device / 'class').read_text().strip(), 16) >> 16 == 3:
            vendors.add('%04x' % int((device / 'vendor').read_text().strip(), 16))
    if NVIDIA_VENDOR in vendors:
        return [NVIDIA]
    if '1414' in vendors or not vendors & OTHER_VENDOR_IDS.keys():
        return []
    return [OTHER_VENDOR_IDS.get(item, 'Other graphics ' + item) for item in sorted(vendors)]


def linux_names():
    try:
        out = subprocess.run(['lspci', '-mm'], capture_output=True, text=True, timeout=10, check=True).stdout
    except FileNotFoundError:
        # A computer without pciutils: the kernel's own list, else the failure as it is.
        try:
            names = sysfs_names()
        except (OSError, ValueError):
            names = []
        if not names:
            raise
        return names
    names = []
    for line in out.splitlines():
        fields = re.findall(r'"([^"]*)"', line)
        if len(fields) >= 3 and re.search(r'VGA|3D|Display', fields[0]):
            names.append(' '.join(fields[1:3]))
    return names


def adapters():
    """Adapter names in system order, or None when the system could not be asked."""
    global LAST_FAILURE
    LAST_FAILURE = ''
    if os.name != 'nt' and sys.platform == 'darwin':
        # The list is read with lspci, which macOS does not have; asking would only fail.
        LAST_FAILURE = 'macOS has no lspci'
        return None
    try:
        names = windows_names() if os.name == 'nt' else linux_names()
    except FileNotFoundError as error:
        # Outside Windows the only program run is lspci, and the kernel's own list did not answer in its place.
        LAST_FAILURE = 'adapter list unreadable: FileNotFoundError' if os.name == 'nt' else 'lspci not installed'
        return None
    except (ImportError, OSError, ValueError, subprocess.SubprocessError) as error:
        LAST_FAILURE = 'adapter list unreadable: ' + type(error).__name__
        return None
    seen, unknown = [], False
    for entry in names:
        name, ids = (entry, '') if isinstance(entry, str) else entry
        name = ' '.join(name.split())
        if BASIC.search(name):
            # Without a driver a card is listed by this name; its PCI vendor says whose it is.
            # The matched ID of a driverless card is often only the display class (PCI\CC_0300), without a vendor.
            if ids is None or 'ven_' not in ids.lower():
                unknown = True
                continue
            if 'ven_10de' in ids.lower():
                name = NVIDIA
            else:
                continue
        if name and (name == NVIDIA or not VIRTUAL.search(name)) and name not in seen:
            seen.append(name)
    # An adapter of unknown vendor may be the missing NVIDIA card, so "none detected" would mislead.
    # The PCI list names the vendor of a card that has no driver; when it cannot be read the answer stays unknown.
    if unknown and not any(NVIDIA_NAME.search(name) for name in seen):
        vendor = vendor_of_unknown_adapter()
        if vendor is None:
            return None
        if vendor == NVIDIA:
            seen.append(NVIDIA)
        elif not seen:
            seen.append(vendor)
    return seen


def detected_line(zh):
    return line(zh, adapters())


def only_other_vendors(names):
    """True when adapters are listed and none is NVIDIA; False when one is, none is listed or the lookup failed."""
    return bool(names) and not any(NVIDIA_NAME.search(name) for name in names)


def report_line(names):
    """One line for the report: adapter model names only, or that the lookup failed."""
    if names is None:
        return 'Display adapters: not available' + (' (%s)' % LAST_FAILURE if LAST_FAILURE else '')
    return 'Display adapters: ' + ('; '.join(names) if names else 'none listed')


def line(zh, names):
    """The one line for a "no NVIDIA driver" card; empty when detection itself failed."""
    if names is None:
        return ''
    from .failure_details import DETECTED, DETECTED_NVIDIA, DETECTED_TWO
    from .i18n import fill
    side = 1 if zh else 0
    nvidia = sorted((name for name in names if NVIDIA_NAME.search(name)),
                    key=lambda name: name == NVIDIA)
    if nvidia == [NVIDIA]:
        return DETECTED_NVIDIA[side]
    if nvidia:
        return fill(DETECTED[side], dict(model=nvidia[0]))
    # No NVIDIA card: the card's title already says so; the note says what was found, and nothing when nothing was.
    if not names:
        return ''
    if len(names) == 1:
        return fill(DETECTED[side], dict(model=names[0]))
    return fill(DETECTED_TWO[side], dict(first=names[0], second=names[1]))


def nvidia_driver_listed(names):
    """True on Windows when an NVIDIA card is listed under its model name: that name is the one its NVIDIA driver wrote, so a
    driver is installed. A card found only through the PCI list is listed as plain NVIDIA (no driver). Elsewhere the list
    names cards whether or not a driver is installed (lspci reads the PCI ID database), so it never says."""
    return os.name == 'nt' and bool(names) and any(NVIDIA_NAME.search(name) and name != NVIDIA for name in names)
