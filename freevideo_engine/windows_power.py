"""Windows: ask that the computer does not sleep by itself, and read what its power settings say.

A power request (PowerCreateRequest) belongs to the process, not to a thread, and `powercfg /requests` lists it with its
reason. Where it cannot be made, the older SetThreadExecutionState is used: that one belongs to the thread that asks, so
it must be taken and given back on one thread (keep_awake's). An explicit sleep, a closed lid and the display turning off
keep their meaning with both.

On a computer with Modern Standby on battery, Windows itself ends such a request five minutes after its own sleep time
(PowerSetRequest's documentation): modern_standby() tells those apart, so that the page can ask for the plug.
"""
import ctypes as C

SYSTEM_REQUIRED, EXECUTION_REQUIRED = 1, 3   # POWER_REQUEST_TYPE
ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x1


class Reason(C.Structure):
    """REASON_CONTEXT with a plain string; the union's other, larger form sets its size."""
    _fields_ = [('version', C.c_uint32), ('flags', C.c_uint32), ('text', C.c_wchar_p), ('rest', C.c_void_p * 2)]


def _kernel32():
    lib = C.WinDLL('kernel32', use_last_error=True)
    lib.PowerCreateRequest.restype, lib.PowerCreateRequest.argtypes = C.c_void_p, [C.POINTER(Reason)]
    for name in ('PowerSetRequest', 'PowerClearRequest'):
        function = getattr(lib, name)
        function.restype, function.argtypes = C.c_int32, [C.c_void_p, C.c_int]
    lib.CloseHandle.restype, lib.CloseHandle.argtypes = C.c_int32, [C.c_void_p]
    lib.SetThreadExecutionState.restype, lib.SetThreadExecutionState.argtypes = C.c_uint32, [C.c_uint32]
    return lib


class Request:
    """One hold: `method` names the call that holds it, `refused` why the first one did not (a Windows error), or None."""
    def __init__(self, release, method, refused=None):
        self._release, self.method, self.refused = release, method, refused

    def alive(self):
        return True

    def release(self):
        release, self._release = self._release, None
        if release is not None:
            release()


def hold(why):
    """Ask Windows to stay awake; a Request, or an OSError when neither call is taken."""
    lib = _kernel32()
    refused = None
    try:
        reason = Reason(version=0, flags=1, text=why)   # POWER_REQUEST_CONTEXT_VERSION, ..._SIMPLE_STRING
        request = lib.PowerCreateRequest(C.byref(reason))
        if request in (None, C.c_void_p(-1).value):
            refused = C.get_last_error()
        elif not lib.PowerSetRequest(request, SYSTEM_REQUIRED):
            refused = C.get_last_error()
            lib.CloseHandle(request)
        else:
            # With the display off, Modern Standby also pauses programs; this keeps ours running. Not known everywhere.
            also = bool(lib.PowerSetRequest(request, EXECUTION_REQUIRED))

            def release():
                lib.PowerClearRequest(request, SYSTEM_REQUIRED)
                if also:
                    lib.PowerClearRequest(request, EXECUTION_REQUIRED)
                lib.CloseHandle(request)
            return Request(release, 'power-request')
    except AttributeError:
        refused = 127   # ERROR_PROC_NOT_FOUND
    if not lib.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED):
        raise OSError('Windows took no request to stay awake (power request error %s)' % refused)
    return Request(lambda: lib.SetThreadExecutionState(ES_CONTINUOUS), 'execution-state', refused)


class Status(C.Structure):
    _fields_ = [('ACLineStatus', C.c_ubyte), ('BatteryFlag', C.c_ubyte), ('BatteryLifePercent', C.c_ubyte),
                ('SystemStatusFlag', C.c_ubyte), ('BatteryLifeTime', C.c_uint32), ('BatteryFullLifeTime', C.c_uint32)]


def battery():
    """(on battery, percent): percent None without a battery or when Windows does not know it; (None, None) unread."""
    status = Status()
    if not C.windll.kernel32.GetSystemPowerStatus(C.byref(status)):
        return None, None
    known = status.BatteryFlag not in (128, 255) and status.BatteryLifePercent <= 100
    return status.ACLineStatus == 0, status.BatteryLifePercent if known else None


# SYSTEM_POWER_CAPABILITIES is 76 bytes; AoAc ("always on, always connected", Modern Standby) is the 21st flag.
CAPABILITIES_BYTES, AOAC = 76, 20


def modern_standby():
    """Whether this computer sleeps by Modern Standby (S0 low power idle); None when it cannot be read."""
    value = (C.c_ubyte * CAPABILITIES_BYTES)()
    if C.WinDLL('powrprof').CallNtPowerInformation(4, None, 0, C.byref(value), CAPABILITIES_BYTES):   # SystemPowerCapabilities
        return None
    return bool(value[AOAC])


class Guid(C.Structure):
    _fields_ = [('a', C.c_uint32), ('b', C.c_uint16), ('c', C.c_uint16), ('d', C.c_ubyte * 8)]


SLEEP_SETTINGS = Guid(0x238C9FA8, 0x0AAD, 0x41ED, (C.c_ubyte * 8)(0x83, 0xF4, 0x97, 0xBE, 0x24, 0x2C, 0x8F, 0x20))
SLEEP_AFTER = Guid(0x29F6C1DB, 0x86DA, 0x48C5, (C.c_ubyte * 8)(0x9F, 0xDB, 0xF2, 0xB6, 0x7B, 0x1F, 0x44, 0xDA))


def sleep_after_on_battery():
    """Seconds without use after which this computer sleeps on battery (0: never), or None when it cannot be read."""
    lib = C.WinDLL('powrprof')
    lib.PowerGetActiveScheme.argtypes = [C.c_void_p, C.POINTER(C.POINTER(Guid))]
    lib.PowerReadDCValueIndex.argtypes = [C.c_void_p, C.POINTER(Guid), C.POINTER(Guid), C.POINTER(Guid), C.POINTER(C.c_uint32)]
    scheme, seconds = C.POINTER(Guid)(), C.c_uint32()
    if lib.PowerGetActiveScheme(None, C.byref(scheme)):
        return None
    try:
        if lib.PowerReadDCValueIndex(None, scheme, C.byref(SLEEP_SETTINGS), C.byref(SLEEP_AFTER), C.byref(seconds)):
            return None
        return seconds.value
    finally:
        free = C.windll.kernel32.LocalFree
        free.argtypes, free.restype = [C.c_void_p], C.c_void_p
        free(scheme)
