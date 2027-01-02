"""A video that found no room waits for it and goes on by itself; a plan of ours that does not fit is not waited for."""
import unittest
from unittest import mock

from freevideo_engine import card_wait
from freevideo_engine.card_room import Room

G = 2**30


class Card:
    """Readings by the clock: `others` is called with the seconds, held is what our own processes hold."""
    def __init__(self, others, total=12 * G, held=(), unknown=False):
        self.others, self.total, self.held, self.unknown, self.now, self.reads = others, total, tuple(held), unknown, 0., 0

    def sleep(self, seconds):
        self.now += seconds

    def read(self):
        self.reads += 1
        others = self.others(self.now)
        return None if others is None else Room(self.total, int(others + sum(row['bytes'] or 0 for row in self.held)), self.held, unknown=self.unknown)

    def wait(self, kind='video'):
        return card_wait.Wait(kind=kind, room=self.read, clock=lambda: self.now, sleep=self.sleep)


def row(name, size, idle=False):
    return dict(name=name, bytes=size, idle=idle, models=None, by='driver')


class Waiting(unittest.TestCase):
    def test_it_goes_on_when_the_other_program_is_gone(self):
        card, said = Card(lambda now: 8 * G if now < 100 else .6 * G), []
        wait = card.wait()
        self.assertEqual(wait.record(), {})
        self.assertEqual(wait.again('sample', 3, need=7 * G, said=said.append), card_wait.AGAIN)
        self.assertTrue(100 <= card.now <= 100 + 2 * card_wait.EVERY)
        self.assertEqual(said[0], 0)
        self.assertEqual(said, sorted(said))
        self.assertEqual({name: wait.record()[name] for name in ('times', 'ended', 'needed_bytes')}, dict(times=1, ended='again', needed_bytes=7 * G))
        self.assertAlmostEqual(wait.record()['seconds'], card.now, places=1)

    def test_other_work_of_ours_goes_first_one_at_a_time(self):
        seen, begun, working = {}, [], lambda now: 20 <= now < 41
        card = Card(lambda now: 8 * G if now < 90 else 0)
        read = card.read

        def reading():
            card.held = (row('image', 2 * G, idle=not working(card.now)), row('video', G, idle=True), row('other', G))
            return read()
        card.read = reading
        sleep = card.sleep
        card.sleep = lambda seconds: (seen.__setitem__(card.now, card_wait.aside()), begun.append(card_wait.aside(True)), sleep(seconds))
        self.assertFalse(card_wait.aside())
        self.assertEqual(card.wait().again('sample', need=9 * G), card_wait.AGAIN)
        self.assertEqual((set(begun), card_wait.aside(True)), ({True}, False))      # what began is not sent back while the video still waits
        self.assertFalse(card_wait.aside())
        for now, others_first in seen.items():
            with self.subTest(now=now):
                if now < 20 or 46 < now < 90:
                    self.assertTrue(others_first)
                elif 26 < now < 41 or now > 96:
                    self.assertFalse(others_first)      # one of ours is under way, or the video goes on in a moment

    def test_a_picture_that_waits_lets_nothing_past_a_video(self):
        card, seen = Card(lambda now: 8 * G if now < 20 else 0), []
        self.assertEqual(card.wait('image').again(need=7 * G, said=lambda _: seen.append(card_wait.aside())), card_wait.AGAIN)
        self.assertEqual(set(seen), {False})

    def test_a_picture_that_waits_says_so_to_who_asks_for_pictures(self):
        card, seen = Card(lambda now: 8 * G if now < 20 else 0), {}
        sleep = card.sleep
        card.sleep = lambda seconds: (seen.__setitem__(card.now, (card_wait.aside(kinds=('image',)), card_wait.aside(True))), sleep(seconds))
        self.assertEqual(card.wait('image').again(need=7 * G), card_wait.AGAIN)
        self.assertEqual({now: first for now, (first, _) in seen.items()}, {now: now < 20 for now in seen})     # not from the first look that says there is room
        self.assertEqual({video for _, video in seen.values()}, {False})
        self.assertFalse(card_wait.aside(kinds=('image',)))

    def test_of_several_that_wait_none_may_be_about_to_go_on(self):
        one, other = Card(lambda now: 8 * G).wait('image'), Card(lambda now: 8 * G).wait('image')
        with mock.patch.object(card_wait, '_waits', {one, other}), mock.patch.object(card_wait, '_aside', {one}):
            self.assertFalse(card_wait.aside(kinds=('image',)))
            self.assertTrue(card_wait.aside(True, kinds=('image',)))
            card_wait._aside.add(other)
            self.assertTrue(card_wait.aside(kinds=('image',)))

    def test_it_is_over_however_the_wait_ends(self):
        card = Card(lambda now: 8 * G)

        def said(seconds):
            self.assertTrue(card_wait.aside())
            raise OSError('gone')
        with self.assertRaises(OSError):
            card.wait().again('sample', need=7 * G, said=said)
        self.assertFalse(card_wait.aside())

    def test_a_program_that_only_reloads_is_not_gone(self):
        card = Card(lambda now: 0 if 20 <= now < 24 else 8 * G if now < 60 else 0)
        self.assertEqual(card.wait().again('sample', need=7 * G), card_wait.AGAIN)
        self.assertGreater(card.now, 60)

    def test_part_of_it_is_enough_where_the_need_is_known(self):
        card = Card(lambda now: 8 * G if now < 30 else 4 * G)
        self.assertEqual(card.wait().again('sample', need=7 * G), card_wait.AGAIN)
        self.assertLess(card.now, 45)

    def test_a_need_nobody_knows_is_more_than_what_was_free(self):
        for need in (None, 0, -1, float('nan'), 'x', True):
            with self.subTest(need=need):
                card = Card(lambda now: 8 * G if now < 30 else 7.5 * G if now < 90 else 6 * G)
                self.assertEqual(card.wait().again('sample', need=need), card_wait.AGAIN)
                self.assertTrue(90 <= card.now < 105, card.now)

    def test_nobody_else_is_there_it_is_tried_three_times_more_and_then_it_is_our_plan(self):
        card = Card(lambda now: .8 * G)
        wait = card.wait()
        self.assertEqual([wait.again('sample', 2, need=14 * G) for _ in range(4)], [card_wait.AGAIN] * 3 + [card_wait.OURS])
        self.assertEqual((card.now, wait.record()['ended']), (0, 'ours'))

    def test_three_times_without_a_step_more(self):
        card = Card(lambda now: (5 - 1.2 * (now // 100)) * G)        # each time it goes on another gives room, and it is not enough
        wait = card.wait()
        self.assertEqual([wait.again('sample', 2, need=6 * G) for _ in range(4)], [card_wait.AGAIN] * 3 + [card_wait.TRIES])

    def test_every_step_more_begins_the_count_again(self):
        card = Card(lambda now: 4 * G)
        wait = card.wait()
        for at in [('prompt', 0)] + [('sample', step) for step in range(1, 7)] + [('decode', 0)]:
            self.assertEqual(wait.again(*at, need=6 * G), card_wait.AGAIN)
            self.assertEqual(wait.tries, 1)

    def test_it_was_not_enough_so_more_is_waited_for(self):
        card, said = Card(lambda now: 5 * G if now < 300 else 3.5 * G), []
        wait = card.wait()
        self.assertEqual(wait.again('sample', need=6 * G, said=said.append), card_wait.AGAIN)
        self.assertLess(card.now, 10)
        self.assertEqual(said, [])                  # it only looked twice
        self.assertEqual(wait.again('sample', need=6 * G), card_wait.AGAIN)
        self.assertGreater(card.now, 300)

    def test_after_long_it_is_tried_all_the_same_and_that_counts_for_nothing(self):
        card = Card(lambda now: 8 * G)
        wait = card.wait()
        for seconds in (600, 1800, 4200, 9000, 18600):
            self.assertEqual(wait.again('sample', need=7 * G), card_wait.AGAIN)
            self.assertAlmostEqual(card.now, seconds, delta=6 * 5)

    def test_work_that_has_no_steps(self):
        card, who = Card(lambda now: 8 * G if now < 30 else 0), set()
        wait = card.wait('music')
        self.assertEqual(wait.again(need=7 * G, said=lambda seconds: who.add(wait.who)), card_wait.AGAIN)
        self.assertEqual((who, wait.tries), ({'others'}, 1))

    def test_stopped_by_the_person(self):
        card = Card(lambda now: 8 * G)
        self.assertEqual(card.wait().again('sample', need=7 * G, stopped=lambda: card.now > 7), card_wait.CANCELLED)
        self.assertLess(card.now, 8)

    def test_our_own_models_count_by_whether_they_work(self):
        idle = Card(lambda now: 2 * G, held=[row('image', 7 * G, idle=True)])
        self.assertEqual(idle.wait().again('sample', need=7 * G), card_wait.AGAIN)
        self.assertLess(idle.now, 10)
        working, who = Card(lambda now: 0, held=[row('image', 7 * G)]), set()
        wait = working.wait()
        self.assertEqual(wait.again('sample', need=7 * G, said=lambda seconds: who.add(wait.who)), card_wait.AGAIN)
        self.assertEqual((who, wait.who), ({'work'}, None))
        self.assertAlmostEqual(working.now, 600, delta=6)
        kept = Card(lambda now: 0, held=[row('part', G)])            # the process of this very video, which has let go
        self.assertEqual(kept.wait('part').again('sample', need=7 * G), card_wait.AGAIN)
        self.assertEqual(kept.now, 0)

    def test_windows_does_not_say_what_a_process_holds(self):
        card = Card(lambda now: 8 * G if now < 50 else 1.2 * G + G / 2, held=[row('part', None)], unknown=True)
        self.assertEqual(card.wait('part').again('sample', need=7 * G), card_wait.AGAIN)
        self.assertTrue(50 <= card.now < 65)

    def test_a_driver_that_does_not_answer(self):
        card = Card(lambda now: None)
        wait = card.wait()
        self.assertEqual([wait.again('sample', need=7 * G) for _ in range(4)], [card_wait.AGAIN] * 3 + [card_wait.TRIES])
        self.assertAlmostEqual(card.now, 90, delta=6)

    def test_a_reading_that_does_not_come_in_time_is_not_room(self):
        # Every third reading is missing while another program has the card, for two minutes.
        card = Card(lambda now: 0 if now > 120 else None if int(now / card_wait.EVERY) % 3 == 2 else 11 * G)
        self.assertEqual(card.wait().again('sample', need=7 * G), card_wait.AGAIN)
        self.assertGreater(card.now, 120)
        # Nor does it take back the room that was seen: with every second one missing it goes on as soon as there is some.
        card = Card(lambda now: None if int(now / card_wait.EVERY) % 2 else 11 * G if now < 60 else 0)
        self.assertEqual(card.wait().again('sample', need=7 * G), card_wait.AGAIN)
        self.assertTrue(60 <= card.now <= 75, card.now)
        # Half a minute without any: tried, whatever was read before.
        card = Card(lambda now: 11 * G if now < 60 else None)
        self.assertEqual(card.wait().again('sample', need=7 * G), card_wait.AGAIN)
        self.assertTrue(85 <= card.now <= 97, card.now)


if __name__ == '__main__':
    unittest.main()
