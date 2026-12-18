"""DiT attention block: four element-wise fusions on the FP8 path. Output is bit-identical (same reads, same
rounding points).
  g  softmax leg: scatter + gate + absmax in one kernel, straight into to_out's layout (was index_put, mul_, copy, absmax)
  l  linear leg: the readout goes to to_out_linear as it is, inner frames only (was two full copies)
  v  V: gather + transpose + pad + FP8 row permutation in one kernel (was index + TransposePadPermute)
  q  Q: gather + int8 quantisation in one kernel (was index + QuantInt8)
Anything outside FP8 / all heads in one group / GPU outputs goes to the original code, and so does a window that does not use sage2.
Installed by dit_fast.
"""
import sys
import types

import torch

ON = frozenset('glvq')
CALLS = dict(fused=0, original=0)


def kernels():
    global K
    if 'K' in globals():
        return K
    from freevideo_engine.triton_compat import activate
    activate()
    import triton
    import triton.language as tl
    from triton.language.extra import libdevice

    @triton.jit
    def scatter_gate_max(X, IDX, G, Y, AMAX, R, H, D: tl.constexpr, HB: tl.constexpr, RB: tl.constexpr):
        r0 = tl.program_id(0).to(tl.int64) * RB
        h = tl.program_id(1).to(tl.int64) * HB + tl.arange(0, HB)
        c = tl.arange(0, D)
        top = tl.zeros((HB, D), dtype=tl.float32)
        for i in range(RB):
            r = r0 + i
            t = tl.load(IDX + r, mask=r < R, other=0).to(tl.int64)
            mask = (h < H) & (r < R)
            g = tl.load(G + t * H + h, mask=mask, other=0.).to(tl.float32)
            x = tl.load(X + (r * H + h)[:, None] * D + c[None, :], mask=mask[:, None], other=0.).to(tl.float32)
            y = (x * g[:, None]).to(Y.dtype.element_ty)
            tl.store(Y + (t * H + h)[:, None] * D + c[None, :], y, mask=mask[:, None])
            top = tl.maximum(top, tl.abs(y.to(tl.float32)))
        tl.atomic_max(AMAX, tl.max(top))

    @triton.jit
    def gather_v(X, KEYS, OUT, L, LPAD, H, D: tl.constexpr, S: tl.constexpr):
        b = tl.program_id(0).to(tl.int64)
        h = tl.program_id(1).to(tl.int64)
        base = tl.program_id(2).to(tl.int64) * S
        j = tl.arange(0, S)
        m = j % 16
        tok = base + (j // 16) * 16 + (m // 4) * 2 + ((m // 2) % 2) * 8 + m % 2
        src = tl.load(KEYS + b * L + tok, mask=tok < L, other=0).to(tl.int64)
        c = tl.arange(0, D)
        x = tl.load(X + (src * H + h)[:, None] * D + c[None, :], mask=(tok < L)[:, None], other=0.)
        tl.store(OUT + ((b * D + c) * H + h)[:, None] * LPAD + (base + j)[None, :], tl.trans(x))

    @triton.jit
    def gather_q(X, ROWS, OUT, SCALE, L, NS, H, D: tl.constexpr, W: tl.constexpr):
        b = tl.program_id(0).to(tl.int64)
        h = tl.program_id(1).to(tl.int64)
        w = tl.program_id(2).to(tl.int64)
        tok = w * W + tl.arange(0, W)
        mask = tok < L
        src = tl.load(ROWS + b * L + tok, mask=mask, other=0).to(tl.int64)
        c = tl.arange(0, D)
        x = tl.load(X + (src * H + h)[:, None] * D + c[None, :], mask=mask[:, None], other=0.).to(tl.float32)
        top = tl.maximum(tl.max(tl.abs(x)), 1e-7)
        tl.store(SCALE + (b * H + h) * NS + w, tl.math.fdiv(top, 127.))  # fast division: what the CUDA kernel does
        y = libdevice.rint(x * tl.math.fdiv(127., top))
        y = tl.minimum(tl.maximum(y, -128.), 127.).to(tl.int8)
        tl.store(OUT + ((b * L + tok) * H + h)[:, None] * D + c[None, :], y, mask=mask[:, None])

    K = types.SimpleNamespace(scatter_gate_max=scatter_gate_max, gather_v=gather_v, gather_q=gather_q,
                              cdiv=triton.cdiv)
    return K


# ---- callers ---------------------------------------------------------------------------------------------

def run_scatter(result, rows, gate, soft, amax):
    k = kernels()
    _, _, H, D = result.shape
    flat = result.contiguous().view(-1, H, D)
    k.scatter_gate_max[(k.cdiv(len(flat), 4), k.cdiv(H, 8))](
        flat, rows.reshape(-1).contiguous(), gate.contiguous(), soft, amax, len(flat), H, D=D, HB=8, RB=4, num_warps=8)


def run_gather_v(v, keys):
    k = kernels()
    _, H, D = v.shape
    nb, L = keys.shape
    pad = (L + 63) // 64 * 64
    out = torch.empty((nb, D, H, pad), dtype=v.dtype, device=v.device)
    k.gather_v[(nb, H, pad // 64)](v, keys.contiguous(), out, L, pad, H, D=D, S=64, num_warps=8)
    return out


def run_gather_q(q, rows):
    k = kernels()
    _, H, D = q.shape
    nb, L = rows.shape
    ns = (L + 127) // 128 * 4
    out = torch.empty((nb, L, H, D), dtype=torch.int8, device=q.device)
    scale = torch.empty((nb, H, ns), dtype=torch.float32, device=q.device)
    k.gather_q[(nb, H, ns)](q, rows.contiguous(), out, scale, L, ns, H, D=D, W=32, num_warps=4)
    return out, scale


def sage(q_src, rows, kw, v_src, keys, scale):
    """SageAttention's sm120 path (per-warp q/k, FP8 v) with the gathers fused into its Q and V preparation."""
    from sageattention import sm89_compile
    from sageattention.quant import _fused, per_channel_fp8
    nb, ql = rows.shape
    _, kl, H, D = kw.shape
    if 'q' in ON:
        q_int8, q_scale = run_gather_q(q_src, rows)
    else:
        q = q_src[rows]
        q_int8 = torch.empty(q.shape, dtype=torch.int8, device=q.device)
        q_scale = torch.empty((nb, H, (ql + 127) // 128 * 4), device=q.device, dtype=torch.float32)
        _fused.quant_per_warp_int8_cuda(q, q_int8, q_scale, 128, 32, 0)
    km = kw.mean(dim=1, keepdim=True).squeeze(1)
    k_int8 = torch.empty(kw.shape, dtype=torch.int8, device=kw.device)
    k_scale = torch.empty((nb, H, (kl + 63) // 64), device=kw.device, dtype=torch.float32)
    _fused.quant_per_block_int8_fuse_sub_mean_cuda(kw, km, k_int8, k_scale, 64, 0)
    if 'v' in ON:
        moved = run_gather_v(v_src, keys)
        v_fp8 = torch.empty(moved.shape, dtype=torch.float8_e4m3fn, device=moved.device)
        v_scale = torch.empty((nb, H, D), dtype=torch.float32, device=moved.device)
        _fused.scale_fuse_quant_cuda(moved, v_fp8, v_scale, kl, 2.25, 0)
        del moved
    else:
        v_fp8, v_scale, _ = per_channel_fp8(v_src[keys], tensor_layout='NHD', scale_max=2.25, smooth_v=False)
    o = torch.empty((nb, ql, H, D), dtype=q_src.dtype, device=q_src.device)
    sm89_compile.qk_int8_sv_f8_accum_f16_fuse_v_scale_attn_inst_buf(q_int8, k_int8, v_fp8, o, q_scale, k_scale, v_scale,
                                                                   0, 0, 2, scale, 0)
    return o


_ALL = {}


def attention(policy, q, k, v, layout, bounds, scale, anchors, gate):
    """(to_out's input [T, H*d], its absmax or None)."""
    plan = policy.prepare(layout, bounds, q.device, anchors, batches=True)
    T, H, D = q.shape
    fused, whole = ('v' in ON or 'q' in ON), None
    soft = torch.empty((T, H * D), dtype=q.dtype, device=q.device)
    amax = torch.zeros(1, device=q.device, dtype=torch.float32) if 'g' in ON else None
    out = None if 'g' in ON else torch.empty_like(q)
    legs = []
    if len(plan.dense_q):
        key = (T, str(q.device))
        if key not in _ALL:
            _ALL.clear()
            _ALL[key] = torch.arange(T, device=q.device)
        legs.append((plan.dense_q[None], None))
        whole = _ALL[key][None]
    legs += policy.batches
    for rows, keys in legs:
        kw = k[None] if keys is None else k[keys]
        if fused:
            result = sage(q, rows, kw, v, whole if keys is None else keys, scale)
        else:
            result = policy.kernels.batched('sage2', q[rows], kw, v[None] if keys is None else v[keys], scale)
        if amax is None:
            out[rows] = result
        else:
            run_scatter(result, rows, gate, soft, amax)
        del kw, result
    policy.window_calls += 1
    if amax is None:
        out.mul_(gate[..., None])
        soft.copy_(out.flatten(1))
    return soft, amax


def make_forward(original, transformer, policy, chunk, parallelism):
    import torch.nn.functional as F
    from src.models.ops import fp8_linear as official
    from src.models.softmax_attention import kernels as softmax
    from freevideo_engine.fp8_ops import project_with_scale, sliced_projection

    def usable(attn, layout, bounds):
        return (chunk >= attn.num_heads and parallelism == 1 and policy.window_batch > 1 and not policy.window_varlen
                and not policy.query_chunk and (policy.global_backend, policy.window_backend) == ('sage2', 'sage2')
                and all(isinstance(m, official.Fp8Linear) for m in
                        (attn.orig.to_q, attn.orig.to_k, attn.orig.to_v, attn.orig.to_out[0], attn.to_out_linear))
                and official.per_tensor_gemm() and attn.enable_softmax_gate and attn.enable_text_state
                and layout is not None and attn.inference_mode and layout.num_frames > 2)

    def forward(attn, x, rotary):
        layout = attn.layout
        bounds = attn._bounds(layout) if layout is not None else ()
        if not usable(attn, layout, bounds):
            CALLS['original'] += 1
            return original(x, rotary)
        CALLS['fused'] += 1
        orig, branch, H, D = attn.orig, attn.linear_attention, attn.num_heads, attn.head_dim
        quantized = official.quantize_activation(x)
        video = slice(layout.video_start, layout.video_end)
        text = slice(*layout.text_range)
        tpf, frames = layout.tokens_per_frame, layout.num_frames
        frame_mean = x[video].view(frames, tpf, -1).mean(1, dtype=torch.float32)
        gate_hidden = x[video] if branch.output_gate.down is None else branch.output_gate.down(x[video])
        channels = slice(0, H * D)
        raw = tuple(sliced_projection(p, x, channels, quantized).view(len(x), H, D)
                    for p in (orig.to_q, orig.to_k, orig.to_v))
        del quantized
        prep = softmax._qk_prep
        q = prep(raw[0], orig.norm_q.weight, orig.norm_q.eps, *rotary)
        k = prep(raw[1], orig.norm_k.weight, orig.norm_k.eps, *rotary)
        module, heads = attn.softmax_gate, slice(0, H)
        gate_x = x if module.down is None else module.down(x)
        gate = torch.sigmoid(F.linear(gate_x, module.up.weight[heads], module.up.bias[heads]))
        soft, amax = attention(policy, q, k, raw[2], layout, bounds, D ** -.5, attn.anchor_frames, gate)
        del q, k, gate
        beta = torch.sigmoid(F.linear(x[video], branch.beta_proj.weight[heads]))
        text_beta = torch.sigmoid(F.linear(x[text], branch.beta_proj.weight[heads]))
        gate = torch.sigmoid(F.linear(gate_hidden, branch.output_gate.up.weight[channels],
                                      branch.output_gate.up.bias[channels])).view(-1, H, branch.head_dim)
        ends = attn.anchor_frames == 'both'
        inner = ends and 'l' in ON
        part = slice(tpf, (frames - 1) * tpf) if inner else slice(0, frames * tpf)
        readout = branch(None, frames - 2 if inner else frames, tpf,
                         [(lo - 1, hi - 1) for lo, hi in bounds[1:frames - 1]] if inner else bounds,
                         qkv_raw=tuple(t[video][part] for t in raw), frame_size=layout.frame_size,
                         skip_ends=ends and not inner, text_qkv_raw=tuple(t[text] for t in raw), inference=True,
                         heads=heads, beta=beta[part], gate=gate[part],
                         frame_mean=frame_mean[1:-1] if inner else frame_mean, text_beta=text_beta)
        del raw, gate, beta, text_beta
        if 'l' not in ON:
            linear = x.new_empty((frames * tpf, H * branch.head_dim))
            linear.copy_(readout)
            readout = linear
        scale = (amax / official._FP8_MAX).clamp_min(1e-12).reshape(-1, 1) if amax is not None else None
        out = orig.to_out[1](project_with_scale(orig.to_out[0], soft, scale))
        del soft
        out[video][part] += attn.to_out_linear(readout)
        return out
    return forward


PROBE = {}   # (device, heads, head_dim, dtype) -> True when the fused kernels ran there, False when they failed


def probe(device, heads, head_dim, dtype):
    """Whether the fused path works on this card, checked once per process before any block uses it.

    Runs every kernel the fused path launches (Q and V preparation, SageAttention's sm89/sm120 attention, the scatter)
    on small inputs. A Triton compile that fails (no compiler, unsupported driver, an unwritable or full cache
    directory) or any other error turns the fused path off for this process; the blocks then keep the original code,
    so the result is the original one and the job goes on. Runs before the first block forward: no real tensor has
    been touched yet."""
    key = (str(device), heads, head_dim, str(dtype))
    if key in PROBE:
        return PROBE[key]
    try:
        cpu = torch.Generator().manual_seed(0)
        # Triton builds one variant per "is a multiple of 16" for each length argument: 192 rows give lengths
        # that are (and a scale count that is not), 500 rows the other way round, so a real window finds them built.
        for rows_n in (192, 500):
            q, k, v = (torch.randn((rows_n, heads, head_dim), generator=cpu).to(device=device, dtype=dtype)
                       for _ in range(3))
            rows = torch.arange(rows_n, device=device)[None]
            result = sage(q, rows, k[None], v, rows, head_dim ** -.5)
            gate = torch.rand((rows_n, heads), generator=cpu).to(device=device, dtype=dtype)
            soft = torch.empty((rows_n, heads * head_dim), dtype=dtype, device=device)
            amax = torch.zeros(1, device=device, dtype=torch.float32)
            run_scatter(result, rows, gate, soft, amax)
            torch.cuda.synchronize(device)
            if not bool(torch.isfinite(soft).all()) or not bool(torch.isfinite(amax).all()):
                raise RuntimeError('the fused kernels returned non-finite values on the check inputs')
            del q, k, v, rows, result, gate, soft, amax
        PROBE[key] = True
    except Exception as error:
        PROBE[key] = False
        print('dit_fast: fused attention off for this process, the original code runs (%s: %s)'
              % (type(error).__name__, str(error)[:300]), file=sys.stderr, flush=True)
    return PROBE[key]


def install():
    if getattr(install, 'done', False):
        return
    install.done = True
    try:
        # SageAttention internals the fused path calls; a SageAttention release without them keeps the plain path.
        from sageattention import sm89_compile  # noqa: F401
        from sageattention.quant import _fused, per_channel_fp8  # noqa: F401
    except Exception as error:
        print('dit_fast: fused attention glue off (%s: %s)' % (type(error).__name__, error), file=sys.stderr, flush=True)
        return
    from freevideo_engine import head_chunk
    import atexit
    def report():
        if any(CALLS.values()):
            print('dit_fast: fused calls ' + str(CALLS), file=sys.stderr, flush=True)
    atexit.register(report)

    plain_heads = head_chunk.install_head_chunks

    def install_head_chunks(transformer, policy, chunk, cpu_outputs=False, projection_chunk=1024, grouped_outputs=False,
                            parallelism=1):
        result = plain_heads(transformer, policy, chunk, cpu_outputs=cpu_outputs, projection_chunk=projection_chunk,
                             grouped_outputs=grouped_outputs, parallelism=parallelism)
        if not cpu_outputs and not grouped_outputs and torch.cuda.is_available():
            from src.models.hybrid_transform import iter_hybrids
            hybrids = list(iter_hybrids(transformer))
            if hybrids and probe(torch.device('cuda', torch.cuda.current_device()), hybrids[0].num_heads,
                                 hybrids[0].head_dim, torch.bfloat16):
                for attn in hybrids:
                    attn._hybrid_forward = types.MethodType(
                        make_forward(attn._hybrid_forward, transformer, policy, chunk, parallelism), attn)
        return result
    head_chunk.install_head_chunks = install_head_chunks
