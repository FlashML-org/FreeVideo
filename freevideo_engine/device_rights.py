"""What is changed on the computer that runs FreeVideo only: installing, measuring, the download settings, the model
folders, going back a version and updating by itself.

Another device (access_proxy) creates, watches, and presses Update; it does not change the computer it uses. A server
started for its devices (`freevideo server --listen`, proxy_identity.RUN_KEY) has no other screen: there every device
does all of it.
"""
from . import proxy_identity
from .comfy_monitor import from_this_machine

WORDS = 'Change this on the computer that runs FreeVideo.'

# POST /freevideo/setup/<name>
SETUP = frozenset(('inspect', 'install', 'use', 'cancel', 'calibrate', 'network-source', 'network-probe', 'network-token',
                   'model-directories', 'launcher-models'))
# What the installer's task tells every device: how far it is, not the folders it works in.
TASK = ('status', 'action', 'busy', 'interrupted', 'ready', 'wall_seconds', 'progress', 'phase_progress', 'active_tasks', 'download')


def may_change(request):
    """Whether this request may change the computer itself."""
    return from_this_machine(request) or bool(request.app.get(proxy_identity.RUN_KEY))


def refused(status=403):
    from aiohttp import web
    return web.json_response({'error': WORDS, 'reason': 'this_computer'}, status=status, headers={'Cache-Control': 'no-store'})


def setup_view(value):
    """GET /freevideo/setup as another device reads it: without the folders of this computer, and without the addresses of its proxy and of its own source
    of models."""
    discovery = dict(value['discovery'], this_computer=False, root='', detail='', libraries=[], extra_libraries=[])
    if isinstance(discovery.get('downloads'), dict):
        discovery['downloads'] = {key: item for key, item in discovery['downloads'].items() if key not in ('proxy_address', 'mirror_said')}
        if isinstance(discovery['downloads'].get('preferences'), dict):
            discovery['downloads']['preferences'] = {key: item for key, item in discovery['downloads']['preferences'].items() if key != 'mirror'}
    return dict(discovery=discovery, task={key: item for key, item in value['task'].items() if key in TASK})


def updates_view(value):
    """GET /freevideo/updates as another device reads it: the new version stays offered, the earlier ones do not."""
    value = dict(value, this_computer=False)
    launcher = value.get('launcher')
    if isinstance(launcher, dict):
        launcher = value['launcher'] = dict(launcher)
        if isinstance(launcher.get('rollback'), dict):
            launcher['rollback'] = {key: item for key, item in launcher['rollback'].items()
                                    if not key.startswith(('back', 'earlier', 'skipped'))}
        launcher['auto_update'] = None
    return value


def version_allowed(body):
    """Whether another device may ask for this switch: to the new version, or to stop one; not back, and not with
    updating by itself turned off."""
    return body.get('direction') in ('forward', 'cancel') and body.get('stay') is not True

