"""The seven plugins that come with FreeVideo, on a real installation without a graphics card: each is installed or switched on, its example
is opened on the canvas, it makes one result from a real video, and it is uninstalled or switched off. Then FreeVideo is closed and opened.

    python plugins_walk.py <installed engine folder> <new output folder> [name ...]        FV_CHROMIUM: the browser (Edge on Windows)

The page service is the installation's own, in the installation's own Python; a plugin runs in the Python a video is made with. Plugins are
opened by FREEVIDEO_PLUGINS=1, as the plugin list will open them. Nothing is stood in for. What a plugin needs (its model) it fetches itself.
Every result is opened and looked at: its kind, its size, and that something is in it. Prints OK or BAD for every step, VERDICT last."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request

ENGINE, OUT, ONLY = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), sys.argv[3:]
TEXT = 'Welcome to FreeVideo. Write one sentence, and a few minutes later you can watch your film.'
# name: (node, its inputs, seconds it may take with its download, what its result has to be)
RUNS = {
    'landscape-to-portrait': ('landscape_to_vertical', dict(video='input:walk-clip.mp4', mode='blur'), 300, 'upright'),
    'export-animation': ('export_animation', dict(video='input:walk-clip.mp4', format='gif', max_mb=8), 300, 'animation'),
    'color-grade': ('look_video', dict(video='input:walk-clip.mp4', look='film', strength=100), 300, 'recoloured'),
    'seamless-loop': ('loop', dict(video='input:walk-clip.mp4', overlap=1), 300, 'shorter'),
    'storyboard-sheet': ('sheet', dict(video='input:walk-clip.mp4', frames=9), 300, 'sheet'),
    'remove-background': ('cutout', dict(image='input:walk-picture.png'), 1500, 'cutout'),
    'dubbing-cosyvoice3': ('read_aloud', dict(voice='input:walk-voice.wav', text=TEXT, tone='', speed=1), 3600, 'speech')}
PRESSED = ('color-grade', 'seamless-loop', 'storyboard-sheet')        # installed by a press; the others are there from the start
NAMES = [name for name in RUNS if not ONLY or name in ONLY]
bad = []

# Run in the installation's Python, which has what opens every kind: the clip, the picture and the voice, and a look at a result.
MEDIA = r'''
import json, sys
from pathlib import Path
import av, numpy
from PIL import Image
def frames(path):
    with av.open(str(path)) as file:
        return [frame.to_ndarray(format='rgb24') for frame in file.decode(video=0)]
def sound(path):
    with av.open(str(path)) as file:
        rate = file.streams.audio[0].rate
        kept = [frame.to_ndarray().astype('float64') for frame in file.decode(audio=0)]
    whole = numpy.concatenate([one.reshape(one.shape[0], -1).mean(0) if one.shape[0] > 1 else one.reshape(-1) for one in kept])
    return whole / (32768. if abs(whole).max() > 1.5 else 1.), rate
def make(source, folder):
    shown = frames(source)
    with av.open(str(source)) as file:
        rate = file.streams.video[0].average_rate
    shown = shown[:int(rate * 4)]
    height, width = (size // 2 * 2 for size in shown[0].shape[:2])
    with av.open(str(folder / 'walk-clip.mp4'), 'w') as file:
        stream = file.add_stream('libx264', rate=rate); stream.width, stream.height, stream.pix_fmt = width, height, 'yuv420p'
        for frame in shown:
            for packet in stream.encode(av.VideoFrame.from_ndarray(numpy.ascontiguousarray(frame[:height, :width]), format='rgb24')): file.mux(packet)
        for packet in stream.encode(): file.mux(packet)
    Image.fromarray(shown[len(shown) // 2]).save(folder / 'walk-picture.png')
    wave_, hertz = sound(source)
    import wave
    with wave.open(str(folder / 'walk-voice.wav'), 'wb') as file:
        file.setnchannels(1); file.setsampwidth(2); file.setframerate(hertz)
        file.writeframes((numpy.clip(wave_[:hertz * 8], -1, 1) * 32767).astype('<i2').tobytes())
    return dict(size=[width, height], frames=len(shown), voice=min(len(wave_), hertz * 8) / hertz)
def look(path, kind, clip):
    if kind in ('upright', 'recoloured', 'shorter'):
        shown, was = frames(path), frames(clip)
        said = dict(size=list(shown[0].shape[1::-1]), frames=len(shown), spread=float(shown[len(shown) // 2].std()))
        good = said['spread'] > 5
        if kind == 'upright': good = good and said['size'][1] > said['size'][0] and len(shown) == len(was)
        if kind == 'recoloured':
            said['moved'] = float(abs(shown[9].astype('float64') - was[9]).mean())
            good = good and shown[0].shape == was[0].shape and len(shown) == len(was) and said['moved'] > 2
        if kind == 'shorter': good = good and shown[0].shape == was[0].shape and len(was) // 3 < len(shown) < len(was)
    elif kind == 'animation':
        with Image.open(path) as picture:
            said = dict(format=picture.format, size=list(picture.size), frames=getattr(picture, 'n_frames', 1), bytes=Path(path).stat().st_size)
        good = said['format'] == 'GIF' and said['frames'] > 5 and said['bytes'] <= 8 * 2 ** 20
    elif kind == 'sheet':
        with Image.open(path) as picture:
            said = dict(size=list(picture.size), spread=float(numpy.asarray(picture.convert('RGB')).std()))
        good = min(said['size']) > 300 and said['spread'] > 5
    elif kind == 'cutout':
        with Image.open(path) as picture:
            clear = numpy.asarray(picture.convert('RGBA'))[..., 3]; said = dict(size=list(picture.size), gone=float((clear < 16).mean()), kept=float((clear > 240).mean()))
        good = said['gone'] > .05 and said['kept'] > .05
    else:
        heard, rate = sound(path)
        said = dict(seconds=len(heard) / rate, loud=float((heard ** 2).mean() ** .5))
        good = 2 < said['seconds'] < 40 and said['loud'] > .005
    return dict(said, good=bool(good))
order = json.loads(sys.argv[1])
print(json.dumps(make(Path(order['source']), Path(order['folder'])) if order['do'] == 'make' else look(order['path'], order['kind'], order['clip'])))
'''


def say(good, words, *found):
    print('OK ' if good else 'BAD', words, *(json.dumps(one, ensure_ascii=False, default=str)[:900] for one in found), flush=True)
    if not good:
        bad.append(words)
    return good


class Installation:
    def __init__(self):
        self.machine = json.loads((ENGINE / 'machine.json').read_text(encoding='utf-8'))
        self.python = self.machine['python']
        own = ENGINE / 'envs' / 'page' / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        self.page_python = os.environ.get('FV_PAGE_PYTHON') or (str(own) if own.is_file() else self.python)         # as the launcher: the page's own, else the engine's
        asked = subprocess.run([self.python, '-I', '-X', 'utf8', '-c', 'import freevideo_engine; print(freevideo_engine.__file__)'], capture_output=True, encoding='utf-8', errors='replace', timeout=300)
        self.source = Path(os.environ.get('FV_SOURCE') or Path(asked.stdout.strip().splitlines()[-1]).resolve().parents[1])
        self.base, self.home = OUT / 'Files', OUT / 'home'
        for folder in (self.base / 'input', self.home, OUT / 'pictures'):
            folder.mkdir(parents=True)
        self.service = None
        print('python %s\npage   %s\nsource %s' % (self.python, self.page_python, self.source), flush=True)

    def media(self, **order):
        said = subprocess.run([self.python, '-I', '-X', 'utf8', '-c', MEDIA, json.dumps(order)], capture_output=True, encoding='utf-8', errors='replace', timeout=300)
        if said.returncode:
            return dict(good=False, error=said.stderr[-900:])
        return json.loads(said.stdout.strip().splitlines()[-1])

    def open(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            self.port = probe.getsockname()[1]
        self.address, self.key = 'http://127.0.0.1:%d' % self.port, None      # each start of the service has its own
        env = {name: value for name, value in os.environ.items() if name.upper() not in ('GITHUB_TOKEN', 'GH_TOKEN', 'PYTHONHOME')}
        env.update(FREEVIDEO_HOME=str(ENGINE), FREEVIDEO_PLUGINS='1', FREEVIDEO_PLUGINS_DIR=str(OUT / 'plugins'), FREEVIDEO_LAUNCHER_HOME=str(self.home), FREEVIDEO_DOCUMENTS_HOME=str(self.home),
                   CUDA_VISIBLE_DEVICES='', PYTHONPATH=str(self.source), PYTHONUTF8='1', PYTHONDONTWRITEBYTECODE='1', FREEVIDEO_KEEP_MODELS='off', FREEVIDEO_ENCODER_PREWARM='0',
                   FREEVIDEO_BACKGROUND_COMPILE='0')
        self.log = open(OUT / 'service.log', 'ab')
        self.service = subprocess.Popen([self.page_python, '-u', '-m', 'freevideo_engine.page_service', '--base', str(self.base), '--port', str(self.port)], cwd=str(OUT), env=env,
                                        stdout=self.log, stderr=subprocess.STDOUT)
        end = time.monotonic() + 180
        while time.monotonic() < end and self.service.poll() is None:
            try:
                return self.ask('/freevideo/service')
            except OSError:
                time.sleep(.3)
        raise RuntimeError('the page service did not start: ' + (OUT / 'service.log').read_text(encoding='utf-8', errors='replace')[-2500:])

    def close(self):
        if self.service is not None and self.service.poll() is None:
            self.service.terminate()
            try:
                self.service.wait(20)
            except subprocess.TimeoutExpired:
                self.service.kill()
                self.service.wait(20)

    def ask(self, path, body=None):
        """(status, answer) as the page asks it."""
        headers = {'Content-Type': 'application/json', 'X-FreeVideo-Canvas': '1', 'X-FreeVideo-Library': '1', 'Origin': self.address}
        if body is not None:        # what only the person may do goes with the key that the page asks for
            if self.key is None:
                self.key = self.ask('/freevideo/plugins/page-key')[1]['key']
            headers['X-FreeVideo-Plugin-Key'] = self.key
        request = urllib.request.Request(self.address + path, None if body is None else json.dumps(body).encode('utf-8'), headers)
        try:
            with urllib.request.urlopen(request, timeout=120) as answer:
                return answer.status, json.loads(answer.read() or b'{}')
        except urllib.error.HTTPError as error:
            return error.code, error.read()[:600].decode('utf-8', 'replace')

    def rows(self):
        return {row['id'].partition('/')[2]: row for row in self.ask('/freevideo/plugins')[1]['installed']}

    def nodes(self):
        return {row['plugin'].partition('/')[2] for row in self.ask('/freevideo/plugins/nodes')[1]['nodes']}

    def until(self, ready, seconds=60):
        end = time.monotonic() + seconds
        while not ready():
            if time.monotonic() > end:
                return False
            time.sleep(.5)
        return True

    def run(self, name):
        node, inputs, seconds, kind = RUNS[name]
        code, said = self.ask('/freevideo/plugins/freevideo/%s/nodes/%s/queue' % (name, node), dict(inputs=inputs))
        if code != 202:
            return say(False, name + ': the run was taken', code, said)
        began, state, seen = time.monotonic(), {}, []
        while time.monotonic() - began < seconds:
            code, state = self.ask('/freevideo/plugins/jobs/' + said['job'])
            if code != 200:
                break
            if state.get('state') not in seen:
                seen.append(state.get('state'))
                print('   ', name, state.get('state'), '%.0f s' % (time.monotonic() - began), flush=True)
            if state.get('state') in ('done', 'failed', 'stopped'):
                break
            time.sleep(1)
        if not say(isinstance(state, dict) and state.get('state') == 'done', '%s: a result after %.0f s' % (name, time.monotonic() - began), state):
            return False
        files = [path for path in (self.base / 'output').rglob('*') if path.is_file() and '.running' not in path.parts and path.stat().st_mtime > time.time() - (time.monotonic() - began) - 5]
        wanted = dict(upright='.mp4', recoloured='.mp4', shorter='.mp4', animation='.gif', sheet=('.png', '.jpg', '.webp'), cutout=('.png', '.webp'), speech=('.wav', '.flac', '.m4a', '.mp3'))[kind]
        made = [path for path in files if path.name.lower().endswith(wanted)]
        if not say(made, name + ': its file is in the output folder', [str(path.relative_to(self.base)) for path in files][:8]):
            return False
        result = max(made, key=lambda path: path.stat().st_mtime)
        shutil.copy2(result, OUT / 'pictures' / (name + result.suffix))
        seen = self.media(do='look', path=str(result), kind=kind, clip=str(self.base / 'input' / 'walk-clip.mp4'))
        return say(seen.get('good'), name + ': the result is ' + kind, seen)


def browser(here, names):
    """The plugins page with a card for each, and every example opened on the canvas."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as driver:
        chrome = driver.chromium.launch(executable_path=os.environ.get('FV_CHROMIUM') or None)
        page, errors = chrome.new_page(viewport=dict(width=1440, height=1000)), []
        page.on('pageerror', lambda error: errors.append(str(error)[:300]))
        page.goto(here.address + '/app/plugins?freevideo_lang=en&motion=reduce')
        titles = {name: row['name'] for name, row in here.rows().items() if name in names}
        seen = {}
        for name, title in titles.items():
            try:
                page.get_by_text(title, exact=True).first.wait_for(timeout=20000)
                seen[name] = True
            except Exception as error:      # noqa: BLE001
                seen[name] = str(error)[:200]
        page.screenshot(path=str(OUT / 'pictures' / 'page.png'), full_page=True)
        say(all(value is True for value in seen.values()) and len(seen) == len(names), 'the plugins page shows every one', seen)
        for name in names:
            code, said = here.ask('/freevideo/plugins/freevideo/%s/workflows/0/open' % name, {})
            say(code == 200 and isinstance(said, dict) and said, name + ': its example is opened', code, sorted(said) if isinstance(said, dict) else said)
        say(not errors, 'the page has no error of its own', errors)
        chrome.close()


def main():
    OUT.mkdir(parents=True)
    here = Installation()
    try:
        made = here.media(do='make', source=str(here.source / 'web/assets/tour/cc-speech.mp4'), folder=str(here.base / 'input'))
        if not say('error' not in made, 'a clip, a picture and a voice to work with', made):
            return
        here.open()
        rows = here.rows()
        say(set(RUNS) <= set(rows), 'all seven are listed', {name: row['state'] for name, row in rows.items()})
        for name in NAMES:
            if name in PRESSED:
                say(rows[name].get('available') is True and name not in here.nodes(), name + ': not there before Install')
                code, said = here.ask('/freevideo/plugins/install', dict(ids=['freevideo/' + name]))
                say(code == 200 and 'freevideo/' + name in (said.get('installed') or ()), name + ': installed', code, said)
            say(here.until(lambda: name in here.nodes()), name + ': its card can be added', here.rows()[name].get('state'), here.rows()[name].get('reason'))
        browser(here, NAMES)
        for name in NAMES:
            here.run(name)
        before = here.nodes()
        here.close()
        here.open()
        say(here.until(lambda: here.nodes() == before), 'closed and opened again: the same plugins are on', sorted(before ^ here.nodes()))
        for name in NAMES:
            if name in PRESSED:
                code, said = here.ask('/freevideo/plugins/freevideo/%s/uninstall' % name, {})
                say(code == 200 and here.until(lambda: name not in here.nodes() and here.rows()[name].get('available') is True), name + ': uninstalled', code, said)
            else:
                code, said = here.ask('/freevideo/plugins/freevideo/%s/enabled' % name, dict(enabled=False))
                off = code == 200 and here.until(lambda: name not in here.nodes())
                code, said = here.ask('/freevideo/plugins/freevideo/%s/enabled' % name, dict(enabled=True))
                say(off and code == 200 and here.until(lambda: name in here.nodes()), name + ': switched off and on again', code, said)
        kept = sorted(path.name for path in (OUT / 'pictures').iterdir())
        print('kept:', kept, flush=True)
    except Exception:       # noqa: BLE001
        traceback.print_exc()
        bad.append('the walk did not get to its end')
    finally:
        here.close()
        if bad:
            print('--- the end of the service\'s log\n' + (OUT / 'service.log').read_text(encoding='utf-8', errors='replace')[-5000:] if (OUT / 'service.log').is_file() else '', flush=True)


if __name__ == '__main__':
    main()
    print('VERDICT:', 'FAIL: ' + '; '.join(bad) if bad else 'PASS', flush=True)
    sys.exit(bool(bad))
