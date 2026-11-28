"""Whether Windows has the NVIDIA graphics card running, as Device Manager shows it. Read-only.

Used when the driver is installed but does not answer: a card Windows has disabled, a card whose driver did not start
and a card that is not there now (a laptop set to use only its built-in graphics turns it off) each need a different
step. None means the system could not say, or a card is running; the caller then keeps its general card.
"""
import os

DISPLAY_CLASS_GUID = '{4d36e968-e325-11ce-bfc1-08002be10318}'
PCI_ENUM = r'SYSTEM\CurrentControlSet\Enum\PCI'
NVIDIA_VENDOR = 'ven_10de&'
CR_SUCCESS, CR_NO_SUCH_DEVNODE = 0, 13
CM_LOCATE_DEVNODE_NORMAL, CM_LOCATE_DEVNODE_PHANTOM = 0, 1
DN_STARTED, DN_HAS_PROBLEM = 0x8, 0x400
CM_PROB_NEED_RESTART, CM_PROB_DISABLED, CM_PROB_DEVICE_NOT_THERE, CM_PROB_PHANTOM, CM_PROB_HELD_FOR_EJECT = 14, 22, 24, 45, 47
# Problems that mean the card is not there now: not in the tree, gone from the bus, or an external card about to be removed.
NOT_THERE = (CM_PROB_DEVICE_NOT_THERE, CM_PROB_PHANTOM, CM_PROB_HELD_FOR_EJECT)
DISABLED, FAILED, ABSENT = 'disabled', 'failed', 'absent'
# When the NVIDIA devices Windows knows are in different states, the step that is surest to help comes first.
ORDER = (DISABLED, FAILED, ABSENT)


class ConfigManager:
    """CM_Locate_DevNodeW and CM_Get_DevNode_Status from cfgmgr32. Every Windows type here (DEVINST, ULONG, CONFIGRET)
    is 32 bits on x64 and ARM64 alike, so each is declared as c_uint32: ctypes' c_ulong is 64 bits off Windows."""

    def __init__(self):
        import ctypes
        library = ctypes.WinDLL('cfgmgr32')
        u32 = ctypes.c_uint32
        self._locate = library.CM_Locate_DevNodeW
        self._locate.argtypes = [ctypes.POINTER(u32), ctypes.c_wchar_p, u32]
        self._locate.restype = u32
        self._status = library.CM_Get_DevNode_Status
        self._status.argtypes = [ctypes.POINTER(u32), ctypes.POINTER(u32), u32, u32]
        self._status.restype = u32
        self._ctypes = ctypes

    def locate(self, instance, flags):
        """(CONFIGRET, device handle) for a device instance ID."""
        handle = self._ctypes.c_uint32(0)
        result = self._locate(self._ctypes.byref(handle), instance, flags)
        return int(result), handle.value

    def status(self, handle):
        """(CONFIGRET, status flags, problem number) of a located device."""
        status, problem = self._ctypes.c_uint32(0), self._ctypes.c_uint32(0)
        result = self._status(self._ctypes.byref(status), self._ctypes.byref(problem), handle, 0)
        return int(result), status.value, problem.value


def nvidia_instances(winreg=None):
    """Device instance IDs of the NVIDIA display devices Windows has a record of, present now or not."""
    if winreg is None:
        import winreg
    found = []
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, PCI_ENUM) as head:
        index = 0
        while True:
            try:
                device = winreg.EnumKey(head, index)
            except OSError:
                break
            index += 1
            if not device.lower().startswith(NVIDIA_VENDOR):
                continue
            with winreg.OpenKey(head, device) as parent:
                slot_index = 0
                while True:
                    try:
                        slot = winreg.EnumKey(parent, slot_index)
                    except OSError:
                        break
                    slot_index += 1
                    try:
                        with winreg.OpenKey(parent, slot) as key:
                            guid, _ = winreg.QueryValueEx(key, 'ClassGUID')
                    except OSError:
                        continue
                    if str(guid).lower() == DISPLAY_CLASS_GUID:
                        found.append('PCI\\%s\\%s' % (device, slot))
    return found


def instance_state(api, instance):
    """DISABLED, FAILED or ABSENT for one device; 'running' when it is started; None when the answer is unclear."""
    result, handle = api.locate(instance, CM_LOCATE_DEVNODE_NORMAL)
    if result == CR_NO_SUCH_DEVNODE:
        # Windows keeps the record of a device that is not in the device tree now: turned off, or taken out.
        result, _ = api.locate(instance, CM_LOCATE_DEVNODE_PHANTOM)
        return ABSENT if result == CR_SUCCESS else None
    if result != CR_SUCCESS:
        return None
    result, status, problem = api.status(handle)
    if result != CR_SUCCESS:
        return None
    if status & DN_HAS_PROBLEM:
        if problem == CM_PROB_DISABLED:
            return DISABLED
        if problem == CM_PROB_NEED_RESTART:
            # Usually a driver just installed: a restart is the step, which the general card gives first.
            return None
        return ABSENT if problem in NOT_THERE else FAILED
    return 'running' if status & DN_STARTED else None


def nvidia_state(api=None, winreg=None):
    """DISABLED, FAILED or ABSENT when no NVIDIA display device runs and Windows says why; otherwise None.

    Never raises: any surprise from the registry or cfgmgr32 means the system could not say.
    """
    if os.name != 'nt' and api is None:
        return None
    try:
        instances = nvidia_instances(winreg)
        if not instances:
            return None
        api = ConfigManager() if api is None else api
        states = [instance_state(api, instance) for instance in instances]
    except Exception:
        return None
    if 'running' in states or None in states:
        # A card that runs, or one whose state is unknown, leaves the general card in place.
        return None
    return next((state for state in ORDER if state in states), None)
