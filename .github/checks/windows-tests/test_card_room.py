"""One reading of the card and one meaning of room for every kind of work (card_room.py, Steward.room)."""
import json
import time
import types
import unittest
from unittest.mock import patch

from freevideo_engine import card_room
from freevideo_engine.card_room import CONTEXT_BYTES, Holder, reckon
from freevideo_engine.steward import Steward

GiB = 2**30
PAGE, VIDEO, IMAGE, DUB, GAME = 10, 20, 30, 40, 900
# The page started the video worker (through a launcher), the picture worker and a dubbing; the game is nobody's.
TABLE = {PAGE: 1, 19: PAGE, VIDEO: 19, IMAGE: PAGE, DUB: PAGE, GAME: 1}


def video(idle=True, models=None):
    return Holder('video', 19, idle, models)


def image(idle=True):
    return Holder('image', IMAGE, idle)


def look(used, rows, holders, total=8 * GiB):
    return reckon((used, total), rows, holders, table=TABLE, page=PAGE)


class Reading(unittest.TestCase):
    def test_every_byte_has_one_owner(self):
        room = look(7 * GiB, {VIDEO: 3 * GiB, IMAGE: 2 * GiB, DUB: GiB // 2, GAME: GiB}, [video(), image()])
        self.assertEqual([(row['name'], row['bytes'], row['by']) for row in room.held],
                         [('video', 3 * GiB, 'driver'), ('image', 2 * GiB, 'driver'), ('other', GiB // 2, 'driver')])
        self.assertEqual((room.free, room.unknown), (GiB, False))
        self.assertEqual(room.others, 7 * GiB - 5 * GiB - GiB // 2)     # the game, and what the driver keeps for itself

    def test_a_process_that_goes_gives_back_all_and_one_that_stays_only_its_models(self):
        # The same worker, asked about by a picture and by a video: its process is room for the one, not for the other.
        rows, held = {VIDEO: 3 * GiB}, [video(models=2 * GiB)]
        room = look(4 * GiB, rows, held)
        self.assertEqual(room.available('image'), 4 * GiB + 3 * GiB - CONTEXT_BYTES)      # and takes one for itself
        self.assertEqual(room.available('video'), 4 * GiB + 2 * GiB)
        # Without its own account, what a process takes for itself is taken off what the driver says.
        self.assertEqual(look(4 * GiB, rows, [video()]).available('video'), 4 * GiB + 3 * GiB - CONTEXT_BYTES)

    def test_only_what_is_idle_and_ours_is_room(self):
        rows = {VIDEO: 3 * GiB, DUB: GiB, GAME: 2 * GiB}
        self.assertEqual(look(7 * GiB, rows, [video(idle=False)]).available('image'), GiB - CONTEXT_BYTES)
        self.assertEqual(look(7 * GiB, rows, [video()]).available('image'), 4 * GiB - CONTEXT_BYTES)
        self.assertEqual(look(8 * GiB, {GAME: 8 * GiB}, []).available('image'), 0)

    def test_a_driver_that_lists_ours_lists_all_of_them(self):
        room = look(3 * GiB, {VIDEO: 2 * GiB}, [video(), image()])
        self.assertEqual([row['bytes'] for row in room.held], [2 * GiB, 0])
        self.assertFalse(room.unknown)
        # A worker that has nothing on the card yet still has to take its process's share.
        self.assertEqual(room.available('image'), 5 * GiB + 2 * GiB - CONTEXT_BYTES)

    def test_what_nobody_says_is_said_to_be_unknown(self):
        for rows in (None, {}, {GAME: GiB}, {19: None, VIDEO: None}):    # no list; other process numbers; Windows, no bytes
            with self.subTest(rows=rows):
                room = look(5 * GiB, rows, [video()])
                self.assertTrue(room.unknown)
                self.assertIsNone(room.others)
                self.assertNotIn('others_bytes', room.numbers('image'))
                self.assertEqual(room.available('image'), 3 * GiB - CONTEXT_BYTES)         # the least it can be
                told = look(5 * GiB, rows, [video(models=2 * GiB)])     # its own account does as well
                self.assertEqual((told.unknown, told.held[0]['by'], told.held[0]['bytes']), (False, 'itself', 2 * GiB + CONTEXT_BYTES))
                self.assertEqual(told.available('video'), 5 * GiB)

    def test_a_process_is_counted_once(self):
        room = look(4 * GiB, {VIDEO: 3 * GiB}, [video(), Holder('compile', VIDEO, True)])
        self.assertEqual([row['bytes'] for row in room.held], [3 * GiB, 0])

    def test_never_more_than_the_card_and_no_reading_without_one(self):
        self.assertEqual(look(GiB, {VIDEO: 3 * GiB}, [video(models=9 * GiB)]).available('video'), 8 * GiB)
        for memory in (None, (0, 0), (9, 8), (-1, 8)):
            self.assertIsNone(reckon(memory, {}, [], table=TABLE))

    def test_a_card_that_does_not_answer_gives_none(self):
        with patch('freevideo_engine.background_room.Gpu', side_effect=OSError('no driver')):
            self.assertIsNone(card_room.read('GPU-1', [], page=PAGE))

    def test_a_report_says_how_long_the_reading_took(self):
        from freevideo_engine.diagnostic_resources import card_room as cleaned

        def memory():
            time.sleep(.03)
            return 3 * GiB, 8 * GiB
        gpu = types.SimpleNamespace(memory=memory, processes=lambda: {VIDEO: 3 * GiB}, close=lambda: None)
        with patch('freevideo_engine.background_room.Gpu', return_value=gpu), \
                patch('freevideo_engine.background_room.parents', return_value=TABLE):
            room = card_room.read('GPU-1', [video()], page=PAGE, seconds=5)
        told = cleaned(json.loads(json.dumps(card_room.beside(room, 'video', GiB))))
        self.assertEqual(told['read_ms'], room.read_ms)
        self.assertTrue(30 <= told['read_ms'] < 5000, told['read_ms'])
        self.assertNotIn('read_ms', look(GiB, {}, [video()]).numbers('video'))


class Telling(unittest.TestCase):
    def test_another_process_is_told_who_holds_the_card(self):
        environment = {}
        card_room.tell(environment, [video(), image(idle=False)], page=PAGE)
        self.assertEqual(card_room.told(environment), ([video(), image(idle=False)], PAGE))

    def test_what_cannot_be_read_tells_nothing(self):
        for text in (None, '', '[]', '{"page": 1}', '{"page": "1", "held": []}', '{"page": 1, "held": [["video", "2", true]]}',
                     '{"page": 1, "held": [["game", 2, true]]}', '{"page": 1, "held": [["video", 2]]}'):
            with self.subTest(text=text):
                self.assertEqual(card_room.told({} if text is None else {card_room.ENV: text}), ([], None))

    def test_a_report_gets_names_and_bytes_alone(self):
        from freevideo_engine.diagnostic_resources import card_room as cleaned
        room = look(7 * GiB, {VIDEO: 3 * GiB, IMAGE: 2 * GiB, GAME: GiB}, [video(models=2 * GiB), image()])
        told = card_room.beside(room, 'video', 5 * GiB)
        self.assertEqual((told['available_bytes'], told['decided_bytes'], told['same']), (5 * GiB, 5 * GiB, True))
        self.assertFalse(card_room.beside(room, 'video', 4 * GiB)['same'])
        self.assertEqual(told['expected_bytes'], 5 * GiB)
        self.assertEqual(cleaned(json.loads(json.dumps(told))), told)
        self.assertNotIn(str(GAME), json.dumps(told))
        self.assertEqual(cleaned(dict(told, name='x', held={'game': 1, 'video': 2}))['held'], {'video': 2})
        self.assertEqual((cleaned({}), cleaned('x'), card_room.beside(None, 'video', 1), card_room.beside(room, 'video', None)), ({}, {}, {}, {}))


    def test_a_known_difference_is_not_told_as_one(self):
        # The older figures leave out what a process takes for itself: a video's until its worker is on the card, a picture's always.
        cold = look(GiB, {GAME: GiB}, [video()])
        self.assertEqual(card_room.beside(cold, 'video', 7 * GiB)['available_bytes'], 7 * GiB - CONTEXT_BYTES)
        self.assertTrue(card_room.beside(cold, 'video', 7 * GiB)['same'])
        warm = look(4 * GiB, {VIDEO: 3 * GiB, IMAGE: GiB}, [video(models=2 * GiB), image()])
        self.assertTrue(card_room.beside(warm, 'image', 8 * GiB, whole=True)['same'])       # free, the picture's and the video's
        self.assertFalse(card_room.beside(warm, 'image', 8 * GiB)['same'])
        self.assertFalse(card_room.beside(cold, 'video', 6 * GiB)['same'])                  # a gigabyte nobody explains


class Asking(unittest.TestCase):
    def process(self, pid, ended=False):
        return types.SimpleNamespace(pid=pid, poll=lambda: 0 if ended else None)

    def holders(self, *, active=False, busy=False, ended=False, server=True):
        owner = types.SimpleNamespace(process=self.process(19), active=active)
        pictures = types.SimpleNamespace(process=self.process(IMAGE, ended), busy=lambda: busy)
        page = types.SimpleNamespace(_freevideo_image_gen=pictures) if server else None
        with patch('freevideo_engine.resident_process.OWNER', owner), patch('freevideo_engine.host.server', return_value=page), \
                patch('freevideo_engine.background_compile.COMPILE', types.SimpleNamespace(process=None)):
            return Steward().holders()

    def test_the_steward_knows_who_holds_the_card(self):
        self.assertEqual(self.holders(), [video(), image()])
        self.assertEqual(self.holders(active=True, busy=True), [video(idle=False), image(idle=False)])
        self.assertEqual(self.holders(ended=True), [video()])
        self.assertEqual(self.holders(server=False), [video()])

    def test_a_service_that_cannot_answer_ends_nothing(self):
        broken = types.SimpleNamespace(process=self.process(IMAGE), busy=lambda: 1 / 0)
        page = types.SimpleNamespace(_freevideo_image_gen=broken)
        owner = types.SimpleNamespace(process=None, active=False)
        with patch('freevideo_engine.resident_process.OWNER', owner), patch('freevideo_engine.background_compile.COMPILE',
                                                                            types.SimpleNamespace(process=None)):
            self.assertEqual(Steward().holders(page), [])

    def test_room_answers_for_a_kind_of_work(self):
        found = look(4 * GiB, {VIDEO: 3 * GiB}, [video()])
        with patch.object(Steward, 'holders', return_value=[video()]), patch.object(card_room, 'read', return_value=found) as read:
            self.assertEqual(Steward().room('image', 'GPU-1'), (found, found.available('image')))
            self.assertEqual(read.call_args.args, ('GPU-1', [video()]))
        with patch.object(Steward, 'holders', return_value=[]), patch.object(card_room, 'read', return_value=None):
            self.assertEqual(Steward().room('image'), (None, None))


class Planning(unittest.TestCase):
    def test_a_videos_plan_keeps_both_figures_and_is_made_from_the_old_one(self):
        from freevideo_engine.generate import card_room_beside
        hardware = types.SimpleNamespace(gpu_uuid='GPU-1', vram_free=6 * GiB)
        environment, asked = {}, []
        card_room.tell(environment, [video(idle=False), image(idle=False)], page=PAGE)

        def read(device, held, page):
            asked.append((device, held, page))
            return look(4 * GiB, {VIDEO: 3 * GiB}, held)
        with patch.object(card_room, 'read', read):
            found = card_room_beside(hardware, dict(reclaimable_gpu_bytes=2 * GiB), environment)
            self.assertEqual((found['available_bytes'], found['decided_bytes'], found['same']), (6 * GiB, 6 * GiB, True))
            self.assertEqual(asked, [('GPU-1', [video(idle=False, models=2 * GiB), image(idle=False)], PAGE)])
            self.assertEqual(card_room_beside(hardware, None, {}), {})
        with patch.object(card_room, 'read', side_effect=RuntimeError('x')):
            self.assertEqual(card_room_beside(hardware, None, environment), {})

    def test_the_plan_does_not_wait_for_the_reading(self):
        import threading
        from freevideo_engine import generate
        go, row = threading.Event(), {}
        with patch.object(generate, 'card_room_beside', side_effect=lambda *a: go.wait(5) and dict(same=True)):
            thread = generate.note_card_room(row, None, None, {})
            self.assertEqual(row, dict(card_room={}))
            go.set()
            thread.join(5)
        self.assertEqual(row, dict(card_room=dict(same=True)))

    def test_a_picture_has_its_figure_while_the_driver_hangs_over_the_reading(self):
        import threading
        import time
        from freevideo_engine.image_gen.service import Service
        go, asked = threading.Event(), threading.Event()

        def slow():
            asked.set()
            go.wait(5)
            return {}
        gpu = types.SimpleNamespace(memory=lambda: (3 * GiB, 8 * GiB), processes=slow, close=lambda: None)
        service = types.SimpleNamespace(process=None, budget_reading=threading.local(), unified_total=lambda machine: None)
        service.note_card_room = lambda *a: Service.note_card_room(service, *a)
        with patch('freevideo_engine.background_room.Gpu', return_value=gpu), patch.object(Steward, 'holders', return_value=[]), \
                patch('freevideo_engine.resident_process.OWNER', types.SimpleNamespace(process=None, active=False)), \
                patch('freevideo_engine.background_compile.COMPILE', types.SimpleNamespace(process=None)):
            self.assertEqual(Service.memory_budget(service, dict(gpu_uuid='GPU-1')), 5 * GiB)
            self.assertTrue(asked.wait(5))
            kept = dict(service.budget_reading.value)       # as preflight hands it on
            self.assertEqual((kept['budget_bytes'], kept['card_room']), (5 * GiB, {}))
            go.set()
            for _ in range(500):
                if kept['card_room']:
                    break
                time.sleep(.01)
        self.assertEqual((kept['card_room']['decided_bytes'], kept['card_room']['same']), (5 * GiB, True))


if __name__ == '__main__':
    unittest.main()
