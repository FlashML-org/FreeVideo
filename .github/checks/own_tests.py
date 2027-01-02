"""The source's own test files that only mean something on a real Windows, and are skipped everywhere else; and those of ALSO, which are to
hold on Windows too, where the source has what they are about.

    python own_tests.py <source> <folder with the test files>

They are put beside the source as its folder `tests`, which is where they look for it. A test that is skipped here counts as not passed,
except for the reasons and the cases named below: those are about the computer or about a release that is not at hand, not about what is checked."""
import contextlib
import os
from pathlib import Path
import shutil
import stat
import sys
import unittest
from unittest import mock

MAY_SKIP = ('The system accepts long paths, so the released importer works here.', 'Released source unavailable: ',
            'GetShortPathNameW ', 'FV parent has no distinct 8.3 spelling',
            'needs the engine environment')

# Cases about folders of Linux, about a folder of another person's, and those that stand in for what is real on Windows, by their names:
# a Windows case of the same file is not among them.
NOT_HERE = tuple('tests.test_beside_places.Disks.' + name for name in (
    'test_a_disk_this_person_cannot_write_to', 'test_a_deleted_folder_and_a_disk_that_is_gone_are_told_apart',
    'test_a_network_drive_that_does_not_answer_is_said_to_be_away')) + tuple('tests.test_windows_ssl.EveryProcess.' + name for name in (
    'test_a_process_that_imports_aiohttp_starts_with_an_unreadable_certificate', 'test_other_systems_do_not_load_it')) + (
        # The end of a process by a signal, and a shell that stands in for a curl without a network or one that is turned away.
        'tests.test_download_parts.SeveralConnections.test_killed_and_gone_on_with',
        'tests.test_download_parts.SeveralConnections.test_no_network_for_a_minute_keeps_the_parts_that_lie_ahead',
        'tests.test_download_parts.SeveralConnections.test_a_source_that_turns_several_connections_away_is_asked_over_one',
        'tests.test_download_parts.SeveralConnections.test_several_connections_are_back_after_a_file_began_without_a_network',
        # A folder that cannot be written is made there by the rights of Linux, and a link by a right that is not given on Windows.
        'tests.test_source_bytecode.FailureTests.test_a_read_only_folder_stays_as_it_is_and_opens',
        'tests.test_source_bytecode.RemoveTests.test_a_folder_that_leads_elsewhere_is_not_followed',
        'tests.test_source_bytecode.RemoveTests.test_files_that_cannot_be_deleted_count_as_none',
        'tests.test_model_shelf.Shelf.test_what_lies_behind_a_link_in_the_lora_folder_is_not_listed',
        'tests.test_stop_new_process.Stopping.test_elsewhere_a_new_process_is_asked_as_before',
        # A path of Linux that is written as one of the network.
        'tests.test_plugin_node_run.NodeRunTests.test_a_node_runs_where_freevideos_own_folders_read_as_network_paths')
# A test file, or one group of its cases, that is to run, and the file and the words in it by which a source has what it is about.
ALSO = (('test_card_room', 'card_room.py', ''), ('test_unreadable_local_files', 'compatibility.py', 'def set_aside('),
        ('test_windows_ssl.WindowsStore', '__init__.py', 'windows_ssl'), ('test_windows_ssl.EveryProcess', '__init__.py', 'windows_ssl'),
        ('test_beside_places', 'beside_places.py', ''), ('test_accel_packages', 'beside_places.py', ''),
        ('test_beside_download_cut', 'beside_places.py', ''), ('test_download_parts', 'download_parts.py', ''),
        ('test_engine_bytecode', 'engine_bytecode.py', ''), ('test_source_bytecode', 'source_bytecode.py', ''),
        ('test_model_shelf', 'model_shelf.py', 'def tidy_decoder('), ('test_stop_new_process', 'processes.py', 'NEW_SECONDS'),
        ('test_plugin_node_run', 'plugin_node_run.py', ''), ('test_video_part_start', 'video_part.py', ''),
        ('test_video_part_compiler', 'video_part.py', 'TRITON_CACHE_DIR'), ('test_video_part_orders', 'video_part.py', ''),
        # The memory of the card, shared by every model, and a model or a mirror address of the person's own: none of these needs a card.
        ('test_room', 'room/budget.py', ''), ('test_room_pace', 'room/pace.py', ''), ('test_held_budget', 'room/budget.py', ''),
        ('test_card_wait', 'card_wait.py', ''), ('test_download_mirror', 'download_mirror.py', ''),
        ('test_download_recovery', 'provider_resume.py', ''), ('test_download_limits', 'download_limits.py', ''),
        # Every quality level of every video model, with the kernels that PyTorch has on Windows.
        ('test_levels_windows_kernels', 'levels.py', ''),
        # The installation's own model deleted: a long path, a file that is open, folders of a person's own behind a junction.
        ('test_windows_own_model', 'own_model_removal.py', ''), ('test_package_model_removal', 'package_model_removal.py', ''))
# Single cases that only mean something on a real Windows, in files whose other cases run everywhere. In a run on another system such a file
# is green without them, so they are named here, each by itself; those of tests.test_windows that other jobs name are not repeated.
CASES = ('test_environment_aside.Aside.test_on_windows_with_a_python_of_the_environment_running', 'test_keep_awake.NativeTests',
         'test_pack_lease_wait.LeaseFileOpenTests.test_real_windows_file_open_without_sharing_is_busy',
         *('test_private_store.SafeRemoveTests.test_' + name for name in (
             'a_file_another_program_has_open_stays', 'case_variants_on_windows_name_the_same_files_and_nothing_else',
             'a_junction_as_a_whole_folder_of_ours_is_never_followed', 'junction_is_never_followed')),
         *('test_windows.WindowsNativeTests.test_' + name for name in (
             'private_stdin_lets_numpy_load_while_a_thread_waits_for_the_next_request',
             'frozen_job_gate_delivers_short_input_before_eof_and_can_exit_with_stdin_open',
             'frozen_job_gate_preserves_stdin_eof_output_and_worker_exit_code',
             'gui_launched_workers_and_their_helpers_never_show_console_windows',
             'real_memory_and_atomic_reports_in_unicode_directory',
             'missing_private_working_set_stops_instead_of_falling_back',
             'runtime_lease_is_inherited_and_child_cannot_unlock_parent',
             'wrong_inherited_lease_is_rejected',
             'job_kills_grandchild_even_if_it_starts_new_process_group',
             'frozen_launcher_starts_the_worker_itself_inside_its_job',
             'controller_death_closes_job_and_stops_worker',
             'timeout_leaves_failure_log_and_stops_children',
             'diagnostics_works_after_failed_install_and_excludes_junctions')))
# Folders that a test file has to have made as junctions, by their names: cases inside one test do not show in what unittest prints.
JUNCTIONS = {'tests.test_model_shelf': {'h3-base', 'vae'}}

# These two take two thirds of the time: they have a machine of their own (the cases limited-slow and long-slow).
SLOW = ('tests.test_unreadable_local_files', 'tests.test_beside_download_cut')


def has(source, name, words=''):
    path = source / 'freevideo_engine' / name
    return path.is_file() and words in path.read_text(encoding='utf-8')


@contextlib.contextmanager
def junctions():
    """The names of the folders that are really junctions once they are made."""
    made = set()
    try:
        import _winapi
    except ImportError:         # no Windows: none is made
        yield made
        return
    real = _winapi.CreateJunction

    def create(source, link):
        real(source, link)
        if getattr(os.lstat(link), 'st_reparse_tag', 0) == stat.IO_REPARSE_TAG_MOUNT_POINT:
            made.add(os.path.basename(link))
    with mock.patch.object(_winapi, 'CreateJunction', create):
        yield made


def main():
    source, files = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    tests = source / 'tests'
    tests.mkdir(exist_ok=True)
    for path in files.glob('*.py'):
        shutil.copyfile(path, tests / path.name)
    sys.path.insert(0, str(source))
    modules = sorted('tests.' + path.stem for path in files.glob('test_*_windows.py'))
    bad = []
    wanted = 6 + has(source, 'disk_space.py', 'def away(') + has(source, 'beside_places.py') + has(source, 'model_guidance.py', 'def export_download_list(')      # with the cases of a drive that is taken away, of models saved on another disk, and of who may read a list of downloads
    if len(modules) != wanted:
        bad.append('%d test files were expected, here are %d' % (wanted, len(modules)))
    # One that is not there cannot be loaded, which is red.
    modules += ['tests.' + name for name, file, words in ALSO if has(source, file, words)] + ['tests.' + name for name in CASES]
    gone = [name for name in SLOW if name not in modules]
    if gone:
        bad.append('not here any more: ' + ', '.join(gone))
    slow = os.environ.get('CASE', '').endswith('-slow')
    modules = [name for name in modules if (name in SLOW) == slow]
    print('%d files here, the other%s elsewhere' % (len(modules), 's' if slow else ' %d' % len(SLOW)), flush=True)
    for name in modules:
        with junctions() as made:
            result = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromName(name))
        ran = result.testsRun - len(result.skipped)
        wrong = [str(test) for test, _ in (*result.failures, *result.errors)] + [str(test) for test in result.unexpectedSuccesses]
        unread = ['%s: %s' % row for row in result.skipped if not str(row[1]).startswith(MAY_SKIP) and row[0].id() not in NOT_HERE]
        print('FILE %s ran %d, skipped %d, red %d' % (name, ran, len(result.skipped), len(wrong)), flush=True)
        bad += [name + ' red: ' + row for row in wrong] + [name + ' skipped: ' + row for row in unread]
        if name in JUNCTIONS:
            print('JUNCTIONS %s made %s' % (name, ', '.join(sorted(made)) or 'none'), flush=True)
            bad += ['%s: no junction %s was made' % (name, each) for each in sorted(JUNCTIONS[name] - made)]
        if ran <= 0:
            bad.append(name + ': nothing ran')
    for row in bad:
        print('BAD', row)
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
