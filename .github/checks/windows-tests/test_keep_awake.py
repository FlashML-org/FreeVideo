"""The computer stays awake while there is work: when the hold is taken, kept, given back, and what the page is told."""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import keep_awake, sleep_guard, windows_power


def until(ready, seconds=10):
    end = time.monotonic() + seconds
    while not ready() and time.monotonic() < end:
        time.sleep(.005)
    return ready()


class Hold:
    method, refused = 'test', None

    def __init__(self, log):
        self.log, self.living, self.thread = log, True, threading.get_ident()
        log.append('held')

    def alive(self):
        return self.living

    def release(self):
        self.log.append('released' if threading.get_ident() == self.thread else 'released on another thread')


class KeeperTests(unittest.TestCase):
    def setUp(self):
        self.log, self.holds, self.now, self.on = [], [], 100., True

        def take():
            self.holds.append(Hold(self.log))
            return self.holds[-1]
        self.keeper = keep_awake.Keeper(take, lambda root: self.on, clock=lambda: self.now, poll=60)

    def look(self):
        self.keeper.look_again(wait=True)

    def test_held_while_there_is_work_and_given_back_at_once_after_it(self):
        with self.keeper.work('video') as held:
            self.assertTrue(held)
            self.assertEqual(self.keeper.reasons(), ['video'])
            with self.keeper.work('export') as also:
                self.assertTrue(also)
            self.assertEqual(self.log, ['held'])
        self.assertEqual(self.log, ['held', 'released'])
        for _ in range(100):
            if self.keeper._thread is None:
                break
            time.sleep(.01)
        self.assertIsNone(self.keeper._thread)   # nothing left behind in a process that is done
        with self.keeper.work('video') as held:
            self.assertTrue(held)

    def test_given_back_after_an_error(self):
        with self.assertRaises(RuntimeError), self.keeper.work('video'):
            raise RuntimeError('the worker failed')
        self.assertEqual(self.log, ['held', 'released'])

    def test_the_service_holds_through_the_gap_between_two_of_the_queue(self):
        queue = [True]
        self.keeper.probe('queue', lambda: queue[0])
        self.look()
        self.assertTrue(self.keeper.held)
        queue[0] = False
        self.now += 10
        self.look()
        self.assertTrue(self.keeper.held)
        queue[0] = True
        self.look()
        queue[0] = False
        self.now += keep_awake.LINGER_SECONDS + 1
        self.look()
        self.assertEqual(self.log, ['held', 'released'])

    def test_a_check_that_fails_counts_as_no_work(self):
        self.keeper.probe('queue', Mock(side_effect=OSError))
        self.look()
        self.assertEqual(self.log, [])

    def test_the_setting_applies_to_work_under_way(self):
        with self.keeper.work('video'):
            self.on = False
            self.look()
            self.assertEqual(self.log, ['held', 'released'])
            self.on = True
            self.look()
            self.assertEqual(self.log, ['held', 'released', 'held'])

    def test_a_hold_that_ended_is_taken_again(self):
        with self.keeper.work('video'):
            self.holds[0].living = False
            self.look()
            self.assertEqual(len(self.holds), 2)

    def test_a_refusal_never_stops_the_work_and_is_said_once(self):
        take = Mock(side_effect=OSError('refused'))
        keeper = keep_awake.Keeper(take, lambda root: True, clock=lambda: self.now, poll=60)
        with self.assertLogs(keep_awake._LOG, 'WARNING') as logs, keeper.work('video') as held:
            self.assertFalse(held)
            self.assertEqual(keeper.status(), dict(held=False, method=None, error='OSError: refused'))
            keeper.look_again(wait=True)
            self.assertEqual(take.call_count, 1)
            self.now += keep_awake.RETRY_SECONDS + 1
            keeper.look_again(wait=True)
            self.assertEqual(take.call_count, 2)
        self.assertEqual(len(logs.output), 1)

    def test_awake_for_starts_the_work_at_once_and_holds_until_it_ends(self):
        begun, seen = threading.Event(), []
        take = self.keeper.take

        def slow():
            # The system takes its time (a helper that is watched for a moment): the work has begun by then.
            seen.append(('begun before the hold', begun.wait(10)))
            return take()

        def export(value):
            begun.set()
            seen.append((value, until(lambda: self.keeper.held)))
            time.sleep(.1)
            seen.append(('released before the end', 'released' in self.log))
        self.keeper.take = slow
        with patch.object(keep_awake, 'work', self.keeper.work):
            started = time.monotonic()
            thread = threading.Thread(target=keep_awake.awake_for('export', export), args=(3,))
            thread.start()
            thread.join(10)
        self.assertLess(time.monotonic() - started, keep_awake.SETTLE_SECONDS)
        self.assertTrue(until(lambda: 'released' in self.log))
        self.assertEqual(seen, [('begun before the hold', True), (3, True), ('released before the end', False)])
        self.assertEqual(self.log, ['held', 'released'])


class SettingTests(unittest.TestCase):
    def test_on_by_default_and_kept_when_chosen(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.assertTrue(keep_awake.enabled(root))
        with patch.object(keep_awake.KEEPER, 'look_again') as look:
            self.assertEqual(keep_awake.choose(root, False), dict(enabled=False))
        look.assert_called_once()
        self.assertFalse(keep_awake.enabled(root))
        for text in ('', '[]', '{"enabled": 3}'):
            (root / keep_awake.FILE).write_text(text)
            self.assertTrue(keep_awake.enabled(root))
        with self.assertRaises(ValueError):
            keep_awake.choose(root, 'no')

    def test_what_the_page_is_told(self):
        with patch.object(sleep_guard, 'power', return_value=dict(battery=True, percent=19, may_sleep=True, sleep_after=600)), \
                patch.object(sleep_guard, 'supported', return_value=True), tempfile.TemporaryDirectory() as root:
            self.assertEqual(keep_awake.reading(root), dict(supported=True, enabled=True, held=False, battery=True, percent=19,
                                                            may_sleep=True, sleep_after=600))


class ServiceTests(unittest.TestCase):
    def test_the_page_service_watches_its_queue_its_parts_and_the_engine_install(self):
        from freevideo_engine import comfy_chain
        from freevideo_engine.monitoring import save
        from freevideo_engine.tasks.activity import ACTIVITY
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        keeper = keep_awake.Keeper(lambda: Hold([]), lambda root: True, poll=60)
        runner = Mock(**{'working.return_value': False})
        with patch.object(keep_awake, 'KEEPER', keeper), patch.object(comfy_chain, 'RUNNER', runner):
            server = types.SimpleNamespace(_freevideo_agent=Mock(**{'moving.return_value': False}))
            keep_awake.watch(server, root)
            self.assertEqual(keeper.reasons(), [])
            with ACTIVITY.using('audio', yields=True):
                self.assertEqual(keeper.reasons(), ['gpu'])
            server._freevideo_agent.moving.return_value = True
            self.assertEqual(keeper.reasons(), ['queue'])
            server._freevideo_agent.moving.return_value = False
            runner.working.return_value = True
            self.assertEqual(keeper.reasons(), ['parts'])
            runner.working.return_value = False
            (root / 'launcher').mkdir()
            save(root / 'launcher/engine-install.json', dict(state='installing', pid=os.getpid()))
            self.assertEqual(keeper.reasons(), ['engine-install'])
            keeper._probes.clear()
            keeper.look_again()

    def test_what_the_queue_counts_as_moving(self):
        from freevideo_engine.agent.jobs import Jobs
        jobs = Jobs.__new__(Jobs)
        jobs.holds = True
        for expected, paused, *rows in (
                (False, False), (False, False, dict(status='succeeded')),
                (True, False, dict(status='waiting')), (True, True, dict(status='running')), (False, True, dict(status='waiting')),
                (False, False, dict(status='waiting', held=True)), (False, False, dict(status='waiting', waiting_for=['model'])),
                (True, False, dict(status='running'), dict(status='waiting', depends_on=['0'])),
                (False, False, dict(status='waiting', held=True), dict(status='waiting', depends_on=['0'])),
                (True, False, dict(status='succeeded'), dict(status='waiting', depends_on=['0']))):
            with self.subTest(rows=rows, paused=paused):
                jobs.paused, jobs.jobs = paused, {str(index): row for index, row in enumerate(rows)}
                self.assertEqual(jobs.moving(), expected)

    def test_an_offline_import_follows_the_installations_own_setting(self):
        from freevideo_engine import offline_packages
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / 'engine').mkdir()
        with patch.object(keep_awake, 'KEEPER', keep_awake.Keeper(lambda: Hold([]), poll=60)) as keeper, \
                patch.object(keep_awake, 'work', keeper.work):
            held = []
            for on in (True, False):
                keep_awake.choose(root / 'engine', on)
                offline_packages.Importer()._work(lambda: held.append(keeper.held), root)
            self.assertEqual(held, [True, False])

    def test_the_downloader_holds_for_each_download(self):
        from freevideo_engine import model_downloader
        order = []
        store = Mock(folder=Path(self.enterContext(tempfile.TemporaryDirectory())), **{'claim.side_effect': ['a', None, None]})
        with patch.object(model_downloader, 'work') as work, patch.object(model_downloader, 'run_one', lambda *a: order.append(a[1])):
            model_downloader.serve(store, idle=0, sleep=lambda s: None)
        work.assert_called_once_with('download')
        self.assertEqual(order, ['a'])


class WindowsCallTests(unittest.TestCase):
    """The order of the Windows calls; that Windows lists the request is checked on Windows (NativeTests)."""
    def library(self, **values):
        lib = types.SimpleNamespace(PowerCreateRequest=Mock(return_value=77), PowerSetRequest=Mock(return_value=1),
                                    PowerClearRequest=Mock(return_value=1), CloseHandle=Mock(return_value=1),
                                    SetThreadExecutionState=Mock(return_value=0x80000000))
        for name, value in values.items():
            getattr(lib, name).return_value = value
        self.enterContext(patch.object(windows_power.C, 'WinDLL', return_value=lib, create=True))
        self.enterContext(patch.object(windows_power.C, 'get_last_error', return_value=5, create=True))
        return lib

    def test_a_power_request_is_made_and_cleared(self):
        lib = self.library()
        hold = windows_power.hold('why')
        self.assertEqual((hold.method, hold.refused, hold.alive()), ('power-request', None, True))
        self.assertEqual([call.args for call in lib.PowerSetRequest.call_args_list], [(77, 1), (77, 3)])
        self.assertEqual(lib.PowerCreateRequest.call_args.args[0]._obj.text, 'why')
        hold.release()
        hold.release()
        self.assertEqual([call.args for call in lib.PowerClearRequest.call_args_list], [(77, 1), (77, 3)])
        lib.CloseHandle.assert_called_once_with(77)
        lib.SetThreadExecutionState.assert_not_called()

    def test_the_older_call_when_windows_refuses_the_request(self):
        for values in (dict(PowerCreateRequest=ctypes.c_void_p(-1).value), dict(PowerSetRequest=0)):
            with self.subTest(values=values):
                lib = self.library(**values)
                hold = windows_power.hold('why')
                self.assertEqual((hold.method, hold.refused), ('execution-state', 5))
                hold.release()
                self.assertEqual([call.args[0] for call in lib.SetThreadExecutionState.call_args_list], [0x80000001, 0x80000000])

    def test_neither_is_an_error(self):
        self.library(PowerSetRequest=0, SetThreadExecutionState=0)
        with self.assertRaisesRegex(OSError, 'power request error 5'):
            windows_power.hold('why')

    def test_structure_sizes_are_those_of_windows(self):
        self.assertEqual(ctypes.sizeof(windows_power.Reason), 32)
        self.assertEqual(ctypes.sizeof(windows_power.Status), 12)
        self.assertEqual(ctypes.sizeof(windows_power.Guid), 16)


class PowerTests(unittest.TestCase):
    def power(self, platform, **patches):
        with patch.object(sleep_guard, '_power', (None, None)), patch.object(sleep_guard.sys, 'platform', platform):
            return sleep_guard.power()

    def test_windows(self):
        for battery, standby, expected in (((True, 57), True, (True, 57, True, 300)), ((True, 57), None, (True, 57, False, 300)),
                                           ((False, 90), True, (False, 90, False, None)), ((True, None), True, (True, None, False, None)),
                                           ((None, None), True, (None, None, False, None))):
            with self.subTest(battery=battery, standby=standby), patch.object(windows_power, 'battery', return_value=battery), \
                    patch.object(windows_power, 'modern_standby', return_value=standby), \
                    patch.object(windows_power, 'sleep_after_on_battery', return_value=300):
                self.assertEqual(tuple(self.power('win32').values()), expected)

    def test_a_computer_set_never_to_sleep_does_not(self):
        for seconds, may in ((0, False), (None, True), (300, True)):
            with self.subTest(seconds=seconds), patch.object(windows_power, 'battery', return_value=(True, 57)), \
                    patch.object(windows_power, 'modern_standby', return_value=True), \
                    patch.object(windows_power, 'sleep_after_on_battery', return_value=seconds):
                self.assertEqual(tuple(self.power('win32').values()), (True, 57, may, seconds))

    def test_mac(self):
        for text, expected in (("Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t18%; discharging; 1:02 remaining", (True, 18)),
                               ("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged", (False, 100)),
                               ("Now drawing from 'AC Power'\n", (False, None))):
            with patch.object(sleep_guard.subprocess, 'run', return_value=Mock(stdout=text)):
                self.assertEqual(tuple(self.power('darwin').values()), (*expected, False, None))

    def test_linux_reads_the_computers_battery_not_a_mouses(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name, files in (('hid', dict(type='Battery', scope='Device', capacity='5')), ('BAT0', dict(type='Battery', capacity='64')),
                            ('AC', dict(type='Mains', online='0'))):
            (folder / name).mkdir()
            for file, text in files.items():
                (folder / name / file).write_text(text + '\n')
        real = Path
        with patch.object(sleep_guard, 'Path', lambda path: folder if path == '/sys/class/power_supply' else real(path)):
            self.assertEqual(tuple(self.power('linux').values()), (True, 64, False, None))

    def test_unreadable_is_not_known(self):
        with patch.object(sleep_guard.subprocess, 'run', side_effect=OSError):
            self.assertEqual(tuple(self.power('darwin').values()), (None, None, False, None))


@unittest.skipUnless(os.name == 'nt', 'Windows itself')
class NativeTests(unittest.TestCase):
    def test_windows_lists_the_request_while_there_is_work(self):
        def requests():
            return subprocess.run(['powercfg', '/requests'], capture_output=True, text=True, errors='replace').stdout
        keeper = keep_awake.Keeper(wanted=lambda root: True)
        with keeper.work('video') as held:
            self.assertTrue(held)
            self.assertEqual(keeper.status(), dict(held=True, method='power-request', error=None))
            self.assertIn(sleep_guard.WHY, requests())
        self.assertNotIn(sleep_guard.WHY, requests())

    def test_the_readings_are_of_known_kinds(self):
        self.assertIn(windows_power.modern_standby(), (True, False))
        seconds = windows_power.sleep_after_on_battery()
        self.assertTrue(seconds is None or seconds >= 0)
        self.assertIn(windows_power.battery()[0], (True, False))


if __name__ == '__main__':
    unittest.main()
