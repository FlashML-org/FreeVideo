"""Release check: the Mac's own encoding and decoding give the same numbers on Metal, bit for bit.

    <the installed environment's python> metal_check.py <source> <test module>...

The source's own cases, run with what a first installation put on this Mac. A case that is left out for want of Metal is not passed:
a virtual Mac can say that it has Metal and then refuse every allocation, so one is tried first."""
import sys
import unittest
from pathlib import Path

sys.path[:0] = [sys.argv[1], str(Path(__file__).resolve().parent)]
import torch


def metal():
    """Why the Metal of this Mac cannot be used, or None."""
    if not torch.backends.mps.is_available():
        return 'torch %s says there is none' % torch.__version__
    try:
        value = torch.ones(1024, 1024, device='mps')
        return None if float((value @ value)[0, 0].cpu()) == 1024. else 'a plain product came out wrong'
    except RuntimeError as error:
        return str(error)[:500]


def cases(suite):
    for one in suite:
        yield from cases(one) if isinstance(one, unittest.TestSuite) else (one,)


def main():
    why = metal()
    print('Metal:', why or 'works', flush=True)
    suite = unittest.defaultTestLoader.loadTestsFromNames(sys.argv[2:])
    native = {case.id() for case in cases(suite) if case.id().rpartition('.')[2].startswith('test_native_')}
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(suite)
    left_out = {case.id() for case, _ in result.skipped}
    print('cases on Metal: %d, left out: %d; all cases: %d, left out: %d' % (len(native), len(native & left_out), result.testsRun, len(left_out)))
    if why:       # what failed for want of memory there says nothing of the code
        verdict = 'CANNOT TELL (no Metal to use here)'
    elif not result.wasSuccessful():
        verdict = 'FAIL'
    else:
        verdict = 'PASS' if native and not left_out else 'CANNOT TELL (cases were left out)'
    print('VERDICT:', verdict, flush=True)
    return verdict != 'PASS'


if __name__ == '__main__':
    sys.exit(main())
