"""Reusable native H3 conditioning with a short-lived text-encoder process."""
import json
import os
from pathlib import Path
import signal
import tempfile
from dataclasses import replace
from .generate import child
from .hardware import detect
from .kernel_capabilities import available_backends
from .locking import runtime_lock, LOCK_ENV
from .music_request import for_model
from .paths import comfy_root
from .policy import GiB, MIN_GPU_RESERVE_GIB, ResourceBudgetError, choose, shared_pool
from .resident_process import credit
from . import processes
from .system import ram_budget_is_estimate, inference_emergency_floor


def plan_for_picture(hardware, **options):
    """The plan of the words of a picture. The least GPU memory a plan asks for is the video model's; the encoder itself reads
    the layers it has no room for as it goes (encoder_session), and a real shortage ends it. So where only that least is
    missing, it is planned all the same and held to what is free."""
    try:
        return choose(hardware, **options)
    except ResourceBudgetError as error:
        short = error.details
        if short['insufficient'] != ['gpu'] or shared_pool(hardware):
            raise
        room = (short['gpu_budget_bytes'] if short['gpu_reserve_explicit']
                else short['gpu_available_bytes'] - int(MIN_GPU_RESERVE_GIB * GiB))
        if room <= 0:
            raise
        larger = replace(hardware, vram_free=24 * GiB, vram_total=max(24 * GiB, hardware.vram_total))
        return replace(choose(larger, **dict(options, vram_gib=None, gpu_reserve_gib=None)), gpu_budget_bytes=int(room))


def run(args):
    destination = args.out.resolve()
    if destination.suffix != '.pt':
        raise ValueError('--out must name a .pt conditioning file')
    if destination.exists():
        raise FileExistsError(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    prompt = args.prompt_file.read_text(encoding='utf-8')
    if not getattr(args, 'picture', False):  # A picture has no sound, and its prompt no sections.
        prompt = for_model(prompt)[0]
    # A resident worker that already holds the encoder on the card gives that card memory back to this plan, as
    # the video plan counts it: only its own idle allocations, never what another program holds. The encoding then
    # reuses that encoder in the same worker (one copy on the card), making room by releasing other idle models.
    hardware, _ = credit(detect(), os.environ, reuse_encoder=True)
    # The checks are of the video model's kernels. Neither this encoder nor the picture model runs one of them, and the
    # room planned here is the same whichever passed: a picture neither waits for the checks nor is stopped by them.
    checked = {} if getattr(args, 'picture', False) else dict(available_backends=available_backends(hardware))
    options = dict({key: getattr(args, key) for key in
                    ['vram_gib', 'ram_gib', 'attention', 'gpu_reserve_gib', 'ram_reserve_gib']},
                   **checked, allow_capacity_trial=True)
    policy = (plan_for_picture if getattr(args, 'picture', False) else choose)(hardware, **options)
    def interrupted(signum, frame):
        raise KeyboardInterrupt(f'Encoding interrupted by signal {signum}')
    previous = processes.termination_handler(interrupted)
    try:
        with runtime_lock() as descriptor, tempfile.TemporaryDirectory(prefix='freevideo-encode-', dir=destination.parent) as directory:
            request = Path(directory) / 'request.json'
            request.write_text(json.dumps({'prompt': prompt, 'encoder': args.encoder,
                'comfy_root': str(args.comfy_root or comfy_root()),
                'model_paths': str(args.model_paths.resolve()) if args.model_paths else None,
                'output': str(destination), 'gpu_budget_gb': policy.gpu_budget_bytes / 1e9,
                'metrics': str(destination.with_suffix('.encoding.json')),
                'picture': bool(getattr(args, 'picture', False)),
                'release_gpu': bool(getattr(args, 'release_gpu', False)),
                'empty_cache': bool(getattr(args, 'empty_cache', False)),
                **({'h3_image_references': [str(Path(p).resolve()) for p in args.h3_image_references]}
                   if getattr(args, 'h3_image_references', None) else {})}) + '\n', encoding='utf-8')
            env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                       PYTORCH_ALLOC_CONF=policy.allocator_config,
                       PYTORCH_CUDA_ALLOC_CONF=policy.allocator_config,
                       HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', PYTHONUNBUFFERED='1')
            env[LOCK_ENV] = str(descriptor)
            child([args.comfy_python, '-m', 'freevideo_engine.encode_worker', '--request', str(request)],
                  env, descriptor, destination.with_suffix('.encoding.log'), ram_budget_bytes=policy.ram_budget_bytes,
                  ram_budget_is_estimate=ram_budget_is_estimate(args),
                  minimum_available_bytes=inference_emergency_floor(policy.ram_budget_bytes,
                      getattr(args, 'ram_reserve_gib', None)))
    finally:
        processes.restore_handlers(previous)
    print(json.dumps({'conditioning': str(destination), 'policy': policy.to_dict()}), flush=True)
