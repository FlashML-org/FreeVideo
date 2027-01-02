"""FreeVideo inference policies layered over the pinned VDN model."""
__version__ = "2026.9.16.41444"

# Release builds stamp one UTC version into both the GUI and deployed engine.
from pathlib import Path as _Path
_build_version = _Path(__file__).with_name('build-version.txt')
try:
    from .launcher_code import install as _compiled_once
    _compiled_once()          # first, so that all that follows is read and not compiled; only after a small update of the launcher
except ModuleNotFoundError as _error:
    if _error.name != __name__ + '.launcher_code':       # as below
        raise
try:
    from .long_paths import io_path as _io_path
except ModuleNotFoundError as _error:
    # Version-stamp probes may copy only this initializer, without the engine.
    # A complete launcher always has long_paths; do not hide its import errors.
    if _error.name != __name__ + '.long_paths':
        raise
else:
    from .windows_answers import install as _answer_platform
    _answer_platform()          # before anything asks Windows about itself
    import sys as _sys
    if _sys.platform == 'win32':
        from . import windows_ssl as _windows_ssl  # noqa: F401  before anything of this process makes a TLS context, as importing aiohttp does
    elif _sys.platform == 'darwin':
        from . import mac_certificates as _mac_certificates  # noqa: F401  likewise
    _build_version = _io_path(_build_version)
    from .long_paths import start_process as _start_process
    _start_process()
    from .triton_compat import own_temporary_environment as _temporary_environment
    _temporary_environment()
    from .library_path import isolate as _isolate_libraries
    _isolate_libraries()
    from .library_index import install as _models_listed_once
    _models_listed_once()
if _build_version.is_file():
    __version__ = _build_version.read_text(encoding='utf-8').strip()
