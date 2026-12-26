"""Whether other devices may talk to the assistant on this computer: asked of the person at it, once.

An assistant does what it is told with all it may do on this computer, so a link that opens FreeVideo is not a yes to
that. The first words from another device wait on that device until somebody here answers (the phone panel's route,
lan_page). The answer is for the way in as it is now: another link, another password or the switch of network access used
again, and it is asked anew. A server started for its devices (`freevideo server --listen`) has nobody here to ask: that
command is the answer, as for everything else (device_rights).
"""
import hashlib
import json
import logging
import threading
import time

from . import lan_password
from .launcher_settings import Store

ANSWERS = ('allow', 'refuse')
ASKED_SECONDS = 300             # a device that still waits asks again by itself; one that went away does not
LOOKED_SECONDS = 15              # a page looked at on this computer asks every 5 s (app/src/phone/asking.ts)
# For as long as FreeVideo runs: {engine: (the way in, when a device last asked)}, {engine: when a page here last looked}.
_asked, _looked, _lock = {}, {}, threading.Lock()


def file(engine):
    return lan_password.path(engine).with_name(lan_password.ASSISTANT_FILE)


def way_in(engine):
    """The way in as it is now, told by nothing of it: the link's key, the password and the last use of the switch."""
    from .comfy_service import TOKEN, folder
    from .desktop_runtime import launcher_root
    from .lan_page import last_switched
    from .long_paths import io_path
    digest = hashlib.sha256()
    for each in (io_path(folder(engine) / TOKEN), lan_password.path(engine)):
        try:
            part = each.read_bytes()
        except FileNotFoundError:
            part = b''
        digest.update(b'%d:' % len(part) + part)
    switched = last_switched([value for root in (engine, launcher_root()) for value in Store(root).current()])
    digest.update(repr(switched).encode())
    return digest.hexdigest()


def answer(engine, way=None):
    """'allow', 'refuse' or '' for no answer. What cannot be read is no answer."""
    try:
        with file(engine).open(encoding='utf-8') as stream:
            value = json.loads(stream.read(4096))
        said = value['answer'] if value['way'] == (way or way_in(engine)) else ''
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return ''
    return said if said in ANSWERS else ''


def state(engine, now=None):
    """What the phone panel shows: 'allow', 'refuse', 'ask' while a device waits for the answer, or ''."""
    try:
        way = way_in(engine)
    except (OSError, ValueError):
        return ''
    said = answer(engine, way)
    if said:
        return said
    with _lock:
        asked, at = _asked.get(str(engine), ('', 0))
    return 'ask' if asked == way and 0 <= (time.time() if now is None else now) - at < ASKED_SECONDS else ''


def looked(engine):
    """A page on this computer read what waits for an answer, so a question is seen here."""
    with _lock:
        _looked[str(engine)] = time.monotonic()


def told(engine, said):
    """What the waiting device is told: 'closed' in place of 'ask' while no page here is looked at."""
    with _lock:
        at = _looked.get(str(engine))
    return 'closed' if said == 'ask' and (at is None or time.monotonic() - at > LOOKED_SECONDS) else said


def heard(engine):
    """A device has something to say to the assistant: 'allow', 'refuse', or 'ask', and the person here is asked."""
    try:
        way = way_in(engine)
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).warning('[FreeVideo] Whether other devices may use the assistant could not be read (%s).', type(error).__name__)
        return 'ask'
    said = answer(engine, way)
    if not said:
        with _lock:
            _asked[str(engine)] = way, time.time()
    return said or 'ask'


def may_speak(engine):
    """Whether what another device has said may still reach the assistant: allowed, by the way in as it is now, and other
    devices can open FreeVideo at all."""
    from .agent.access import lan_enabled
    try:
        return answer(engine) == 'allow' and lan_enabled()
    except (OSError, ValueError):
        return False


def ever_open():
    """Whether other devices could open FreeVideo at any time, so far as this computer still knows."""
    from .comfy_bridge import installation_root
    from .desktop_runtime import launcher_root
    from .lan_page import last_switched
    try:
        copies = [value for root in (installation_root(), launcher_root()) for value in Store(root).current()]
        return (bool(last_switched(copies)[0]) or any(value.get('lan_access') for value in copies)
                or lan_password.is_set(installation_root()) or file(installation_root()).exists())
    except (OSError, ValueError):
        return True


def decide(engine, said):
    """Keep the person's answer; the caller holds the settings' lock (launcher_settings.Store.exclusive)."""
    if said not in ANSWERS:
        raise ValueError('allow or refuse')
    lan_password.save_private(file(engine), dict(version=1, answer=said, way=way_in(engine)))
    with _lock:
        _asked.pop(str(engine), None)
