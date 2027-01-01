"""Small jobs of the page that need PyTorch, done on the CPU in the engine's Python.

The page service's own Python has no PyTorch (page_environment). Finding the faces in a picture, checking a picture
LoRA, and reading speech and voices each need it for a moment: one helper process in the engine's Python does them,
started at the first such job and ended after IDLE_SECONDS without one. A Python that has PyTorch (an offline package's)
does them itself, as before.
"""
import base64
import functools
import importlib.util
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading

IDLE_SECONDS = 90
ANSWER_SECONDS = 600


class EngineMissing(ValueError):
    """The engine is not installed (yet)."""
    def __init__(self):
        super().__init__('setup_required')


@functools.lru_cache(maxsize=1)
def needed():
    """Whether this Python has no PyTorch of its own."""
    return importlib.util.find_spec('torch') is None


def engine_python(key='python'):
    """The Python of this installation's engine (`key` as machine.json names it), or None before it is installed."""
    from .long_paths import io_path
    from .paths import data_root
    try:
        found = json.loads((io_path(data_root()) / 'machine.json').read_text(encoding='utf-8'))[key]
        return found if io_path(found).is_file() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


# --- the jobs, run in the engine's Python ---

def _faces(path):
    from .image_gen import face_box
    return face_box.detect(path)


def _picture_lora(path):
    from .image_gen.lora_kind import inspect_file
    return inspect_file(path)


def _picture_lora_header(shapes):
    from .image_gen.lora_branches import Header
    from .image_gen.lora_kind import inspect_file
    return inspect_file(Header(shapes))


def _speech(samples, model):
    from . import speech
    return speech.probabilities(samples, model)


_VOICES = {}


def _voice(samples):
    from .voice import speakers
    if 'embed' not in _VOICES:
        why = []
        embed = speakers.embedder(why=why)
        if embed is None:   # not kept: its model may be installed while this process runs
            return dict(why=why)
        _VOICES['embed'] = embed
    return dict(why=[]) if samples is None else _VOICES['embed'](samples)


JOBS = dict(faces=_faces, picture_lora=_picture_lora, picture_lora_header=_picture_lora_header, speech=_speech, voice=_voice)


KINDS = ('ValueError', 'OSError', 'WeightsError', 'SpeechError')


def _errors():
    from .image_gen.face_box import WeightsError
    from .speech import SpeechError
    return {'ValueError': ValueError, 'OSError': OSError, 'WeightsError': WeightsError, 'SpeechError': SpeechError}


# --- values between the two processes ---

def _pack(value):
    import numpy as np
    if isinstance(value, np.ndarray):
        return dict(__array__=base64.b64encode(np.ascontiguousarray(value).tobytes()).decode('ascii'),
                    dtype=value.dtype.str, shape=list(value.shape))
    return value


def _unpack(value):
    import numpy as np
    if isinstance(value, dict) and '__array__' in value:
        return np.frombuffer(base64.b64decode(value['__array__']), dtype=value['dtype']).reshape(value['shape']).copy()
    if isinstance(value, dict) and '__file__' in value:
        return np.load(value['__file__'], allow_pickle=False)
    return value


class Helper:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = self.answers = self.timer = None

    def call(self, job, *arguments):
        import numpy as np
        with self.lock, tempfile.TemporaryDirectory(prefix='freevideo-helper-') as folder:
            if self.timer is not None:
                self.timer.cancel()
            sent = []
            for index, value in enumerate(arguments):
                if isinstance(value, np.ndarray):
                    path = os.path.join(folder, '%d.npy' % index)
                    np.save(path, value, allow_pickle=False)
                    value = dict(__file__=path)
                sent.append(value)
            try:
                process = self._started()
                process.stdin.write(json.dumps(dict(job=job, arguments=sent)) + '\n')
                process.stdin.flush()
                answer = self.answers.get(timeout=ANSWER_SECONDS)
                if answer is None:
                    raise RuntimeError('The engine helper stopped')
            except BaseException:
                self._stop()   # its next line would answer the wrong question
                raise
            self.timer = threading.Timer(IDLE_SECONDS, self._idle)
            self.timer.daemon = True
            self.timer.start()
        if 'error' in answer:
            raise _errors().get(answer['error'], RuntimeError)(answer['message'])
        return _unpack(answer['value'])

    def _started(self):
        if self.process is not None and self.process.poll() is None:
            return self.process
        from . import processes
        python = engine_python('comfy_python') or engine_python()
        if python is None:
            raise EngineMissing()
        command = processes.module_command('freevideo_engine.engine_helper')
        command[0] = python
        # Never the graphics card, whatever else runs on it.
        environment = dict(os.environ, CUDA_VISIBLE_DEVICES='', HIP_VISIBLE_DEVICES='', PYTHONUTF8='1',
                           PYTHONIOENCODING='utf-8', OMP_NUM_THREADS='4', MKL_NUM_THREADS='4', OPENBLAS_NUM_THREADS='4')
        self.process = process = processes.popen(
            command, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', errors='replace', supervise=True, start_new_session=True)
        self.answers = answers = queue.Queue()

        def read():
            for line in process.stdout:
                try:
                    answers.put(json.loads(line))
                except ValueError:
                    continue
            answers.put(None)
        threading.Thread(target=read, name='freevideo-engine-helper', daemon=True).start()
        return process

    def _stop(self):
        from . import processes
        process, self.process = self.process, None
        if process is not None:
            processes.stop(process, grace=1)

    def _idle(self):
        if self.lock.acquire(blocking=False):   # held: a job is under way, which sets the next timer
            try:
                self._stop()
            finally:
                self.lock.release()


HELPER = Helper()


def call(job, *arguments):
    """Run one of JOBS: here when this Python has PyTorch, else in the engine's."""
    return HELPER.call(job, *arguments) if needed() else JOBS[job](*arguments)


def main():
    answers, sys.stdout = sys.stdout, sys.stderr   # a library's print must not read as an answer
    from . import engine_helper     # the jobs ask that module, not this one, which is __main__
    engine_helper.needed = lambda: False    # this is the helper: without PyTorch a job fails, and starts no helper of its own
    for line in sys.stdin:
        try:
            asked = json.loads(line)
            row = dict(value=_pack(JOBS[asked['job']](*map(_unpack, asked['arguments']))))
        except Exception as error:
            # The page knows these kinds: a missing file reads as the OSError it is.
            kind = next((each.__name__ for each in type(error).__mro__ if each.__name__ in KINDS), type(error).__name__)
            row = dict(error=kind, message=getattr(error, 'reason', None) or str(error))
        answers.write(json.dumps(row) + '\n')
        answers.flush()


if __name__ == '__main__':
    main()
