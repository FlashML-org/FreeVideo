"""Native media contracts; full model and MPS execution are separate acceptance."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import weakref

import torch

from freevideo_engine.geometry import geometry
from freevideo_engine.keyframes import first_pass_conditions
from freevideo_engine.macos_runtime import Engine, load_conditioning
from freevideo_engine.two_pass import plan


class MacKeyframeTests(unittest.TestCase):
    def fixture(self, folder, anchors):
        target = geometry(544, 960, frames=39)
        task = {('first',): 'i2va', ('last',): 'l2va', ('first', 'last'): 'fl2va'}[anchors]
        size = (1, 24, 1, 60, 34)
        latent = torch.arange(24 * 60 * 34).reshape(size).float() / 1024
        value = dict(task=task, prompt_embeds=torch.ones(2, 5120, dtype=torch.bfloat16),
                     text_token_tags=torch.tensor([1, 0]), keyframe_anchors=list(anchors),
                     condition_latents=[latent + i for i in range(len(anchors))], width=544, height=960)
        path = Path(folder) / 'conditioning.pt'
        torch.save(value, path)
        return path, value, target

    def compare(self, device):
        for anchors in (('first',), ('last',), ('first', 'last')):
            with self.subTest(anchors=anchors), tempfile.TemporaryDirectory() as folder:
                path, value, target = self.fixture(folder, anchors)
                original_hash = hashlib.sha256(path.read_bytes()).hexdigest()
                first = plan(target)['first']
                expected = first_pass_conditions((anchors, value['condition_latents']), target, first)
                prompt, tags, actual = load_conditioning(path, device, task=value['task'], canvas=first, target=target)
                self.assertEqual(actual[0], anchors)
                self.assertEqual(prompt.device.type, device)
                self.assertTrue(torch.equal(prompt.cpu(), value['prompt_embeds']))
                self.assertTrue(torch.equal(tags, value['text_token_tags']))
                for a, b in zip(actual[1], expected[1]):
                    self.assertEqual(tuple(a.shape), (1, 24, 1, 30, 18))
                    self.assertEqual(a.dtype, torch.float32)
                    self.assertTrue(torch.equal(a.cpu(), b))
                _, _, tail = load_conditioning(path, device, task=value['task'], canvas=target, target=target)
                for a, b in zip(tail[1], value['condition_latents']):
                    self.assertTrue(torch.equal(a.cpu(), b))
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), original_hash)

    def test_shared_first_pass_resize_and_original_tail_anchors_cpu(self):
        self.compare('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_shared_first_pass_resize_and_original_tail_anchors_mps(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2**30, reserve_bytes=2 * 2**30)
        self.compare('mps')

    def test_bad_task_tags_geometry_and_nonfinite_anchors_fail_before_upload(self):
        with tempfile.TemporaryDirectory() as folder:
            path, value, target = self.fixture(folder, ('first',))
            changes = [dict(task='t2va'), dict(text_token_tags=torch.ones(2, dtype=torch.long)),
                       dict(keyframe_anchors=['last']), dict(condition_latents=[torch.zeros(1, 24, 1, 30, 17)]),
                       dict(condition_latents=[value['condition_latents'][0] * float('nan')])]
            for change in changes:
                torch.save(dict(value, **change), path)
                with self.subTest(change=tuple(change)), self.assertRaises(ValueError):
                    load_conditioning(path, 'mps', task='i2va', canvas=target)

    def test_missing_canvas_or_unsupported_task_fails_before_native_model_setup(self):
        with self.assertRaisesRegex(ValueError, 'full target canvas'):
            Engine('cache', base='base', checkpoint='checkpoint', task='i2va')
        with self.assertRaisesRegex(ValueError, 'full target canvas'):
            Engine('cache', base='base', checkpoint='checkpoint', task='ref2va')
        with self.assertRaisesRegex(ValueError, 'Unsupported native'):
            Engine('cache', base='base', checkpoint='checkpoint', task='unknown')

    def test_sampling_forwards_keyframes_to_both_shared_loops(self):
        engine = Engine.__new__(Engine)
        engine.closed, engine.budget_ceiling_bytes = False, None
        engine.steps, engine.task = 8, 'i2va'
        engine.canvas = geometry(544, 960, frames=39)
        engine.specs = []
        engine.linears = {}
        engine.model = torch.nn.Module()
        engine.model.context_embedder = torch.nn.Identity()
        engine.model.token_refiner = torch.nn.Identity()
        engine.model.transformer_blocks = torch.nn.ModuleList([torch.nn.Identity()])
        engine.backend = Mock()
        engine.backend.make_offloader.side_effect = lambda *a, **kw: contextlib.nullcontext(
            SimpleNamespace(stats=lambda: dict(fixture=True)))
        engine.backend.memory_stats.return_value = dict(fixture=True)
        engine.weight_decoder = None
        engine.weight_decoder_name = 'cpu'
        engine.load_seconds = 0.
        engine.linear_compute, engine.linear_policy, engine.hybrid_policy = 'bf16', {}, {}
        engine.allocator_limits = [4 * 2**30]
        engine.attention = SimpleNamespace(backend_calls={'mps': 0})
        engine.cursor = Mock()
        calls = []
        conditions = (('first',), [torch.zeros(1, 24, 1, 30, 18)])
        def sampler(model, prompt, tags, frames, steps, seed, device, *, step_seconds, **kwargs):
            calls.append(kwargs)
            for _ in range(kwargs.get('refine_steps', steps)):
                step_seconds.append(.01)
            return torch.ones(1, 24, 12, 30, 18), torch.ones(2, 32, 10)
        render = ModuleType('src.inference.render')
        render.generate_latents = sampler
        with patch.dict(sys.modules, {'src.inference.render': render}), \
                patch('freevideo_engine.refine.generate_latents', new=sampler), \
                patch('freevideo_engine.macos_runtime.load_conditioning',
                      return_value=(torch.ones(2, 5120), torch.tensor([1, 0]), conditions)) as load, \
                contextlib.redirect_stdout(io.StringIO()):
            engine.sample('conditioning', 71, width=288, height=480, frames=39)
            engine.sample('conditioning', 72, width=544, height=960, frames=39,
                          initial_latents=('video', 'audio'), refine_steps=2)
        self.assertTrue(all(call['conditions'] is conditions for call in calls))
        self.assertEqual(calls[1]['initial_latents'], ('video', 'audio'))
        self.assertEqual(calls[1]['refine_steps'], 2)
        self.assertEqual([c.args[0] for c in engine.cursor.reset.call_args_list], [0, 6])
        self.assertEqual([c.kwargs['task'] for c in load.call_args_list], ['i2va', 'i2va'])
        self.assertTrue(all(c.kwargs['target'] == engine.canvas for c in load.call_args_list))
        self.assertNotIn('_freevideo_refined_text', engine.model.__dict__)
        self.assertFalse(engine.model.transformer_blocks[0]._forward_pre_hooks)


class MacMediaEncoderTests(unittest.TestCase):
    def test_native_clip_receives_images_and_is_released_before_input_vae(self):
        self.check_media_budget(7 * 2**30)

    def test_input_vae_keeps_a_smaller_requested_allowance(self):
        self.check_media_budget(4 * 2**30)

    def test_legacy_direct_encoder_call_rechecks_the_same_allowance(self):
        self.check_media_budget(None)

    def test_denied_media_admission_does_not_load_vae_or_save_success(self):
        self.check_media_budget(7 * 2**30, deny=True)

    def test_text_only_keeps_its_original_single_budget(self):
        self.check_media_budget(7 * 2**30, text_only=True)

    def test_slice_installers_receive_the_admitted_encoder_pool(self):
        # Admission clamps the requested 100 GiB to 5 GiB. Neither installer
        # may use the request or the independent media VAE's allowance.
        self.check_media_budget(4 * 2**30, encoder_budget_bytes=100 * 2**30)

    def test_invalid_media_budget_is_rejected_before_model_import(self):
        from freevideo_engine import macos_encoder
        with patch.object(macos_encoder.sys, 'platform', 'darwin'), \
                patch.dict(os.environ, PYTORCH_ENABLE_MPS_FALLBACK='0'), \
                patch('freevideo_engine.backends.get_backend') as get_backend:
            for value in (True, 0, -1, 3.5, float('nan'), '8'):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'positive byte allowance'):
                    macos_encoder.encode('A scene', 'unused', root='unused', media_budget_bytes=value)
            get_backend.assert_not_called()

    def check_media_budget(self, media_budget_bytes, *, deny=False, text_only=False,
                           encoder_budget_bytes=3 * 2**30):
        from freevideo_engine import macos_encoder
        from PIL import Image
        from freevideo_engine.media_request import read
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            image = root / 'first.png'
            Image.new('RGB', (80, 96), (40, 90, 160)).save(image)
            request = root / 'media.json'
            request.write_text(json.dumps(dict(version=1, first=image.name)))
            media, canvas = read(request), geometry(256, 256, frames=39)
            checkpoint = root / 'encoder.safetensors'
            checkpoint.touch()
            output = root / 'conditioning.pt'
            backend = Mock()
            seen, refs = {}, []
            def configure(requested, *, reserve_bytes):
                self.assertEqual(reserve_bytes, 2 * 2**30)
                if backend.configure_budget.call_count == 2:
                    self.assertIsNone(refs[0](), 'Re-admission must follow encoder release')
                    if deny:
                        raise MemoryError('fixture: no live media allowance remains')
                return dict(requested_allocator_bytes=requested,
                            effective_allocator_limit_bytes=min(requested, 5 * 2**30))
            backend.configure_budget.side_effect = configure
            class Clip:
                pass
            def tokenize(encoder, prompt, **options):
                seen['prompt'] = prompt
                if text_only:
                    self_test.assertEqual(options, dict(images=None, ref_items=None))
                else:
                    seen['image_shape'] = list(options['images'][0].shape)
                return 'native-token-fixture'
            def encode(encoder, tokens):
                self_test.assertEqual(tokens, 'native-token-fixture')
                return [(torch.ones(1, 2, 5120),
                         dict(minimax_token_tags=torch.tensor([1, 1] if text_only else [1, 0])))]
            self_test = self
            attention_handle = Mock()
            attention_installs = []
            reader_installs = []
            def install_reader(clip, backend, checkpoint, *, decoder, pool_bytes):
                reader_installs.append(pool_bytes)
                return {}, [], []
            def install_attention(clip, pool_bytes):
                # Avoid retaining clip in Mock.call_args across encoder release.
                attention_installs.append(pool_bytes)
                return {}, [attention_handle]
            def load(*args, **kwargs):
                clip = Clip()
                refs.append(weakref.ref(clip))
                return clip
            def latents(normalized, value, base, actual_canvas, **options):
                self.assertIsNone(refs[0](), 'Encoder weights must be gone before the input VAE')
                attention_handle.remove.assert_called_once()
                self.assertEqual(backend.configure_budget.call_count, 2)
                self.assertEqual(options, dict(device='mps', first_pass=None))
                self.assertEqual(base, root / 'base')
                self.assertEqual(actual_canvas, canvas)
                self.assertEqual(normalized[0]['anchor'], 'first')
                self.assertEqual(value['task'], 'i2va')
                value.update(keyframe_anchors=['first'], condition_latents=[torch.zeros(1, 24, 1, 16, 16)])
                return dict(task='i2va', width=256, height=256, frames=39)
            # Only control-plane calls are mocked. Real media normalization,
            # H3 tensor validation and atomic conditioning save execute on CPU.
            previous_path = list(sys.path)
            self.addCleanup(lambda: sys.path.__setitem__(slice(None), previous_path))
            with patch.object(macos_encoder.sys, 'platform', 'darwin'), \
                    patch.dict(os.environ, PYTORCH_ENABLE_MPS_FALLBACK='0'), \
                    patch('freevideo_engine.backends.get_backend', return_value=backend), \
                    patch('freevideo_engine.text_encoder.load', new=load), \
                    patch('freevideo_engine.text_encoder.tokenize', new=tokenize), \
                    patch('freevideo_engine.text_encoder.encode', new=encode), \
                    patch('freevideo_engine.text_encoder.release', new=lambda encoder: None), \
                    patch('freevideo_engine.encoder_checkpoint.release_mapped_pages'), \
                    patch.object(macos_encoder, 'install_weight_reader', new=install_reader), \
                    patch('freevideo_engine.macos_encoder_attention.install', new=install_attention), \
                    patch('freevideo_engine.macos_vdn.activate'), \
                    patch('freevideo_engine.media_encoding.encode_latents', side_effect=latents) as media_encode, \
                    contextlib.redirect_stdout(io.StringIO()):
                if deny:
                    with self.assertRaisesRegex(MemoryError, 'no live media allowance'):
                        macos_encoder.encode('A moving scene', output, root=root, checkpoint=checkpoint,
                            library=root / 'library', media=media, canvas=canvas, base=root / 'base',
                            media_budget_bytes=media_budget_bytes, budget_bytes=encoder_budget_bytes)
                    self.assertEqual(reader_installs, [min(encoder_budget_bytes, 5 * 2**30)])
                    self.assertEqual(attention_installs, reader_installs)
                    media_encode.assert_not_called()
                    self.assertFalse(output.exists())
                    self.assertFalse(output.with_suffix('.partial').exists())
                    self.assertIsNone(refs[0]())
                    attention_handle.remove.assert_called_once()
                    return
                result = macos_encoder.encode('A moving scene', output, root=root, checkpoint=checkpoint,
                    library=root / 'library', media=None if text_only else media, canvas=canvas, base=root / 'base',
                    media_budget_bytes=media_budget_bytes, budget_bytes=encoder_budget_bytes)
            self.assertEqual(reader_installs, [min(encoder_budget_bytes, 5 * 2**30)])
            self.assertEqual(attention_installs, reader_installs)
            if text_only:
                attention_handle.remove.assert_called_once()
                backend.configure_budget.assert_called_once_with(encoder_budget_bytes, reserve_bytes=2 * 2**30)
                media_encode.assert_not_called()
                self.assertNotIn('media_budget', result)
                self.assertNotIn('conditioning_info', result)
                self.assertTrue(output.is_file())
                return
            self.assertEqual([call.args[0] for call in backend.configure_budget.call_args_list],
                             [encoder_budget_bytes, encoder_budget_bytes if media_budget_bytes is None else media_budget_bytes])
            self.assertEqual(result['budget']['effective_allocator_limit_bytes'], min(encoder_budget_bytes, 5 * 2**30))
            self.assertEqual(result['media_budget']['effective_allocator_limit_bytes'],
                             min(5 * 2**30, encoder_budget_bytes if media_budget_bytes is None else media_budget_bytes))
            self.assertEqual(seen['image_shape'], [1, 256, 256, 3])
            self.assertEqual(result['conditioning_info']['task'], 'i2va')
            self.assertFalse(result['cpu_operator_fallback'])
            saved = torch.load(output, weights_only=True)
            self.assertEqual(saved['keyframe_anchors'], ['first'])
            self.assertEqual(saved['prompt_embeds'].dtype, torch.bfloat16)
            self.assertFalse(output.with_suffix('.partial').exists())


class MediaDeviceRoutingTests(unittest.TestCase):
    def test_shared_keyframe_recipe_keeps_cuda_default_and_routes_mps_explicitly(self):
        import numpy as np
        from diffusers.models.autoencoders.vae import DiagonalGaussianDistribution
        from freevideo_engine.media_encoding import encode_latents
        canvas = geometry(256, 256, frames=39)
        class VAE:
            config = SimpleNamespace(latents_mean=[0.] * 24, latents_std=[1.] * 24)
            def encode(self, pixels, return_dict):
                mean = torch.nn.functional.adaptive_avg_pool3d(pixels.mean(1, keepdim=True), (1, 16, 16))
                mean = mean.expand(1, 24, 1, 16, 16)
                return (DiagonalGaussianDistribution(torch.cat((mean, torch.zeros_like(mean)), 1)),)
        render = ModuleType('src.inference.render')
        render.PIXEL_MEAN, render.PIXEL_STD = (.485, .456, .406), (.229, .224, .225)
        original_to = torch.Tensor.to
        routed = []
        def to(tensor, *args, **kwargs):
            if args and args[0] in ('cuda', 'mps'):
                routed.append(args[0])
                args = ('cpu', *args[1:])
            return original_to(tensor, *args, **kwargs)
        outputs = []
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'pixels.npy'
            np.save(path, np.arange(256 * 256 * 3, dtype=np.uint8).reshape(1, 256, 256, 3))
            for device in ('cuda', 'mps'):
                value = dict(task='i2va', prompt_embeds=torch.ones(2, 5120, dtype=torch.bfloat16),
                             text_token_tags=torch.tensor([1, 0]))
                normalized = [dict(kind='image', anchor='first', pixels=str(path), frames=1)]
                routed.clear()
                with patch.dict(sys.modules, {'src.inference.render': render}), \
                        patch.object(torch.Tensor, 'to', new=to), \
                        patch('freevideo_engine.vae_weights.load_video_encoder', return_value=(VAE(), {})) as load, \
                        patch('freevideo_engine.backends.mps_vae_encode.bounded_encoder',
                              return_value=contextlib.nullcontext(dict(fixture=True))) as bounded, \
                        patch('freevideo_engine.streamed_weights.release_file_pages'), \
                        patch.object(torch.cuda, 'empty_cache') as cuda_cache, \
                        patch.object(torch.mps, 'empty_cache') as mps_cache, \
                        contextlib.redirect_stdout(io.StringIO()):
                    # The CUDA case deliberately omits device to check the
                    # existing default. Only placement/cleanup are simulated.
                    info = encode_latents(normalized, value, 'base', canvas,
                                          **({'device': device} if device == 'mps' else {}))
                self.assertEqual(info['task'], 'i2va')
                self.assertEqual(routed, [device])
                self.assertEqual(load.call_args.kwargs['device'], 'cpu' if device == 'mps' else device)
                self.assertEqual(bounded.call_count, int(device == 'mps'))
                self.assertEqual(cuda_cache.call_count, int(device == 'cuda'))
                self.assertEqual(mps_cache.call_count, int(device == 'mps'))
                outputs.append(value['condition_latents'][0])
            self.assertTrue(torch.equal(*outputs))

if __name__ == '__main__':
    unittest.main()
