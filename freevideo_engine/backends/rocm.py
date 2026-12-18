"""Experimental ROCm device services; full Engine admission is separate.

PyTorch exposes HIP devices through torch.cuda. CUDA compute capability must
not be used to select NVIDIA arithmetic or attention kernels on these devices.
"""
from .base import BackendCapabilities
from .cuda import CUDABackend


class ROCmBackend(CUDABackend):
    capabilities = BackendCapabilities(
        name='rocm', memory_model='dedicated', linear_policies=('bf16',),
        attention_candidates=('torch-flash',), pinned_host_weights=False,
        streamed_weights=False)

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
        if manifest.get('precision', 'bf16') != 'bf16' or linear_compute != 'bf16':
            raise ValueError('ROCm currently supports BF16 weights and arithmetic only')
        if fp8_gemm not in (None, 'auto'):
            raise ValueError('ROCm BF16 execution does not use FP8 GEMM')
        return None

    def install_chunked_ff(self, module, chunk, *, recompute=False):
        raise NotImplementedError('ROCm chunked feed-forward execution is not validated')

    def make_offloader(self, layers, **options):
        raise NotImplementedError('ROCm weight offloading is not validated')

    def prepare_streamed_layer(self, layer, source, index, **options):
        raise NotImplementedError('ROCm weight streaming is not validated')

    def unload_streamed_layer(self, layer, source, index):
        raise NotImplementedError('ROCm weight streaming is not validated')

    def pin_layer_weights(self, layers, **options):
        raise NotImplementedError('ROCm pinned weight transport is not validated')
