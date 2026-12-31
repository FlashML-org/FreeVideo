"""Texts of a published model that come with FreeVideo (model_notes.json, by their SHA-256) and are not downloaded.

The per-tensor FP8 model has other versions of its texts on ModelScope than on Hugging Face, and the weights are the same: where
only ModelScope could be reached, a first installation ended at a text that nothing reads. A text belongs here when a model's
file list names it and its copies differ; the list stays the one that says what it must be. (bundle.json, a record of how the
model was made, was in that list too: `earlier_files`.)"""
import functools
import hashlib
import json
from pathlib import Path

NOTES = Path(__file__).with_name('model_notes.json')


@functools.cache
def _notes():
    try:
        return {sha: row['text'].encode('utf-8') for sha, row in json.loads(NOTES.read_text(encoding='utf-8')).items()}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}           # then it is downloaded, as any other file


def carried(sha256):
    """The bytes of the text with this SHA-256, or None."""
    data = _notes().get(sha256)
    return data if data is not None and hashlib.sha256(data).hexdigest() == sha256 else None


def put(partial, sha256):
    """Make the text the finished download `partial`, which network.download checks and puts in place as any other."""
    data = carried(sha256)
    if data is None:
        return False
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(data)
    return True
