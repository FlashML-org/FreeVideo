"""What a job does when the process that ran it stopped and a new one starts.

A job is its stored row: the request it was accepted with, and where it stands. The work of every kind named
here ran inside the process that stopped (or in a worker that went with it), so nothing of it continues; but the
request is whole, so the job goes back in line and runs again from it, in the place it had. Nothing is asked of
whoever submitted it.

Videos are not here: a video continues from what its chain kept.
"""
import hashlib
from pathlib import Path
import shutil
import time

# Kinds that run again from their stored request. A first attempt cut short changed nothing a second one trips
# over or adds to: what it prepared under the job's own name is removed first (`clear`), and what it wrote
# elsewhere is a new name each time.
KINDS = ('assemble', 'export', 'listen', 'voice_lines', 'image_edit', 'vlm', 'enhance', 'image', 'voice_say',
         'music', 'stems', 'voice', 'finish_sound')

# Kinds that change a project while they run, in steps a second run would repeat or be refused: they end as
# interrupted, as before, until each can tell what its first attempt already did. (Music, stems and voice
# replacement lay what they make under media named after the job: `landed` finds it. Finished sound keeps a
# journal of the project as it was and of its own saves, and starts over from it.) None is left.
LATER = ()

# How many times one job goes back in line by itself. A job that takes the process down with it would otherwise
# come back on every start; past this it ends as interrupted and waits for someone to run it again.
LIMIT = 3

INTERRUPTED = 'failed', dict(code='interrupted')
CANCELLED = 'cancelled', dict(code='cancelled', message='Cancelled')


def after_restart(row, now, port=None):
    """Settle a row read as running when the process starts.

    Put back in line, the row is changed in place and None is returned. Otherwise the row is left alone and
    (status, error) says how the caller ends it: stopped before the process went, asked by a part of that
    process that went with it, or interrupted once too often.
    """
    if row.get('cancelled_by') == 'user' or row.get('cancel_requested'):
        # The stop was accepted and saved; the process went before the work answered it.
        return CANCELLED
    if asker_gone(row):
        return CANCELLED
    count = row.get('restarts', 0)
    if row.get('kind') not in KINDS or type(count) is not int or not 0 <= count < LIMIT:
        # Also a kind nobody has yet said runs again safely: it ends here rather than read as running for ever.
        return INTERRUPTED
    if port is not None:
        try:
            clear(row, port)
        except OSError:
            # What is in the way stays in the way: the second run would fail on it with no word of why.
            return INTERRUPTED
    # The place in line is the row's own (its creation time and whatever orders the queue), so none of that is
    # touched: only that it no longer runs, and what it was doing when the process went.
    row['restarted'] = dict(at=now, running_since=row.get('started_at'))
    row.update(status='waiting', started_at=None, restarts=count + 1)
    return None


def asker_gone(row):
    """A question the built-in director or a script's breakdown on the canvas asked: it waited for the answer inside the process that stopped, and the
    new process's director asks its own. A film's takes and its join hang under the film and are not this."""
    return str(row.get('client') or '').startswith(('production:', 'canvas:')) and not row.get('parent')


def sequence_file(row):
    """Where an assembled sequence is saved, relative to the output folder: a library work whose number comes from
    the job, so the same job always writes the same place."""
    day = time.strftime('%Y-%m-%d', time.gmtime(row['created_at']))
    return 'FreeVideo/%s/%s/video.mp4' % (day, hashlib.sha256(row['id'].encode()).hexdigest()[:32])


def prepared_folder(row):
    """Where a job's own input files are prepared (frames taken, files copied in, edits), relative to the input
    folder."""
    return 'freevideo/agent/' + row['id']


def clear(row, port):
    """Remove what a first attempt left under the job's own name, so the second starts as the first did.

    Only folders named after this job: an assembled sequence's work folder, whole or not (nobody was told of it),
    and the inputs prepared for a question or a rewrite. Both are made again from the request."""
    kind = row.get('kind')
    if kind == 'assemble':
        _remove(Path(port.output_root) / Path(sequence_file(row)).parent, port.output_root)
    elif kind in ('vlm', 'enhance'):
        _remove(Path(port.input_root) / prepared_folder(row), port.input_root)


def _remove(folder, root):
    folder, root = Path(folder), Path(root).resolve()
    # A link is taken away as a link; a folder only when it really lies under the root it was named in.
    if folder.is_symlink():
        folder.unlink()
        return
    if not folder.is_dir():
        return
    if root not in folder.resolve().parents:
        raise OSError('The job folder is outside its root')
    shutil.rmtree(folder)


def video_again(row):
    """Whether a video that this restart left interrupted continues by itself: from the parts and steps it
    kept, as a resume does. Not one someone stopped, a second pass (it keeps nothing to continue from), a film's
    take or a character card's picture (their owner decides), nor one past the limit."""
    parent = row.get('parent') or {}
    count = row.get('restarts', 0)
    return (row.get('kind') == 'generate' and not (row['spec'].get('refine_from') or row['spec'].get('video_model')) and row.get('status') == 'interrupted'
            and (row.get('error') or {}).get('code') == 'interrupted'
            and row.get('cancelled_by') != 'user' and not row.get('cancel_requested')
            and not parent.get('production') and not parent.get('cast')
            and type(count) is int and 0 <= count < LIMIT)


def landed(project, folder, job):
    """The clips an earlier attempt of this job laid on the project before the process stopped: their media
    is named after the job, under the folder its kind writes to."""
    prefix = '%s/%s-' % (folder, job)
    return [clip for track in project['tracks'] for clip in track['clips']
            if isinstance(clip.get('source'), dict) and str(clip['source'].get('id', '')).startswith(prefix)]


def _used_media(port, project):
    """Every generated file a saved edit uses (a clip on a track, a clip's earlier take, or the part being made
    again), in any edit, and in `project`. None when the saved edits cannot all be read: then nothing is removed."""
    from .. import comfy_editor
    tracks = [*project['tracks'], *(track for row in project.get('replacements', [])
                                    for track in [*row.get('originals', []), *row.get('clips', [])])]
    used = {str(source.get('id', '')) for track in tracks for clip in track['clips']
            for source in [clip.get('source'), *clip.get('versions', [])] if isinstance(source, dict)}
    try:
        with comfy_editor._STATE:
            records = [record for _, _, record, _ in comfy_editor._projects(port.output_root, strict=True)]
        keys = {key for record in records for key in comfy_editor.references(record)}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return sorted(used | {key.split(':', 1)[1] for key in keys if key.startswith('generated:')})


def forget_unlaid(port, folder, job, project):
    """Remove what an earlier attempt of this job wrote but never laid: files or folders named after the job,
    which no saved edit uses (see _used_media)."""
    used = _used_media(port, project)
    if used is None:
        return
    base = Path(port.output_path(folder))
    for path in base.glob(job + '-*'):
        name = folder + '/' + path.name
        if any(media == name or media.startswith(name + '/') for media in used):
            continue
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir() and base.resolve() in path.resolve().parents:
            shutil.rmtree(path)


def view(row):
    """What a reader is told about a job that went back in line after a restart: how often, when it last did, and
    since when it had been running then. None for a job no restart touched (or one run again by hand since)."""
    mark, count = row.get('restarted'), row.get('restarts')
    if not isinstance(mark, dict) or type(count) is not int or count < 1:
        return None
    return dict(count=count, at=mark.get('at'), running_since=mark.get('running_since'))
