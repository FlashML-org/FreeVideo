"""One press on a new installation: components, model, one video. The real page service and the built page, in a real browser; only the
two installers and the making of the video are stood in for (service.py). Twelve cases, each on its own new folder.

    python walk.py <source with the built page> <new output folder> [zh|en] [case ...]      FV_CHROMIUM: the browser (Edge on Windows)

Prints OK or BAD for every step, keeps a picture of each, and ends with 1 if any was BAD or any case did not get to its end."""
import json, os, re, socket, subprocess, sys, time, traceback, urllib.request
from pathlib import Path
from playwright.sync_api import sync_playwright

HERE, SOURCE, OUT = Path(__file__).resolve().parent, Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
SERVICE = os.environ.get('FV_SERVICE_PYTHON') or sys.executable       # the service's Python, where it is not the browser's
LANG = sys.argv[3] if len(sys.argv) > 3 else 'zh'
KEY = "() => (document.querySelector('.fvs-generate .fvs-key-label')?.textContent ?? '').replace(/\\u2060/g, '').trim()"
FOOT = "() => (document.querySelector('.fvs-foot')?.textContent ?? '').replace(/\\u2060/g, '')"
WORDS = dict(
    zh=dict(size=r'(?<!约 )(?<![\d.])\d+\.\d GB，下载即同意各模型的许可证', then='装好后下载视频模型，然后生成这段视频', soon='下载完成后自动生成。可以关闭此网页', both='下载并生成',
            editing='下载已完成，停止修改后自动开始。', wordless='下载已完成，写好提示词后自动开始。', cancel='取消',
            make='生成视频', retry='重试', again='重试安装', disk='磁盘空间不足', first='清晨码头上的一盏灯。', last='港口上空的一只红风筝。'),
    en=dict(size=r"(?<!About )(?<![\d.])\d+\.\d GB\. Downloading accepts each model.s license", then='The video model downloads after installation, then this video is made.',
            soon='Generates on its own once the download finishes. You can close this page', both='Download and generate',
            editing='The download has finished. Starts when you stop editing.', wordless='The download has finished. Starts once a prompt is written.', cancel='Cancel', make='Generate video', retry='Retry',
            again='Retry installation', disk='The disk is full', first='A lantern on a quiet pier.', last='A red kite over the harbour.'))[LANG]
bad, reached = [], []


class Home:
    """A new installation and its service."""

    def __init__(self, browser, name):
        self.browser, self.name, self.shots, self.at = browser, name, 0, OUT / name
        self.engine, self.base = self.at / 'Engine', self.at / 'Files'
        (self.engine / 'walk').mkdir(parents=True)
        self.base.mkdir()
        self.errors, self.pages, self.service = [], [], None
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            self.port = probe.getsockname()[1]
        self.open_service()
        self.install()

    def open_service(self):
        home = self.at / 'home'
        home.mkdir(exist_ok=True)
        environment = dict(os.environ, FREEVIDEO_HOME=str(self.engine), FREEVIDEO_INSTALL_ENGINE=str(self.engine), FREEVIDEO_INSTALL_PYTHON=SERVICE,
                           FREEVIDEO_INSTALL_SOURCE=str(HERE / 'stand'), FREEVIDEO_LAUNCHER_HOME=str(home), HOME=str(home), PYTHONUTF8='1',
                           PYTHONDONTWRITEBYTECODE='1')
        self.log = open(self.at / 'service.log', 'ab')
        self.service = subprocess.Popen([SERVICE, '-u', str(HERE / 'service.py'), str(SOURCE), str(self.engine), '--base', str(self.base),
                                         '--port', str(self.port)], cwd=str(self.at), env=environment, stdout=self.log, stderr=subprocess.STDOUT)
        for _ in range(300):
            try:
                self.get('/freevideo/service')
                return
            except OSError:
                if self.service.poll() is not None:
                    break
                time.sleep(.2)
        raise RuntimeError('the service did not start: ' + (self.at / 'service.log').read_text(encoding='utf-8', errors='replace')[-1500:])

    def get(self, path):
        with urllib.request.urlopen('http://127.0.0.1:%d%s' % (self.port, path), timeout=20) as answer:
            return json.load(answer)

    def install(self):
        """What the launcher does on a first start (engine_install.start), with the stand-in as the engine's source."""
        code = 'import sys; sys.path.insert(0, sys.argv[1]); from freevideo_engine import engine_install as e; e.start(sys.argv[2], sys.argv[3], source=sys.argv[4])'
        subprocess.run([SERVICE, '-c', code, str(SOURCE), str(self.engine), SERVICE, str(HERE / 'stand')], check=True, timeout=60)

    def do(self, name):
        (self.engine / 'walk' / name).write_text('', encoding='utf-8')

    def sent(self):
        try:
            return [json.loads(line) for line in (self.engine / 'walk' / 'sent.jsonl').read_text(encoding='utf-8').splitlines()]
        except OSError:
            return []

    def installer(self):
        try:
            return (self.engine / 'walk' / 'installer.txt').read_text(encoding='utf-8').split('\n')[:-1]
        except OSError:
            return []

    def page(self, context=None):
        context = context or self.browser.new_context(viewport=dict(width=1440, height=900), service_workers='block')
        page = context.new_page()
        page.on('pageerror', lambda error: self.errors.append(str(error)))
        page.goto('http://127.0.0.1:%d/app/create?freevideo_lang=%s&motion=reduce' % (self.port, dict(zh='zh-Hans', en='en')[LANG]))
        page.wait_for_selector('.fvs-generate', timeout=30000)
        self.pages.append(page)
        return page

    def step(self, page, what, ready, seconds=15):
        end = time.monotonic() + seconds
        good = False
        while not good and time.monotonic() < end:
            good = bool(ready())
            if not good:
                page.wait_for_timeout(150)
        self.shots += 1
        page.screenshot(path=str(self.at / ('%02d.png' % self.shots)))
        line = '%s %s %02d %s' % ('OK ' if good else 'BAD', self.name, self.shots, what)
        if not good:
            line += '   [key %r; foot %r; sent %d]' % (page.evaluate(KEY), page.evaluate(FOOT)[-160:], len(self.sent()))
            bad.append(line)
        print(line, flush=True)
        return good

    def end_service(self):
        """As the launcher does (processes.stop, grace 5): a page that is open keeps the service from ending by itself."""
        if self.service.poll() is None:
            self.service.terminate()
            try:
                self.service.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.service.kill()
                self.service.wait(timeout=10)

    def close(self):
        self.do('end')
        for page in self.pages:
            page.context.close()
        self.end_service()
        self.log.close()
        if self.errors:
            bad.append('BAD %s: the page raised %s' % (self.name, self.errors[:3]))
            print(bad[-1], flush=True)


def write(page, words):
    box = page.locator('.fvs-prompt')
    box.fill(words)
    page.wait_for_timeout(1200)      # on a first visit the ready-made words may arrive between the click and the typing
    if box.input_value().strip() != words.strip():
        print('NOTE the ready-made words came into a box in use', flush=True)
        box.fill(words)


def press(page):
    page.locator('.fvs-generate').first.click()


def quiet(home, page, what, seconds=4):
    """Nothing is asked for during these seconds."""
    before = len(home.sent())
    page.wait_for_timeout(int(seconds * 1000))
    home.step(page, what, lambda: len(home.sent()) == before, .1)


def pressed(home, *, words=None):
    """Up to the press that waits, the licence line in view before it."""
    page = home.page()
    write(page, words or WORDS['first'])
    home.step(page, 'the licence line, with its size, stands there before the press', lambda: re.search(WORDS['size'], page.evaluate(FOOT)))
    home.step(page, 'the key is its usual one', lambda: page.evaluate(KEY) == WORDS['make'], 3)
    press(page)
    home.step(page, 'it says what comes', lambda: WORDS['then'] in page.evaluate(FOOT))
    return page


def begun(home):
    """Up to the download that begins by itself."""
    page = pressed(home)
    home.do('components-go')
    home.step(page, 'the download begins by itself', lambda: any(row.startswith('setup') for row in home.installer()), 25)
    home.step(page, 'it says that the video follows', lambda: WORDS['soon'] in page.evaluate(FOOT))
    return page


def one_video(home, page, words, seconds=25):
    home.step(page, 'one video is asked for', lambda: len(home.sent()) >= 1, seconds)
    page.wait_for_timeout(4000)
    home.step(page, 'and only one, with the words that are there now', lambda: [row['text'] for row in home.sent()] == [words], .1)


def through(home):
    page = pressed(home)
    page.reload()
    page.wait_for_selector('.fvs-generate', timeout=30000)
    home.step(page, 'after a refresh it still says what comes', lambda: WORDS['then'] in page.evaluate(FOOT))
    write(page, WORDS['last'])
    home.do('components-go')
    home.step(page, 'the download begins by itself', lambda: any(row.startswith('setup') for row in home.installer()), 25)
    home.step(page, 'its percent is on the key', lambda: re.search(r'\d+%', page.evaluate("() => document.querySelector('.fvs-generate').textContent")))
    home.do('download-cut')
    home.step(page, 'cut off: the key offers Retry', lambda: page.evaluate(KEY) == WORDS['retry'])
    press(page)
    home.step(page, 'it goes on from what is there', lambda: re.fullmatch(r'setup from [1-9]\d+', (home.installer() or [''])[-1]))
    home.do('download-go')
    one_video(home, page, WORDS['last'], 90)      # the words were changed after the press: a minute without a change


def edited(home):
    """The words are changed while the download ends: a minute without a change, counted from the last one."""
    page = begun(home)
    write(page, WORDS['last'][:9])
    home.do('download-go')
    home.step(page, 'the download has ended: it says that it starts when the changes stop', lambda: WORDS['editing'] in page.evaluate(FOOT), 25)
    quiet(home, page, 'nothing is made while half of the words are there', 30)
    write(page, WORDS['last'])
    last = time.monotonic()
    quiet(home, page, 'the minute begins again with the last change', 48)
    home.step(page, 'the line still stands there', lambda: WORDS['editing'] in page.evaluate(FOOT), 1)
    one_video(home, page, WORDS['last'], 40)
    print('NOTE edited: made and looked at %.0f s after the last change' % (time.monotonic() - last), flush=True)
    home.step(page, 'the line is gone', lambda: WORDS['editing'] not in page.evaluate(FOOT), 3)


def let_go(home):
    """Cancel beside that line; and a press of Generate, which does not wait."""
    page = begun(home)
    write(page, WORDS['last'])
    home.do('download-go')
    home.step(page, 'the download has ended: it says that it starts when the changes stop', lambda: WORDS['editing'] in page.evaluate(FOOT), 25)
    page.locator('.fvs-foot [data-due]').get_by_role('button', name=WORDS['cancel'], exact=True).click()
    home.step(page, 'after Cancel the line is gone', lambda: WORDS['editing'] not in page.evaluate(FOOT), 3)
    quiet(home, page, 'and nothing is made after the minute', 65)
    press(page)
    one_video(home, page, WORDS['last'], 15)


def stopped(home):
    page = begun(home)
    page.locator('.fvs-generate-stop').click()
    home.step(page, 'after Stop the line of the video is gone', lambda: WORDS['soon'] not in page.evaluate(FOOT))
    home.step(page, 'and the key offers the download again', lambda: page.evaluate(KEY) == WORDS['both'], 20)
    home.do('download-go')
    quiet(home, page, 'nothing is made')
    press(page)
    one_video(home, page, WORDS['first'])


def disk(home):
    page = pressed(home)
    home.do('plan-full')
    home.do('components-go')
    home.step(page, 'a full disk is said, and nothing is downloaded', lambda: WORDS['disk'] in page.evaluate(FOOT) and home.installer() == ['plan'], 25)
    quiet(home, page, 'nothing is made')
    home.do('download-go')
    press(page)
    one_video(home, page, WORDS['first'])


def two(home):
    page = pressed(home)
    other = home.page(page.context)
    write(other, WORDS['last'])
    home.do('components-go')
    home.step(page, 'the download begins once', lambda: len([row for row in home.installer() if row.startswith('setup')]) == 1, 25)
    home.do('download-go')
    one_video(home, page, WORDS['first'])
    print('NOTE two the other page, not looked at since, says %r' % other.evaluate(KEY), flush=True)
    press(other)
    home.step(other, 'one press on the other page makes its own', lambda: [row['text'] for row in home.sent()] == [WORDS['first'], WORDS['last']], 25)


def restarted(home):
    page = begun(home)
    page.wait_for_timeout(1500)
    home.end_service()
    home.open_service()
    page.reload()
    page.wait_for_selector('.fvs-generate', timeout=30000)
    home.step(page, 'after an update in the middle the key offers the download', lambda: page.evaluate(KEY) == WORDS['both'], 25)
    quiet(home, page, 'nothing is made by itself')
    write(page, WORDS['last'])
    press(page)
    home.step(page, 'a press goes on from what is there', lambda: re.fullmatch(r'setup from [1-9]\d+', (home.installer() or [''])[-1]))
    home.do('download-go')
    one_video(home, page, WORDS['last'])


def emptied(home):
    page = begun(home)
    write(page, '')
    home.do('download-go')
    home.step(page, 'an emptied prompt: it waits for words', lambda: WORDS['wordless'] in page.evaluate(FOOT), 25)
    home.step(page, 'the key is the usual one again', lambda: page.evaluate(KEY) == WORDS['make'], 25)
    quiet(home, page, 'nothing is made')
    write(page, WORDS['last'])
    home.step(page, 'with words it waits until they are written', lambda: WORDS['editing'] in page.evaluate(FOOT), 5)
    press(page)
    one_video(home, page, WORDS['last'], 15)      # a press does not wait for the minute


def components(home):
    page = pressed(home)
    failed = home.engine / 'walk' / 'components-failed'
    home.do('components-fail')
    home.step(page, 'the components did not install once: it tries again by itself',
              lambda: failed.exists() and home.get('/freevideo/engine-install')['state'] == 'installing', 25)
    failed.unlink()
    home.do('components-fail')
    home.step(page, 'the components did not install: the key retries that', lambda: page.evaluate(KEY) == WORDS['again'], 25)
    press(page)
    home.do('components-go')
    home.do('download-go')
    quiet(home, page, 'nothing goes wrong meanwhile', 1) if home.sent() else None
    home.step(page, 'the way goes on: made, or the key offers the next step',
              lambda: len(home.sent()) == 1 or page.evaluate(KEY) == WORDS['both'], 25)


def unread(home):
    page = pressed(home)
    asked = []
    page.route(re.compile(r'/freevideo/launcher/models(\?.*)?$'), lambda route: (asked.append(1), route.fulfill(status=500, body='')))
    home.do('components-go')
    home.step(page, 'whether there is a model could not be read', lambda: asked, 25)
    quiet(home, page, 'nothing is made without a model')
    home.step(page, 'the key offers the download', lambda: page.evaluate(KEY) == WORDS['both'])
    page.unroute_all(behavior='ignoreErrors')
    home.do('download-go')
    press(page)
    one_video(home, page, WORDS['first'])


def checkfails(home):
    page = pressed(home)
    home.do('plan-crash')
    home.do('components-go')
    home.step(page, 'the check broke off: the key offers Retry', lambda: page.evaluate(KEY) == WORDS['retry'], 25)
    quiet(home, page, 'nothing is made')
    home.do('download-go')
    press(page)
    one_video(home, page, WORDS['first'])


def refused(home):
    page = begun(home)
    home.do('refuse')
    home.do('download-go')
    home.step(page, 'the video was refused once', lambda: (home.engine / 'walk' / 'refuse-taken').exists(), 25)
    home.step(page, 'the key is the usual one', lambda: page.evaluate(KEY) == WORDS['make'])
    quiet(home, page, 'it is not sent again by itself')
    press(page)
    one_video(home, page, WORDS['first'])


CASES = dict(through=through, edited=edited, let_go=let_go, stopped=stopped, disk=disk, two=two, restarted=restarted, emptied=emptied, components=components, unread=unread,
             checkfails=checkfails, refused=refused)


def main():
    if OUT.exists() and any(OUT.iterdir()):
        raise SystemExit('Give a new, empty output folder: %s' % OUT)
    OUT.mkdir(parents=True, exist_ok=True)
    chosen = sys.argv[4:] or list(CASES)
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=os.environ.get('FV_CHROMIUM'), args=['--no-sandbox'])
        for name in chosen:
            home, began = None, time.monotonic()
            try:
                home = Home(browser, name)
                CASES[name](home)
                reached.append(name)
            except Exception:
                bad.append('BAD %s did not get to its end' % name)
                print(bad[-1] + '\n' + traceback.format_exc()[-1500:], flush=True)
            finally:
                if home is not None:
                    home.close()
            print('-- %s %.0f s' % (name, time.monotonic() - began), flush=True)
        browser.close()
    good = not bad and reached == chosen
    print('%s: %d of %d cases to their end, %d BAD (%s)' % ('ALL OK' if good else 'NOT OK', len(reached), len(chosen), len(bad), LANG), flush=True)
    raise SystemExit(0 if good else 1)


main()
