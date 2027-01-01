"""A setup that cannot start names the script and the line the error came from: is it the right line? (Windows)

    python error_line.py <FreeVideo source> <new work folder>

For a source whose freevideo.ps1 has that message ("$freevideoErrorAt"); without it the answer is CANNOT TELL.
Each case is a copy of the source with one thing wrong with it, started as a person starts it (setup.ps1), in Windows PowerShell 5.1
and in PowerShell 7. Where the failure is, is found in the text of the copy; that is compared with what setup prints and with the log.

  control    nothing is wrong: setup starts (it is only asked for its --help) and says nothing of an error
  call       a call that fails, planted in the body of freevideo.ps1
  command    a command that fails (Get-Item of a file that is not there), planted in the same place
  function   a call that fails, planted in a function of freevideo_engine\\windows_bootstrap.ps1: that file and line, not the caller's
  damaged    nothing planted: freevideo_engine\\bootstrap_versions.json is cut short, and the line that reads it is named
  passed-on  a program Windows can not start is given to Invoke-FreeVideoBootstrapCommand. windows_bootstrap.ps1 catches that, notes it
             and passes it on; the line that started the program is the one to name, not the one that passed it on
  curl       nothing planted: curl.exe is such a file. Setup does not stop: it says that it downloads with Windows itself, and its
             download tool is there and runs
  sentence   setup refuses by a sentence of its own: no script and no line behind it
  unreadable windows_bootstrap.ps1 has a mistake of grammar. Told as a NOTE only, never judged: which of the two files should be named
             was not decided

Needs: the source, a Python 3.9 or later on PATH, powershell.exe and pwsh.exe. No packages, no graphics card, no administrator. Only
curl needs the network: setup's download tool, twice. Limits: 120 s a start, 300 s for curl, 18 starts; usually 2 to 4 minutes, give
the job 15.
Can not show: the launcher's own card for the same error; an error in a script that is signed and then changed; how the red line looks
(there is no window here, so there are no pictures: what each start printed is kept in <work folder>/said instead).

Every check ends in a line OK or BAD. The last line is VERDICT: PASS, FAIL or CANNOT TELL; the exit code is 0 for PASS alone."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ENTRY, SHARED = 'freevideo.ps1', 'freevideo_engine/windows_bootstrap.ps1'
SAID = 'FreeVideo could not start: '
AFTER = 'Existing files are retained.'                  # the line behind it
AT = re.compile(r' \(([^()\r\n]+\.ps1), line (\d+)\)\s*$')
LIMIT = 120
INSTEAD = 'curl.exe does not start here: downloading with Windows itself'
KNOWN = '$env:FREEVIDEO_BOOTSTRAP_ROOT = $bootstrapRoot'      # planted behind it: from there on setup knows where its log is
bad, told = [], 0


class CannotTell(Exception):
    pass


def check(name, good, *facts):
    global told
    told += 1
    print('OK ' if good else 'BAD', name, *([] if good else [str(fact)[-1500:] for fact in facts]), flush=True)
    if not good:
        bad.append(name)
    return good


def shells():
    windows = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    found = {'5.1': str(windows) if windows.is_file() else None, '7': shutil.which('pwsh')}
    for name, program in found.items():
        if not program:
            raise CannotTell('PowerShell %s is not on this computer' % name)
        done = subprocess.run([program, '-NoProfile', '-NonInteractive', '-Command', '$PSVersionTable.PSVersion.ToString()'],
                              env=plain_environment(), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=LIMIT)
        version = done.stdout.strip()
        if not (version.startswith('5.1.') if name == '5.1' else version.split('.')[0].isdigit() and int(version.split('.')[0]) >= 7):
            raise CannotTell('PowerShell %s says it is %r' % (name, version))
        print('PowerShell %s: %s' % (name, version), flush=True)
    return found


def plain_environment(**more):
    """Without the module list of the PowerShell that runs the job (the other one can not load it) and without settings of FreeVideo."""
    env = {key: value for key, value in os.environ.items() if key.upper() != 'PSMODULEPATH' and not key.upper().startswith('FREEVIDEO_')}
    return dict(env, **more)


def lines(path):
    return path.read_bytes().decode('utf-8-sig').splitlines()


def only(path, words, inside=None):
    """The number of the one line with these words; with `inside`, the first one after the line that begins so."""
    rows = lines(path)
    start = 0
    if inside:
        start = next((at for at, row in enumerate(rows) if row.startswith(inside)), None)
        if start is None:
            raise CannotTell('%s has no %r' % (path.name, inside))
    found = [at + 1 for at, row in enumerate(rows) if at >= start and words in row]
    if not found or not inside and len(found) != 1:
        raise CannotTell('%s has %d lines with %r' % (path.name, len(found), words))
    return found[0]


def plant(path, after, line):
    """`line` put in behind line number `after`; its own number."""
    rows = path.read_bytes().split(b'\n')
    end = b'\r' if rows[after - 1].endswith(b'\r') else b''
    rows.insert(after, line.encode('ascii') + end)
    path.write_bytes(b'\n'.join(rows))
    if lines(path)[after] != line:
        raise CannotTell('the line was not planted where it should be')
    return after + 1


# Each prepares its copy and answers (the file, the line, settings of its start). Where nothing may be named: (None, None, settings).
def control(tree, work):
    return None, None, {}


def call(tree, work):
    line = plant(tree / ENTRY, only(tree / ENTRY, KNOWN), "    [IO.File]::ReadAllText('%s') | Out-Null" % (work / 'not here' / 'planted.txt'))
    return ENTRY, line, {}


def command(tree, work):
    line = plant(tree / ENTRY, only(tree / ENTRY, KNOWN), "    Get-Item -LiteralPath '%s' | Out-Null" % (work / 'not here' / 'planted.txt'))
    return ENTRY, line, {}


def function(tree, work):
    path = tree / SHARED
    line = plant(path, only(path, '$wheel = $Catalog.windows', 'function Get-FreeVideoUv '), "    [IO.File]::ReadAllText('%s') | Out-Null" % (work / 'not here' / 'planted.txt'))
    return path.name, line, {'FREEVIDEO_FORCE_BOOTSTRAP': '1'}


def damaged(tree, work):
    path = tree / 'freevideo_engine/bootstrap_versions.json'
    data = path.read_bytes()
    path.write_bytes(data[:len(data) // 2])
    return ENTRY, only(tree / ENTRY, "bootstrap_versions.json') -Raw"), {'FREEVIDEO_FORCE_BOOTSTRAP': '1'}


def no_program(tree, name):
    path = tree.parent / name / (name + '.exe')
    path.parent.mkdir()
    path.write_bytes(b'this is no program\r\n' * 40)
    return path


def passed_on(tree, work):
    tool, path = no_program(tree, 'tool'), tree / SHARED
    plant(tree / ENTRY, only(tree / ENTRY, KNOWN), "    Invoke-FreeVideoBootstrapCommand -Executable '%s' -Arguments @('--version') -LogPath '%s' -Label 'planted' | Out-Null" % (
        tool, tool.with_suffix('.log')))
    return path.name, only(path, '& $Executable @Arguments', 'function Invoke-FreeVideoBootstrapCommand '), {}


def curl(tree, work):
    only(tree / SHARED, INSTEAD)
    return None, None, {'FREEVIDEO_FORCE_BOOTSTRAP': '1', 'FREEVIDEO_CURL': str(no_program(tree, 'curl'))}


def sentence(tree, work):
    only(tree / ENTRY, "throw 'Invalid download connection mode.'")
    return None, None, {'FREEVIDEO_PROXY_MODE': 'sideways'}


def unreadable(tree, work):
    path = tree / SHARED
    line = plant(path, only(path, 'function Get-FreeVideoFailureReason '), '    if (')
    return path.name, line, {}


CASES = dict(control=control, call=call, command=command, function=function, damaged=damaged, **{'passed-on': passed_on}, curl=curl,
             sentence=sentence, unreadable=unreadable)


def needed(source):
    """What setup never reads before the places these cases fail at stays behind: sixteen copies are made."""
    everywhere = shutil.ignore_patterns('node_modules', '__pycache__', '*.png', '*.webp')
    top = {'.git', '.github', 'docs', 'web', 'new'}
    return lambda folder, names: everywhere(folder, names) | (top & set(names) if Path(folder) == source else set())


def start(program, tree, settings, home, limit=LIMIT):
    env = plain_environment(FREEVIDEO_HOME=str(home), **settings)
    command = [program, '-NoLogo', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File', str(tree / 'setup.ps1'), '--help']
    try:
        done = subprocess.run(command, env=env, cwd=str(home.parent), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=limit)
    except subprocess.TimeoutExpired as error:
        return None, (error.stdout or b'').decode('utf-8', 'replace')
    return done.returncode, re.sub(r'\x1b\[[0-9;]*m', '', done.stdout.decode('utf-8', 'replace'))


def one(name, shell, program, source, work):
    folder = work / ('%s %s' % (name, shell))
    tree, home = folder / 'FreeVideo source', folder / 'home'
    home.mkdir(parents=True)
    shutil.copytree(source, tree, ignore=needed(source))
    file, line, settings = CASES[name](tree, folder)
    limit = 300 if name == 'curl' else LIMIT
    code, text = start(program, tree, settings, home, limit)
    (work / 'said' / ('%s %s.txt' % (name, shell))).write_text('exit code %s\n%s' % (code, text), encoding='utf-8')
    how = '%s, PowerShell %s' % (name, shell)
    if code is None:
        check(how + ': it ends within %d s' % limit, False, text)
        return
    log = home / '.freevideo/bootstrap/bootstrap.log'
    said = text.partition(SAID)[2].partition(AFTER)[0].strip() if SAID in text else None
    if name == 'control':
        check(how + ': setup starts, exit code 0, and no error is said', code == 0 and said is None and 'usage' in text.lower(), code, text)
        return
    if name == 'curl':
        check(how + ': setup goes on, exit code 0, and no error is said', code == 0 and said is None and 'usage' in text.lower(), code, text)
        check(how + ': it says that it downloads with Windows itself', INSTEAD in text, text)
        tools = [path for path in home.rglob('uv.exe') if path.stat().st_size > 2**20]
        runs = [subprocess.run([str(path), '--version'], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60) for path in tools]
        check(how + ': the download tool is there and runs', bool(runs) and all(run.returncode == 0 and run.stdout.startswith('uv ') for run in runs), tools, [run.stdout + run.stderr for run in runs])
        return
    found = AT.search(said or '')
    named = (found[1], int(found[2])) if found else None
    print('   %s says: %s' % (how, said), flush=True)
    if name == 'unreadable':
        print('   NOTE %s: the mistake is in %s, near line %d; named was %s' % (how, file, line, named), flush=True)
        return
    if not check(how + ': setup stops and says why, exit code 1', code == 1 and bool(said), code, text):
        return
    if file is None:
        check(how + ': its own sentence, and nothing behind it', said == 'Invalid download connection mode.', said)
        return
    check(how + ': it names %s, line %d, where the failure is' % (file, line), named == (file, line), 'named', named, said)
    kept = log.read_bytes().decode('utf-8', 'replace') if log.is_file() else ''
    check(how + ': the log has the same line', '(%s, line %d)' % (file, line) in kept, kept or 'no log')
    # The calls behind it, as PowerShell writes them: "at <function>, <path>: line <number>", the innermost first.
    calls = re.findall(r'^at .*?, (.+\.ps1): line (\d+)\s*$', kept, re.M)
    check(how + ': the log has the calls behind it, and %s, line %d is among them' % (file, line),
          any(Path(path).name == file and int(number) == line for path, number in calls) and any(Path(path).name == ENTRY for path, _ in calls), calls or kept)


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    if os.name != 'nt':
        raise SystemExit('This needs Windows.')
    source, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the work folder must be new')
    if work.is_relative_to(source):
        raise SystemExit('the work folder must be outside the source: it is copied')
    (work / 'said').mkdir(parents=True)
    verdict = 'CANNOT TELL'
    try:
        if '$freevideoErrorAt' not in (source / ENTRY).read_text(encoding='utf-8-sig'):
            raise CannotTell('this source does not name the line of an error: there is nothing to check')
        found = shells()
        for name in CASES:
            for shell, program in found.items():
                one(name, shell, program, source, work)
        verdict = 'FAIL' if bad else 'PASS' if told else 'CANNOT TELL'
    except CannotTell as error:
        print('BAD the check itself could not go on:', error, flush=True)
        verdict = 'FAIL' if bad else 'CANNOT TELL'
    for name in bad:
        print('bad:', name)
    print('VERDICT:', verdict, flush=True)
    return 0 if verdict == 'PASS' else 1


if __name__ == '__main__':
    sys.exit(main())
