"""The connection key of programs on other computers: scripts and assistants that make images and videos here.

Off until the person at this computer turns it on in the launcher (or by `freevideo programs on`). The key opens the few
requests of program_routes and nothing else: no page, no work already made, no setting. The access link, the password and
the assistant's token do not open them. It is checked by the access proxy, which vouches for it to the page service with
its own proof (proxy_identity.PROGRAM); a request sent straight to the service with the key is refused.

The key ends when it is replaced or turned off, and with the way in it was made for (lan_assistant.way_in): another
password, another link or network access turned off by hand mean that nobody from before gets in, scripts as well. A restart
changes nothing. What cannot be read opens nothing.
"""
import hmac
import json
import re
import secrets
import time

from . import lan_assistant, lan_password, shared_file

FILE = 'lan-programs.json'
PREFIX = '/freevideo/programs/v1'
KEY = re.compile(r'fvp_[A-Za-z0-9_-]{43}')
# As sent, nothing decoded: a path that is written another way is no path of a program.
PATH = re.compile(re.escape(PREFIX) + r'(?:/files|/jobs(?:/[a-z0-9]{1,40}(?:/cancel|/result)?)?)?')


def file(engine):
    return lan_password.path(engine).with_name(FILE)


def _current(engine):
    """As current(), but a file that cannot be read now raises OSError."""
    try:
        value = json.loads(shared_file.read_text(file(engine)))
        row = value['keys'][0]
        if (value['version'] == 1 and KEY.fullmatch(row['key']) and re.fullmatch(r'[0-9a-f]{16}', row['id'])
                and value['way'] == lan_assistant.way_in(engine)):
            return dict(id=row['id'], key=row['key'])
    except (FileNotFoundError, ValueError, KeyError, TypeError, IndexError, RecursionError):
        pass
    return None


def current(engine):
    """{id, key} of the key in use, or None. The file holds a list, for more than one some day."""
    try:
        return _current(engine)
    except OSError:
        return None


class Ending:
    """Whether a key that was good has ended, for what goes on after it let somebody in: a task that waits, a file on its way.

    Letting in is strict, what cannot be read opens nothing. Taking away is not done for one look: a settings file that is being
    saved or scanned reads as empty or not at all for a moment, so the key has to be gone in two looks one after the other."""
    LOOKS, UNREAD = 2, 5

    def __init__(self, engine):
        self.engine, self.gone, self.unread = engine, 0, 0

    def ended(self, identity, *, unread_too=False):
        """One look. unread_too: a key that cannot be read for UNREAD looks counts as ended (a connection, never a task)."""
        try:
            row = _current(self.engine)
        except OSError:
            self.unread += 1
            return unread_too and self.unread >= self.UNREAD
        self.unread = 0
        self.gone = 0 if row is not None and row['id'] == identity else self.gone + 1
        return self.gone >= self.LOOKS


def renew(engine):
    """Turn it on, or replace the key: the one before opens nothing from here on. The caller holds the settings' lock
    (launcher_settings.Store.exclusive), as for off()."""
    row = dict(id=secrets.token_hex(8), key='fvp_' + secrets.token_urlsafe(32), name='', made_at=time.time())
    lan_password.save_private(file(engine), dict(version=1, way=lan_assistant.way_in(engine), keys=[row]))
    return dict(id=row['id'], key=row['key'])


def off(engine):
    file(engine).unlink(missing_ok=True)


def example(address, key):
    """One line that a terminal on Linux or macOS and the Windows Command Prompt read alike."""
    asked = json.dumps(dict(kind='video', prompt='A lighthouse by the sea at dusk', seconds=5), separators=(',', ':')).replace('"', '\\"')
    return 'curl -H "Authorization: Bearer %s" -H "Content-Type: application/json" -d "%s" %s/jobs' % (key, asked, address)


def who(engine, authorization):
    """The id of the key an Authorization header carries, or ''."""
    offered = authorization[7:].strip() if authorization[:7].lower() == 'bearer ' else ''
    if not KEY.fullmatch(offered):
        return ''
    row = current(engine)
    return row['id'] if row is not None and hmac.compare_digest(offered.encode(), row['key'].encode()) else ''
