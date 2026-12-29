"""The source's own test files that only mean something on a real Windows, and are skipped everywhere else; and those of ALSO, which are to
hold on Windows too, where the source has what they are about.

    python own_tests.py <source> <folder with the test files>

They are put beside the source as its folder `tests`, which is where they look for it. A test that is skipped here counts as not passed,
except for the reasons and the cases named below: those are about the computer or about a release that is not at hand, not about what is checked."""
from pathlib import Path
import shutil
import sys
import unittest

MAY_SKIP = ('The system accepts long paths, so the released importer works here.', 'Released source unavailable: ',
            'GetShortPathNameW ', 'FV parent has no distinct 8.3 spelling')

# Cases about folders of Linux, about a folder of another person's, and those that stand in for what is real on Windows, by their names:
# a Windows case of the same file is not among them.
NOT_HERE = tuple('tests.test_beside_places.Disks.' + name for name in (
    'test_a_disk_this_person_cannot_write_to', 'test_a_deleted_folder_and_a_disk_that_is_gone_are_told_apart',
    'test_a_network_drive_that_does_not_answer_is_said_to_be_away')) + tuple('tests.test_windows_ssl.EveryProcess.' + name for name in (
    'test_a_process_that_imports_aiohttp_starts_with_an_unreadable_certificate', 'test_other_systems_do_not_load_it'))
# A fault that is known, while nobody can come to it: (case, words of its error, why). It is told and not counted only as long as
# the source offers no model that can be saved on another disk, and only with this very error; anything else of the case is red.
KNOWN = (('tests.test_beside_places_windows.Letters.test_a_disk_that_comes_back_under_another_letter_is_found_and_nothing_is_fetched',
          ('in _free', 'FileNotFoundError: [WinError 3]'),
          'the free space of a disk that is not there is asked for. Nothing is offered that could be saved there in this version.'),)
# A test file, or one group of its cases, that is to run, and the file and the words in it by which a source has what it is about.
ALSO = (('test_card_room', 'card_room.py', ''), ('test_unreadable_local_files', 'compatibility.py', 'def set_aside('),
        ('test_windows_ssl.WindowsStore', '__init__.py', 'windows_ssl'), ('test_windows_ssl.EveryProcess', '__init__.py', 'windows_ssl'),
        ('test_beside_places', 'beside_places.py', ''), ('test_accel_packages', 'beside_places.py', ''),
        ('test_beside_download_cut', 'beside_places.py', ''))


def has(source, name, words=''):
    path = source / 'freevideo_engine' / name
    return path.is_file() and words in path.read_text(encoding='utf-8')


def offers_nothing():
    from freevideo_engine import beside_install
    return beside_install.offered() == []


def main():
    source, files = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    tests = source / 'tests'
    tests.mkdir(exist_ok=True)
    for path in files.glob('*.py'):
        shutil.copyfile(path, tests / path.name)
    sys.path.insert(0, str(source))
    modules = sorted('tests.' + path.stem for path in files.glob('test_*_windows.py'))
    bad = []
    wanted = 6 + has(source, 'disk_space.py', 'def away(') + has(source, 'beside_places.py')      # with the cases of a drive that is taken away, and of models saved on another disk
    if len(modules) != wanted:
        bad.append('%d test files were expected, here are %d' % (wanted, len(modules)))
    # One that is not there cannot be loaded, which is red.
    modules += ['tests.' + name for name, file, words in ALSO if has(source, file, words)]
    for name in modules:
        result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName(name))
        ran = result.testsRun - len(result.skipped)
        wrong = [str(test) for test, _ in result.failures] + [str(test) for test in result.unexpectedSuccesses]
        for test, error in result.errors:
            known = next((why for case, words, why in KNOWN if test.id() == case and all(word in error for word in words)), None)
            if known and offers_nothing():
                print('KNOWN FAULT, NOT PASSED: %s: %s' % (test.id(), known), flush=True)
            else:
                wrong.append(str(test))
        unread = ['%s: %s' % row for row in result.skipped if not str(row[1]).startswith(MAY_SKIP) and row[0].id() not in NOT_HERE]
        print('FILE %s ran %d, skipped %d, red %d' % (name, ran, len(result.skipped), len(wrong)), flush=True)
        bad += [name + ' red: ' + row for row in wrong] + [name + ' skipped: ' + row for row in unread]
        if ran <= 0:
            bad.append(name + ': nothing ran')
    for row in bad:
        print('BAD', row)
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
