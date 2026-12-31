"""On a Mac that never had a Python installed: the app of this run asks for a new version, and gets an answer.

    python mac_issuers.py <work folder> <this run's disk image>

The runner has a Python from python.org's folder, and with it a list of certificate issuers most Macs do not have. That file is put
aside, and the app opens by itself and asks the real addresses. Its copy is told to be an older version, so an answer leaves
a record of the newer one; a record is the only thing that counts. Each app has a folder of its own, and the lists are put back.
  1. The published 0.8.1 must fail here for its certificates. Where it does not, this check sees nothing: CANNOT TELL.
  2. This run's app gets its answer without that file, by the list that is a part of macOS.
The last line is VERDICT: PASS, FAIL or CANNOT TELL. Only on a computer that is thrown away afterwards."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

import older_app

BEFORE = 'v0.8.1'
FRAMEWORK, SYSTEM = Path('/Library/Frameworks/Python.framework/Versions/3.12/etc/openssl/cert.pem'), Path('/etc/ssl/cert.pem')
WAITS, TRIES = 90, 3
MANUAL = older_app.CODE + '''
from freevideo_engine.launcher_settings import Store
Store(home).save_auto_update(on=False, asked=True)'''


def aside(path):
    return path.with_name(path.name + '.aside')


def root(*command):
    subprocess.run(['sudo', *map(str, command)], check=True)


def put_aside(path):
    if os.path.lexists(path):
        root('mv', path, aside(path))
    if os.path.lexists(path):
        raise older_app.CannotTell('%s is still there' % path)


def put_back(path):
    if os.path.lexists(aside(path)):
        root('mv', aside(path), path)


def older(app):
    """The copy says it is an older version: then the version that is offered now is a newer one."""
    rows = [path for path in app.rglob('launcher-build.json') if not path.is_symlink() and 'engine-source' not in path.parts]
    if not rows:
        raise older_app.CannotTell('the app does not say its version where it is looked for')
    for path in rows:
        said = json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps(dict(said, product_version='0.7.0', revision='0' * 40, built_at=1)), encoding='utf-8')


def asks(work, image, name):
    """(the version it found, what it noted about the addresses it asked)"""
    computer = older_app.Mac(work / name)
    computer.install(image)
    older(computer.app)
    done = computer.code(MANUAL)
    if done.returncode:
        raise older_app.CannotTell('the settings were not written: ' + done.stderr[-800:])
    for one in ('SSL_CERT_FILE', 'SSL_CERT_DIR'):
        computer.env.pop(one, None)
    found, log = computer.home / 'updates/available.json', computer.home / 'updates/update-sources.log'
    said = ''
    try:
        for number in range(TRIES):
            before = len(said)
            subprocess.Popen([computer.env['FREEVIDEO_OPEN'], str(computer.app)], env=computer.env)
            began = time.monotonic()
            while time.monotonic() < began + WAITS and (computer.running() or time.monotonic() < began + 15) and not found.is_file() and said.count('\n', before) < 2:      # it has ended, or both addresses failed
                time.sleep(2)
                said = log.read_text(encoding='utf-8', errors='replace') if log.is_file() else ''
            up = computer.running()
            computer.close()
            if found.is_file() or refused(said):
                break
            print('NOTE %s, try %d: no answer; it ran as %s; it noted: %s' % (name, number + 1, up or 'nothing', said[before:].strip() or 'nothing'), flush=True)
    finally:
        computer.close()
    answer = json.loads(found.read_text(encoding='utf-8')) if found.is_file() else {}
    print('NOTE %s found %s, answered by %s; it noted: %s' % (name, answer.get('product_version'), answer.get('_update_sources'), said.strip() or 'nothing'), flush=True)
    if not answer and not said:
        print((computer.home / 'app.log').read_text(errors='replace')[-1500:] if (computer.home / 'app.log').is_file() else 'the app wrote nothing', flush=True)
    return answer.get('product_version'), said


def refused(said):
    """Whether an address was refused for its certificate."""
    return ': tls' in said


def main():
    work, image = (Path(value).resolve() for value in sys.argv[1:3])
    if sys.platform != 'darwin' or os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('Only on a computer that is thrown away afterwards.')
    work.mkdir(parents=True)
    return walk(work, image)


def walk(work, image):
    failed, verdict = [], 'CANNOT TELL'

    def check(text, good, *facts):
        print('PASS' if good else 'FAIL', text, *([] if good else facts), flush=True)
        if not good:
            failed.append(text)
    try:
        published = work / older_app.DMG
        urllib.request.urlretrieve('https://github.com/FlashML-org/FreeVideo/releases/download/%s/%s' % (BEFORE, older_app.DMG), published)
        print('NOTE the list of the installed Python is %s, the system\'s is %s' % tuple('there' if path.exists() else 'not there' for path in (FRAMEWORK, SYSTEM)), flush=True)
        put_aside(FRAMEWORK)
        got, said = asks(work, published, 'the published ' + BEFORE)
        if got or not refused(said):
            raise older_app.CannotTell('the published app has no trouble here, so nothing can be seen')
        print('PASS here the published app cannot ask, as on a Mac without Python', flush=True)
        got, said = asks(work, image, 'the new app')
        check('without that list the new app gets its answer', got and not refused(said), got, said)
        verdict = 'FAIL' if failed else 'PASS'
    except older_app.CannotTell as error:
        print('STOPPED', error, flush=True)
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        put_back(FRAMEWORK)
    print('VERDICT: ' + verdict, flush=True)
    return dict(PASS=0, FAIL=1).get(verdict, 2)


if __name__ == '__main__':
    sys.exit(main())
