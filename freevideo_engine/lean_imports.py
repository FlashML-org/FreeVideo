"""Load of diffusers only what a video's engine uses.

Three packages of diffusers import every model they hold as soon as one of them is asked for, and with those come scipy,
peft, most of transformers, torchvision and torchaudio: a third of the 4,400 modules a new engine process loads, where a
video uses three of the models and none of those libraries. Reading so many small files is the slow part of a start on a
computer that checks each file it opens.

Nothing becomes unavailable. A package that is not loaded whole finds a name by its own list of imports and loads the file
that holds it then. Where a file only keeps a class of peft or transformers to compare objects with, it keeps a stand-in:
nothing can be an object of a library that was not loaded, and once it is loaded the real class is compared. The libraries'
files are not changed, and what is loaded already stays as it is.
"""
import ast
from contextlib import contextmanager
import importlib
import importlib.machinery
import importlib.util
import os
from pathlib import Path
import sys
import types

PACKAGES = ('diffusers.models.transformers', 'diffusers.models.autoencoders', 'diffusers.models.unets')
# What diffusers takes from peft while it loads (hooks/layerwise_casting.py, loaders/lora_base.py).
PEFT = {'peft': (), 'peft.helpers': ('disable_input_dtype_casting',), 'peft.tuners': (),
        'peft.tuners.tuners_utils': ('BaseTunerLayer',)}
# Classes it keeps to compare with, or for reading files of other models. The scheduler brings SciPy.
KEPT = {'transformers': ('PreTrainedModel', 'PreTrainedTokenizer', 'PreTrainedTokenizerBase', 'AutoImageProcessor',
                         'Qwen3VLForConditionalGeneration', 'Qwen3VLProcessor'),
        'diffusers.schedulers': ('DPMSolverMultistepScheduler', 'HeunDiscreteScheduler', 'LMSDiscreteScheduler', 'EulerDiscreteScheduler')}


class Package(types.ModuleType):
    """A package whose own imports have not run: each name is loaded when it is asked for."""

    def __getattr__(self, name):
        home = self.__dict__.get('_homes', {}).get(name)
        if home is not None:
            value = getattr(importlib.import_module(home), name)
        elif not name.startswith('_') and importlib.util.find_spec(self.__name__ + '.' + name) is not None:
            value = importlib.import_module(self.__name__ + '.' + name)
        else:
            raise AttributeError('module %r has no attribute %r' % (self.__name__, name))
        setattr(self, name, value)
        return value

    def __dir__(self):
        return sorted({*self.__dict__, *self._homes})


def homes(package, source):
    """Which file of a package each name of its __init__ comes from. None when it does more than import: load it whole."""
    found = {}
    def read(body):
        for line in body:
            if isinstance(line, ast.ImportFrom) and line.level == 1 and line.module and all(
                    name.name != '*' and name.asname is None for name in line.names):
                found.update({name.name: package + '.' + line.module for name in line.names})
            elif isinstance(line, ast.If) and isinstance(line.test, ast.Call) and not line.test.args and not line.orelse \
                    and getattr(line.test.func, 'id', None) == 'is_torch_available':
                read(line.body)
            elif not (isinstance(line, ast.ImportFrom) and [name.name for name in line.names] == ['is_torch_available']):
                raise ValueError('more than imports')
    try:
        read(ast.parse(source).body)
    except (SyntaxError, ValueError):
        return None
    return found


def package(name):
    if name in sys.modules:
        return
    spec = importlib.util.find_spec(name)       # loads what is above it: diffusers and diffusers.models load by name themselves
    if spec is None or not spec.origin or name in sys.modules:
        return
    names = homes(name, Path(spec.origin).read_text(encoding='utf-8'))
    if names is None:
        return
    module = Package(name)
    module.__dict__.update(__spec__=spec, __loader__=spec.loader, __file__=spec.origin, __package__=name,
                           __path__=list(spec.submodule_search_locations), _homes=names, __all__=list(names))
    sys.modules[name] = module
    above, _, own = name.rpartition('.')
    setattr(sys.modules[above], own, module)


class StandIn(type):
    """A class that is only compared with; `home` is the module of the real one. For anything else that one is loaded."""

    def __call__(cls, *args, **options):
        return getattr(importlib.import_module(cls.home), cls.__name__)(*args, **options)

    def real(cls):
        module = sys.modules.get(cls.home)
        return None if module is None or isinstance(module, Absent) else getattr(module, cls.__name__, None)

    def __instancecheck__(cls, value):
        real = cls.real()
        return real is not None and isinstance(value, real)

    def __subclasscheck__(cls, value):
        real = cls.real()
        return real is not None and issubclass(value, real)

    def __getattr__(cls, name):
        if name.startswith('__'):
            raise AttributeError(name)
        return getattr(getattr(importlib.import_module(cls.home), cls.__name__), name)


def stand_in(name, home):
    return type.__new__(StandIn, name, (), dict(home=home, __module__=home))


def later(name, home):
    def call(*args, **options):
        return getattr(importlib.import_module(home), name)(*args, **options)
    call.__name__ = name
    return call


class Absent(types.ModuleType):
    """A module of peft while diffusers loads. Asked for anything but what diffusers keeps, the real one is loaded."""

    def __getattr__(self, name):
        if name.startswith('__'):
            raise AttributeError(name)
        forget()
        return getattr(importlib.import_module(self.__name__), name)


def forget():
    for name in PEFT:
        if isinstance(sys.modules.get(name), Absent):
            del sys.modules[name]


def engine():
    """Load the modules a video is made with, and return worker.generate. What cannot be loaded for sampling here is
    loaded, and says why, when the sampling starts."""
    load_library('freevideo_engine.worker')
    try:
        load_library('src.inference.render')
    except Exception:       # noqa: BLE001 - as said above
        pass
    from .worker import generate
    return generate


def load_library(name, attribute=None):
    """Import a module that takes something from diffusers, or give one class of diffusers. Whichever is first in a process
    decides how much comes with it: a picture is read before the engine is loaded."""
    def take():
        module = importlib.import_module(name)
        return module if attribute is None else getattr(module, attribute)
    if attribute is None and name in sys.modules:
        return sys.modules[name]
    try:
        with only_used():
            return take()
    except Exception as error:      # noqa: BLE001 - a version of the libraries this does not fit, or one that is damaged
        found = take()       # as ever; what this one says is the failure
        print('FreeVideo: %s is loaded with all of its libraries (%s: %s).' % (name, type(error).__name__, error),
              file=sys.stderr, flush=True)
        return found


def compiled():
    """Of every eighth file this process has loaded, how many Python found compiled. Without them each start takes several
    times as long, and nothing else tells that from a slow disk."""
    files = sorted({module.__spec__.cached for module in list(sys.modules.values())
                    if getattr(getattr(module, '__spec__', None), 'cached', None)})[::8]
    return dict(compiled_files=sum(map(os.path.exists, files)), counted_files=len(files))


@contextmanager
def only_used():
    """The engine's modules are imported inside. Afterwards peft and transformers import as they always do."""
    try:
        importlib.import_module('diffusers')
        importlib.import_module('transformers')
    except Exception:       # noqa: BLE001 - the import inside says what is missing or damaged
        yield
        return
    for name in PACKAGES:
        package(name)
    absent = put_absent()
    kept = []
    try:
        compared(kept)
        yield
    finally:
        if absent:
            forget()
        for source, name in kept:
            if isinstance(source.__dict__.get(name), StandIn):
                delattr(source, name)


def put_absent():
    """Put the modules of PEFT in place, each with the real one's spec: whether peft is there is asked by its spec."""
    if 'peft' in sys.modules:
        return False
    specs = {}
    for home in PEFT:
        above = specs.get(home.rpartition('.')[0])
        found = importlib.machinery.PathFinder.find_spec(home, above and above.submodule_search_locations)
        if found is None:
            return False
        specs[home] = found
    for home, names in PEFT.items():
        module = Absent(home)
        module.__path__, module.__spec__ = [], specs[home]
        for name in names:
            setattr(module, name, stand_in(name, home) if name[0].isupper() else later(name, home))
        sys.modules[home] = module
    return True


def compared(put):
    """Put the stand-ins where the classes are imported from, both packages find a class by name themselves, and note
    each in `put`."""
    for package, names in KEPT.items():
        source = importlib.import_module(package)
        homes = getattr(source, '_class_to_module', {})
        for name in names:
            home = '%s.%s' % (package, homes.get(name))
            if name in homes and name not in source.__dict__ and home not in sys.modules:
                setattr(source, name, stand_in(name, home))
                put.append((source, name))
