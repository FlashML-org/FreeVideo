"""Acquire the pinned Windows tool without requiring pip or adding launcher bytes."""
import json
import os
from pathlib import Path
import re
import shutil
import time
import zipfile

from . import network

# The uv download keeps going for at least this long, round after round, before the installation stops (download_rounds).
# Each round gives every source a few tries with longer waits for the first byte (patient).
PATIENCE_SECONDS = 180
ROUND_WAITS = (5, 15, 30, 60)
CYCLES = 3
LOW_SPEED_BYTES = 8 * 1024
REQUEST_SECONDS = 300
# The first line names what failed (failure_details picks one sentence and Retry for it); every source tried follows
# for the details and the report.
DOWNLOAD_FAILED = 'FreeVideo could not download its installation tool from any source. Partial files retained'


def linux_wheel(uv):
    """The PyPI wheel row of the Linux uv (uv_downloads.json linux_<processor>, the processor of the pinned GitHub
    archive); its uv is the archive's, byte for byte."""
    catalog = json.loads(Path(__file__).with_name('uv_downloads.json').read_text(encoding='utf-8'))
    found = re.search(r'/uv-(x86_64|aarch64)-unknown-linux-gnu\.tar\.gz$', uv.get('url', ''))
    if not found or catalog['version'] != uv['version']:
        raise ValueError('The Linux uv wheel row does not match the pinned bootstrap version')
    return catalog['linux_' + found[1]]


def unpack_wheel(wheel_path, folder, wheel):
    """Write the wheel's uv and uvx into folder (a new staging folder), checked by size, executable."""
    folder.mkdir(parents=True)
    with zipfile.ZipFile(wheel_path) as source:
        for member in (wheel['executable'], wheel['executable'][:-2] + 'uvx'):
            info = source.getinfo(member)
            if member == wheel['executable'] and info.file_size != wheel['executable_bytes']:
                raise ValueError('Unexpected uv executable size in the verified wheel')
            target = folder / member.rsplit('/', 1)[1]
            with source.open(info) as incoming, target.open('wb') as outgoing:
                shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
            target.chmod(0o755)


def wheel_spec(uv):
    if 'aarch64-pc-windows-msvc' in uv.get('url', ''):
        # Native Windows on Arm: the win_arm64 wheel row of its own table.
        from . import windows_arm64
        wheel = windows_arm64.load()['uv']
        if wheel['version'] != uv['version'] or wheel['legacy_sha256'] != uv['sha256']:
            raise ValueError('The Windows on Arm uv row does not match the pinned bootstrap version')
        return wheel
    catalog = json.loads(Path(__file__).with_name('uv_downloads.json').read_text(encoding='utf-8'))
    if catalog['version'] != uv['version'] or catalog['windows']['legacy_sha256'] != uv['sha256']:
        raise ValueError('The uv download catalog does not match the pinned bootstrap version')
    return catalog['windows']


def wheel_url(wheel, name, timeout, env):
    if name in wheel['sources']:
        return wheel['sources'][name]
    return network.wheel_link(network.source_url('pypi', name, env) + '/uv/',
                              '^' + re.escape(wheel['filename']) + '$', timeout, env)


def verified(path, sha, size):
    return path.is_file() and path.stat().st_size == size and network.hash_file(path) == sha


def publish(temporary, destination, delays=(0.25, 0.5, 1, 2, 2, 2, 2, 2)):
    """Replace the tool with the extracted copy. Windows refuses the replacement while a scanner or a running
    tool holds the file, so it is retried for a few seconds; an identical tool already in place is kept."""
    error = None
    for delay in (*delays, None):
        try:
            os.replace(temporary, destination)
            return destination
        except PermissionError as denied:
            error = denied
            if delay is None:
                break
            time.sleep(delay)
    try:
        same = destination.is_file() and destination.stat().st_size == temporary.stat().st_size \
            and network.hash_file(destination) == network.hash_file(temporary)
    except OSError:
        same = False
    if not same:
        raise error
    temporary.unlink(missing_ok=True)
    return destination


def extract(archive, destination, member, size=None):
    """Only extract the pinned executable, with bounded memory and atomic replacement."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + '.partial')
    with zipfile.ZipFile(archive) as source:
        info = source.getinfo(member)
        if size is not None and info.file_size != size:
            raise ValueError('Unexpected uv executable size in the verified archive')
        with source.open(info) as incoming, temporary.open('wb') as outgoing:
            shutil.copyfileobj(incoming, outgoing, 1024 * 1024)
    return publish(temporary, destination)


def prepare_windows(root, uv, networking, env, fetch):
    from .system import bootstrap_root
    root = Path(root)
    bootstrap = bootstrap_root(root)
    wheel = wheel_spec(uv)
    destination = root / 'tools' / uv['executable']
    variants = [
        (wheel, wheel['executable'], [root / 'downloads' / wheel['filename'], bootstrap / wheel['filename']]),
        (dict(bytes=wheel['legacy_bytes'], sha256=uv['sha256']), uv['executable'],
         [root / 'downloads' / 'uv-windows.zip', bootstrap / 'uv.zip']),
    ]
    # Inspect both formats before contacting any server. A fully downloaded
    # .partial from an interrupted final publication is also reusable.
    for artifact, member, paths in variants:
        for path in paths:
            for candidate in (path, path.with_name(path.name + '.partial')):
                if verified(candidate, artifact['sha256'], artifact['bytes']):
                    return extract(candidate, destination, member, artifact.get('executable_bytes'))

    attempts = [
        (wheel, root / 'downloads' / wheel['filename'], wheel_sources(wheel, networking, env), 'pypi'),
        (dict(bytes=wheel['legacy_bytes'], sha256=uv['sha256']), root / 'downloads' / 'uv-windows.zip',
         network.urls(networking, 'github', uv['url'], env), 'github'),
    ]
    artifact, archive, _, family = attempts[download_rounds(attempts, networking, fetch, wheel['filename'])]
    member = wheel['executable'] if family == 'pypi' else uv['executable']
    return extract(archive, destination, member, artifact.get('executable_bytes'))


def pypi_names(networking, wheel):
    """The PyPI sources a pinned uv wheel is fetched from: the probed and chosen ones, then the pinned mirror addresses
    (a custom index keeps its place first); only the official one when the official sources were chosen."""
    names = network.ordered(networking, 'pypi')
    if networking.get('mode') != 'official':
        names += [name for name in wheel['sources'] if name not in names]
    return names


def wheel_sources(wheel, networking, env):
    """A function giving the (source, address) pairs of a pinned uv wheel; download_rounds asks it again in a round
    while it gives none (an index that did not answer)."""
    return lambda: _wheel_sources(wheel, pypi_names(networking, wheel), networking, env)


def kept_bytes(archive):
    """How much of an unfinished download is there."""
    try:
        return archive.with_name(archive.name + '.partial').stat().st_size
    except OSError:
        return 0


def download_rounds(attempts, networking, fetch, file):
    """Download the first attempt any source can give, round after round; return its index.

    Each attempt is (artifact with sha256 and bytes, archive path, sources, family): sources is a list of (name,
    address) or a function giving one. Every source gets patient tries (longer waits for the first byte) and a host that
    does not resolve is left for the rest of a call. Where there are several attempts, the first round asks each source
    only once, so that a group nothing answers from (GitHub, on some networks) does not hold up the next one for minutes; a
    group that did give bytes is slow, not away, and gets its patient tries at once. While sources cannot be reached,
    rounds repeat with growing waits for at least PATIENCE_SECONDS; wrong bytes are not retried. The error then lists the
    last failure of each source, route and host across all attempts and rounds, for the details and the report.
    """
    failures, last, started, round_number, listed = {}, None, time.monotonic(), 0, {}
    while True:
        connection = False
        for index, (artifact, archive, sources, family) in enumerate(attempts):
            if callable(sources):
                if not listed.get(index):
                    listed[index] = sources()
                sources = listed[index]
            if not sources:
                continue
            # Retain an invalid completed tool archive rather than blocking repair.
            # Archives of different attempts never share a path or a hash.
            if archive.exists():
                network.retain_partial(archive, 'hash-rejected')
            def attempt(cycles):
                # A slow line resumes the kept part in the next try (max_seconds bounds one request, not the file).
                fetch(sources[0][1], archive, artifact['sha256'], size=artifact.get('bytes'), candidates=sources,
                      category=family, low_speed_limit=LOW_SPEED_BYTES, max_seconds=REQUEST_SECONDS,
                      cycles=cycles, patient=True, skip_unresolved=True)
            quick, before = len(attempts) > 1 and not round_number, kept_bytes(archive)
            try:
                try:
                    attempt(1 if quick else CYCLES)
                except network.DownloadError:
                    if not quick or kept_bytes(archive) <= before:
                        raise
                    attempt(CYCLES)
            except network.DownloadError as error:
                tried, last = getattr(error, 'package_attempts', None) or [], error
                for row in tried:
                    key = (row.get('source'), row.get('route'), row.get('host'))
                    failures.pop(key, None)
                    failures[key] = row
                # Only sources that could not be reached are worth another round; wrong bytes stay wrong.
                connection = connection or bool(tried) and not getattr(error, 'integrity', False)
                continue
            return index
        if not connection or time.monotonic() - started >= PATIENCE_SECONDS:
            break
        network.retry_wait(networking, round_number, delays=ROUND_WAITS, category=attempts[0][3],
                           file=file, reason='every-source-failed')
        round_number += 1
    if last is None:
        raise network.DownloadError('No uv download source is available; cached files retained')
    rows = list(failures.values())
    error = network.DownloadError(DOWNLOAD_FAILED + (network.sources_text(rows) if rows else '\n' + str(last)))
    error.package_attempts = rows
    error.integrity = getattr(last, 'integrity', False)
    raise error


def _wheel_sources(wheel, names, networking, env):
    candidates = []
    for name in names:
        # Built-in mirrors use pinned artifact URLs, so no index/pip/Python
        # installation is needed. Custom indexes still retain their semantics.
        for route in network.route_order(networking, 'pypi', name, env):
            try:
                address = wheel_url(wheel, name, networking.get('timeout_seconds', 5),
                                    network.route_environment(networking, 'pypi', name, env, route))
                candidates.append((name, address))
                break
            except (OSError, ValueError, RuntimeError):
                network.event(networking, category='pypi', source=name, route=route,
                              file=wheel['filename'], action='fallback', reason='wheel-index-unavailable')
    return candidates
