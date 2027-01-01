"""PyTorch for Windows is built without Flash Attention, and a look at the kernels may find none at all. What a level of a video model asks
for does not depend on it, except for the model that is computed with these kernels: that one takes another."""
import itertools
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from freevideo_engine import accel_code, accel_page, accel_use, chosen_video_model, levels, video_request
from freevideo_engine.accel_bench import Bench
from freevideo_engine.accel_page import Page
from freevideo_engine.schemes import read

EVERY, WINDOWS = ['cudnn', 'sage2', 'torch-flash'], ['cudnn', 'sage2']
FAMILIES = chosen_video_model._families()
OTHERS = [family for family in FAMILIES if family != read.OWN]


def computer(kernels, arch='ada'):
    return dict(vendor='nvidia', arch=arch, installed='int8', kernels=kernels)


class WindowsKernels(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.now = computer(EVERY)
        for one in (mock.patch.object(accel_use, 'machine', lambda root, wait=None: self.now), mock.patch.object(accel_use, 'shown', lambda: True)):
            one.start()
            self.addCleanup(one.stop)

    def levels(self, family):
        return {row['id']: row for row in levels.here(self.root, family=family).listing()['levels']}

    def steps(self, family):
        return {(name, own): levels.video_steps(self.root, name, family, own) for name in (*levels.BUILT_IN, 'gone') for own in (None, 5, 8, 12, 16, 40)}

    def test_every_level_of_every_video_model_can_be_used_and_is_made_the_same_way(self):
        self.assertTrue(OTHERS)
        for family, arch in itertools.product(FAMILIES, ('ampere', 'ada', 'blackwell')):
            self.now = computer(EVERY, arch)
            usual, steps = self.levels(family), self.steps(family)
            self.assertTrue(usual and all(row['usable'] for row in usual.values()), family)
            for kernels in (WINDOWS, *([['cudnn'], [], None] if family != read.OWN else [])):
                with self.subTest(family=family, arch=arch, kernels=kernels):
                    self.now = computer(kernels, arch)
                    now = self.levels(family)
                    self.assertEqual([(name, row['usable'], row['why']) for name, row in now.items()], [(name, True, None) for name in usual])
                    self.assertEqual(self.steps(family), steps)
                    # The engine's own model names the kernel it takes only where that is not the first of its list.
                    said = lambda rows: {name: {key: value for key, value in row['request'].items() if family != read.OWN or key != 'attention'} for name, row in rows.items()}
                    self.assertEqual(said(now), said(usual))

    def test_the_speed_page_offers_every_level_of_every_video_model(self):
        for family in FAMILIES:
            page = Page(self.root, family=family)
            page.fact(dict(machine=computer(WINDOWS)))
            page.fact(dict(estimate=dict(machine=dict(vram_gb=8), records=[], models={})))
            page.poll()
            names = [row['id'] for row in page.view()['sets'] if not row.get('own')]
            self.assertEqual(names, list(levels.offered(page.data, family)))
            for name in names:
                with self.subTest(family=family, level=name):
                    page.wear(name)
                    view = page.view()
                    self.assertEqual(view['level'], name)
                    self.assertNotEqual(view['apply']['state'], 'cannot', view['apply'])
                    self.assertIsNone(page.bench.unfilled())
                    self.assertTrue([row for row in view['layers'] if row['slots'][0].startswith('attention')])

    def test_a_code_made_with_every_kernel_is_read_the_same_without(self):
        for family in OTHERS:
            data = read.load(family=family)
            there, here = Bench(data, computer(EVERY)), Bench(data, computer(WINDOWS))
            for name in levels.offered(data, family):
                with self.subTest(family=family, level=name):
                    stack = there.ready_made(name)
                    self.assertEqual(here.ready_made(name), stack)
                    self.assertEqual(accel_page.as_request(data, stack, here.machine), accel_page.as_request(data, stack, there.machine))
                    self.assertIn('attention/torch-flash', [entry['id'] for entry in stack])        # the name that saved levels have
                    text, _ = accel_code.write(data, stack, '')
                    self.assertEqual(accel_code.write(data, here.ready_made(name), '')[0], text)

    def test_steps_never_go_without_the_way_they_are_made(self):
        # The levels of this computer cannot be read at all, or the one asked for is gone: as the model came, the few-steps file with its steps.
        for family in OTHERS:
            about = dict(id=family, steps=dict(usual=8))
            asked = [dict(level=name, **(dict(sampling=dict(base_steps=own)) if own else {})) for name in ('light', 'high', 'max', 'gone') for own in (None, 5, 8, 12, 16)]
            ways = [video_request._way(about, value) for value in asked]
            self.assertTrue(all(options for _, options in ways))
            self.assertTrue(ways[0][1]['lora'])
            stamped = [self.stamped(family, own) for own in (None, 8, 16)]
            for broken in (mock.patch.object(levels, 'here', side_effect=OSError('made up')), mock.patch.object(levels.Levels, 'listing', lambda self, kept=None: dict(levels=[]))):
                with self.subTest(family=family), broken, self.assertLogs(level='WARNING') if broken.attribute == 'here' else mock.MagicMock():
                    self.assertEqual([video_request._way(about, value) for value in asked], ways)
                    self.assertEqual([self.stamped(family, own) for own in (None, 8, 16)], stamped)

    def stamped(self, family, own):
        inputs = dict(video_model=family, **(dict(base_steps=own) if own else {}))
        accel_use._of_model(inputs, self.root, {}, dict(inputs=inputs))
        self.assertTrue(inputs['video_options'])
        return inputs


if __name__ == '__main__':
    unittest.main()
