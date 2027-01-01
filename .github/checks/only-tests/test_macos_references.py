"""Native reference contracts; small MPS kernels are separate from full media acceptance."""
import contextlib
import copy
import hashlib
import io
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import weakref

import torch

from freevideo_engine.geometry import geometry, sampler_for_canvas
from freevideo_engine.macos_runtime import Engine, load_conditioning
from freevideo_engine.two_pass import plan


def references():
    image = dict(kind='image', latent=torch.full((1, 24, 1, 8, 12), .25))
    video = dict(kind='video', latent=torch.full((1, 24, 7, 12, 8), .75))
    audio = dict(kind='audio', audio_latent=torch.arange(14 * 32).reshape(14, 32).float() / 100)
    return [('ref2va', [image, video], 192, 0), ('ref2va_audio', [audio], 0, 14),
            ('ref2va_av', [image, dict(video, audio_latent=audio['audio_latent']), audio], 192, 28)]


class NativeReferenceInputs(unittest.TestCase):
    def compare(self, device):
        for task, refs, nv, na in references():
            with self.subTest(task=task), tempfile.TemporaryDirectory() as folder:
                target = geometry(544, 960, frames=39)
                value = dict(task=task, prompt_embeds=torch.ones(3, 5120, dtype=torch.bfloat16),
                    text_token_tags=torch.tensor([1, 0, 1]) if nv else torch.ones(3, dtype=torch.long),
                    references=refs, width=544, height=960)
                path = Path(folder) / 'conditioning.pt'
                torch.save(value, path)
                before = hashlib.sha256(path.read_bytes()).hexdigest()
                for canvas in (plan(target)['first'], target):
                    prompt, tags, actual = load_conditioning(path, device, task=task, canvas=canvas, target=target)
                    self.assertEqual(prompt.device.type, device)
                    self.assertTrue(torch.equal(prompt.cpu(), value['prompt_embeds']))
                    self.assertTrue(torch.equal(tags, value['text_token_tags']))
                    self.assertEqual(len(actual), len(refs))
                    for original, uploaded in zip(refs, actual):
                        self.assertEqual(uploaded.keys(), original.keys())
                        for key, item in original.items():
                            if isinstance(item, torch.Tensor):
                                self.assertEqual(uploaded[key].dtype, torch.float32)
                                self.assertEqual(uploaded[key].device.type, device)
                                self.assertTrue(torch.equal(uploaded[key].cpu(), item))
                            else:
                                self.assertEqual(uploaded[key], item)
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)

    def test_all_reference_rows_survive_both_canvases_cpu(self):
        self.compare('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_all_reference_rows_survive_both_canvases_mps(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2**30, reserve_bytes=2 * 2**30)
        self.compare('mps')

    def test_bad_references_fail_before_device_upload(self):
        task, refs, _, _ = references()[2]
        value = dict(task=task, prompt_embeds=torch.ones(3, 5120, dtype=torch.bfloat16),
                     text_token_tags=torch.tensor([1, 0, 1]), references=refs)
        changes = [dict(references=[]), dict(task='t2va'), dict(keyframe_anchors=['first']),
            dict(text_token_tags=torch.ones(3, dtype=torch.long)),
            dict(references=[dict(kind='audio', audio_latent=torch.zeros(3, 32))]),
            dict(references=[dict(kind='image', latent=torch.zeros(1, 24, 1, 8, 11))]),
            dict(references=[dict(kind='audio', audio_latent=torch.full((4, 32), float('nan')))]),
            dict(condition_latents=[torch.ones(1)])]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'conditioning.pt'
            for change in changes:
                torch.save(dict(value, **change), path)
                with self.subTest(change=tuple(change)), self.assertRaises(ValueError):
                    load_conditioning(path, 'mps', task=task, canvas=geometry(512, 512, frames=39))

    def test_engine_routes_reference_first_pass_and_shared_tail(self):
        for task, refs, nv, na in references():
            engine = Engine.__new__(Engine)
            engine.closed, engine.budget_ceiling_bytes = False, None
            engine.steps, engine.task = 8, task
            engine.canvas = geometry(512, 512, frames=39)
            engine.specs, engine.linears = [], {}
            engine.model = torch.nn.Module()
            engine.model.context_embedder = torch.nn.Identity()
            engine.model.token_refiner = torch.nn.Identity()
            engine.model.transformer_blocks = torch.nn.ModuleList([torch.nn.Identity()])
            engine.backend = Mock()
            engine.backend.make_offloader.side_effect = lambda *a, **kw: contextlib.nullcontext(
                SimpleNamespace(stats=lambda: {}))
            engine.weight_decoder, engine.weight_decoder_name = None, 'cpu'
            engine.load_seconds, engine.linear_compute = 0., 'bf16'
            engine.linear_policy, engine.hybrid_policy = {}, {}
            engine.allocator_limits = [4 * 2**30]
            engine.attention, engine.cursor = SimpleNamespace(backend_calls={'mps': 0}), Mock()
            calls = []
            def sample(model, prompt, tags, frames, steps, seed, device, *, step_seconds, **kwargs):
                calls.append(kwargs)
                for _ in range(kwargs.get('refine_steps', steps)):
                    step_seconds.append(.01)
                return torch.ones(1), torch.ones(1)
            render = ModuleType('src.inference.render')
            render.generate_latents = Mock(side_effect=AssertionError('Reference used the ordinary sampler'))
            reference = ModuleType('freevideo_engine.reference_sampler')
            reference.generate_latents = sample
            with patch.dict(sys.modules, {'src.inference.render': render, 'freevideo_engine.reference_sampler': reference}), \
                    patch('freevideo_engine.refine.generate_latents', new=sample), \
                    patch('freevideo_engine.macos_runtime.load_conditioning', return_value=(torch.ones(3, 5120), torch.tensor([1, 0, 1]), refs)), \
                    contextlib.redirect_stdout(io.StringIO()):
                _, _, first = engine.sample('condition', 71, width=256, height=256, frames=39)
                _, _, tail = engine.sample('condition', 72, width=512, height=512, frames=39,
                                          initial_latents=('video', 'audio'), refine_steps=2)
            for receipt in (first, tail):
                self.assertEqual(receipt['task'], task)
                self.assertEqual(receipt['canvas']['reference_video_tokens'], nv)
                self.assertEqual(receipt['canvas']['reference_audio_tokens'], na)
            self.assertTrue(all(call['conditions'] is refs for call in calls))
            self.assertEqual(calls[1]['refine_steps'], 2)
            self.assertEqual([c.args[0] for c in engine.cursor.reset.call_args_list], [0, 6])


class NativeReferenceSampling(unittest.TestCase):
    def execute(self, device):
        from freevideo_engine.adaln import ScheduleCursor, schedule_timesteps
        from freevideo_engine.reference_sampler import generate_latents
        for task, refs, nv, na in references():
            with self.subTest(task=task):
                owner = self
                class Model(torch.nn.Module):
                    config = SimpleNamespace(in_channels=24, patch_size=(1, 2, 2))
                    transformer_blocks = ()
                    def __init__(self):
                        super().__init__()
                        self.fixed = []
                    def forward(self, **kw):
                        if device == 'mps':
                            owner.assertEqual(kw['position_ids'].dtype, torch.float32)
                        visual = kw['hidden_states'][0, :nv].clone()
                        audio = kw['audio_hidden_states'][0, :na].clone()
                        if self.fixed:
                            owner.assertTrue(torch.equal(visual, self.fixed[0][0]))
                            owner.assertTrue(torch.equal(audio, self.fixed[0][1]))
                        self.fixed.append((visual, audio))
                        rows = kw['timestep'][kw['timestep_indices']]
                        # Reference audio rows are clean latents (t = 1), as the official ports condition them.
                        owner.assertTrue(bool((rows[kw['audio_indices'][:na]] == 1.).all()))
                        return torch.ones_like(kw['hidden_states']), torch.ones_like(kw['audio_hidden_states'])
                model = Model()
                cursor = ScheduleCursor(schedule_timesteps(8, device=device, task=task))
                model.register_forward_pre_hook(cursor.before, with_kwargs=True)
                sampler = sampler_for_canvas(generate_latents, 256, 256)
                times, runtime, before = [], Mock(), copy.deepcopy(refs)
                with patch.object(torch.cuda, 'synchronize') as cuda_sync:
                    video, audio = sampler(model, torch.zeros(3, 5120, device=device),
                        torch.tensor([1, 0, 1]) if nv else torch.ones(3, dtype=torch.long),
                        39, 8, 71, device, conditions=refs, step_seconds=times, runtime=runtime)
                cuda_sync.assert_not_called()
                self.assertEqual(len(times), 8)
                self.assertEqual(runtime.barrier.call_count, 2)
                self.assertEqual(cursor.index, 7)
                self.assertEqual(tuple(video.shape), (1, 24, 12, 16, 16))
                self.assertEqual(tuple(audio.shape), (2, 32, 65))
                self.assertTrue(bool(video.isfinite().all()) and bool(audio.isfinite().all()))
                for old, current in zip(before, refs):
                    for key in ('latent', 'audio_latent'):
                        if key in old:
                            self.assertTrue(torch.equal(old[key], current[key]))

    def test_shared_reference_sampler_cpu_timing_and_fixed_rows(self):
        self.execute('cpu')

    @unittest.skipUnless(torch.backends.mps.is_available(), 'Native MPS required')
    def test_shared_reference_sampler_native_mps_schedule_and_fixed_rows(self):
        from freevideo_engine.backends import get_backend
        get_backend('mps').configure_budget(2**30, reserve_bytes=2 * 2**30)
        self.execute('mps')


class NativeReferenceEncoding(unittest.TestCase):
    def test_attention_oom_releases_instance_hooks_without_entering_vae(self):
        from freevideo_engine import macos_encoder
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            checkpoint = root / 'encoder.safetensors'
            checkpoint.touch()
            clip = Mock()
            handle, backend = Mock(), Mock()
            backend.configure_budget.return_value = dict(effective_allocator_limit_bytes=3 * 2**30)
            previous_path, previous_args = list(sys.path), sys.argv
            try:
                with patch.object(macos_encoder.sys, 'platform', 'darwin'), \
                        patch.dict(os.environ, PYTORCH_ENABLE_MPS_FALLBACK='0'), \
                        patch('freevideo_engine.backends.get_backend', return_value=backend), \
                        patch('freevideo_engine.text_encoder.load', return_value=clip), \
                        patch('freevideo_engine.text_encoder.tokenize', return_value='tokens'), \
                        patch('freevideo_engine.text_encoder.encode', side_effect=RuntimeError('MPS backend out of memory')), \
                        patch('freevideo_engine.text_encoder.release'), \
                        patch('freevideo_engine.encoder_checkpoint.release_mapped_pages'), \
                        patch.object(macos_encoder, 'install_weight_reader', return_value=({}, [], [])) as reader, \
                        patch('freevideo_engine.macos_encoder_attention.install', return_value=({}, [handle])) as attention, \
                        patch('freevideo_engine.media_encoding.prepare', return_value=([dict(kind='image')], {})), \
                        patch('freevideo_engine.media_encoding.encode_latents') as vae, \
                        contextlib.redirect_stdout(io.StringIO()), \
                        self.assertRaisesRegex(RuntimeError, 'MPS backend out of memory'):
                    macos_encoder.encode('Synthetic reference', root / 'conditioning.pt', root=root,
                        checkpoint=checkpoint, media=dict(references=[dict(kind='image')]),
                        canvas=geometry(512, 512, frames=39), base=root / 'base')
                handle.remove.assert_called_once()
                self.assertEqual(reader.call_args.kwargs['pool_bytes'], 3 * 2**30)
                attention.assert_called_once_with(clip, 3 * 2**30)
                vae.assert_not_called()
                self.assertIs(sys.argv, previous_args)
                self.assertFalse((root / 'conditioning.pt').exists())
                self.assertEqual(backend.configure_budget.call_count, 1)
            finally:
                sys.path[:] = previous_path

    def test_reference_inputs_reach_native_tokenizer_and_vaes_after_encoder_release(self):
        from freevideo_engine import macos_encoder
        from freevideo_engine.media_conditioning import describe
        for task, refs, nv, na in references():
            with self.subTest(task=task), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                checkpoint = root / 'encoder.safetensors'
                checkpoint.touch()
                canvas = geometry(512, 512, frames=39)
                media = dict(references=[dict(kind=row['kind']) for row in refs])
                normalized = [dict(row, fixture='normalized') for row in media['references']]
                options = dict(minimax_ref_items=[dict(type=row['kind']) for row in refs])
                references_to_clip = []
                owner = self
                class Clip:
                    pass
                def tokenize(encoder, prompt, **actual):
                    owner.assertEqual(actual, dict(images=None, ref_items=options['minimax_ref_items']))
                    return 'native-reference-fixture'
                def encode(encoder, tokens):
                    owner.assertEqual(tokens, 'native-reference-fixture')
                    tags = torch.tensor([1, 0, 1]) if nv else torch.ones(3, dtype=torch.long)
                    return [(torch.ones(1, 3, 5120), dict(minimax_token_tags=tags))]
                def load(*args, **kwargs):
                    clip = Clip()
                    references_to_clip.append(weakref.ref(clip))
                    return clip
                def latents(actual, value, base, target, **kw):
                    owner.assertIsNone(references_to_clip[0]())
                    attention_handle.remove.assert_called_once()
                    owner.assertEqual(backend.configure_budget.call_count, 2)
                    owner.assertEqual(backend.configure_budget.call_args.args[0], 7 * 2**30)
                    owner.assertEqual(actual, normalized)
                    owner.assertEqual(kw, dict(device='mps', first_pass=None))
                    owner.assertEqual(value['task'], 'ref2va')
                    value['references'] = refs
                    return describe(value, target['width'], target['height'], target['frames'])
                backend = Mock()
                backend.configure_budget.side_effect = [dict(effective_allocator_limit_bytes=3 * 2**30),
                                                       dict(effective_allocator_limit_bytes=5 * 2**30)]
                previous_path = list(sys.path)
                attention_handle = Mock()
                attention_installs = []
                def install_attention(clip, pool_bytes):
                    # A Mock would retain clip in call_args, defeating this
                    # test's check that the VAE starts after encoder release.
                    attention_installs.append(pool_bytes)
                    return {}, [attention_handle]
                try:
                    with patch.object(macos_encoder.sys, 'platform', 'darwin'), \
                            patch.dict(os.environ, PYTORCH_ENABLE_MPS_FALLBACK='0'), \
                            patch('freevideo_engine.backends.get_backend', return_value=backend), \
                            patch('freevideo_engine.text_encoder.load', new=load), \
                            patch('freevideo_engine.text_encoder.tokenize', new=tokenize), \
                            patch('freevideo_engine.text_encoder.encode', new=encode), \
                            patch('freevideo_engine.text_encoder.release', new=lambda encoder: None), \
                            patch('freevideo_engine.encoder_checkpoint.release_mapped_pages'), \
                            patch.object(macos_encoder, 'install_weight_reader', new=lambda *a, **kw: ({}, [], [])), \
                            patch('freevideo_engine.macos_encoder_attention.install', new=install_attention), \
                            patch('freevideo_engine.macos_vdn.activate'), \
                            patch('freevideo_engine.media_encoding.prepare', return_value=(normalized, options)), \
                            patch('freevideo_engine.media_encoding.encode_latents', side_effect=latents), \
                            contextlib.redirect_stdout(io.StringIO()):
                        result = macos_encoder.encode('A referenced scene', root / 'conditioning.pt',
                            root=root, checkpoint=checkpoint, media=media, canvas=canvas, base=root / 'base',
                            media_budget_bytes=7 * 2**30)
                finally:
                    sys.path[:] = previous_path
                saved = torch.load(root / 'conditioning.pt', map_location='cpu', weights_only=True)
                self.assertEqual(saved['task'], task)
                self.assertEqual(result['conditioning_info']['task'], task)
                self.assertEqual(result['conditioning_info']['reference_video_tokens'], nv)
                self.assertEqual(result['conditioning_info']['reference_audio_tokens'], na)
                self.assertEqual(result['media_budget']['effective_allocator_limit_bytes'], 5 * 2**30)
                self.assertFalse(result['cpu_operator_fallback'])
                self.assertEqual(attention_installs, [3 * 2**30])


if __name__ == '__main__':
    unittest.main()
