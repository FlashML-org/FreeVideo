"""Run from the checkout: python -m scripts.probe_rocm. No model downloads."""
import json
import time


def main():
    import torch
    from freevideo_engine.backends import get_backend
    from freevideo_engine.hardware import _detect_local
    backend = get_backend('rocm', torch_module=torch)
    if not backend.is_available():
        raise RuntimeError('A ROCm PyTorch build and an accessible AMD GPU are required')
    hardware = _detect_local()
    kernels = backend.attention_kernels('torch-flash', 'torch-flash')
    backend.reset_peak_memory_stats()
    torch.manual_seed(171)
    start = time.perf_counter()
    with torch.inference_mode():
        x = torch.randn(128, 256, device=backend.device, dtype=torch.bfloat16)
        weight = torch.randn(512, 256, device=backend.device, dtype=torch.bfloat16)
        actual = torch.nn.functional.linear(x, weight)
        reference = torch.nn.functional.linear(x.float(), weight.float())
        torch.testing.assert_close(actual.float(), reference, rtol=.02, atol=.25)
        for rows in (128, 257):
            q, k, v = [torch.randn(2, rows, 4, 64, device=backend.device, dtype=torch.bfloat16)
                       for _ in range(3)]
            actual = kernels.batched('torch-flash', q, k, v, 64 ** -.5)
            with torch.nn.attention.sdpa_kernel(torch.nn.attention.SDPBackend.MATH):
                reference = torch.nn.functional.scaled_dot_product_attention(
                    q.transpose(1, 2).float(), k.transpose(1, 2).float(), v.transpose(1, 2).float(),
                    scale=64 ** -.5).transpose(1, 2)
            torch.testing.assert_close(actual.float(), reference, rtol=.02, atol=.01)
    backend.synchronize()
    print(json.dumps(dict(status='passed', hardware=hardware.to_dict(),
                          arithmetic=backend.arithmetic_identity(),
                          elapsed_seconds=time.perf_counter() - start,
                          peak_allocated_bytes=backend.max_memory_allocated(),
                          scope='BF16 linear and dense flash SDPA only; no video generation'), indent=2))


if __name__ == '__main__':
    main()
