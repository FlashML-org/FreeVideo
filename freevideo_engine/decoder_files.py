"""The video decoder's weight files, checked against the tested ones after a decode returned non-numbers."""
import json
import time
from pathlib import Path

from .decoded_pixels import InvalidPixels

PREFIX = 'h3-base/vae/'
# Which files differ is in the report (damaged_decoder_files), not in the sentence. A portable (offline package)
# installation has no Repair in its launcher.
MESSAGE = ("The video decoder's model files differ from the tested version, so no video was saved. "
           'Select "Repair" in the launcher under Settings > Environment and confirm to download them again.')
MESSAGE_PORTABLE = ("The video decoder's model files differ from the tested version, so no video was saved. "
                    'Extract the package again into a new folder and start FreeVideo from there.')


class DecoderFilesDamaged(InvalidPixels):
    def __init__(self, files, report=None):
        self.files = list(files)
        self.report = dict(report or {}, damaged_decoder_files=self.files)
        from .failure_details import _portable_installation
        super().__init__(MESSAGE_PORTABLE if _portable_installation() else MESSAGE)


def _rows():
    from .bootstrap import PACKAGE
    rows = json.loads((PACKAGE / 'model_files.json').read_text(encoding='utf-8'))
    return [row for row in rows if row['file'].startswith(PREFIX) and row['file'].endswith('.safetensors') and row.get('sha256')]


def damaged(base):
    """The decoder weight files under `base` whose content differs from the tested one. Hashing the three files reads
    about 10 GB. None when the files could not be checked, which does not stop the second decode."""
    if base is None:
        return None
    from .network import hash_file
    found = []
    started = time.perf_counter()
    try:
        rows = _rows()
        newer = {row['superseded_by']: row for row in rows if row.get('superseded_by')}     # FP16 file name -> its FP32 row
        for row in rows:
            path = Path(base) / 'vae' / Path(row['file']).name
            # A shard is checked as the file this installation has: its FP16 file once converted or downloaded, else the
            # FP32 one; with neither, the FP16 one is reported (a repair downloads that, not the 10 GB it replaced).
            if row.get('superseded_by'):
                if (Path(base) / 'vae' / Path(row['superseded_by']).name).is_file() or not path.is_file():
                    continue
            elif row['file'] in newer and not path.is_file() and (Path(base) / 'vae' / Path(newer[row['file']]['file']).name).is_file():
                continue
            ok = path.is_file() and path.stat().st_size == row['bytes'] and hash_file(path, discard_cache=True) == row['sha256']
            if not ok:
                found.append(row['file'])
    except (OSError, ValueError, KeyError):
        return None
    print(json.dumps(dict(event='decoder_files_checked', damaged=found, seconds=round(time.perf_counter() - started, 1))), flush=True)
    return found


def forget(base, files):
    """Drop the ledger's record of these files so that the next repair hashes them instead of trusting their size."""
    try:
        from .monitoring import save, load_ledger
        from .paths import data_root
        ledger = data_root() / 'verified-models.json'
        stamps = load_ledger(ledger)
        names = {str((Path(base) / 'vae' / Path(name).name).resolve()) for name in files}
        kept = {key: value for key, value in stamps.items() if str(Path(key).resolve()) not in names}
        if len(kept) != len(stamps):
            save(ledger, kept)
    except Exception:
        pass
