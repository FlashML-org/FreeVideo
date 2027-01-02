"""Dubbing backends behind one interface, so a model can be replaced without touching the service.

A backend is built from its model folder, says a line in the voice of one reference recording and
frees its memory in `close`. `speed` above 1 makes the line shorter; `align.fit` uses it to reach a
target duration.
"""
import importlib

# name -> "module:Class". The built-in voice is registered by its official plugin's register() (official_plugins/
# dubbing-cosyvoice3), the same call any dubbing plugin makes, so that registration runs on every start.
REGISTRY = {}
DEFAULT = 'cosyvoice3'
MAX_REFERENCE_SECONDS = 29.0


class Backend:
    name = ''
    sample_rate = 24000
    languages = ()
    # Whether the reference needs a transcript of what it says
    needs_reference_text = True
    supports_instruction = False

    def __init__(self, model_dir, device='cuda'):
        raise NotImplementedError

    def synth(self, text, reference, reference_text, speed=1.0, instruction=None):
        """Return (mono float32 samples, sample rate)."""
        raise NotImplementedError

    def say(self, text, reference, speed=1.0, manner=''):
        """As synth, in the recording's voice without being told what it says (speech.py)."""
        raise NotImplementedError

    def look_once(self):
        pass

    def close(self):
        pass


class CosyVoice3Backend(Backend):
    name = 'cosyvoice3'
    sample_rate = 24000
    languages = ('zh', 'en', 'ja', 'ko', 'de', 'es', 'fr', 'it', 'ru')
    supports_instruction = True

    def __init__(self, model_dir, device='cuda'):
        from .cosyvoice3.build import CosyVoice3
        self.device = device
        self.model = CosyVoice3(model_dir, device=device)

    def synth(self, text, reference, reference_text, speed=1.0, instruction=None):
        if instruction:
            return self._made(lambda: self.model.instruct(text, instruction, reference, speed=speed))
        return self._made(lambda: self.model.zero_shot(text, reference_text, reference, speed=speed))

    def _made(self, run):
        from ..card_again import again
        return again(run, self.device), self.sample_rate

    def say(self, text, reference, speed=1.0, manner=''):
        return self._made(lambda: self.model.instruct(text, manner, reference, speed=speed))

    def look_once(self):
        """The recording is read once and kept: a text is said in many parts, all in the one voice."""
        from . import speech
        speech.once(self.model.frontend)

    def close(self):
        self.model = None


def register(name, spec):
    """Add a backend by name; the name of one already there is kept (a plugin does not replace a voice)."""
    REGISTRY.setdefault(name, spec)


def unregister(name, spec):
    """Remove a backend its plugin added (only that one: the same name from elsewhere stays)."""
    if REGISTRY.get(name) == spec:
        del REGISTRY[name]


OFFICIAL = 'dubbing-cosyvoice3'


def voice_off():
    """Whether there is no voice because the person turned the official one off (settings, plugins)."""
    if REGISTRY:
        return False
    try:
        from ..plugin_host import official_off
        return official_off(OFFICIAL)
    except Exception:   # noqa: BLE001
        return False


def _official():
    """The official voice registers itself here, before any plugin is loaded, unless the person turned it off on the
    plugins page (plugin_host.official_off; then plugin_host.apply_now adds it when it is turned on again)."""
    try:
        from ..plugin_host import official_off
        if official_off(OFFICIAL):
            return
    except Exception:   # noqa: BLE001 - FreeVideo's own voice never waits on the plugins' state file
        pass
    import importlib.util
    from pathlib import Path
    entry = Path(__file__).resolve().parent.parent / 'official_plugins' / OFFICIAL / 'engine.py'
    spec = importlib.util.spec_from_file_location('freevideo_official_dubbing_cosyvoice3', entry)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    class Registrar:
        dubbing_backend = staticmethod(register)
        node = staticmethod(lambda *_, **__: None)      # its card is the host's (plugin_host)
    module.register(Registrar())


_official()


def names():
    return sorted(REGISTRY)


def compute_device():
    """Where a voice runs when the request names no device: the GPU that torch drives as 'cuda' (NVIDIA, and AMD through
    ROCm), else the processor. A Mac has no 'cuda', and its GPU cannot run this model yet (the vocoder's f0 is float64)."""
    import torch
    return 'cuda' if torch.cuda.is_available() else 'cpu'


def create(name, model_dir, device=None):
    """Build the named backend on `device` (None: compute_device()); an unknown name raises KeyError."""
    module, _, cls = REGISTRY[name].partition(':')
    return getattr(importlib.import_module(module), cls)(model_dir, device=device or compute_device())
