"""Experimental ROCm device services; full Engine admission is separate.

PyTorch exposes HIP devices through torch.cuda. CUDA compute capability must
not be used to select NVIDIA arithmetic or attention kernels on these devices.
"""
from .base import BackendCapabilities
from .cuda import CUDABackend


class ROCmBackend(CUDABackend):
    capabilities = BackendCapabilities(
        name='rocm', memory_model='dedicated', linear_policies=('bf16', 'bf16-weight-only'),
        attention_candidates=('torch-flash',), pinned_host_weights=False,
        streamed_weights=True)

    def is_available(self):
        return bool(getattr(self.torch.version, 'hip', None)) and self.torch.cuda.is_available()

    def arithmetic_identity(self):
        import hashlib
        from pathlib import Path
        torch = self.torch
        properties = torch.cuda.get_device_properties(torch.cuda.current_device())
        return dict(device_backend='rocm', hip=torch.version.hip,
                    gpu=torch.cuda.get_device_name(),
                    gpu_arch=getattr(properties, 'gcnArchName', ''),
                    deterministic=torch.are_deterministic_algorithms_enabled(),
                    backend_source_sha256={name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
                                           for name in ('rocm.py', 'cuda.py', 'cuda_attention.py')})

    def attention_kernels(self, global_backend, window_backend, *, query_chunk=0, window_varlen=False):
        if global_backend != 'torch-flash' or window_backend != 'torch-flash':
            raise ValueError('ROCm currently requires torch-flash attention')
        if window_varlen:
            raise ValueError('ROCm packed varlen windows are not implemented')
        return super().attention_kernels(global_backend, window_backend,
                                        query_chunk=query_chunk, window_varlen=False)

    def prepare_linears(self, model, manifest, linear_compute, fp8_gemm):
        precision = manifest.get('precision', 'bf16')
        if fp8_gemm not in (None, 'auto'):
            raise ValueError('ROCm BF16 execution does not use native FP8 GEMM')
        if precision == 'bf16' and linear_compute == 'bf16':
            return None
        if precision == 'fp8' and linear_compute == 'bf16-weight-only':
            from ..fp8 import install_cached_linears
            install_cached_linears(model, manifest['linears'], weight_only=True)
            return None
        raise ValueError('ROCm requires BF16 or FP8 storage with BF16 weight-only arithmetic')

    def install_chunked_ff(self, module, chunk, *, recompute=False):
        raise NotImplementedError('ROCm chunked feed-forward execution is not validated')

    def make_offloader(self, layers, **options):
        return super().make_offloader(layers, **options)

    def prepare_streamed_layer(self, layer, source, index, **options):
        return super().prepare_streamed_layer(layer, source, index, **options)

    def unload_streamed_layer(self, layer, source, index):
        return super().unload_streamed_layer(layer, source, index)

    def pin_layer_weights(self, layers, **options):
        raise NotImplementedError('ROCm pinned weight transport is not validated')
