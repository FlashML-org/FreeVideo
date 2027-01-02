"""A plugin that is installed from the address of its author's repository, on a real installation without a graphics card: installed, used,
updated after its author sent something new, put back, used again after FreeVideo was closed and opened, and uninstalled.

    python plugins_address.py <installed engine folder> <new output folder>

Two repositories: one with the plugin in a folder of it, one that is the plugin itself. The repositories are this script's own: what GitHub
would answer for them, and a plugin list without them, is handed over in the page service (STAND); everything after that is the installation's. That GitHub is reached from
here at all is asked once, of a real repository. Then all of it is asked once more of an installation that never could read the plugin list and was told nothing else:
plugins are open there, and an address is installed, the one of a published plugin too. Prints OK, NOTE or BAD for every step, VERDICT last."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import time
import traceback
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plugins_walk as walk
from plugins_walk import OUT, say

# The page service with this script's repositories in GitHub's place: WORLD/<owner>-<repo>.json says what each has now.
STAND = r'''
import json, os, runpy, sys
from pathlib import Path
import freevideo_engine
from freevideo_engine import plugin_github, plugin_install, plugin_row_actions
WORLD = Path(os.environ['WALK_WORLD'])
def now(owner, repo): return json.loads((WORLD / ('%s-%s.json' % (owner, repo))).read_text(encoding='utf-8'))
fetched, got = plugin_github._fetch, plugin_github._get
def fetch(owner, repo, ref):
    if owner != 'walk-author': return fetched(owner, repo, ref)
    there = now(owner, repo)
    commit = there['head'] if ref in (None, 'HEAD', 'main') else ref
    if commit not in there['all']: raise plugin_github._NoRef('fetch_failed')
    return (WORLD / (commit + '.zip')).read_bytes()
def get(address, most):
    parts = address.split('/')
    if parts[3] != 'walk-author': return got(address, most)
    there = now(parts[3], parts[4].removesuffix('.git'))
    if parts[2] == 'github.com':
        lines = ['# service=git-upload-pack\n', None, there['head'] + ' HEAD\0symref=HEAD:refs/heads/main\n', there['head'] + ' refs/heads/main\n', None]
        return b''.join(b'0000' if line is None else b'%04x' % (len(line) + 4) + line.encode() for line in lines)
    return json.dumps(there['said'][parts[5]]).encode()
plugin_github._fetch, plugin_github._get, plugin_row_actions.LOOK_EVERY = fetch, get, .01
if os.environ.get('WALK_NO_LIST'): plugin_install._bases = lambda: [WORLD / 'nothing-here']       # every place of the plugin list: none answers
else: plugin_install.index = lambda ids: {}       # the plugin list: read, and none of these is in it
sys.argv[0] = 'page_service'
runpy.run_module('freevideo_engine.page_service', run_name='__main__', alter_sys=True)
'''
REAL = r'''
import json
from freevideo_engine import plugin_github
print(json.dumps(plugin_github.newest(dict(url='https://github.com/FlashML-org/FreeVideo', commit='0' * 40))))
'''
ENGINE_PART = '''from PIL import Image, ImageEnhance
def register(api):
    def run(values, context):
        with Image.open(values['image']) as picture:
            made = ImageEnhance.Brightness(picture.convert('RGB')).enhance(%s)
        made.save(context.out / 'light.png')
        return {'image': context.out / 'light.png'}
    api.node('light', label={'en': 'Walk light', 'zh': 'Walk light'}, category='image', hint={'en': 'Makes a picture lighter', 'zh': 'Makes a picture lighter'},
             inputs=[{'name': 'image', 'type': 'image', 'label': {'en': 'Image', 'zh': 'Image'}}],
             outputs=[{'name': 'image', 'type': 'image', 'label': {'en': 'Image', 'zh': 'Image'}}], run=run)
'''
LOOK = '''import json, sys, numpy
from PIL import Image
print(json.dumps([float(numpy.asarray(Image.open(path).convert('RGB')).mean()) for path in sys.argv[1:]]))
'''
WORLD = OUT / 'world'
NO_LIST = walk.ONLY == ['no-list']
PUBLISHED = 'https://github.com/FlashML-org/FreeDirector'        # a plugin for Windows and Linux


def files(name, version, by):
    about = dict(id='walk-author/' + name, name='Walk ' + name, version=version, api=2, author='walk-author', description='Makes a picture lighter', kinds=['node'],
                 engine=dict(entry='engine.py'), licence='MIT')
    return {'plugin.json': json.dumps(about), 'engine.py': ENGINE_PART % by, 'LICENSE': 'MIT'}


def send(repo, name, version, by, folder=''):
    """The author sends a version to the repository: what GitHub answers from now on."""
    WORLD.mkdir(exist_ok=True)
    commit, path = hashlib.sha1((repo + version).encode()).hexdigest(), WORLD / ('walk-author-%s.json' % repo)
    there = json.loads(path.read_text(encoding='utf-8')) if path.is_file() else dict(all=[], said={})
    made, out = files(name, version, by), io.BytesIO()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as archive:
        top = '%s-%s/' % (repo, commit)
        archive.writestr(top + 'README.md', '# ' + repo)
        for one, text in made.items():
            archive.writestr(top + folder + one, text)
        archive.comment = commit.encode()
    (WORLD / (commit + '.zip')).write_bytes(out.getvalue())
    there.update(head=commit, all=there['all'] + [commit], said={**there['said'], commit: json.loads(made['plugin.json'])})
    path.write_text(json.dumps(there), encoding='utf-8')
    return commit


class Installation(walk.Installation):
    def open(self):
        """As the walk of the plugins that come with FreeVideo opens it, through STAND."""
        stand, real = OUT / 'stand.py', walk.subprocess.Popen
        stand.write_text(STAND, encoding='utf-8')

        def started(command, **more):
            at = command.index('-m')
            more['env'].update(WALK_WORLD=str(WORLD), FREEVIDEO_PLUGIN_GITHUB='1')
            if NO_LIST:
                more['env'].update(WALK_NO_LIST='1')
                for name in ('FREEVIDEO_PLUGINS', 'FREEVIDEO_PLUGIN_GITHUB'):       # as at a person's: nothing says that they are open
                    more['env'].pop(name, None)
            return real(command[:at] + [str(stand)] + command[at + 2:], **more)
        walk.subprocess.Popen = started
        try:
            return super().open()
        finally:
            walk.subprocess.Popen = real

    def row(self, name):
        return self.rows().get(name) or {}

    def use(self, name, words):
        """How much lighter its result is than the picture; None (and BAD) where it makes none."""
        picture = self.base / 'input' / 'walk-picture.png'
        code, said = self.ask('/freevideo/plugins/walk-author/%s/nodes/light/queue' % name, dict(inputs=dict(image='input:walk-picture.png')))
        if code != 202:
            say(False, words, code, said)
            return None
        began, state = time.time(), {}
        self.until(lambda: state.update(self.ask('/freevideo/plugins/jobs/' + said['job'])[1]) or state.get('state') in ('done', 'failed', 'stopped'), 240)
        made = [path for path in (self.base / 'output').rglob('*.png') if '.running' not in path.parts and path.stat().st_mtime > began - 2]
        if state.get('state') != 'done' or not made:
            say(False, words, state)
            return None
        asked = walk.subprocess.run([self.python, '-I', '-X', 'utf8', '-c', LOOK, str(picture), str(max(made, key=lambda path: path.stat().st_mtime))], capture_output=True, encoding='utf-8', timeout=120)
        was, now = json.loads(asked.stdout)
        say(now > was * 1.03, words, dict(was=round(was, 1), now=round(now, 1), seconds=round(time.time() - began, 1)))
        return now / was


def one(here, repo, name, folder, address):
    first = send(repo, name, '1.0.0', 1.1, folder)
    code, seen = here.ask('/freevideo/plugins/github/prepare', dict(url=address))
    if not say(code == 200 and seen.get('id') == 'walk-author/' + name and seen.get('version') == '1.0.0' and seen.get('commit') == first, name + ': what the address has is said before', code, seen):
        return
    say(name not in here.rows(), name + ': nothing is installed by looking')
    code, said = here.ask('/freevideo/plugins/github/install', dict(url=address, commit=seen['commit'], at=seen.get('at'), confirmed=True))
    say(code == 200 and said.get('installed') == 'walk-author/' + name, name + ': installed', code, said)
    say(here.until(lambda: name in here.nodes()), name + ': its card can be added', here.row(name).get('state'), here.row(name).get('reason'))
    light = here.use(name, name + ': used')
    code, said = here.ask('/freevideo/plugins/catalog/look', {})
    say(code == 200, name + ': the repository was asked what is new', code, said)
    say(here.row(name).get('update_version') is None, name + ': no update is shown while there is none', here.row(name).get('update_version'))
    send(repo, name, '1.1.0', 1.4, folder)
    code, said = here.ask('/freevideo/plugins/catalog/look', {})
    say(code == 200, name + ': the repository was asked what is new', code, said)
    say(here.row(name).get('update_version') == '1.1.0', name + ': the update is shown', here.row(name).get('update_version'))
    place = next((path.parent for path in (OUT / 'plugins').rglob('plugin.json') if json.loads(path.read_text(encoding='utf-8')).get('version') == '1.0.0' and path.parent.name.endswith('__' + name)), None)
    say(place is not None, name + ': its folder', str(place))
    if place is not None:       # another program has a file of it open, as a virus scanner or an editor does: all of the old one or all of the new one
        with open(place / 'engine.py', 'rb'):
            code, said = here.ask('/freevideo/plugins/walk-author/%s/update' % name, {})
            version = here.row(name).get('version')
            print('NOTE', name, 'updated while a file of it was open:', code, said, version, flush=True)
        say(version == ('1.1.0' if code == 200 and isinstance(said, dict) and said.get('ok') else '1.0.0'), name + ': an open file leaves one whole version', code, said, version)
        if version == '1.0.0':
            say(here.until(lambda: name in here.nodes()), name + ': the version before still has its card', here.row(name).get('state'), here.row(name).get('reason'))
            here.use(name, name + ': the version before still works')
            code, said = here.ask('/freevideo/plugins/walk-author/%s/update' % name, {})
    else:
        code, said = here.ask('/freevideo/plugins/walk-author/%s/update' % name, {})
    say(code == 200 and isinstance(said, dict) and said.get('ok') is True and here.row(name).get('version') == '1.1.0', name + ': updated by one press', code, said)
    say(here.until(lambda: name in here.nodes()), name + ': its card is there after the update', here.row(name).get('state'), here.row(name).get('reason'))
    lighter = here.use(name, name + ': the new version is used')
    say(light and lighter and lighter > light * 1.1, name + ': it is the new one that ran', light, lighter)
    code, said = here.ask('/freevideo/plugins/catalog/look', {})
    say(code == 200, name + ': the repository was asked what is new', code, said)
    say(here.row(name).get('update_version') is None, name + ': no update is shown any more', here.row(name).get('update_version'))


def no_list():
    """An installation whose computer never could read the plugin list."""
    here = Installation()
    try:
        made = here.media(do='make', source=str(here.source / 'web/assets/tour/cc-speech.mp4'), folder=str(here.base / 'input'))
        if not say('error' not in made, 'a picture to work with', made):
            return
        here.open()
        code, said = here.ask('/freevideo/plugins')
        if not say(code == 200 and said.get('enabled') is True, 'no list: plugins are open', code, str(said)[:300]):
            return
        seen = {}
        say(here.until(lambda: seen.update(here.ask('/freevideo/plugins/catalog')[1]) or seen.get('failed') is True), 'no list: the page is told that it could not be read', seen)
        say(seen.get('index_ready') is False and seen.get('entries') == [] and seen.get('paused') is False, 'no list: nothing stands in it, and nothing is stopped', seen)
        first = send('walk-tools', 'in-folder', '1.0.0', 1.1, 'plugins/in-folder/')
        addresses = [('https://github.com/walk-author/walk-tools/tree/main/plugins/in-folder', first)] + ([(PUBLISHED, None)] if sys.platform != 'darwin' else [])
        names = []
        for address, commit in addresses:
            code, seen = here.ask('/freevideo/plugins/github/prepare', dict(url=address))
            if not say(code == 200 and seen.get('id') and commit in (None, seen.get('commit')), 'no list: what the address has is said before', address, code, seen):
                continue
            name = seen['id'].partition('/')[2]
            code, said = here.ask('/freevideo/plugins/github/install', dict(url=address, commit=seen['commit'], at=seen.get('at'), confirmed=True))
            say(code == 200 and said.get('installed') == seen['id'], 'no list: installed', seen['id'], seen.get('version'), code, said)
            say(here.until(lambda: name in here.nodes()), 'no list: its card can be added', name, here.row(name).get('state'), here.row(name).get('reason'))
            names.append(name)
        here.use('in-folder', 'no list: used')
        here.close()
        here.open()
        say(here.until(lambda: set(names) <= here.nodes()), 'no list: closed and opened again, they are on', names, sorted(here.nodes()))
    except Exception:       # noqa: BLE001
        traceback.print_exc()
        walk.bad.append('the walk without a list did not get to its end')
    finally:
        here.close()
        if walk.bad and (OUT / 'service.log').is_file():
            print('--- the end of the service\'s log\n' + (OUT / 'service.log').read_text(encoding='utf-8', errors='replace')[-5000:], flush=True)


def main():
    here = Installation()
    try:
        asked = walk.subprocess.run([here.page_python, '-X', 'utf8', '-c', REAL], capture_output=True, encoding='utf-8', errors='replace', timeout=120, cwd=str(OUT),
                                    env=dict(os.environ, PYTHONPATH=str(here.source), FREEVIDEO_HOME=str(walk.ENGINE), FREEVIDEO_LAUNCHER_HOME=str(here.home), FREEVIDEO_DOCUMENTS_HOME=str(here.home)))
        say(asked.returncode == 0 and len(json.loads(asked.stdout or '{}').get('commit') or '') == 40, 'GitHub answers what a real repository has now', asked.stdout.strip(), asked.stderr[-600:])
        made = here.media(do='make', source=str(here.source / 'web/assets/tour/cc-speech.mp4'), folder=str(here.base / 'input'))
        if not say('error' not in made, 'a picture to work with', made):
            return
        here.open()
        one(here, 'walk-tools', 'in-folder', 'plugins/in-folder/', 'https://github.com/walk-author/walk-tools/tree/main/plugins/in-folder')
        one(here, 'on-top', 'on-top', '', 'https://github.com/walk-author/on-top')
        names = ('in-folder', 'on-top')
        for bad in ('https://github.com.example.org/walk-author/on-top', 'http://github.com/walk-author/on-top', 'https://github.com/walk-author/walk-tools/tree/main/../../x'):
            code, said = here.ask('/freevideo/plugins/github/prepare', dict(url=bad))
            say(code == 200 and said.get('failed') == 'bad_address', 'an address that is none of GitHub\'s is refused', bad, said)
        here.close()
        here.open()
        say(here.until(lambda: set(names) <= here.nodes()), 'closed and opened again: both are on', sorted(here.nodes()))
        for name in names:
            say(here.row(name).get('version') == '1.1.0', name + ': the new version is the one there', here.row(name).get('version'))
            here.use(name, name + ': used after the start')
            code, said = here.ask('/freevideo/plugins/walk-author/%s/previous' % name, {})
            say(code == 200 and here.row(name).get('version') == '1.0.0', name + ': the version before is back', code, said)
            here.until(lambda: name in here.nodes())
            here.use(name, name + ': the version before is used')
            code, said = here.ask('/freevideo/plugins/walk-author/%s/uninstall' % name, {})
            say(code == 200 and here.until(lambda: name not in here.nodes() and name not in here.rows()), name + ': uninstalled', code, said)
        here.close()
        here.open()
        say(not set(names) & set(here.rows()), 'closed and opened again: neither is there', sorted(here.rows()))
    except Exception:       # noqa: BLE001
        traceback.print_exc()
        walk.bad.append('the walk did not get to its end')
    finally:
        here.close()
        if walk.bad and (OUT / 'service.log').is_file():
            print('--- the end of the service\'s log\n' + (OUT / 'service.log').read_text(encoding='utf-8', errors='replace')[-5000:], flush=True)


if __name__ == '__main__':
    OUT.mkdir(parents=True)
    if NO_LIST:
        no_list()
    else:
        main()
        if walk.subprocess.run([sys.executable, '-B', __file__, str(walk.ENGINE), str(OUT / 'no-list'), 'no-list']).returncode:
            walk.bad.append('the installation that never read the plugin list')
    print('VERDICT:', 'FAIL: ' + '; '.join(walk.bad) if walk.bad else 'PASS', flush=True)
    sys.exit(bool(walk.bad))
