"""DiT linear branch: the FP32 work with fewer launches and host syncs. Output is bit-identical.

  1  Cholesky error flags stay on the device and are read once at the end of the transformer forward;
     a set flag re-runs that forward with upstream's per-block check.
  2  Scans: only the frames the gather reads, recurrence in place (no per-frame copy).
  3  The prompt's matrix joins the video's batch for Cholesky / inverse.
  4  A + A^T, the 0.5 and the +I in one kernel; Cholesky reads the (symmetric) matrix column-major.
Anything outside the expected case (non-CUDA, grad, another delta rule) goes to the original code.
Installed by dit_fast; FREEVIDEO_DIT_FAST_FORCE_REDO=n marks the n-th forward as failed (tests only).
"""
import os
import sys

import torch

PARTS = frozenset({1, 2, 3, 4})
FORCE_FAIL = int(os.environ.get('FREEVIDEO_DIT_FAST_FORCE_REDO') or 0)
# strict: check each Cholesky at once (upstream behaviour). Only a forward wrapped by wrap_forward() defers its checks,
# because only that forward reads the flags and redoes itself.
STATE = dict(bounds=None, pending=[], strict=True, forwards=0, redone=0)
TEST_ANY_DEVICE = False          # CPU unit test only
_SYM = {}
_EYE = {}


def _eye(like):
    key = (like.shape[-1], str(like.device))
    if key not in _EYE:
        _EYE[key] = torch.eye(like.shape[-1], device=like.device, dtype=torch.float32)
    return _EYE[key]


def _sym_body(A, eye):
    return 0.5 * (A + A.transpose(-1, -2)) + eye


def _sym(A, eye):
    if not A.is_cuda:
        return _sym_body(A, eye)
    if 'fn' not in _SYM:
        _SYM['fn'] = torch.compile(_sym_body, dynamic=False)
    return _SYM['fn'](A, eye)


def _sym_cat_body(A, eye, text):
    return torch.cat((text + eye, 0.5 * (A + A.transpose(-1, -2)) + eye))


def _sym_cat(A, eye, text):
    if not A.is_cuda:
        return _sym_cat_body(A, eye, text)
    if 'cat' not in _SYM:
        _SYM['cat'] = torch.compile(_sym_cat_body, dynamic=False)
    return _SYM['cat'](A, eye, text)


class TextPending:
    """The prompt's (A, B), not factored yet. resolve() is filled in by the scan."""
    def __init__(self, A, B, scale, backend):
        self.A, self.B, self.scale, self.backend = A, B, scale, backend
        self.value = None


def install():
    from src.models.linear_attention import branch as bm, scan as sm
    from src.models.linear_attention.delta_rule import VdnDelta
    from freevideo_engine import delta_guard as dg
    Branch = bm.BidirectionalLinearBranch
    if getattr(Branch, '_freevideo_dit_fast', False):
        return
    Branch._freevideo_dit_fast = True
    o_scans, o_text, o_readout = sm._run_scans_inference, Branch._text_state, Branch._readout_inference
    o_gather, o_factor_apply, o_stats = bm.gather_linear_state, VdnDelta.factor_apply, sm._frame_statistics

    def plain(backend, A):
        return type(backend) is VdnDelta and (A.is_cuda or TEST_ANY_DEVICE) and not torch.is_grad_enabled()

    # ---- statistics (part 4): leave A unsymmetrised, the factor does it with the +I in one kernel
    def stats(kf, vf, beta, a_fp32, inference=False):
        if not (4 in _on() and inference and a_fp32 and (kf.is_cuda or TEST_ANY_DEVICE)):
            return o_stats(kf, vf, beta, a_fp32, inference=inference)
        k, k32, scaled32, vb = sm._frame_stats_prep(kf, vf, beta, inference=True)
        with sm._tf32_matmul():
            A = torch.matmul(scaled32.transpose(-1, -2), k32)
        B = torch.matmul(vb.transpose(-1, -2), k).float()
        A._qp_raw = True
        setattr(A, dg._SOURCE, (kf, beta))
        return A, B
    setattr(stats, dg._TAG, True)
    sm._frame_statistics = stats

    def symmetric(A):
        return 0.5 * (A + A.transpose(-1, -2)) if getattr(A, '_qp_raw', False) else A

    def shifted(A):
        """I + A, ready to factor."""
        eye = _eye(A)
        if getattr(A, '_qp_raw', False):
            return _sym(A, eye)
        return A.float() + eye

    def cholesky(M):
        """(factor, failed?) ; failed is a device bool when the check is deferred, else a host bool."""
        chol, info = torch.linalg.cholesky_ex(M.transpose(-1, -2) if 4 in _on() else M)
        bad = (info != 0).any()
        if 1 in _on() and not STATE['strict']:
            STATE['pending'].append(bad)
            return chol, False
        return chol, bool(bad)

    def inverse(M):
        chol, bad = cholesky(M)
        if bad:
            return None
        eye = _eye(M).expand_as(M)
        linv = torch.linalg.solve_triangular(chol, eye, upper=False, left=True)
        return linv.transpose(-1, -2) @ linv

    def upstream_apply(backend, alpha, A, B):
        source = getattr(A, dg._SOURCE, None)
        fixed = symmetric(A)
        if source is not None:
            setattr(fixed, dg._SOURCE, source)
        return o_factor_apply(backend, alpha, fixed, B)

    def apply(backend, alpha, A, B):
        """VdnDelta.factor_apply with the parts that are on."""
        inv = inverse(shifted(A))
        if inv is None:
            return upstream_apply(backend, alpha, A, B)
        return (alpha.unsqueeze(-1) * inv).to(A.dtype), (B.float() @ inv).to(B.dtype)

    def factor_apply(backend, alpha, A, B):
        return apply(backend, alpha, A, B) if plain(backend, A) else o_factor_apply(backend, alpha, A, B)
    setattr(factor_apply, dg._TAG, True)
    VdnDelta.factor_apply = factor_apply

    # ---- the prompt chunk (part 3)
    def text_state(self, text_x, text_qkv_raw, heads=None, text_beta=None):
        if 3 not in _on() or torch.is_grad_enabled() or (text_x is None and text_beta is None):
            return o_text(self, text_x, text_qkv_raw, heads=heads, text_beta=text_beta)
        d = self.head_dim
        H = self.num_heads if heads is None else heads.stop - heads.start
        L = text_qkv_raw[1].shape[0]
        key = self._feature_one(text_qkv_raw[1], 'k', None, None, use_conv=False)
        value = self._feature_one(text_qkv_raw[2], 'v', None, None, use_conv=False)
        key = key.view(1, L, H, d).permute(0, 2, 1, 3)
        value = value.view(1, L, H, d).permute(0, 2, 1, 3)
        beta = torch.sigmoid(self.beta_proj(text_x)) if text_beta is None else text_beta
        beta = beta.view(1, L, H).permute(0, 2, 1)
        A, B = bm.frame_statistics(key, value, beta, a_fp32=self.a_fp32)
        backend = self._delta_backend('text_backend', L)
        if not plain(backend, A):
            with torch.autocast(device_type=A.device.type, enabled=False):
                ones = torch.ones(1, H, d, device=A.device, dtype=A.dtype)
                return self.TEXT_STATE_SCALE * o_factor_apply(backend, ones, A, B)[1][0]
        return TextPending(A, B, self.TEXT_STATE_SCALE, backend)
    Branch._text_state = text_state

    def resolve_alone(pending):
        ones = torch.ones(pending.A.shape[:-1], device=pending.A.device, dtype=pending.A.dtype)
        pending.value = pending.scale * upstream_apply(pending.backend, ones, pending.A, pending.B)[1][0]
        return pending.value

    def factors(backend, alpha, A, B, text):
        """(transitions, injections, start state or None)."""
        if not isinstance(text, TextPending):
            return (*apply(backend, alpha, A, B), text)
        F = A.shape[0]
        eye = _eye(A)
        if getattr(A, '_qp_raw', False):
            M = _sym_cat(A, eye, text.A)
        else:
            M = torch.empty((F + 1, *A.shape[1:]), device=A.device, dtype=torch.float32)
            torch.add(A.float(), eye, out=M[1:])
            torch.add(text.A.float(), eye, out=M[:1])
        inv = inverse(M)
        if inv is None:
            return (*upstream_apply(backend, alpha, A, B), resolve_alone(text))
        text.value = text.scale * (text.B.float() @ inv[:1]).to(text.B.dtype)[0]
        inv = inv[1:]
        return (alpha.unsqueeze(-1) * inv).to(A.dtype), (B.float() @ inv).to(B.dtype), text.value

    def needed(frames):
        """(prefix frames, first suffix frame) the gather reads for the current bounds."""
        bounds = STATE['bounds']
        if 2 not in _on() or bounds is None or len(bounds) != frames:
            return frames, 0
        before = [lo - 1 for lo, _ in bounds if lo - 1 >= 0]
        after = [hi + 1 for _, hi in bounds if hi + 1 < frames]
        # rows with nothing on one side still index frame 0 / frame F-1 (then discard it)
        return max(before, default=0) + 1, min(after, default=frames - 1)

    def scans(backend, alpha, A, B, text_state=None):
        if not plain(backend, A):
            if isinstance(text_state, TextPending):
                text_state = resolve_alone(text_state)
            return o_scans(backend, alpha, symmetric(A), B, text_state=text_state)
        with torch.autocast(device_type=A.device.type, enabled=False):
            T, J, start = factors(backend, alpha, A, B, text_state)
            F = T.shape[0]
            start = torch.zeros_like(J[0]) if start is None else start.to(J.dtype)
            if 2 not in _on():
                prefix = torch.empty((F, *start.shape), dtype=J.dtype, device=J.device)
                suffix = torch.empty_like(prefix)
                state = start
                for f in range(F):
                    torch.baddbmm(J[f], state, T[f], out=prefix[f])
                    state = prefix[f]
                state = start
                for f in range(F - 1, -1, -1):
                    torch.baddbmm(J[f], state, T[f], out=suffix[f])
                    state = suffix[f]
                return prefix, suffix
            count, first = needed(F)
            suffix = torch.empty_like(J)
            suffix[first:].copy_(J[first:])
            prefix = J                              # fresh from the matmul: reused as the prefix bank
            Ts, Ps, Ss = T.unbind(0), prefix.unbind(0), suffix.unbind(0)
            state = start
            for f in range(count):
                state = Ps[f].baddbmm_(state, Ts[f])
            state = start
            for f in range(F - 1, first - 1, -1):
                state = Ss[f].baddbmm_(state, Ts[f])
            return prefix, suffix
    sm._run_scans_inference = scans
    bm._run_scans_inference = scans

    def gather(prefix, suffix, alpha, bounds, text_state=None, **kw):
        if isinstance(text_state, TextPending):
            text_state = text_state.value
        return o_gather(prefix, suffix, alpha, bounds, text_state=text_state, **kw)
    bm.gather_linear_state = gather

    def readout(self, xv, num_frames, tokens_per_frame, bounds, *args, **kw):
        STATE['bounds'] = bounds
        try:
            return o_readout(self, xv, num_frames, tokens_per_frame, bounds, *args, **kw)
        finally:
            STATE['bounds'] = None
    Branch._readout_inference = readout


def _on():
    return PARTS


def wrap_forward(model):
    """Part 1: one read of every block's flag at the end of a forward."""
    if 1 not in _on():
        return
    inner = model.forward

    def forward(*args, **kw):
        cache = getattr(model, '_freevideo_step_cache', None)
        if cache is not None and not cache.disabled_reason:
            # A step cache records this forward (previous output, tail, step count) as it runs: a redo could hit
            # its own bad output or shift the step window. Check each block at once, as upstream does.
            STATE['pending'].clear()
            STATE['strict'] = True
            return inner(*args, **kw)
        STATE['pending'].clear()
        STATE['strict'] = False
        try:
            out = inner(*args, **kw)
        finally:
            STATE['strict'] = True
        flags, STATE['pending'] = STATE['pending'], []
        STATE['forwards'] += 1
        bad = bool(torch.stack(flags).any()) if flags else False
        if bad or STATE['forwards'] == FORCE_FAIL:
            STATE['redone'] += 1
            print('dit_fast: redo of forward %d (flag %s)' % (STATE['forwards'], bad), file=sys.stderr, flush=True)
            STATE['strict'] = True
            out = inner(*args, **kw)
        return out
    model.forward = forward
