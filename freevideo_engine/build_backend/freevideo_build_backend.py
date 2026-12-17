"""PEP 517 backend: setuptools, except that on Windows a build's temporary folders may fail to be deleted.

Security software or an indexer often holds a file the build has just written, so the folder cannot be removed
([WinError 145] / 32 / 5 in tempfile or shutil) after the wheel has been built. That is not a build failure: the
leftover folder is harmless, and everything else is passed to setuptools unchanged."""
import sys
import tempfile


class LenientTemporaryDirectory(tempfile.TemporaryDirectory):
    def __init__(self, suffix=None, prefix=None, dir=None, ignore_cleanup_errors=True, **options):
        super().__init__(suffix, prefix, dir, ignore_cleanup_errors=True, **options)


def lenient(modules=None):
    """Make every temporary folder created from now on (and in the given modules) ignore cleanup errors."""
    tempfile.TemporaryDirectory = LenientTemporaryDirectory
    for module in modules or ():
        if getattr(module, 'TemporaryDirectory', None) is not None:
            module.TemporaryDirectory = LenientTemporaryDirectory


if sys.platform == 'win32':
    lenient()  # Before setuptools binds the name with "from tempfile import TemporaryDirectory".

from setuptools import build_meta as _build_meta  # noqa: E402

if sys.platform == 'win32':
    from setuptools.command import editable_wheel as _editable_wheel  # noqa: E402
    lenient([_editable_wheel, _build_meta])

get_requires_for_build_wheel = _build_meta.get_requires_for_build_wheel
get_requires_for_build_sdist = _build_meta.get_requires_for_build_sdist
get_requires_for_build_editable = _build_meta.get_requires_for_build_editable
prepare_metadata_for_build_wheel = _build_meta.prepare_metadata_for_build_wheel
prepare_metadata_for_build_editable = _build_meta.prepare_metadata_for_build_editable
build_wheel = _build_meta.build_wheel
build_sdist = _build_meta.build_sdist
build_editable = _build_meta.build_editable
