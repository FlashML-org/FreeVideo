"""An image model is installed into a folder that Windows protects ("controlled folder access"), with the real curl and the real
protection. The card has to say that access was denied and where to allow it; once the folder is no longer protected the same
installation goes on to its end. For a throwaway Windows machine only: it turns the protection on for one new folder, and back.

With STAND_IN=1 on another system the folder is made read-only instead: that only tries the script."""
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import time
import unittest

from freevideo_engine import failure_details
from test_image_pack_folders import FolderTests as Folders
import windows_protected_folder_check

WEIGHTS = Path('image_gen/h3-image/diffusion_models')
STAND_IN = os.environ.get('STAND_IN') == '1' and os.name != 'nt'
STATE = ("$p = Get-MpPreference; $c = Get-MpComputerStatus; 'controlled folder access {0}, watching turned off {1}, watching at work {2}, mode {3}, "
         "definitions {4}, this folder is listed {5}, behaviour watched {6}, cloud {7}, left out: {8}' -f $p.EnableControlledFolderAccess, $p.DisableRealtimeMonitoring, $c.RealTimeProtectionEnabled, "
         "$c.AMRunningMode, $c.AntivirusSignatureVersion, ($p.ControlledFolderAccessProtectedFolders -contains '%s'), "
         "(-not $p.DisableBehaviorMonitoring), $p.MAPSReporting, ($p.ExclusionPath -join ' ; ')")
EVENTS = ("(Get-WinEvent -LogName 'Microsoft-Windows-Windows Defender/Operational' -MaxEvents 60 | Where-Object { $_.Id -in 1123, 1124, 1127, 5001, 5007 } | "
          "Select-Object -First 8 | ForEach-Object { '{0:HH:mm:ss} {1} {2}' -f $_.TimeCreated, $_.Id, (($_.Message -split '\\s+' | Select-Object -First 40) -join ' ') }) -join [char]10")
# Windows lets programs it knows well write there all the same, and Python may be one. This one was made a moment ago: nobody knows it.
UNKNOWN = ("Add-Type -TypeDefinition 'public class P { public static int Main(string[] a) { try { System.IO.File.WriteAllBytes(a[0], new byte[1]); "
           "System.IO.File.Delete(a[0]); return 0; } catch (System.Exception e) { System.Console.Write(e.GetType()); return 5; } } }' "
           "-OutputType ConsoleApplication -OutputAssembly '%s'")
NAMES = {'0': 'Disabled', '1': 'Enabled', '2': 'AuditMode'}


def powershell(command):
    """What it answers; one that does not answer in time is an answer too, so whatever is to be put back after it still is."""
    try:
        return windows_protected_folder_check.powershell(command)
    except subprocess.SubprocessError as error:
        return -1, 'no answer: %s' % type(error).__name__


class Protection:
    """The real one for one folder; `works` is whether it stopped a file of our own there."""
    def __init__(self, folder):
        self.folder, self.undo = folder.resolve(), []       # never RUNNER~1: the protection is given the folder's own name

    def __enter__(self):
        if STAND_IN:
            for path in [self.folder, *(p for p in self.folder.rglob('*') if p.is_dir())]:
                path.chmod(stat.S_IRUSR | stat.S_IXUSR)
                self.undo.append(lambda path=path: path.chmod(stat.S_IRWXU))
            return self
        code, before = powershell('(Get-MpPreference).EnableControlledFolderAccess')
        assert not code and before in NAMES, before
        code, off = powershell('(Get-MpPreference).DisableRealtimeMonitoring')
        assert not code and off in ('True', 'False'), off
        if off == 'True':
            self.undo.append(lambda: powershell('Set-MpPreference -DisableRealtimeMonitoring $true'))
            powershell('Set-MpPreference -DisableRealtimeMonitoring $false')
        self.undo.append(lambda: powershell("Remove-MpPreference -ControlledFolderAccessProtectedFolders '%s'; "
                                            'Set-MpPreference -EnableControlledFolderAccess %s' % (self.folder, NAMES[before])))
        self.turn_on()
        return self

    def turn_on(self):
        for _ in range(15):                     # it protects nothing before Defender watches files as they are used
            watching = powershell('(Get-MpComputerStatus).RealTimeProtectionEnabled')
            if watching == (0, 'True'):
                break
            time.sleep(2)
        print('  turned on:', watching, powershell("Set-MpPreference -EnableControlledFolderAccess Enabled; Add-MpPreference -ControlledFolderAccessProtectedFolders '%s'" % self.folder),
              powershell(STATE % self.folder), flush=True)

    def works(self):
        """It stops a new file here within a minute, or within another one after Defender's watching was off and on again."""
        if self.stops():
            return True
        if not STAND_IN:
            print('  nothing was stopped:', powershell(STATE % self.folder), self.unknown_program(), powershell(EVENTS), flush=True)
            print('  off:', powershell("Remove-MpPreference -ControlledFolderAccessProtectedFolders '%s'; Set-MpPreference -EnableControlledFolderAccess Disabled; "
                                       'Set-MpPreference -DisableRealtimeMonitoring $true' % self.folder),
                  'on:', powershell('Set-MpPreference -DisableRealtimeMonitoring $false'), flush=True)
            self.turn_on()
            if not self.stops():
                print('  again nothing was stopped:', powershell(STATE % self.folder), self.unknown_program(), powershell(EVENTS), flush=True)
                return False
            return True
        return False

    def unknown_program(self):
        """Said only, it decides nothing: stopped while Python is not = the protection is on and trusts Python."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as own:
            made = powershell(UNKNOWN % (Path(own) / 'writes.exe'))
            try:
                ran = subprocess.run([str(Path(own) / 'writes.exe'), str(self.folder / 'a file of an unknown program')], capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.SubprocessError) as error:
                return 'an unknown program could not be tried: %s %s' % (made, error)
        return 'an unknown program %s (%s %s)' % ({0: 'may write there', 5: 'IS STOPPED there'}.get(ran.returncode, 'ended otherwise'), ran.returncode, ran.stdout or ran.stderr)

    def stops(self, wait=60):
        end = time.monotonic() + wait
        while time.monotonic() < end:
            trial = self.folder / 'a file of the check'
            try:
                trial.write_bytes(b'x')
                trial.unlink()          # refused as well when the protection begins between the two
            except OSError as error:
                print('  a new file there:', type(error).__name__, 'errno', error.errno, 'winerror', getattr(error, 'winerror', None), flush=True)
                return True
            time.sleep(2)
        return False

    def __exit__(self, *_):
        for step in reversed(self.undo):
            step()


@unittest.skipUnless(STAND_IN or os.name == 'nt' and os.environ.get('GITHUB_ACTIONS') == 'true' and os.environ.get('RUNNER_ENVIRONMENT') == 'github-hosted', 'only on a throwaway Windows build machine')
class ProtectedTests(Folders):
    test_a_new_a_moved_and_an_emptied_model_folder = None       # they have a run of their own
    test_a_folder_that_cannot_be_made_is_named_on_the_card_and_in_the_line_of_the_report = None

    def said(self, installer):
        state = installer.state()
        said = failure_details.image_pack_failure(state['reason'], **{key: state.get(key) for key in ('write', 'stage', 'error')})
        print('  state', state['state'], 'reason', state['reason'], 'write', {k: v for k, v in (state.get('write') or {}).items() if k != 'path'},
              '\n  card', {key: value for key, value in said.items() if isinstance(value, str)}, flush=True)
        return state, ' '.join(value for value in said.values() if isinstance(value, str))

    def places(self):
        """The folder of this case, then one in Documents, which Windows protects by itself."""
        yield self.top
        if STAND_IN:
            return
        code, documents = powershell("[Environment]::GetFolderPath('MyDocuments')")
        if code or not documents or not Path(documents).is_dir():
            print('  no Documents folder here:', code, repr(documents))
            return
        own = tempfile.TemporaryDirectory(dir=documents, prefix='fv-protected-', ignore_cleanup_errors=True)
        self.addCleanup(own.cleanup)
        yield Path(own.name)

    def refused(self, installed):
        for place in self.places():
            root = place / 'models' / 'vdn'
            if installed:
                self.assertEqual(self.install(root).state()['state'], 'done')
                for path in (root / WEIGHTS).glob('*.safetensors'):
                    path.unlink()
            else:
                root.mkdir(parents=True)
            with Protection(root) as protection:
                works = protection.works()
                if works:
                    print('  THE PROTECTION WORKS in', place, flush=True)
                    state, card = self.said(self.install(root))
            if works:
                break
            print('  THE PROTECTION DOES NOT WORK in', place, flush=True)
        else:
            self.skipTest('CANNOT TELL: this Windows does not protect the folder, so nothing of FreeVideo was tried')
        self.assertEqual((state['state'], state['reason']), ('failed', 'write_failed'))
        if not STAND_IN:
            self.assertIn('Controlled folder access', card)
        self.allowed(root)
        self.assertEqual(self.install(root).state()['state'], 'done')           # allowed now: it goes on to its end

    def allowed(self, folder):
        """Up to half a minute until Windows lets a file be written there again."""
        trial = folder / 'a file of the check'
        for _ in range(30):
            try:
                trial.write_bytes(b'x')
                trial.unlink()
                return
            except OSError as error:
                print('  not allowed yet:', type(error).__name__, flush=True)
                time.sleep(1)

    def test_no_folder_can_be_made_there(self):
        self.refused(installed=False)

    def test_the_folders_are_there_and_curl_may_not_write_its_file(self):
        self.refused(installed=True)


del Folders
if __name__ == '__main__':
    unittest.main()
