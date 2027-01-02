"""After a small update, which leaves FreeVideo.exe as it is: how soon the icon shows a window, the first times it is clicked. (Windows)

    python small_way.py --next <update-windows.json of the latest release>       this source becomes the version after it, then it is built
    python small_way.py <new work folder> <folder of the latest release> <folder of this version> <the small program>

The latest release is installed from its published file and opened by its icon. This version comes to it as a small update, made here and
put in place by the release's own code. FreeVideo.exe takes no update without the release's signature, so one constant in the copy that runs,
the public key, is the one of this check; every other byte is as published (self_back_check.py). Then the icon on the desktop is clicked
again and again, as it is at that time: what it starts, the seconds to FreeVideo's own window, and whether anything was unpacked.

What must hold: the two programs have the same base, else there is no small update at all; this version opens each time, from the
FreeVideo.exe of the release; at the third opening at the latest the icon starts the small program, and nothing is unpacked any more.
The last line is VERDICT: GREEN, RED with what did not hold, or CANNOT TELL."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import time
from types import SimpleNamespace
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
ROOT = Path(__file__).resolve().parents[2]
CLICKS = 'first', 'second', 'third', 'compiled at each opening', 'fourth', 'files forgotten'


def following(published):
    """The version this source says it is must be a later one than the release, as at a release."""
    latest = json.loads(Path(published).read_text(encoding='utf-8'))['product_version']
    path = ROOT / 'freevideo_engine/release_notes.json'
    value = json.loads(path.read_text(encoding='utf-8'))
    if value['product_version'] == latest:
        major, minor, patch = map(int, latest.split('.'))
        before = {key: row for key, row in value.items() if key in ('product_version', 'en', 'zh')}
        value = dict(value, product_version='%d.%d.%d' % (major, minor, patch + 1), history=[before, *value['history']][:12])          # as many as a version carries
        path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    print('this source is', value['product_version'], 'now, the latest release is', latest, flush=True)


def apart(one, other):
    """What lies in only one of two programs, or differs there, without FreeVideo's own source."""
    from PyInstaller.archive.readers import CArchiveReader
    found = []
    for path in (one, other):
        archive, rows = CArchiveReader(str(path)), {}
        for name, row in archive.toc.items():
            if name.replace('\\', '/').startswith(('engine-source/', 'freevideo_engine/')):
                continue
            if row[4] == 'z':
                modules = archive.open_embedded_archive(name)
                rows.update({'module ' + module: zlib.crc32(modules.extract(module, raw=True) or b'') for module in modules.toc if not module.startswith('freevideo_engine')})
            else:
                rows[name] = zlib.crc32(archive.extract(name))
        found.append(rows)
    before, now = found
    return [('only before: ' if name not in now else 'only now: ' if name not in before else 'differs: ') + name
            for name in sorted(before.keys() | now.keys()) if before.get(name) != now.get(name)][:80]


def walk(work, earlier, folder, small):
    import self_back_check as back
    from back_check import CannotTell, Version, name_of
    from first_click import windows_now
    from freevideo_engine import desktop_shortcut, launcher_code, start_program
    from kept_files import forget_files
    from start_seen import check, opening, picture
    person, new = back.Watcher(work, 'en'), Version(folder, work)
    base = back.with_key(earlier, work)
    value, was = back.manifest_of(new), back.manifest_of(base)
    print('BASE', base.name, was['base'], new.name, value['base'], flush=True)
    fits = back.fits(base, value)
    check('%s can come to %s as a small update' % (new.name, base.name), fits)
    if not fits:
        for row in apart(earlier / 'FreeVideo.exe', folder / 'FreeVideo.exe'):
            print('APART', row, flush=True)
        return
    temporary = Path(person.env['TMP'])
    unpacked = lambda: {path.name for path in temporary.glob('_MEI*') if path.is_dir()}
    starts = lambda link: Path(desktop_shortcut.read_link_targets([link])[link])

    def click(how, wanted):
        link, before, noted = person.icons[0], unpacked(), person.noted_at()
        what = starts(link)
        said = opening(person.icon(link))
        end = time.monotonic() + 60
        while person.noted_at() == noted and time.monotonic() < end:
            time.sleep(.2)
        last, programs = person.ledger().get('last'), sorted({Path(row['exe']).parent.name[:12] for row in person.table().values()})
        row = dict(window=said['own'], until_its_own_code=began_after(), steps=steps(), small_window=said['small'], unpacked=len(unpacked() - before), icon_starts='the small program' if what.parent.name == known else 'FreeVideo.exe', runs=programs)
        print('CLICK', wanted.name, how, json.dumps(row), flush=True)
        picture(work, '%s %s' % (wanted.name, how))
        check('%s, %s: that version opens' % (wanted.name, how), said['own'] is not None and last == wanted.revision, '%s, it opened %s' % (said, name_of([base, newer], last)))
        return row

    def began_after():
        """Seconds from the click to the first line of FreeVideo's own code: Windows, the executable, and its look at the source of an update."""
        try:
            rows = [json.loads(line) for line in (person.home / 'opens.jsonl').read_text(encoding='utf-8').splitlines()]
            return [row['program'] for row in rows if 'program' in row][-1]
        except (OSError, ValueError, IndexError):
            return None

    def steps():
        """When each part of the way to the window was over, in seconds from the click, as the launcher noted it itself."""
        try:
            rows = [json.loads(line) for line in (person.home / 'opens.jsonl').read_text(encoding='utf-8').splitlines()]
            return [row['steps'] for row in rows if 'steps' in row][-1]
        except (OSError, ValueError, IndexError):
            return None

    def closed():
        person.close()
        if windows_now():
            raise CannotTell('a window of before is still there')
    known = start_program.given()['sha256']
    newer = SimpleNamespace(name=new.name, revision=new.revision, update=new.update)
    try:
        person.install(base, person.download(base, 'FreeVideo.exe'))
        home = person.place / 'FreeVideo-engine/launcher'
        for how in ('once', 'again'):
            click(how, base)
            time.sleep(5)
            closed()
        # The program behind the icon is the one that takes the update, as with everybody who opens FreeVideo by it.
        base.runs = starts(person.icons[0])
        made = back.small_update(base, new.bundle / 'engine-source', value, work)
        done = person.code(base, back.GROW, back.public(base.seed), made, newer.update)
        if done.returncode:
            raise CannotTell('the small update was not put in place: ' + done.stderr[-1500:])
        # It is fetched from the release's page, where a version that is not released yet has none.
        front = home / 'application' / known / start_program.EXE
        front.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(small, front)
        kept = home / start_program.HOME / base.runs.parent.name[:16]
        for how in CLICKS:
            if how == 'files forgotten':
                print('NOTE Windows let go of its files:', forget_files(), flush=True)
            if how == 'compiled at each opening':
                shutil.rmtree(person.home / launcher_code.FOLDER, ignore_errors=True)
            row, began = click(how, newer), time.monotonic()
            while how == 'first' and not (start_program.tried(home) == 'ok' and start_program.complete(kept)) and time.monotonic() - began < 240:
                time.sleep(1)
            if how == 'first':
                check('while it is open the first time the small program is tried and the files are kept', start_program.tried(home) == 'ok' and start_program.complete(kept),
                      'tried: %r, kept: %s' % (start_program.tried(home), start_program.complete(kept)))
                print('NOTE that took %.0f s' % (time.monotonic() - began), flush=True)
                tree = next(path for path in (person.home / 'source-overlay').iterdir() if path.name.startswith(newer.name + '-'))
                while not launcher_code.place(tree).is_file() and time.monotonic() - began < 90:
                    time.sleep(1)
                check('what the launcher compiled is kept', launcher_code.place(tree).is_file())
                for turn in range(2):
                    since, files = time.monotonic(), [path for path in tree.rglob('*') if path.is_file()]
                    for path in files:
                        hashlib.sha256(path.read_bytes()).digest()
                    print('NOTE every file of the new source read and hashed once: %d files, %.2f s' % (len(files), time.monotonic() - since), flush=True)
            elif how in ('second', 'compiled at each opening'):
                time.sleep(15)          # it writes what it compiled after ten
            else:
                check('%s: the icon starts the small program, and nothing is unpacked' % how, row['icon_starts'] == 'the small program' and not row['unpacked'], row)
                time.sleep(5)
            closed()
    finally:
        person.close()


def main():
    if sys.argv[1] == '--next':
        return following(sys.argv[2])
    from clicks import Red, new_folder, throwaway
    throwaway()
    import start_seen
    from back_check import CannotTell
    sys.path.insert(0, str(ROOT / 'scripts'))         # how a release makes and signs a small update
    told = False
    try:
        walk(new_folder(sys.argv[1]), *(Path(value).resolve() for value in sys.argv[2:5]))
        told = True
    except (CannotTell, Red, OSError, StopIteration) as error:
        print('NOTE it did not go on to its end:', repr(error)[-3000:], flush=True)
    print('VERDICT:', 'RED ' + '; '.join(start_seen.bad) if start_seen.bad else 'GREEN' if told else 'CANNOT TELL', flush=True)
    return bool(start_seen.bad) or not told


if __name__ == '__main__':
    sys.exit(main())
