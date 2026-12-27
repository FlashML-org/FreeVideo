"""Tests that need PyTorch, SciPy or the VDN source skip, with the reason, where it is missing (the CPU job of
.github/workflows/ci.yml installs none of them); where they are installed the tests run as usual."""
import importlib.util
import unittest

REASONS = {
    'torch': 'PyTorch is not installed here (the CPU CI job has none); runs where it is installed',
    'scipy': 'SciPy is not installed here (the CPU CI job has none); runs where it is installed',
    'tokenizers': 'the tokenizers library is not installed here; runs where it is installed',
    'vdn': 'the VDN source is not set up here (FREEVIDEO_VDN_ROOT); runs where it is',
}


def _vdn_present():
    try:
        from freevideo_engine.paths import vdn_root
        return (vdn_root().resolve() / 'src' / 'models' / 'hybrid_attention.py').is_file()
    except Exception:
        return False


def missing(*names):
    """The first of ``names`` that is not available, or None."""
    for name in names:
        if not (_vdn_present() if name == 'vdn' else importlib.util.find_spec(name) is not None):
            return name
    return None


def needs(*names):
    """Skip a test or a class when one of ``names`` ('torch', 'scipy', 'vdn') is missing."""
    absent = missing(*names)
    return unittest.skip(REASONS[absent]) if absent else (lambda item: item)


def require(*names):
    """At the top of a test module whose every test needs ``names``: skip the module where one is missing."""
    absent = missing(*names)
    if absent:
        raise unittest.SkipTest(REASONS[absent])


# A test module that calls require() at its top stops importing there. Test discovery reports that as a skipped module,
# but `python -m unittest tests.test_x` (how ci.yml names its modules) lets the SkipTest escape and ends the whole run.
# This loader, installed by tests/__init__.py for tests.test_* modules only, turns that SkipTest into one skipped test
# with the same reason; every other module imports exactly as before.
import importlib.abc
import importlib.machinery
import sys


class _SkippingLoader(importlib.machinery.SourceFileLoader):
    def exec_module(self, module):
        try:
            super().exec_module(module)
        except unittest.SkipTest as skip:
            reason = str(skip)

            class ModuleSkipped(unittest.TestCase):
                def test_module(self):
                    raise unittest.SkipTest(reason)

            ModuleSkipped.__module__ = module.__name__
            module.ModuleSkipped = ModuleSkipped


class _Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if not name.startswith('tests.test_'):
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        if spec is not None and type(spec.loader) is importlib.machinery.SourceFileLoader:
            spec.loader = _SkippingLoader(spec.loader.name, spec.loader.path)
        return spec


def install():
    if not any(isinstance(finder, _Finder) for finder in sys.meta_path):
        sys.meta_path.insert(0, _Finder())
