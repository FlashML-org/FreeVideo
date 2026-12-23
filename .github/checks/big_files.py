"""big-files.py FOLDER [OUT.json]: what an installation holds, read only. Python 3.8+, any system, standard library only.

Every file is counted once (hard links are one file); equal files are found by size and then by SHA-256 of three 1 MB pieces."""
import collections, hashlib, json, os, sys, time
root = os.path.abspath(sys.argv[1]); started = time.time(); seen = {}; folders = collections.Counter(); apparent = collections.Counter(); unread = 0
if os.name == 'nt' and not root.startswith('\\\\?\\'): root = '\\\\?\\' + root
for folder, names, files in os.walk(root):
    names[:] = [n for n in names if not os.path.islink(os.path.join(folder, n))]
    for name in files:
        path = os.path.join(folder, name)
        try: info = os.stat(path, follow_symlinks=False)          # os.stat, not DirEntry: Windows gives the link count and file id only here
        except OSError: unread += 1; continue
        if os.path.islink(path): continue
        part = os.path.relpath(path, root).replace(os.sep, '/'); top = '/'.join(part.split('/')[:2]) if '/' in part else '(top)'
        apparent[top] += info.st_size; key = (info.st_dev, info.st_ino)
        if info.st_ino and key in seen: seen[key][2].append(part); continue
        seen[key if info.st_ino else (part,)] = [info.st_size, info.st_nlink, [part]]; folders[top] += info.st_size
def pieces(size, part):
    h = hashlib.sha256()
    with open(os.path.join(root, part.replace('/', os.sep)), 'rb') as f:
        for at in sorted({0, max(0, size // 2), max(0, size - 2**20)}): f.seek(at); h.update(f.read(2**20))
    return h.hexdigest()
by = collections.defaultdict(list)
for size, links, parts in seen.values():
    if size > 5_000_000: by[size].append(parts[0])
twice = []
for size, parts in by.items():
    if len(parts) > 1:
        same = collections.defaultdict(list)
        for p in parts:
            try: same[pieces(size, p)].append(p)
            except OSError: unread += 1
        twice += [(size, ps) for ps in same.values() if len(ps) > 1]
big = sorted(((s, n, p[0], len(p)) for s, n, p in seen.values() if s > 50_000_000), reverse=True)
print('on disk %.2f GB, %d files, %d not readable, %.0f s' % (sum(s for s, _, _ in seen.values()) / 1e9, len(seen), unread, time.time() - started))
print('\nfolders (on disk / as listed)'); [print('%8.2f / %8.2f GB  %s' % (n / 1e9, apparent[t] / 1e9, t)) for t, n in folders.most_common(25)]
print('\nheld twice: %.2f GB' % (sum(s * (len(p) - 1) for s, p in twice) / 1e9)); [print('%8.0f MB x%d  %s' % (s / 1e6, len(p), ' | '.join(p[:2])[:200])) for s, p in sorted(twice, reverse=True)[:25]]
print('\nover 50 MB: %d' % len(big)); [print('%8.2f GB links %d  %s' % (s / 1e9, n, p[:170])) for s, n, p, _ in big[:60]]
if len(sys.argv) > 2: json.dump(dict(big=big, twice=twice, folders=folders), open(sys.argv[2], 'w'), indent=1)
