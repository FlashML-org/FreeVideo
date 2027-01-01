"""A folder of the installation that Windows lets nobody move: the installer says so, "Fix and retry" is pressed in the launcher's own window,
Windows' own icacls.exe gives the folder its permissions back (asked for with administrator rights, as on a person's computer), and the same
move then works.

    python repair_folder.py <source of this package> <new empty folder> [en|zh]

Real: the installer's move and its words, the window and the press, the question to Windows, the permissions. What stands in: what "retry"
starts is that one move, not a whole installation. On a build machine Windows allows it without showing its question. Elsewhere than on Windows
it only rehearses: the folder is locked and unlocked the way that system has. The last line is VERDICT: PASS or FAIL."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import Mock, patch

SOURCE, OUT, LANGUAGE = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), (sys.argv[3:] or ['en'])[0]
WORDS = dict(en='Fix and retry', zh='修复并重试')[LANGUAGE]
WINDOWS = os.name == 'nt'
OUT.mkdir(parents=True)
os.environ.update(FREEVIDEO_HOME='', FREEVIDEO_LAUNCHER_HOME=str(OUT / 'home'), FREEVIDEO_DOCUMENTS_HOME=str(OUT / 'documents'))
sys.path.insert(0, str(SOURCE))
bad = []


def say(good, words, *found):
    print('PASS' if good else 'FAIL', words, *(str(one)[:700] for one in found), flush=True)
    if not good:
        bad.append(words)
    return good


def icacls(*arguments):
    done = subprocess.run(['icacls', *map(str, arguments)], capture_output=True, encoding='utf-8', errors='replace', timeout=60)
    print('   icacls', *map(str, arguments[1:]), '->', done.returncode, flush=True)
    return done.returncode == 0


def lock(root, folder):
    """Nobody but the system may do anything with the folder; above it people may change things, but not delete what is in there by that alone."""
    if not WINDOWS:
        folder.parent.chmod(0o555)
        return True
    return (icacls(root, '/inheritance:r', '/grant', '*S-1-1-0:(OI)(CI)M', '*S-1-5-18:(OI)(CI)F')
            # Whatever else is given there: neither the folder itself nor what is in the one above it may be deleted, and so it cannot be moved.
            and icacls(folder.parent, '/deny', '*S-1-1-0:(DC)')
            and icacls(folder, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F')
            and icacls(folder, '/deny', '*S-1-1-0:(DE)'))


class NotLocked(Exception):
    """The folder can still be moved here, so nothing of what follows is seen."""


def told(*folders):
    for folder in folders:
        done = subprocess.run(['icacls', str(folder)], capture_output=True, text=True, errors='replace')
        print('   permissions of', folder.name + ':', ' | '.join(line.replace(str(folder), '').strip() for line in done.stdout.splitlines() if line.strip()), flush=True)


def moved(folder):
    """What the installer does with it: '' when it can be moved (and it is put back), or the refusal."""
    other = folder.with_name('moved-by-the-check')
    try:
        folder.rename(other)
        other.rename(folder)
        return ''
    except OSError as error:
        return str(error)


def main():
    from freevideo_engine import install, install_permissions
    dependencies = json.loads((SOURCE / 'freevideo_engine/dependencies.json').read_text(encoding='utf-8'))
    engine = OUT / 'My 视频' / 'FreeVideo-engine'
    vdn = engine / 'vendor' / 'vdn'
    folder = vdn / dependencies['vdn']['diffusers_subdirectory']
    (folder / 'inside').mkdir(parents=True)
    (folder / 'inside' / 'kept.txt').write_text('kept', encoding='utf-8')
    say(moved(folder) == '', 'before, the folder can be moved')
    locked, refusal = lock(engine, folder), moved(folder)
    if WINDOWS:
        told(engine, folder.parent, *([] if refusal else [folder]))
    if not locked or not refusal:
        raise NotLocked('the permissions were %s, and the folder can %s' % ('set' if locked else 'not set', 'not be moved' if refusal else 'still be moved'))
    say(True, 'the folder is locked: it cannot be moved', refusal)
    try:
        install.prepare_diffusers(vdn, dependencies)
        said = ''
    except RuntimeError as error:
        said = str(error)
    if not say(install.FOLDER_DENIED in said, 'the installer itself says so', said):
        return
    if not WINDOWS:
        said = said.replace('[Errno 13]', '[WinError 5]')
        patch('freevideo_engine.launcher_session.Session._repairable', return_value=True).start()
        patch.object(install_permissions, 'repair', lambda path, root: [time.sleep(1), folder.parent.chmod(0o755), 'done'][-1]).start()

    for name, value in (('freevideo_engine.windows_ux.browser_routes', []), ('freevideo_engine.graphics_card.cards', None),
                        ('freevideo_engine.launcher_session.Session.auto_update_due', False), ('freevideo_engine.launcher_session.Session.failed_start_update_due', False)):
        patch(name, return_value=value).start()
    from PySide6.QtCore import QPointF, Qt
    from PySide6.QtTest import QTest
    from freevideo_engine.launcher_session import Session
    from freevideo_engine.launcher_settings import Store
    from freevideo_engine.modern_launcher import create_ui
    controller = Mock(state={"status": "failed"}, busy=False, selection=None, section=None)
    controller.restore.return_value = False
    controller.terminal_sources.return_value = []
    session = Session(SOURCE, controller=controller, store=Store(OUT / 'home' / 'legacy', documents=OUT / 'documents'), smoke=True)
    session.language = LANGUAGE
    session.form.update(engine=str(engine))
    app, qml, window, bridge = create_ui(session)
    window.resize(1180, 820)
    tried, stages, real = [], [], session.action

    def action(name, *rest):
        if name != 'retry':
            return real(name, *rest)
        tried.append(moved(folder))
        session.error = tried[-1] and said
    session.action = action
    bridge.folderFixChanged.connect(lambda: stages.append(bridge.folderFix))

    def pump(seconds=.1):
        bridge.refresh()
        QTest.qWait(int(seconds * 1000))
        app.processEvents()

    def keys():
        left = [window.contentItem()]
        while left:
            one = left.pop()
            if one.isVisible():
                left += one.childItems()
                if one.inherits('QQuickAbstractButton') and str(one.property('text') or '').replace('\u2060', '').replace('\u00a0', ' ') == WORDS:
                    yield one
    session.page, session.error = 'progress', said
    end = time.monotonic() + 20
    while not list(keys()) and time.monotonic() < end:
        pump()
    for _ in range(8):
        pump()
    found = list(keys())
    window.grabWindow().save(str(OUT / 'before.png'))
    failure = (bridge.value.get('failure') or {})
    if not say(len(found) == 1 and found[0].isEnabled(), 'the window has the key "%s", once' % WORDS, len(found), {name: failure.get(name) for name in ('title', 'fix', 'path')}):
        return
    at = found[0].mapToScene(QPointF(found[0].width() / 2, found[0].height() / 2)).toPoint()
    inside = 0 <= at.x() < window.width() and 0 <= at.y() < window.height()
    say(inside, 'it is in the window', at.x(), at.y())
    began = time.monotonic()
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, at)
    shown = False
    while not tried and time.monotonic() - began < 90:
        pump(.05)
        if bridge.folderFix and not shown:
            shown = True
            window.grabWindow().save(str(OUT / 'during.png'))
    print('   stages:', stages, '%.1f s' % (time.monotonic() - began), flush=True)
    say(stages[:1] == ['asking'] and stages[-1:] == [''], 'the key says that it waits, and then no more', stages)
    say(len(tried) == 1, 'and it is tried again by itself, once', len(tried))
    say(tried[:1] == [''], 'the folder can be moved now', tried)
    for _ in range(8):
        pump()
    window.grabWindow().save(str(OUT / 'after.png'))
    say(not list(keys()), 'the message is gone')
    say((folder / 'inside' / 'kept.txt').read_text(encoding='utf-8') == 'kept', 'what was in the folder is there, and can be read')
    bridge.timer.stop()


if __name__ == '__main__':
    try:
        main()
    except NotLocked as error:
        print('VERDICT: CANNOT TELL, "Fix and retry" was not seen here:', error, flush=True)
        os._exit(2)
    except Exception:       # noqa: BLE001
        import traceback
        traceback.print_exc()
        bad.append('the check did not get to its end')
    print('VERDICT:', 'FAIL: ' + '; '.join(bad) if bad else 'PASS', flush=True)
    sys.stdout.flush()
    os._exit(bool(bad))
