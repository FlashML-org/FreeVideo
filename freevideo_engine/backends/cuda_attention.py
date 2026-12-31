"""Selected CUDA attention operators; failures propagate without substitution."""
import importlib.metadata


class CUDAAttentionKernels:
    def __init__(self, global_backend, window_backend, *, query_chunk=0, window_varlen=False):
        choices = ('cudnn', 'torch-flash', 'sage2')
        if global_backend not in choices or window_backend not in choices:
            raise ValueError('Unknown CUDA attention backend')
        if window_varlen and window_backend != 'sage2':
            raise ValueError('Packed varlen windows require a sage2 window backend')
        if 'sage2' in (global_backend, window_backend):
            if not importlib.metadata.version('sageattention').startswith('2.'):
                raise ImportError('The sage2 route requires SageAttention 2.x; the tested version is 2.2.0.')
            from ..triton_compat import activate
            activate()
            from sageattention import sageattn
            self.attention = sageattn
            if window_varlen and window_backend == 'sage2':
                from sageattention import sageattn_varlen
                self.attention_varlen = sageattn_varlen

    def batched(self, leg, q, k, v, scale):
        if leg == 'sage2':
            return self.attention(q, k, v, tensor_layout='NHD', is_causal=False, sm_scale=scale)
        if leg not in ('cudnn', 'torch-flash'):
            raise ValueError('Unknown CUDA attention backend: ' + str(leg))
        import torch.nn.functional as F
        from torch.nn.attention import SDPBackend, sdpa_kernel
        backend = SDPBackend.CUDNN_ATTENTION if leg == 'cudnn' else SDPBackend.FLASH_ATTENTION
        with sdpa_kernel(backend):
            result = F.scaled_dot_product_attention(q.transpose(1, 2), k.transpose(1, 2),
                                                    v.transpose(1, 2), scale=scale)
        return result.transpose(1, 2)

    def varlen(self, leg, q, k, v, plan, scale, *, smooth_k=True):
        if leg != 'sage2':
            raise ValueError('Packed varlen requires sage2')
        return self.attention_varlen(q, k, v,
            cu_seqlens_q=plan.cu_q, cu_seqlens_k=plan.cu_k,
            max_seqlen_q=plan.max_q, max_seqlen_k=plan.max_k,
            sm_scale=scale, is_causal=False, smooth_k=smooth_k)
