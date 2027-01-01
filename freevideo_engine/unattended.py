"""FreeVideo.exe /S /D=folder: the first installation without a question.

The launcher's window shows the progress as always; FreeVideo and its video model are installed, no page is opened, and
the program ends with one of the codes below. A second run completes what is missing. `/D` alone opens the launcher with
that folder filled in."""
import os
from pathlib import Path
import sys
import time

from . import installed_files
from .long_paths import plain, resolved

DONE, FAILED, REFUSED, OPEN = 0, 1, 2, 3        # REFUSED: the options or the folder; OPEN: a launcher is open already
WAIT = 30 * 60                                  # an installation that waits for free memory or for a video is given this long
STILL = 2 * 60                                  # and one where nothing at all runs this long: it does not go on by itself


def end(code):
    """Ends the program with `code`, the one thing a script reads. In FreeVideo.exe nothing comes after it: all is saved and closed by now, and a fault
    while Python and Qt take down what is left would give another code for an installation that is done."""
    if os.name != 'nt' or not getattr(sys, 'frozen', False):
        raise SystemExit(code)
    import atexit
    import ctypes
    import threading
    threading._shutdown()           # waits for the threads that Python's own end waits for
    atexit._run_exitfuncs()
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.flush()
    kernel = ctypes.windll.kernel32
    kernel.TerminateProcess.argtypes = ctypes.c_void_p, ctypes.c_uint
    kernel.TerminateProcess(-1, code)           # this process: no library is asked to end itself
    raise SystemExit(code)


def options(argv):
    """dict(silent, folder) of these arguments, or None when neither option is among them. As other installers take it, the
    folder is everything after `/D=`, spaces included, so `/D` comes last."""
    silent, folder, unknown = False, None, []
    for index, word in enumerate(argv):
        if word.lower() == '/s':
            silent = True
        elif word.lower().startswith('/d='):
            folder = ' '.join([word[3:], *argv[index + 1:]]).strip().strip('"').strip()
            if not folder:
                raise ValueError('/D= needs a folder, for example /D=D:\\FreeVideo')
            break
        else:
            unknown.append(word)
    if silent and unknown:
        raise ValueError('Unknown option: %s' % ' '.join(unknown))
    return dict(silent=silent, folder=folder) if silent or folder else None


def place(session, folder):
    """Fill in the folder; ValueError when it cannot be the one."""
    if not Path(folder).is_absolute():
        raise ValueError('/D= needs a full path, for example /D=D:\\FreeVideo')
    if session.selected:
        if Path(installed_files.chosen(folder)[0]) != Path(plain(resolved(session.selected['root']))):
            raise ValueError('FreeVideo is installed in %s already' % session.selected['root'])
        return
    session.edit('destination', folder)


class Unattended:
    """The steps a person would click, one look per tick of the window. `step()` is None until there is a code."""
    def __init__(self, session):
        self.session, self.stage, self.waiting, self.still, self.failed = session, 'start', None, None, False
        session.unattended = True

    def fail(self, reason):
        from .launcher_session import log_error
        log_error('The unattended installation did not finish: %s' % (reason or 'no reason was given'))
        return FAILED

    def step(self):
        still, self.still = self.still, None
        code = self._step()
        if code is None and self.still is not None:
            self.still = self.still if still is None else still
            if time.monotonic() - self.still > STILL:
                return self.fail('nothing is being installed any more (%s, %s)' % (self.stage, self.session.page))
        return code

    def _step(self):
        s = self.session
        if s.closing:
            return self.fail('the window was closed')
        if s.first_use_failure():
            return self.fail(s.first_use_failure())
        failed, self.failed = self.failed, False
        if s.controller.busy or s.first_use_installing():
            self.waiting, s.error = None, ''    # a look of the window that failed (it is in the log) does not end what goes on
            return None
        if s.error:
            return self.fail(s.error)
        row = s.controller.state
        status = row.get('status')
        self.failed = status == 'failed'
        if self.failed and not failed:          # the window's next tick says whether it waits and goes on by itself
            return None
        if s.setup_job_wait or status == 'failed' and s.memory_request is not None:
            self.waiting = time.monotonic() if self.waiting is None else self.waiting
            return None if time.monotonic() - self.waiting < WAIT else self.fail(row.get('error') or 'a video of this installation does not end')
        if status in ('failed', 'cancelled'):
            return self.fail(row.get('error') or status)
        if (row.get('start_stopped') or s.action_notice == 'start_stopped') and self.stage != 'start':
            return self.fail('it was stopped')
        if s.task_busy():
            return None
        if status == 'review' and row.get('errors') and self.stage in ('models', 'installing'):
            return self.fail('\n'.join(map(str, row['errors'])))
        self.still = time.monotonic()           # nothing runs: a look or two later the next step does, or never
        if self.stage == 'start':
            if s.selected and getattr(s.controller, 'fixed_environment', False) is True:
                self.fail('this package holds its own installation, and /S is for the installer')
                return REFUSED
            self.stage = 'environment'
            if not s.selected:
                # From the first page, whatever page an earlier try left the launcher on.
                s.page, s.form['install_model'] = 'comfy', 'video'
                if not s.form['new_comfy']:
                    s.edit('new_comfy', True)
                s.action('primary')
                if s.page == 'models':          # model folders were chosen earlier: the plan covers them and the environment
                    self.stage = 'models'
                    s.action('primary')
                return None
            if s.page == 'progress':            # the card of an earlier try; its environment is there
                s.page = 'launcher'
        if self.stage == 'environment':
            # Set once the engine behind the page is finished (Session._first_use_done).
            if s.selected and s.page != 'progress' and s.can_repair():
                self.stage = 'models'
                s.action('install-models')
            return None
        if self.stage == 'models' and status == 'review':
            self.stage = 'installing'
            s.action('primary', True)
            return None
        if self.stage == 'installing' and s.page == 'launcher':
            # Or somebody left the installation for that page.
            return DONE if s.installed_machine().get('video_model', bool(s.installed_machine())) else self.fail('the video model is not installed')
        return None
