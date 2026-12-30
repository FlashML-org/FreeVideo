"""What a sampling step holds on the card beside its weights, for the planner (no PyTorch here).

scripts/step_room.py counts it from the engine's own code; scripts/step_room_table.py makes the lines below from its counts."""

FEATURES = ('rows', 'video', 'last_rows', 'heads_rows', 'heads_video', 'heads_keys', 'heads_queries', 'heads_text', 'heads_frame', 'frames', 'heads_frames', 'heads', 'one')
# Where every row attends to every other. `all_rows`: the rows where all heads go at once, whose output needs no place beside it.
WHOLE = ('rows', 'all_rows', 'last_rows', 'heads_rows', 'heads', 'one')
HEADS = 56


def features(frames, height, width, text, references=0, audio=0, heads=4, window_batch=4, whole=False):
    """The sizes a step's memory is linear in. A window is five frames; it reads them, the five before and after, the first and the last
    frame, and every row that is not video. Windows of one size run `window_batch` at a time."""
    video = frames * height * width
    beside = text + references + audio
    if whole:
        rows = beside + video
        return rows, rows if heads >= HEADS else 0, rows % 2048, heads * rows, heads, 1
    sizes = {}
    for start in range(0, frames, 5):
        near = range(max(0, start - 5), min(frames, start + 10))
        count = len(near) + (0 not in near) + (frames - 1 not in near)
        size = min(5, frames - start), count
        sizes[size] = sizes.get(size, 0) + 1
    frame = height * width
    keys, queries = max(((beside + count * frame) * min(window_batch, many), own * frame * min(window_batch, many))
                        for (own, count), many in sizes.items())
    return (beside + video, video, (beside + video) % 2048, heads * (beside + video), heads * video, heads * keys, heads * queries, heads * text, heads * frame, frames, heads * frames, heads, 1)


def highest(lines, asked, whole=False):
    sizes = features(**asked, whole=whole)
    return max(sum(number * size for number, size in zip(line, sizes)) for line in lines)


def key(way, fast, whole=False, architecture='sm120'):
    """The name of a kind of step in LINES. SageAttention's kernels for compute capability 8.0 and 8.6 ask for other amounts than those
    for 8.9 and later, which are within a thousandth of each other. The compiled linear branch is only used on 12.0 (dit_fast); the
    joined kernels on any card where they run (dit_joined)."""
    major, minor = int(architecture[2:-1]), int(architecture[-1])
    if major < 8:
        raise ValueError('SageAttention 2 does not run on ' + architecture)
    older = (major, minor) < (8, 9)
    if older and fast and not whole:
        raise ValueError('The compiled linear branch is not used on ' + architecture)
    return (way, 'fast' if fast else 'plain', *(['whole'] if whole else []), *(['sm86'] if older else []))


def need(way, fast, whole=False, architecture='sm120', **asked):
    """The bytes a sampling step holds at most beside the weights, without what the allocator cannot use. `way`: direct (a block's rows
    on the card), staged (its residual in host memory) or host (its attention outputs too); `fast`: with the compiled linear branch, or
    the joined kernels where `whole`: every row attends to every other, no windows. `architecture`: the card, as SageAttention names it."""
    return int(highest(LINES[key(way, fast, whole, architecture)], asked, whole))


LINES = {
    ('direct', 'fast'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (31447.71, 14655.17, -40.58, 1529.83, 6, 1025.74, 635.68, -5.87, -16.58, 28615.66, 164.29, 37054.82, 10721.54),
        # aten._to_copy.default at dit_fast_linear.py:85 stats < scan.py:42 frame_statistics < branch.py:432 _readout_inference < dit_fast_linear.py:239 readout < branch.py:296 <lambda> < branch.py:313 forward
        (31367.6, 14739.51, 34.05, 766.17, 2560.68, 2.34, 1.65, 0.17, -4602.64, 19379.93, 163417.92, -345745.05, 79177.4),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:146 __call__ < head_chunk.py:227 group
        (31365.75, 14707.85, 4.92, 1535.05, 0.49, 512.85, 246.29, 5.11, 49.26, 19883.18, 194.79, 54065.69, 146968530.3),
        # aten.empty.memory_format at quant.py:283 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (31372.01, 14739.63, 16.1, 2687.8, -641.92, 0.51, 10.22, -6.08, 1268.06, 15756.82, 529.79, -6730.59, 127527.75),
    ),
    ('direct', 'plain'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (31447.71, 14655.17, -40.58, 1529.83, 6, 1025.74, 635.68, -5.87, -16.58, 28615.46, 164.31, 37053.76, -54803.36),
        # aten.mul.Tensor at scan.py:138 _frame_statistics < delta_guard.py:88 call < scan.py:42 frame_statistics < branch.py:432 _readout_inference < branch.py:296 <lambda> < branch.py:313 forward
        (31367.53, 14739.58, 33.59, 766.15, 2560.71, 2.36, 1.59, 0.17, -4602.92, 19392.44, 196177.49, -411049.24, 14057.81),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:146 __call__ < head_chunk.py:227 group
        (31365.75, 14707.85, 4.91, 1535.05, 0.49, 512.85, 246.29, 5.11, 49.26, 19883.17, 194.8, 54065.51, 146902994.5),
        # aten.empty.memory_format at quant.py:283 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (31372.01, 14739.63, 16.09, 2687.8, -641.92, 0.51, 10.23, -6.08, 1268.06, 15756.99, 529.78, -6731.42, 61992.34),
    ),
    ('staged', 'fast'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (20695.27, 14656.07, -46.17, 1529.54, 6.23, 1025.84, 635.9, -6.99, -20.3, 28209.52, 144.27, 40614, 19340.08),
        # aten._to_copy.default at dit_fast_linear.py:85 stats < scan.py:42 frame_statistics < branch.py:432 _readout_inference < dit_fast_linear.py:239 readout < branch.py:296 <lambda> < branch.py:313 forward
        (20607.78, 14749.33, 30.01, 767.24, 2559.46, 2.4, 3.62, -2.67, -4610.95, 19471.26, 163235.22, -343622.46, 86067.95),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:146 __call__ < head_chunk.py:227 group
        (20613.68, 14708.07, 4.77, 1534.84, 0.67, 513.05, 245.85, 5.56, 49.17, 19825.89, 208.94, 53396.72, 146970119),
        # aten.empty.memory_format at quant.py:283 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (20617.77, 14742.55, 13.64, 2687.86, -642.01, 0.58, 10.83, -6.35, 1265.02, 15770.41, 476.51, -6757.81, 131571.91),
    ),
    ('staged', 'plain'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (20695.27, 14656.07, -46.18, 1529.54, 6.23, 1025.84, 635.9, -6.99, -20.3, 28209.26, 144.3, 40612.62, -46183.51),
        # aten.mul.Tensor at scan.py:138 _frame_statistics < delta_guard.py:88 call < scan.py:42 frame_statistics < branch.py:432 _readout_inference < branch.py:296 <lambda> < branch.py:313 forward
        (20613.41, 14742.41, 26.78, 766.08, 2560.8, 2.57, 1.63, -0.26, -4605.82, 19471.96, 196065.74, -410062.36, 20408.14),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:146 __call__ < head_chunk.py:227 group
        (20613.68, 14708.07, 4.76, 1534.84, 0.67, 513.05, 245.85, 5.56, 49.17, 19825.86, 208.94, 53396.44, 146904583.4),
        # aten.empty.memory_format at quant.py:283 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (20617.76, 14742.55, 13.64, 2687.86, -642.01, 0.58, 10.83, -6.35, 1265.02, 15770.67, 476.49, -6759.36, 66035.53),
    ),
    ('host', 'fast'): (
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (6346, 336.31, 91.83, 1521.52, 13.41, 516.52, 253.48, -0.96, -137.11, 29147.53, 332.33, 212904.52, 146432286.3),
        # aten._to_copy.default at dit_fast_linear.py:85 stats < scan.py:42 frame_statistics < branch.py:432 _readout_inference < dit_fast_linear.py:239 readout < branch.py:296 <lambda> < branch.py:313 forward
        (6287.32, 380.19, 205.29, 763.84, 2564.84, 4.82, 2.25, 2.5, -4683.25, 17750.27, 161701.93, -329259.46, 336994.27),
        # aten.mean.dim at head_chunk.py:161 forward < 
        (11536.38, -41.24, 42955.29, -29.09, 53.77, 30.23, -132.28, -30.03, 143.38, 2794363.81, -9289.03, 15735.05, 147089552.4),
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (6335.24, 342.27, 189.61, 1524.36, 13.46, 1028.32, 624.38, -19.77, -74.35, 33356.3, -1875.37, 164049.94, -394681.29),
        # aten.sigmoid.default at head_chunk.py:144 take < head_chunk.py:186 forward
        (17071.21, 372.94, 23.42, -20.97, 15.85, 12.68, -8.44, 10.92, -565.81, 20195.58, -3325.71, 633334.6, -1203828.4),
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (6297.6, 371.89, -10.47, 2683.93, -635.77, 3.21, 7.15, -9.16, 1186.89, 18114.09, -1224.45, 39037.8, 237634.05),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < fused_block.py:88 fast_ff_forward < blocks.py:29 forward
        (11526.95, -86.62, 293.78, -47.91, 98.35, 44.78, -236.93, -182.27, 9.1, 32819, -18691.49, 422803.4, 227815193.7),
    ),
    ('host', 'plain'): (
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (6346.07, 336.23, 91.98, 1521.5, 13.44, 516.52, 253.45, -1.03, -137.27, 29176.11, 323.34, 213669.56, 146364410.6),
        # aten.mul.Tensor at scan.py:138 _frame_statistics < delta_guard.py:88 call < scan.py:42 frame_statistics < branch.py:432 _readout_inference < branch.py:296 <lambda> < branch.py:313 forward
        (6287.37, 380.1, 205.45, 763.79, 2564.89, 4.86, 2.15, 2.7, -4683.83, 17767.81, 194456.03, -394366.11, 271355.98),
        # aten.mean.dim at head_chunk.py:161 forward < 
        (11513.31, 49.74, 42933.77, -4.46, 6.68, 11.91, -11.25, -11.3, -158.72, 2776026.41, -4566.96, 56392.27, 146888832.1),
        # aten.empty.memory_format at quant.py:283 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (6335.21, 342.38, 187.93, 1524.38, 13.5, 1028.31, 624.01, -19.82, -72.69, 33299.17, -1909.46, 163005.39, -457898.04),
        # aten.sigmoid.default at head_chunk.py:144 take < head_chunk.py:186 forward
        (17071.21, 372.94, 23.42, -20.97, 15.85, 12.68, -8.44, 10.93, -565.8, 20196.86, -3326.03, 633327.49, -1269395.33),
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (6297.6, 371.89, -11.1, 2683.93, -635.77, 3.21, 7.15, -9.18, 1186.84, 18104.93, -1225.45, 39106.15, 173369.87),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < fused_block.py:88 fast_ff_forward < blocks.py:29 forward
        (11516.36, 27.03, -73.7, 0.94, 6.73, 6.01, 17.01, -13.62, -267.24, 4317.32, -5212.35, 47953.33, 227783754),
    ),
    ('direct', 'fast', 'whole'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (31252.39, -14324.93, -33.14, 1664.17, 7047.2, 74676.37),
        # aten.empty.memory_format at dit_kernels.py:90 _empty_rows < dit_kernels.py:101 rotate_quantize < dit_joined.py:55 rows_of < full_attention.py:74 forward < blocks.py:56 forward
        (42137.56, -0, -1588.93, -4.58, 130303.65, 56275037.7),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (31251.79, -14335.97, -0.17, 768.01, 65263.03, 146819231.7),
    ),
    ('direct', 'plain', 'whole'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (42004.44, 11.14, -33.03, 1664.18, 6391.23, 76155.91),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < full_attention.py:76 forward < blocks.py:56 forward
        (47683.03, -0, -3653.39, -10.66, 320195.96, 140779478.9),
        # aten.empty.memory_format at full_attention.py:67 forward < blocks.py:56 forward
        (52755.74, 0, 0.56, 0.01, -706.85, 19297.99),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (42003.78, 0.02, 0.01, 768.01, 65231.63, 146819326.3),
    ),
    ('host', 'fast', 'whole'): (
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (6163.8, -0.04, -1.26, 768.01, 65218.51, 146820020.4),
        # aten.empty.memory_format at quant.py:283 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (6163.02, 7.82, -33.49, 1664.29, 3116.39, 107122.11),
        # aten.empty.memory_format at dit_kernels.py:90 _empty_rows < dit_kernels.py:176 _run_norm < dit_kernels.py:187 modulated_rows < dit_joined.py:122 <lambda> < dit_joined.py:122 normalized_in_tiles
        (17035.58, -0, -1009.89, -7.5, 217073.16, 41547589.34),
    ),
    ('host', 'plain', 'whole'): (
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (16915.79, -0.01, -0.62, 768.01, 65223.27, 146819666.7),
        # aten.empty.memory_format at quant.py:283 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (16915.6, 9.2, -37.28, 1664.25, 3865.71, 96280.38),
        # aten._to_copy.default at activation_staging.py:108 to_device < full_attention.py:72 forward
        (27667.74, 0, 0.6, 0.01, -477.57, 14698450.25),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < fused_block.py:88 fast_ff_forward < blocks.py:29 forward
        (11535.58, -0, -3.01, 0.09, -1937.26, 227571942.8),
    ),
    ('staged', 'fast', 'whole'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (20500.1, -14325.74, -35.47, 1664.19, 6634.05, 81332.81),
        # aten.empty.memory_format at dit_kernels.py:90 _empty_rows < dit_kernels.py:101 rotate_quantize < dit_joined.py:60 rows_of < full_attention.py:74 forward
        (31405.86, 0, -1649.33, -7.66, 157235.95, 56173246.25),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (20499.78, -14335.99, -0.27, 768.01, 65258.37, 146819535.1),
    ),
    ('staged', 'plain', 'whole'): (
        # aten.empty.memory_format at quant.py:286 per_channel_fp8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (31252.22, 10.56, -35.71, 1664.2, 5950.9, 82556.91),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < full_attention.py:76 forward
        (36927.6, -0, -3445.41, -11.69, 344982.74, 140649083.5),
        # aten.empty.memory_format at full_attention.py:67 forward < 
        (42003.74, 0, 0.22, 0.01, -721.37, 19883.53),
        # aten.mean.dim at core.py:773 sageattn_qk_int8_pv_fp8_cuda < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (31251.78, 0, -0.44, 768.01, 65222.05, 146819898.6),
    ),
    ('direct', 'plain', 'whole', 'sm86'): (
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (42003.74, -0.04, 0.1, 1536.11, -333.01, 19661.51),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < full_attention.py:76 forward < blocks.py:56 forward
        (47683.03, 0, -3653.39, -10.66, 320194.52, 140779501.4),
        # aten.empty.memory_format at full_attention.py:67 forward < blocks.py:56 forward
        (52755.74, 0, 0.56, 0.01, -708.02, 19316.62),
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (42003.78, 0.02, 0.01, 768.01, 65231.02, 146819339),
    ),
    ('host', 'plain', 'whole', 'sm86'): (
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (16915.79, -0, -0.72, 768.01, 65218.91, 146819812.2),
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (16915.64, -0.21, 0.19, 1536.11, -492.38, 22069.33),
        # aten._to_copy.default at activation_staging.py:108 to_device < full_attention.py:72 forward
        (27667.74, -0, 0.51, 0.01, -488.8, 14698594.65),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < fused_block.py:88 fast_ff_forward < blocks.py:29 forward
        (11535.58, 0, -3.17, 0.09, -1960.47, 227572196),
    ),
    ('staged', 'plain', 'whole', 'sm86'): (
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (31251.78, 0.01, -0.27, 768.01, 65227.02, 146819566.5),
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (31251.74, -0.07, -0.05, 1536.11, -331.77, 19856.41),
        # aten.empty.memory_format at full_attention.py:67 forward < 
        (42003.74, -0, 0.48, 0.01, -708.95, 19406.23),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < full_attention.py:76 forward
        (36918.14, -0, -3506.34, -10.27, 316468.99, 140871925),
    ),
    ('host', 'plain', 'sm86'): (
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (6417.81, 259.57, 15.4, 1519.38, 14.46, 515.91, 258.67, 6.34, -114.38, 28821.49, 1090.71, 165654.56, 146431285.8),
        # aten.mul.Tensor at scan.py:138 _frame_statistics < delta_guard.py:88 call < scan.py:42 frame_statistics < branch.py:432 _readout_inference < branch.py:296 <lambda> < branch.py:313 forward
        (6292.4, 369.37, 8.59, 765.54, 2562.6, 3.94, 10.63, -5.85, -4669.41, 22077.65, 194593.26, -403712.11, 263212.47),
        # aten.mean.dim at head_chunk.py:161 forward < 
        (11534.25, 12.34, 42994.37, -12.62, 10.81, 15.45, -14.44, 7.84, -51.9, 2784623.3, -3686.06, 7132.95, 146679302.4),
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (6411.49, 266, -233.58, 1522.03, 15.73, 1155.45, 363.39, 1.74, 8.06, 35981.12, -1077.61, 82451.88, -485521.12),
        # aten.sigmoid.default at head_chunk.py:142 take < head_chunk.py:186 forward
        (17022.46, 381.76, -75.76, -10.47, 10.05, 14.72, -10.44, 10.31, -97.44, 33657.11, -5005.73, 48132.48, 169431.38),
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (6296.33, 363, -128.12, 2555.86, -379.57, 4.23, 6.39, -4.75, 725.71, 26664.8, -1833.13, -4371.76, 123314.95),
        # aten.empty.memory_format at int8_ops.py:138 matmul < int8_ops.py:179 forward < fused_block.py:88 fast_ff_forward < blocks.py:29 forward
        (11538.4, 8.13, -34.26, -12.45, 10.53, 14.96, -11.11, 7.89, -55.15, 12157.25, -3859.86, 18916.37, 227307848.1),
    ),
    ('direct', 'plain', 'sm86'): (
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (31448.1, 14658.83, 9.49, 1529.95, 6.87, 1153.71, 373.43, 0.3, -0.13, 24279.12, -153.92, 28238.13, -93801.04),
        # aten.mul.Tensor at scan.py:138 _frame_statistics < delta_guard.py:88 call < scan.py:42 frame_statistics < branch.py:432 _readout_inference < branch.py:296 <lambda> < branch.py:313 forward
        (31367.49, 14739.64, 33.1, 766.15, 2560.7, 2.37, 1.56, 0.24, -4602.38, 19433.79, 196179.31, -411421.68, 17125.21),
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:146 __call__ < head_chunk.py:227 group
        (31365.77, 14707.85, 3.16, 1535.05, 0.5, 512.86, 246.36, 5.19, 49.27, 19922.61, 195.74, 53710.98, 146906686.2),
        # aten.sub.Tensor at quant_per_block.py:54 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (31366.89, 14739.88, 38.54, 2558.58, -383.91, 2.09, 2.26, -0.86, 772.58, 18941.3, -230.51, -18405.64, 25711.16),
    ),
    ('staged', 'plain', 'sm86'): (
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:133 __call__ < head_chunk.py:227 group < head_chunk.py:305 forward
        (20694.07, 14661.11, 3.21, 1529.96, 6.8, 1153.76, 373.66, 0.68, -0.74, 24197.69, -156.17, 25866.97, -79653.04),
        # aten.mul.Tensor at scan.py:138 _frame_statistics < delta_guard.py:88 call < scan.py:42 frame_statistics < branch.py:432 _readout_inference < branch.py:296 <lambda> < branch.py:313 forward
        (20607.61, 14749.5, 28.98, 767.24, 2559.46, 2.42, 3.54, -2.61, -4610.64, 19537.73, 195994.74, -409337.7, 24044.22),
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:146 __call__ < head_chunk.py:227 group
        (20613.68, 14708.06, 3.28, 1534.83, 0.67, 513.06, 245.94, 5.64, 49.19, 19870.27, 210.45, 52948.5, 146908352.4),
        # aten.sub.Tensor at quant_per_block.py:54 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < attention.py:118 __call__ < head_chunk.py:227 group
        (20612.33, 14743.3, 34.72, 2558.6, -383.95, 2.27, 2.36, -1.42, 769.3, 18856.34, -314.91, -17390.76, 32643.27),
    ),
    ('direct', 'fast', 'whole', 'sm86'): (
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (31251.74, -14336.06, 0.05, 1536.11, -315.2, 19674.14),
        # aten.empty.memory_format at dit_kernels.py:90 _empty_rows < dit_kernels.py:101 rotate_quantize < dit_joined.py:55 rows_of < full_attention.py:74 forward < blocks.py:56 forward
        (42137.56, 0, -1588.92, -4.58, 130302.94, 56275054.94),
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward < blocks.py:56 forward
        (31251.79, -14335.97, -0.16, 768.01, 65261.98, 146819252.6),
    ),
    ('staged', 'fast', 'whole', 'sm86'): (
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (20499.71, -14336.11, 0.23, 1536.11, -291.76, 19841.92),
        # aten.empty.memory_format at dit_kernels.py:90 _empty_rows < dit_kernels.py:101 rotate_quantize < dit_joined.py:60 rows_of < full_attention.py:74 forward
        (31383.04, 0, -1544.8, -4.6, 131943.81, 56275654.03),
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (20499.78, -14335.99, -0.27, 768.01, 65258.37, 146819535.1),
    ),
    ('host', 'fast', 'whole', 'sm86'): (
        # aten.mean.dim at core.py:280 sageattn_qk_int8_pv_fp16_triton < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (6163.8, -0.04, -1.26, 768.01, 65218.51, 146820020.4),
        # aten.empty.memory_format at quant_per_block.py:76 per_block_int8 < cuda_attention.py:34 batched < attention.py:59 batched < attention.py:62 dense < full_attention.py:58 forward
        (6163.86, -0.1, -1.73, 1536.11, -334.34, 18003.1),
        # aten.empty.memory_format at dit_kernels.py:90 _empty_rows < dit_kernels.py:176 _run_norm < dit_kernels.py:187 modulated_rows < dit_joined.py:122 <lambda> < dit_joined.py:122 normalized_in_tiles
        (17035.58, -0, -1009.89, -7.5, 217073.16, 41547589.34),
    ),
}
