"""What does Windows answer when its "controlled folder access" stops a program from making a folder or a file?

For a throwaway Windows machine only (it turns the protection on for one new folder, and back afterwards). Standard library.
It measures; it is not a pass or fail. Last line: VERDICT: MEASURED / VERDICT: CANNOT TELL.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


def powershell(command):
    done = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', "$ErrorActionPreference='Stop'; " + command],
                          capture_output=True, text=True, errors='replace', timeout=60)
    return done.returncode, (done.stdout + done.stderr).strip()


def answer(action):
    try:
        action()
        return 'allowed'
    except OSError as error:
        return '%s errno=%s winerror=%s' % (type(error).__name__, error.errno, getattr(error, 'winerror', None))


def main():
    if os.name != 'nt' or os.environ.get('GITHUB_ACTIONS') != 'true':
        print('Only on a throwaway Windows build machine.\nVERDICT: CANNOT TELL')
        return 2
    code, before = powershell('(Get-MpPreference).EnableControlledFolderAccess')
    if code or before not in ('0', '1', '2'):
        print('The protection cannot be read here:', before[-300:], '\nVERDICT: CANNOT TELL')
        return 2
    # The protection works only while Defender watches files as they are used, which build machines often have off.
    live = '(Get-MpComputerStatus).RealTimeProtectionEnabled'
    code, off = powershell('(Get-MpPreference).DisableRealtimeMonitoring')
    print('real-time watching: turned off by setting:', off[-300:], '| at work:', powershell(live)[1][-300:])
    if code or off not in ('True', 'False'):
        print('That setting cannot be read here.\nVERDICT: CANNOT TELL')
        return 2
    folder = Path(tempfile.mkdtemp(prefix='fv-protected-'))
    (folder / 'there').mkdir()
    names = {'0': 'Disabled', '1': 'Enabled', '2': 'AuditMode'}
    rows, watching = {}, ''
    try:
        if off == 'True':
            print('turning it on:', powershell('Set-MpPreference -DisableRealtimeMonitoring $false'))
        for _ in range(10):
            watching = powershell(live)[1]
            if watching == 'True':
                break
            time.sleep(2)
        print('real-time watching at work now:', watching[-300:])
        code, text = powershell("Set-MpPreference -EnableControlledFolderAccess Enabled; "
                                "Add-MpPreference -ControlledFolderAccessProtectedFolders '%s'; "
                                "(Get-MpPreference).EnableControlledFolderAccess" % folder)
        print('turned on:', code, text[-300:])
        time.sleep(5)
        rows = {
            'one new folder': answer(lambda: (folder / 'one').mkdir()),
            'two new folders, one in the other': answer(lambda: (folder / 'a' / 'b').mkdir(parents=True)),
            'a new file': answer(lambda: (folder / 'there' / 'file.partial').write_bytes(b'x')),
        }
        curl = subprocess.run(['curl.exe', '-sS', '-o', str(folder / 'there' / 'curl.partial'), 'file:///C:/Windows/win.ini'],
                              capture_output=True, text=True, errors='replace', timeout=60)
        rows['curl writes a new file'] = 'exit %d %s' % (curl.returncode, curl.stderr.strip()[-200:])
        print(json.dumps(rows, indent=1))
    finally:
        print('put back:', powershell("Remove-MpPreference -ControlledFolderAccessProtectedFolders '%s'; "
                                      "Set-MpPreference -EnableControlledFolderAccess %s" % (folder, names[before]))[0])
        if off == 'True':
            print('real-time watching put back:', powershell('Set-MpPreference -DisableRealtimeMonitoring $true')[0])
    stopped = any(value != 'allowed' for name, value in rows.items() if name != 'curl writes a new file')
    print('VERDICT: MEASURED' if stopped else 'Nothing was stopped (real-time watching at work: %s).\nVERDICT: CANNOT TELL' % watching[-100:])
    return 0 if stopped else 2


if __name__ == '__main__':
    sys.exit(main())
