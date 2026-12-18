"""Whether this FreeVideo has ever started a generation: before the first one the creation panel's first start puts
FreeVideo's default prompt (default_prompt.DEFAULT_PROMPT, sent with the answer) in its empty description, and never
again once anything was made (also after every work is deleted).

The answer is kept in the install's own folder (.freevideo/generated.json), written when a generation starts. An
install from before this file counts as having generated when its usage notes record a request or an image, or when
its library holds a video; that answer is written too, so it never changes back.

    GET /freevideo/first-generation  ->  {"generated": bool, "prompt": DEFAULT_PROMPT (only while generated is false)}
"""
import json
import logging
import os
from pathlib import Path
import threading
import time

_LOCK = threading.Lock()


def path(root=None):
    override = os.environ.get('FREEVIDEO_FIRST_GENERATION')
    if override:
        return Path(override)
    if root is None:
        from .system import install_root
        root = install_root()
    return Path(root) / '.freevideo' / 'generated.json'


def _stored(file):
    try:
        return json.loads(Path(file).read_text(encoding='utf-8')).get('generated') is True
    except (OSError, ValueError, AttributeError):
        return False


def mark(file=None):
    """A generation starts: remember that one did. Never raises: a write that fails is noted in the log and tried again
    at the next start."""
    try:
        file = Path(file or path())
        with _LOCK:
            if _stored(file):
                return
            from .monitoring import save
            save(file, dict(generated=True, at=int(time.time())))
    except Exception as error:
        logging.getLogger(__name__).warning('[FreeVideo] Could not note that a generation started: %s', type(error).__name__)


def _made_before(output_directory, habit_file=None):
    """An install from before this file: its usage notes or its library show that it made something."""
    from . import usage_habit
    habit = usage_habit.load(habit_file)
    if habit and (habit['counts'].get('requests', 0) > 0 or habit.get('ops')):
        return True
    if output_directory:
        try:
            return next(iter(Path(output_directory, 'FreeVideo').glob('*/*/video.mp4')), None) is not None
        except OSError:
            return False
    return False


def generated(output_directory=None, *, file=None, habit_file=None):
    file = Path(file or path())
    if _stored(file):
        return True
    if _made_before(output_directory, habit_file):
        mark(file)
        return True
    return False


def register_routes(server, web, folder_paths):
    @server.routes.get('/freevideo/first-generation')
    async def first_generation(request):
        import asyncio
        try:
            output = folder_paths.get_output_directory()
        except Exception:
            output = None
        value = await asyncio.to_thread(generated, output)
        from .default_prompt import DEFAULT_PROMPT
        answer = dict(generated=value, prompt=DEFAULT_PROMPT) if value is False else dict(generated=value)
        return web.json_response(answer, headers={'Cache-Control': 'no-store'})
