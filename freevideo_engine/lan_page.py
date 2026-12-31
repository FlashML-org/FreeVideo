"""Local page LAN settings, independent of the HTTP server."""
import json
from pathlib import Path
import socket
import time

from . import lan_addresses, lan_assistant, lan_auth, lan_password
from .launcher_settings import Store, default_language

# Why the launcher could not open phone access, for the page's phone panel.
# The launcher writes it when opening fails; turning the switch from the page clears it.
FAILURE_FILE = 'lan-failure.json'
REASONS = ('ports_in_use', 'comfy_on_network', 'failed')
# An older note belongs to an earlier session; the panel then just shows the switch off.
FAILURE_SECONDS = 600


def note_failure(engine, reason):
    try:
        path = Path(engine) / 'launcher' / FAILURE_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(reason=reason if reason in REASONS else 'failed')), encoding='utf-8')
    except OSError:
        pass


def forget_failure(engine):
    try:
        (Path(engine) / 'launcher' / FAILURE_FILE).unlink()
    except OSError:
        pass


def failure(engine):
    path = Path(engine) / 'launcher' / FAILURE_FILE
    try:
        if not 0 <= time.time() - path.stat().st_mtime <= FAILURE_SECONDS:
            return ''
        reason = json.loads(path.read_text(encoding='utf-8')).get('reason')
    except (OSError, ValueError, AttributeError):
        return ''
    return reason if reason in REASONS else ''


# One of these with an address, from the phone panel: allow and ignore answer a device that waits (lan_addresses).
ADDRESS_FIELDS = ('allow', 'ignore', 'unignore', 'remove')


class LanUnavailable(RuntimeError):
    """The launcher has not recorded an installation on this computer."""


class InvalidRequest(ValueError):
    def __init__(self, field, allowed, got):
        self.field, self.allowed, self.got = field, allowed, got
        super().__init__('%s must be %s' % (field or 'body', allowed))


def last_switched(copies):
    """(when, on) of the last use of the switch among saved settings, here or in the launcher; (0, True) before the first.
    A later save of another setting may still carry an older lan_access: this is what the use of the switch itself said."""
    last = max(copies, key=lambda saved: saved.get('lan_switched_at_ns', 0), default={})
    return last.get('lan_switched_at_ns', 0), 'lan_switched_at_ns' not in last or last.get('lan_switched_on') is True


def run_open(run, engine=None):
    """Whether `freevideo server --listen` (proxy_identity.RUN_KEY of the page service) still lets other devices in: until
    network access is turned off, here or in the launcher, after it started."""
    from .comfy_bridge import installation_root
    from .desktop_runtime import launcher_root
    try:
        at, on = last_switched(value for root in (engine or installation_root(), launcher_root()) for value in Store(root).current())
    except (OSError, ValueError):
        return False
    return at <= run['since'] or on


def read_run(engine, run):
    from urllib.parse import urlsplit
    from .comfy_launcher_runtime import lan_access_links
    enabled, password_set, outward = run_open(run, engine), lan_password.is_set(engine), urlsplit(run['url'])
    auth = lan_auth.PasswordAuth(engine)
    auth.reload()
    links = lan_access_links(engine, outward.port, password_set=password_set, host=outward.hostname, scheme=outward.scheme) if enabled else []
    return dict(available=True, enabled=enabled, starting=False, link=links[0] if links else '', password_set=password_set,
                devices=len(auth.devices(time.time())), min_length=lan_password.MIN_LENGTH, reason='no_address' if enabled and not links else '',
                assistant=None, **lan_addresses.view(engine))


def read(engine, run=None):
    if run:
        return read_run(engine, run)
    installation = Store(engine).read().get('installation')
    flag = bool(installation and installation.get('lan_access') is True)
    port = installation.get('lan_port') if installation else None
    enabled = False
    if flag and port is not None:
        try:
            with socket.create_connection((installation.get('lan_host') or '127.0.0.1', port), timeout=.3):
                enabled = True
        except OSError:
            pass
    password_set = lan_password.is_set(engine)
    auth = lan_auth.PasswordAuth(engine)
    auth.reload()
    link = ''
    if enabled:
        from .comfy_launcher_runtime import lan_access_links
        links = lan_access_links(engine, port, password_set=password_set, host=installation.get('lan_host'))
        link = links[0] if links else ''
    # Listening without a network address, or the launcher's last attempt failed.
    reason = ('no_address' if enabled and not link else '' if enabled or installation is None
              else failure(engine))
    if flag and not enabled and not reason and installation.get('lan_host'):
        from .comfy_launcher_runtime import address_here
        reason = '' if address_here(installation['lan_host']) else 'failed'     # it waits for that address
    return dict(available=installation is not None, enabled=enabled, starting=flag and not enabled and not reason,
                link=link, password_set=password_set, devices=len(auth.devices(time.time())),
                min_length=lan_password.MIN_LENGTH, reason=reason, assistant=lan_assistant.state(engine), **lan_addresses.view(engine))


def apply(engine, body, run=None):
    if not isinstance(body, dict) or not body:
        raise InvalidRequest('', 'a nonempty object containing enabled, password or what to do with an address', body)
    for field in body:
        if field not in ('enabled', 'password', 'assistant') + ADDRESS_FIELDS:
            raise InvalidRequest(field, 'absent (unknown field)', None)
    if 'enabled' in body and type(body['enabled']) is not bool:
        raise InvalidRequest('enabled', 'a boolean', body['enabled'])
    if 'password' in body:
        password = body['password']
        if password is not None and not isinstance(password, str):
            raise InvalidRequest('password', 'a string or null', password)
        if isinstance(password, str) and len(password) < lan_password.MIN_LENGTH:
            raise InvalidRequest('password', 'at least %d characters (min_length=%d)' % (
                lan_password.MIN_LENGTH, lan_password.MIN_LENGTH), password)
    if 'assistant' in body and (run or len(body) > 1 or body['assistant'] not in lan_assistant.ANSWERS):
        raise InvalidRequest('assistant', 'allow or refuse, by itself, where the person at this computer is asked', body['assistant'])
    asked = [field for field in ADDRESS_FIELDS if field in body]
    if len(asked) > 1:
        raise InvalidRequest(asked[1], 'one address at a time', body[asked[1]])
    for field in asked:
        if lan_addresses.parse(body[field]) != body[field]:
            raise InvalidRequest(field, 'an address of a private network with its port', body[field])
    store = Store(engine)
    with store.exclusive():
        for field in asked:
            # The page allows what a signed-in device came by, nothing it made up; `freevideo allow-address` allows any.
            if field in ('allow', 'ignore') and body[field] not in lan_addresses.view(engine)['asking']:
                raise InvalidRequest(field, 'an address that is waiting for an answer', body[field])
            try:
                lan_addresses.decide(engine, field, body[field])
            except lan_addresses.Full:
                raise InvalidRequest(field, 'at most %d addresses allowed' % lan_addresses.ALLOWED_MOST, body[field]) from None
        if 'assistant' in body:
            lan_assistant.decide(engine, body['assistant'])
            return read(engine, run)
        if len(asked) == len(body):
            return read(engine, run)
        saved = store.read()
        installation = saved.get('installation')
        if installation is None and not run:
            raise LanUnavailable()
        # Validate the whole request and installation before changing authentication.
        if 'password' in body:
            if body['password'] is None:
                lan_password.remove(engine)
            else:
                lan_password.set_password(engine, body['password'])
        if 'enabled' in body:
            # A new attempt (or turning it off) replaces the last failure.
            forget_failure(engine)
            if installation is not None:
                # The one address opened in the launcher stays the one: a switch turned off and on never opens more.
                installation = dict(installation, lan_access=body['enabled'])
            saved.update(lan_switched_at_ns=time.time_ns(), lan_switched_on=body['enabled'])
            # access.lan_enabled() checks the current top-level permission copies.
            saved['lan_access'] = body['enabled']
            store.write_locked(saved, saved.get('language', default_language()), installation, saved.get('setup'))
    return read(engine, run)
