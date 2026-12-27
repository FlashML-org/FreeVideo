"""The proxy address a person typed may hold a password: which accounts of this computer can read the file it is kept in? (Windows)

    python proxy_private.py <FreeVideo source> <new work folder>

Only on a computer that is thrown away afterwards. It changes a setting for the whole of Windows, and stops at once anywhere but on GitHub's.

The source's own code keeps the address (proxy.choose). Then Windows is asked for the permissions of the file: this account, the system
and administrators may be there, and nobody else.

  usual     the launcher's own folder in this account, where everybody has it
  open      a launcher folder that every account of the computer may read, as on a second drive: the portable package keeps its own beside
            itself, wherever that was unpacked
  deep      a launcher folder deeper than the 260 characters Windows takes without its long form, with long paths switched off: a child
            of this script opens it, and first makes sure that the short form is refused there
  control   an ordinary file written into that same folder is readable by others: otherwise "open" would prove nothing

In all places the address is also kept a second time over the first (its file is replaced), read back whole, shown without its password,
and taken away again, with no other file left that holds the password.

Needs: the packages of the page's own Python (psutil), and an administrator for "deep", who alone may switch long paths off and on again;
that is left as it was. No graphics card, no network. Seconds. The file in the
account's own launcher folder must not be there before; it is gone afterwards, and so is what was made for it.
Can not show: the page's field for the address; a drive without permissions (exFAT), where no file can be kept from others.

The last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone."""
import ctypes
import os
from pathlib import Path
import re
import subprocess
import sys

SECRET = 'not-to-be-read'
TYPED = ('http://person:%s@127.0.0.1:7890' % SECRET, 'socks5://person:%s-2@127.0.0.1:7891' % SECRET)
# The system, the administrators, and "the owner" and "the one who made it", which name whoever has the file: this account.
OURS = {'S-1-5-18', 'S-1-5-32-544', 'S-1-3-4', 'S-1-3-0'}
SHORT = {'SY': 'S-1-5-18', 'BA': 'S-1-5-32-544', 'OW': 'S-1-3-4', 'CO': 'S-1-3-0', 'LA': 'the built-in administrator'}
bad, told = [], 0


class CannotTell(Exception):
    pass


def check(name, good, *facts):
    global told
    told += 1
    print('OK ' if good else 'BAD', name, *([] if good else [str(fact)[-1200:] for fact in facts]), flush=True)
    if not good:
        bad.append(name)
    return good


def me():
    done = subprocess.run(['whoami', '/user', '/fo', 'csv', '/nh'], capture_output=True, text=True, errors='replace', timeout=60)
    found = re.search(r'S-1-5-[\d-]+', done.stdout)
    if not found:
        raise CannotTell('this account has no number: ' + done.stdout + done.stderr)
    return found[0]


def permissions(path):
    """The access list of a file as Windows writes it down (SDDL)."""
    advapi, kernel = ctypes.WinDLL('advapi32', use_last_error=True), ctypes.WinDLL('kernel32', use_last_error=True)
    pointer = ctypes.c_void_p
    advapi.GetNamedSecurityInfoW.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.c_uint32, *[ctypes.POINTER(pointer)] * 5]
    advapi.GetNamedSecurityInfoW.restype = ctypes.c_uint32
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [pointer, ctypes.c_uint32, ctypes.c_uint32, ctypes.POINTER(pointer), pointer]
    kernel.LocalFree.argtypes, kernel.LocalFree.restype = [pointer], pointer
    descriptor, text = pointer(), pointer()
    code = advapi.GetNamedSecurityInfoW(str(path), 1, 4, None, None, None, None, ctypes.byref(descriptor))       # a file, its access list
    if code:
        raise CannotTell('the permissions of %s were not read: %s' % (path, ctypes.WinError(code)))
    try:
        if not advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 4, ctypes.byref(text), None):
            raise CannotTell('the permissions of %s were not written down: %s' % (path, ctypes.WinError(ctypes.get_last_error())))
        try:
            return ctypes.wstring_at(text.value)
        finally:
            kernel.LocalFree(text)
    finally:
        kernel.LocalFree(descriptor)


def others(sddl, account):
    """Whoever is allowed anything by it besides this account, the system and administrators. A file without a list is everybody's."""
    if not sddl.startswith('D:') or 'NO_ACCESS_CONTROL' in sddl:
        return ['everybody: there is no list (%r)' % sddl]
    found = []
    for row in re.findall(r'\(([^()]*(?:\([^()]*\))*[^()]*)\)', sddl):
        kind, flags, _, _, _, who = row.split(';')[:6]
        who = SHORT.get(who, who)
        if kind in ('A', 'XA', 'OA') and 'IO' not in re.findall('..', flags) and who not in OURS | {account} \
                and not (who == SHORT['LA'] and account.endswith('-500')):
            found.append(row)
    return found


LONG = '\\\\?\\'       # what Windows wants before a path of more than 260 characters


def plain(path):
    return str(path).removeprefix(LONG)


def holding(folder):
    """The files of a folder in which the password stands."""
    return sorted(path.name for path in folder.rglob('*') if path.is_file() and SECRET.encode() in path.read_bytes())


def keep(how, folder, account):
    from freevideo_engine import proxy
    from freevideo_engine.desktop_runtime import launcher_root
    if os.path.normcase(plain(launcher_root())) != os.path.normcase(plain(folder)):
        raise CannotTell('the launcher keeps its things in %s, not in %s' % (launcher_root(), folder))
    path = folder / proxy.FILE
    if path.exists():
        raise CannotTell('%s is there already' % path)
    try:
        for number, typed in enumerate(TYPED, 1):
            shown = proxy.choose(typed)
            said = permissions(path)
            print('   %s, %d: %s' % (how, number, said), flush=True)
            left = others(said, account)
            check('%s, %d: only this account, the system and administrators can open the file' % (how, number), not left, 'also:', left)
            check('%s, %d: it is read back whole, and shown without its password' % (how, number), proxy.chosen() == typed and SECRET not in shown, shown)
            check('%s, %d: no other file holds the password' % (how, number), holding(folder) == [path.name], holding(folder))
        proxy.choose('')
        check('%s: taken away, nothing is left of it' % how, not holding(folder) and not path.exists(), holding(folder))
    finally:
        path.unlink(missing_ok=True)


def deep(work, account):
    """In a process of its own: Windows asks for the switch once, when a program starts."""
    import winreg
    key, name = r'SYSTEM\CurrentControlSet\Control\FileSystem', 'LongPathsEnabled'

    def switch(value):
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as opened:
            try:
                before = winreg.QueryValueEx(opened, name)[0]
            except FileNotFoundError:
                before = 0
            winreg.SetValueEx(opened, name, 0, winreg.REG_DWORD, value)
            return before
    folder = work
    while len(str(folder)) < 320:
        folder = folder / ('a deep folder 很深 ' * 4).strip()
    os.makedirs(LONG + str(folder))
    try:
        before = switch(0)
    except OSError as error:
        raise CannotTell('long paths could not be switched off: %s' % error)
    try:
        done = subprocess.run([sys.executable, '-B', __file__, sys.argv[1], str(folder), '--deep', account], capture_output=True, encoding='utf-8',
                              errors='replace', timeout=300, env=dict(os.environ, FREEVIDEO_LAUNCHER_HOME=str(folder), PYTHONIOENCODING='utf-8'))
    finally:
        switch(before)
    print(done.stdout, end='', flush=True)
    if done.returncode == 2:
        raise CannotTell('deep: ' + (done.stdout.strip().splitlines() or [''])[-1])
    check('deep: the child came to its end with nothing wrong', done.returncode == 0, done.returncode, done.stderr)


def in_the_deep(folder, account):
    try:
        with open(os.path.join(folder, 'short form.txt'), 'w'):
            pass
    except OSError as error:
        print('   the short form is refused there: %s' % type(error).__name__, flush=True)
    else:
        print('Windows opened a path of %d characters without its long form' % len(folder), flush=True)
        return 2
    try:
        keep('deep', Path(LONG + folder), account)
    except CannotTell as error:
        print(error, flush=True)
        return 2
    return 1 if bad or not told else 0


def main():
    if len(sys.argv) == 5 and sys.argv[3] == '--deep':
        sys.path.insert(0, str(Path(sys.argv[1]).resolve()))
        return in_the_deep(sys.argv[2], sys.argv[4])
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    if os.name != 'nt':
        raise SystemExit('This needs Windows.')
    if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
        raise SystemExit('Only on a computer that is thrown away afterwards.')
    source, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    verdict = 'CANNOT TELL'
    try:
        sys.path.insert(0, str(source))
        account = me()
        os.environ.pop('FREEVIDEO_LAUNCHER_HOME', None)
        usual = Path(os.environ['LOCALAPPDATA']) / 'FreeVideo-launcher'
        made = not usual.exists()
        try:
            keep('usual', usual, account)
        finally:
            if made and usual.is_dir() and not any(usual.iterdir()):
                usual.rmdir()
        folder = work / 'launcher'
        folder.mkdir(parents=True)
        done = subprocess.run(['icacls', str(folder), '/grant', '*S-1-5-32-545:(OI)(CI)RX'], capture_output=True, text=True, errors='replace', timeout=60)      # Users
        (folder / 'ordinary.txt').write_text('x')
        if done.returncode or not others(permissions(folder / 'ordinary.txt'), account):
            raise CannotTell('the folder is not one that others can read: ' + done.stdout + done.stderr)
        os.environ['FREEVIDEO_LAUNCHER_HOME'] = str(folder)
        keep('open', folder, account)
        deep(work, account)
        verdict = 'FAIL' if bad else 'PASS' if told else 'CANNOT TELL'
    except Exception as error:      # noqa: BLE001 - the last line is always the verdict
        print('BAD the check itself could not go on: %s: %s' % (type(error).__name__, error), flush=True)
        verdict = 'FAIL' if bad else 'CANNOT TELL'
    for name in bad:
        print('bad:', name)
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
