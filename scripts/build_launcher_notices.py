"""Collect notices from the exact interpreter and packages used by the launcher.

This is a launcher inventory, not a license inventory for downloaded models or
the separately installed inference environment. No network access is needed.
"""
import hashlib
from importlib import metadata
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import sysconfig

SOURCES = 'https://vault.almalinux.org/%s/%s/Source/Packages/'


def run(*command):
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout


def linux_libraries(root, copy, write):
    """Notices of the build system's own libraries that go into the AppImage: each one's package, licence texts and exact source.

    The list is linux-libraries.json; a release build stops when a library on it, its package or its licence text is not found.
    """
    listed = json.loads((root / 'freevideo_engine/launcher/licenses/linux-libraries.json').read_text(encoding='utf-8'))
    where = {}
    for line in run('/sbin/ldconfig', '-p').splitlines():
        name, _, path = line.strip().partition(' => ')
        if path and 'x86-64' in name:
            where.setdefault(name.split(' ')[0], path)
    missing = [name for name in listed['libraries'] if name not in where]
    if missing:
        raise ValueError('Not on this build system: ' + ', '.join(missing))
    query = '%{NAME}\\t%{VERSION}-%{RELEASE}\\t%{LICENSE}\\t%{SOURCERPM}\\n'
    packages, siblings = {}, {}
    for name in listed['libraries']:
        row = run('rpm', '-qf', '--qf', query, os.path.realpath(where[name])).splitlines()[0].split('\t')
        packages.setdefault(tuple(row), []).append(name)
    for line in run('rpm', '-qa', '--qf', '%{NAME}\\t%{SOURCERPM}\\n').splitlines():
        package, source = line.split('\t')
        siblings.setdefault(source, []).append(package)
    system = dict(re.findall(r'^(\w+)="?([^"\n]*)', Path('/etc/os-release').read_text(encoding='utf-8'), re.M))['VERSION_ID']
    components, table = [], []
    for (package, version, licence, source), names in sorted(packages.items()):
        origin = source.rsplit('-', 2)[0]
        texts = []
        for one in [package, *sorted(set(siblings[source]) - {package})]:
            texts = [Path(path) for path in run('rpm', '-q', '--licensefiles', one).splitlines() if os.path.isfile(path)]
            if texts:
                break
        folder = 'linux-libraries/' + package
        notices = [copy(path, '%s/%02d-%s.txt' % (folder, index, path.name)) for index, path in enumerate(texts)]
        if not notices and origin in listed['texts']:
            notices = [write(listed['texts'][origin], folder + '/00-LICENSE.txt')]
        if not notices and licence != 'Public Domain':
            raise ValueError('No licence text for %s (%s)' % (package, licence))
        # An update of a later minor release is kept in that release's folder.
        update = re.search(r'\.el(\d+)_(\d+)', source)
        release = max((system, '%s.%s' % update.groups()) if update else (system,), key=lambda v: tuple(map(int, v.split('.'))))
        components.append(dict(name=package, version=version, license=licence, source=source, libraries=names, notices=notices))
        table.append('%s %s\n  Libraries: %s\n  License: %s\n  Source: %s%s\n' %
                     (package, version, ', '.join(names), licence, SOURCES % (release, 'AppStream' if origin in listed['appstream'] else 'BaseOS'), source))
    write('The Linux launcher carries these libraries of AlmaLinux %s, unmodified. Each one is a separate file that may be\n'
          'replaced. The licence texts are in the folders beside this file, and the exact source package of each is public at\n'
          'the address given.\n\n%s' %
          (system, '\n'.join(table)), 'linux-libraries/SOURCES.txt')
    return components


def collect(root, destination):
    root, destination = Path(root), Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    components = []

    def copy(source, relative):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return relative

    def write(text, relative):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
        return relative

    # The official Windows interpreter keeps LICENSE.txt beside python.exe;
    # standalone Unix Python distributions usually keep it in the stdlib.
    python_license = next((path for path in (
        Path(sys.base_prefix) / 'LICENSE.txt',
        Path(sysconfig.get_path('stdlib')) / 'LICENSE.txt',
    ) if path.is_file()), None)
    if python_license is None:
        raise ValueError('The build interpreter is missing its CPython LICENSE.txt')
    components.append(dict(name='CPython', version=platform.python_version(),
                           notices=[copy(python_license, 'python/LICENSE.txt')]))

    for package in ('psutil', 'PyInstaller'):
        distribution = metadata.distribution(package)
        licenses = sorted((file for file in distribution.files or []
                           if file.name.lower().startswith(('license', 'copying', 'notice'))), key=str)
        if not licenses:
            raise ValueError('Build package is missing its license files: ' + package)
        notices = [copy(distribution.locate_file(file), '%s/%02d-%s.txt' %
                        (package, index, file.name)) for index, file in enumerate(licenses)]
        components.append(dict(name=package, version=distribution.version, notices=notices))

    qt_notices = root / 'freevideo_engine/launcher/licenses'
    notice = (qt_notices / 'NOTICE.txt').read_text(encoding='utf-8')
    qt_version = metadata.version('PySide6-Essentials')
    if qt_version not in notice or metadata.version('shiboken6') != qt_version:
        raise ValueError('Update the Qt source/attribution notice for the installed build version')
    files = ['NOTICE.txt', 'LGPL-3.0-only.txt', 'GPL-3.0-only.txt', 'ICU-73.2.txt']
    components.append(dict(name='PySide6-Essentials / Qt / Shiboken6', version=qt_version,
                           notices=[copy(qt_notices / name, 'qt/' + name) for name in files]))
    if sys.platform == 'linux':
        try:
            components += linux_libraries(root, copy, write)
        except (OSError, ValueError, subprocess.CalledProcessError) as error:
            if os.environ.get('FREEVIDEO_RELEASE_TRACK'):
                raise
            print('A local build: the notices of the system libraries were not collected (%s)' % error)
    files = []
    for path in sorted(destination.rglob('*')):
        if path.is_file():
            data = path.read_bytes()
            files.append(dict(path=path.relative_to(destination).as_posix(), bytes=len(data),
                              sha256=hashlib.sha256(data).hexdigest()))
    value = dict(schema=1, scope='Launcher interpreter, psutil, PyInstaller bootloader, Qt and Linux system library notices',
                 components=components, files=files)
    (destination / 'inventory.json').write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    return value
