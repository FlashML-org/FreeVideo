import ctypes
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

from freevideo_engine.model_guidance import export_download_list

SE_DACL_AUTO_INHERITED = 0x0400
SE_DACL_PROTECTED = 0x1000
INHERITED_ACE = 0x10


def acl_problems(control, aces, parent_control, usual_aces):
    """What is wrong with an exported file's DACL. aces are its entries' bytes; usual_aces those of a folder or file made the
    usual way (mkdir, write_text) in the same place. It must not be protected, its auto-inherited mark must be the folder's
    own, and its entries must be exactly the usual ones. Windows marks a new file auto-inherited, and its entries inherited,
    only when its folder is marked so, which differs between folders (a user's folder usually is; a second drive, or a folder
    a tool made with its own entries, often is not): only then must every entry carry INHERITED_ACE."""
    problems = []
    if control & SE_DACL_PROTECTED:
        problems.append('SE_DACL_PROTECTED must be clear')
    if (control & SE_DACL_AUTO_INHERITED) != (parent_control & SE_DACL_AUTO_INHERITED):
        problems.append('SE_DACL_AUTO_INHERITED must match the folder the list was exported to')
    if not aces:
        problems.append('The exported file needs a DACL with entries')
    if list(aces) != list(usual_aces):
        problems.append('The entries must be those of one made the usual way in the same folder')
    if parent_control & SE_DACL_AUTO_INHERITED:
        problems += ['ACE %d must carry INHERITED_ACE' % index for index, ace in enumerate(aces) if not ace[1] & INHERITED_ACE]
    return problems


def ace(flags, mask=0x001F01FF, sid=b'\x01\x01\x00\x00\x00\x00\x00\x05\x12\x00\x00\x00'):
    """An access-allowed entry's bytes (type, flags, size, mask, SID), for the rule tests."""
    body = mask.to_bytes(4, 'little') + sid
    return bytes([0, flags]) + (4 + len(body)).to_bytes(2, 'little') + body


def describe_level(path, control=None, ace_flags=None, error=None):
    """One line of the folder chain a failure prints: the DACL's protected and auto-inherited marks and each entry's flags."""
    if error is not None:
        return '%s: unreadable (%s)' % (path, error)
    marks = ','.join(name for bit, name in ((SE_DACL_PROTECTED, 'P'), (SE_DACL_AUTO_INHERITED, 'AI')) if control & bit) or '-'
    return '%s: control=0x%04x [%s] aces=[%s]' % (path, control, marks, ' '.join('0x%02x' % flags for flags in ace_flags))


def masked(text, home, user):
    """The line without the account: the home folder as %USERPROFILE%, then the user name as <user> (Windows paths ignore case)."""
    if home:
        text = re.sub(re.escape(home), lambda _: '%USERPROFILE%', text, flags=re.I)
    if user:
        text = re.sub(re.escape(user), lambda _: '<user>', text, flags=re.I)
    return text


def chain(path, read, home=None, user=None):
    """describe_level for the path and every folder above it, up to the drive root; read(path) gives (control, ace_flags).
    Each line is masked: a default TEMP lies under the user's own folder."""
    home = str(Path.home()) if home is None else home
    user = os.environ.get('USERNAME', '') if user is None else user
    lines = []
    for level in [Path(path)] + list(Path(path).parents):
        try:
            line = describe_level(level, *read(level))
        except OSError as error:
            line = describe_level(level, error=error)
        lines.append(masked(line, home, user))
    return lines


class AclRuleTests(unittest.TestCase):
    """The rule on made-up descriptors, so it is checked on every machine."""

    def test_a_file_that_takes_its_folders_dacl_passes_with_or_without_the_auto_inherited_mark(self):
        inherited = [ace(INHERITED_ACE), ace(INHERITED_ACE | 0x03)]
        self.assertEqual(acl_problems(SE_DACL_AUTO_INHERITED, inherited, SE_DACL_AUTO_INHERITED, inherited), [])
        self.assertEqual(acl_problems(0, inherited, 0, inherited), [])
        # A folder that is not auto-inherited (as on a second drive): the usual entries there are not marked inherited either.
        explicit = [ace(0x00), ace(0x0b), ace(0x00, mask=0x001200A9), ace(0x0b, mask=0x001200A9)]
        self.assertEqual(acl_problems(0x8004, explicit, 0x8004, explicit), [])

    def test_a_mark_that_differs_from_the_folder_fails_either_way(self):
        entries = [ace(INHERITED_ACE)]
        self.assertEqual(acl_problems(0, entries, SE_DACL_AUTO_INHERITED, entries),
                         ['SE_DACL_AUTO_INHERITED must match the folder the list was exported to'])
        self.assertEqual(acl_problems(SE_DACL_AUTO_INHERITED, entries, 0, entries),
                         ['SE_DACL_AUTO_INHERITED must match the folder the list was exported to'])

    def test_a_protected_or_explicit_dacl_fails(self):
        entries = [ace(INHERITED_ACE)]
        self.assertIn('SE_DACL_PROTECTED must be clear',
                      acl_problems(SE_DACL_PROTECTED | SE_DACL_AUTO_INHERITED, entries, SE_DACL_AUTO_INHERITED, entries))
        explicit = [ace(INHERITED_ACE), ace(0)]
        self.assertEqual(acl_problems(SE_DACL_AUTO_INHERITED, explicit, SE_DACL_AUTO_INHERITED, explicit), ['ACE 1 must carry INHERITED_ACE'])
        self.assertEqual(acl_problems(0, [], 0, []), ['The exported file needs a DACL with entries'])

    def test_entries_other_than_the_usual_ones_fail_even_where_nothing_is_inherited(self):
        usual = [ace(0x00), ace(0x0b)]
        changed = 'The entries must be those of one made the usual way in the same folder'
        for name, entries in (('only the owner', [ace(0x00)]), ('one more', usual + [ace(0x00, mask=0x10000000)]),
                              ('another right', [ace(0x00, mask=0x001200A9), ace(0x0b)]),
                              ('another account', [ace(0x00, sid=b'\x01\x01\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00'), ace(0x0b)]),
                              ('the same, in another order', [ace(0x0b), ace(0x00)])):
            with self.subTest(name=name):
                self.assertEqual(acl_problems(0x8004, entries, 0x8004, usual), [changed])

    def test_a_failure_describes_every_folder_up_to_the_root(self):
        def read(path):
            if path.name == 'locked':
                raise PermissionError('denied')
            return (SE_DACL_AUTO_INHERITED, [INHERITED_ACE, 0x03]) if path.name == 'list' else (SE_DACL_PROTECTED, [])
        lines = chain(Path('/', 'locked', 'list'), read, home='', user='')
        self.assertEqual(lines, ['%s: control=0x0400 [AI] aces=[0x10 0x03]' % Path('/', 'locked', 'list'),
                                 '%s: unreadable (denied)' % Path('/', 'locked'), '%s: control=0x1000 [P] aces=[]' % Path('/')])

    def test_the_description_names_no_account(self):
        home = str(Path('/', 'Users', 'Fixture.Person'))
        def read(path):
            if path.name == 'Temp':
                raise PermissionError('denied to FIXTURE.PERSON: %s' % path)
            return (0, [INHERITED_ACE])
        text = '\n'.join(chain(Path(home.upper(), 'AppData', 'Local', 'Temp', 'list'), read, home=home, user='fixture.person'))
        self.assertNotIn('fixture.person', text.lower())
        self.assertIn('%s: control=0x0000 [-] aces=[0x10]' % Path('%USERPROFILE%', 'AppData', 'Local', 'Temp', 'list'), text)
        self.assertIn('%s: unreadable (denied to <user>: %s)' % ((Path('%USERPROFILE%', 'AppData', 'Local', 'Temp'),) * 2), text)
        self.assertIn('%s: control=0x0000 [-] aces=[0x10]' % Path('/', 'USERS'), text)


def dacl(path):
    """(control flags, each ACE's flags) of a file or folder's DACL."""
    control, entries = dacl_entries(path)
    return control, [entry[1] for entry in entries]


def dacl_entries(path):
    """(control flags, each ACE's bytes) of a file or folder's DACL, read with GetFileSecurityW."""
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    advapi.GetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    advapi.GetFileSecurityW.restype = wintypes.BOOL
    advapi.GetSecurityDescriptorControl.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.WORD), ctypes.POINTER(wintypes.DWORD)]
    advapi.GetSecurityDescriptorControl.restype = wintypes.BOOL
    advapi.GetSecurityDescriptorDacl.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.BOOL), ctypes.POINTER(wintypes.LPVOID),
                                                 ctypes.POINTER(wintypes.BOOL)]
    advapi.GetSecurityDescriptorDacl.restype = wintypes.BOOL
    advapi.GetAce.argtypes = [wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID)]
    advapi.GetAce.restype = wintypes.BOOL

    class ACL(ctypes.Structure):
        _fields_ = [('revision', wintypes.BYTE), ('reserved', wintypes.BYTE), ('size', wintypes.WORD), ('count', wintypes.WORD),
                    ('reserved2', wintypes.WORD)]

    size = wintypes.DWORD()
    if advapi.GetFileSecurityW(str(path), 4, None, 0, ctypes.byref(size)) or ctypes.get_last_error() != 122:  # ERROR_INSUFFICIENT_BUFFER
        raise OSError('GetFileSecurityW did not ask for a buffer: %s' % path)
    descriptor = ctypes.create_string_buffer(size.value)
    if not advapi.GetFileSecurityW(str(path), 4, descriptor, size, ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    control, revision = wintypes.WORD(), wintypes.DWORD()
    if not advapi.GetSecurityDescriptorControl(descriptor, ctypes.byref(control), ctypes.byref(revision)):
        raise ctypes.WinError(ctypes.get_last_error())
    present, defaulted, acl = wintypes.BOOL(), wintypes.BOOL(), wintypes.LPVOID()
    if not advapi.GetSecurityDescriptorDacl(descriptor, ctypes.byref(present), ctypes.byref(acl), ctypes.byref(defaulted)):
        raise ctypes.WinError(ctypes.get_last_error())
    entries = []
    if present.value and acl.value:
        for index in range(ctypes.cast(acl, ctypes.POINTER(ACL)).contents.count):
            entry = wintypes.LPVOID()
            if not advapi.GetAce(acl, index, ctypes.byref(entry)):
                raise ctypes.WinError(ctypes.get_last_error())
            size = int.from_bytes(ctypes.string_at(entry.value + 2, 2), 'little')
            entries.append(ctypes.string_at(entry.value, size))
    return control.value, entries


@unittest.skipUnless(os.name == 'nt', 'Windows security descriptors require a Windows host')
class WindowsDownloadListTests(unittest.TestCase):
    def setUp(self):
        # export_lock keeps its lock file in the temporary directory and never removes it (by design). The test gives
        # it a directory of its own, removed after the test, so a run leaves nothing in the user's TEMP.
        locks = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch('freevideo_engine.model_guidance.tempfile.gettempdir', return_value=locks))

    def test_export_acl_is_unprotected_and_has_inherited_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory) / 'chosen folder'
            parent.mkdir()
            target = Path(export_download_list(dict(download_files=[]), parent))
            # A folder and a file made the usual way in the same place: what Windows gives anything new there.
            usual = parent / 'usual folder'
            usual.mkdir()
            (usual / 'usual.txt').write_text('x', encoding='utf-8')
            parent_control = dacl(parent)[0]
            problems = []
            for made, usual_one, folder_control in ((target, usual, parent_control),
                                                    (target / 'README.txt', usual / 'usual.txt', dacl(target)[0])):
                control, entries = dacl_entries(made)
                problems += ['%s: %s' % (made.name, problem)
                             for problem in acl_problems(control, entries, folder_control, dacl_entries(usual_one)[1])]
            # On a failure, every folder above it too: whether the marks come from the chain the list was exported into.
            self.assertEqual(problems, [], '\n'.join([''] + chain(target / 'README.txt', dacl)) if problems else None)
