"""`uv pip check` on ARM64 Linux, where NVIDIA names its wheels for these computers `sbsa`.

uv does not count that name as ARM64 and reports such a wheel as built for a different platform, although its library is
the right one. Only that report, for wheels that carry only that name, is let through; every other one still fails.
Run by the environment it checks: python -m freevideo_engine.dependency_check <uv>. Standard library only.
"""
from importlib import metadata
import platform
import re
import subprocess
import sys

_PLATFORM = re.compile(r'The package `([^`]+)` was built for a different platform')


def arm_linux(system=None, machine=None):
    return (system or platform.system()) == 'Linux' and (machine or platform.machine()).lower() in ('aarch64', 'arm64')


def command(uv, python, system=None, machine=None):
    """The check of an environment, as a command line."""
    if arm_linux(system, machine):
        return [python, '-m', 'freevideo_engine.dependency_check', uv]
    return [uv, 'pip', 'check', '--python', python]


def _sbsa(name):
    """Whether every platform the installed wheel names is NVIDIA's name for ARM64."""
    try:
        text = metadata.distribution(name).read_text('WHEEL') or ''
    except metadata.PackageNotFoundError:
        return False
    tags = [line.partition(':')[2].strip() for line in text.splitlines() if line.lower().startswith('tag:')]
    platforms = [part for tag in tags for part in tag.rpartition('-')[2].split('.')]
    return bool(platforms) and all(part.endswith('_sbsa') for part in platforms)


def acceptable(output, sbsa=_sbsa):
    """Whether everything uv found is an `sbsa` wheel taken for another platform's."""
    lines = [line.strip() for line in output.splitlines()]
    found = [int(match.group(1)) for match in (re.match(r'Found (\d+) incompatibilit', line) for line in lines) if match]
    names = [match.group(1) for match in map(_PLATFORM.fullmatch, lines) if match]
    return len(found) == 1 and found[0] == len(names) > 0 and all(sbsa(name) for name in names)


def main(uv):
    done = subprocess.run([uv, 'pip', 'check', '--python', sys.executable], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding='utf-8', errors='replace')
    print(done.stdout, end='', flush=True)
    if done.returncode and arm_linux() and acceptable(done.stdout):
        print('These wheels are named sbsa, NVIDIA\'s name for ARM64 computers like this one; they fit.')
        return 0
    return done.returncode


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1]))
