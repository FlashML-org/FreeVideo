"""The SageAttention source that comes with FreeVideo (scripts/build_sage_source.py): setup on Linux builds the package from it.

It used to be fetched from GitHub through Git, and a computer that cannot reach GitHub went without the package.
"""
import base64
import hashlib
import io
import json
from pathlib import Path
import tarfile

CARRIED = Path(__file__).with_name('sage_source.json')


def carried(commit):
    """(the archive, the name of its folder) for this commit, or None where the file is missing, damaged or of another commit."""
    try:
        value = json.loads(CARRIED.read_text(encoding='utf-8'))
        data = base64.b64decode(value['data'], validate=True)
        if value['commit'] == commit and hashlib.sha256(data).hexdigest() == value['sha256']:
            return data, 'SageAttention-' + value['sha256'][:8]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def put(vendor, commit):
    """The source in its own folder of `vendor`, every file as published, or None without the archive. What an earlier build
    left in the folder stays: the next one goes on from it."""
    found = carried(commit)
    if found is None:
        return None
    data, name = found
    folder = Path(vendor) / name
    if folder.is_symlink():
        folder.unlink()
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:gz') as tar:
        for member in tar:
            path, content = folder / member.name, tar.extractfile(member).read()
            if path.is_symlink() or not path.is_file() or path.read_bytes() != content:
                path.unlink(missing_ok=True)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)
    return folder
