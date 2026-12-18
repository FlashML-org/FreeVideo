"""Numerical ROCm bring-up checks without downloading any model weights."""
import json
import pathlib
import subprocess
import sys
import tempfile
import time


def weight_only():
    import torch
    from freevideo_engine.weight_only import linear
    x = torch.randn(129, 512, device='cuda', dtype=torch.bfloat16)
    weight = torch.randn(1024, 512, device='cuda', dtype=torch.bfloat16)
    scale = weight.float().abs().amax(1) / 448
    packed = (weight.float() / scale[:, None]).to(torch.float8_e4m3fn)
    value = linear(x, packed, scale)
    reference = x.float() @ (packed.float() * scale[:, None]).T
    relative = ((value.float() - reference).square().mean() / reference.square().mean()).sqrt().item()
    if not bool(torch.isfinite(value).all()) or relative >= .01:
        raise RuntimeError(f'W8A16 relative RMSE {relative} exceeds .01')
    return dict(relative_rmse=relative)


def streaming():
    import torch
    from safetensors.torch import save_file
    from freevideo_engine.offload import LayerOffloader, unload_streamed_layer
    from freevideo_engine.streamed_weights import SafetensorLayers
    tested = []
    with tempfile.TemporaryDirectory() as directory:
        for direct in (False, True):
            layers = [torch.nn.Linear(128, 128, dtype=torch.bfloat16).requires_grad_(False)
                      for _ in range(3)]
            x = torch.randn(31, 128, device='cuda', dtype=torch.bfloat16)
            reference, paths = x, []
            for i, layer in enumerate(layers):
                reference = torch.nn.functional.linear(reference, layer.weight.cuda(), layer.bias.cuda())
                path = pathlib.Path(directory) / f'{i}.safetensors'
                save_file({f'layer{i}.{key}': value for key, value in layer.state_dict().items()}, path)
                paths.append(path)
            source = SafetensorLayers(paths, [f'layer{i}.' for i in range(3)], direct_read=direct)
            for i, layer in enumerate(layers):
                unload_streamed_layer(layer, source, i)
            with LayerOffloader(layers, prefetch=True, weight_source=source):
                for _ in range(2):
                    value = x
                    for layer in layers:
                        value = layer(value)
                    torch.cuda.synchronize()
                    torch.testing.assert_close(value, reference, rtol=0, atol=0)
            tested.append(direct)
    return dict(direct_read_modes=tested, passes=2, exact=True)


def hybrid():
    import torch
    from freevideo_engine.paths import add_vdn
    add_vdn()
    from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3Attention
    from src.models.hybrid_attention import HybridAttention
    from src.models.sequence_layout import SequenceLayout
    original = MiniMaxH3Attention(hidden_size=512, heads=4, dim_head=128)
    layer = HybridAttention(original, hidden_size=512, radius=1, softmax_impl='ref').cuda().bfloat16().eval()
    layer.layout = SequenceLayout(seq_len=72, video_start=8, num_frames=4, tokens_per_frame=16,
                                  frame_height=4, frame_width=4, text_start=0, text_len=8)
    x = torch.randn(1, 72, 512, device='cuda', dtype=torch.bfloat16)
    reference = layer(x)
    layer.inference_mode = layer.hybrid_inference_mode = True
    value = layer(x)
    relative = ((value.float() - reference.float()).square().mean() /
                reference.float().square().mean()).sqrt().item()
    if not bool(torch.isfinite(value).all()) or relative >= .02:
        raise RuntimeError(f'Hybrid module relative RMSE {relative} exceeds .02')
    return dict(relative_rmse=relative, softmax='reference', random_weights=True)


def main():
    if len(sys.argv) == 1:
        for module, arguments in [('scripts.probe_rocm', []),
                                  ('freevideo_engine.probe', ['torch-flash'])]:
            subprocess.run([sys.executable, '-m', module, *arguments], check=True)
        for name in ('weight-only', 'streaming', 'hybrid'):
            subprocess.run([sys.executable, '-m', 'scripts.probe_rocm_runtime', name], check=True)
        print(json.dumps(dict(status='passed', scope='component checks only; no video generation')), flush=True)
        return
    name = sys.argv[1]
    checks = {'weight-only': weight_only, 'streaming': streaming, 'hybrid': hybrid}
    if name not in checks:
        raise ValueError('Unknown component check: ' + name)
    import torch
    from freevideo_engine.backends import get_backend
    if not get_backend('rocm').is_available():
        raise RuntimeError('A ROCm PyTorch build and accessible AMD GPU are required')
    torch.set_num_threads(4)
    torch.manual_seed(171)
    start = time.perf_counter()
    with torch.no_grad():
        result = checks[name]()
    torch.cuda.synchronize()
    print(json.dumps(dict(status='passed', check=name, seconds=time.perf_counter()-start,
                          peak_allocated_bytes=torch.cuda.max_memory_allocated(), **result)), flush=True)


if __name__ == '__main__':
    main()
