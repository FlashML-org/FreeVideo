"""Bit-identical DiT speedups: the linear branch's FP32 work (dit_fast_linear) and four fused element-wise
kernels around attention (dit_fast_fused).

On only for the systems and GPU capabilities where the output was measured bit-identical to the original code;
anywhere else, when the capability cannot be read, or with FREEVIDEO_DIT_FAST=0, everything keeps the original
code. Windows is not measured yet: its SageAttention build is separate from the one the fused kernels call into. Both
parts wrap the original functions and leave them unchanged.
"""
import os
import platform

MEASURED = frozenset({('Linux', (12, 0))})


def enabled():
    if os.environ.get('FREEVIDEO_DIT_FAST', '1').strip() == '0':
        return False
    try:
        import torch
        if not torch.cuda.is_available():
            return False
        capability = tuple(torch.cuda.get_device_capability())
    except Exception:
        return False
    return (platform.system(), capability) in MEASURED


def install():
    """Called at the end of delta_guard.install."""
    if not enabled():
        return
    from . import dit_fast_fused, dit_fast_linear
    dit_fast_linear.install()
    dit_fast_fused.install()


def wrap_forward(model):
    """Called at the end of packing.install_streamed_forward."""
    if not enabled():
        return
    from . import dit_fast_linear
    dit_fast_linear.wrap_forward(model)
