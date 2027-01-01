"""What the plugin rules share: the review check (scripts/plugin_review_check.py), the host's load checks (plugin_guard)
and the check before publishing (plugin_dev.publishing) read these, so they never disagree on what a core library is, what
installs a package, which requirement lines are taken, which file names are, or how large a plugin may be. Kept here, in the engine, so that a change is made once."""
import re
import unicodedata

ENGINE_PACKAGES = {'torch', 'torchvision', 'torchaudio', 'xformers', 'triton', 'flash-attn', 'sageattention', 'pip',
                   'setuptools', 'wheel', 'uv'}
ENGINE_PREFIXES = ('nvidia-', 'cuda-', 'torch-')
# What FreeVideo itself installs and pins. A plugin may name one of these only without a version, extras or markers: it
# gets the version FreeVideo ships and can never move it.
CORE_PACKAGES = {'accelerate', 'av', 'certifi', 'cffi', 'charset-normalizer', 'click', 'cryptography', 'einops',
                 'filelock', 'fsspec', 'hf-xet', 'httpx', 'huggingface-hub', 'idna', 'jinja2', 'markupsafe', 'mpmath',
                 'networkx', 'ninja', 'numpy', 'omegaconf', 'packaging', 'peft', 'pillow', 'protobuf', 'psutil',
                 'pyyaml', 'regex', 'requests', 'rich', 'safetensors', 'sympy', 'tokenizers', 'tqdm', 'transformers',
                 'typing-extensions', 'urllib3', 'diffusers', 'modelscope-hub'}
INSTALL_TEXT = re.compile(r'(?:^|[\s;&|"\'])(?:pip3?|uv\s+pip|python3?\s+-m\s+pip|-m\s+pip|conda|mamba|micromamba|'
                          r'easy_install|poetry|pipx)\s+(?:install|add)\b|\bensurepip\b|\bget-pip\.py\b', re.I)
INSTALL_MODULES = ('pip', 'ensurepip', 'pipx', 'setuptools.command.easy_install', 'uv')
# A few typosquats of popular packages (examples; the registry admins extend the list by a reviewed commit).
KNOWN_BAD = {'colourama', 'python3-dateutil', 'jeilyfish', 'urlib3', 'reqeusts', 'requessts', 'setup-tools', 'beautifulsoup'}
# How large a plugin may be: its archive as GitHub packs the repository (all of it, also for a plugin in a folder), and its files.
MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_UNPACKED_BYTES = 500 * 1024 * 1024
MAX_FILES = 2000
# What Windows does not take in a file's name, and the names it keeps for devices, whatever ending they have.
NOT_IN_NAMES = re.compile(r'[\x00-\x1f<>:"|?*]')
DEVICE_NAMES = re.compile(r'(?:con|prn|aux|nul|conin\$|conout\$|com[0-9\u00b9\u00b2\u00b3]|lpt[0-9\u00b9\u00b2\u00b3])', re.I)


def odd_names(names):
    """Those of the paths of an archive that are not the same file on every system: Windows drops the dots and spaces at a name's end,
    and Windows and macOS take two spellings that differ in case, or in how an accent is written, for one. The later of two such files
    would take the place of the first, so what runs would not be what was looked at. Folders count too."""
    odd, spelled, files = [], {}, set()
    for name in names:
        parts, key, wrong = [part for part in name.replace('\\', '/').split('/') if part], '', False
        for at, part in enumerate(parts, 1):
            key += '/' + unicodedata.normalize('NFC', part).casefold()
            wrong = wrong or part != part.rstrip('. ') or NOT_IN_NAMES.search(part) is not None \
                or DEVICE_NAMES.fullmatch(part.split('.', 1)[0].rstrip()) is not None or spelled.setdefault(key, parts[:at]) != parts[:at]
        if wrong or key in files:
            odd.append(name)
        elif not name.endswith('/'):
            files.add(key)
    return odd


def flag(code, file, line, sentence, **more):
    """more: `package` (a dependency's name), `most` (a limit, in MB or files) and what plugin_fonts.told says, for the author's page."""
    return dict(code=code, file=file, line=line, sentence=sentence, **more)


def package_name(text):
    """The name a requirement line begins with, as pip compares names; None when it begins with none."""
    match = re.match(r'[A-Za-z0-9][A-Za-z0-9._-]*', text.strip())
    return re.sub(r'[-_.]+', '-', match.group(0)).lower() if match else None


def scan_requirements(lines, name, wheels=None):
    """Flags for a list of requirement lines."""
    flags = []
    for number, raw in enumerate(lines, 1):
        text = raw.split(' #', 1)[0].strip() if not raw.lstrip().startswith('#') else ''
        if not text:
            continue
        lower = text.lower()
        if lower.startswith(('-e ', '-e=', '--editable')):
            flags.append(flag('requirements_editable', name, number, 'A requirement is installed from a folder (-e).'))
        elif lower.startswith(('--index-url', '--extra-index-url', '-i ', '-i=', '--find-links', '-f ', '--trusted-host')):
            flags.append(flag('requirements_index', name, number, 'A requirement changes where packages come from.'))
        elif lower.startswith(('-r', '--requirement', '-c', '--constraint')):
            # pip reads the named file too, so what it says would never be checked.
            flags.append(flag('requirements_nested', name, number, 'A requirement file names another file; list every package here.'))
        elif text.startswith('-'):
            # --no-binary, --pre, --prefer-binary...: none is needed, and some (--no-binary) force a build.
            flags.append(flag('requirements_option', name, number, 'A requirement line is an installer option; list packages only.'))
        elif ' @ ' in text or '@git+' in lower or '://' in text or lower.startswith(('git+', 'hg+', 'svn+', 'bzr+')):
            flags.append(flag('requirements_url', name, number, 'A requirement is a direct address, not a package name.'))
        else:
            package = package_name(text.split(';', 1)[0])
            if package is None:   # ./local_pkg, a path, anything that is not a package name
                flags.append(flag('requirements_url', name, number, 'A requirement is not a package name.'))
                continue
            rest = text.split(';', 1)[0].strip()[len(re.match(r'[A-Za-z0-9][A-Za-z0-9._-]*', text.strip()).group(0)):].strip()
            if package in ENGINE_PACKAGES or (package or '').startswith(ENGINE_PREFIXES):
                flags.append(flag('requirements_engine', name, number,
                                  '%s is part of FreeVideo and must not be pinned by a plugin.' % package, package=package))
            elif package in KNOWN_BAD:
                flags.append(flag('requirements_known_bad', name, number, '%s is on the list of known bad packages.' % package, package=package))
            elif package in CORE_PACKAGES:
                if rest or ';' in text:
                    flags.append(flag('requirements_core', name, number,
                                      'FreeVideo provides %s; a plugin names it without a version and uses the one FreeVideo ships.' % package, package=package))
            elif package and wheels is not None:
                pinned = re.fullmatch(r'==\s*([A-Za-z0-9.+!_-]+)', rest)
                missing = wheels(package, pinned.group(1) if pinned else None)
                if missing:
                    flags.append(flag('requirements_no_wheel', name, number,
                                      '%s has no ready-made wheel for %s, so it would have to be compiled.' % (package, ', '.join(missing)), package=package))
    return flags


def toml(text):
    """What a .toml file says. It raises what its reader raises, and ValueError where this Python has none.

    The reader is asked for by its name: a plain import, in a function too, would be taken into the packed launcher, and an update
    that changes what the launcher is packed from is downloaded whole."""
    import importlib
    try:
        reader = importlib.import_module('tomllib')
    except ImportError:      # the packed launcher, or Python before 3.11
        raise ValueError('no toml reader') from None
    return reader.loads(text)


def pyproject_lines(text):
    """The requirement lines of a pyproject.toml; it raises what its reader raises."""
    data = toml(text)
    project = data.get('project') or {}
    lines = [d for d in project.get('dependencies') or [] if isinstance(d, str)]
    for group in (project.get('optional-dependencies') or {}).values():
        lines += [d for d in group or [] if isinstance(d, str)]
    return lines
