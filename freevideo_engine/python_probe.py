"""Tell whether a Python can start FreeVideo's setup: ``python -I -B python_probe.py MODULE...``.

Exit 0 when it is a 64-bit Python 3.9 or later and loads every named module, 1 when it is older or 32-bit, and 3 when a
module cannot be loaded; the reason is printed on one line. The launchers name the modules the first setup program imports at start,
before it can show a reason of its own, so a Python whose extension modules do not load (a damaged ssl, for example) is
not chosen over one that works. A 32-bit one starts setup, but there it reads at most 4 GB of graphics memory, and on
Windows it is shown another system folder, without nvidia-smi.
"""
import sys


def problem(names):
    """``(exit code, reason)``; the code is 0 for a usable Python."""
    if sys.version_info < (3, 9):
        return 1, 'Python %d.%d is older than 3.9' % sys.version_info[:2]
    if sys.maxsize <= 2**32:
        return 1, 'Python %d.%d is a 32-bit Python, and FreeVideo needs a 64-bit one' % sys.version_info[:2]
    import importlib
    for name in names:
        try:
            importlib.import_module(name)
        except Exception as error:  # ImportError, or an OSError from a library that fails to load
            return 3, 'cannot load %s: %s' % (name, ' '.join(str(error).split()) or type(error).__name__)
    return 0, ''


if __name__ == '__main__':
    code, reason = problem(sys.argv[1:])
    if reason:
        print(reason)
    sys.exit(code)
