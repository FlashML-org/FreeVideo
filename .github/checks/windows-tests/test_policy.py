import unittest
from freevideo_engine.hardware import Hardware, GiB
from freevideo_engine.policy import (ALL_HEADS, BLOCK_BYTES, SMALL_ACTIVATION_RESERVE,
                                     SMALL_ACTIVATION_RESERVES, choose, RESIDENT_TARGET)


def hardware(capability=(12, 0), vram=12, ram=32, free=None, available=None):
    return Hardware('test fixture', capability, int(vram * GiB), int((free or vram) * GiB),
                    int(ram * GiB), int((available or ram) * GiB))


class Report243HeadPlanningTests(unittest.TestCase):
    def setUp(self):
        from freevideo_engine.geometry import geometry
        self.canvas = dict(geometry(1088, 1920, frames=362),
                           reference_video_tokens=2040, task='ref2va')
        self.hardware = Hardware('NVIDIA GeForce RTX 3060', (8, 6),
                                 12884377600, 11751391232, 34205974528,
                                 15516340224, system='Windows')
        self.options = dict(canvas=self.canvas, attention='sage2/sage2',
                            available_backends={'sage2'}, precision='int8')

    def test_reported_hardware_starts_with_two_heads_and_preserves_other_placement(self):
        p = choose(self.hardware, **self.options)
        self.assertEqual(p.engine, dict(
            attention='sage2/sage2', prefetch=False, adaln_cache=True,
            adaln_disk_cache=True, inference_kernels=True, ff_chunk=2048,
            head_chunk=2, head_parallelism=1, projection_chunk=1024,
            offload_refiner=True, attention_cpu_outputs=True,
            grouped_attention_outputs=True, residual_offload=True,
            fp8_ff_recompute=False, cache_refined_text=True,
            resident_blocks=0, pin_host_gb=0., stream_weights=True,
            window_batch=4, linear_compute='int8'))
        self.assertEqual(p.gpu_budget_bytes, 11482955776)
        self.assertEqual(p.gpu_system_reserve_bytes, GiB // 4)

    def test_room_for_four_heads_keeps_the_same_cpu_output_route(self):
        from dataclasses import replace
        h = replace(self.hardware, vram_total=16 * GiB, vram_free=int(12.1 * GiB))
        p = choose(h, **self.options)
        self.assertEqual(p.engine['head_chunk'], 4)
        self.assertTrue(p.engine['residual_offload'])
        self.assertTrue(p.engine['attention_cpu_outputs'])
        self.assertEqual(p.engine['resident_blocks'], 0)
        self.assertEqual(p.engine['window_batch'], 4)

    def test_the_workspace_boundary_is_inclusive_and_uses_live_free_bytes(self):
        from dataclasses import replace
        from freevideo_engine.policy import windows_int8_cpu_output_need
        need = windows_int8_cpu_output_need(220320, self.canvas)
        for delta, head in ((0, 4), (-1, 2)):
            h = replace(self.hardware, vram_total=32 * GiB,
                        vram_free=need + GiB // 4 + delta)
            p = choose(h, **self.options)
            self.assertTrue(p.engine['attention_cpu_outputs'])
            self.assertTrue(p.engine['residual_offload'])
            self.assertEqual(p.engine['head_chunk'], head)
            self.assertEqual(p.gpu_budget_bytes, need + delta)

    def test_fp8_lora_and_other_platforms_keep_their_previous_profiles(self):
        from dataclasses import replace
        for system in ('Linux', 'Darwin'):
            p = choose(replace(self.hardware, system=system), **self.options)
            self.assertEqual(p.engine['head_chunk'], 4)
            self.assertFalse(p.engine['attention_cpu_outputs'])
            self.assertFalse(p.engine['residual_offload'])
        lora = choose(self.hardware, **self.options,
                      lora_max_block_bytes=64 * 2**20, lora_root_bytes=16 * 2**20)
        self.assertEqual(lora.engine['head_chunk'], 4)
        self.assertTrue(lora.engine['attention_cpu_outputs'])
        fp8 = choose(replace(self.hardware, vram_total=24 * GiB, vram_free=24 * GiB),
                     **dict(self.options, precision='fp8'))
        self.assertEqual((fp8.engine['head_chunk'], fp8.engine['resident_blocks'],
                          fp8.engine['window_batch']), (8, 8, 1))

    def test_smaller_measured_staging_requests_keep_four_heads(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        h = replace(self.hardware, vram_total=6 * GiB, vram_free=int(4.8 * GiB))
        p = choose(h, **dict(self.options, canvas=geometry(1344, 768, frames=243)))
        self.assertEqual(p.engine['head_chunk'], 4)
        self.assertTrue(p.engine['attention_cpu_outputs'])
        self.assertTrue(p.engine['residual_offload'])

    def test_native_mac_compute_plan_is_unchanged(self):
        from freevideo_engine import macos_compute
        p = macos_compute.plan(24 * GiB, 223588, frames=107, allow_bounded=True)
        self.assertEqual((p['head_chunk'], p['attention_chunk'], p['ff_chunk'],
                          p['window_batch'], p['retained_layers']), (4, 256, 256, 64, 0))
        self.assertEqual(p['estimated_working_bytes'], 23101798400)
        self.assertTrue(p['fits'])

    def test_refinement_rechecks_the_actual_allocator_but_preserves_exempt_routes(self):
        from dataclasses import replace
        from freevideo_engine.policy import windows_int8_refinement_heads
        h = replace(self.hardware, vram_total=16 * GiB, vram_free=int(12.1 * GiB))
        engine = choose(h, **self.options).engine
        self.assertEqual(engine['head_chunk'], 4)
        selected = windows_int8_refinement_heads(engine, self.canvas, 10 * GiB, windows=True)
        self.assertEqual(selected, {'head_chunk': 2})
        self.assertEqual(engine['head_chunk'], 4, 'A pass-local decision must not mutate the resident profile')
        for limit, options in ((12 * GiB, dict(windows=True)), (10 * GiB, {}),
                               (10 * GiB, dict(windows=True, lora=True)), (None, dict(windows=True))):
            self.assertIsNone(windows_int8_refinement_heads(engine, self.canvas, limit, **options))
        for change in (dict(linear_compute='native-fp8'), dict(attention_cpu_outputs=False),
                       dict(resident_blocks=1), dict(residual_offload=False), dict(head_chunk=2)):
            self.assertIsNone(windows_int8_refinement_heads(dict(engine, **change), self.canvas,
                                                           10 * GiB, windows=True))


class PolicyTests(unittest.TestCase):
    def test_more_steps_change_no_placement_and_need_only_host_memory(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import adaln_extra_bytes, ResourceBudgetError
        canvas = geometry(frames=243)
        for system in ('Windows', 'Linux'):
            h = replace(hardware(vram=16, ram=16), system=system)
            normal = choose(h, canvas=canvas, available_backends={'sage2'})
            longer = choose(h, canvas=dict(canvas, steps=32), available_backends={'sage2'})
            # The table's longer part lies beside the weights kept in locked memory, which leave it room.
            self.assertEqual(dict(longer.engine, pin_host_gb=0), dict(normal.engine, pin_host_gb=0))
            self.assertAlmostEqual(normal.engine['pin_host_gb'] - longer.engine['pin_host_gb'], .196, delta=.002)
            # 20 steps from text fit in the allowance that is there: as many weights stay locked as with 8.
            self.assertEqual(choose(h, canvas=dict(canvas, steps=20), available_backends={'sage2'}).engine, normal.engine)
            self.assertEqual(longer.gpu_budget_bytes, normal.gpu_budget_bytes)
            self.assertEqual(longer.gpu_system_reserve_bytes, normal.gpu_system_reserve_bytes)
            self.assertEqual(longer.decoder, normal.decoder)
            encoded = choose(h, canvas=dict(canvas, steps=32), available_backends={'sage2'}, stage='encoding')
            self.assertEqual(encoded.engine, normal.engine)
        self.assertEqual(adaln_extra_bytes(dict(canvas, steps=32)), 464486400)
        self.assertEqual(adaln_extra_bytes(dict(canvas, steps=32, task='ref2va_av')), 2 * 464486400)
        h = replace(hardware(vram=8), system='Windows', vram_free=int(6.8 * GiB))
        self.assertEqual(choose(h, canvas=dict(canvas, steps=32)).engine, choose(h, canvas=canvas).engine)
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(replace(h, vram_free=int(6.6 * GiB)), canvas=dict(canvas, steps=32))
        details = caught.exception.details
        self.assertEqual(details['insufficient'], ['gpu'])
        self.assertGreater(details['gpu_shortfall_bytes'], 0)
        self.assertAlmostEqual(details['gpu_minimum_bytes'] / GiB, 6.4)

    def test_encoder_ram_refusal_records_physical_and_commit_memory_separately(self):
        from dataclasses import replace
        from freevideo_engine.hardware import Hardware
        from freevideo_engine.policy import ResourceBudgetError
        h = replace(hardware(vram=16, ram=16), system='Windows', ram_available=int(3.73 * GiB),
                    ram_physical_available=int(5.2 * GiB), ram_commit_available=int(3.73 * GiB))
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(h, stage='encoding')
        error = caught.exception
        self.assertEqual(error.details['insufficient'], ['ram'])
        self.assertEqual(error.details['ram_physical_available_bytes'], int(5.2 * GiB))
        self.assertEqual(error.details['ram_commit_available_bytes'], int(3.73 * GiB))
        self.assertIn('5.20 GiB of free physical RAM and 3.73 GiB of commit headroom.', str(error))
        self.assertEqual(Hardware.from_dict(h.to_dict()), h)
        legacy = {k: v for k, v in h.to_dict().items() if not k.startswith('ram_p') and k != 'ram_commit_available'}
        self.assertIsNone(Hardware.from_dict(legacy).ram_commit_available)
        linux = replace(h, system='Linux', ram_commit_available=None, ram_physical_available=None)
        with self.assertRaises(ResourceBudgetError) as plain:
            choose(linux, stage='encoding')
        self.assertNotIn('commit headroom', str(plain.exception))

    def test_refusal_can_say_how_much_of_the_taken_ram_is_freevideos_own(self):
        from dataclasses import replace
        from freevideo_engine.policy import ResourceBudgetError
        h = replace(hardware(vram=16, ram=16), system='Windows', ram_available=int(3.73 * GiB))
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(h, stage='encoding')
        error = caught.exception
        before = str(error)
        error.add_own_memory(dict(own_private_working_set_bytes=int(1.5 * GiB), own_processes=3,
                                  resident_private_working_set_bytes=GiB,
                                  host_private_working_set_bytes=int(0.5 * GiB)))
        self.assertTrue(str(error).startswith(before))
        self.assertTrue(str(error).endswith("FreeVideo's generation processes hold 1.50 GiB of private physical RAM "
                                            "(3 processes); FreeVideo's resident worker holds 1.00 GiB; "
                                            "the largest process above the generation process holds 0.50 GiB."))
        self.assertEqual(error.details['own_private_working_set_bytes'], int(1.5 * GiB))
        self.assertEqual(error.details['insufficient'], ['ram'])
        with self.assertRaises(ResourceBudgetError) as plain:
            choose(h, stage='encoding')
        plain.exception.add_own_memory({})
        self.assertEqual(str(plain.exception), before)

    def test_refusal_text_says_when_the_reading_is_only_a_lower_bound_or_only_the_resident_worker(self):
        from freevideo_engine.policy import ResourceBudgetError
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(hardware(vram=16, ram=2), stage='encoding')
        error = caught.exception
        error.add_own_memory(dict(own_private_working_set_bytes=0, own_processes=1, own_unreadable_processes=2))
        self.assertTrue(str(error).endswith("FreeVideo's generation processes hold at least 0.00 GiB of private "
                                            "physical RAM (1 processes, 2 unreadable)."))
        self.assertNotIn('resident worker', str(error))
        with self.assertRaises(ResourceBudgetError) as other:
            choose(hardware(vram=16, ram=2), stage='encoding')
        other.exception.add_own_memory(dict(resident_private_working_set_bytes=2 * GiB))
        self.assertTrue(str(other.exception).endswith("FreeVideo's resident worker holds 2.00 GiB."))
        self.assertNotIn('generation processes', str(other.exception))

    def test_windows_long_request_bounds_activations_even_with_abundant_ram(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import windows_gpu_output_workspace, ResourceBudgetError
        # The old plan retained zero weights but still selected an
        # activation path whose own envelope exceeded the live budget.
        h = replace(hardware(capability=(8, 9), vram=15.996, free=13.986, ram=128, available=96),
                    system='Windows')
        long = geometry(1344, 768, frames=362)
        p = choose(h, canvas=long, available_backends={'sage2'})
        self.assertGreater(windows_gpu_output_workspace(long['video_tokens']), p.gpu_budget_bytes)
        self.assertEqual((p.engine['head_chunk'], p.engine['resident_blocks']), (4, 0))
        self.assertTrue(p.engine['attention_cpu_outputs'])
        self.assertTrue(p.engine['grouped_attention_outputs'])
        self.assertTrue(p.engine['residual_offload'])
        self.assertFalse(p.engine['prefetch'])
        self.assertFalse(p.engine['fp8_ff_recompute'], 'Rowwise FF has no full activation stash to remove')
        short = choose(h, canvas=geometry(1344, 768, frames=243), available_backends={'sage2'})
        self.assertEqual(short.engine['head_chunk'], 8)
        self.assertFalse(short.engine['attention_cpu_outputs'])
        self.assertFalse(short.engine['residual_offload'])
        # A reference can cross the same boundary without changing output
        # geometry. Large nominal VRAM cannot override currently free bytes.
        reference = dict(geometry(1344, 768, frames=243), reference_video_tokens=35280)
        self.assertEqual(choose(replace(h, vram_total=32 * GiB), canvas=reference,
                                available_backends={'sage2'}).engine, p.engine)
        with self.assertRaises(ResourceBudgetError) as rejected:
            choose(h, canvas=geometry(1344, 768, frames=900))
        self.assertEqual(rejected.exception.details['gpu_requirement'], 'estimated_working_set')

    def test_windows_narrows_wide_head_group_before_host_staging(self):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import windows_gpu_output_workspace
        # Sixteen heads fit this card's measured requirement but not
        # their Windows workspace, and the plan staged attention outputs and
        # residuals in host memory while 18 GB of VRAM stayed idle.
        h = Hardware('NVIDIA GeForce RTX 4080 SUPER', (8, 9), 34350825472, 32905363456,
                     68455350272, 52335255552, system='Windows')
        canvas = dict(geometry(1344, 768, frames=736), reference_video_tokens=1014)
        p = choose(h, canvas=canvas, attention='sage2/sage2', available_backends={'sage2'})
        self.assertEqual(p.engine['head_chunk'], 8)
        self.assertFalse(p.engine['attention_cpu_outputs'])
        self.assertFalse(p.engine['residual_offload'])
        self.assertGreater(p.engine['resident_blocks'], 0)
        need = windows_gpu_output_workspace(canvas['video_tokens'] + 1014, prefetch=p.engine['prefetch'])
        self.assertLessEqual(need + p.engine['resident_blocks'] * BLOCK_BYTES, p.gpu_budget_bytes)
        # Staging starts only where eight heads no longer fit, so a longer
        # request never runs a faster path than a shorter one.
        staged = [choose(h, canvas=dict(geometry(1344, 768, seconds=seconds), reference_video_tokens=1014),
                         attention='sage2/sage2', available_backends={'sage2'}).engine['residual_offload']
                  for seconds in range(10, 41)]
        self.assertEqual(staged, sorted(staged))
        self.assertTrue(staged[-1])

    def test_plans_are_monotonic_in_request_length_vram_and_ram(self):
        """A longer request never gets a faster path, more memory never a slower one.

        There was a window of durations that staged in host memory on a
        32 GB card while longer requests did not. Staging, the head group and
        refusal must move one way only, and a large Windows plan stages only
        when eight heads miss their workspace even without the second
        transfer slot. Two known windows are excepted below until measured.
        """
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError, windows_gpu_output_workspace
        vrams, rams, durations = (8, 10, 12, 16, 24, 32, 48), (16, 32, 64), range(2, 41)

        def plan(system, capability, vram, ram, size, seconds, references):
            h = Hardware('sweep', capability, int(vram * GiB), int(vram * .96 * GiB),
                         int(ram * GiB), int(ram * .8 * GiB), system=system)
            canvas = dict(geometry(*size, seconds=seconds), reference_video_tokens=references)
            try:
                p = choose(h, canvas=canvas, attention='sage2/sage2', available_backends={'sage2'})
            except ResourceBudgetError:
                return None
            staged = p.engine['attention_cpu_outputs'] or p.engine['residual_offload']
            if staged and system == 'Windows' and capability != (8, 6) and p.gpu_budget_bytes >= 11 * GiB:
                self.assertGreater(windows_gpu_output_workspace(canvas['video_tokens'] + references),
                                   p.gpu_budget_bytes, (vram, size, seconds, references))
            return p.gpu_budget_bytes, staged, p.engine['head_chunk'], p.engine['resident_blocks']

        for system in ('Windows', 'Linux'):
            for capability in ((8, 9), (12, 0), (8, 6)):
                for size in ((1344, 768), (896, 896)):
                    for references in (0, 1014):
                        grid = {(vram, ram): [plan(system, capability, vram, ram, size, seconds, references)
                                              for seconds in durations]
                                for vram in vrams for ram in rams}
                        where = (system, capability, size, references)
                        for (vram, ram), rows in grid.items():
                            for seconds, (a, b) in zip(durations[1:], zip(rows, rows[1:])):
                                if a is None:
                                    self.assertIsNone(b, (where, vram, ram, seconds))
                                elif b is not None:
                                    # Known: below a 10 GiB Linux budget, a reserve that fits only
                                    # with host outputs stages, while a slightly longer request
                                    # misses that reserve and takes the no-weights path. Measure
                                    # that path below its 72576-token anchor before preferring it.
                                    no_weights = (system == 'Linux' and b[0] < 10 * GiB
                                                  and not b[1] and b[3] == 0)
                                    if not no_weights:
                                        self.assertLessEqual(a[1], b[1], (where, vram, ram, seconds))
                                    self.assertGreaterEqual(a[2], b[2], (where, vram, ram, seconds))
                        pairs = [((v, r), (w, r)) for r in rams for v, w in zip(vrams, vrams[1:])]
                        pairs += [((v, r), (v, s)) for v in vrams for r, s in zip(rams, rams[1:])]
                        for low, high in pairs:
                            for seconds, a, b in zip(durations, grid[low], grid[high]):
                                if a is None or b is None:
                                    self.assertFalse(a is not None and b is None, (where, low, high, seconds))
                                    continue
                                self.assertLessEqual(a[2], b[2], (where, low, high, seconds))
                                # Known: Windows keeps the four-head small path below an 11 GiB
                                # budget, while the same request above it misses the head-8
                                # workspace and stages. Measure four-head GPU outputs at
                                # 11-14 GiB on Windows before changing either side.
                                boundary = (system == 'Windows' and capability != (8, 6)
                                            and a[0] < 11 * GiB <= b[0])
                                if not boundary:
                                    self.assertGreaterEqual(a[1], b[1], (where, low, high, seconds))

    def test_lower_sixteen_gib_prefetch_threshold_is_windows_specific(self):
        from freevideo_engine.policy import prefetch_for_budget
        budget = int(13.6 * GiB)
        self.assertTrue(prefetch_for_budget(budget, system='Windows'))
        self.assertFalse(prefetch_for_budget(budget, system='Linux'))
        self.assertFalse(prefetch_for_budget(int(13.4 * GiB), system='Windows'))

    def test_decoder_cache_uses_measured_platforms_and_cached_block_sizes(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        for capability in ((12, 0), (8, 9), (8, 6)):
            for system in ('Linux', 'Windows'):
                for vram in (8, 12, 16, 32, 96):
                    with self.subTest(capability=capability, system=system, vram=vram):
                        base = replace(hardware(capability=capability, vram=vram, ram=64),
                                       system=system)
                        policy = choose(base, canvas=geometry(frames=243),
                                        available_backends={'sage2'})
                        self.assertEqual(policy.decoder['offload'], vram <= 16)
                        cached = (system == 'Linux'
                                  or (system == 'Windows' and capability in ((8, 6), (8, 9), (12, 0))))
                        self.assertEqual(policy.decoder['linear_compute_cache'], cached)
                        # Windows Ampere also caches Linear weights at FP16; other parameters stay FP32.
                        block_bytes = 134356992 if cached else 268574720
                        expected = max(0, min(36, int(
                            (policy.gpu_budget_bytes - 3.25 * GiB) // block_bytes)))
                        self.assertEqual(policy.decoder['resident_blocks'],
                                         expected if policy.decoder['offload'] else 0)

    def test_an_offloaded_decoder_reads_its_next_block_ahead_below_ten_gib_too(self):
        # 1344x768 5 s at an 8 GiB limit, same output: video decode 10.8-13.9 s -> 8.0-8.5 s.
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        for capability in ((8, 6), (8, 9), (12, 0)):
            for system in ('Linux', 'Windows'):
                for vram in (8, 9, 12, 16):
                    with self.subTest(capability=capability, system=system, vram=vram):
                        policy = choose(replace(hardware(capability=capability, vram=vram, ram=32), system=system),
                                        canvas=geometry(frames=243), available_backends={'sage2'})
                        self.assertTrue(policy.decoder['offload'])
                        self.assertTrue(policy.decoder['prefetch'])

    def test_decoder_residency_follows_the_budget_it_is_given(self):
        # The worker reapplies this rule to the allocator limit at decode time.
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import decoder_resident_blocks
        canvas = geometry(1184, 672, frames=243)
        self.assertEqual(decoder_resident_blocks(11436818432, canvas), 29)
        self.assertEqual(decoder_resident_blocks(9080471552, canvas), 20)
        self.assertEqual(decoder_resident_blocks(3 * GiB, canvas), 0)
        self.assertEqual(decoder_resident_blocks(30 * GiB, canvas), 36)
        # A larger frame needs a larger clip workspace beside the blocks.
        self.assertLess(decoder_resident_blocks(14 * GiB, geometry(1920, 1088, frames=243)),
                        decoder_resident_blocks(14 * GiB, canvas))
        self.assertEqual(decoder_resident_blocks(9080471552, canvas, linear_compute_cache=True), 36)
        self.assertEqual(decoder_resident_blocks(11436818432, canvas, linear_compute_cache=True), 36)
        self.assertEqual(decoder_resident_blocks(3 * GiB, canvas, linear_compute_cache=True), 0)

    def test_decoder_block_bytes_keeps_non_linear_parameters_in_fp32(self):
        from freevideo_engine.policy import decoder_block_bytes
        self.assertEqual(decoder_block_bytes(), 268574720)
        self.assertEqual(decoder_block_bytes(linear_compute_cache=False), 268574720)
        self.assertEqual(decoder_block_bytes(linear_compute_cache=True), 134356992)

    def test_decoder_residency_does_not_cross_a_block_or_workspace_boundary(self):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import decoder_resident_blocks
        for width, height in ((960, 544), (1344, 768), (1920, 1088)):
            canvas = geometry(width, height, frames=243)
            workspace = int(3.25 * GiB * max(1., width * height / (1344 * 768)))
            for cached, block_bytes in ((False, 268574720), (True, 134356992)):
                for blocks in range(38):
                    for offset in (-1, 0, 1):
                        with self.subTest(canvas=(width, height), cached=cached,
                                          blocks=blocks, offset=offset):
                            budget = workspace + blocks * block_bytes + offset
                            actual = decoder_resident_blocks(budget, canvas, linear_compute_cache=cached)
                            expected = max(0, min(36, blocks - (offset < 0)))
                            self.assertEqual(actual, expected)
                            if budget >= workspace:
                                self.assertLessEqual(workspace + actual * block_bytes, budget)

    def test_decoder_placement_uses_live_free_memory_on_linux_and_windows_hopper(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(frames=243)
        for system in ('Linux', 'Windows'):
            for capability in ((8, 6), (8, 9), (9, 0), (12, 0)):
                counts = []
                for free in (8, 10, 12):
                    with self.subTest(system=system, capability=capability, free=free):
                        h = replace(hardware(capability=capability, vram=12, free=free), system=system)
                        selected = choose(h, canvas=canvas, available_backends={'sage2'})
                        cached = system == 'Linux' or capability in ((8, 6), (8, 9), (12, 0))
                        block_bytes = 134356992 if cached else 268574720
                        self.assertEqual(selected.decoder['linear_compute_cache'], cached)
                        self.assertTrue(selected.decoder['offload'])
                        self.assertLess(selected.gpu_budget_bytes, free * GiB)
                        expected = min(36, int((selected.gpu_budget_bytes - 3.25 * GiB) // block_bytes))
                        self.assertEqual(selected.decoder['resident_blocks'], expected)
                        counts.append(selected.decoder['resident_blocks'])
                self.assertEqual(counts, sorted(counts))
                self.assertLess(counts[0], counts[-1])

    def test_windows_twelve_gib_decoder_residency_uses_each_architectures_cache_policy(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(960, 544, frames=243)
        for capability, cached in (((8, 9), True), ((8, 6), True), ((9, 0), False)):
            with self.subTest(capability=capability):
                base = replace(hardware(capability=capability, vram=12), system='Windows')
                policy = choose(base, canvas=canvas, available_backends={'sage2'})
                self.assertTrue(policy.decoder['offload'])
                self.assertEqual(policy.decoder['linear_compute_cache'], cached)
                expected = 36 if cached else int((policy.gpu_budget_bytes - 3.25 * GiB) // 268574720)
                self.assertEqual(policy.decoder['resident_blocks'], expected)

    def test_windows_rtx30_decoder_cache_follows_the_fp16_block_size(self):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import decoder_resident_blocks
        canvas = geometry(1344, 768, frames=243)
        # 8 GB, 12 GB, a 20 GB card and 24 GB; the 12/24 GiB cases have 95% free.
        cases = ((8589410304, 7400849408, True, 27), (12 * GiB, int(12 * .95 * GiB), True, 36),
                 (21474312192, 20234371072, True, 36), (24 * GiB, int(24 * .95 * GiB), False, 0))
        for total, free, offload, blocks in cases:
            for precision in ('int8', 'fp8'):
                with self.subTest(vram_total=total, precision=precision):
                    h = Hardware('Windows RTX 30 fixture', (8, 6), total, free,
                                 64 * GiB, 64 * GiB, system='Windows')
                    selected = choose(h, canvas=canvas, precision=precision,
                                      attention='sage2/sage2', available_backends={'sage2', 'torch-flash'})
                    self.assertTrue(selected.decoder['linear_compute_cache'])
                    self.assertEqual(selected.decoder['offload'], offload)
                    self.assertEqual(selected.decoder['resident_blocks'], blocks)
                    if offload:
                        self.assertEqual(blocks, decoder_resident_blocks(
                            selected.gpu_budget_bytes, canvas, linear_compute_cache=True))

    def test_int8_projections_keep_long_windows_requests_on_the_gpu(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError, windows_gpu_output_workspace
        # Int8 rows carry their own activation scale, so FF tiles finish without
        # the per-tensor FP8 stash. On the 16 GB 5060 Ti a 15 s 1344x768 request
        # then keeps eight GPU heads instead of staging outputs and residuals.
        h = replace(hardware(vram=15.9018, free=14.81640625, ram=27.8, available=20), system='Windows')
        canvas = geometry(1344, 768, seconds=15)
        fp8 = choose(h, canvas=canvas, attention='sage2/sage2', available_backends={'sage2'})
        int8 = choose(h, canvas=canvas, attention='sage2/sage2', available_backends={'sage2'}, precision='int8')
        self.assertEqual(fp8.engine['linear_compute'], 'native-fp8')
        self.assertTrue(fp8.engine['attention_cpu_outputs'] and fp8.engine['residual_offload'])
        self.assertEqual(int8.engine['linear_compute'], 'int8')
        self.assertEqual(int8.engine['head_chunk'], 8)
        self.assertFalse(int8.engine['attention_cpu_outputs'] or int8.engine['residual_offload'])
        self.assertFalse(int8.engine['fp8_ff_recompute'])
        tokens = canvas['video_tokens']
        self.assertEqual(windows_gpu_output_workspace(tokens) - windows_gpu_output_workspace(tokens, ff_stash=False),
                         tokens * 14336 * 2)
        ampere = choose(replace(h, capability=(8, 6)), canvas=geometry(frames=243), precision='int8')
        self.assertEqual(ampere.engine['linear_compute'], 'int8')
        self.assertFalse(any('bounded BF16' in note for note in ampere.notes))
        # The Ampere plan is for its bounded BF16 compute. Int8 takes the common
        # plan on every architecture: on a 12 GiB card emulating Ampere the
        # Ampere plan's four blocks ran out of memory in attention quantization.
        twelve = replace(hardware(vram=11.99, free=10.97, ram=56, available=48), system='Windows')
        request = dict(canvas=geometry(frames=243), attention='sage2/sage2', available_backends={'sage2'}, counted=False)
        ada = choose(replace(twelve, capability=(8, 9)), precision='int8', **request).engine
        ampere = choose(replace(twelve, capability=(8, 6)), precision='int8', **request).engine
        self.assertEqual(ampere, ada)
        self.assertEqual(ampere['window_batch'], 4)
        self.assertLessEqual(ampere['resident_blocks'], 1)
        bf16 = choose(replace(twelve, capability=(8, 6)), **request)
        self.assertEqual((bf16.engine['linear_compute'], bf16.engine['window_batch']), ('bf16-weight-only', 1))
        self.assertTrue(any('bounded BF16' in note for note in bf16.notes))
        with self.assertRaises(ValueError):
            choose(h, canvas=canvas, precision='bf16')

    def test_windows_int8_small_canvas_residency_uses_measured_workspace(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import (SMALL_CANVAS_INT8_WORKSPACE, windows_gpu_output_workspace as envelope)
        # A two-pass 960x544 / 107-frame int8 request on a Windows 16 GB
        # RTX 5060 Ti peaked 2.48 GiB (4320 tokens) and 3.46 GiB (16320 tokens)
        # beyond its resident blocks, while the envelope said 7.14 and 7.82.
        anchor = SMALL_CANVAS_INT8_WORKSPACE[-1][0]
        previous = 0
        for tokens in range(1024, anchor + 4096, 512):
            curve = envelope(tokens, prefetch=True, ff_stash=False, small_canvas=True)
            self.assertGreaterEqual(curve, previous)
            previous = curve
            self.assertLessEqual(curve, envelope(tokens, prefetch=True, ff_stash=False))
            if tokens > anchor:
                # Beyond the measured points the envelope applies again.
                self.assertEqual(curve, envelope(tokens, prefetch=True, ff_stash=False))
            self.assertEqual(envelope(tokens, prefetch=False, ff_stash=False, small_canvas=True),
                             curve - BLOCK_BYTES if tokens <= anchor else
                             envelope(tokens, prefetch=False, ff_stash=False))
            # The FP8 stash path and head-group choices keep the envelope.
            self.assertEqual(envelope(tokens, small_canvas=True), envelope(tokens))
        self.assertGreaterEqual(envelope(4320, prefetch=True, ff_stash=False, small_canvas=True), (2.48 + .5) * GiB)
        self.assertGreaterEqual(envelope(16320, prefetch=True, ff_stash=False, small_canvas=True), (3.46 + .5) * GiB)

        h = replace(hardware(vram=15.9018, free=14.81640625, ram=15.63, available=9.6), system='Windows')
        request = dict(attention='sage2/sage2', available_backends={'sage2'}, counted=False)
        second = choose(h, canvas=geometry(960, 544, frames=107), precision='int8', **request)
        first = choose(h, canvas=geometry(480, 288, frames=107), precision='int8', **request)
        self.assertEqual((second.engine['resident_blocks'], second.engine['head_chunk']), (24, 16))
        self.assertEqual((first.engine['resident_blocks'], first.engine['head_chunk']), (25, 28))
        self.assertTrue(second.engine['prefetch'] and not second.engine['attention_cpu_outputs'])
        # The measured peaks, and the blocks held beside them, stay inside the budget.
        self.assertLessEqual(second.engine['resident_blocks'] * BLOCK_BYTES + 3.46 * GiB, second.gpu_budget_bytes)
        self.assertLessEqual(first.engine['resident_blocks'] * BLOCK_BYTES + 2.48 * GiB, first.gpu_budget_bytes)
        # Native FP8 keeps its stash and its plan, and so do canvases at the anchors.
        fp8 = choose(h, canvas=geometry(960, 544, frames=107), **request)
        self.assertEqual((fp8.engine['linear_compute'], fp8.engine['resident_blocks'], fp8.engine['head_chunk']),
                         ('native-fp8', 15, 8))
        at_anchor = choose(h, canvas=geometry(896, 896, frames=243), precision='int8', **request)
        self.assertEqual((at_anchor.engine['resident_blocks'], at_anchor.engine['head_chunk']), (7, 16))
        linux = choose(replace(h, system='Linux'), canvas=geometry(960, 544, frames=107), precision='int8', **request)
        self.assertEqual(linux.engine['resident_blocks'], 23)

    def test_windows_gpu_output_residency_budgets_complete_run_workspace(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import windows_gpu_output_workspace
        h = replace(hardware(vram=15.9018, free=14.81640625, ram=64, available=56), system='Windows')
        canvas = geometry(frames=243)
        p = choose(h, canvas=canvas, available_backends={'sage2'})
        self.assertEqual(p.engine['resident_blocks'], 4)  # Includes the second weight-transfer slot.
        self.assertTrue(p.engine['prefetch'])
        self.assertEqual((p.engine['head_chunk'], p.engine['window_batch']), (8, 4))
        self.assertFalse(p.engine['fp8_ff_recompute'])
        self.assertEqual(p.gpu_system_reserve_bytes, GiB // 4)
        self.assertGreater(p.engine['pin_host_gb'], 10.)
        for request in (geometry(896, 896, frames=243), canvas, geometry(frames=345)):
            selected = choose(h, canvas=request)
            need = windows_gpu_output_workspace(request['video_tokens'], prefetch=selected.engine['prefetch'])
            self.assertLessEqual(selected.engine['resident_blocks'] * BLOCK_BYTES,
                                 max(0, selected.gpu_budget_bytes - need))
        self.assertGreater(choose(h, canvas=geometry(896, 896, frames=243)).engine['resident_blocks'], 3)
        # Linux clears this card's Windows reserve by half a GiB and lands in
        # the wider head group, which trades five resident blocks for about a
        # tenth of the sampling time at the same peak. Windows keeps head 8
        # here: its GPU output workspace above is written for that group.
        linux = choose(replace(h, system='Linux'), canvas=canvas).engine
        self.assertEqual((linux['head_chunk'], linux['resident_blocks']), (16, RESIDENT_TARGET))
        self.assertEqual(choose(h, canvas=canvas).engine['head_chunk'], 8)
        # Windows still reaches the wider group above its own floor. Residency
        # does not grow with the card: 64 GiB of RAM holds the rest of the
        # model, so the GPU keeps only the count that measured fastest.
        for gpu in (32, 96):
            large = replace(hardware(vram=gpu, ram=64), system='Windows')
            selected = choose(large, canvas=canvas).engine
            self.assertEqual(selected['head_chunk'], 16)
            self.assertLessEqual(selected['resident_blocks'], RESIDENT_TARGET)
            self.assertGreater(selected['resident_blocks'], 0)
            self.assertTrue(selected['prefetch'])
        busy = replace(h, vram_total=32 * GiB)  # Free bytes, not the card label, determine placement.
        self.assertEqual(choose(busy, canvas=canvas, available_backends={'sage2'}).engine, p.engine)
        # Crossing the host-retention threshold must not introduce extra FF
        # work. Keep the full activation workspace and bounded partial pins.
        reported = replace(h, ram_total=30044233728, ram_available=23036858368)
        warm = choose(reported, canvas=canvas, available_backends={'sage2'})
        self.assertEqual(warm.engine['resident_blocks'], 4)
        self.assertFalse(warm.engine['fp8_ff_recompute'])
        self.assertTrue(warm.engine['stream_weights'])
        self.assertGreater(warm.engine['pin_host_gb'], 0.)
        self.assertTrue(warm.engine['prefetch'], 'The extra .75 GiB now also covers the transfer slot')
        for key in ('head_chunk', 'window_batch', 'ff_chunk', 'projection_chunk', 'attention'):
            self.assertEqual(warm.engine[key], p.engine[key])
        self.assertFalse(p.engine['fp8_ff_recompute'])
        # Windows streams even when RAM could hold every block: the plan pins
        # them all, block by block, instead of a private load-all copy.
        self.assertTrue(p.engine['stream_weights'])
        self.assertAlmostEqual(p.engine['pin_host_gb'] * 1e9,
                               (50 - p.engine['resident_blocks']) * BLOCK_BYTES, delta=1e6)
        # Ada/Hopper rowwise FF is already tiled. Recompute is a no-op there,
        # so it must not buy extra resident blocks with fictional savings.
        rowwise = choose(replace(reported, capability=(8, 9)), canvas=canvas,
                         available_backends={'sage2'})
        self.assertFalse(rowwise.engine['fp8_ff_recompute'])
        self.assertEqual(rowwise.engine['resident_blocks'], 4)

    def test_windows_int8_takes_sixteen_heads_where_its_workspace_fits(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import activation_bytes, windows_gpu_output_workspace
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8',
                       counted=False)  # what the memory tables alone give; step_budget has its own tests
        # A 16 GB RTX 5060 Ti with the desktop's share in use: a 13.81 GiB budget,
        # inside the twelve band, which used to cap Windows at eight heads.
        card = replace(hardware(vram=15.9018, free=14.054, ram=63.78, available=34.53), system='Windows')
        final = choose(card, canvas=geometry(frames=243), **options)
        first = choose(card, canvas=geometry(672, 384, frames=243), **options)
        self.assertEqual((final.engine['head_chunk'], final.engine['resident_blocks']), (16, 2))
        self.assertEqual((first.engine['head_chunk'], first.engine['resident_blocks']), (28, 8))
        for plan in (final, first):
            self.assertTrue(plan.engine['prefetch'])
            self.assertFalse(plan.engine['attention_cpu_outputs'] or plan.engine['residual_offload'])
        tokens = geometry(frames=243)['video_tokens']
        need = (windows_gpu_output_workspace(tokens, prefetch=True, ff_stash=False)
                + activation_bytes(16, tokens) - activation_bytes(8, tokens))
        self.assertLessEqual(final.engine['resident_blocks'] * BLOCK_BYTES, final.gpu_budget_bytes - need)
        # FP8 keeps its floor, and a 12 GB card cannot fund the wider group at full size.
        self.assertEqual(choose(card, canvas=geometry(frames=243), available_backends={'sage2'}).engine['head_chunk'], 8)
        twelve = replace(hardware(vram=11.94, free=11.2, ram=32, available=24), system='Windows')
        self.assertEqual(choose(twelve, canvas=geometry(frames=243), **options).engine['head_chunk'], 8)
        # Paying for the group out of residency must not turn weights the host
        # retains with eight heads into per-step reads with sixteen.
        tight = choose(replace(card, ram_available=int(23 * GiB)), canvas=geometry(frames=243), **options).engine
        self.assertEqual((tight['head_chunk'], tight['resident_blocks']), (8, 7))
        # LoRA keeps eight heads on Windows until the wider group is measured with it.
        lora = choose(card, canvas=geometry(frames=243), lora_max_block_bytes=40 * 2**20, lora_root_bytes=200 * 2**20, **options)
        self.assertEqual(lora.engine['head_chunk'], 8)

    def test_windows_int8_small_band_takes_eight_heads_at_full_resolution(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        # A 12 GB laptop whose 10.53 GiB budget falls just inside the small band.
        laptop = replace(hardware(vram=11.913, free=10.783, ram=31.216, available=20.727), system='Windows')
        canvas = dict(geometry(frames=243), steps=16)
        plan = choose(laptop, canvas=canvas, **options).engine
        self.assertEqual((plan['head_chunk'], plan['prefetch'], plan['resident_blocks']), (8, True, 2))
        self.assertFalse(plan['attention_cpu_outputs'] or plan['residual_offload'])
        # Four heads held six blocks here; the group's measured extra and the
        # second slot come out of those, so the planned footprint does not grow.
        fp8 = choose(laptop, canvas=canvas, available_backends={'sage2'}).engine
        self.assertEqual((fp8['head_chunk'], fp8['prefetch'], fp8['resident_blocks']), (4, False, 6))
        # LoRA, more rows than the measured canvas and longer clips keep four heads and one slot.
        for other in (choose(laptop, canvas=canvas, lora_max_block_bytes=40 * 2**20, lora_root_bytes=200 * 2**20, **options),
                      choose(laptop, canvas=dict(canvas, task='ref2va', reference_video_tokens=1008), **options),
                      choose(laptop, canvas=dict(geometry(frames=362), steps=16), **options)):
            self.assertEqual((other.engine['head_chunk'], other.engine['prefetch']), (4, False))

    def test_windows_int8_twelve_gb_card_takes_eight_heads_beyond_243_frames(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        # A 12 GB desktop card with a 10.48 GiB budget at 1344x768x328 (97776 rows).
        card = replace(hardware(vram=12.0, free=10.732, ram=23.9, available=11.285), system='Windows')
        canvas = dict(geometry(frames=328), steps=8)
        plan = choose(card, canvas=canvas, **options).engine
        self.assertEqual((plan['head_chunk'], plan['resident_blocks']), (8, 0))
        self.assertFalse(plan['attention_cpu_outputs'] or plan['residual_offload'])
        # Past the measured rows, with LoRA, FP8, reference rows, on Linux, or with less
        # budget than the requirement, four heads stay.
        for other in (choose(card, canvas=dict(geometry(frames=420), steps=8), **options),
                      choose(card, canvas=canvas, lora_max_block_bytes=40 * 2**20, lora_root_bytes=200 * 2**20, **options),
                      choose(card, canvas=dict(canvas, task='ref2va', reference_video_tokens=1008), **options),
                      choose(card, canvas=canvas, available_backends={'sage2'}),
                      choose(replace(card, vram_free=int(9.9 * GiB)), canvas=canvas, **options)):
            self.assertEqual(other.engine['head_chunk'], 4)

    def test_windows_fp8_first_pass_takes_eight_heads_and_a_second_slot_on_8gb_cards(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.hardware import Hardware
        options = dict(available_backends={'sage2'}, attention='sage2/sage2')
        # An 8 GB Blackwell laptop's first pass of a 1184x672 request: 832x448x243, 26208 rows.
        laptop = Hardware('RTX 5070 Laptop GPU', (12, 0), 8518041600, 7353663488, 67958255616, 53715369984,
                          system='Windows')
        first = dict(geometry(832, 448, frames=243), steps=8)
        plan = choose(laptop, canvas=first, **options).engine
        self.assertEqual((plan['head_chunk'], plan['prefetch'], plan['resident_blocks']), (8, True, 1))
        self.assertFalse(plan['attention_cpu_outputs'] or plan['residual_offload'])
        # Four heads held three blocks; the wider group and the slot come out of them.
        for kept in (choose(laptop, canvas=first, lora_max_block_bytes=40 * 2**20, lora_root_bytes=200 * 2**20,
                            **options),
                     choose(laptop, canvas=dict(geometry(1344, 768, frames=243), steps=8), **options),
                     choose(laptop, canvas=dict(geometry(832, 448, frames=362), steps=8), **options)):
            self.assertEqual(kept.engine['head_chunk'], 4)
        # Weight-only FP8 on Ampere and a request past the measured row count stay as they were.
        ampere = replace(laptop, capability=(8, 6))
        self.assertEqual(choose(ampere, canvas=first, **options).engine['head_chunk'], 4)
        wide = dict(first, reference_video_tokens=11 * 1008)
        self.assertEqual(choose(laptop, canvas=wide, **options).engine['head_chunk'], 4)

    def test_windows_int8_staged_pass_takes_eight_heads_on_8gb_cards(self):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.hardware import Hardware
        options = dict(available_backends={'sage2'}, attention='sage2/sage2', allow_capacity_trial=True)
        # An 8 GB laptop's 6.65 GiB budget stages the residual stream at full resolution.
        laptop = Hardware('RTX 4060 Laptop GPU', (8, 9), 8585216000, 7405043712, 68398080000, 22024437760, system='Windows')
        for rows in (0, 552, 4 * 1008):
            canvas = dict(geometry(frames=243), reference_video_tokens=rows, reference_audio_tokens=0)
            plan = choose(laptop, canvas=canvas, precision='int8', **options).engine
            with self.subTest(rows=rows):
                self.assertEqual((plan['head_chunk'], plan['residual_offload'], plan['attention_cpu_outputs'],
                                  plan['resident_blocks']), (8, True, False, 0))
        # A budget that covers the staged requirement but not the wider group
        # keeps four heads with the outputs on the card.
        tight = Hardware('RTX 4060 Laptop GPU', (8, 9), 8 * 2**30, 6 * 2**30, 68398080000, 22024437760, system='Windows')
        plan = choose(tight, canvas=geometry(frames=243), precision='int8', **options).engine
        self.assertEqual((plan['head_chunk'], plan['residual_offload'], plan['attention_cpu_outputs']), (4, True, False))
        # Ampere's measured staged pass also takes eight heads, with its own
        # additional workspace allowance.
        ampere = Hardware('RTX 3070', (8, 6), 8589410304, 7395606528, 34359738368, 20000000000, system='Windows')
        self.assertEqual(choose(ampere, canvas=geometry(frames=243), precision='int8',
                                **options).engine['head_chunk'], 8)
        # FP8, LoRA, a fifth reference, longer clips and a 6 GB card keep four.
        six = Hardware('RTX 4050 Laptop GPU', (8, 9), 6442450944, 5368709120, 34359738368, 20000000000, system='Windows')
        lora = dict(lora_max_block_bytes=40 * 2**20, lora_root_bytes=200 * 2**20)
        for hardware, canvas, extra in (
                (laptop, geometry(frames=243), {}),
                (laptop, geometry(frames=243), dict(precision='int8', **lora)),
                (laptop, dict(geometry(frames=243), reference_video_tokens=5 * 1008), dict(precision='int8')),
                (laptop, geometry(frames=362), dict(precision='int8')),
                (six, geometry(frames=243), dict(precision='int8'))):
            with self.subTest(canvas=canvas, **{k: v for k, v in extra.items() if k == 'precision'}):
                self.assertEqual(choose(hardware, canvas=canvas, **options, **extra).engine['head_chunk'], 4)

    def test_windows_int8_ampere_staged_head8_funds_its_extra_workspace(self):
        from dataclasses import replace
        from itertools import product
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import (WINDOWS_INT8_HEAD8_AMPERE_EXTRA, WINDOWS_INT8_HEAD8_EXTRA,
                                             WINDOWS_INT8_HEAD8_TOKENS, int8_gpu_output_need)
        card = Hardware('RTX 3070', (8, 6), 8589410304, 7400849408, 64 * GiB,
                        40_000_000_000, system='Windows')
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        self.assertEqual(WINDOWS_INT8_HEAD8_AMPERE_EXTRA, int(.3 * GiB))
        for capability, rows in product(((8, 0), (8, 6), (8, 7)), (0, 552, 1008, 4032)):
            canvas = dict(geometry(1344, 768, seconds=10), reference_video_tokens=rows)
            tokens = canvas['video_tokens'] + rows
            wider = (int8_gpu_output_need(tokens, windows=True)
                     + int(WINDOWS_INT8_HEAD8_EXTRA * tokens / WINDOWS_INT8_HEAD8_TOKENS)
                     + int(int(.3 * GiB) * tokens / WINDOWS_INT8_HEAD8_TOKENS))
            for free, heads in ((card.vram_free, 8), (wider + int(.25 * GiB), 8),
                                (wider + int(.25 * GiB) - 1, 4)):
                with self.subTest(capability=capability, rows=rows, free=free):
                    plan = choose(replace(card, capability=capability, vram_free=free), canvas=canvas, **options)
                    self.assertEqual((plan.engine['head_chunk'], plan.engine['residual_offload'],
                                      plan.engine['attention_cpu_outputs'], plan.engine['resident_blocks']),
                                     (heads, True, False, 0))
                    self.assertEqual(plan.gpu_budget_bytes, free - int(.25 * GiB))

    def test_windows_int8_staged_head8_ampere_extra_leaves_ada_and_blackwell_unchanged(self):
        from dataclasses import replace
        from unittest.mock import patch
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import (WINDOWS_INT8_HEAD8_EXTRA, WINDOWS_INT8_HEAD8_TOKENS,
                                             int8_gpu_output_need)
        card = Hardware('8 GB card', (8, 9), 8589410304, 7400849408, 64 * GiB,
                        40_000_000_000, system='Windows')
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        for capability in ((8, 9), (12, 0)):
            for rows in (0, 552, 1008, 4032):
                canvas = dict(geometry(1344, 768, seconds=10), reference_video_tokens=rows)
                tokens = canvas['video_tokens'] + rows
                wider = (int8_gpu_output_need(tokens, windows=True)
                         + int(WINDOWS_INT8_HEAD8_EXTRA * tokens / WINDOWS_INT8_HEAD8_TOKENS))
                for free, heads in ((card.vram_free, 8), (wider + int(.25 * GiB), 8),
                                    (wider + int(.25 * GiB) - 1, 4)):
                    with self.subTest(capability=capability, rows=rows, free=free):
                        h = replace(card, capability=capability, vram_free=free)
                        plan = choose(h, canvas=canvas, **options)
                        self.assertEqual((plan.engine['head_chunk'], plan.engine['residual_offload'],
                                          plan.engine['attention_cpu_outputs'], plan.engine['resident_blocks']),
                                         (heads, True, False, 0))
                        with patch('freevideo_engine.policy.WINDOWS_INT8_HEAD8_AMPERE_EXTRA', 0):
                            self.assertEqual(plan.to_dict(), choose(h, canvas=canvas, **options).to_dict())

    def test_windows_int8_ampere_staged_head8_counts_all_reference_rows_at_the_limit(self):
        from freevideo_engine.geometry import geometry
        card = Hardware('RTX 3070', (8, 6), 8589410304, 7400849408, 64 * GiB,
                        40_000_000_000, system='Windows')
        options = dict(available_backends={'sage2'}, attention='sage2/sage2', precision='int8')
        # Audio and video share the workspace allowance and the measured ceiling.
        # One extra audio row must close the gate even when VRAM still fits.
        for video_rows, audio_rows, heads in ((4032, 0, 8), (0, 4032, 8), (552, 3480, 8),
                                             (4032, 1, 4), (0, 4033, 4), (552, 3481, 4)):
            with self.subTest(video_rows=video_rows, audio_rows=audio_rows):
                canvas = dict(geometry(frames=243), reference_video_tokens=video_rows,
                              reference_audio_tokens=audio_rows)
                plan = choose(card, canvas=canvas, **options)
                self.assertEqual((plan.engine['head_chunk'], plan.engine['residual_offload'],
                                  plan.engine['attention_cpu_outputs'], plan.engine['resident_blocks']),
                                 (heads, True, False, 0))

    def test_windows_int8_ampere_staged_head8_keeps_unsupported_paths_at_four(self):
        from freevideo_engine.geometry import geometry
        card = Hardware('RTX 3070', (8, 6), 8589410304, 7400849408, 64 * GiB,
                        40_000_000_000, system='Windows')
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        cases = (
            ('fp8', geometry(frames=243), dict(precision='fp8')),
            ('lora-block', geometry(frames=243), dict(lora_max_block_bytes=40 * 2**20)),
            ('lora-root', geometry(frames=243), dict(lora_root_bytes=200 * 2**20)),
            # Stay below the row ceiling so only the frame limit rejects it.
            ('longer-clip', geometry(1280, 736, frames=260), {}),
            ('torch-only', geometry(frames=243), dict(attention='torch-flash/torch-flash')),
            ('mixed-linear', geometry(frames=243), dict(attention='torch-flash/sage2')),
            ('mixed-full', geometry(frames=243), dict(attention='sage2/torch-flash')),
        )
        for name, canvas, extra in cases:
            with self.subTest(case=name):
                plan = choose(card, canvas=canvas, **dict(options, **extra))
                self.assertEqual(plan.engine['head_chunk'], 4)
                self.assertTrue(plan.engine['residual_offload'])

    def test_ampere_staged_head8_allowance_does_not_affect_linux_or_unstaged_passes(self):
        from dataclasses import replace
        from unittest.mock import patch
        from freevideo_engine.geometry import geometry
        card = Hardware('RTX 3070', (8, 6), 8589410304, 7400849408, 64 * GiB,
                        40_000_000_000, system='Windows')
        options = dict(available_backends={'sage2'}, attention='sage2/sage2', precision='int8',
                       counted=False)  # what the memory tables alone give; step_budget has its own tests
        for machine, canvas, heads, staged in (
                (replace(card, system='Linux'), geometry(frames=243), 4, True),
                (card, geometry(672, 384, frames=243), 8, False)):
            with self.subTest(system=machine.system, canvas=canvas):
                plan = choose(machine, canvas=canvas, **options)
                self.assertEqual((plan.engine['head_chunk'], plan.engine['residual_offload']), (heads, staged))
                # Even an unaffordable staged surcharge must leave these complete plans alone.
                with patch('freevideo_engine.policy.WINDOWS_INT8_HEAD8_AMPERE_EXTRA', 100 * GiB):
                    self.assertEqual(plan.to_dict(), choose(machine, canvas=canvas, **options).to_dict())

    def test_windows_int8_ampere_staged_head8_is_the_same_for_longer_sampling_schedules(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import int8_gpu_output_need
        card = Hardware('RTX 3070', (8, 6), 8589410304, 7400849408, 64 * GiB,
                        40_000_000_000, system='Windows')
        options = dict(available_backends={'sage2'}, attention='sage2/sage2', precision='int8')
        short = geometry(frames=243)
        long = dict(short, steps=32)
        # At the reference token count no scaling is needed. More sampling
        # steps take nothing more on the card than both eight-head allowances.
        wider = int8_gpu_output_need(short['video_tokens'], windows=True) + int(1.15 * GiB) + int(.3 * GiB)
        free = wider + int(.25 * GiB)
        for delta, heads in ((0, 8), (-1, 4)):
            with self.subTest(delta=delta):
                machine = replace(card, vram_free=free + delta)
                plan = choose(machine, canvas=long, **options)
                normal = choose(machine, canvas=short, **options)
                self.assertEqual((plan.engine['head_chunk'], plan.engine['residual_offload'],
                                  plan.engine['attention_cpu_outputs']), (heads, True, False))
                self.assertEqual(plan.engine, normal.engine)
                self.assertEqual(plan.gpu_budget_bytes, free + delta - int(.25 * GiB))
                self.assertEqual(plan.gpu_system_reserve_bytes, int(.25 * GiB))
                self.assertEqual(plan.decoder, normal.decoder)

    def test_windows_eight_head_notes_describe_windows_evidence_and_both_passes(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        card = Hardware('8 GB card', (8, 6), 8589410304, 7400849408, 64 * GiB,
                        40_000_000_000, system='Windows')
        options = dict(available_backends={'sage2'}, attention='sage2/sage2', precision='int8',
                       counted=False)  # what the memory tables alone give; step_budget has its own tests
        for capability in ((8, 6), (8, 9), (12, 0)):
            for canvas in (geometry(672, 384, frames=243), geometry(frames=243)):
                with self.subTest(capability=capability, canvas=canvas):
                    plan = choose(replace(card, capability=capability), canvas=canvas, **options)
                    self.assertEqual(plan.engine['head_chunk'], 8)
                    notes = [note for note in plan.notes if note.startswith('Use eight-head groups')]
                    self.assertEqual(len(notes), 1)
                    self.assertIn(str(canvas['video_tokens']), notes[0])
                    self.assertIn('native Windows as well as on Linux', notes[0])
                    self.assertNotIn('unmeasured', notes[0])
                    self.assertNotIn('weight residency pays', notes[0])
        narrow = choose(replace(card, vram_free=6 * GiB), canvas=geometry(frames=243), **options)
        self.assertEqual(narrow.engine['head_chunk'], 4)
        self.assertFalse(any(note.startswith('Use eight-head groups') for note in narrow.notes))

    def test_windows_small_first_pass_keeps_eight_heads_through_twelve_seconds_except_for_ampere_fp8(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        card = Hardware('8 GB card', (12, 0), 8518041600, 7353663488, 32 * GiB, 10_575_273_984, system='Windows')
        options = dict(available_backends={'sage2'}, attention='sage2/sage2', precision='int8',
                       counted=False)  # what the memory tables alone give; step_budget has its own tests
        first = geometry(672, 384, frames=277)
        self.assertEqual(first['video_tokens'], 20664)
        for capability, precision, heads in (((12, 0), 'int8', 8), ((8, 9), 'int8', 8), ((8, 6), 'int8', 8),
                                             ((12, 0), 'fp8', 8), ((8, 6), 'fp8', 4)):
            with self.subTest(capability=capability, precision=precision):
                plan = choose(replace(card, capability=capability), canvas=first, **dict(options, precision=precision))
                self.assertEqual(plan.engine['head_chunk'], heads)
        # Past the interval, or over its row ceiling, four heads stay.
        self.assertEqual(choose(card, canvas=geometry(672, 384, frames=295), **dict(options, precision='fp8')).engine['head_chunk'], 4)
        self.assertEqual(choose(card, canvas=geometry(960, 544, frames=277), **options).engine['head_chunk'], 4)
        # Linux does not take this path.
        self.assertEqual(choose(replace(card, system='Linux'), canvas=first, **options).engine['head_chunk'],
                         choose(replace(card, system='Linux'), canvas=geometry(672, 384, frames=243), **options).engine['head_chunk'])

    def test_windows_int8_small_first_pass_keeps_eight_heads_through_fifteen_seconds(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        laptop = Hardware('8 GB card', (8, 9), 8585216000, 7310671872, 34075090944, 27260072756, system='Windows')
        options = dict(available_backends={'sage2'}, attention='sage2/sage2', precision='int8')
        plan = lambda frames, pictures=0, machine=laptop, **kw: choose(machine, canvas=dict(
            geometry(384, 672, frames=frames), reference_video_tokens=pictures), **dict(options, **kw)).engine
        for frames, pictures in ((311, 0), (328, 0), (328, 2996), (362, 0), (362, 770)):
            with self.subTest(frames=frames, pictures=pictures):
                engine = plan(frames, pictures)
                self.assertEqual(engine['head_chunk'], 8)
                self.assertFalse(engine['residual_offload'] or engine['attention_cpu_outputs'])
        self.assertTrue(plan(328, 2996)['prefetch'])
        # Where host memory cannot hold what is copied, the slot that reads ahead from the drive stays the only one.
        little = plan(328, 2996, replace(laptop, ram_total=16 * GiB, ram_available=11 * GiB))
        self.assertEqual((little['head_chunk'], little['prefetch']), (8, False))
        # Past the measured length or rows, or with a LoRA, four heads stay; without references the count of a step goes on to 379
        # frames (test_eight_heads).
        self.assertEqual((plan(379)['head_chunk'], plan(379, 770)['head_chunk'], plan(396)['head_chunk']), (8, 4, 4))
        self.assertEqual(plan(362, 2996)['head_chunk'], 4)
        self.assertEqual(plan(328, lora_max_block_bytes=20 * 2**20)['head_chunk'], 4)

    def test_windows_int8_first_pass_takes_a_wider_group_without_giving_up_blocks(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import WINDOWS_WIDE_GROUP_TOKENS
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8',
                       counted=False)  # what the memory tables alone give; step_budget has its own tests
        card = replace(hardware(vram=15.9018, free=14.054, ram=63.78, available=34.53), system='Windows')
        roomy = replace(hardware(vram=15.9018, free=15.2, ram=63.78, available=34.53), system='Windows')
        big = replace(hardware(vram=31.5, free=30.0, ram=63.78, available=40.), system='Windows')
        first = geometry(672, 384, frames=243)
        for machine, group in ((card, 28), (roomy, ALL_HEADS), (big, ALL_HEADS)):
            plan = choose(machine, canvas=first, **options).engine
            self.assertEqual((plan['head_chunk'], plan['resident_blocks']), (group, 8))
            self.assertTrue(plan['prefetch'])
            self.assertFalse(plan['attention_cpu_outputs'] or plan['residual_offload'])
        # Beyond the token count measured on Windows the group stays at sixteen.
        self.assertGreater(geometry(frames=243)['video_tokens'], WINDOWS_WIDE_GROUP_TOKENS)
        self.assertEqual(choose(big, canvas=geometry(frames=243), **options).engine['head_chunk'], 16)
        self.assertEqual(choose(big, canvas=geometry(960, 544, frames=243), **options).engine['head_chunk'], 16)
        # Where RAM cannot retain the rest, the wider group must not cost blocks:
        # the sixteen-head plan holds the blocks its workspace leaves room for
        # (fourteen: 18144 tokens lie beyond the small-canvas curve's measured points).
        tight = replace(card, ram_total=int(16 * GiB), ram_available=int(11 * GiB))
        narrow = choose(tight, canvas=first, **options).engine
        self.assertEqual((narrow['head_chunk'], narrow['resident_blocks']), (16, 14))
        # A remembered RAM peak does not widen past what the request's own RAM
        # budget keeps, so the eight-head check never sends a wider group below
        # the sixteen it allowed before.
        for ram, available, credit, group in ((24, 18, .7, 16), (32, 19.2, .6, 28)):
            remembered = replace(hardware(vram=16, free=16, ram=ram, available=available), system='Windows')
            plan = choose(remembered, canvas=first, demonstrated_ram_bytes=int(ram * GiB * credit), **options).engine
            self.assertEqual(plan['head_chunk'], group)
        # FP8 and LoRA keep their groups.
        self.assertEqual(choose(card, canvas=first, available_backends={'sage2'}).engine['head_chunk'], 8)
        lora = choose(card, canvas=first, lora_max_block_bytes=40 * 2**20, lora_root_bytes=200 * 2**20, **options)
        self.assertEqual(lora.engine['head_chunk'], 8)

    def test_plan_cli_accepts_geometry_without_a_torch_or_gpu_probe(self):
        import contextlib
        import io
        import json
        from pathlib import Path
        import sys
        import tempfile
        from unittest.mock import patch
        from freevideo_engine import cli
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory) / 'hardware.json'
            fixture.write_text(json.dumps(hardware(vram=16, free=14.4).to_dict()))
            policies = []
            for width, height, frames in ((1344, 768, 345), (1024, 576, 243)):
                output = io.StringIO()
                arguments = ['freevideo', 'plan', '--hardware-json', str(fixture),
                    '--width', str(width), '--height', str(height), '--frames', str(frames)]
                with patch.object(sys, 'argv', arguments), patch.object(cli, 'detect', side_effect=AssertionError('GPU probe')), \
                     contextlib.redirect_stdout(output):
                    cli.main()
                policies.append(json.loads(output.getvalue()))
            # A shorter request does not take more blocks: the count follows
            # what host RAM needs held, and this fixture's RAM needs the same
            # at both geometries. The geometry note still differs.
            self.assertEqual(policies[1]['engine']['resident_blocks'],
                             policies[0]['engine']['resident_blocks'])
            self.assertTrue(any('1024x576' in note for note in policies[1]['notes']))

    def test_live_ram_selects_streaming_only_when_mappings_would_exceed_it(self):
        from freevideo_engine.geometry import geometry
        canvas = geometry(frames=345)
        for gpu, ram in ((32, 64), (32, 32), (16, 32), (16, 16), (12, 32), (12, 16), (12, 8)):
            with self.subTest(gpu=gpu, ram=ram):
                free_ram = {64: 54, 32: 28, 16: 13, 8: 6}[ram]
                p = choose(hardware(vram=gpu, free=gpu-1.6, ram=ram, available=free_ram), canvas=canvas)
                self.assertLess(p.ram_budget_bytes, free_ram * GiB)
                self.assertEqual(p.engine['stream_weights'], ram <= 16)
                if p.engine['stream_weights']:
                    from freevideo_engine.system import weight_cache_headroom
                    headroom = weight_cache_headroom(system=p.hardware['system'], streamed=True,
                                                     cpu_outputs=p.engine['attention_cpu_outputs'], canvas=canvas)
                    self.assertLessEqual(p.engine['pin_host_gb'] * 1e9, max(0, p.ram_budget_bytes - headroom) + 500000)
                    self.assertEqual(p.engine['pin_host_gb'] > 0, ram == 16)
                if ram == 8:
                    self.assertTrue(p.decoder['stream_weights'])
                    self.assertTrue(p.decoder['stream_output'])
                if gpu == 32:
                    self.assertFalse(p.decoder['offload'])
                    self.assertFalse(p.engine['stream_weights'])

    def test_windows_streams_offloaded_blocks_on_both_sides_of_the_retention_threshold(self):
        """Regression: the request after a 20 s one planned 21.56 GiB instead of
        20.02, crossed the old threshold, held every offloaded block in private
        memory, pinned nothing and sampled with 2.5 GiB available."""
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(frames=243)
        pins, linux = [], []
        for available in (19, 20.02, 21.56, 23, 28):
            with self.subTest(available=available):
                h = replace(hardware(vram=15.9, free=14.8, ram=27.98, available=available), system='Windows')
                p = choose(h, canvas=canvas, available_backends={'sage2'})
                self.assertTrue(p.engine['stream_weights'])
                self.assertFalse(p.engine.get('preload_host') or p.engine.get('pin_host_weights'))
                pins.append(p.engine['pin_host_gb'])
                linux.append(choose(replace(h, system='Linux'), canvas=canvas,
                                    available_backends={'sage2'}).engine['stream_weights'])
        self.assertEqual(pins, sorted(pins), 'The pinned share grows with RAM instead of switching modes')
        # Linux keeps clean mapped page cache for unstreamed blocks and its threshold.
        self.assertEqual((linux[0], linux[-1]), (True, False))

    def test_streamed_cache_uses_path_working_memory_and_preserves_request(self):
        from freevideo_engine.geometry import geometry
        h = hardware(vram=16, free=14.47, ram=16, available=12.9)
        p = choose(h, canvas=geometry(frames=243))
        self.assertTrue(p.engine['stream_weights'])
        self.assertGreater(p.engine['pin_host_gb'], 8.)
        self.assertLess(p.engine['pin_host_gb'] * 1e9 + 3.5 * GiB, p.ram_budget_bytes + 500000)
        larger = choose(hardware(vram=16, free=14.47, ram=32, available=28), canvas=geometry(frames=243))
        for key in ('attention', 'head_chunk', 'ff_chunk', 'projection_chunk', 'window_batch', 'attention_cpu_outputs'):
            self.assertEqual(p.engine[key], larger.engine[key])
        from freevideo_engine.system import weight_cache_headroom
        # Windows measured the same non-weight split as Linux (2.63 against
        # 2.56 GiB with GPU attention outputs), so it keeps the path allowance.
        self.assertEqual(weight_cache_headroom(system='Windows', streamed=True, cpu_outputs=False), int(3.5 * GiB))
        self.assertEqual(weight_cache_headroom(system='Windows', streamed=False, cpu_outputs=False), 8 * GiB)
        self.assertEqual(weight_cache_headroom(system='Linux', streamed=True, cpu_outputs=True), 8 * GiB)
        self.assertEqual(weight_cache_headroom(system='Linux', streamed=False, cpu_outputs=False), 8 * GiB)

    def test_small_ram_host_cache_follows_geometry_and_current_memory(self):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.system import weight_cache_headroom
        canvas = geometry(frames=243)
        h = hardware(vram=12, free=10.47, ram=16, available=12.9)
        selected = choose(h, canvas=canvas)
        reference = choose(hardware(vram=12, free=10.47, ram=32, available=28), canvas=canvas)
        self.assertFalse(selected.engine['attention_cpu_outputs'])
        self.assertGreater(selected.engine['pin_host_gb'], 7.)
        # Pinning must leave the host working set of the path it actually runs.
        self.assertLessEqual(
            selected.engine['pin_host_gb'] * 1e9
            + weight_cache_headroom(system='Linux', streamed=True, canvas=canvas,
                                    cpu_outputs=selected.engine['attention_cpu_outputs']),
            selected.ram_budget_bytes + 500000)
        for key in ('attention', 'head_chunk', 'ff_chunk', 'window_batch', 'projection_chunk',
                    'resident_blocks', 'attention_cpu_outputs'):
            self.assertEqual(selected.engine[key], reference.engine[key])
        busy = choose(hardware(vram=12, free=10.47, ram=16, available=10.5), canvas=canvas)
        self.assertLess(busy.engine['pin_host_gb'], selected.engine['pin_host_gb'])
        for larger in (geometry(1920, 1088, frames=243), geometry(frames=498)):
            allowance = weight_cache_headroom(system='Linux', streamed=True, cpu_outputs=True, canvas=larger)
            self.assertGreater(allowance, 7 * GiB)
        small = geometry(1024, 576, frames=124)
        self.assertEqual(weight_cache_headroom(system='Linux', streamed=True, canvas=small), 5 * GiB)
        # Windows page-locks its CPU readouts on top of ~4.0 GiB of private
        # memory: 8 GiB at the measured geometry, growing at the Linux rate.
        self.assertEqual(weight_cache_headroom(system='Windows', streamed=True, canvas=canvas), 8 * GiB)
        for request in (canvas, small, geometry(1920, 1088, frames=243), geometry(frames=498)):
            self.assertEqual(weight_cache_headroom(system='Windows', streamed=True, canvas=request)
                             - weight_cache_headroom(system='Linux', streamed=True, canvas=request), 3 * GiB)
        self.assertEqual(weight_cache_headroom(system='unknown', streamed=True, canvas=canvas), 8 * GiB)
        with self.assertRaises(ValueError):
            weight_cache_headroom(system='Linux', streamed=True, canvas=dict(canvas, video_tokens=1))

    def test_windows_never_plans_close_to_the_card(self):
        """On Windows, over-allocating VRAM does not fail -- it gets slow.

        WDDM backs excess GPU allocation with system memory, so a plan that
        exceeds the card there produces a catastrophic slowdown rather than an
        OOM the controller can catch and recover. Every Windows plan therefore
        keeps a margin the platform has been measured against, and no path may
        spend it: not the reserve reduction that exists for admission, and not
        a Linux-measured whole-device peak.
        """
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import (BLOCK_BYTES, MIN_GPU_RESERVE_GIB,
                                             activation_bytes,
                                             RESIDUAL_ACTIVATION_RESERVE,
                                             GPU_ATTENTION_OUTPUT_BYTES)
        # The margin the field's own completed Windows requests ran with:
        # 10.50 GiB of local peak usage against 10.70 GiB of live free VRAM,
        # three times, with no over-budget sample. A larger floor here refuses
        # cards that work.
        WINDOWS_FLOOR = .25
        for canvas in (geometry(), geometry(1024, 576, frames=243), geometry(frames=345)):
            for total in (8, 8.5, 9, 10, 11, 12, 16, 24):
                for free in (total, total - .1, total - .55, total - 1.2):
                    item = replace(hardware(vram=total, free=free, ram=32, available=24),
                                   system='Windows')
                    with self.subTest(total=total, free=free, frames=canvas['frames']):
                        try:
                            p = choose(item, canvas=canvas, available_backends={'sage2'})
                        except ValueError:
                            continue          # refusing is always safe here
                        e = p.engine
                        # Bytes, not GiB: int(0.2 * GiB) truncates.
                        self.assertGreaterEqual(p.gpu_system_reserve_bytes,
                                                int(WINDOWS_FLOOR * GiB),
                                                'Windows plan kept no growth reserve at all')
                        # The plan's own arithmetic must stay inside the
                        # card. Which requirement applies depends on where the
                        # residual stream and the attention outputs live: the
                        # activation table is measured with both on the GPU.
                        if e['residual_offload']:
                            need = RESIDUAL_ACTIVATION_RESERVE + max(
                                0, int(4.6 * GiB * (canvas['video_tokens'] / (72 * 1008) - 1.)))
                        else:
                            need = activation_bytes(e['head_chunk'], canvas['video_tokens'])
                            if e['attention_cpu_outputs']:
                                need -= GPU_ATTENTION_OUTPUT_BYTES
                        # Not merely inside the card: inside it by the
                        # growth reserve, which is the margin the compositor
                        # and the driver need and the only thing standing
                        # between a tight plan and a silent spill.
                        self.assertLessEqual(need + e['resident_blocks'] * BLOCK_BYTES,
                                             item.vram_free - int(WINDOWS_FLOOR * GiB),
                                             'planned peak leaves less than the growth reserve')

    def test_demonstrated_ram_raises_retention_only(self):
        """A machine that has held the model may cache it, without a bigger budget.

        The field case: a 31.6 GiB laptop reporting 7.5 GiB available. Planning
        used the reported figure for the weight cache, so it retained nothing
        and reread 21.6 GB from disk every step -- eight times per request.
        A retained block only helps while it stays physically resident, so the
        ceiling is RAM this machine can hold, which an availability API that
        counts free and standby pages does not report.
        """
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import BLOCK_BYTES
        canvas = geometry()
        item = replace(hardware(vram=8, free=7.45, ram=31.6, available=7.5), system='Windows')
        first = choose(item, canvas=canvas, available_backends={'sage2'})
        after = choose(item, canvas=canvas, available_backends={'sage2'},
                       demonstrated_ram_bytes=int(21.85 * GiB))
        # A first run is unchanged, and retains nothing on this machine.
        self.assertEqual(first.engine['pin_host_gb'], 0.)
        self.assertGreater(after.engine['pin_host_gb'], 10.)
        self.assertLessEqual(after.engine['pin_host_gb'] * 1e9,
                             (50 - after.engine['resident_blocks']) * BLOCK_BYTES)
        # The budget, the reserve and admission do not move: this is the
        # weight cache only, and the runtime guard still bounds the request.
        for field in ('ram_budget_bytes', 'gpu_budget_bytes', 'ram_system_reserve_bytes'):
            self.assertEqual(getattr(after, field), getattr(first, field))
        self.assertTrue(any('may keep' in note for note in after.notes))
        # Never beyond what the machine physically has, less its reserve.
        huge = choose(item, canvas=canvas, available_backends={'sage2'},
                      demonstrated_ram_bytes=64 * GiB)
        self.assertLessEqual(huge.engine['pin_host_gb'] * 1e9,
                             item.ram_total - huge.ram_system_reserve_bytes)
        with self.assertRaises(ValueError):
            choose(item, canvas=canvas, demonstrated_ram_bytes=-1)

    def test_geometry_changes_placement_without_changing_requested_arithmetic(self):
        from freevideo_engine.geometry import geometry
        original = choose(hardware(vram=16, free=14.4), canvas=geometry(frames=345))
        smaller = choose(hardware(vram=16, free=14.4), canvas=geometry(1024, 576, frames=243))
        larger = choose(hardware(vram=16, free=14.4), canvas=geometry(frames=498))
        # A longer request still gives blocks up, because its activations take
        # the room. A shorter one does not take more: residency follows what
        # host RAM needs held, and this fixture's RAM needs the same count at
        # both geometries.
        self.assertEqual(smaller.engine['resident_blocks'], original.engine['resident_blocks'])
        self.assertLess(larger.engine['resident_blocks'], original.engine['resident_blocks'])
        # The head group is not in this list any more. A shorter request can
        # afford a wider group, because a slice is tokens x heads x 128 x 2
        # bytes: at 41472 tokens sixteen heads measured 6.75 GiB against
        # 10.05 at 72576, and the group is worth 13 to 51% where it fits.
        self.assertGreater(smaller.engine['head_chunk'], original.engine['head_chunk'])
        for key in ('ff_chunk', 'window_batch', 'attention', 'steps'):
            self.assertEqual(smaller.engine.get(key), original.engine.get(key))
        with self.assertRaises(ValueError):
            choose(hardware(), canvas=dict(geometry(), video_tokens=1))

    def test_twelve_thirtytwo_reserves(self):
        policy = choose(hardware(), available_backends={'sage2', 'cudnn'})
        self.assertEqual(policy.gpu_budget_bytes, int(11.5 * GiB))
        self.assertAlmostEqual(policy.ram_budget_bytes / GiB, 30.4)
        self.assertGreater(policy.engine['pin_host_gb'], 16.)
        # The measured requirement for the group this budget affords --
        # sixteen heads at 10.05 GiB here -- leaves room for three blocks.
        self.assertEqual(policy.engine['resident_blocks'], 3)
        self.assertLessEqual(policy.engine['resident_blocks'], RESIDENT_TARGET)
        self.assertFalse(policy.engine['prefetch'])

        # Sixteen heads at this budget: measured requirement 10.05 GiB.
        self.assertEqual(policy.engine['head_chunk'], 16)
        self.assertFalse(policy.engine['fp8_ff_recompute'])
        self.assertEqual(policy.engine['window_batch'], 4)

    def test_lower_sixteen_gib_band_prefetches_on_windows(self):
        from freevideo_engine.geometry import geometry
        from dataclasses import replace
        canvas = geometry(frames=243)
        tight = replace(hardware(vram=16, free=14.5, ram=16, available=7.9), system='Windows')
        plan = choose(tight, canvas=canvas, available_backends={'sage2'})
        self.assertEqual(plan.gpu_budget_bytes / GiB, 14.25)
        self.assertTrue(plan.engine['prefetch'])
        roomy = replace(tight, ram_total=32 * GiB, ram_available=28 * GiB)
        self.assertTrue(choose(roomy, canvas=canvas, available_backends={'sage2'}).engine['prefetch'])
        self.assertTrue(choose(replace(roomy, capability=(8, 9)), canvas=canvas).engine['prefetch'])
        for other in (replace(roomy, system='Linux', vram_free=14 * GiB),
                      replace(roomy, vram_free=13 * GiB)):
            self.assertFalse(choose(other, canvas=canvas, available_backends={'sage2'}).engine['prefetch'])

    def test_lower_sixteen_gib_band_slot_does_not_depend_on_architecture(self):
        # A 16 GB card with 2 GiB held by the desktop plans at 13.75 GiB. The
        # slot is one block charged to the same workspace on every architecture,
        # so Ada and int8 Ampere take it there just as they do from 14 GiB, and
        # pay for it out of residency rather than out of head groups.
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = dict(geometry(1344, 768, frames=243), task='t2va')
        for capability in ((12, 0), (8, 9), (8, 6)):
            with self.subTest(capability=capability):
                card = replace(hardware(capability=capability, vram=16, free=14, ram=80, available=64),
                               system='Windows')
                plan = choose(card, canvas=canvas, available_backends={'sage2'}, precision='int8')
                self.assertTrue(int(13.5 * GiB) <= plan.gpu_budget_bytes < 14 * GiB)
                self.assertTrue(plan.engine['prefetch'])
                self.assertFalse(plan.engine['attention_cpu_outputs'])
                self.assertFalse(plan.engine['residual_offload'])
                blackwell = choose(replace(card, capability=(12, 0)), canvas=canvas,
                                   available_backends={'sage2'}, precision='int8')
                self.assertEqual({k: plan.engine[k] for k in ('head_chunk', 'resident_blocks', 'pin_host_gb')},
                                 {k: blackwell.engine[k] for k in ('head_chunk', 'resident_blocks', 'pin_host_gb')})

    def test_reported_card_capacity_and_cgroup_reserve(self):
        # Driver-reported VRAM is often slightly below the nominal card size.
        item = hardware(vram=11.99)
        policy = choose(item, available_backends={'sage2'})
        # Sixteen heads reach this budget: their measured requirement at this
        # token count is 10.05 GiB, which an 11.99 GiB card covers.
        self.assertEqual(policy.engine['head_chunk'], 16)
        self.assertLess(policy.gpu_budget_bytes, int(11.5 * GiB))
        limited = Hardware.from_dict(dict(item.to_dict(), cgroup_ram_limit=20 * GiB))
        self.assertEqual(choose(limited).ram_budget_bytes, 19 * GiB)

    def test_real_usage_reduces_budgets(self):
        baseline = choose(hardware(), available_backends={'cudnn'})
        busy = choose(hardware(free=9, available=20), attention='cudnn', available_backends={'cudnn'})
        self.assertLess(busy.gpu_budget_bytes, baseline.gpu_budget_bytes)
        self.assertLess(busy.ram_budget_bytes, baseline.ram_budget_bytes)
        self.assertLess(busy.engine['pin_host_gb'], baseline.engine['pin_host_gb'])
        # The host attention buffer follows the budget, not the band. An
        # 8.5 GiB budget covers its 0.3 GiB peak out of residency, so the
        # outputs stay on the GPU; see the small-band corner test.
        self.assertFalse(busy.engine['attention_cpu_outputs'])

    def test_host_attention_buffer_follows_the_budget_not_the_band(self):
        """Keep the attention outputs on the GPU when the budget covers them.

        The buffer was tied to the whole small band with no arithmetic. Four
        corners of that band were measured on an H200 with the card as the
        ceiling, comparing host against GPU outputs and changing nothing else:

          8 GiB, 1344x768x243    7.34 -> 7.49 GiB peak, 49.23 -> 41.52 s/step
          8 GiB, 1024x1024x243   7.34 -> 7.57 GiB peak, 56.41 -> 42.20 s/step
          9 GiB, 1344x768x345    8.34 -> 8.56 GiB peak, 72.39 -> 53.25 s/step
         10 GiB, 1344x768x345    9.33 -> 9.37 GiB peak, 72.84 -> 53.60 s/step

        So it saves 0.04 to 0.23 GiB and costs 19% to 36%. Residency pays for
        it, having measured under 1% in this band. The 9 GiB corner sits only
        0.18 GiB above its own reserve and must keep the host buffer.
        """
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import GPU_ATTENTION_OUTPUT_BYTES
        self.assertEqual(GPU_ATTENTION_OUTPUT_BYTES, int(.3 * GiB))
        reference = geometry(frames=243)
        stretched = geometry(frames=345)
        # Room for the buffer: the outputs stay on the GPU and residency pays.
        for vram, canvas in ((8, reference), (10, stretched)):
            selected = choose(hardware(vram=vram, ram=32), canvas=canvas,
                              available_backends={'sage2'})
            with self.subTest(vram=vram, frames=canvas['frames']):
                self.assertFalse(selected.engine['attention_cpu_outputs'])
                self.assertFalse(selected.engine['grouped_attention_outputs'])
                paid = choose(hardware(vram=vram, ram=32), canvas=canvas,
                              available_backends={'sage2'}).engine['resident_blocks']
                self.assertLessEqual(paid * BLOCK_BYTES + GPU_ATTENTION_OUTPUT_BYTES,
                                     selected.gpu_budget_bytes)
        # No room: a 9 GiB card at 345 frames clears its reserve by 0.18 GiB.
        tight = choose(hardware(vram=9, ram=32), canvas=stretched, available_backends={'sage2'})
        self.assertTrue(tight.engine['attention_cpu_outputs'])
        self.assertTrue(tight.engine['grouped_attention_outputs'])
        # Above the band nothing changes: the buffer was never used there.
        for vram in (12, 24, 32):
            self.assertFalse(choose(hardware(vram=vram, ram=32), canvas=reference,
                                    available_backends={'sage2'}).engine['attention_cpu_outputs'])

    def test_5090_uses_live_free_vram_and_keeps_the_wider_head_group(self):
        """A 32 GiB card streams a few blocks rather than shrinking head groups.

        It used to hold all 50 blocks and drop to head 8 to afford them. Both
        halves of that trade were measured on an H200 at 1344x768x243 with the
        card as the ceiling:

          34 GiB cap, head 16 both sides
            50 resident, no prefetch   9.21 s/step   peak 29.76 GiB
            44 resident, prefetch      9.05 s/step   peak 28.14 GiB

          head 8 against head 16 at equal peak
            cap 15   9.93 -> 9.08     cap 16   9.96 -> 8.99
            cap 18  10.05 -> 9.01     cap 20  10.13 -> 9.10
            cap 31  10.00 -> 9.12

        So the last blocks were free to stream and the head group was worth
        about 10%. The streaming ran on a link measuring 47.7 to 54.1 GB/s,
        which is PCIe 5.0 x16 -- what this card has -- and moved 19.3 GiB in
        0.44 s of a 72 s request. The decoder stays fully resident either way,
        which is what distinguishes this from a low-VRAM configuration.

        Residency then stopped being a way to spend the rest of the card:
        holding 8 blocks measured 9.15 s/step at a 16.61 GiB peak against
        9.28 s at 29.75 GiB for 48, so the block count follows what host RAM
        needs held rather than what the card could hold.
        """
        idle = choose(hardware(vram=32), available_backends={'sage2'})
        busy = choose(hardware(vram=32, free=20), available_backends={'sage2'})
        crowded = choose(hardware(vram=32, free=12), available_backends={'sage2'})
        self.assertAlmostEqual(idle.gpu_budget_bytes / GiB, 31.2)
        # The idle card also affords all 56 heads in one group beside those
        # blocks (21.06 + 3.22 GiB at 72576 tokens), measured 10% faster per
        # second-pass step; the busy one 28 (14.89 + 3.22), 8.5% faster.
        self.assertEqual((idle.engine['head_chunk'], idle.engine['ff_chunk'], idle.engine['resident_blocks']),
                         (ALL_HEADS, 2048, RESIDENT_TARGET))
        self.assertEqual((busy.engine['head_chunk'], busy.engine['ff_chunk']), (28, 2048))
        # 32 GiB of RAM holds the other 42 blocks, so nothing is reread from
        # disk and the card keeps the rest of its memory.
        self.assertFalse(idle.engine['stream_weights'])
        self.assertLess(idle.engine['resident_blocks'] * BLOCK_BYTES, 4 * GiB)
        # The seven streamed blocks keep their host copies, and prefetch keeps
        # their transfers off the critical path.
        self.assertGreater(idle.engine['pin_host_gb'], 0.)
        self.assertLessEqual(idle.engine['pin_host_gb'] * 1e9,
                             (50 - idle.engine['resident_blocks']) * BLOCK_BYTES)
        self.assertTrue(idle.engine['prefetch'])
        self.assertFalse(idle.decoder['offload'])
        self.assertFalse(idle.decoder['pin_weights'])
        # Less free VRAM does not mean fewer blocks while RAM still holds the
        # rest: both take the count that measured fastest. A card too small
        # for even that is capped by what it can hold, which is what the
        # crowded case is.
        self.assertEqual(busy.engine['resident_blocks'], idle.engine['resident_blocks'])
        self.assertGreater(busy.engine['resident_blocks'], crowded.engine['resident_blocks'])
        self.assertFalse(crowded.engine['stream_weights'])
        self.assertLessEqual(busy.gpu_budget_bytes, int(19.5 * GiB))
        self.assertTrue(busy.decoder['offload'])

    def test_named_architectures_cover_every_admitted_capability(self):
        """Keep the established families named after removing setup's allowlist."""
        admitted = ((8, 0), (8, 6), (8, 9), (9, 0), (12, 0))
        for capability in admitted:
            with self.subTest(capability=capability):
                named = hardware(capability=capability).architecture
                self.assertNotEqual(named, 'other')
        self.assertEqual(hardware(capability=(9, 0)).architecture, 'hopper')

    def test_architecture_policies_are_explicit(self):
        for cap, expected in [((8, 6), 'bf16-weight-only'), ((8, 9), 'native-fp8'),
                              ((9, 0), 'native-fp8'), ((12, 0), 'native-fp8')]:
            with self.subTest(capability=cap):
                policy = choose(hardware(capability=cap), available_backends={'sage2'})
                self.assertEqual(policy.engine['linear_compute'], expected)
                self.assertIn('candidate', policy.evidence)

    def test_nominal_limits_do_not_create_capacity(self):
        item = hardware(vram=12, free=10.2, ram=16)
        policy = choose(item, vram_gib=48, ram_gib=64)
        self.assertLess(policy.gpu_budget_bytes, int(10.2 * GiB))
        self.assertLess(policy.ram_budget_bytes, item.ram_total)
        # Residency follows the real budget, never the nominal cap. The
        # reserve is the measured requirement for the group at this token
        # count, not the band's single reference figure.
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import activation_bytes
        reserve = activation_bytes(policy.engine['head_chunk'], geometry()['video_tokens'])
        self.assertLessEqual(policy.engine['resident_blocks'] * BLOCK_BYTES + reserve,
                             policy.gpu_budget_bytes)
        self.assertLessEqual(policy.engine['pin_host_gb'] * 1e9,
                             (50 - policy.engine['resident_blocks']) * BLOCK_BYTES)

    def test_a_budget_under_the_activation_reserve_is_refused_before_loading(self):
        """Residual staging reduces the estimate; it does not make it zero."""
        with self.assertRaises(ValueError) as caught:
            choose(hardware(vram=6.4, ram=32), available_backends={'sage2'})
        message = str(caught.exception)
        self.assertIn('activations, fixed weights', message)
        self.assertIn('planning estimate, not a measured OOM', message)
        self.assertIn('VRAM shortfall:', message)

    def test_seven_gib_keeps_staging_because_its_outputs_are_on_the_host(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(frames=243)
        for ram in (8, 16, 32):
            with self.subTest(ram=ram):
                h = hardware(vram=7, ram=ram, available=ram)
                p = choose(h, canvas=canvas, available_backends={'sage2'})
                # This asserted the opposite, on an H200 with the capacity
                # simulated: whole-device peak 6.33 GiB with staging on and
                # off at four RAM sizes, 38.25 against 19.04 s/NFE, so the
                # staging looked like pure cost. Running the same pair at that
                # budget on the RTX PRO 6000 it was derived from, the
                # unstaged configuration died in its first sampling step --
                # 112 MiB wanted, 18.86 MiB free, 7.665 GiB whole-device peak
                # -- while the staged one completed at 6.712 GiB and 36.86
                # s/NFE. The H200's peak tracked its budget because nothing
                # there enforced one.
                self.assertTrue(p.engine['residual_offload'])
                self.assertEqual(p.engine['head_chunk'], 4)
                self.assertEqual(p.engine['resident_blocks'], 0)
                # The budget cannot also hold the attention outputs, which is
                # what distinguishes this route from the 8 GiB one above it.
                self.assertTrue(p.engine['attention_cpu_outputs'])
                self.assertEqual(p.engine['window_batch'], 4)
        windows = choose(replace(hardware(vram=7, ram=32, available=32), system='Windows'),
                         canvas=canvas, available_backends={'sage2'})
        self.assertTrue(windows.engine['residual_offload'])
        # A 6 GiB card stays refused. It fits the same path at 5.90 GiB of its
        # 6.00, and every chunk knob left it exactly there -- ff 256/512/1024,
        # projection 512/1024 and head 2 all peaked 5.90 -- so 0.10 GiB is all
        # the growth it could ever have.
        with self.assertRaises(ValueError):
            choose(hardware(vram=6, ram=32, available=32), canvas=canvas,
                   available_backends={'sage2'})

    def test_int8_budget_between_the_four_head_reserve_and_its_outputs_keeps_the_no_weights_route(self):
        """No Linux card with more free memory is given the slower placement.

        A 544x960x243 request has a four-head reserve of 5.33 GiB. Cards with
        5.2 to 5.8 GiB free took the no-weights route; those with 5.8 to 6.1
        GiB admitted the reserve, could not hold the outputs beside it, and
        were handed host outputs with staged residuals."""
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = dict(geometry(544, 960, frames=243), task='t2va', steps=8)
        plans = {}
        for free in [x / 100 for x in range(524, 640, 2)]:
            h = replace(hardware(vram=8, ram=48, available=48), vram_free=int(free * GiB))
            plans[free] = choose(h, canvas=canvas, available_backends={'sage2'}, precision='int8').engine
        for free, engine in plans.items():
            with self.subTest(free=free):
                self.assertFalse(engine['residual_offload'], free)
                self.assertFalse(engine['attention_cpu_outputs'], free)
                self.assertEqual(engine['resident_blocks'], 0)

    def test_no_card_is_given_host_outputs_without_staging(self):
        """The configuration that died on the PRO 6000, across the whole band.

        Outputs in host memory means the budget could not hold them on the
        card, and staging is worth 0.95 GiB of peak in exactly that regime.
        Two separate branches produced the pair without it, so this sweeps
        rather than naming a card: six Linux sizes and two Windows ones were
        shipping it.
        """
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(frames=243)
        seen = 0
        for system in ('Linux', 'Windows'):
            for tenths in range(58, 180, 2):
                free = tenths / 10.
                h = replace(hardware(vram=48, ram=32, free=free, available=32), system=system)
                try:
                    engine = choose(h, canvas=canvas, available_backends={'sage2'}).engine
                except ValueError:
                    continue
                if engine['attention_cpu_outputs']:
                    seen += 1
                    self.assertTrue(engine['residual_offload'],
                                    '%s %.1f GiB free: host outputs without staging'
                                    % (system, free))
        self.assertGreater(seen, 8)

    def test_the_decoder_workspace_is_not_charged_beside_the_sampling_tables(self):
        """The decoder runs after sampling releases its tables.

        A full-size 8 GiB request was refused for the sum of the decoder
        workspace and the sampling-time AdaLN table, although the decoder
        never runs while that table is allocated. The decoder workspace alone
        still has to fit the budget.
        """
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import decoder_workspace
        canvas = dict(geometry(1920, 1088, seconds=8.0), steps=20, task='i2va')
        h = Hardware('NVIDIA GeForce RTX 3070', (8, 6), int(8 * GiB), int(6.95 * GiB),
                     int(96 * GiB), int(76 * GiB), system='Windows')
        p = choose(h, canvas=canvas, precision='int8')
        self.assertGreaterEqual(p.gpu_budget_bytes, decoder_workspace(canvas))
        self.assertEqual(p.decoder['resident_blocks'], 0)
        for system in ('Windows', 'Linux'):
            with self.subTest(system=system), self.assertRaises(ValueError):
                choose(replace(h, vram_free=int(6.75 * GiB), system=system), canvas=canvas, precision='int8')

    def test_the_refused_pro6000_budget_is_admitted_on_linux_only(self):
        """It was refused for wanting 6.4, and then it ran.

        The request was 0.133 GiB short of the 6.4 estimate at a 6.267 GiB
        budget. Run there with the plan this branch builds, it completed all
        eight steps at 36.86 s/NFE with a 6.712 GiB whole-device NVML peak --
        6.179 of it the client's, the rest the MPS server's own allocation --
        so the estimate was high by about 0.2 GiB. Windows keeps the old floor
        until the same run exists there, because 0.09 GiB of margin is not
        enough to assume a platform that spills silently instead of failing.
        """
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(1344, 768, frames=243)
        h = hardware(vram=8, ram=16, free=6.467, available=16)
        p = choose(h, canvas=canvas, available_backends={'sage2'})
        self.assertAlmostEqual(p.gpu_budget_bytes / GiB, 6.267, places=3)
        # Exactly the configuration that was measured: head 4, nothing
        # resident, outputs on the host, residuals staged.
        self.assertEqual((p.engine['head_chunk'], p.engine['resident_blocks']), (4, 0))
        self.assertTrue(p.engine['attention_cpu_outputs'])
        self.assertTrue(p.engine['residual_offload'])
        with self.assertRaises(ValueError):
            choose(replace(h, system='Windows'), canvas=canvas, available_backends={'sage2'})
        # Below the measured budget it still refuses, and says the new number.
        with self.assertRaises(ValueError) as caught:
            choose(hardware(vram=8, ram=16, free=6.2, available=16), canvas=canvas,
                   available_backends={'sage2'})
        self.assertIn('minimum 6.25 GiB', str(caught.exception))

    def test_tight_foreground_vram_spends_growth_reserve_without_changing_request(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(frames=243)
        for system in ('Windows', 'Linux'):
            for total in (8, 12, 24):
                with self.subTest(system=system, total=total):
                    h = replace(hardware(vram=total, free=6.8, available=20), system=system)
                    p = choose(h, canvas=canvas, available_backends={'sage2'})
                    reserve = .25 if system == 'Windows' else .2
                    self.assertAlmostEqual(p.gpu_system_reserve_bytes/GiB, reserve)
                    self.assertAlmostEqual(p.gpu_budget_bytes/GiB, 6.8 - reserve)
                    # Staging saves no peak here and costs 1.8x. Measured at
                    # three budgets over complete eight-step requests, staging
                    # on and off, resident 0: 6.267 -> 6.098 GiB both ways and
                    # 35.03 against 19.12 s/NFE, 6.500 -> 6.330 both and 38.25
                    # against 19.04, 5.500 -> 5.900 both and 41.25 against
                    # 19.94. The first of those had its reserve reduced exactly
                    # as this fixture does. Windows keeps staging: exceeding
                    # the card there is a silent WDDM spill rather than an
                    # error and the pair has no Windows measurement.
                    # This asserted staging only on Windows, from the same
                    # H200 pair the PRO 6000 refuted: the unstaged half of it
                    # OOMs on a real card at this budget. The outputs are on
                    # the host here, so the residuals are staged everywhere.
                    self.assertTrue(p.engine['residual_offload'])
                    self.assertEqual(p.engine['resident_blocks'], 0)
                    # The head group is the same on every platform; window
                    # batching follows the architecture, and this fixture's
                    # (12, 0) is not Ampere.
                    self.assertEqual(p.engine['head_chunk'], 4)
                    self.assertEqual(p.engine['window_batch'], 4)
                    self.assertEqual(p.engine['attention'], 'sage2/sage2')
                    self.assertNotIn('steps', p.engine)
                    self.assertEqual(canvas, geometry(frames=243))
                    self.assertLess(p.ram_budget_bytes, h.ram_available)
                    self.assertEqual(any('reserve reduced' in note for note in p.notes), system != 'Windows')
        with self.assertRaises(ValueError):
            choose(h, canvas=geometry(frames=345), available_backends={'sage2'})

    def test_reserve_relaxation_honors_explicit_caps_and_cannot_manufacture_memory(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError
        h = replace(hardware(vram=8, free=6.9, available=20), system='Windows')
        canvas = geometry(frames=243)
        p = choose(h, gpu_reserve_gib=.2, canvas=canvas)
        self.assertAlmostEqual(p.gpu_budget_bytes/GiB, 6.7)
        for kwargs in ({'gpu_reserve_gib': 1.}, {'vram_gib': 6.5}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ResourceBudgetError):
                choose(h, canvas=canvas, **kwargs)
        for reserve in (0, -.2, .19, float('nan'), float('inf')):
            with self.subTest(reserve=reserve), self.assertRaises(ValueError):
                choose(h, gpu_reserve_gib=reserve, canvas=canvas)
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(replace(h, vram_free=int(6.5*GiB)), canvas=canvas)
        self.assertAlmostEqual(caught.exception.details['gpu_budget_bytes']/GiB, 6.25)
        self.assertAlmostEqual(caught.exception.details['gpu_minimum_bytes']/GiB, 6.4)

    def test_automatic_headroom_matches_platform_default_and_manual_choice(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        for system in ('Windows', 'Linux'):
            for total in (8, 12, 16, 24, 32, 96):
                h = replace(hardware(vram=total, free=total-.5), system=system)
                for canvas in (geometry(frames=243), geometry(1024, 576, frames=124)):
                    with self.subTest(system=system, total=total, tokens=canvas['video_tokens']):
                        original = .25 if system == 'Windows' else max(.5, min(1., h.vram_free/GiB*.025))
                        auto = choose(h, canvas=canvas)
                        explicit = choose(h, canvas=canvas, gpu_reserve_gib=original)
                        self.assertEqual(auto.gpu_budget_bytes, explicit.gpu_budget_bytes)
                        self.assertEqual(auto.engine, explicit.engine)
                        self.assertEqual(auto.decoder, explicit.decoder)

    def test_int8_staging_admits_six_gib_laptops_with_the_measured_placement(self):
        """An RTX 3060 Laptop (6 GiB, 5.01 free) was refused a 1184x672 10 s request
        by an estimate measured on per-tensor FP8, whose FF stash int8 never makes."""
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError, int8_gpu_output_need
        laptop = replace(hardware(capability=(8, 6), vram=6441926656 / GiB, free=5379194880 / GiB,
                                  ram=15.8, available=7.4), system='Windows')
        request = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        def plan(width, height, card=laptop, **options):
            engine = choose(card, canvas=geometry(width, height, seconds=10), **request, **options).engine
            return engine['head_chunk'], engine['attention_cpu_outputs'], engine['residual_offload'], engine['resident_blocks']
        # On Linux, outputs on the card and two blocks,
        # measured at a 4.20 GiB reserved peak under that 4.76 GiB budget.
        self.assertEqual(plan(1184, 672, replace(laptop, system='Linux'), gpu_reserve_gib=.25), (4, False, True, 2))
        # Windows measured 4.21 GiB at 72576 tokens on an RTX 3090 (never
        # extrapolated lower), which with its margin fits this laptop's budget:
        # outputs on the card, and staging holds no blocks.
        self.assertEqual(plan(1184, 672), (4, False, True, 0))
        self.assertEqual(plan(1344, 768), (4, False, True, 0))
        # Outputs on the card measured 4.18 GiB at 72576 tokens, so on Linux
        # they move to the card once that plus margin fits.
        tokens = geometry(1344, 768, seconds=10)['video_tokens']
        self.assertEqual(int8_gpu_output_need(tokens), int(4.18 * GiB) + int(.25 * GiB))
        linux = replace(laptop, system='Linux')
        self.assertTrue(plan(1344, 768, replace(linux, vram_free=int(4.6 * GiB)), gpu_reserve_gib=.25)[1])
        self.assertEqual(plan(1344, 768, linux, gpu_reserve_gib=.25), (4, False, True, 0))
        # Windows follows its own measurement plus a 0.5 GiB margin, and the
        # FP8-derived estimate where that is lower.
        seven = replace(laptop, vram_total=int(8 * GiB))
        self.assertEqual(plan(1344, 768, replace(seven, vram_free=int(5.6 * GiB))), (4, False, True, 0))
        # At 7.1 GiB free the Ampere eight-head reserve also fits; tighter
        # budgets above still keep four heads.
        self.assertEqual(plan(1344, 768, replace(seven, vram_free=int(7.1 * GiB))), (8, False, True, 0))
        self.assertEqual(plan(1024, 576), (4, False, True, 0))
        # Per-tensor FP8 keeps its stash and its refusal.
        for width, height in ((1184, 672), (1344, 768)):
            with self.assertRaises(ResourceBudgetError):
                choose(laptop, canvas=geometry(width, height, seconds=10),
                       available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2')

    def test_sixteen_step_reference_request_keeps_outputs_on_a_six_gib_card(self):
        """Against the 72576-token figure held for Windows, a 4.53 GiB budget
        left a 56721-token reference request 0.18 GiB short and moved its
        attention outputs to host memory. The PRO 6000 curve decides that, still with the
        0.5 GiB Windows margin; the head-8 estimate keeps the held figure."""
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import int8_gpu_output_need
        card = replace(hardware(capability=(8, 6), vram=6441926656 / GiB, free=5367660544 / GiB,
                                ram=16852574208 / GiB, available=6513377280 / GiB), system='Windows')
        canvas = dict(geometry(1184, 672, frames=243), task='ref2va', steps=16,
                      reference_video_tokens=777, reference_audio_tokens=0)
        request = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        engine = choose(card, canvas=canvas, **request).engine
        self.assertEqual((engine['head_chunk'], engine['attention_cpu_outputs'], engine['grouped_attention_outputs'],
                          engine['residual_offload'], engine['resident_blocks']), (4, False, False, True, 0))
        # The held figure is unchanged; only the output decision reads the low curve.
        self.assertEqual(int8_gpu_output_need(40000, windows=True), int8_gpu_output_need(72576, windows=True))
        self.assertAlmostEqual(int8_gpu_output_need(56721, windows=True, below_measured=True) / GiB,
                               3.43 + (4.21 - 3.43) * (56721 - 55944) / (72576 - 55944) + .5, places=3)
        self.assertEqual(int8_gpu_output_need(56721, windows=False, below_measured=True),
                         int8_gpu_output_need(56721, windows=False))
        # A card whose budget the low curve does not cover still stages to host memory.
        tight = replace(card, vram_free=int(4.15 * GiB))
        self.assertTrue(choose(tight, canvas=canvas, **request).engine['attention_cpu_outputs'])
        # LoRA keeps the full-height tail and its host outputs.
        lora = dict(lora_max_block_bytes=64 * 2**20, lora_root_bytes=16 * 2**20)
        self.assertTrue(choose(card, canvas=canvas, **request, **lora).engine['attention_cpu_outputs'])

    def test_a_weight_change_is_charged_beside_the_weights_and_none_changes_nothing(self):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import WEIGHT_CHANGE_WORKSPACE
        taken = []
        for vram, ram in ((8, 24), (12, 32), (16, 24), (24, 64), (96, 128)):
            for seconds in (5, 10):
                card = hardware(vram=vram, free=vram - 1, ram=ram, available=ram - 6)
                request = dict(canvas=geometry(1344, 768, seconds=seconds), available_backends={'sage2', 'torch-flash'}, precision='int8')
                plain = choose(card, **request)
                self.assertEqual(choose(card, **request, weight_change_bytes=0).to_dict(), plain.to_dict())
                self.assertNotIn('weight_change_bytes', plain.to_dict())
                change = int(1.27e9)
                with_it = choose(card, **request, weight_change_bytes=change)
                self.assertEqual(with_it.to_dict()['weight_change_bytes'], change)
                a, b = plain.engine, with_it.engine
                self.assertLessEqual(b['resident_blocks'], a['resident_blocks'])
                self.assertGreaterEqual(b['resident_blocks'], a['resident_blocks'] - 1)
                self.assertGreater(WEIGHT_CHANGE_WORKSPACE, 31e6)
                if a['resident_blocks'] == b['resident_blocks']:
                    taken.append(round((a['pin_host_gb'] - b['pin_host_gb']) * 1e9 / change, 2))
                self.assertLess(b['pin_host_gb'] * 1e9 + change, with_it.ram_budget_bytes)
                self.assertEqual({k: v for k, v in a.items() if k not in ('resident_blocks', 'pin_host_gb')},
                                 {k: v for k, v in b.items() if k not in ('resident_blocks', 'pin_host_gb')})
        self.assertIn(1., taken)        # weights that would have been kept in memory make room for it

    def test_windows_int8_outputs_follow_the_windows_measurement(self):
        """Windows int8 staging keeps attention outputs on the card where the
        RTX 3090 measurement plus margin fits, including requests whose head-8
        workspace estimate already exceeds the budget."""
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import int8_gpu_output_need
        request = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        def plan(card, width, height, seconds):
            engine = choose(card, canvas=geometry(width, height, seconds=seconds), **request).engine
            return engine['head_chunk'], engine['attention_cpu_outputs'], engine['residual_offload'], engine['resident_blocks']
        def windows(capability, vram, free, ram, available):
            return replace(hardware(capability=capability, vram=vram / GiB, free=free / GiB,
                                    ram=ram / GiB, available=available / GiB), system='Windows')
        ampere = windows((8, 6), 8589410304, 7395606528, 102976409600, 87120353760)
        blackwell = windows((12, 0), 8518041600, 7250903040, 16938131456, 11969048576)
        ada = windows((8, 9), 17175150592, 15972958208, 33752997888, 18696105984)
        # 1344x768x243: the staged eight-head reserve includes Ampere's
        # additional 0.3 GiB and still fits this card's 6.64 GiB budget.
        self.assertEqual(plan(ampere, 1344, 768, 10), (8, False, True, 0))
        # 1344x768x362 measured 5.97 GiB; with the margin that fits 6.50.
        self.assertEqual(plan(blackwell, 1344, 768, 15), (4, False, True, 0))
        # 1920x1088x362: the head-8 estimate exceeds 14.6 GiB, and staging
        # only the residual measured 11.27, so only the residual moves.
        self.assertEqual(plan(ada, 1920, 1088, 15), (4, False, True, 0))
        # Linear between measured token counts, never below the first.
        self.assertEqual(int8_gpu_output_need(40000, windows=True), int8_gpu_output_need(72576, windows=True))
        self.assertAlmostEqual(int8_gpu_output_need((72576 + 107856) // 2, windows=True) / GiB,
                               (4.21 + 5.97) / 2 + .5, places=3)
        # A LoRA branch keeps the full-height attention tail: those requests
        # are planned exactly as before, on both platforms.
        lora = dict(lora_max_block_bytes=64 * 2**20, lora_root_bytes=16 * 2**20)
        def lora_plan(card, width, height, seconds):
            engine = choose(card, canvas=geometry(width, height, seconds=seconds), **request, **lora).engine
            return engine['attention_cpu_outputs']
        self.assertTrue(lora_plan(ampere, 1344, 768, 10))
        self.assertTrue(lora_plan(ada, 1920, 1088, 15))
        self.assertEqual(int8_gpu_output_need(72576, full_tail=True), int(5.14 * GiB) + int(.25 * GiB))
        self.assertIsNone(int8_gpu_output_need(72576, windows=True, full_tail=True))

    def test_a_refusal_at_two_megapixels_names_the_one_megapixel_size_when_it_fits(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError, describe_alternatives, feasible_alternatives
        laptop = replace(hardware(capability=(8, 6), vram=6., free=5.01, ram=39.7, available=19.72), system='Windows')
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        canvas = geometry(1920, 1088, frames=226)
        with self.assertRaises(ResourceBudgetError):
            choose(laptop, canvas=canvas, **options)
        rows = feasible_alternatives(laptop, canvas, **options)
        self.assertEqual([(row['kind'], row['width'], row['height'], row['frames']) for row in rows],
                         [('smaller', 1376, 768, 226)])
        choose(laptop, canvas=geometry(1376, 768, frames=226), **options)
        self.assertEqual(describe_alternatives(rows), 'Fits now: 1376x768 at 9.4 s.')

    def test_the_length_a_refusal_names_is_the_one_that_was_admitted(self):
        # A length rounded up to a tenth is one step of frames longer when it is asked for: 158 frames were named 6.6 s.
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import smaller_requests
        for longest in range(39, 740, 17):
            row = smaller_requests(1344, 768, longest + 17, lambda width, height, frames: frames <= longest)[0]
            with self.subTest(frames=longest):
                self.assertEqual((row['kind'], row['frames']), ('shorter', longest))
                self.assertEqual(geometry(1344, 768, seconds=row['seconds'])['frames'], longest)

    def test_a_very_large_request_is_offered_the_largest_size_that_fits(self):
        from freevideo_engine.policy import smaller_requests
        rows = smaller_requests(8192, 4352, 56, lambda width, height, frames: width * height <= 21_300_000)
        self.assertEqual([row['kind'] for row in rows], ['smaller'])
        self.assertGreater(rows[0]['width'] * rows[0]['height'], 16_000_000)
        self.assertEqual((rows[0]['width'] % 32, rows[0]['height'] % 32, rows[0]['frames']), (0, 0, 56))

    def test_a_refusal_names_smaller_requests_this_gpu_can_plan_now(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.generate import low_memory_mode, suggest_alternatives
        from freevideo_engine.policy import ResourceBudgetError, describe_alternatives, feasible_alternatives
        laptop = replace(hardware(capability=(8, 6), vram=6441926656 / GiB, free=5379194880 / GiB,
                                  ram=15.8, available=7.4), system='Windows')
        options = dict(available_backends={'sage2', 'torch-flash'}, attention='sage2/sage2', precision='int8')
        canvas = geometry(1344, 768, seconds=15)
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(laptop, canvas=canvas, **options)
        rows = feasible_alternatives(laptop, canvas, **options)
        self.assertEqual([(row['kind'], row['width'], row['height']) for row in rows],
                         [('shorter', 1344, 768), ('smaller', 960, 544)])
        # Each suggestion is admitted by the same planner, and the longer one is not.
        for row in rows:
            choose(laptop, canvas=geometry(row['width'], row['height'], frames=row['frames']), **options)
        with self.assertRaises(ResourceBudgetError):
            choose(laptop, canvas=geometry(1344, 768, frames=rows[0]['frames'] + 17), **options)
        self.assertEqual(describe_alternatives(rows), 'Fits now: 1344x768 up to 10.8 s; 960x544 at 15.0 s.')
        error = caught.exception
        suggest_alternatives(error, laptop, dict(options, canvas=canvas))
        self.assertIn('Fits now: 1344x768 up to 10.8 s', str(error))
        self.assertEqual(error.details['alternatives'], rows)
        # A new prompt is planned for its text encoder first, under the video
        # stage's VRAM floor, so that refusal names the same requests.
        with self.assertRaises(ResourceBudgetError) as encoding:
            choose(laptop, canvas=canvas, stage='encoding', **options)
        suggest_alternatives(encoding.exception, laptop, dict(options, canvas=canvas, stage='encoding'))
        self.assertEqual(encoding.exception.details['alternatives'], rows)
        self.assertIn('Fits now: 1344x768 up to 10.8 s', str(encoding.exception))
        # With too little RAM for any video nothing is suggested: no smaller one would start either.
        starved = replace(laptop, ram_available=int(3 * GiB))
        small_canvas = geometry(1344, 768, seconds=10)
        with self.assertRaises(ResourceBudgetError) as ram:
            choose(starved, canvas=small_canvas, **options)
        before = str(ram.exception)
        suggest_alternatives(ram.exception, starved, dict(options, canvas=small_canvas))
        self.assertEqual(str(ram.exception), before)
        self.assertNotIn('alternatives', ram.exception.details)
        # The placements that trade speed for memory are what the panel reports.
        engine = choose(laptop, canvas=geometry(1344, 768, seconds=10), **options).engine
        self.assertEqual(low_memory_mode(engine), dict(staging=True, host_outputs=False))
        engine = choose(laptop, canvas=geometry(1184, 672, frames=345), **options).engine
        self.assertEqual(low_memory_mode(engine), dict(staging=True, host_outputs=True))
        roomy = replace(hardware(capability=(8, 9), vram=24, free=23, ram=64), system='Windows')
        self.assertIsNone(low_memory_mode(choose(roomy, canvas=geometry(1344, 768, seconds=10), **options).engine))

    def test_a_vram_refusal_says_the_free_vram_that_starts_the_request(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.generate import suggest_alternatives
        from freevideo_engine.policy import ResourceBudgetError, free_vram_needed
        busy = replace(hardware(vram=94.97, free=0.93, ram=62.27, available=13.19), system='Linux')
        canvas = geometry(1344, 768, seconds=10)
        options = dict(available_backends={'cudnn', 'sage2', 'torch-flash'}, precision='fp8')
        stages = (dict(options, canvas=canvas, stage='encoding'), dict(options, canvas=canvas))

        def starts(free):
            try:
                for each in stages:
                    choose(replace(busy, vram_free=free), **each)
            except ResourceBudgetError:
                return False
            return True

        with self.assertRaises(ResourceBudgetError) as caught:
            choose(busy, **stages[0])
        error = caught.exception
        needed = free_vram_needed(busy, **stages[0])
        # The figure named starts the request, and it is the least that does (to a tenth of a GiB).
        self.assertTrue(starts(needed))
        self.assertFalse(starts(needed - GiB // 10))
        # The refusal's own minimum is the refusing path's: freeing only up to it is refused again.
        self.assertFalse(starts(error.details['gpu_minimum_bytes'] + error.details['gpu_reserve_bytes']))
        floor = error.details['gpu_minimum_bytes']
        suggest_alternatives(error, busy, stages[0])
        self.assertNotIn('alternatives', error.details)
        self.assertEqual(error.details['gpu_free_needed_bytes'], needed)
        # The minimum and the shortfall are then those of the whole request; the refusing check's floor is kept beside them.
        self.assertEqual(error.details['gpu_shortfall_bytes'], needed - busy.vram_free)
        self.assertEqual(error.details['gpu_refusing_minimum_bytes'], floor)
        self.assertIn('VRAM shortfall: %.2f GiB.' % ((needed - busy.vram_free) / GiB), str(error))
        line = str(error).splitlines()[-1]
        self.assertRegex(line, r'^Free VRAM needed: about \d+\.\d GiB; free now: 0\.9 GiB of 95\.0 GiB\.$')
        self.assertTrue(starts(int(float(line.split('about ')[1].split(' ')[0]) * GiB)))
        # A card too small for the request even when empty: nothing to free, so no such line.
        tiny = replace(hardware(vram=3, free=1, ram=64), system='Linux')
        self.assertIsNone(free_vram_needed(tiny, **stages[0]))

    def test_a_card_too_small_only_because_of_the_reserve_set_is_not_said_to_be_too_small(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.generate import suggest_alternatives
        from freevideo_engine.policy import ResourceBudgetError
        busy = replace(hardware(capability=(8, 6), vram=6, free=1, ram=32, available=20), system='Windows')
        options = dict(available_backends={'cudnn', 'sage2'}, precision='int8', gpu_reserve_gib=2,
                       canvas=dict(geometry(1344, 768, frames=240), task='ref2va', steps=16), stage='encoding')
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(busy, **options)
        suggest_alternatives(caught.exception, busy, options)
        line = str(caught.exception).splitlines()[-1]
        self.assertRegex(line, r'^Free VRAM needed: about \d\.\d GiB; .* of 6\.0 GiB\. Set Reserved VRAM to automatic as well\.$')
        # Freed that far, with the reserve back to automatic, the request starts.
        choose(replace(busy, vram_free=int(float(line.split('about ')[1].split(' ')[0]) * GiB)), **dict(options, gpu_reserve_gib=None))

    def test_a_larger_card_is_named_without_the_reserve_the_user_set(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.generate import suggest_alternatives
        from freevideo_engine.policy import ResourceBudgetError
        laptop = replace(hardware(capability=(8, 6), vram=6, free=5.04, ram=15.7, available=5.4), system='Windows')
        options = dict(available_backends={'cudnn', 'sage2'}, precision='int8', stage='generation',
                       canvas=dict(geometry(1344, 768, frames=30 * 24), task='ref2va', steps=16))

        def said(reserve):
            asked = dict(options) if reserve is None else dict(options, gpu_reserve_gib=reserve)
            with self.assertRaises(ResourceBudgetError) as caught:
                choose(laptop, **asked)
            suggest_alternatives(caught.exception, laptop, asked)
            return caught.exception.details['gpu_free_needed_bytes'], str(caught.exception).splitlines()[-1]

        needed, line = said(None)
        self.assertRegex(line, r'^This request needs a GPU with about \d+\.\d GiB of free VRAM; this one has 6\.0 GiB in all\.$')
        self.assertEqual(said(4), (needed, line + ' Set Reserved VRAM to automatic as well.'))

    def test_a_request_beyond_this_card_says_what_it_really_needs(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.generate import suggest_alternatives
        from freevideo_engine.policy import ResourceBudgetError
        laptop = replace(hardware(capability=(8, 6), vram=6, free=5.04, ram=15.7, available=5.4), system='Windows')
        options = dict(available_backends={'cudnn', 'sage2'}, precision='int8')
        needs = []
        for seconds in (15, 30, 65):
            canvas = dict(geometry(1344, 768, frames=seconds * 24), task='ref2va', steps=16)
            for stage in ('encoding', 'generation'):
                with self.subTest(seconds=seconds, stage=stage):
                    with self.assertRaises(ResourceBudgetError) as caught:
                        choose(laptop, canvas=canvas, stage=stage, **options)
                    error = caught.exception
                    said = error.details['gpu_shortfall_bytes']
                    suggest_alternatives(error, laptop, dict(options, canvas=canvas, stage=stage))
                    needed = error.details['gpu_free_needed_bytes']
                    larger = replace(laptop, vram_total=max(needed, laptop.vram_total), vram_free=needed)
                    choose(larger, canvas=canvas, stage=stage, **options)
                    choose(larger, canvas=canvas, **options)
                    with self.assertRaises(ResourceBudgetError):
                        choose(replace(larger, vram_free=needed - GiB // 10), canvas=canvas, **options)
                    self.assertEqual(error.details['gpu_shortfall_bytes'], needed - laptop.vram_free)
                    self.assertGreater(error.details['gpu_shortfall_bytes'], said)
                    self.assertEqual(str(error).count('VRAM shortfall:'), 1)
                    self.assertIn('VRAM shortfall: %.2f GiB.' % ((needed - laptop.vram_free) / GiB), str(error))
                    self.assertRegex(str(error).splitlines()[-1],
                                     r'^This request needs a GPU with about \d+\.\d GiB of free VRAM; this one has 6\.0 GiB in all\.$')
                    self.assertNotIn('Free VRAM needed:', str(error))
            needs.append(needed)
        self.assertEqual(needs, sorted(needs))  # a longer video needs more, and says so
        self.assertGreater(needs[-1], 3 * needs[0])

    def test_the_figures_say_too_large_for_the_card_exactly_when_it_is(self):
        # A canvas card has the numbers alone: two that round to the same would be read as "free some memory".
        import re
        from freevideo_engine.policy import describe_free_vram
        for total in (23.94, 23.95, 23.96, 23.99, 24., 24.04, 31.84):
            for over in (-.3, -.06, -.02, 0, .001, .02, .06, .3):
                card_here = hardware(vram=total)
                line = describe_free_vram(card_here, card_here.vram_total + int(over * GiB))
                needed, *_, card = map(float, re.findall(r'\d+\.\d', line))
                with self.subTest(total=total, over=over, line=line):
                    self.assertEqual(needed > card, over > 0)
                    self.assertEqual('in all' in line, over > 0)
                    self.assertLessEqual(abs(needed - total - over), .2)

    def test_a_card_that_is_large_enough_once_ram_is_free_is_not_called_too_small(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.generate import suggest_alternatives
        from freevideo_engine.policy import ResourceBudgetError
        options = dict(available_backends={'cudnn', 'sage2'}, precision='int8', stage='generation',
                       canvas=dict(geometry(1344, 768, frames=30 * 24), task='t2va', steps=8))
        busy = replace(hardware(capability=(8, 9), vram=12, free=2, ram=16, available=5.4), system='Windows')
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(busy, **options)
        error = caught.exception
        self.assertEqual(error.details['insufficient'], ['gpu'])
        with self.assertRaises(ResourceBudgetError) as empty:
            choose(replace(busy, vram_free=busy.vram_total), **options)
        self.assertIn('ram', empty.exception.details['insufficient'])
        suggest_alternatives(error, busy, options)
        self.assertNotIn('needs a GPU', str(error))
        self.assertNotIn('gpu_free_needed_bytes', error.details)

    def test_naming_the_free_vram_needed_changes_nothing_that_is_admitted(self):
        # The free VRAM (GiB) at which each request starts, as before the refusal began to name it.
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError
        machine = replace(hardware(vram=94.97, free=1, ram=62.27, available=13.19), system='Linux')

        def starts(free, canvas, precision):
            try:
                for stage in ('encoding', 'generation'):
                    choose(replace(machine, vram_free=int(free * GiB)), canvas=canvas, stage=stage, precision=precision,
                           available_backends={'cudnn', 'sage2', 'torch-flash'})
            except ResourceBudgetError:
                return False
            return True

        for precision, width, height, seconds, least in (
                ('fp8', 1344, 768, 10, 6.5), ('fp8', 1344, 768, 5, 4.25), ('fp8', 960, 544, 5, 3.5),
                ('int8', 1344, 768, 10, 4.75), ('int8', 1344, 768, 5, 3.5), ('int8', 960, 544, 5, 3.5)):
            with self.subTest(precision=precision, width=width, seconds=seconds):
                canvas = geometry(width, height, seconds=seconds)
                self.assertTrue(starts(least, canvas, precision))
                self.assertFalse(starts(least - 0.25, canvas, precision))

    def test_eight_gib_selects_residual_storage_and_reserves_its_host_buffer(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        from freevideo_engine.system import weight_cache_headroom, residual_host_headroom
        canvas = geometry(frames=243)
        for capability in ((8, 6), (8, 9), (9, 0), (12, 0)):
            for system in ('Windows', 'Linux'):
                for ram in (16, 32):
                    with self.subTest(capability=capability, system=system, ram=ram):
                        h = replace(hardware(capability=capability, vram=8, free=7.5,
                                             ram=ram, available=ram-4), system=system)
                        p = choose(h, canvas=canvas, available_backends={'sage2'})
                        # 7.5 GiB of live VRAM is below the 7.8 the no-weights
                        # path measured, so residual storage is still correct
                        # here; an 8 GiB card with its full 8.0 free takes the
                        # faster path instead.
                        self.assertTrue(p.engine['residual_offload'])
                        # The head group does not follow the platform. Its
                        # cost was measured at zero on three Hopper corners
                        # and is bounded by arithmetic everywhere else: a
                        # slice is tokens x heads x 128 x 2 bytes, so the
                        # wider group adds 151 MiB of QKV at 345 frames.
                        # Window batching follows the architecture, as the
                        # twelve band does.
                        self.assertEqual(p.engine['head_chunk'], 4)
                        self.assertEqual(p.engine['window_batch'], 1 if capability == (8, 6) else 4)
                        # One chunk size for every band. The 13.3% the larger
                        # sizes measured did not survive keeping the attention
                        # outputs on the GPU; this is kept for identical peaks
                        # and one fewer band-coupled conditional.
                        self.assertEqual(p.engine['ff_chunk'], 2048)
                        self.assertEqual(p.engine['projection_chunk'], 1024)
                        self.assertEqual(p.engine['attention'], 'sage2/sage2')
                        self.assertEqual(p.engine['linear_compute'], 'bf16-weight-only' if capability == (8, 6) else 'native-fp8')
                        self.assertLess(p.gpu_budget_bytes, h.vram_free)
                        self.assertLess(p.ram_budget_bytes, h.ram_available)
                        if p.engine['stream_weights']:
                            # Take the allowance from the plan's own decision:
                            # the host attention buffer follows the budget now,
                            # and its allowance differs by 1.5 GiB at this
                            # geometry.
                            headroom = weight_cache_headroom(
                                system=system, streamed=True, canvas=canvas,
                                cpu_outputs=p.engine['attention_cpu_outputs'])
                            headroom += residual_host_headroom(canvas)
                            self.assertLessEqual(p.engine['pin_host_gb']*1e9, max(0, p.ram_budget_bytes-headroom)+500000)
                        self.assertTrue(any('residual' in note and 'Extra transfers' in note for note in p.notes))
        # Same card, smaller request: skip transfers when the original path fits.
        p = choose(hardware(vram=8, free=7.5), canvas=geometry(1024, 576, frames=243))
        self.assertFalse(p.engine['residual_offload'])
        for gpu in (12, 16, 24, 32, 96):
            self.assertFalse(choose(hardware(vram=gpu), canvas=canvas).engine['residual_offload'])
        with self.assertRaises(ValueError):
            choose(hardware(vram=8, free=7.5), canvas=geometry(frames=345))

    def sweep(self, low=6., high=40., step=.05, **kw):
        """Every representable budget, not a few hand-picked machines."""
        out = []
        value = low
        while value <= high:
            item = hardware(vram=value + 1, free=value + 1, ram=64, available=64, **kw)
            try:
                policy = choose(item, available_backends={'sage2'})
            except ValueError:
                value += step
                continue
            out.append((policy.gpu_budget_bytes, policy.engine))
            value += step
        self.assertGreater(len(out), 300)
        return out

    def test_residency_never_exceeds_the_budget_on_any_card(self):
        """A stranded-VRAM fix must not become an over-subscription."""
        for budget, engine in self.sweep():
            with self.subTest(budget_gib=round(budget / GiB, 2)):
                weights = engine['resident_blocks'] * BLOCK_BYTES
                self.assertLessEqual(weights, budget)
                self.assertLessEqual(engine['resident_blocks'], 50)
                self.assertGreaterEqual(engine['resident_blocks'], 0)

    ACTIVATION_KEYS = ('head_chunk', 'ff_chunk', 'projection_chunk', 'window_batch',
                       'prefetch', 'fp8_ff_recompute', 'attention_cpu_outputs', 'residual_offload')

    def test_residency_does_not_fall_as_the_budget_grows_within_a_profile(self):
        """Regression: three resident blocks at 10.1 GiB and one at 10.3 GiB.
        Residency may only drop where the settings that drive activation size
        change, which is a real speed/placement trade, never inside one
        identical profile."""
        seen = {}
        for budget, engine in self.sweep():
            key = tuple(engine[k] for k in self.ACTIVATION_KEYS)
            seen.setdefault(key, []).append((budget, engine['resident_blocks']))
        for key, rows in seen.items():
            for (_, first), (after, second) in zip(rows, rows[1:]):
                with self.subTest(profile=key, gib=round(after / GiB, 2)):
                    self.assertGreaterEqual(second, first,
                                            'residency fell from %d to %d as the budget grew' % (first, second))

    def test_chunking_profile_never_shrinks_as_the_budget_grows(self):
        """Regression: a 0.25 GiB sliver fell through both sub-14 GiB bands.
        Two heads per group is the only verified sub-10 GiB option. Sweep stays
        below the all-resident threshold, where head_chunk drops back to 8 by
        design."""
        rows = [(b, e['head_chunk']) for b, e in self.sweep(high=28.)]
        # The band's group is four now; the point of this list is that the
        # groups only ever grow with the budget, which [4, 8, 16, 28, 56]
        # still says: 28 heads from about 18 GiB at this geometry, all of them
        # from about 24.5.
        self.assertEqual(sorted({h for _, h in rows}), [4, 8, 16, 28, ALL_HEADS])
        for (_, first), (_, second) in zip(rows, rows[1:]):
            self.assertGreaterEqual(second, first)

    def test_a_twelve_gib_card_holds_blocks_instead_of_stranding_vram(self):
        """The measured case: a 12 GiB Ada laptop reported 10.79 GiB free.
        At .25 GiB reserve the budget crosses the old 10 GiB boundary.
        It must still use affordable GPU residency, not fall through the larger
        activation path to the slower CPU-residual fallback."""
        item = Hardware.from_dict(dict(
            hardware(capability=(8, 9), vram=12, free=10.79, ram=32, available=21).to_dict(),
            system='Windows'))
        engine = choose(item, available_backends={'sage2'}).engine
        self.assertEqual(engine['head_chunk'], 4)
        # Still not zero, which is what the run above argues for. It holds
        # fewer than before: keeping the attention outputs on the GPU costs
        # 0.30 GiB here, worth about 19% against under 1% for the blocks it
        # displaces.
        self.assertGreaterEqual(engine['resident_blocks'], 2)
        # The predicted peak must stay inside the budget. A run that reserved
        # 11.06 GiB against a 9.78 GiB budget only survived because the card
        # had spare physical VRAM.
        self.assertLessEqual(engine['resident_blocks'] * BLOCK_BYTES
                             + dict(SMALL_ACTIVATION_RESERVES)[engine['head_chunk']],
                             int(10.54 * GiB))
        # Host pinning only has to cover what the GPU does not hold.
        self.assertLessEqual(engine['pin_host_gb'] * 1e9,
                             (50 - engine['resident_blocks']) * BLOCK_BYTES)

    def test_fail_before_loading_on_insufficient_memory(self):
        for item in [hardware(free=4), hardware(available=4.5)]:
            with self.assertRaises(ValueError):
                choose(item)
        with self.assertRaises(ValueError):
            choose(hardware(), gpu_reserve_gib=0)

    def test_unknown_or_unavailable_backend_is_not_silent_fallback(self):
        with self.assertRaises(ValueError):
            choose(hardware(), attention='sage2', available_backends={'cudnn'})
        with self.assertRaises(ValueError):
            choose(hardware(capability=(7, 5)), attention='unknown', available_backends={'cudnn'})

    def test_live_free_memory_not_nominal_size_controls_headroom(self):
        a = choose(hardware(vram=12, ram=32, free=10, available=20))
        b = choose(hardware(vram=32, ram=128, free=10, available=20))
        self.assertEqual(a.gpu_budget_bytes, b.gpu_budget_bytes)
        self.assertEqual(a.ram_budget_bytes, b.ram_budget_bytes)
        self.assertEqual(a.engine, b.engine)
        self.assertEqual(a.gpu_budget_bytes, int(9.5 * GiB))
        self.assertEqual(a.ram_budget_bytes, 19 * GiB)
        explicit = choose(hardware(free=10, available=20), gpu_reserve_gib=2, ram_reserve_gib=4)
        self.assertEqual(explicit.gpu_budget_bytes, 8 * GiB)
        self.assertEqual(explicit.ram_budget_bytes, 16 * GiB)



class EightGigabyteHostAdmissionTests(unittest.TestCase):
    """Linux returns freed VAE temporaries to the OS and needs 3.6 GiB; Windows and macOS keep 4."""

    def admitted(self, system, available):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError
        hw = Hardware('NVIDIA GeForce RTX 4060', (8, 9), 8 * GiB, int(7.1 * GiB), 8 * GiB,
                      int(available * GiB), system=system, ram_physical_available=int(available * GiB),
                      ram_commit_available=int((available + 8) * GiB))
        try:
            choose(hw, canvas=geometry(width=960, height=544, seconds=5), available_backends=('torch-flash',))
        except ResourceBudgetError:
            return False
        return True

    def test_linux_is_admitted_from_4_6_gib(self):
        self.assertFalse(self.admitted('Linux', 4.5))
        self.assertTrue(self.admitted('Linux', 4.6))

    def test_windows_and_macos_keep_the_four_gib_floor(self):
        self.assertFalse(self.admitted('Windows', 4.6))
        self.assertTrue(self.admitted('Windows', 5.1))
        self.assertFalse(self.admitted('Darwin', 4.6))
        self.assertTrue(self.admitted('Darwin', 5.1))

class NamedSizesTests(unittest.TestCase):
    """A size or length a refusal names is one the same request starts at."""

    @staticmethod
    def windows(total, free, ram_free, ram=15.8):
        return Hardware('NVIDIA GeForce RTX', (8, 6), int(total * GiB), int(free * GiB), int(ram * GiB), int(ram_free * GiB),
                        system='Windows')

    def test_every_named_request_is_accepted_for_every_kind_of_request(self):
        from freevideo_engine.capabilities import _request
        from freevideo_engine.generate import suggest_alternatives
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError, choose
        from freevideo_engine.tiers import REFINE_STEPS, TIERS
        levels = {name: (tier['steps'], tier['two_pass'], tier['upscale'], None, tier['step_cache']) for name, tier in TIERS.items()}
        levels['fast'] = (2, False, 2, 'fast2', None)
        rows = dict(video=6048, audio=300)
        kinds = {'text': ('t2va', None, {}), 'references': ('ref2va', rows, dict(reference_text_tokens=900)),
                 'early reference': ('ref2va', rows, dict(early_reference=dict(conditions=[
                     dict(start_step=0, reference_video_tokens=6048, reference_audio_tokens=300), dict(start_step=4)])))}
        machines = [self.windows(6, 3.5, 6), self.windows(6, 5, 7.4), self.windows(8, 5.5, 9), self.windows(12, 4.6, 12, ram=32)]

        def request(width, height, frames, level, kind):
            steps, two_pass, upscale, fast_mode, step_cache = levels[level]
            task, references, more = kinds[kind]
            canvas, sampling, _ = _request(width, height, frames, steps, two_pass, task, REFINE_STEPS, None, references, upscale, fast_mode)
            canvas.update(more, sampling_plan=sampling)
            if step_cache:
                canvas['step_cache'] = step_cache
            return canvas

        for level in levels:
            for kind in kinds:
                named = 0
                for machine in machines:
                    for width, height, seconds in ((1344, 768, 5), (1344, 768, 15), (1088, 1920, 10)):
                        canvas = request(width, height, geometry(width, height, seconds=seconds)['frames'], level, kind)
                        options = dict(attention='sage2/sage2', available_backends={'sage2', 'torch-flash'}, precision='int8', canvas=canvas)
                        try:
                            choose(machine, **options)
                            continue
                        except ResourceBudgetError as refused:
                            suggest_alternatives(refused, machine, options)
                            found = refused.details.get('alternatives', [])
                        for row in found:
                            named += 1
                            with self.subTest(level=level, kind=kind, free=machine.vram_free / GiB, asked=(width, height, seconds), named=row):
                                again = request(row['width'], row['height'], row['frames'], level, kind)
                                choose(machine, **dict(options, canvas=again))
                self.assertGreater(named, 0, (level, kind))

    def test_a_candidate_carries_every_field_of_the_request(self):
        from unittest import mock
        from freevideo_engine import policy
        from freevideo_engine.geometry import geometry
        asked = []
        said = dict(task='ref2va', steps=2, fast_mode='fast2', step_cache='fbcache', reference_video_tokens=5, reference_audio_tokens=6,
                    reference_text_tokens=7, a_later_field=1)
        with mock.patch.object(policy, 'choose', lambda hardware, **options: asked.append(options['canvas'])):
            policy.feasible_alternatives(self.windows(6, 5, 7.4), dict(geometry(1344, 768, seconds=10), **said))
        self.assertTrue(asked)
        for candidate in asked:
            self.assertEqual({key: candidate.get(key) for key in said}, said)

    def test_a_run_stopped_by_paging_asks_with_its_level(self):
        from argparse import Namespace
        from freevideo_engine.generate import planned_canvas
        canvas = dict(width=1344, height=768, frames=124, steps=8)
        self.assertEqual(planned_canvas(Namespace(task='ref2va', fast_mode='fast2', step_cache=None), canvas),
                         dict(canvas, task='ref2va', fast_mode='fast2', steps=2))
        self.assertEqual(canvas['steps'], 8)


if __name__ == '__main__':
    unittest.main()


class StepCachePlanningTests(unittest.TestCase):
    def canvas(self, seconds=10, **extra):
        from freevideo_engine.geometry import geometry
        return dict(geometry(1344, 768, frames=seconds * 24 + 1), task='t2va', steps=20, **extra)

    def test_a_request_without_a_step_cache_plans_as_before(self):
        from freevideo_engine.policy import _choose
        for vram in (8, 16, 96):
            from dataclasses import replace
            self.assertEqual(replace(choose(hardware(vram=vram, ram=64), canvas=self.canvas()), preview_decoder_bytes=0),
                             _choose(hardware(vram=vram, ram=64), canvas=self.canvas()))

    def test_the_preview_decoder_is_reserved_only_when_the_placement_stays_the_same(self):
        from dataclasses import replace
        from freevideo_engine.frame_preview_decoder import reserve_bytes
        from freevideo_engine.policy import _choose
        canvas = self.canvas()
        for vram in (8, 12, 16, 24, 48, 96):
            plan = choose(hardware(vram=vram, ram=64), canvas=canvas)
            base = _choose(hardware(vram=vram, ram=64), canvas=canvas)
            self.assertIn(plan.preview_decoder_bytes, (0, reserve_bytes(canvas['width'], canvas['height'])))
            self.assertEqual(replace(plan, preview_decoder_bytes=0), base)
        self.assertEqual(choose(hardware(vram=96, ram=64), canvas=canvas).preview_decoder_bytes,
                         reserve_bytes(canvas['width'], canvas['height']))
        self.assertEqual(choose(hardware(vram=96, ram=64), canvas=canvas, stage='encoding').preview_decoder_bytes, 0)
        self.assertEqual(choose(hardware(vram=96, ram=64)).preview_decoder_bytes, 0)

    def test_first_block_cache_counts_two_packed_residuals(self):
        from freevideo_engine.policy import first_block_cache_bytes
        # 20 s at 1344x768: 2 x 143136 rows x 5376 BF16 channels, scaled to the measured
        # reserved growth (B200: 2.98 GiB allocated, 3.34 GiB reserved).
        self.assertAlmostEqual(first_block_cache_bytes(self.canvas(20)) / GiB, 3.354, places=3)

    def test_first_block_cache_uses_only_memory_the_placement_leaves_free(self):
        roomy = choose(hardware(vram=96, ram=128), canvas=self.canvas(20, step_cache='fbcache'))
        self.assertEqual(roomy.engine['step_cache'], 'fbcache')
        self.assertEqual({k: v for k, v in roomy.engine.items() if k != 'step_cache'},
                         choose(hardware(vram=96, ram=128), canvas=self.canvas(20)).engine)
        tight = choose(hardware(vram=8, ram=64), canvas=self.canvas(10, step_cache='fbcache'))
        self.assertNotIn('step_cache', tight.engine)
        self.assertEqual(tight.engine, choose(hardware(vram=8, ram=64), canvas=self.canvas(10)).engine)
        self.assertTrue(any('every step runs in full' in note for note in tight.notes))

    def test_first_block_cache_may_give_up_resident_blocks_or_halve_head_chunks(self):
        from freevideo_engine.policy import _choose
        cases = ((hardware(vram=24, ram=64), self.canvas(20), {'resident_blocks': (8, 0)}),
                 (hardware(vram=24, ram=64), dict(self.canvas(20), task='i2va'), {'resident_blocks': (8, 0)}),
                 (hardware(vram=24, ram=16), self.canvas(10), {'head_chunk': (28, 16)}))
        for hw, canvas, changed in cases:
            plain = _choose(hw, canvas=canvas).engine
            cached = choose(hw, canvas=dict(canvas, step_cache='fbcache')).engine
            self.assertEqual(cached['step_cache'], 'fbcache')
            self.assertEqual({key: (plain.get(key), cached.get(key)) for key in plain
                              if key != 'pin_host_gb' and plain.get(key) != cached.get(key)}, changed)

    def test_first_block_cache_is_dropped_when_it_would_turn_off_prefetch(self):
        from freevideo_engine.policy import _choose, first_block_cache_bytes
        hw = hardware(vram=16, ram=64)
        self.assertNotEqual(_choose(hw, canvas=self.canvas(10), step_cache_bytes=first_block_cache_bytes(self.canvas(10))).engine['prefetch'],
                            _choose(hw, canvas=self.canvas(10)).engine['prefetch'])
        plan = choose(hw, canvas=self.canvas(10, step_cache='fbcache'))
        self.assertNotIn('step_cache', plan.engine)
        self.assertEqual(plan.engine, _choose(hw, canvas=self.canvas(10)).engine)

    def test_easycache_is_kept_on_every_card(self):
        for vram in (8, 12, 24, 96):
            plan = choose(hardware(vram=vram, ram=64), canvas=self.canvas(step_cache='easycache-av'))
            self.assertEqual(plan.engine['step_cache'], 'easycache-av')

    def test_an_unknown_step_cache_is_refused(self):
        with self.assertRaises(ValueError):
            choose(hardware(vram=24), canvas=self.canvas(step_cache='teacache'))


class SmallCardGpuOutputTests(unittest.TestCase):
    """A few MiB short of the attention outputs must not push a request to the host."""

    def plan(self, free_gib, steps, system='Linux'):
        from freevideo_engine.geometry import geometry
        hw = Hardware('NVIDIA RTX PRO 6000 Blackwell Server Edition', (12, 0), int(96 * GiB), int(free_gib * GiB),
                      int(64 * GiB), int(32 * GiB), system=system)
        canvas = dict(geometry(768, 1344, frames=124), steps=steps, task='t2va')
        return choose(hw, canvas=canvas, attention='sage2/sage2', available_backends={'sage2'}, precision='fp8').engine

    def test_six_gib_card_keeps_outputs_on_the_gpu_at_twenty_steps(self):
        for steps in (16, 20):
            engine = self.plan(5.467, steps)
            self.assertFalse(engine['attention_cpu_outputs'], steps)
            self.assertFalse(engine['residual_offload'], steps)

    def test_a_little_more_memory_never_moves_the_outputs_to_the_host(self):
        """Between staging and the unstaged route, more free memory kept the outputs in host memory: the unstaged
        route's own workspace fitted, but not the outputs beside it."""
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError
        for system, total, low, high, canvas, lora in (
                ('Windows', 6, 4.9, 6., geometry(1344, 768, seconds=5), {}),
                ('Windows', 6, 4.9, 6., geometry(960, 544, seconds=10), dict(lora_max_block_bytes=12 * 2**20, lora_root_bytes=2**21)),
                ('Linux', 8, 6.1, 8., geometry(1344, 768, seconds=10), dict(lora_max_block_bytes=12 * 2**20, lora_root_bytes=2**21))):
            for precision in ('int8', 'fp8'):
                seen = []
                for step in range(int((high - low) / .05) + 1):
                    hw = Hardware('GeForce RTX 3060', (8, 6), total * GiB, int((low + step * .05) * GiB), 16 * GiB, 11 * GiB, system=system)
                    try:
                        engine = choose(hw, canvas=dict(canvas, steps=8, task='t2va'), attention='sage2/sage2',
                                        available_backends={'sage2'}, precision=precision, **lora).engine
                    except ResourceBudgetError:
                        continue
                    seen.append(engine['attention_cpu_outputs'])
                self.assertEqual(seen, sorted(seen, reverse=True), (system, precision, canvas['video_tokens']))
                self.assertFalse(seen[-1])

    def test_reported_budget_uses_the_reserve_the_placement_used(self):
        from freevideo_engine.geometry import geometry
        free = int(5.25 * GiB)
        hw = Hardware('NVIDIA RTX PRO 6000 Blackwell Server Edition', (12, 0), int(96 * GiB), free,
                      int(64 * GiB), int(32 * GiB), system='Linux')
        canvas = dict(geometry(768, 1344, frames=124), steps=20, task='t2va')
        selected = choose(hw, canvas=canvas, attention='sage2/sage2', available_backends={'sage2'}, precision='fp8')
        self.assertEqual(selected.gpu_system_reserve_bytes, int(.2 * GiB))
        self.assertEqual(selected.gpu_budget_bytes, free - selected.gpu_system_reserve_bytes)

    def test_no_band_between_plain_routes_goes_to_the_host(self):
        for steps in (8, 16, 20):
            for free in (5.3, 5.6, 5.9, 6.1, 6.2, 6.35, 6.5):
                engine = self.plan(free, steps)
                self.assertFalse(engine['attention_cpu_outputs'], (steps, free))

    def test_a_budget_far_below_the_outputs_still_stages(self):
        engine = self.plan(4.6, 20)
        self.assertTrue(engine['attention_cpu_outputs'])
        self.assertTrue(engine['residual_offload'])

    def test_windows_is_not_changed(self):
        for steps in (16, 20):
            engine = self.plan(5.467, steps, system='Windows')
            self.assertTrue(engine['residual_offload'], steps)


class WholeStackResidencyTests(unittest.TestCase):
    def plan(self, system='Linux', **kwargs):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = dict(geometry(1280, 704, frames=121), task='t2va', steps=8)
        return choose(replace(hardware(**kwargs), system=system), canvas=canvas, precision='int8')

    def test_a_card_that_holds_every_block_keeps_them_and_locks_no_host_memory(self):
        engine = self.plan(vram=96, ram=128).engine
        self.assertEqual((engine['resident_blocks'], engine['pin_host_gb']), (50, 0.))

    def test_a_card_that_cannot_hold_every_block_is_unchanged(self):
        engine = self.plan(vram=24, ram=64).engine
        self.assertEqual(engine['resident_blocks'], 8)
        self.assertGreater(engine['pin_host_gb'], 0)

    def test_the_whole_stack_waits_for_a_gib_beyond_the_measured_peak(self):
        # 1280x704 peaked at 33.5 GiB with every block on the card.
        self.assertEqual(self.plan(vram=33.8, ram=128).engine['resident_blocks'], 8)
        self.assertEqual(self.plan(vram=34.5, ram=128).engine['resident_blocks'], 50)

    def test_windows_keeps_its_margin(self):
        self.assertEqual(self.plan(system='Windows', vram=96, ram=128).engine['resident_blocks'], 8)


class ExplicitVramReserveRefusalTests(unittest.TestCase):
    """A refusal caused by the user's own Reserved VRAM says so; every other refusal reads as before."""
    HINT = 'Reserved VRAM is set to'

    def refusal(self, hardware, reserve, canvas):
        from freevideo_engine.policy import ResourceBudgetError, choose
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(hardware, canvas=canvas, precision='fp8', gpu_reserve_gib=reserve)
        return caught.exception

    def laptop(self, **fields):
        return Hardware('NVIDIA GeForce RTX 3070 Laptop GPU', (8, 6), 8 * GiB, int(6.96 * GiB), int(31.42 * GiB),
                        int(20.79 * GiB), system='Windows', ram_physical_available=int(20.79 * GiB),
                        ram_commit_available=int(23.5 * GiB), **fields)

    def test_explicit_reserve_that_alone_refuses_is_named(self):
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import choose
        card = self.laptop()
        for width, height, frames in ((1920, 1088, 121), (832, 480, 121)):
            canvas = geometry(width, height, frames=frames)
            error = self.refusal(card, 6.0, canvas)
            self.assertIn('Reserved VRAM is set to 6.00 GiB; with the automatic reserve this request would have '
                          '6.71 GiB usable. Set Reserved VRAM to automatic to use it.', str(error))
            self.assertEqual(error.details['gpu_budget_with_automatic_reserve_bytes'], int(6.96 * GiB) - int(.25 * GiB))
            self.assertTrue(error.details['gpu_reserve_explicit'])
            # The automatic reserve is what the hint promises: that request passes planning.
            choose(card, canvas=canvas, precision='fp8')

    def test_other_refusals_have_no_hint(self):
        from dataclasses import replace
        from freevideo_engine.geometry import geometry
        canvas = geometry(1920, 1088, frames=121)
        # The card is too small even with the automatic reserve.
        small = self.laptop()
        small = replace(small, vram_free=5 * GiB)
        self.assertNotIn(self.HINT, str(self.refusal(small, 6.0, canvas)))
        self.assertNotIn('gpu_budget_with_automatic_reserve_bytes', self.refusal(small, 6.0, canvas).details)
        # An explicit reserve no larger than the automatic one is not the cause.
        self.assertNotIn(self.HINT, str(self.refusal(small, 0.25, canvas)))
        # No setting: the automatic reserve refuses on its own.
        from freevideo_engine.policy import ResourceBudgetError, choose
        with self.assertRaises(ResourceBudgetError) as caught:
            choose(small, canvas=canvas, precision='fp8')
        self.assertNotIn(self.HINT, str(caught.exception))
        self.assertFalse(caught.exception.details['gpu_reserve_explicit'])

    def test_the_automatic_reserve_is_named_only_where_the_whole_request_starts_with_it(self):
        from freevideo_engine.generate import suggest_alternatives
        from freevideo_engine.geometry import geometry
        from freevideo_engine.policy import ResourceBudgetError, choose
        key = 'gpu_budget_with_automatic_reserve_bytes'
        for system in ('Windows', 'Linux'):
            for vram, reserve, width, height, frames, starts in (
                    (6, 3, 1344, 768, 361, False), (8, 4, 1920, 1088, 361, False), (6, 3, 1344, 768, 121, True)):
                for stage in ({}, dict(stage='encoding')):
                    with self.subTest(system=system, vram=vram, stage=stage):
                        card = Hardware('card', (8, 9), vram * GiB, int(vram * .93 * GiB), 64 * GiB, 48 * GiB, system=system,
                                        ram_physical_available=48 * GiB, ram_commit_available=60 * GiB)
                        options = dict(canvas=dict(geometry(width, height, frames=frames), task='t2va', steps=8),
                                       precision='int8', available_backends={'cudnn', 'sage2'}, **stage)
                        with self.assertRaises(ResourceBudgetError) as caught:
                            choose(card, gpu_reserve_gib=reserve, **options)
                        error = caught.exception
                        self.assertIn(key, error.details)
                        suggest_alternatives(error, card, dict(options, gpu_reserve_gib=reserve))
                        self.assertIs(key in error.details, starts)
                        self.assertIs(self.HINT in str(error), starts)
                        if starts:
                            choose(card, **options)
                        else:      # what it needs is said instead, and its own numbers stand
                            self.assertRaises(ResourceBudgetError, choose, card, **{
                                name: value for name, value in options.items() if name != 'stage'})
                            self.assertRegex(str(error), 'This request needs a GPU with about|Free VRAM needed: about|Fits now')
                            self.assertEqual(str(error).count('VRAM shortfall:'), 1)

    def test_linux_automatic_reserve_is_unchanged(self):
        from freevideo_engine.policy import automatic_gpu_reserve_gib
        self.assertEqual(automatic_gpu_reserve_gib(True, 7 * GiB), .25)
        self.assertEqual(automatic_gpu_reserve_gib(False, 8 * GiB), .5)
        self.assertEqual(automatic_gpu_reserve_gib(False, 80 * GiB), 1.)
