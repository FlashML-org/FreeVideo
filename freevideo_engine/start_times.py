"""How long a video waited before its model began to load: for the engine's process, and for the program and its packages.

Only this run's own marks are read: when the request asked for its worker, and the lines the worker writes with the clock."""
import json

HEAD_BYTES = 256 * 1024
PARTS = ('torch_import', 'cuda_setup', 'engine_import')
COMPILED = ('compiled_files', 'counted_files')


def _clock(value):
    return value if type(value) in (int, float) and 0 < value < 1e11 else None


def marks(text):
    """The clock at each mark of a worker's log, up to where its model begins to load."""
    found = {}
    for line in text.splitlines():
        if not line.startswith('{'):
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        at = _clock(row.get('epoch')) if isinstance(row, dict) else None
        if at is None:
            continue
        if row.get('event') == 'worker_start':
            found = dict(worker_start=at, resident=row.get('resident') is True)
        elif row.get('event') == 'worker_stage' and row.get('stage') in PARTS:
            found[row['stage']] = at
            # Files Python has to compile again at every start: a cause of a slow one that nothing else shows.
            if all(type(row.get(key)) is int and row[key] >= 0 for key in COMPILED):
                found['compiled'] = {key: row[key] for key in COMPILED}
        elif row.get('event') == 'model_load_phase':
            found['load'] = at
            break
    return found


def read(text, asked_at=None):
    """{seconds, process_seconds, program_seconds, parts, resident}, each only where it is known; {} without a worker's marks.

    process_seconds: from the request to the worker's first line (a worker that was already running only takes the request).
    program_seconds: from there until the model begins to load; `parts` is what each mark took by itself."""
    found, asked = marks(text), _clock(asked_at)
    begun = found.get('worker_start')
    if begun is None:
        return {}
    out = dict(resident=found['resident'])
    if asked is not None and begun >= asked:
        out['process_seconds'] = begun - asked
    last, parts = begun, {}
    for name in (*PARTS, 'load'):
        at = found.get(name)
        if at is None:
            continue
        if at < last:           # the computer's clock was set back meanwhile
            return dict(resident=out['resident'])
        if name != 'load':
            parts[name] = at - last
        last = at
    if last > begun:
        out['program_seconds'] = last - begun
    out.update(found.get('compiled', {}))
    if parts:
        out['parts'] = parts
    known = [out[key] for key in ('process_seconds', 'program_seconds') if key in out]
    if known:
        out['seconds'] = sum(known)
    return out


def read_file(path, asked_at=None):
    from .long_paths import io_path
    try:
        with open(io_path(path), 'rb') as file:
            return read(file.read(HEAD_BYTES).decode('utf-8', errors='replace'), asked_at)
    except OSError:
        return {}
