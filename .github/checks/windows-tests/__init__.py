import atexit
import os
import socketserver
import tempfile

# A test's own local HTTP server looks at its stop flag every half second, so each shutdown() waited up to that long.
# Only the default changes: a server that gives its own poll_interval keeps it.
socketserver.BaseServer.serve_forever.__defaults__ = (.02,)

# The stored usage habit belongs to the installation; no test may read or write it.
if 'FREEVIDEO_USAGE_HABIT' not in os.environ:
    _habit_directory = tempfile.TemporaryDirectory()
    atexit.register(_habit_directory.cleanup)
    os.environ['FREEVIDEO_USAGE_HABIT'] = os.path.join(_habit_directory.name, 'habit.json')
# A test that starts the launcher never downloads the page service's own Python environment (page_environment.ENV).
os.environ.setdefault('FREEVIDEO_PAGE_ENVIRONMENT', 'off')
# Nor times the update sources before a download (launcher_update.fastest_first); its own tests turn it on.
os.environ.setdefault('FREEVIDEO_UPDATE_PROBE', 'off')
# Nor asks whether this computer has internet, but in that check's own tests.
from freevideo_engine import connection as _connection  # noqa: E402
_connection.Watch.asks = staticmethod(lambda: False)
# Likewise whether this installation ever generated (first_generation.py): a test's generation never marks the real one.
if 'FREEVIDEO_FIRST_GENERATION' not in os.environ:
    _first_directory = tempfile.TemporaryDirectory()
    atexit.register(_first_directory.cleanup)
    os.environ['FREEVIDEO_FIRST_GENERATION'] = os.path.join(_first_directory.name, 'generated.json')

# A test module whose every test needs an optional dependency (PyTorch, SciPy, VDN) is reported as skipped where it is
# missing, also when ci.yml names the module directly (tests/optional_deps.py).
from . import optional_deps as _optional_deps  # noqa: E402
_optional_deps.install()

# The host's server, folders and arguments are what the page service installs (host.install). Many tests give them as
# stand-in `server` / `folder_paths` / `comfy.cli_args` modules in sys.modules; until each moves to host.install, the
# host reads those stand-ins when no page service is installed. Production code never does.
import sys as _sys  # noqa: E402
from freevideo_engine import host as _host  # noqa: E402

_host_server, _host_folders, _host_cli_args = _host.server, _host.folders, _host.cli_args


def _stand_in_server(load=True):
    found = _host_server(load)
    if found is not None:
        return found
    return getattr(getattr(_sys.modules.get('server'), 'PromptServer', None), 'instance', None)


def _stand_in_folders():
    if _host._installed is None and _sys.modules.get('folder_paths') is not None:
        return _sys.modules['folder_paths']
    return _host_folders()


def _stand_in_cli_args():
    if _host._installed is None:
        arguments = getattr(_sys.modules.get('comfy.cli_args'), 'args', None)
        if arguments is not None:
            return arguments
    return _host_cli_args()


_host.server, _host.folders, _host.cli_args = _stand_in_server, _stand_in_folders, _stand_in_cli_args

# The record of private files (private_store) of the installation on this computer: no test may write there either. A test that
# names an installation of its own keeps it.
from freevideo_engine import paths as _paths, private_store as _private_store  # noqa: E402
_store_root, _installed, _store_directory = _private_store.store_root, _paths.data_root(), tempfile.TemporaryDirectory()
atexit.register(_store_directory.cleanup)


def _own_store_root(root=None):
    if root is None and _paths.data_root() == _installed:
        return _private_store.Path(_store_directory.name)
    return _store_root(root)


_private_store.store_root = _own_store_root
