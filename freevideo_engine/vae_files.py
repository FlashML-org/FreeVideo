"""Which of the video decoder's weight files an installation lists, downloads and checks (FP16 shards, 0.7.3).

The catalog holds each decoder shard twice: the original FP32 file (its row says "superseded_by") and the FP16 file
made from it (the same bytes the shipped converter produces, so the catalog's SHA-256 holds for a copy converted here).
A new installation lists the FP16 shards only. An installation that has the FP32 shard converts it on this computer
(vae_fp16.upgrade, one shard at a time, each FP32 file removed once its FP16 file is checked) and downloads nothing;
only a conversion that cannot be checked falls back to downloading the FP16 file. Per shard, so a half-converted
installation (shard 1 FP16, shards 2 and 3 still FP32) is complete and goes on from the next shard.
"""
from pathlib import Path

# `model_dir` for a caller that wants every row as the catalog has it (to hand to upgrade_here, which selects).
ALL = object()


def _there(model_dir, row):
    try:
        path = Path(model_dir) / row['file']
        return path.is_file() and path.stat().st_size == row['bytes']
    except OSError:
        return False


def _pairs(rows):
    """[(FP32 row, FP16 row)] of the rows that name a successor which is in the list too."""
    by_file = {row['file']: row for row in rows}
    return [(row, by_file[row['superseded_by']]) for row in rows if row.get('superseded_by') in by_file]


def select(rows, model_dir=None):
    """(rows to list, [(FP32 row, FP16 row)] to convert here). `model_dir` None: a new installation, FP16 only.

    A shard whose FP16 file is there needs nothing else; one with only its FP32 file is converted (neither is
    listed, nothing is downloaded); one with neither lists the FP16 file."""
    if model_dir is ALL:
        return list(rows), []
    drop, convert = set(), []
    for old, new in _pairs(rows):
        if model_dir is None or _there(model_dir, new) or not _there(model_dir, old):
            drop.add(old['file'])
        else:
            drop.update((old['file'], new['file']))
            convert.append((old, new))
    return [row for row in rows if row['file'] not in drop], convert


def upgrade_here(rows, model_dir, free_bytes=None, upgrade=None, emit=None, remove=None):   # free_bytes: unused, the converter needs one shard's room
    """Convert the FP32 shards this installation still has, then list what is left to do.

    Returns (rows to list, [(FP32 row, FP16 row)] converted). `upgrade(vae_dir, {FP16 file name: SHA-256})` is
    vae_fp16.upgrade. What was converted is read from the disk, not from its answer. A conversion that fails or does not check leaves the FP32 file in place, and
    the FP16 file is listed to be downloaded."""
    if model_dir is ALL:
        raise ValueError('upgrade_here needs the installation folder')
    listed, pending = select(rows, model_dir)
    if not pending:
        return listed, []
    # Every FP32 shard is converted one at a time, each checked against the catalog's SHA-256 of its FP16 file and its
    # FP32 file removed after (vae_fp16.upgrade); one that does not check stays FP32 and is reported in `differs`.
    expected = {Path(new['file']).name: new['sha256'] for _, new in pending}
    try:
        if upgrade is None:
            from . import vae_fp16
            upgrade = vae_fp16.upgrade
        upgrade(Path(model_dir) / 'h3-base' / 'vae', expected, remove_source=remove or False)
    except (ImportError, OSError, ValueError) as error:
        if emit:
            emit('vae_fp16_upgrade_failed', error=type(error).__name__)
    listed, still = select(rows, model_dir)
    left = {new['file'] for _, new in still}
    # Not converted (it failed, or the file did not check): the FP16 file comes by download.
    fallback = [new for _, new in pending if new['file'] in left]
    if fallback and emit:
        emit('vae_fp16_download', files=[Path(new['file']).name for new in fallback], bytes=sum(new['bytes'] for new in fallback))
    done = [(old, new) for old, new in pending if new['file'] not in left]
    return listed + fallback, done


def remove_superseded(rows, model_dir, remove=None):
    """Delete the FP32 shards whose FP16 file is there at its size: after a download of the FP16 file that failed no
    conversion, nothing else would. Called once every file of the installation is in place and checked. Returns the
    names removed. `remove(path)` says whether it may and did (storage.release_owned: only where this installation owns
    the model folder; a --models folder of the user's own keeps its files); without it nothing is removed."""
    removed = []
    for old, new in _pairs(rows):
        if _there(model_dir, new) and (Path(model_dir) / old['file']).is_file():
            if remove is not None and remove(Path(model_dir) / old['file']):
                removed.append(old['file'])
    return removed
