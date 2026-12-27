"""Whether this computer refuses modules built on it (#1373).

Windows Smart App Control, or another application control policy, refuses the unsigned extension modules that Triton
(and torch.compile through it) builds on the computer when a video starts: "DLL load failed while importing cuda_utils:
An Application Control policy has blocked this file." On such a computer FreeVideo runs a route that needs no module
built here: PyTorch's own kernels, eager instead of compiled, and attention that ships inside PyTorch (sage2 and FA4
are built here too on Windows).

The first refusal seen in a video is kept on the computer (local-build.json in the data folder) for this engine
version; that video goes on in a fresh worker on this route, and so do later ones. A new version checks again.
FREEVIDEO_NO_LOCAL_BUILD=1 forces the route (tests, and a measured run on a computer without the policy).
"""
import json
import os
import time

from .log_tail import said

ENV = 'FREEVIDEO_NO_LOCAL_BUILD'
FILE = 'local-build.json'
# Attention kernels that ship inside PyTorch: the only ones left on this route.
PORTABLE_ATTENTION = frozenset({'cudnn', 'torch-flash'})
REFUSAL_WORDS = ('an application control policy has blocked this file', 'winerror 4551')

_refused = None


def _version():
    from . import __version__
    return __version__


def _file():
    from .paths import data_root
    return data_root() / FILE


def _recorded():
    try:
        value = json.loads(_file().read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    return isinstance(value, dict) and value.get('refused') is True and value.get('version') == _version()


def refused():
    """Whether this process runs without modules built on the computer (read once; the linears ask it every call)."""
    global _refused
    if os.environ.get(ENV) == '1':
        # Set by the request too: a resident worker that started before the refusal takes the route from then on.
        _refused = True
    elif _refused is None:
        _refused = _recorded()
    return _refused


def refuse():
    """From now on this process runs without modules built here (a refused load was seen)."""
    global _refused
    _refused = True


def refusal(error):
    """Whether this failure is a module built here that the computer refused to load."""
    text = said(error).lower()
    if any(words in text for words in REFUSAL_WORDS):
        return True
    from .app_control import blocked_file
    return isinstance(error, ImportError) and blocked_file(error) is not None


def record(error=None):
    """Keep the refusal for this engine version, so the next worker (and video) takes the route from the start."""
    refuse()
    path = _file()
    value = dict(refused=True, version=_version(), at=int(time.time()), error=str(error or '')[:300])
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + '.tmp')
        temporary.write_text(json.dumps(value), encoding='utf-8')
        os.replace(temporary, path)
    except OSError:
        pass   # this video still goes on on the route; the next one finds out again


def activate():
    """In a video worker on this route: nothing compiled (torch.compile runs its function as written)."""
    if not refused():
        return False
    os.environ['TORCHDYNAMO_DISABLE'] = '1'
    import torch._dynamo
    torch._dynamo.config.disable = True
    return True


def install_vdn():
    """The video model's inference path without the kernels built here: the linear branch's temporal conv, SiLU and L2
    norm run as the vendor's own eager reference chain (features._tconv_activate_body, same arguments) instead of its
    Triton kernel. Everything else on the path is torch.compile, eager while it is disabled (activate)."""
    from src.models.linear_attention import features
    features.temporal_conv_activate = features._tconv_activate_body


def portable_profile(profile):
    """A video's profile on a computer known to refuse modules built on it: marked, with PyTorch's attention."""
    if not refused() or profile.get('portable'):
        return profile
    profile = dict(profile, portable=True, engine=dict(profile['engine']))
    profile['engine']['attention'] = portable_attention(profile['engine'].get('attention'))
    return profile


def portable_attention(attention):
    """The attention legs on this route: a leg built here becomes cuDNN."""
    legs = str(attention or 'cudnn').split('/')
    return '/'.join(leg if leg in PORTABLE_ATTENTION else 'cudnn' for leg in legs)
