"""Where a generation ends, write its line in the finished-job record (jobs_journal.py).

Three things run generations outside the Agent's job store, and each ends here once: a video the creation panel
queued (engine_prompt.py), a long video's chain, and a picture. The Agent's own jobs keep their own durable records and are not written twice; a long video the Agent
asked for is still recorded once, as its chain.

While a creation-panel video runs, running() names it, and the run's own record keeps that name, so a run cut off
without an end can still be listed (interrupted_runs.py).

Only ids, short codes, times and a saved video's library id are passed on, and jobs_journal drops anything else.
Nothing here ever raises: a record that cannot be written never touches the job.
"""
from contextlib import contextmanager
import contextvars
import logging
import re
import time
from pathlib import Path, PurePosixPath

_LOG = logging.getLogger(__name__)
LIBRARY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
_RUNNING = contextvars.ContextVar('freevideo_running_video', default=None)


def running():
    """The video a page queued that this thread is making now, as dict(id, origin), or None: a long video's part, a run
    of the job store (which keeps its own record), or no run."""
    return _RUNNING.get()


def output_root():
    """The output folder the /freevideo/jobs route reads the record from, or None outside ComfyUI."""
    try:
        from . import host
        return Path(host.folders().get_output_directory())
    except Exception:
        return None


def library_id(relative):
    """'YYYY-MM-DD/<run>' for a saved video under FreeVideo/<day>/<run>/..., else None."""
    try:
        parts = PurePosixPath(str(relative).replace('\\', '/')).parts
    except (TypeError, ValueError):
        return None
    if len(parts) >= 3 and parts[0] == 'FreeVideo' and LIBRARY.fullmatch(parts[1]):
        return parts[1] + '/' + parts[2]
    return None


def ended(identity, kind, status, *, origin='page', created_at=None, started_at=None, result=None, failure=None,
          root=None):
    """Record that a job ended. status: done, failed, cancelled or interrupted."""
    try:
        root = root if root is not None else output_root()
        if root is None or not identity:
            return
        from . import jobs_journal
        jobs_journal.append(dict(id=str(identity), kind=kind, origin=origin, status=status, created_at=created_at,
                                 started_at=started_at, finished_at=time.time(), result=result, failure=failure),
                            root=Path(root))
    except Exception:
        _LOG.warning('A finished job could not be recorded.', exc_info=True)


@contextmanager
def naming(job):
    """While the block runs, running() names `job` (dict(id, origin)), or nothing when it is None."""
    named = _RUNNING.set(dict(id=str(job['id']), origin=job['origin']) if job else None)
    try:
        yield
    finally:
        _RUNNING.reset(named)


CHAIN_STATUS = dict(done='done', failed='failed', cancelled='cancelled', interrupted='interrupted')


def chain(record, store_dir):
    """A chain that reached its end. Its parts are not recorded on their own."""
    status = CHAIN_STATUS.get(record.get('state'))
    if status is None or record.get('output_state') == 'joining' or status == 'done' and record.get('output_state') == 'pending':
        return
    if status == 'done' and record.get('output_state') == 'failed':
        status = 'failed'
    client = str(record.get('client_id') or '')
    created = record.get('created')
    # The output folder, as for every other job: the chain store is in the installation, not under the output.
    ended(record.get('id'), 'chain', status, origin='agent' if client.startswith('agent:') else 'page',
          created_at=created if isinstance(created, (int, float)) else None,
          result=library_id(record.get('output')) if status == 'done' else None,
          failure='join_failed' if status == 'failed' and record.get('output_error') else None)


def adopt_misplaced(store_dir, root=None):
    """Bring a long video's lines that earlier versions wrote beside the installation into the record the job list reads.

    Those versions put a chain's line two folders above its store, which is the folder holding the installation.
    The file there is moved in only when everything in it is what that code wrote; anything else is left alone.
    Never raises."""
    try:
        root = root if root is not None else output_root()
        if root is None:
            return False
        from . import jobs_journal
        return jobs_journal.adopt(Path(store_dir).parent.parent / jobs_journal.NAME, root=Path(root), kinds=('chain',))
    except Exception:
        _LOG.warning('An earlier finished-job record could not be read.', exc_info=True)
        return False


IMAGE_STATUS = dict(complete='done', failed='failed', cancelled='cancelled')


def image(key, state, started_at=None, root=None):
    """A picture job that ended: complete, failed or cancelled."""
    status = IMAGE_STATUS.get((state or {}).get('phase'))
    if status is None:
        return
    error = state.get('error')
    code = error if isinstance(error, str) and re.fullmatch(r'[A-Za-z0-9_]{1,64}', error) else 'error'
    ended(key, 'image', status, started_at=started_at, failure=code if status == 'failed' else None, root=root)
