"""How much of the computer's own memory a process can still have: one reading for every model."""
import contextlib
import os
import platform
import re
from pathlib import Path


def groups(proc=Path('/proc')):
    """What the groups of processes this one runs in may have and have (Linux, cgroup v1 and v2): live usage, including file cache
    and every visible ancestor cap. slow_bytes: from there on everybody in the group is slowed down, and then a watcher may end the largest."""
    result = dict(limit_bytes=None, available_bytes=None, reclaimable_available_bytes=None,
                  groups=[], complete=True)
    if platform.system() != 'Linux':
        return result
    try:
        groups = {}
        for line in (proc / 'self/cgroup').read_text(encoding='utf-8').splitlines():
            hierarchy, controllers, path = line.split(':', 2)
            if hierarchy == '0' and not controllers:
                groups[2] = Path(path)
            elif 'memory' in controllers.split(','):
                groups[1] = Path(path)
        mounts = (proc / 'self/mountinfo').read_text(encoding='utf-8').splitlines()
        seen = set()
        for line in mounts:
            before, after = line.split(' - ', 1)
            fields, filesystem = before.split(), after.split()
            version = 2 if filesystem[0] == 'cgroup2' else 1 if filesystem[0] == 'cgroup' and 'memory' in filesystem[2].split(',') else None
            if version not in groups:
                continue
            decode = lambda value: Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), value))
            mount_root, root = decode(fields[3]), decode(fields[4])
            group = groups[version]
            relative = group.relative_to(mount_root) if group == mount_root or mount_root in group.parents else Path(str(group).lstrip('/'))
            current = root / relative
            for directory in (current, *current.parents):
                if (directory != root and root not in directory.parents) or directory in seen:
                    continue
                seen.add(directory)
                limit_file = directory / ('memory.max' if version == 2 else 'memory.limit_in_bytes')
                if not limit_file.is_file():
                    continue
                raw = limit_file.read_text(encoding='utf-8').strip()
                limit = None if raw == 'max' or int(raw) >= 1 << 60 else int(raw)
                slow = None
                if version == 2:
                    with contextlib.suppress(OSError, ValueError):      # the word 'max': no such limit
                        slow = int((directory / 'memory.high').read_text(encoding='utf-8'))
                usage_file = directory / ('memory.current' if version == 2 else 'memory.usage_in_bytes')
                try:
                    used = int(usage_file.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    used = None
                    result['complete'] = False
                try:
                    stats = dict((key, int(value)) for key, value in
                                 (line.split() for line in (directory / 'memory.stat').read_text(encoding='utf-8').splitlines()))
                except (OSError, ValueError):
                    stats = {}
                def metric(v2, v1):
                    return stats.get(v2) if version == 2 else stats.get('total_' + v1, stats.get(v1))
                entry = dict(version=version, limit_bytes=limit, current_bytes=used,
                    available_bytes=max(0, limit-used) if limit is not None and used is not None else 0 if limit is not None else None,
                    file_cache_bytes=metric('file', 'cache'), anonymous_bytes=metric('anon', 'rss'),
                    shmem_bytes=metric('shmem', 'shmem'), dirty_bytes=metric('file_dirty', 'dirty'),
                    writeback_bytes=metric('file_writeback', 'writeback'),
                    unevictable_bytes=metric('unevictable', 'unevictable'),
                    idle_file_bytes=metric('inactive_file', 'inactive_file'), slow_bytes=slow)
                # A memory.max charge is not all irreclaimable working memory:
                # immutable mapped model pages can be reclaimed and read again.
                # Keep raw headroom for download throttling and hard accounting.
                # Inference may credit only clean filesystem pages; missing
                # counters, tmpfs/shared pages, dirty data and locked pages earn
                # no credit. This estimate never changes the kernel's limit.
                names = ('file_cache_bytes', 'shmem_bytes', 'dirty_bytes',
                         'writeback_bytes', 'unevictable_bytes')
                complete = used is not None and all(type(entry[key]) is int and entry[key] >= 0 for key in names)
                clean = max(0, min(used, entry['file_cache_bytes']) - sum(entry[key] for key in names[1:])) if complete else 0
                entry['reclaimable_file_bytes'] = clean
                entry['reclaimable_available_bytes'] = (min(limit, entry['available_bytes'] + clean)
                    if limit is not None else None)
                result['groups'].append(entry)
    except (OSError, ValueError, IndexError):
        result['complete'] = False
    limited = [group for group in result['groups'] if group['limit_bytes'] is not None]
    if limited:
        result.update(limit_bytes=min(group['limit_bytes'] for group in limited),
                      available_bytes=min(group['available_bytes'] for group in limited),
                      reclaimable_available_bytes=min(group['reclaimable_available_bytes'] for group in limited))
    return result


def _windows():
    """(free, what Windows will still promise), or None."""
    import ctypes

    class Status(ctypes.Structure):
        _fields_ = [('length', ctypes.c_uint32), ('load', ctypes.c_uint32), *((k, ctypes.c_uint64) for k in ('all', 'free', 'all_promised', 'promised', 'all_virtual', 'virtual', 'extended'))]
    now = Status(length=ctypes.sizeof(Status))
    return (now.free, now.promised) if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(now)) else None


def without_writing_out(available):
    """Bytes this process can still have without anything being written out to the disk: of what the computer has (`available`), what its groups may
    still take before they are slowed down, and what Windows will promise. Of a group's pages of files only those nobody read lately count as free."""
    if os.name == 'nt':
        found = _windows()
        return min(available, found[1]) if found else available
    for group in groups()['groups']:
        limits = [limit for limit in (group['slow_bytes'], group['limit_bytes']) if limit is not None]
        if limits and group['current_bytes'] is not None:
            available = min(available, min(limits) - group['current_bytes'] + (group['idle_file_bytes'] or 0))
    return available
