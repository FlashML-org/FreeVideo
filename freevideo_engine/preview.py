"""Previews: a two-pass request that stops after its half-resolution first pass.

The first pass is kept beside the preview MP4, so an upscale continues from the
same latents: the learned latent upscale, the refinement steps and a full
decode, as the uninterrupted request would have run them. Torch-free.
"""
import hashlib
import json
from pathlib import Path

# CUDA keeps the worker request and a copy of its receipt next to the latents;
# the decode_resume loaders require all three in one folder.
CUDA_FILES = ('first-pass.pt', 'first-pass.engine.json', 'video.json', 'conditioning.pt')
# Native Mac stages keep their own first-pass receipt and engine request.
MAC_FILES = ('first-pass.pt', 'first-pass.json', 'engine-request.json', 'conditioning.pt')
# The large ones. Only the previews used last keep them (comfy_library.trim_working); without them the second pass makes them
# again from the preview's own request: the same words, seed and settings, the same first pass, only later.
REMADE = ('first-pass.pt', 'conditioning.pt')


def first_pass_kept(output):
    """Whether the second pass of this preview can start from its first one: every file of REMADE is there. One that was left
    alone (Windows, a file that was open while the others were cleared) is of no use: the first pass is made again."""
    folder = Path(output).with_suffix('.artifacts')
    return all((folder / name).is_file() for name in REMADE)


def validate_flags(preview, refine_from, two_pass, base_steps=None, made_for=None):
    if preview and refine_from:
        raise ValueError('Choose either a preview or an upscale of one, not both')
    if (preview or refine_from) and not two_pass:
        raise ValueError('Previews and their upscale use two-pass generation')
    from .two_pass import TWO_PASS_BASE_STEPS, first_pass_steps
    if preview and (TWO_PASS_BASE_STEPS if base_steps is None else base_steps) != first_pass_steps(made_for):
        raise ValueError('A preview uses two-pass generation, which runs only with %d first-pass steps' % first_pass_steps(made_for))


def source(output, native=False):
    """The retained first pass of a finished preview MP4, or a clear error. `input` and `conditioning` are None when they
    are to be made again (REMADE)."""
    output = Path(output).expanduser().resolve()
    if output.suffix.lower() != '.mp4' or not output.is_file():
        raise ValueError('Choose the preview MP4 to upscale')
    folder = output.with_suffix('.artifacts')
    names = MAC_FILES if native else CUDA_FILES
    missing = [name for name in names if not (folder / name).is_file()]
    if set(missing) - set(REMADE):
        raise ValueError('This preview no longer has its first pass (%s). Generate the preview again.'
                         % ', '.join(missing))
    report = json.loads(output.with_suffix('.request.json').read_text(encoding='utf-8'))
    if not isinstance(report, dict) or report.get('success') is not True or not report.get('preview'):
        raise ValueError('This video is not a finished preview')
    if not native:
        from .decode_resume import first_pass_complete
        if not first_pass_complete(json.loads((folder / 'first-pass.engine.json').read_text(encoding='utf-8'))):
            raise ValueError('This preview did not keep a complete first pass')
    result = dict(output=str(output), report=report, conditioning=None if missing else str(folder / 'conditioning.pt'),
                  input=None if missing else str(folder / 'first-pass.pt'))
    if native:
        result.update(metrics=str(folder / 'first-pass.json'), request=str(folder / 'engine-request.json'))
    else:
        result.update(metrics=str(folder / 'first-pass.engine.json'), request=str(folder / 'video.json'))
    return result


def _request(source_paths):
    """The request a kept preview ran with, its paths as they are now (moved_works)."""
    from .moved_works import here
    value = json.loads(Path(source_paths['request']).read_text(encoding='utf-8'))
    return here(value, value.get('output'), source_paths['output'])


def continuation_snapshot(source_paths, continue_from=None):
    """The ending a continued preview was made from: (path, sha256, encoded from the file).

    Its second pass continues that same record, whatever the store holds now."""
    value = _request(source_paths).get('continuation')
    if not isinstance(value, dict):
        raise ValueError('This preview does not continue a video. Generate the preview again.')
    if continue_from is not None and Path(value.get('source_video', '')).resolve() != Path(continue_from).resolve():
        raise ValueError('This preview continues another video. Generate the preview again.')
    tail = value.get('tail')
    path = Path((tail if isinstance(tail, dict) else value).get('snapshot') or '')
    if not path.is_file():
        raise ValueError('This preview no longer has the video ending it continues. Generate the preview again.')
    return str(path), hashlib.sha256(path.read_bytes()).hexdigest(), isinstance(tail, dict)


def continuation_anchor(source_paths):
    """The first-frame picture a continued preview was made with, when it was and is still there."""
    anchor = (_request(source_paths).get('continuation') or {}).get('anchor')
    path = Path(anchor['path']) if isinstance(anchor, dict) and anchor.get('path') else None
    return path if path is not None and path.is_file() else None


def continuation_sound(source_paths):
    """Whether a continued preview was made with a reference sound: its second pass hears what its first pass heard."""
    return bool((_request(source_paths).get('continuation') or {}).get('sound'))


def upscale_reads(cache, video, upscaler_checkpoint):
    """Files the upscale of this preview reads from disk, in the order it needs them.

    Transformer blocks the engine keeps on the GPU are not read again; the
    others are mapped from the prepared cache at every step, and a decode in
    between can push them out of a small OS file cache. The latent upscaler
    is read once. An idle session can warm exactly these files.
    """
    resident = ((video or {}).get('config') or {}).get('resident_blocks')
    files = []
    if type(resident) is int and resident >= 0:
        from . import model_folder
        try:
            cache = model_folder.find(cache, json.loads((Path(cache) / 'manifest.json').read_text(encoding='utf-8')))
        except (OSError, ValueError, KeyError, TypeError):
            pass    # only a read ahead: nothing is found then
        known = model_folder.shared(cache)
        blocks = {path.name for path in Path(cache, 'blocks').glob('[0-9][0-9].safetensors')}
        blocks |= {Path(name).name for name in (known or dict(files=()))['files'] if name.startswith('blocks/')}
        for name in sorted(blocks, key=lambda name: int(Path(name).stem)):
            if int(Path(name).stem) >= resident:
                files += model_folder.sources(cache, 'blocks/' + name, known)
    if upscaler_checkpoint:
        files.append(Path(upscaler_checkpoint))
    files = [path for path in dict.fromkeys(files) if path.is_file()]
    return dict(files=[str(path) for path in files], bytes=sum(path.stat().st_size for path in files))
