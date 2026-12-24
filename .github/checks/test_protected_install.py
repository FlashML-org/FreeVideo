"""An image model is installed into a folder that Windows protects ("controlled folder access"), with the real curl and the real
protection. The card has to say that access was denied and where to allow it; once the folder is no longer protected the same
installation goes on to its end. For a throwaway Windows machine only: it turns the protection on for one new folder, and back.

With STAND_IN=1 on another system the folder is made read-only instead: that only tries the script."""
import os
from pathlib import Path
import shutil
import stat
import unittest

from freevideo_engine import failure_details
from test_image_pack_folders import FolderTests as Folders
from windows_protected_folder_check import powershell

WEIGHTS = Path('image_gen/h3-image/diffusion_models')
STAND_IN = os.environ.get('STAND_IN') == '1' and os.name != 'nt'
NAMES = {'0': 'Disabled', '1': 'Enabled', '2': 'AuditMode'}


class Protection:
    """The real one for one folder; `works` is whether it stopped a file of our own there."""
    def __init__(self, folder):
        self.folder, self.undo = folder, []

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
        powershell("Set-MpPreference -EnableControlledFolderAccess Enabled; Add-MpPreference -ControlledFolderAccessProtectedFolders '%s'" % self.folder)
        return self

    def works(self, wait=60):
        import time
        end = time.monotonic() + wait
        while time.monotonic() < end:
            trial = self.folder / 'a file of the check'
            try:
                trial.write_bytes(b'x')
            except OSError as error:
                print('  a new file there:', type(error).__name__, 'errno', error.errno, 'winerror', getattr(error, 'winerror', None), flush=True)
                return True
            trial.unlink()
            time.sleep(2)
        return False

    def __exit__(self, *_):
        for step in reversed(self.undo):
            step()


@unittest.skipUnless(STAND_IN or os.name == 'nt' and os.environ.get('GITHUB_ACTIONS') == 'true', 'only on a throwaway Windows build machine')
class ProtectedTests(Folders):
    test_a_new_a_moved_and_an_emptied_model_folder = None       # they have a run of their own
    test_a_folder_that_cannot_be_made_is_named_on_the_card_and_in_the_line_of_the_report = None

    def said(self, installer):
        state = installer.state()
        said = failure_details.image_pack_failure(state['reason'], **{key: state.get(key) for key in ('write', 'stage', 'error')})
        print('  state', state['state'], 'reason', state['reason'], 'write', {k: v for k, v in (state.get('write') or {}).items() if k != 'path'},
              '\n  card', {key: value for key, value in said.items() if isinstance(value, str)}, flush=True)
        return state, ' '.join(value for value in said.values() if isinstance(value, str))

    def refused(self, root):
        with Protection(root) as protection:
            self.assertTrue(protection.works(), 'the protection does not work here')
            state, card = self.said(self.install(root))
        self.assertEqual((state['state'], state['reason']), ('failed', 'write_failed'))
        if not STAND_IN:
            self.assertIn('Controlled folder access', card)
        self.assertEqual(self.install(root).state()['state'], 'done')           # allowed now: it goes on to its end

    def test_no_folder_can_be_made_there(self):
        root = self.top / 'models' / 'vdn'
        root.mkdir(parents=True)
        self.refused(root)

    def test_the_folders_are_there_and_curl_may_not_write_its_file(self):
        root = self.top / 'models' / 'vdn'
        self.assertEqual(self.install(root).state()['state'], 'done')
        for path in (root / WEIGHTS).glob('*.safetensors'):
            path.unlink()
        self.refused(root)


del Folders
if __name__ == '__main__':
    unittest.main()
