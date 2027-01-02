"""What a model gives up when Windows takes card memory from it, by readings made up here: no card is used."""
import random
import threading
import unittest

from freevideo_engine.room import judge, pace
from freevideo_engine.room.judge import GiB, Judge, MiB, Rung


class Card:
    """A clock, and the budget and use the driver would say."""
    def __init__(self, budget=10 * GiB, usage=8 * GiB):
        self.now, self.row = 0., dict(budget_bytes=budget, usage_bytes=usage)
        self.given = []

    def see(self, one):
        one.see(self.row)

    def over(self, size):
        self.row['budget_bytes'] = self.row['usage_bytes'] - int(size)

    def rung(self, name, level, size=0, times=1):
        left = [times]

        def give(over):
            if not left[0]:
                return False
            left[0] -= 1
            self.given.append(name)
            if size:
                self.row['usage_bytes'] -= size
            return True
        return Rung(name, level, give)

    def judge(self, *rungs):
        return Judge(rungs, clock=lambda: self.now)

    def ladder(self):
        return self.judge(self.rung('cache', 1), self.rung('weights', 2, 300 * MiB, 4), self.rung('smaller', 3, 0, 2))


def work(card, one, seconds, count=1, stage='sample', kind=None, **more):
    """`count` units of `seconds` each, the budget read every second beside them; how many until it is told to stop, else None."""
    if one.key is None:
        one.start(stage, kind)
    for done in range(1, count + 1):
        end = card.now + seconds
        while card.now + 1 < end:
            card.now += 1
            card.see(one)
        card.now = end
        card.see(one)
        if one.beat(stage, kind, **more):
            return done
    return None


class JudgeTest(unittest.TestCase):
    def test_with_room_nothing_is_done(self):
        card = Card()
        one = card.ladder()
        self.assertIsNone(work(card, one, 2, 200))
        self.assertEqual((card.given, one.receipt['actions'], one.receipt['over_readings'], one.receipt['slow_units']), ([], [], 0, 0))

    def test_what_each_level_takes(self):
        """Over by, times as slow, and what goes: a run as recorded is a row."""
        everything = ['cache'] + ['weights'] * 4 + ['smaller'] * 2
        for over, times, wanted, stops in (
                (.06, 1.1, ['cache'], False),               # a little over and not slower
                (.3, 1.1, ['cache'], False),
                (.4, 2., ['cache'] + ['weights'] * 2, False),
                (3., 1., ['cache'] + ['weights'] * 4, False),
                (6.4, 3.2, everything, True),
                (.0, 20., [], False)):                      # slow, and not for its memory
            with self.subTest(over=over, times=times):
                card = Card()
                one = card.ladder()
                work(card, one, 8, 10)
                card.over(over * GiB)
                done = work(card, one, 8 * times, 400)
                self.assertEqual((card.given, done is not None), (wanted, stops))

    def test_many_short_units_count_together(self):
        """A layer of a third of a second is never ten seconds late by itself."""
        card = Card()
        one = card.ladder()
        work(card, one, .3, 100)
        card.over(6 * GiB)
        began = card.now
        self.assertIsNotNone(work(card, one, 6., 400))
        self.assertLess(card.now - began, 400)

    def test_a_dip_of_a_moment_changes_nothing(self):
        card = Card()
        one = card.ladder()
        work(card, one, 2, 20)
        for budget, seconds in ((6 * GiB, .5), (int(7.8 * GiB), 4)):        # far over it for half a second, a little for four
            card.row['budget_bytes'] = budget
            work(card, one, seconds, 1)
            card.row['budget_bytes'] = 10 * GiB
            work(card, one, 2, 20)
            self.assertEqual(card.given, [])

    def test_memory_taken_part_way_is_given_back_until_it_fits(self):
        card = Card()
        one = card.ladder()
        work(card, one, 2, 20)
        card.over(GiB)
        self.assertIsNone(work(card, one, 2, 60))
        self.assertEqual(card.given, ['cache', 'weights', 'weights'])      # less than half a GiB is left, and it is not slow

    def test_far_over_from_the_first_unit_takes_a_smaller_way_and_is_never_stopped_for_that(self):
        """There is nothing to hold it against: it was never within the budget."""
        card = Card()
        one = card.judge(card.rung('cache', 1), card.rung('smaller', 3, 0, 2))
        card.over(.7 * GiB)
        self.assertIsNone(work(card, one, 40, 100))
        self.assertEqual(card.given, ['cache', 'smaller', 'smaller'])
        card = Card()
        one = card.judge(card.rung('smaller', 3, 0, 2))
        card.over(.3 * GiB)
        work(card, one, 40, 100)
        self.assertEqual(card.given, [])

    def test_the_first_unit_gives_way_too_but_is_no_measure(self):
        card = Card()
        one = card.ladder()
        card.over(2 * GiB)
        one.start('sample')
        for _ in range(900):
            card.now += 1
            card.see(one)
        self.assertFalse(one.beat('sample', fresh=True))
        self.assertEqual((card.given, one.normal(('sample', None))), (['cache', 'weights'], None))

    def test_slow_is_said_until_three_were_as_before(self):
        card = Card()
        one = card.judge()
        work(card, one, 4, 10)
        self.assertEqual(one.behind, {})
        work(card, one, 20, 2)                  # within the budget: nothing is given up, and a person is told
        one.leave()
        self.assertEqual(one.behind, {('sample', None): 5.})
        work(card, one, 4, 2)
        self.assertEqual(one.behind, {('sample', None): 5.})
        work(card, one, 4, 1)
        self.assertEqual((one.behind, one.receipt['actions']), ({}, []))

    def steps(self, seconds, layers=45, each=lambda layer: 1., end='step'):
        """A film whose layers take so many seconds from step to step, within its budget; which steps said that it is slower."""
        card, said = Card(), []
        one = card.judge(card.rung('weights', 2, 300 * MiB, 4))
        for step, took in enumerate(seconds):
            told = False
            for layer in range(layers):
                card.now += took * each(layer)
                card.see(one)
                one.beat('sample', 'layer', fresh=step == 0)
                told |= bool(one.behind)
            one.beat('sample', 'step', fresh=step == 0) if end == 'step' else one.leave()
            said.append(told)
        self.assertEqual((card.given, one.receipt['actions']), ([], []))         # it is only said
        return said, one

    def test_work_that_slows_down_from_step_to_step_is_said(self):
        for end in ('step', 'leave'):
            said, one = self.steps((4., 4., 4., 6.2, 13., 13., 4.), end=end)
            self.assertEqual(said, [False] * 4 + [True] * 3)
            self.assertEqual(one.behind, {})                                     # as fast as before: over within that step
        self.assertEqual(self.steps((.5, .5, .5, 1.3))[0], [False, False, False, True])      # short layers add up
        self.assertEqual(self.steps((.01, .01, .01, .03))[0], [False] * 4)                 # and nobody is told of half a second

    def test_layers_that_differ_within_a_step_are_not_slower(self):
        said, _ = self.steps((4., 4.2, 3.9, 4.1, 4.), each=lambda layer: 1. if layer < 20 else 2.8)       # the rest waits for its weights
        self.assertEqual(said, [False] * 5)
        jitter = random.Random(1)
        said, _ = self.steps((4.,) * 12, each=lambda layer: jitter.uniform(.7, 1.3))
        self.assertEqual(said, [False] * 12)

    def test_looks_while_the_drive_is_waited_for_are_not_slow_work(self):
        # A program that waits for its weights looks every fifth of a second whether it is still wanted, and once for each piece it takes:
        # before the first layer there are hundreds within a moment, and from then on each look of a step would be held against those. They are
        # said to be no measure.
        card, chance, told = Card(), random.Random(3), []
        one, waited = card.judge(), 0.
        one.start('sample', 'layer')
        one.start('sample', '')
        for step in range(6):
            for layer in range(40):
                wait = chance.choice((.6, .8, 1.))      # 32 s of a step, 8 s are computed
                for look in [.0005] * (800 if not step and not layer else 0) + [.02] * 10 + [.2] * round(wait / .2):
                    card.now += look
                    card.see(one)
                    one.beat('sample', '', fresh=True)
                    told.append(bool(one.behind))
                waited += wait
                one.beat('sample', 'layer', waited=waited, fresh=not step)
                told.append(bool(one.behind))
            one.beat('sample', 'step', waited=waited, fresh=not step)
        self.assertEqual((sum(told), card.given), (0, []))

    def test_it_does_not_try_for_longer_than_the_limit(self):
        card = Card()
        one = card.judge(card.rung('weights', 2, 1, 1000))
        work(card, one, 2, 20)
        card.over(4 * GiB)
        began = card.now
        self.assertIsNotNone(work(card, one, 40, 1000))
        self.assertLessEqual(card.now - began, judge.LIMIT_SECONDS + 4 * 40)

    def test_where_a_usual_unit_takes_minutes_the_limit_is_longer(self):
        card = Card()
        one = card.judge(card.rung('weights', 2, 1, 1000))
        work(card, one, 120, 6)
        card.over(4 * GiB)
        began = card.now
        self.assertIsNotNone(work(card, one, 700, 1000))
        self.assertGreaterEqual(card.now - began, 1200)

    def test_a_budget_that_cannot_be_read_never_stops_anything(self):
        for row in (None, {}, 7, dict(budget_bytes=0, usage_bytes=5), dict(budget_bytes='5', usage_bytes=5)):
            with self.subTest(row=row):
                card = Card()
                one = card.judge(card.rung('cache', 1), card.rung('weights', 2), card.rung('smaller', 3))
                card.row = row
                work(card, one, 2, 20)
                self.assertEqual(card.given, [])
                self.assertIsNone(work(card, one, 60, 50))
                self.assertEqual(card.given, ['cache', 'weights'])

    def test_what_cannot_go_now_is_asked_for_again(self):
        card, asked = Card(), []
        one = card.judge(Rung('weights', 2, lambda over: asked.append(over)))
        work(card, one, 2, 10)
        card.over(GiB)
        work(card, one, 2, 10)
        self.assertGreater(len(asked), 5)

    def test_kinds_are_held_against_their_own(self):
        card = Card(budget=4 * GiB)
        one = card.judge()
        one.start('sample', 'some')
        for _ in range(30):
            for kind, then, seconds in (('some', 'all', 2), ('all', 'some', 30)):
                card.now += seconds
                card.see(one)
                self.assertFalse(one.beat('sample', kind, then=then))
        self.assertEqual(one.receipt['slow_units'], 0)

    def test_a_step_is_measured_around_its_layers(self):
        card = Card()
        one = card.judge()
        for step in range(4):
            for _ in range(10):
                card.now += 2
                card.see(one)
                one.beat('sample', 'layer')
            one.beat('sample', 'step')
        self.assertEqual((one.normal(('sample', 'layer')), one.normal(('sample', 'step'))), (2, 20))

    def test_the_drive_and_what_compiles_are_no_slowness_of_the_card(self):
        card = Card()
        one = card.judge()
        work(card, one, 2, 20)
        card.over(GiB)
        card.now += 90
        card.see(one)
        self.assertFalse(one.beat('sample', waited=88.))
        card.now += 90
        self.assertFalse(one.beat('sample', waited=88., fresh=True))
        self.assertEqual(one.receipt['slow_units'], 0)

    def test_what_is_done_between_two_passes_is_not_measured(self):
        card = Card()
        one = card.judge()
        work(card, one, 2, 20)
        card.over(GiB)
        card.see(one)
        one.leave()
        card.now += 500
        self.assertFalse(one.stuck())
        self.assertFalse(one.beat('sample'))
        self.assertEqual(one.receipt['slow_units'], 0)

    def test_the_time_giving_up_takes_is_not_the_next_units(self):
        card = Card()

        def slow_give(over):
            card.now += 400
            return True
        one = card.judge(Rung('weights', 2, slow_give))
        work(card, one, 2, 20)
        card.over(4 * GiB)
        work(card, one, 6, 1)
        self.assertIsNone(work(card, one, 6, 2))
        self.assertEqual(one.receipt['slow_units'], 0)

    def test_one_unit_that_does_not_end(self):
        card = Card()
        one = card.judge()
        work(card, one, 2, 20)
        card.now += 3600
        self.assertFalse(one.stuck())           # within the budget: not for this to say
        card.over(4 * GiB)
        one.start('sample')
        card.see(one)
        card.now += judge.STUCK_SECONDS - 1
        card.see(one)
        self.assertFalse(one.stuck())
        card.now += 2
        self.assertTrue(one.stuck())

    def test_the_watch_tells_once_and_goes(self):
        card = Card()
        one, told, heard = card.judge(), [], threading.Event()
        work(card, one, 2, 20)
        card.over(4 * GiB)
        card.see(one)
        one.start('sample')
        card.now += 7200
        with pace.watch(one, lambda: (told.append(1), heard.set()), .01, lambda: card.row) as thread:
            self.assertTrue(heard.wait(5))
            heard.clear()
            self.assertFalse(heard.wait(.1))
        self.assertEqual((len(told), thread.is_alive()), (1, False))

    def test_whatever_is_at_work_is_watched_and_only_a_long_piece_is_read_for(self):
        card = Card()
        one, told, heard, reads = card.judge(), [], threading.Event(), []

        def read():
            reads.append(1)
            return card.row
        work(card, one, 2, 20)
        one.start('sample')
        card.over(4 * GiB)
        with pace.watch(None, lambda judge: (told.append(judge), heard.set()), .01, read):
            self.assertFalse(heard.wait(.1))        # nothing is at work
            with pace.at_work(one):
                card.now += pace.LONG - 1
                self.assertFalse(heard.wait(.1))
                self.assertEqual(reads, [])
                card.now += 7200                    # the first reading over the budget; it has to last
                self.assertFalse(heard.wait(.1))
                self.assertTrue(reads)
                card.now += 10
                self.assertTrue(heard.wait(5))
        self.assertEqual((told, pace._working), ([one], []))

    def test_no_watch_where_the_card_is_never_moved_out(self):
        from unittest import mock
        for system, runs in (('posix', False), ('nt', True)):
            with mock.patch.object(pace, 'os', mock.Mock()) as system_module:
                system_module.name = system
                with pace.watch(None, lambda judge: None) as thread:
                    self.assertEqual(thread is not None, runs)

    def test_an_engine_that_ended_itself_is_answered_as_a_card_that_ran_out(self):
        import tempfile
        from pathlib import Path
        from freevideo_engine.adaptive import HELD_UP_EXIT, WorkerExit, classify_failure, held_up_failure
        card = Card()
        one = card.judge()
        work(card, one, 2, 20)
        one.start('sample')
        card.over(4 * GiB)
        card.now += 200
        card.see(one)
        kept = type('Kept', (), dict(written=3))()
        said = held_up_failure(one, {}, kept)
        self.assertEqual(said['steps_kept'], 3)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        log = Path(folder.name) / 'worker.log'
        log.write_text('')
        for code in (HELD_UP_EXIT, -1):     # a worker that stays loaded has no code of its own for its parent
            failure = classify_failure(WorkerExit(code, log), dict(said, success=False))
            self.assertEqual((failure['kind'], failure['retryable'], failure['held_up']['stage'], failure['held_up']['unit_seconds']), ('gpu_oom', True, 'sampling', 200.))
            self.assertEqual(failure['held_up']['over_bytes'], one.over)
        # An engine that ended for another reason says nothing of this.
        self.assertEqual(classify_failure(WorkerExit(-1, log), dict(success=False))['kind'], 'unknown_worker_exit')


class GuardTest(unittest.TestCase):
    """pace.beat with a Windows made up here: what goes, in which order, and that what is done is kept before it stops."""
    def run_work(self, budget_after, seconds, *, smaller=(True, False), weights=GiB, count=200, left=None):
        from unittest import mock
        now, row, said = [0.], dict(budget_bytes=10 * GiB, usage_bytes=8 * GiB), []
        ways, weights = list(smaller), [weights]

        def give(size):
            given = min(weights[0], size)
            weights[0] -= given
            row['usage_bytes'] -= given
            if given:
                said.append('give')
            return given

        def shrink():
            said.append('smaller')
            return ways.pop(0) if ways else False
        with mock.patch.object(pace.budget, 'read', lambda device=None: dict(local=dict(row))), mock.patch.object(pace.budget, 'held', lambda device=None: False), \
                mock.patch.object(pace.budget, 'look', lambda device=None, one=None: None), \
                mock.patch.object(pace.budget, 'empty', lambda device=None: None), mock.patch.object(pace.budget, 'reserved', lambda device=None: 0), \
                pace.guard(give, shrink, lambda: said.append('keep')) as one:
            one.clock = lambda: now[0]
            try:
                for unit in range(count):
                    if unit == 20:
                        row['budget_bytes'] = budget_after
                    now[0] += 2. if unit < 20 else seconds
                    pace.beat('decode', unit, 'tile', left=None if left is None else left - unit)
            except pace.Stopped as stopped:
                return said, stopped, now[0], one
        return said, None, now[0], one

    def test_work_held_to_its_budget_gives_before_its_next_allocation_would_fail(self):
        """Blocks of a picture wait on the card while its words are read, and another program takes half of the budget. A layer takes milliseconds."""
        from freevideo_engine import room
        from tests.test_room import Card as Whole, Full, on
        for waiting, cut, ends in ((9 * GiB, 7 * GiB, False), (9 * GiB, 13 * GiB - 200 * MiB, False), (0, 11 * GiB, True)):
            card, now, left = Whole(budget=14 * GiB), [0.], [waiting]

            def give(size):
                gone = min(left[0], -(-size // (300 * MiB)) * 300 * MiB)        # in whole blocks
                left[0] -= gone
                card.reserved -= gone
                return gone
            with self.subTest(waiting=waiting, cut=cut), on(card), room.limited(keep=GiB // 4):
                with pace.guard(give) as one:
                    one.clock = lambda: now[0]
                    most = 0
                    try:
                        card.take(13 * GiB if waiting else 12 * GiB)
                        for layer in range(60):
                            if layer == 3:
                                card.budget = cut
                            now[0] += .06
                            pace.beat('text', layer, 'piece')
                            card.take(4 * MiB)          # what stays of a layer, and what it works in
                            card.take(200 * MiB)
                            card.reserved -= 200 * MiB
                            most = max(most, card.reserved + 200 * MiB - card.budget) if layer >= 3 else 0
                    except Full:
                        self.assertTrue(ends)
                    else:
                        self.assertFalse(ends)
                        self.assertLess(most, GiB // 2)
                        self.assertGreater(left[0], 0 if cut < 8 * GiB else waiting - GiB)      # no more than it takes

    def test_what_a_person_allows_is_not_passed_while_weights_wait(self):
        from freevideo_engine import room
        from tests.test_room import Card as Whole, on
        card = Whole(budget=20 * GiB)
        with on(card), room.limited(cap=8 * GiB), pace.guard(lambda size: 0):
            card.take(7 * GiB)
            pace.beat('text', 0, 'piece')
            self.assertEqual(round(card.share * card.total / GiB, 3), 8)

    def test_a_guard_is_the_threads_own(self):
        from unittest import mock
        with mock.patch.object(pace.budget, 'held', lambda device=None: False), mock.patch.object(pace.budget, 'read', lambda device=None: None), \
                pace.guard() as outer:      # a processor test: no torch here
            with pace.guard() as inner:
                pace.beat('sample', 1)
            self.assertEqual((inner.last is None, outer.last), (False, None))
            thread = threading.Thread(target=pace.beat, args=('decode', 1))
            thread.start()
            thread.join()
            self.assertIsNone(outer.last)

    def test_weights_then_a_smaller_way_then_the_steps_are_kept_and_it_stops(self):
        said, stopped, took, one = self.run_work(4 * GiB, 30.)
        self.assertEqual(said, ['give', 'smaller', 'smaller', 'keep'])
        self.assertEqual((stopped.record['stage'], stopped.record['usual_seconds']), ('decode', 2.))
        self.assertLess(took, 40 + 300)
        self.assertEqual([row['did'] for row in one.done], ['give', 'smaller', 'stop'])

    def test_weights_alone_where_they_are_enough(self):
        said, stopped, *_ = self.run_work(int(7.5 * GiB), 2.)
        self.assertEqual((said, stopped), (['give'], None))

    def test_over_but_not_slow_or_slow_but_not_over_goes_on(self):
        self.assertEqual(self.run_work(4 * GiB, 4.)[:2], (['give'], None))
        self.assertEqual(self.run_work(10 * GiB, 60.)[:2], ([], None))

    def test_slow_within_the_budget_is_known_until_three_are_as_before(self):
        from unittest import mock
        for system, gives in (('posix', 0), ('nt', 1)):        # and where nothing is moved out, no weights go for it although no budget can be read
            now, given = [0.], []
            with self.subTest(system=system), mock.patch.object(pace.os, 'name', system), mock.patch.object(pace.budget, 'read', lambda device=None: None), \
                    mock.patch.object(pace.budget, 'held', lambda device=None: False), mock.patch.object(pace.budget, 'empty', lambda device=None: None), \
                    mock.patch.object(pace.budget, 'reserved', lambda device=None: 0), pace.guard(lambda size: given.append(size) or 1) as one:
                one.clock, slow = lambda: now[0], []
                for unit, seconds in enumerate([5.] * 6 + [40.] * 4 + [5.] * 4):
                    now[0] += seconds
                    pace.beat('sample', unit, 'step')
                    slow.append(pace.slowed())
            self.assertEqual((slow, bool(given)), ([False] * 6 + [True] * 6 + [False] * 2, bool(gives)))
        self.assertFalse(pace.slowed())

    def test_far_over_the_budget_weights_go_after_a_second_and_a_little_over_after_five(self):
        from freevideo_engine.room.judge import Judge, Rung
        for over, rung, wanted in ((2 * GiB, 2, 1.), (100 << 20, 1, 5.)):
            now, given = [0.], []
            judge = Judge([Rung('it', rung, lambda size: given.append(now[0]) or 1)], clock=lambda: now[0])
            judge.start('sample', 'layer')
            for unit in range(40):
                now[0] += .5
                judge.see(dict(budget_bytes=8 * GiB, usage_bytes=8 * GiB + (over if unit >= 10 and unit != 11 else 0)))      # a dip of one reading, and then for good
                judge.beat('sample', 'layer')
            self.assertEqual(given[0], 6.5 + wanted, over)

    def test_what_may_change_the_picture_waits_for_five_seconds_as_well(self):
        card = Card()
        one = card.judge(card.rung('smaller', 3))
        card.over(2 * GiB)
        work(card, one, 1.5, 3)
        self.assertEqual(card.given, [])
        work(card, one, 1.5, 2)
        self.assertEqual(card.given, ['smaller'])

    def test_one_slow_step_is_not_said_for_three_more(self):
        card = Card()
        one = card.judge()
        for seconds in (1., 1., 9., 1.):
            for _ in range(10):
                card.now += seconds
                card.see(one)
                one.beat('sample', 'layer')
            one.beat('sample', 'step')
        self.assertEqual(one.behind, {})

    def test_layers_that_wait_for_their_weights_in_every_step_are_not_slower(self):
        # Some layers of a step have their weights on the card, others wait six times as long for them, in each step alike.
        step = [.25] * 12 + [1.5] * 24 + [.25] * 4
        loads = [1.8] * 40
        for first, fresh in ((step, False), (loads, False), (loads, True)):
            for after, wanted in ((1., False), (4., True)):      # and slower all over in the fourth step: that is said, in that step
                card, told = Card(), []
                one = card.judge()
                one.start('sample', 'layer')
                for number in range(5):
                    told.append(False)
                    for seconds in first if not number else step:
                        card.now += seconds * (after if number == 3 else 1.)
                        card.see(one)
                        one.beat('sample', 'layer', fresh=fresh and not number)
                        told[-1] |= bool(one.behind)
                    one.beat('sample', 'step', then='layer')
                with self.subTest(fresh=fresh, loads=first is loads, slower=wanted):
                    self.assertEqual(told[:4], [False] * 3 + [wanted])

    def test_memory_that_takes_the_layers_of_one_place_is_seen_there(self):
        # Over the budget, the layers that always waited take three times as long again: weights go, as where all layers are alike.
        card = Card()
        one = card.judge(card.rung('weights', 2))
        step = [.25] * 12 + [1.5] * 28
        one.start('sample', 'layer')
        for number in range(4):
            if number == 3:
                card.over(GiB // 4)
            for at, seconds in enumerate(step):
                card.now += seconds * (4 if number == 3 and at >= 12 else 1)
                card.see(one)
                one.beat('sample', 'layer')
            one.beat('sample', 'step', then='layer')
            self.assertEqual(bool(card.given), number == 3)

    def over_from_the_start(self, over, slower):
        """Six steps of layers of two speeds, over the budget by `over` all along, the first step also loading. What was given up, and in which steps slower was said."""
        card, told = Card(), []
        one = card.judge(card.rung('weights', 2, times=8), card.rung('smaller', 3, times=100))
        card.over(over)
        one.start('sample', 'layer')
        for number in range(6):
            told.append(False)
            for seconds in [.25] * 12 + [1.5] * 28 if number else [1.8] * 40:
                card.now += seconds * slower
                card.see(one)
                self.assertFalse(one.beat('sample', 'layer', fresh=not number))
                told[-1] |= bool(one.behind)
            one.beat('sample', 'step', then='layer')
        return card.given, told

    def test_memory_moved_out_from_the_first_step_on_still_gives_weights(self):
        # Nothing was ever measured within the budget: the seconds of the first step, loading and over it, are no measure to hide behind.
        given, told = self.over_from_the_start(int(.3 * GiB), 4)
        self.assertEqual(given[:8], ['weights'] * 8)        # all of them before anything that may change the picture
        self.assertTrue(all(told[1:]), told)

    def test_a_little_over_and_not_slower_never_changes_the_picture(self):
        self.assertNotIn('smaller', self.over_from_the_start(int(.1 * GiB), 1)[0])

    def test_what_is_nearly_done_is_finished(self):
        self.assertIsNone(self.run_work(4 * GiB, 30., smaller=(), count=30, left=30)[1])


if __name__ == '__main__':
    unittest.main()
