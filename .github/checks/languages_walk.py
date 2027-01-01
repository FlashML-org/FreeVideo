"""The languages of a packed FreeVideo, which carries them as one file (web/locales/packed.txt): the launcher's window is put into every language
and back, and on the page French is chosen in Settings with the mouse, looked at on four views, and English is chosen again.

    python languages_walk.py <source of this package> <new empty folder>        FV_CHROMIUM: the browser (Edge on Windows)

Real: the package's own source and languages, the window, the page and its service, the browser, the presses. There is no installed engine: nothing
is made. Prints PASS or FAIL for every step, VERDICT last."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import traceback
from unittest.mock import Mock, patch
import urllib.request

SOURCE, OUT = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
OUT.mkdir(parents=True)
HOME = {'FREEVIDEO_HOME': '', 'FREEVIDEO_LAUNCHER_HOME': str(OUT / 'home'), 'FREEVIDEO_DOCUMENTS_HOME': str(OUT / 'documents')}
os.environ.update(HOME)
sys.path.insert(0, str(SOURCE))
VIEWS = ('/app/', '/app/library', '/app/models', '/app/settings')
bad = []


def say(good, words, *found):
    print('PASS' if good else 'FAIL', words, *(json.dumps(one, ensure_ascii=False, default=str)[:900] for one in found), flush=True)
    if not good:
        bad.append(words)
    return good


def packed():
    from freevideo_engine.i18n import available_languages
    here = sorted(path.name for path in (SOURCE / 'web/locales').iterdir())
    tags = list(available_languages())
    say('packed.txt' in here and 'fr.json' not in here, 'the package has its languages in one file', here)
    say(len(tags) >= 11 and 'fr' in tags, 'and every one is read from it', tags)
    return [*tags, 'zh-Hans']


def translations(tag):
    from freevideo_engine.i18n import language_file
    said = language_file(tag)
    return {other.strip() for own, other in said.items() if isinstance(other, str) and other.strip() != own.strip()}


def window(tags):
    for name, value in (('windows_ux.browser_routes', []), ('graphics_card.cards', None), ('launcher_session.Session.auto_update_due', False),
                        ('launcher_session.Session.failed_start_update_due', False)):
        patch('freevideo_engine.' + name, return_value=value).start()
    from PySide6.QtTest import QTest
    from freevideo_engine.launcher_session import Session
    from freevideo_engine.launcher_settings import Store
    from freevideo_engine.modern_launcher import create_ui
    controller = Mock(state={'status': 'idle'}, busy=False, selection=None, section=None)
    controller.restore.return_value = False
    controller.terminal_sources.return_value = []
    session = Session(SOURCE, controller=controller, store=Store(OUT / 'home' / 'legacy', documents=OUT / 'documents'), smoke=True)
    session.form.update(engine=str(OUT / 'FreeVideo-engine'))
    app, qml, shown, bridge = create_ui(session)
    shown.resize(1180, 820)

    def words():
        for _ in range(4):
            bridge.refresh()
            QTest.qWait(100)
            app.processEvents()
        left, found = [shown.contentItem()], []
        while left:
            one = left.pop()
            if one.isVisible():
                left += one.childItems()
                text = one.property('text')
                if isinstance(text, str) and text.strip():
                    found.append(text.strip())
        return sorted(set(found))
    said = {}
    for tag in ('en', *tags, 'en'):
        bridge.edit('language', tag)
        before, said[tag] = said.get(tag), words()
        if tag in ('en', 'fr'):
            shown.grabWindow().save(str(OUT / ('window-%s.png' % (tag + '-again' if before else tag))))
        if before:
            say(before == said[tag], 'the window in English again, as before', len(before), sorted(set(before) ^ set(said[tag]))[:6])
    english = set(said['en'])
    other = {tag: len(set(said[tag]) - english) for tag in tags}
    say(all(number > 8 for number in other.values()) and len({tuple(one) for one in said.values()}) == len(said), 'the window has words of its own in every language', other)
    print('   in French:', json.dumps(sorted(set(said['fr']) - english)[:12], ensure_ascii=False), flush=True)
    bridge.timer.stop()
    shown.close()


def page():
    from playwright.sync_api import sync_playwright
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    origin = 'http://127.0.0.1:%d' % port
    engine, files = OUT / 'FreeVideo-engine', OUT / 'Files'
    for folder in (engine, files / 'input'):
        folder.mkdir(parents=True, exist_ok=True)
    env = {name: value for name, value in os.environ.items() if name.upper() not in ('GITHUB_TOKEN', 'GH_TOKEN', 'PYTHONHOME')}
    env.update(HOME, FREEVIDEO_HOME=str(engine), CUDA_VISIBLE_DEVICES='', PYTHONPATH=str(SOURCE), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', FREEVIDEO_KEEP_MODELS='off', FREEVIDEO_ENCODER_PREWARM='0',
               FREEVIDEO_BACKGROUND_COMPILE='0')
    with open(OUT / 'service.log', 'ab') as log:
        service = subprocess.Popen([os.environ.get('FV_PAGE_PYTHON') or sys.executable, '-u', '-m', 'freevideo_engine.page_service', '--base', str(files), '--port', str(port)], cwd=str(OUT), env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        end = time.monotonic() + 90
        while True:
            try:
                urllib.request.urlopen(origin + '/freevideo/service', timeout=5).read()
                break
            except OSError:
                if time.monotonic() > end or service.poll() is not None:
                    raise RuntimeError('the page service did not start: ' + (OUT / 'service.log').read_text(encoding='utf-8', errors='replace')[-2500:]) from None
                time.sleep(.3)
        with sync_playwright() as driver:
            chrome = driver.chromium.launch(executable_path=os.environ.get('FV_CHROMIUM') or None)
            tab = chrome.new_context(viewport=dict(width=1440, height=900), locale='en-US').new_page()
            errors, missing = [], []
            tab.on('pageerror', lambda error: errors.append(str(error)))
            tab.on('response', lambda answer: missing.append('%d %s' % (answer.status, answer.url)) if answer.status >= 400 and 'locale' in answer.url else None)

            def views(name):
                said = {}
                for view in VIEWS:
                    tab.goto(origin + view, wait_until='domcontentloaded')
                    tab.wait_for_function('document.body.innerText.trim().length > 60', timeout=30000)
                    tab.wait_for_timeout(1500)
                    said[view] = {one.strip() for one in tab.evaluate('document.body.innerText').splitlines() if one.strip()}
                    tab.screenshot(path=str(OUT / ('page-%s-%s.png' % (name, view.strip('/').replace('/', '-')))))
                return said

            def choose(name, tag):
                tab.goto(origin + '/app/settings', wait_until='domcontentloaded')
                part = tab.locator('.fvset-nav [data-section=appearance]')
                part.first.wait_for(timeout=30000)
                part.first.click()
                tab.click('.fvset-lang-button', timeout=15000)
                tab.click('.fvset-lang-option:text-is("%s")' % name)
                with tab.expect_navigation(timeout=30000, wait_until='domcontentloaded'):
                    tab.click('.fvset-row .fvset-button[data-kind=fill]', timeout=15000)
                tab.wait_for_function('tag => document.documentElement.lang === tag', arg=tag, timeout=30000)
            words = translations('fr')
            say(len(words) > 1000, 'the French of the package', len(words))
            first = views('english')
            say(tab.evaluate('document.documentElement.lang') == 'en', 'the page starts in English')
            choose('Français', 'fr')
            say(True, 'French is chosen in Settings, and the page is loaded again in it')
            french = views('french')
            new = {view: len(french[view] - first[view]) for view in VIEWS}
            say(all(number > 5 for number in new.values()), 'every view is in French', new, sorted(french['/app/'] - first['/app/'])[:10])
            choose('English', 'en')
            again = views('english-again')
            # A hint for the first visit is not said twice, and a number may have moved on: what counts is that no French is left and the English is there.
            # A model's name is the same in both, and may be drawn a moment later than the page: French is what the package's French file has in other words than the English.
            left = {view: sorted(again[view] & (french[view] - first[view]) & words) for view in VIEWS}
            gone = {view: sorted(first[view] - again[view]) for view in VIEWS}
            say(tab.evaluate('document.documentElement.lang') == 'en' and not any(left.values()), 'English is chosen again, and no French is left', left)
            say(all(len(gone[view]) <= max(3, len(first[view]) // 10) for view in VIEWS), 'and the words of before are there', gone)
            say(not errors and not missing, 'no error on the page, and no language file missing', errors[:4], missing[:4])
            chrome.close()
    finally:
        service.terminate()
        try:
            service.wait(20)
        except subprocess.TimeoutExpired:
            service.kill()


if __name__ == '__main__':
    tags = []
    for part in (packed, lambda: window(tags), page):
        try:
            tags = part() or tags
        except Exception as error:       # noqa: BLE001
            traceback.print_exc()
            bad.append('did not get to its end: ' + str(error).splitlines()[0][:200] if str(error) else repr(error))
    print('VERDICT:', 'FAIL: ' + '; '.join(bad) if bad else 'PASS', flush=True)
    sys.stdout.flush()
    os._exit(bool(bad))
