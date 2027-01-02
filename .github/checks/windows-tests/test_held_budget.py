"""The video memory Windows really leaves while other programs hold the card, without a card."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from freevideo_engine import group_trial, held_budget
from freevideo_engine.adaptive import execute_attempts
from freevideo_engine.gpu_budget import LiveGPUBudget, configure

G = 2**30
M = 2**20
FIRST, LEFT, NATIVE = int(7.47 * G), int(2.75 * G), int(.27 * G)
TOTAL = int(7.96 * G)


class OutOfMemory(RuntimeError):
    pass


class Clock:
    now = 0.

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Card:
    """A card, what Windows says of it, and the allocator's own counters."""
    def __init__(self, budget=FIRST, own=0, others=int(6 * G), total=TOTAL):
        self.budget, self.own, self.others, self.total = budget, own, others, total
        self.fractions = []
        cuda = self.cuda = Mock()
        cuda.OutOfMemoryError = OutOfMemory
        cuda.get_device_properties.return_value.total_memory = total
        cuda.mem_get_info.side_effect = lambda: (total - self.own, total)
        cuda.memory_reserved.side_effect = cuda.memory_allocated.side_effect = lambda: self.own
        cuda.set_per_process_memory_fraction.side_effect = self.fractions.append

    def sample(self):
        """AdapterMemory and DeviceMemory at once."""
        usage = self.own + NATIVE if self.own else 0
        return dict(local=dict(budget_bytes=self.budget, usage_bytes=usage),
                    total_bytes=self.total, used_bytes=min(self.total, self.others + usage))

    def close(self):
        pass

    def configure(self, held=None, budget=int(7 * G), reserve=G // 4):
        with patch('freevideo_engine.room.windows.AdapterMemory', return_value=self), \
             patch('freevideo_engine.monitoring.DeviceMemory', return_value=self), \
             patch('freevideo_engine.gpu_budget.device_properties', return_value=Mock(total_memory=self.total)):
            return configure(self, budget, reserve_bytes=reserve, system='Windows', **({'held': held} if held else {}))

    def live(self, report, clock, **options):
        return LiveGPUBudget(self, report, int(7 * G), G // 4, reader_factory=lambda: self, device_factory=lambda: self,
                             clock=clock, sleep=clock.sleep, **options)


def measured(**fields):
    return dict(dict(budget_bytes=LEFT, first_budget_bytes=FIRST, usage_bytes=int(3.8 * G), native_bytes=NATIVE,
                     seconds=160., readings=50, over_readings=45), **fields)


def attempt(held=None, **decision):
    return dict(decision=decision, metrics=dict(device_memory=dict(held_budget=held) if held else {}))


class ReadingsTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.readings = held_budget.Readings(self.clock)

    def add(self, budget, usage, after=1.):
        self.clock.now += after
        return self.readings.add(dict(budget_bytes=budget, usage_bytes=usage), usage - NATIVE if usage else 0)

    def test_a_lasting_low_budget_is_measured_while_this_process_holds_memory(self):
        self.assertIsNone(self.add(FIRST, 0))
        for step in range(5):
            self.assertIsNone(self.add(LEFT + step * M, int(3.8 * G)))
        value = self.add(LEFT, int(3.8 * G))
        self.assertLess(abs(value['budget_bytes'] - LEFT), 8 * M)
        self.assertEqual((value['first_budget_bytes'], value['native_bytes'], value['over_readings']), (FIRST, NATIVE, 6))

    def test_a_dip_a_small_drop_and_an_idle_process_are_not_it(self):
        self.add(FIRST, 0)
        self.assertIsNone(self.add(LEFT, int(3.8 * G)))
        for _ in range(20):
            self.assertIsNone(self.add(FIRST, int(3.8 * G)))
        for _ in range(20):
            self.assertIsNone(self.add(FIRST - G + M, int(3.8 * G)))
        for _ in range(20):
            self.assertIsNone(self.add(LEFT, G // 2))
        for index in range(40):
            self.assertIsNone(self.add(LEFT if index % 2 else FIRST, int(3.8 * G), after=.5))

    def test_a_few_readings_far_apart_are_not_it(self):
        self.add(FIRST, 0)
        self.assertIsNone(self.add(LEFT, int(3.8 * G)))
        self.assertIsNone(self.add(FIRST, int(3.8 * G), after=30.))
        self.assertIsNone(self.add(LEFT, int(3.8 * G), after=31.))
        for _ in range(10):
            self.assertIsNone(self.add(LEFT, int(3.8 * G), after=120.))

    def test_one_high_reading_does_not_end_it_but_a_lasting_one_does(self):
        self.add(FIRST, 0)
        for _ in range(8):
            self.add(LEFT, int(3.8 * G))
        self.assertIsNotNone(self.add(FIRST, int(3.8 * G)))
        self.assertIsNotNone(self.add(LEFT, int(3.8 * G)))
        for _ in range(5):
            self.add(FIRST, int(3.8 * G))
        self.assertIsNone(self.add(FIRST, int(3.8 * G)))

    def test_what_cannot_be_read_changes_nothing(self):
        for local in (None, {}, dict(budget_bytes=0, usage_bytes=G), dict(budget_bytes=LEFT, usage_bytes=None)):
            self.assertIsNone(self.readings.add(local))


class CarriedTests(unittest.TestCase):
    def test_the_newest_attempt_counts_before_the_prompt(self):
        prompt, own = measured(budget_bytes=3 * G), measured()
        self.assertEqual(held_budget.carried([attempt()], prompt)['stage'], 'prompt')
        found = held_budget.carried([attempt(dict(applied=False, observed=own, over_step=dict(seconds=168., part='first'))),
                                     attempt()], prompt)
        self.assertEqual((found['budget_bytes'], found['over_step']['seconds']), (LEFT, 168.))
        self.assertNotIn('stage', found)
        third = held_budget.carried([attempt(dict(applied=True, given=found, observed=own)), attempt()])
        self.assertEqual(third['over_step']['seconds'], 168.)
        self.assertNotIn('stage', held_budget.carried([attempt(dict(applied=True, given=dict(prompt, stage='prompt'))), attempt()]))

    def test_none_without_a_value_on_a_last_try_and_where_it_did_not_pay(self):
        row = dict(applied=True, given=measured())
        self.assertIsNone(held_budget.carried([], None))
        self.assertIsNone(held_budget.carried([attempt()], None))
        self.assertIsNone(held_budget.carried([attempt(row), attempt(oom_rescue=True)], measured()))
        self.assertIsNone(held_budget.carried([attempt(row), attempt(held_lifted=True)], measured()))
        self.assertIsNone(held_budget.carried([attempt(dict(row, lifted=True)), attempt()], measured()))
        # Also after the try without it: one for a kernel compiled again must not run out under it.
        self.assertIsNone(held_budget.carried([attempt(row), attempt(oom_rescue=True), attempt(kernels_renewed=True)], measured()))
        self.assertIsNone(held_budget.carried([attempt(dict(applied=False, reason='returned')), attempt()], measured()))


class ConfigureTests(unittest.TestCase):
    def test_a_new_process_keeps_to_what_the_one_before_measured(self):
        report = Card().configure(measured())
        self.assertAlmostEqual(report['effective_allocator_limit_bytes'] / G, 2.42, places=2)
        self.assertTrue(report['held_budget']['applied'])
        # From reading the prompt: what sampling needs is not known, the harmless part is left.
        report = Card().configure(measured(stage='prompt'))
        self.assertAlmostEqual(report['effective_allocator_limit_bytes'] / G, 2.92, places=2)

    def test_without_a_value_or_with_a_card_that_is_free_again_nothing_changes(self):
        plain = Card().configure()
        self.assertNotIn('held_budget', plain)
        free = Card(others=G).configure(measured())
        self.assertEqual(free['effective_allocator_limit_bytes'], plain['effective_allocator_limit_bytes'])
        self.assertEqual(free['held_budget']['reason'], 'returned')

    def test_it_never_raises_the_limit(self):
        report = Card(budget=2 * G).configure(measured())
        self.assertEqual(report['effective_allocator_limit_bytes'], 2 * G - G // 4)
        self.assertFalse(report['held_budget']['applied'])


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()

    def over(self, card, live, seconds=10, own=int(3.5 * G)):
        """A step of `seconds` in which Windows leaves less than the pass holds."""
        card.own, card.budget = own, LEFT
        for _ in range(seconds):
            self.clock.now += 1.
            live.local_memory()

    def test_a_pass_far_over_is_limited_without_waiting_for_a_budget_that_stayed_low(self):
        card = Card()
        live = card.live(card.configure(), self.clock)
        self.over(card, live, seconds=20)
        before = self.clock.now
        with self.assertRaises(OutOfMemory):
            live.refresh('sample', workspace=int(3.5 * G))
        self.assertEqual(self.clock.now, before)
        self.assertAlmostEqual(live.limit / G, 2.42, places=2)
        self.assertEqual(live.report['held_budget']['observed']['budget_bytes'], LEFT)

    def test_a_budget_that_just_fell_is_still_waited_for(self):
        card = Card()
        live = card.live(card.configure(), self.clock)
        self.over(card, live, seconds=8)
        before = self.clock.now
        with self.assertRaises(OutOfMemory):
            live.refresh('sample', workspace=int(3.5 * G))
        self.assertGreater(self.clock.now, before)

    def test_a_pass_a_little_over_is_left_alone_and_a_slow_one_is_not(self):
        for usual, seconds, own, allowed in ((None, 10., 2.7, True), (9., 10., 2.7, True), (4., 10., 2.7, False),
                                             (9., 10., 3.5, True), (None, 10., 3.5, False)):
            with self.subTest(usual=usual, own=own):
                card, clock = Card(), Clock()
                self.clock = clock
                live = card.live(card.configure(), clock, usual_step=lambda: usual)
                before, given = live.limit, []
                live.refresh('sample', workspace=G, seconds=seconds)      # the first step
                self.over(card, live, seconds=20, own=int(own * G))
                try:
                    live.refresh('sample', given.append, workspace=int(own * G), seconds=seconds)
                except OutOfMemory:
                    pass
                self.assertEqual(live.limit == before, allowed)
                self.assertTrue(given, 'What is only kept to save time goes back either way')

    def test_the_usual_step_is_only_asked_for_where_the_budget_fell(self):
        card, usual = Card(), Mock(return_value=None)
        live = card.live(card.configure(), self.clock, usual_step=usual)
        card.own = int(3.5 * G)
        for _ in range(10):
            self.clock.now += 1.
            live.local_memory()
            live.refresh('sample', workspace=int(3.5 * G), seconds=1.)
        usual.assert_not_called()
        self.assertNotIn('held_budget', live.report)

    def test_a_later_attempt_only_loosens_and_does_so_when_the_card_is_free_again(self):
        card = Card()
        live = card.live(card.configure(measured()), self.clock, grow_only=True)
        limit = live.limit
        card.own = G // 2           # holds little: the budget Windows names is the high one again
        for _ in range(4):
            live.refresh('sample')
        self.assertEqual(live.limit, limit)
        card.own, card.budget = 2 * G, 2 * G
        live.refresh('sample')
        self.assertEqual(live.limit, limit, 'the placement of a later attempt stays')
        card.budget, card.others = FIRST, G
        live.refresh('sample')
        self.assertEqual(live.limit, limit, 'one reading is not enough')
        live.refresh('sample')
        self.assertGreater(live.limit, 5 * G)
        card.own = G // 2
        live.refresh('decode', confirm=True)
        self.assertGreater(live.limit, 5 * G, 'the old budget is forgotten')
        self.assertIsNone(held_budget.carried([dict(metrics=dict(device_memory=live.report)), attempt()]))

    def test_a_step_no_faster_than_over_the_budget_takes_the_limit_off(self):
        value = measured(over_step=dict(seconds=20., part='first'))
        for seconds, part, lifted in ((8., 'first', False), (30., 'refine', False), (21., 'first', True)):
            with self.subTest(seconds=seconds, part=part):
                card = Card()
                live = card.live(card.configure(value), self.clock, grow_only=True)
                limit = live.limit
                self.assertFalse(live.slower_than_over(90., part), 'the first step also compiles')
                self.assertEqual(live.slower_than_over(seconds, part), lifted)
                self.assertEqual(live.limit > limit, lifted)
                if lifted:
                    self.assertIsNone(held_budget.carried([dict(metrics=dict(device_memory=live.report)), attempt()], measured()))


    def test_a_budget_that_rose_a_little_is_kept_to_and_still_has_a_try_without_it(self):
        card = Card()
        live = card.live(card.configure(measured()), self.clock, grow_only=True)
        card.own, card.budget = 2 * G, 3 * G
        live.refresh('sample')
        live.refresh('sample')
        self.assertAlmostEqual(live.limit / G, 2.67, places=2)
        self.assertTrue(held_budget.capped(dict(device_memory=live.report)))
        card.own, card.budget = G // 2, FIRST
        for _ in range(3):
            live.refresh('sample')
        self.assertAlmostEqual(live.limit / G, 2.67, places=2)

    def between_steps(self, **options):
        """After steps far over the budget the pass holds little and Windows names the high one again."""
        card = Card()
        live = card.live(card.configure(), self.clock, **options)
        self.over(card, live, seconds=20)
        card.own, card.budget = G // 2, FIRST
        live.refresh('decode')
        return card, live

    def test_a_stage_that_begins_with_little_memory_is_held_and_counts_as_such(self):
        _, live = self.between_steps()
        self.assertAlmostEqual(live.limit / G, 2.42, places=2)
        self.assertTrue(held_budget.capped(dict(device_memory=live.report)))

    def test_where_no_try_would_follow_everything_is_as_before(self):
        _, live = self.between_steps(keep=False)
        self.assertGreater(live.limit, 6.9 * G)
        self.assertFalse(held_budget.capped(dict(device_memory=live.report)))

    def test_a_card_that_cannot_be_read_does_not_keep_the_limit_down(self):
        card = Card()
        live = card.live(card.configure(measured()), self.clock, grow_only=True)
        live.device = None
        card.own = G // 2
        live.refresh('decode', confirm=True)
        self.assertGreater(live.limit, 6 * G)

    def test_a_first_step_is_not_called_slow(self):
        for warm, allowed in ((0, True), (1, False)):
            with self.subTest(warm=warm):
                self.clock = Clock()
                card = Card()
                live = card.live(card.configure(), self.clock, usual_step=lambda: 4.)
                for _ in range(warm):
                    live.refresh('sample', workspace=G, seconds=4.)
                before = live.limit
                self.over(card, live, seconds=20, own=int(2.7 * G))
                try:
                    live.refresh('sample', workspace=int(2.7 * G), seconds=10.)
                except OutOfMemory:
                    pass
                self.assertEqual(live.limit == before, allowed)


class LadderTests(unittest.TestCase):
    """A limit of our own is no reason to end a video."""
    def run_attempts(self, fails, profile=None):
        report, seen = {}, []
        history = Mock()
        history.begin.side_effect = lambda *args, **kwargs: len(seen)

        def launch(current, attempt_id):
            held = held_budget.carried(report['resource_attempts'], measured(stage='prompt'))
            seen.append(held is not None)
            if fails(held):
                error = OutOfMemory('CUDA out of memory')
                error.metrics = dict(phase='sample', device_memory=dict(
                    held_budget=dict(applied=held is not None, **({'given': held} if held else {}))))
                raise error
            return {}, {}
        floor = dict(engine=dict(resident_blocks=0, prefetch=False, head_parallelism=1, head_chunk=2),
                     decoder=dict(offload=True, stream_output=True, resident_blocks=0, prefetch=False),
                     inference_ram_budget_gb=20., gpu_budget_gb=7.)
        with patch('freevideo_engine.adaptive.next_placement', return_value=(None, dict(reason='nothing smaller'))), \
             patch('freevideo_engine.resource_history.settle', return_value={}):
            execute_attempts(history, 'id', profile or floor, dict(width=1, height=1, frames=1), launch,
                             validate=lambda *a: {}, archive=lambda *a: None, report=report, persist=lambda: None)
        return seen, report

    def test_the_last_try_runs_without_the_limit(self):
        with patch('freevideo_engine.adaptive.attempt_geometry', return_value={}):
            seen, report = self.run_attempts(lambda held: held is not None)
        self.assertEqual(seen, [True, False])
        self.assertTrue(report['resource_attempts'][-1]['decision']['held_lifted'])

    def test_a_smaller_placement_is_tried_under_the_limit_before_it_goes(self):
        larger = dict(engine=dict(resident_blocks=6, prefetch=True, head_parallelism=2), decoder=dict(offload=True, stream_output=True, resident_blocks=0, prefetch=False),
                      inference_ram_budget_gb=20., gpu_budget_gb=7.)
        for runs_out, wanted in ((lambda held: held is not None, [True, True, False]),):
            with patch('freevideo_engine.adaptive.attempt_geometry', return_value={}):
                seen, report = self.run_attempts(runs_out, larger)
            self.assertEqual(seen, wanted)
            rows = report['resource_attempts']
            self.assertTrue(rows[1]['decision']['held_kept'])
            self.assertEqual(rows[1]['profile']['engine']['resident_blocks'], 0)
            self.assertTrue(rows[2]['decision']['held_lifted'])

    def test_one_that_was_stopped_for_standing_still_is_not_tried_for_ever(self):
        from freevideo_engine.room.pace import Stopped
        seen = []
        def launch(current, attempt_id):
            seen.append(attempt_id)
            raise Stopped('sampling', 500., 9., G)
        history = Mock(blocked_by=Mock(return_value=None), begin=Mock(return_value='a'))
        with patch('freevideo_engine.adaptive.attempt_geometry', return_value={}), patch('freevideo_engine.resource_history.settle', return_value={}), \
                patch('freevideo_engine.adaptive.next_placement', return_value=(None, dict(reason='nothing smaller'))), self.assertRaises(Stopped):
            execute_attempts(history, 'id', dict(engine={}, decoder={}), dict(width=1, height=1, frames=1), launch, validate=lambda *a: {},
                             archive=lambda *a: None, report={}, persist=lambda: None)
        self.assertLessEqual(len(seen), 2)

    def test_a_real_shortage_still_ends_it(self):
        with patch('freevideo_engine.adaptive.attempt_geometry', return_value={}), self.assertRaises(OutOfMemory):
            self.run_attempts(lambda held: True)


class PromptTests(unittest.TestCase):
    """The text encoder's own process and the resident one: the readings end with the encoding, whatever comes of it."""
    def encode(self, resident, reader, error=None, room=None):
        import contextlib, io, sys, threading, types
        from unittest.mock import MagicMock
        from freevideo_engine import encode_worker

        class Finished(Exception):
            pass
        with tempfile.TemporaryDirectory() as folder:
            checkpoint = Path(folder) / 'encoder.safetensors'
            checkpoint.write_bytes(b'x')
            torch, clip, bank = MagicMock(), MagicMock(), None
            torch.cuda.memory_reserved.return_value = 0
            torch.cuda.mem_get_info.return_value = (6 * G, 8 * G)
            clip.model_bytes.return_value = G
            if resident:
                bank = MagicMock(gpu_budget=7 * G, ram_budget=9 * G, decisions=[])
                bank.take.return_value = clip
                bank.encoder_beside_engine.return_value = False
                bank.encoder_room.side_effect = room
            workspace = MagicMock()
            workspace.for_encoder.return_value.need.return_value = G
            trace = types.SimpleNamespace(data={}, stage=lambda *a, **k: None)
            encoded = Mock(return_value=(MagicMock(), []), side_effect=error)
            with patch.dict(sys.modules, {'torch': torch, 'freevideo_engine.conditioning': types.SimpleNamespace(
                    to_cache=Mock(side_effect=Finished))}), \
                    patch.object(encode_worker, 'resolve_encoder', return_value=(str(checkpoint), {})), \
                    patch('freevideo_engine.text_encoder.load', return_value=clip), \
                    patch('freevideo_engine.text_encoder.tokenize', return_value=MagicMock()), \
                    patch('freevideo_engine.encoder_workspace.Workspace', workspace), \
                    patch('freevideo_engine.encoder_workspace.SpillGuard', MagicMock()), \
                    patch('freevideo_engine.encoder_workspace.adapter_reader', return_value=reader), \
                    patch('freevideo_engine.resident_models.gpu_bytes', return_value=123), \
                    patch('freevideo_engine.encoder_session.room_cap_for', return_value=G), \
                    patch.object(encode_worker, 'encoder_on_gpu', return_value=resident), \
                    patch('freevideo_engine.encoder_memory.snapshot', return_value={}), \
                    patch('freevideo_engine.encoder_session.encode_with_recovery', encoded), \
                    contextlib.redirect_stdout(io.StringIO()):
                with self.assertRaises(type(error or room) if error or room else Finished):
                    encode_worker._encode(types.SimpleNamespace(comfy_root=None, check_library=False),
                                          dict(prompt='a cat', encoder='encoder.safetensors'), bank, trace)
            self.assertFalse([one for one in threading.enumerate() if one.name == 'freevideo-held-budget'])

    def test_with_and_without_a_resident_encoder(self):
        for resident in (False, True):
            for error in (None, OSError('the drive went away')):
                for reader in (None, Mock(sample=Mock(return_value=dict(local=dict(budget_bytes=7 * G, usage_bytes=0))))):
                    with self.subTest(resident=resident, error=error, windows=reader is not None):
                        self.encode(resident, reader, error)

    def test_no_thread_stays_where_the_card_has_no_room_for_the_encoder(self):
        reader = Mock(sample=Mock(return_value=dict(local=dict(budget_bytes=7 * G, usage_bytes=0))))
        self.encode(True, reader, room=OutOfMemory('no room'))
        reader.sample.assert_called()

    def test_a_driver_call_that_does_not_return_does_not_hold_the_video(self):
        import threading
        inside, let_go = threading.Event(), threading.Event()
        self.addCleanup(let_go.set)

        def sample():
            if threading.current_thread().name == 'freevideo-held-budget':
                inside.set()
                let_go.wait(20)
            return dict(local=dict(budget_bytes=7 * G, usage_bytes=0))
        sampler = held_budget.Sampler(Mock(sample=sample), lambda: 0, interval=.01).start()
        sampler.patience = .05
        self.assertTrue(inside.wait(10))
        sampler.close()
        thread = sampler.thread
        self.assertTrue(thread.is_alive())
        let_go.set()
        thread.join(10)
        sampler.close()
        self.assertIsNone(sampler.thread)


class UsualStepTests(unittest.TestCase):
    canvas = dict(width=1120, height=480, frames=125, video_tokens=1000)

    def record(self, folder, name, steps, **video):
        path = Path(folder) / 'FreeVideo' / 'day' / name / 'video.request.json'
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(success=True, runtime_hardware=dict(gpu_uuid='card', system='Windows'),
            video=dict(config=dict(linear_compute='int8'), geometry=self.canvas, step_seconds=steps, **video))), encoding='utf-8')
        return path.with_name('video.mp4')

    def test_videos_of_this_size_made_with_the_card_free_say_it(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(group_trial, '_user_adapters', return_value=False):
            output = self.record(folder, 'one', [50., 36.])
            self.record(folder, 'two', [170., 168.], device_memory=dict(held_budget=dict(observed=measured())))
            self.assertEqual(group_trial.usual_seconds(output, self.canvas, 'card'), 36.)
            self.assertIsNone(group_trial.usual_seconds(output, self.canvas, 'other'))
            self.assertIsNone(group_trial.usual_seconds(output, dict(self.canvas, width=640), 'card'))


if __name__ == '__main__':
    unittest.main()
