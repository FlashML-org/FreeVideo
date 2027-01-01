"""The environment a plugin's own process starts with: FreeVideo's, without the person's sign-ins.

Tokens a person set for their own tools (gh, Hugging Face, ModelScope) are not the plugin's to use. Every process that runs a
plugin's code starts with this one: a node in the queue, a node run in the engine's environment, a live preview, and the checks
made while a plugin is written. It keeps a token out of the hands of a plugin that only looks at its environment; what a
person keeps in files of their own is protected by the choice to install a plugin, not by this."""
import contextlib
import os
import sys

SIGN_INS = frozenset(('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN', 'GH_CONFIG_DIR',
                      'HF_TOKEN', 'HUGGING_FACE_HUB_TOKEN', 'HUGGINGFACE_HUB_TOKEN', 'MODELSCOPE_API_TOKEN'))


def for_plugin(first=None, **more):
    """A copy of this process's environment without SIGN_INS (in any case: Windows does not tell them apart), with more set.
    first: a folder put before everything else in PYTHONPATH."""
    env = {name: value for name, value in os.environ.items() if name.upper() not in SIGN_INS}
    if first:
        env['PYTHONPATH'] = os.pathsep.join(p for p in (str(first), env.get('PYTHONPATH')) if p)
    if sys.platform == 'darwin':      # what Apple's graphics part cannot work out goes to the processor instead of ending the run
        env.setdefault('PYTORCH_ENABLE_MPS_FALLBACK', '1')
    env.update(more)
    return env


def ends_first():
    """Called by a process that runs a plugin's code, before that code. When the memory of a computer with Linux is full, the system
    ends one program to go on: the one that holds most, which is often FreeVideo with its models and not the plugin that
    filled it. After this it is the plugin's process (and what it started): that run fails and says why, FreeVideo goes on.
    Windows and macOS have nothing like it to set."""
    if sys.platform.startswith('linux'):
        with contextlib.suppress(OSError):      # a system that does not let it be set
            with open('/proc/self/oom_score_adj', 'w', encoding='ascii') as file:
                file.write('1000')
