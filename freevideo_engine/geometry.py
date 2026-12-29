"""Request geometry without importing CUDA; follow the pinned H3 VAE grid."""
import inspect
import math
import types

from .input_error import InputError

SHORTEST_LATENT_FRAMES = 12
# The shortest video in seconds: the fewest frames that give SHORTEST_LATENT_FRAMES on the 17*n+5 grid, at 24 fps.
SHORTEST_FRAMES = (SHORTEST_LATENT_FRAMES - 2) // 5 * 17 + 5
SHORTEST_SECONDS = SHORTEST_FRAMES / 24
# The longest side the video file can have: the H.264 encoder does not open for a longer one. Above about 4096 a side few
# graphics cards decode the file, so players show it more slowly; it is still a whole video. Whether this computer has the
# memory for a size is found when it is made, not here.
LONGEST_SIDE = 16384


def aligned_frames(requested):
    """The first count at or above `requested` on the 17*n+5 grid of the video model."""
    return requested + (5 - requested) % 17


def geometry(width=1344, height=768, frames=None, seconds=None, *, shortest=False):
    if any(not isinstance(n, int) or n < 256 or n % 32 for n in (width, height)):
        raise InputError('width', 'Width and height must be multiples of 32, at least 256 pixels.')
    for name, side in (('width', width), ('height', height)):
        if side > LONGEST_SIDE:
            raise InputError(name, 'A video file holds at most %d pixels a side.' % LONGEST_SIDE)
    if frames is not None and seconds is not None:
        raise ValueError('Specify frames or seconds, not both.')
    if seconds is not None and (not math.isfinite(seconds) or seconds <= 0):
        raise InputError('seconds', 'Duration must be a positive finite number.')
    requested = math.ceil(seconds * 24) if seconds is not None else (243 if frames is None else frames)
    if not isinstance(requested, int) or requested < 1:
        raise ValueError('Frame count must be a positive integer.')
    # shortest: a count below the shortest video is raised to it (a part of a long video), and the count
    # asked for stays in requested_frames.
    aligned = aligned_frames(max(requested, SHORTEST_FRAMES) if shortest and frames is not None else requested)
    latent_frames = (aligned - 5) // 17 * 5 + 2
    if latent_frames < SHORTEST_LATENT_FRAMES:
        raise InputError('seconds', 'The video must be at least %g s long.' % SHORTEST_SECONDS)
    return dict(width=width, height=height, fps=24, requested_frames=requested,
                requested_seconds=seconds, frames=aligned, seconds=aligned / 24,
                latent_frames=latent_frames, video_tokens=latent_frames * (height // 32) * (width // 32),
                alignment='Pinned H3 VAE: round up to 17*n+5 frames; no resampling or hidden resolution reduction.')


def sampler_for_canvas(sampler, width, height, scheduler=None):
    """Bind canvas constants in an isolated globals dict, preserving upstream code.

    Engine.sample supplies no_grad. Never edit the upstream file or mutate its
    module globals: two Engine instances can use different canvases safely.
    The upstream sampler builds its schedulers by name; it gets the engine's,
    whose step grid is the one the modulation tables were made with.
    """
    from .step_grid import scheduler as engine_scheduler
    # A caller may supply a factory that adds a start step or an observer to the
    # same engine scheduler; the default is that scheduler itself.
    scheduler = scheduler or engine_scheduler
    original = inspect.unwrap(sampler)
    bound = types.FunctionType(original.__code__,
        dict(original.__globals__, LATENT_H=height // 16, LATENT_W=width // 16,
             MiniMaxH3Scheduler=scheduler),
        original.__name__, original.__defaults__, original.__closure__)
    bound.__kwdefaults__ = original.__kwdefaults__
    return bound
