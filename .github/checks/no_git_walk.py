"""The model code on a computer without Git, through the launchers themselves: new, back, repaired there, and new again (Windows).

    python no_git_walk.py <en|zh> <new work folder> <earlier> <newer>

earlier, newer: folders as for back_check.py, for example 0.7.8 and 0.7.9.

test_no_git.py has the same way with the versions' functions called one by one, and a Git that the test fetches. This adds what it
leaves out: the launchers are opened, the way back is the launcher's own, earlier's setup fetches its Git by itself, and what is in the
folder is compared with the pinned commit and tree, by this script and not by the code under test.

  1  Every folder with a git.exe is taken out of PATH. earlier is installed (a stand-in without an engine, and without model code) and
     takes newer as an update; newer opens. It has to begin so: the way back is offered only to a version that ran here before.
  2  newer's setup, its two steps "git" and "model code", with no network: vendor/vdn-<id> is there, whole, at the pinned version, and
     there is no vendor/vdn and no Git. For the model code that is a new installation of newer.
  3  newer goes back; earlier opens. vendor/vdn is a whole copy at the pinned version, and earlier's code finds it.
  4  earlier's setup, the same two steps, as Repair runs them: it fetches its own Git, sets the copy aside and makes its checkout.
     vendor/vdn is at the pinned commit and its diffusers at the pinned tree, with nothing changed; asked with that Git.
  5  newer comes as an update again and opens, and its setup runs with no network: vendor/vdn-<id> whole, used, and earlier's checkout
     left as it was.

Needs: a Windows runner that is thrown away; clicks.py, dialog.ps1, back_check.py and ok_bad.py beside this file; PyInstaller, psutil and
the packages of the page's own Python; the two packages. No graphics card, no models.
Downloads, all by earlier's setup in step 4: its Git, 39 MB, and one commit each of the model code and of Diffusers from GitHub (not
measured; some tens of MB). Limits: 400 s for each setup, 300 s for each start; usually 10 to 15 minutes, give the job 40.
Can not show: the rest of setup (Python, PyTorch, models and the check of the graphics card, which end every real installation); the
Repair key itself, for its first look asks for a graphics card; that the model code runs. machine.json is put back after each setup,
because setup marks an installation as unfinished until those other steps are done.

Every step ends in a line OK or BAD; a picture is made of each window (<work folder>/screens). The last line is VERDICT: PASS, FAIL or
CANNOT TELL; the exit code is 0 for PASS alone."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from back_check import BACK, FROZEN, CannotTell, Version, take
from clicks import Red, new_folder, throwaway
from ok_bad import Walker, ended

LISTING = '.freevideo-source.json'
NOWHERE = {name: 'http://127.0.0.1:9' for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY')}
# Two steps of the version's own setup, in the order setup gives them. Not as inside the launcher: setup runs in a Python.
SETUP = FROZEN + '''
engine = Path(sys.argv[4])
os.environ['FREEVIDEO_HOME'] = str(engine)
from freevideo_engine import bootstrap
value = dict(root=str(engine), inventory=dict(hardware=dict(system='Windows'), selected_gpu=dict(uuid='')), model_dir=str(engine / 'models'), network={})
installer = bootstrap.Installer(value)
try:
    tasks = installer.component_tasks('uv')
    tasks = tasks[0] if isinstance(tasks, tuple) else tasks
    for name in ('git', 'vdn-source'): tasks[name]['run']()
finally: installer.locks.close()'''
USES = FROZEN + '''
os.environ['FREEVIDEO_HOME'] = sys.argv[4]
import importlib.util
from freevideo_engine import paths
paths.add_vdn()
print(json.dumps(dict(folder=str(paths.vdn_root()), **{name: importlib.util.find_spec(name).origin for name in ('src', 'diffusers')})))'''


def long(path):
    """The path as Windows takes it past 260 characters."""
    path = os.path.abspath(path)
    return path if path.startswith('\\\\') else '\\\\?\\' + path


def digest(path):
    with open(long(path), 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def without_git():
    """Take every folder with a Git out of this process's PATH; what is opened from here inherits it."""
    names = ('git.exe', 'git.cmd', 'git.bat', 'git.com')
    kept = [folder for folder in os.environ['PATH'].split(os.pathsep) if folder and not any(os.path.isfile(os.path.join(folder.strip('"'), name)) for name in names)]
    os.environ['PATH'] = os.pathsep.join(kept)
    for name in ('FREEVIDEO_GIT', 'FREEVIDEO_HOME', 'FREEVIDEO_VDN_ROOT', 'FREEVIDEO_NETWORK_PLAN'):
        os.environ.pop(name, None)


def pins(version):
    """What this version asks for, from the files in its own package."""
    folder = version.bundle / 'engine-source/freevideo_engine'
    asked = json.loads((folder / 'dependencies.json').read_text(encoding='utf-8'))
    pack = folder / 'model_code.json'
    return dict(commit=asked['vdn']['commit'], tree=asked['diffusers']['patched_tree'],
                pack=json.loads(pack.read_text(encoding='utf-8')) if pack.is_file() else None,
                git=json.loads((folder / 'bootstrap_versions.json').read_text(encoding='utf-8'))['windows']['git'])


class Walk:
    def __init__(self, person, first, newest):
        self.person, self.first, self.newest = person, first, newest
        self.engine = person.place / 'FreeVideo-engine'
        self.vendor = self.engine / 'vendor'
        self.old, self.new = pins(first), pins(newest)
        if self.old['pack'] is not None or self.new['pack'] is None:
            raise CannotTell('only for an earlier version from before the package of model code, and a newer one that has it')
        self.own = self.vendor / ('vdn-' + self.new['pack']['listing_sha256'][:8])

    def must(self, how, good, *facts):
        if not self.person.check(how, good, *facts):
            raise Red(how)

    def folders(self):
        return sorted(path.name for path in self.vendor.iterdir() if path.is_dir()) if self.vendor.is_dir() else []

    def no_git(self):
        found = shutil.which('git')
        if found:
            raise CannotTell('a Git is still found: %s' % found)

    def setup(self, how, version, network):
        self.no_git()
        if self.person.running():
            raise CannotTell('a launcher is open')
        machine, person = self.engine / 'machine.json', self.person
        saved, env = machine.read_bytes(), person.env
        person.env = env if network else dict(env, **NOWHERE)
        try:
            done = person.code(version, SETUP, self.engine)
        finally:
            person.env = env
            machine.write_bytes(saved)
        logs = sorted((self.engine / 'setup-runs').glob('*/*.log'), key=lambda path: path.stat().st_mtime)
        said = logs[-1].read_text(encoding='utf-8', errors='replace')[-700:] if logs else ''
        self.must(how + ': the setup of %s ends well' % version.name, done.returncode == 0, done.stdout[-500:], done.stderr[-900:], said)

    def whole(self, how, folder, pinned, extra=()):
        """Every file of the published list is there with its content, no other one is, and the list names the pinned version."""
        try:
            with open(long(folder / LISTING), 'rb') as stream:
                data = stream.read()
        except OSError as error:
            self.must('%s: vendor/%s has its list of files' % (how, folder.name), False, error, self.folders())
        value = json.loads(data)
        self.must('%s: vendor/%s names commit %s and tree %s, and is the published list' % (how, folder.name, pinned['commit'][:10], pinned['tree'][:10]),
                  (value['vdn'], value['diffusers_tree']) == (pinned['commit'], pinned['tree']) and hashlib.sha256(data).hexdigest() == self.new['pack']['listing_sha256'],
                  value['vdn'], value['diffusers_tree'])
        top = long(folder)
        there = {os.path.relpath(os.path.join(place, name), top).replace('\\', '/') for place, _, names in os.walk(top) for name in names}
        wrong = [name for name, (size, sha256) in value['files'].items() if name not in there or digest(folder / name) != sha256]
        # Python writes compiled files beside the ones it imports.
        more = sorted(name for name in there - set(value['files']) - {LISTING, *extra} if '__pycache__/' not in name)
        self.must('%s: its %d files are whole, and there is no other one' % (how, len(value['files'])), not wrong and not more, wrong[:10], more[:10])

    def uses(self, how, version, folder):
        done = self.person.code(version, USES, self.engine)
        found = json.loads(done.stdout.splitlines()[-1]) if done.returncode == 0 and done.stdout.strip() else {}
        inside = str(folder).lower() + os.sep
        self.must('%s: %s uses vendor/%s' % (how, version.name, folder.name),
                  found.get('folder', '').lower() == str(folder).lower() and all(str(Path(found[name])).lower().startswith(inside) for name in ('src', 'diffusers')),
                  found, done.stderr[-900:])

    def checkout(self, how):
        """earlier's own checkout, asked with the Git its setup fetched."""
        git = self.engine / 'tools' / ('git-' + self.old['git']['version']) / self.old['git']['executable']
        self.must('%s: %s fetched Git %s for itself' % (how, self.first.name, self.old['git']['version']), git.is_file(), git)

        def ask(folder, *arguments):
            done = subprocess.run([str(git), '-c', 'core.longpaths=true', '-c', 'core.filemode=false', '-c', 'core.autocrlf=false', '-c', 'safe.directory=*',
                                   '-C', str(folder), *arguments], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
            return done.stdout.strip() if done.returncode == 0 else 'Git says: ' + done.stderr.strip()[-600:]
        plain = self.vendor / 'vdn'
        for folder, revision, pinned in ((plain, 'HEAD', self.old['commit']), (plain / 'diffusers', 'HEAD^{tree}', self.old['tree'])):
            name = folder.relative_to(self.engine).as_posix()
            # Its own top folder: in a folder without a .git, Git would answer for the one above it.
            top, at, changed = ask(folder, 'rev-parse', '--show-toplevel'), ask(folder, 'rev-parse', revision), ask(folder, 'status', '--porcelain', '--untracked-files=no')
            own = os.path.isdir(top) and os.path.samefile(top, folder)
            self.must('%s: %s is a checkout at the pinned %s, with nothing changed' % (how, name, pinned[:10]), own and at == pinned and changed == '', top, at, changed)


def steps(person, first, newest):
    walk = Walk(person, first, newest)
    walk.must('both versions ask for the same model code', (walk.old['commit'], walk.old['tree']) == (walk.new['commit'], walk.new['tree']), walk.old, walk.new)
    walk.no_git()
    person.install(first, person.download(first, 'FreeVideo.exe'))
    take(person, first, newest)
    person.click(first.runs)
    person.runs('1 the update', newest, newest.runs)
    person.close()
    walk.must('1 there is no model code yet', not walk.folders(), walk.folders())

    how = '2 new, without Git and network'
    walk.setup(how, newest, network=False)
    walk.must(how + ': only vendor/%s is there' % walk.own.name, walk.folders() == [walk.own.name], walk.folders())
    walk.must(how + ': no Git was put there', not list((walk.engine / 'tools').glob('git-*')), list((walk.engine / 'tools').glob('git-*')))
    walk.whole(how, walk.own, walk.new)
    walk.uses(how, newest, walk.own)

    how = '3 gone back'
    walk.no_git()
    person.back(newest, BACK)
    person.runs(how, first, first.runs)
    person.close()
    walk.whole(how, walk.vendor / 'vdn', walk.old, extra=('.git/config',))
    walk.uses(how, first, walk.vendor / 'vdn')

    how = '4 repaired there'
    walk.setup(how, first, network=True)
    walk.checkout(how)
    walk.uses(how, first, walk.vendor / 'vdn')
    aside = [name for name in walk.folders() if name.startswith('vdn.replaced-')]
    walk.must(how + ': the copy was set aside, not lost', len(aside) == 1, walk.folders())
    person.click(first.runs)
    person.runs(how + ', opened', first, first.runs)
    person.close()

    how = '5 new again'
    take(person, first, newest)
    person.click(first.runs)
    person.runs(how, newest, newest.runs)
    person.close()
    walk.setup(how, newest, network=False)
    walk.whole(how, walk.own, walk.new)
    walk.uses(how, newest, walk.own)
    walk.checkout(how)
    print('   in vendor at the end:', walk.folders(), flush=True)


def main():
    if len(sys.argv) != 5 or sys.argv[1] not in ('en', 'zh'):
        raise SystemExit(__doc__)
    throwaway()
    language, work = sys.argv[1], new_folder(sys.argv[2])
    without_git()           # before the person is made: that one keeps a copy of the environment
    try:
        versions = [Version(Path(folder).resolve(), work) for folder in sys.argv[3:]]
    except CannotTell as error:
        print('BAD', error, '\nVERDICT: CANNOT TELL', flush=True)
        return 1
    print('%s: %s' % (language, ' -> '.join('%s (%s)' % (version.name, version.sha) for version in versions)), flush=True)
    person = Walker(work, language)
    return ended(person, versions, lambda: steps(person, *versions))


if __name__ == '__main__':
    sys.exit(main())
