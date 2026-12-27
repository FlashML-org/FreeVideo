"""What Python's platform module asks Windows, answered here instead of by its management service (WMI).

Python 3.12 asks that service for the version and the processor, and 3.12.3, which the environments use, waits for it without
a limit: on a computer where it does not answer, a program stops at the first import that asks (aiohttp, uuid and torch do),
with nothing written and no exit. Windows itself answers the same questions at once.
"""
import os
import sys

# The service's numbers for a processor, by the ones Windows has for a program file (IMAGE_FILE_MACHINE_*).
PROCESSORS = {0x014C: '0', 0x8664: '9', 0xAA64: '12'}


def _version():
    found = sys.getwindowsversion()
    return dict(Version='%d.%d.%d' % found[:3], ProductType=str(found.product_type), BuildType='Multiprocessor Free',
                ServicePackMajorVersion=str(found.service_pack_major), ServicePackMinorVersion=str(found.service_pack_minor))


def _processor():
    from .host_arch import _native_machine_code
    return dict(Architecture=PROCESSORS[_native_machine_code()])


def answer(table, *keys):
    """In place of platform._wmi_query. OSError is what platform expects where the service has no answer: it then reads the
    environment, as for the processor's name."""
    try:
        told = dict(OS=_version, CPU=_processor)[table]()
        return iter([told[key] for key in keys])
    except Exception as error:
        raise OSError('not known without the management service') from error


def install():
    """For the package's import, before anything that asks. Python before 3.12 does not ask the service."""
    if os.name != 'nt':
        return
    import platform
    if hasattr(platform, '_wmi_query'):
        platform._wmi_query = answer
