"""The card's one account (freevideo_engine/room) with a card and a Windows that are made up, and who still reads or limits the card by themselves."""
import ast
import contextlib
import importlib.util
import os
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

from freevideo_engine import room
from freevideo_engine.room import budget, pace

G = 2**30
ROOT = Path(__file__).resolve().parent.parent
OWN = ('mem_get_info', 'set_per_process_memory_fraction', 'AdapterMemory')
# Calls outside of room/. They only get fewer: what goes over to the room takes its number down in the same change, and nothing new comes in.
LEFT = {'backends/mps.py': 1, 'image_gen/image_runner.py': 1}       # the Mac's: its memory is one for everything


class Full(RuntimeError):
    pass


class Card:
    """24 GiB. `used`: by other programs; `budget`: what Windows gives this process, None: it does not say; `own`: used outside of the allocator."""
    def __init__(self, used=0, budget=None, own=0):
        self.total, self.used, self.budget, self.own, self.reserved, self.share, self.asked, self.moved, self.cached, self.out = 24 * G, used, budget, own, 0, 1., 0, 0, 0, 0
        self.there = True

    def sample(self):
        self.asked += 1
        if self.budget is None:
            raise OSError('QueryVideoMemoryInfo failed')
        return {'local': dict(budget_bytes=self.budget, usage_bytes=self.reserved + self.own - self.out), 'nonlocal': dict(budget_bytes=32 * G, usage_bytes=self.moved)}

    def take(self, size):
        if self.reserved + size > self.total * self.share + 1:
            raise Full('CUDA out of memory')
        self.reserved += size

    def empty(self):
        self.reserved, self.cached = self.reserved - self.cached, 0

    def set(self, share, device=None):
        self.share = share

    def torch(self):
        cuda = types.SimpleNamespace(
            is_available=lambda: self.there, current_device=lambda: 0, device=lambda number: contextlib.nullcontext(), OutOfMemoryError=Full,
            mem_get_info=lambda device=None: (self.total - self.used - self.reserved, self.total), memory_reserved=lambda device=None: self.reserved,
            memory_allocated=lambda device=None: self.reserved - self.cached, get_per_process_memory_fraction=lambda device=None: self.share,
            set_per_process_memory_fraction=self.set, empty_cache=self.empty, memory=types.SimpleNamespace(host_memory_stats=lambda: {'allocated_bytes.current': G}))
        return types.SimpleNamespace(cuda=cuda, device=lambda name: types.SimpleNamespace(type=str(name).split(':')[0], index=int(name.split(':')[1]) if ':' in str(name) else None))


@contextlib.contextmanager
def on(card, system='nt'):
    def clear():
        for one in (budget._readers, budget._limits, budget._open, budget._told, budget._wrong, budget._seen, pace._thread.__dict__):
            one.clear()
        budget.locked[0], budget.whole_card[0] = 0, None
    clear()
    torch = card.torch()
    with mock.patch.object(budget, '_torch', lambda: torch), mock.patch.object(budget, 'os', types.SimpleNamespace(name=system)), \
            mock.patch('freevideo_engine.room.windows.AdapterMemory', lambda: card):
        yield card
    clear()


class Budget(unittest.TestCase):
    def test_the_least_of_what_all_say(self):
        with on(Card(used=2 * G, budget=10 * G, own=G // 2)) as card:
            card.reserved = 3 * G
            self.assertEqual(room.left(), 10 * G - 3 * G - G // 2)
            room.whole_card[0] = lambda number: 4 * G
            self.assertEqual(room.left(), 4 * G)
            room.whole_card[0] = lambda number: None
            card.budget = G                         # never less than nothing
            self.assertEqual(room.left(), 0)
            card.budget = 90 * G
            self.assertEqual(room.left(), 19 * G)

    def test_nobody_says_so_nothing_changes(self):
        for system, given in (('posix', 5 * G), ('nt', None), ('nt', 0)):
            with self.subTest(system=system, given=given), on(Card(used=2 * G, budget=given), system) as card:
                self.assertEqual(room.left(), 22 * G)
                with room.limited(), room.pace.guard(give=self.fail):
                    room.beat('sample', 1)
                    self.assertEqual((card.share, room.held(), room.let_go(), room.hold(), room.facts()), (1., False, False, None, {}))
                self.assertLessEqual(card.asked, budget.WRONG if given is None else 99)
        with on(Card()):
            self.assertEqual((room.left('cpu'), room.most('cpu'), room.hold('cpu'), room.ask(9 * G, 'cpu'), room.let_go('cpu')), (None, None, None, True, False))

    def test_a_card_is_named_and_there_is_none(self):
        with on(Card()) as card:
            card.there = False
            with room.limited('cuda', keep=G), room.pace.guard(device='cuda'):
                room.beat('sample', 1)
                self.assertEqual((room.left('cuda'), room.held('cuda'), room.ask(9 * G, 'cuda'), room.let_go('cuda')), (None, False, True, False))

    def test_no_more_is_taken_than_there_is(self):
        with on(Card(budget=8 * G, own=G // 2)) as card:
            card.reserved = 2 * G
            self.assertEqual(room.hold(keep=G), 6 * G + G // 2)
            card.take(4 * G)
            with self.assertRaises(Full) as full:
                card.take(G)
            self.assertTrue(room.card_full(full.exception))
            card.budget = 12 * G                    # the other program went; `keep` is remembered
            self.assertEqual(room.hold(), 10 * G + G // 2)
            room.off()
            self.assertEqual(card.share, 1.)

    def test_what_a_person_allows_counts_everywhere(self):
        for system, given in (('posix', None), ('nt', None), ('nt', 20 * G)):
            with self.subTest(system=system, given=given), on(Card(budget=given), system) as card:
                with room.limited(cap=6 * G):
                    self.assertEqual((round(card.share * 24), room.most()), (6, 6 * G))
                    room.let_go()
                    self.assertEqual(round(card.share * 24), 6)
                self.assertEqual(card.share, 1.)

    def test_a_limit_from_outside_stays(self):
        with on(Card(budget=20 * G)) as card:
            card.share = .25
            with room.limited():
                self.assertEqual((card.share, room.most()), (.25, 6 * G))
            self.assertEqual(card.share, .25)

    def test_what_is_seen_in_the_picture_does_not_go_by_who_else_is_there(self):
        for used, given in ((0, 24 * G), (20 * G, 3 * G)):
            with on(Card(used=used, budget=given)):
                room.hold()
                self.assertEqual(room.most(), 24 * G)

    def test_let_go_until_the_work_is_over(self):
        with on(Card(budget=G)) as card:
            with self.assertRaises(ValueError), room.limited():
                self.assertLess(card.share, .1)
                self.assertTrue(room.let_go())
                self.assertEqual((card.share, room.hold(), card.share, room.let_go()), (1., None, 1., False))
                raise ValueError
            self.assertEqual((card.share, room.held()), (1., False))
            self.assertIsNotNone(room.hold())

    def test_asking_gives_back_first_and_never_refuses(self):
        with on(Card(budget=8 * G)) as card:
            card.reserved, card.cached = 6 * G, 2 * G
            self.assertTrue(room.ask(4 * G, give=self.fail))        # the cache counts
            asked = []

            def give(size):
                asked.append(size)
                card.reserved -= size
                return size
            self.assertTrue(room.ask(5 * G, give=give))
            self.assertEqual(asked, [G])
            self.assertFalse(room.ask(30 * G, give=lambda size: 0))
            self.assertFalse(room.ask(30 * G))

    def test_what_was_moved_out_counts_as_ours_and_is_no_room(self):
        """6 GiB are ours, 3 of them moved out already, 4 are given: the limit is the 4, not 4 and the 3 again."""
        with on(Card(budget=4 * G)) as card:
            card.reserved, card.out = 6 * G, 3 * G
            self.assertEqual((room.left(), room.share(keep=G // 4), room.hold(keep=G // 4)), (0, 4 * G - G // 4, 4 * G - G // 4))

    def test_the_limit_is_not_lowered_for_other_programs_twice(self):
        """They are in Windows' budget already; what stays on the card goes by the whole card."""
        with on(Card(budget=7 * G)) as card:
            card.reserved = G
            room.whole_card[0] = lambda number: 4 * G
            self.assertEqual((room.left(), room.share(), card.share), (4 * G, 7 * G, 1.))      # only said, not set
            self.assertEqual(room.hold(), 7 * G)
            self.assertFalse(room.ask(5 * G))
            self.assertEqual(room.share(cap=3 * G), 3 * G)
        with on(Card(), 'posix'):
            self.assertEqual((room.share(), room.share(cap=G), room.share('cpu', cap=G)), (None, G, None))

    def test_one_inside_another(self):
        for system in ('posix', 'nt'):
            with self.subTest(system=system), on(Card(budget=12 * G), system) as card:
                with room.limited(cap=8 * G):
                    with room.limited():
                        self.assertEqual((round(card.share * 24), room.most()), (8, 8 * G))
                        self.assertFalse(system == 'posix' and room.let_go())
                    with room.limited(cap=6 * G):
                        self.assertEqual(round(card.share * 24), 6)
                    with room.limited(cap=20 * G):
                        self.assertEqual(round(card.share * 24), 8)
                    self.assertEqual((round(card.share * 24), room.held(), room.most()), (8, True, 8 * G))
                self.assertEqual((card.share, room.held()), (1., False))

    def test_windows_says_nothing_for_a_moment(self):
        with on(Card(budget=8 * G)) as card, room.limited():
            for given in (None, 0):
                card.budget = given
                self.assertEqual(room.hold(), 8 * G)                # as it was
            card.budget = 10 * G
            self.assertEqual(room.hold(), 10 * G)
            card.budget = None
            for _ in range(9):
                room.read()
            card.budget = 20 * G
            self.assertEqual((room.read(), room.hold()), (None, 10 * G))
            self.assertTrue(room.let_go())                          # and it can still be let go of
            self.assertEqual(card.share, 1.)

    def test_what_was_moved_out_is_said_once(self):
        with on(Card(budget=8 * G)) as card:
            room.locked[0] = 3 * G
            card.reserved, card.moved = 7 * G, 4 * G
            room.look()
            card.budget, card.moved = 6 * G, 6 * G
            room.look()
            card.budget, card.moved, card.reserved = 8 * G, 4 * G, G
            self.assertEqual(room.facts(), dict(budget_bytes=6 * G, used_bytes=7 * G, over_bytes=G, shared_bytes=6 * G, moved_bytes=2 * G))
            self.assertEqual(room.facts()['moved_bytes'], 0)        # what we locked ourselves is not counted


class Whole(unittest.TestCase):
    def test_the_whole_card_is_read_by_one_reader_and_one_that_never_answers_is_left_alone(self):
        opened, closed, answers = [], [], [5 * G, OSError('lost'), 6 * G]

        class Reader:
            def __init__(self, name):
                opened.append(name)

            def free(self):
                said = answers.pop(0) if answers else OSError('gone')
                if isinstance(said, Exception):
                    raise said
                return said

            def close(self):
                closed.append(1)
        torch = types.SimpleNamespace(cuda=types.SimpleNamespace(get_device_properties=lambda card: types.SimpleNamespace(uuid='1-2')))
        with mock.patch.object(budget, '_torch', lambda: torch), mock.patch.dict(budget._cards, clear=True), \
                mock.patch('freevideo_engine.room.windows.WholeCard', Reader):
            self.assertEqual([budget._whole(0) for _ in range(3)], [5 * G, None, 6 * G])
            self.assertEqual((opened, closed), (['1-2'] * 2, [1]))      # kept open, and found anew after an error
            self.assertEqual({budget._whole(0) for _ in range(20)}, {None})
            self.assertEqual(len(opened), 1 + budget.WRONG)


class Least(unittest.TestCase):
    def test_a_limit_is_not_below_what_is_held_but_for_a_cap(self):
        with on(Card(budget=12 * G)) as card:
            card.reserved = 10 * G
            with room.limited():
                card.budget = 8 * G
                self.assertEqual((room.hold(), room.hold(least=10 * G), room.hold()), (8 * G, 10 * G, 8 * G))
                card.budget = 11 * G
                self.assertEqual(room.hold(least=10 * G), 11 * G)       # what there is, where it is more
            with room.limited(cap=9 * G):
                self.assertEqual(room.hold(least=10 * G), 9 * G)        # what the person allows stays


class Pace(unittest.TestCase):
    def test_another_program_comes_and_goes(self):
        with on(Card(budget=12 * G)) as card:
            asked, clock = [], [0.]

            def give(size, most=3 * G):
                asked.append(size)
                back = min(size, most, card.reserved - 6 * G)
                card.reserved -= back
                return back
            card.reserved = 10 * G
            with room.limited(), room.pace.guard(give=give) as guard:
                guard.clock = lambda: clock[0]

                def beats(*units, seconds=1.):
                    for unit in units:
                        clock[0] += seconds
                        room.beat('sample', unit, 'layer')
                beats(1)
                self.assertEqual(asked, [])
                card.budget = 8 * G                                 # in the middle of a step
                beats(2, seconds=.5)
                # At once: it is held to the budget, and would end at its next allocation while weights could still go.
                self.assertEqual((asked, card.reserved), ([2 * G], 8 * G))
                self.assertEqual(round(card.share * card.total), 8 * G + G // 2)        # a little more, as there may be more to give
                beats(4, 5)
                self.assertEqual((asked, card.reserved, guard.gave), ([2 * G], 8 * G, 2 * G))
                with self.assertRaises(Full):
                    card.take(G)
                card.budget = 5 * G
                beats(*range(8, 16))
                self.assertEqual(asked[:3], [2 * G, 3 * G, G])
                del asked[3:]
                beats(*range(16, 36), seconds=.1)                   # nothing more to give: not asked for at every piece
                self.assertLessEqual(len(asked), 5)
                card.budget, before = 12 * G, len(asked)            # it has gone
                beats(40)
                card.take(4 * G)
                self.assertEqual(len(asked), before)
            self.assertEqual(card.share, 1.)
            room.beat('sample', 11)                                 # without a guard: nothing

    def test_the_inner_guard_counts(self):
        with on(Card(budget=2 * G)) as card:
            card.reserved = 3 * G

            def give(size):
                card.reserved -= size
                return size
            with room.limited(), room.pace.guard(give=self.fail):
                with room.pace.guard(give=give) as inner:
                    now = [0.]
                    inner.clock = lambda: now[0]
                    for now[0] in (0., 3., 6.):
                        room.beat('decode', 1)
                self.assertEqual(inner.gave, G)
            self.assertEqual(pace._thread.now, [])

    def test_small_pieces_are_not_read_one_by_one(self):
        with on(Card(budget=12 * G)) as card, room.limited(), room.pace.guard() as guard:
            guard.clock, before = lambda: 1., card.asked
            for unit in range(1000):
                room.beat('sample', unit, 'layer')
            self.assertLessEqual(card.asked - before, 2)


class Alone(unittest.TestCase):
    def test_it_needs_nothing_of_the_engine_and_no_torch_to_be_imported(self):
        """Programs of another environment load this folder by its path. pieces.py is for those that move weights, and every one of them has numpy and psutil."""
        PIECES = {'atexit', 'collections', 'json', 'mmap', 'numpy', 'psutil', 'struct', 'sys', 'weakref'}
        for path in (ROOT / 'freevideo_engine' / 'room').glob('*.py'):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                if isinstance(node, ast.ImportFrom):
                    self.assertTrue(node.level == 1 and (node.module or 'pace') in ('budget', 'disk', 'judge', 'memory', 'pace', 'stays', 'windows') or path.name in ('pieces.py', 'disk.py', 'memory.py') and node.level == 0 and node.module in ('concurrent.futures', 'ctypes', 'pathlib'), (path.name, node.module))
                if isinstance(node, ast.Import):
                    self.assertLessEqual({one.name for one in node.names}, {'contextlib', 'ctypes', 'errno', 'msvcrt', 'ntpath', 'os', 'platform', 're', 'statistics', 'threading', 'time', 'torch', 'uuid'} | (PIECES if path.name == 'pieces.py' else set()), path.name)
        code = ('import importlib.util,sys\nfolder=sys.argv[1]\n'
                'spec=importlib.util.spec_from_file_location("another",folder+"/__init__.py",submodule_search_locations=[folder])\n'
                'found=importlib.util.module_from_spec(spec); sys.modules["another"]=found; spec.loader.exec_module(found)\n'
                'import another.windows\nassert "torch" not in sys.modules and "freevideo_engine" not in sys.modules\nfound.beat("decode",1)\nprint(found.GB)')
        said = subprocess.run([sys.executable, '-I', '-B', '-c', code, str(ROOT / 'freevideo_engine' / 'room')], capture_output=True, text=True, timeout=60)
        self.assertEqual(said.stdout.strip(), '1000000000.0', said.stderr)

    def test_a_bare_figure_and_a_limit_for_work_with_an_account_of_its_own(self):
        seen = []
        torch = types.SimpleNamespace(cuda=types.SimpleNamespace(mem_get_info=lambda *card: (5 * G if card else 3 * G, 8 * G), set_per_process_memory_fraction=seen.append))
        self.assertEqual((room.free(torch=torch), room.free(1, torch=torch), room.size(torch=torch)), (3 * G, 5 * G, 8 * G))
        room.allow(6 * G, 8 * G, torch=torch)
        room.allow(None, torch=torch)
        self.assertEqual(seen, [.75, 1.])

    def test_one_reading_leaves_nothing_open(self):
        from freevideo_engine.room import windows
        for fails in (None, OSError('closed')):
            reader = mock.Mock(sample=mock.Mock(return_value={'local': {}}), close=mock.Mock(side_effect=fails))
            with self.subTest(fails=fails), mock.patch.object(windows, 'AdapterMemory', return_value=reader):
                self.assertEqual(windows.once(), {'local': {}})
                reader.close.assert_called_once_with()
        reader = mock.Mock(sample=mock.Mock(side_effect=OSError('no answer')))
        with mock.patch.object(windows, 'AdapterMemory', return_value=reader), self.assertRaisesRegex(OSError, 'no answer'):
            windows.once()
        reader.close.assert_called_once_with()

    def test_nobody_else_reads_or_limits_the_card(self):
        found, engine = {}, ROOT / 'freevideo_engine'
        for folder, folders, names in os.walk(engine):
            folders[:] = [name for name in folders if name not in ('app_dist', '__pycache__') and Path(folder, name) != engine / 'room']
            for name in names:
                if name.endswith('.py'):
                    path = Path(folder, name)
                    text = path.read_text(encoding='utf-8')
                    if not any(word in text for word in OWN):
                        continue
                    count = sum(isinstance(node, ast.Call) and getattr(node.func, 'attr', getattr(node.func, 'id', None)) in OWN for node in ast.walk(ast.parse(text)))
                    if count:
                        found[path.relative_to(engine).as_posix()] = count
        more = {name: n for name, n in found.items() if n > LEFT.get(name, 0)}
        self.assertEqual(more, {}, 'ask freevideo_engine.room instead')
        self.assertEqual(found, LEFT, 'fewer than before: take the number down here as well')


if __name__ == '__main__':
    unittest.main()
