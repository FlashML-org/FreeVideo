"""CPU admission for candidate cross-pass media residency; no capacity claim."""
import hashlib
import contextlib
from contextlib import ExitStack, redirect_stdout
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import torch

from freevideo_engine import macos_compute, macos_stages
from freevideo_engine.geometry import geometry
from freevideo_engine.macos_runtime import conditioning_tokens, load_conditioning
from freevideo_engine.two_pass import plan
from tests import test_macos_media as media
from tests.test_macos_references import references
from tests import test_macos_shared_residency as shared


class MediaResidencyAdmissionTests(unittest.TestCase):
    def admit(self, path, target, task, budget=96, mode='request'):
        value = dict(task=task, conditioning=str(path), canvas=target,
                     sampling=plan(target, task=task),
                     resources={'sampling_lifetime': mode, 'allocator_capacity_bytes': 192 * 2**30})
        engine = SimpleNamespace(policy=dict(enforced=True, effective_allocator_limit_bytes=budget * 2**30))
        return macos_stages.joined_admission(engine, value)

    def test_keyframe_counts_follow_both_canvases_and_preserve_input(self):
        for anchors in (('first',), ('last',), ('first', 'last')):
            with self.subTest(anchors=anchors), tempfile.TemporaryDirectory() as folder:
                path, value, target = media.MacKeyframeTests().fixture(folder, anchors)
                before = hashlib.sha256(path.read_bytes()).hexdigest()
                sampling = plan(target, task=value['task'])
                for budget in (8, 16, 24, 48, 96, 192):
                    result = self.admit(path, target, value['task'], budget)
                    self.assertTrue(result['selected'])  # explicit diagnostic selection
                    for phase, key in (('first-pass', 'first'), ('refinement', 'second')):
                        canvas = sampling[key]
                        row = result['phases'][phase]
                        expected = len(anchors) * (canvas['width'] // 32) * (canvas['height'] // 32)
                        self.assertEqual(row['packed_rows']['reference_video'], expected)
                        self.assertEqual(row['packed_rows']['reference_audio'], 0)
                        self.assertEqual(row['packed_rows']['text'], 2)
                        self.assertEqual(row['budget_bytes'], budget * 2**30)
                        if budget >= 96:
                            self.assertEqual(row['retained_layers'], 50)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_automatic_keyframes_use_enforced_budget_and_actual_rows(self):
        for anchors in (('first',), ('last',), ('first', 'last')):
            with self.subTest(anchors=anchors), tempfile.TemporaryDirectory() as folder:
                path, value, target = media.MacKeyframeTests().fixture(folder, anchors)
                before = hashlib.sha256(path.read_bytes()).hexdigest()
                for budget in (4, 8, 12, 24, 48, 96, 192):
                    explicit = self.admit(path, target, value['task'], budget)
                    automatic = self.admit(path, target, value['task'], budget, mode='auto')
                    self.assertEqual(automatic['phases'], explicit['phases'])
                    self.assertEqual(automatic['budget_bytes'], budget * 2**30)
                    self.assertEqual(automatic['selected'], automatic['eligible'])
                    if budget <= 8:
                        self.assertFalse(automatic['selected'])
                    if budget >= 96:
                        self.assertTrue(automatic['selected'])
                        self.assertTrue(all(row['retained_layers'] == 50 for row in automatic['phases'].values()))
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_automatic_references_use_both_pass_workspaces(self):
        for task, refs, nv, na in references():
            with self.subTest(task=task), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'conditioning.pt'
                target = geometry(1344, 768, frames=243)
                torch.save(dict(task=task, prompt_embeds=torch.ones(3, 5120, dtype=torch.bfloat16),
                    text_token_tags=torch.tensor([1, 0, 1]) if nv else torch.ones(3, dtype=torch.long),
                    references=refs, width=1344, height=768), path)
                before = hashlib.sha256(path.read_bytes()).hexdigest()
                for budget in (4, 8, 12, 24, 48, 96, 192):
                    automatic = self.admit(path, target, task, budget, mode='auto')
                    self.assertEqual(automatic['selected'], all(row['fits'] and row['retained_layers'] > 0
                        for row in automatic['phases'].values()))
                    for row in automatic['phases'].values():
                        self.assertEqual(row['packed_rows']['reference_video'], nv)
                        self.assertEqual(row['packed_rows']['reference_audio'], na)
                        self.assertEqual(row['budget_bytes'], budget * 2**30)
                    if budget <= 8:
                        self.assertFalse(automatic['selected'])
                    if budget >= 96:
                        self.assertTrue(automatic['selected'])
                        self.assertTrue(all(row['retained_layers'] == 50 for row in automatic['phases'].values()))
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_arbitrary_image_video_audio_rows_survive_both_pass_plans(self):
        for task, refs, nv, na in references():
            with self.subTest(task=task), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'conditioning.pt'
                target = geometry(1344, 768, frames=243)
                torch.save(dict(task=task, prompt_embeds=torch.ones(3, 5120, dtype=torch.bfloat16),
                    text_token_tags=torch.tensor([1, 0, 1]) if nv else torch.ones(3, dtype=torch.long),
                    references=refs, width=1344, height=768), path)
                before = hashlib.sha256(path.read_bytes()).hexdigest()
                for budget in (8, 16, 24, 48, 96, 192):
                    result = self.admit(path, target, task, budget)
                    for phase, key in (('first-pass', 'first'), ('refinement', 'second')):
                        row = result['phases'][phase]
                        self.assertEqual(row['packed_rows']['reference_video'], nv)
                        self.assertEqual(row['packed_rows']['reference_audio'], na)
                        self.assertEqual(row['packed_rows']['text'], 3)
                        canvas = geometry(**plan(target, task=task)[key])
                        _, _, conditions = load_conditioning(path, 'cpu', task=task, canvas=canvas, target=target)
                        canvas.update(conditioning_tokens(task, canvas, conditions))
                        self.assertEqual(row['packed_rows'], macos_compute.sequence_tokens(canvas, 3))
                        if budget >= 96:
                            self.assertEqual(row['retained_layers'], 50)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_reference_rows_raise_workspace_estimate_and_reduce_residency(self):
        sampling = plan(geometry(1344, 768, frames=243))
        plain = macos_compute.shared_sampling_plan(96 * 2**30, sampling, 1500)
        refs = {phase: dict(reference_video_tokens=100000, reference_audio_tokens=500)
                for phase in ('first-pass', 'refinement')}
        media = macos_compute.shared_sampling_plan(96 * 2**30, sampling, 1500, phase_reference_tokens=refs)
        for phase in refs:
            self.assertEqual(media['phases'][phase]['packed_rows']['total'],
                             plain['phases'][phase]['packed_rows']['total'] + 100500)
            self.assertGreater(media['phases'][phase]['estimated_working_bytes'],
                               plain['phases'][phase]['estimated_working_bytes'])
            self.assertLessEqual(media['phases'][phase]['retained_layers'], plain['phases'][phase]['retained_layers'])

    def test_missing_unknown_negative_or_noninteger_counts_are_rejected(self):
        sampling = plan(geometry(512, 512, frames=39))
        for bad in ([], {}, {'first-pass': {}}, {'first-pass': {}, 'refinement': {'bad': 3}},
                    {'first-pass': [], 'refinement': {}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                macos_compute.shared_sampling_plan(12 * 2**30, sampling, 3, phase_reference_tokens=bad)
        for bad in (-1, True, 1.5, '12'):
            rows = {'first-pass': {'reference_video_tokens': bad}, 'refinement': {}}
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                macos_compute.shared_sampling_plan(12 * 2**30, sampling, 3, phase_reference_tokens=rows)

    def test_invalid_actual_conditioning_cannot_enter_shared_sampling(self):
        with tempfile.TemporaryDirectory() as folder:
            path, value, target = media.MacKeyframeTests().fixture(folder, ('first',))
            for change in (dict(text_token_tags=torch.ones(2, dtype=torch.long)),
                           dict(keyframe_anchors=['last']), dict(condition_latents=[])):
                torch.save(dict(value, **change), path)
                for mode in ('request', 'auto'):
                    with self.subTest(change=tuple(change), mode=mode), self.assertRaises(ValueError):
                        self.admit(path, target, value['task'], mode=mode)

    def test_unenforced_allocator_and_mutating_prompt_count_fail(self):
        value = dict(task='i2va', conditioning='fixture', canvas=geometry(512, 512, frames=39),
                     sampling=plan(geometry(512, 512, frames=39), staged=True), resources={'sampling_lifetime': 'request'})
        with self.assertRaisesRegex(ValueError, 'enforced'):
            macos_stages.joined_admission(SimpleNamespace(policy={}), value)
        engine = SimpleNamespace(policy=dict(enforced=True, effective_allocator_limit_bytes=96 * 2**30))
        anchors = (('first',), [torch.ones(1)])
        with patch('freevideo_engine.macos_runtime.load_conditioning', side_effect=[
                (torch.ones(2, 5120), None, anchors), (torch.ones(3, 5120), None, anchors)]), \
                self.assertRaisesRegex(ValueError, 'row count changed'):
            macos_stages.joined_admission(engine, value)

    def test_zero_reference_counts_preserve_plain_text_plan(self):
        sampling = plan(geometry(1344, 768, frames=243))
        empty = {'first-pass': {}, 'refinement': {}}
        for budget in (8, 16, 24, 48, 96, 192):
            self.assertEqual(macos_compute.shared_sampling_plan(budget * 2**30, sampling, 1500),
                macos_compute.shared_sampling_plan(budget * 2**30, sampling, 1500, phase_reference_tokens=empty))


class MediaResidencyExecutionTests(unittest.TestCase):
    def compare(self, device):
        target = geometry(544, 960, frames=39)
        fixtures = [(task, refs) for task, refs, _, _ in references()]
        for anchors in (('first',), ('last',), ('first', 'last')):
            with tempfile.TemporaryDirectory() as folder:
                path, value, _ = media.MacKeyframeTests().fixture(folder, anchors)
                fixtures.append((value['task'], path.read_bytes()))
        for task, fixture in fixtures:
            with self.subTest(task=task), tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / 'conditioning.pt'
                if isinstance(fixture, bytes):
                    path.write_bytes(fixture)
                else:
                    _, _, nv, _ = next(row for row in references() if row[0] == task)
                    torch.save(dict(task=task, prompt_embeds=torch.ones(3, 5120, dtype=torch.bfloat16),
                        text_token_tags=torch.tensor([1, 0, 1]) if nv else torch.ones(3, dtype=torch.long),
                        references=fixture, width=target['width'], height=target['height']), path)
                before = hashlib.sha256(path.read_bytes()).hexdigest()
                outputs, calls = [], []
                for reuse in (False, True):
                    engine = shared.SharedSamplingTests().fixture(folder, device=device)
                    engine.task, engine.canvas = task, target
                    phase_inputs = []
                    def sample(model, prompt, tags, frames, steps, seed, requested_device,
                               *, step_seconds, conditions, initial_latents=None, refine_steps=None, refine_schedule=None):
                        phase_inputs.append((prompt.cpu().clone(), tags.cpu().clone(), conditions, seed))
                        x = (initial_latents[0].to(device) if initial_latents is not None else
                             torch.arange(4, device=device).reshape(1, 4).to(torch.bfloat16) / 8)
                        audio = initial_latents[1].to(device) if initial_latents is not None else x.clone()
                        for _ in range(refine_steps if initial_latents is not None else steps):
                            for layer in model.transformer_blocks:
                                x = layer(x)
                            engine.backend.synchronize()
                            step_seconds.append(.001)
                        return x, audio
                    def conditions_on_backend(conditioning, unused_device, **options):
                        return load_conditioning(conditioning, device, **options)
                    try:
                        with ExitStack() as stack, redirect_stdout(io.StringIO()):
                            stack.enter_context(patch('freevideo_engine.macos_runtime.load_conditioning', conditions_on_backend))
                            # The miniature layers have no published modulation tables to load.
                            stack.enter_context(patch('freevideo_engine.refine_schedule.modulation',
                                side_effect=lambda *a: contextlib.nullcontext(None)))
                            stack.enter_context(patch('src.inference.render.generate_latents', sample))
                            stack.enter_context(patch('freevideo_engine.reference_sampler.generate_latents', sample))
                            stack.enter_context(patch('freevideo_engine.refine.generate_latents', sample))
                            stack.enter_context(patch('freevideo_engine.macos_runtime.upscale_latents',
                                side_effect=lambda video, *a, **k: (video.clone(), {'fixture': True})))
                            outputs.append(engine.generate(path, 71, width=544, height=960, frames=39, reuse_weights=reuse))
                        calls.append(phase_inputs)
                        self.assertIsNone(engine._shared_residency if reuse else getattr(engine, '_shared_residency', None))
                        self.assertTrue(all(layer.weight.device.type == 'meta' for layer in engine.model.transformer_blocks))
                    finally:
                        engine.close()
                for index in (0, 1):
                    self.assertTrue(torch.equal(outputs[0][index], outputs[1][index]))
                self.assertEqual(outputs[1][2]['shared_sampling_residency']['layer_loads'], 3)
                self.assertEqual(sum(row['residency']['layer_loads'] for row in outputs[0][2]['sampling_passes']), 6)
                self.assertEqual([row[3] for row in calls[1]], [71, 72])
                for phase in range(2):
                    self.assertTrue(torch.equal(calls[0][phase][0], calls[1][phase][0]))
                    self.assertTrue(torch.equal(calls[0][phase][1], calls[1][phase][1]))
                    canvas = geometry(**plan(target, task=task)['first' if phase == 0 else 'second'])
                    self.assertEqual(conditioning_tokens(task, canvas, calls[0][phase][2]),
                                     conditioning_tokens(task, canvas, calls[1][phase][2]))
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_actual_miniature_layers_keep_media_and_reuse_weights_cpu(self):
        self.compare('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_actual_miniature_layers_keep_media_and_reuse_weights_mps(self):
        self.compare('mps')
