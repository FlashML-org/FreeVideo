"""PEP 517 backend: setuptools, except that on Windows what a build no longer needs may fail to be deleted.

Security software or an indexer often holds a file the build has just written, so the folder cannot be removed
([WinError 145] / 32 / 5 in tempfile or shutil), at the end or in the middle of a build. That is not a build failure: the
leftover is harmless, and everything else is passed to setuptools unchanged."""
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


class Leaving:
    """A module for setuptools' own use whose function `name` leaves what cannot be deleted, where `harmless(path)`."""

    def __init__(self, module, name, harmless):
        def delete(path, *args, **options):
            try:
                return getattr(module, name)(path, *args, **options)
            except OSError:
                if not harmless(str(path)):
                    raise
        self._module = module
        setattr(self, name, delete)

    def __getattr__(self, name):
        return getattr(self._module, name)


def leave_metadata(command):
    """setuptools writes the package's .egg-info, copies it into the .dist-info and deletes it, and an empty list of links
    with it, at once. The first stays in the build's own temporary folder, the second says nothing. A .dist-info from before
    must go: what is in it would get into the wheel.

    A first installation builds with the setuptools of that day: one arranged in another way is used as it is."""
    for name, function, leftover in (('_shutil', 'rmtree', '.egg-info'), ('os', 'unlink', 'dependency_links.txt')):
        module = getattr(command, name, None)
        if callable(getattr(module, function, None)):
            setattr(command, name, Leaving(module, function, lambda path, leftover=leftover: path.endswith(leftover)))


if sys.platform == 'win32':
    lenient()  # Before setuptools binds the name with "from tempfile import TemporaryDirectory".

from setuptools import build_meta as _build_meta  # noqa: E402

if sys.platform == 'win32':
    from setuptools.command import editable_wheel as _editable_wheel  # noqa: E402
    lenient([_editable_wheel, _build_meta])
    try:
        from setuptools.command import bdist_wheel as _bdist_wheel  # noqa: E402
    except ImportError:
        pass
    else:
        leave_metadata(_bdist_wheel)

get_requires_for_build_wheel = _build_meta.get_requires_for_build_wheel
get_requires_for_build_sdist = _build_meta.get_requires_for_build_sdist
get_requires_for_build_editable = _build_meta.get_requires_for_build_editable
prepare_metadata_for_build_wheel = _build_meta.prepare_metadata_for_build_wheel
prepare_metadata_for_build_editable = _build_meta.prepare_metadata_for_build_editable
build_wheel = _build_meta.build_wheel
build_sdist = _build_meta.build_sdist
build_editable = _build_meta.build_editable
