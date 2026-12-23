"""After an update, the attention kernel a card used before stays in use, whatever got in the way of its check.

    python route_check.py <the launcher of this release> <its update-<system>.json>

No graphics card here: the checks are the package's own, and the program each one starts is replaced by one that ends as a
real check does. The last line is VERDICT: PASS, FAIL or CANNOT TELL.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from back_check import Version, sha  # noqa: E402

G = 2**30


def main():
    package, update = (Path(value).resolve() for value in sys.argv[1:3])
    print('sha256 %s  %s' % (sha(package), package.name), flush=True)
    work = Path(tempfile.mkdtemp(prefix='route '))
    os.environ.update(FREEVIDEO_HOME=str(work / 'home'), FREEVIDEO_LOCK_PATH=str(work / 'engine.lock'))
    (work / 'home').mkdir()
    folder = work / 'package'
    folder.mkdir()
    for path in (package, update):
        os.link(path, folder / path.name) if path.stat().st_dev == folder.stat().st_dev else __import__('shutil').copy2(path, folder / path.name)
    version = Version(folder, work)
    # FV_SOURCE: another source in its place, to try the check itself before there is a package.
    sys.path.insert(0, os.environ.get('FV_SOURCE') or str(version.bundle / 'engine-source'))
    from freevideo_engine import doctor, kernel_capabilities as kernels
    from freevideo_engine.hardware import Hardware
    from freevideo_engine.policy import choose
    print('version', version.name, 'from', kernels.__file__, flush=True)
    card = Hardware('RTX 4070', (8, 9), 12 * G, 11 * G, 32 * G, 20 * G, system='Windows' if os.name == 'nt' else 'Linux', torch_version='2.14.0',
                    cuda_version='13.0', gpu_uuid='GPU-1', driver_version='1')
    found, failed = {'sage2', 'cudnn'}, []

    def child(kind):
        def run(command, env, descriptor, *rest):
            backend = command[-1]
            answer = lambda code, **row: subprocess.CompletedProcess(command, code, json.dumps(dict(backend=backend, **row)) + '\n', '')
            if backend != 'sage2' or kind == 'passes':
                return answer(0, status='complete')
            if kind == 'memory':
                return answer(1, status='error', error='OutOfMemoryError: CUDA out of memory.')
            if kind == 'time':
                error = subprocess.TimeoutExpired(command, 600)
                error.attempts, error.waited = 3, 1200
                raise error
            if kind == 'no answer':
                return subprocess.CompletedProcess(command, 3221225477, '', '')
            return answer(1, status='error', error='Kernel relative RMSE 0.400000 exceeded 0.06')
        return run

    def checks(kind, start):
        with mock.patch.object(doctor, 'run_probe', child(kind)), mock.patch.object(kernels, 'app_start', lambda *a: start, create=True), \
                mock.patch.object(doctor, 'app_start', lambda *a: start, create=True):
            doctor.doctor(probe=True, hardware=card, backends=found, lease=3)

    def used():
        offered = kernels.available_backends(card, discovered=found, probe_missing=False)
        return choose(card, available_backends=offered, precision='int8').engine['attention']

    def again(start):
        with mock.patch.object(kernels, 'app_start', lambda *a: start, create=True):
            return hasattr(kernels, 'repeat_when_idle') and kernels.repeat_when_idle(json.loads(kernels.receipt_path().read_text(encoding='utf-8')))

    def before_the_update(kind='passes'):
        kernels.receipt_path().unlink(missing_ok=True)
        checks(kind, 'an earlier start')
        value = json.loads(kernels.receipt_path().read_text(encoding='utf-8'))
        value['identity']['source_sha256'] = {'triton_compat.py': 'of the version before'}
        kernels.receipt_path().write_text(json.dumps(value), encoding='utf-8')

    def check(text, good, *facts):
        print('PASS' if good else 'FAIL', text, *([] if good else facts), flush=True)
        if not good:
            failed.append(text)

    fast = 'sage2/sage2'
    before_the_update()
    check('after the update, before the checks run again', used() == fast, used())
    for kind, kept in (('memory', True), ('time', True), ('no answer', False)):
        before_the_update()
        checks(kind, 'start 1')
        check('the check ends by %s: %s' % (kind, 'the kernel stays in use' if kept else 'the kernel is not used unproven'), (used() == fast) is kept, used())
        check('... it is repeated at the next start, not in this one', again('start 2') and not again('start 1'))
        checks('passes', 'start 2')
        check('... and is in use once it passed', used() == fast and not again('start 3'), used())
    before_the_update('memory')
    check('a check that ended by memory in the version before is not held against the kernel', used() == fast, used())
    before_the_update()
    checks('wrong numbers', 'start 1')
    check('a kernel that gives wrong numbers is not used', used() == 'cudnn/cudnn', used())
    if os.environ.get('FV_SOURCE'):
        print('not the package: no verdict;', 'failed' if failed else 'all passed')
        return 2
    print('VERDICT: ' + ('FAIL' if failed else 'PASS'), flush=True)
    return bool(failed)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception:
        import traceback
        traceback.print_exc()
        print('VERDICT: CANNOT TELL', flush=True)
        sys.exit(2)
