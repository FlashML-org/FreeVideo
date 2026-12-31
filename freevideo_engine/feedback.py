"""The diagnostic summary a user may add to a suggestion (it is put in the GitHub page).

Only the redacted fields the report form already uses: version, hardware,
settings and timings. No prompt, reference or picture is read here.
"""
from functools import lru_cache
import json
from pathlib import Path
import re

from .exit_diagnostics import OWN_MEMORY_KEYS
from .long_paths import AUTHORIZATION, EMAIL, REQUEST_FIELD, ends_at_user_folder, file_reason
# What of a web address stays is one rule for every report (report_addresses); these names stay here too.
from .report_addresses import DOWNLOAD_CONFIGS, URL, own_repositories, public_hosts, site, sub_addresses

# The summary travels in a GitHub page address, which has to stay short.
MAX_DIAGNOSTICS = 3000
# Anything that looks like a file location or a long secret-like token is replaced.
# A location may contain spaces, so it is removed to the end of the line or quote, except what follows
# a file name in its last part: "C:\\Users\\...\\x.exe rename denied" keeps "rename denied". A drive
# letter is not the end of a word ("http://..." is no drive "p:"). A path relative to the current folder (./, ..\)
# counts too, except FreeVideo's own commands (./setup.sh, .\freevideo.ps1, ./freevideo). An extension is one of
# FILE_TYPES, in one case (.mp4, .MP4): "mr.smithsonian" is a name. After the engine's own <PATH> marker, one name
# stays and the rest of a path goes ("<PATH>/Jonq Smith/x.txt").
# A file URL first (file:///home/..., file://localhost/C:/..., %-escaped): its slashes would not start a path below.
PATH = re.compile(r'''(?<![\w/])(?i:file):(?://[^/\s"'<>]*)?(?:/+|(?=[A-Za-z]:[\\/]))[^'"<>|\r\n]*'''
                  r'|(?:(?<![A-Za-z0-9])[A-Za-z]:[\\/]|\\\\|~[\\/]|(?<![\w.])\.{1,2}[\\/](?!(?:setup|test)\.(?:sh|ps1)(?![\w/\\-]|\.\w)|freevideo(?:\.ps1)?(?![\w/\\-]|\.\w)))[^\'"<>|\r\n]+|(?<=<PATH>)/[^\'"<>|\r\n]*[\\/][^\'"<>|\r\n]*|(?<![\w/.])(?!' + REQUEST_FIELD + r')/[\w.\-]+(?:/[^\'"<>|\r\n]+)+')
# The file types a report names (web/error_panel.js FILE_TYPES): after one of them, in one case, the words that follow
# stay. Any other ".word" is part of a folder name ("jonq.smith files", "my.trip to x"), and the path goes whole.
FILE_TYPES = (
    'mp4', 'mov', 'mkv', 'webm', 'avi', 'm4v', 'gif', 'png', 'jpg', 'jpeg', 'webp', 'bmp', 'tif', 'tiff', 'wav',
    'mp3', 'flac', 'ogg', 'm4a', 'aac', 'srt', 'safetensors', 'ckpt', 'pt', 'pth', 'bin', 'gguf', 'onnx', 'parquet',
    'npz', 'npy', 'pkl', 'pickle', 'msgpack', 'sqlite', 'sqlite3', 'db', 'h5', 'txt', 'log', 'json', 'jsonl',
    'yaml', 'yml', 'toml', 'ini', 'cfg', 'csv', 'md', 'html', 'xml', 'py', 'pyd', 'pyc', 'js', 'mjs', 'ts', 'cu',
    'cuh', 'dll', 'so', 'dylib', 'exe', 'msi', 'sh', 'ps1', 'bat', 'cmd', 'whl', 'zip', 'tgz', 'gz', 'tar', 'xz',
    '7z', 'part', 'tmp', 'bak', 'dmg', 'appimage',
)
# A shared library may carry its version (libcudart.so.12). A type in mixed case ("Clip.Mp4") is no file type: on
# Linux a folder name may hold a colon ("Clip.Mp4: Jonq"), so the words after it would be a name.
AFTER_FILE_NAME = re.compile(r'\.(?:%s)(?=[\s:,;)\]])' % '|'.join(
    FILE_TYPES + tuple(name.upper() for name in FILE_TYPES) + (r'so(?:\.\d+)+', r'SO(?:\.\d+)+')))
# The web report (web/error_panel.js WORDS_AFTER_FILE_POSIX) does not give back words after a colon on a Linux path,
# where a folder name may hold one; this summary does ("libcudart.so.12: cannot open ..."): its baseline always kept
# them and the web report's always removed them, so neither side leaves more than it did before.
# The words after a file name stay only when punctuation starts them (": denied", ", retry"). "x.mp4 copied" and
# "x.txt (it was moved)." go whole with the path, like a folder named "movie.part two" or "movie.part (Jonq parts).".
WORDS_AFTER_FILE = re.compile(r'[:,;)\]]')
# A Windows error code that ends a path's line ("...: Access is denied. (os error 5)"): the code stays, the system's
# words before it go with the path. web/error_panel.js reads paths the same way.
WINDOWS_CODE_AT_END = re.compile(r'(\((?:os error|WinError) \d+\)|\[WinError \d+\])\s*$', re.IGNORECASE)
TOKEN = re.compile(r'\b[A-Za-z0-9_\-]{32,}\b')
# A quality level as the acceleration page's code (accel_code), which is longer than a token may be.
LEVEL_CODE = re.compile(r'\bFV(?:-[0-9A-HJKMNP-TV-Z]{4})+(?:-[0-9A-HJKMNP-TV-Z]{1,3})?(?![A-Za-z0-9_-])')
HARDWARE_KEYS = ('gpu_name', 'vram_total', 'ram_total', 'system', 'architecture', 'driver_version',
                 'torch_version', 'cuda_version')

# Free physical RAM and commit headroom stay apart: a refusal text is cut
# short, and the two numbers say which of them left too little.
MEMORY_KEYS = ('physical_available_bytes', 'commit_available_bytes', 'available_bytes', 'total_bytes')


# A compiler's line (and column) right after a file name on a Windows drive or share path ("x.cu(42): warning ...",
# MSVC and nvcc): a Windows folder name holds no colon, so what follows is the reason, whatever the file type.
# web/error_panel.js COMPILER_LINE reads it the same way.
COMPILER_LINE = re.compile(r'\.[A-Za-z0-9]{1,12}(?=\(\d+(?:,\d+)?\):)')
WINDOWS_PLACE = re.compile(r'(?i:file:(?://[^/\s"\'<>]*)?/*)?(?:[A-Za-z]:[\\/]|\\\\)')


def _place(match):
    value = match.group(0)
    code = WINDOWS_CODE_AT_END.search(value)
    if code:
        return '<path> ' + code.group(1)
    last = re.split(r'[\\/]', value)[-1]
    # A user's own folder (under Users, /home, /var/home, a profiles share ...) goes as a whole: its name
    # may hold a dot and a space ("J.R Smith").
    line = None if ends_at_user_folder(value) or not WINDOWS_PLACE.match(value) else COMPILER_LINE.search(last)
    if line:
        return '<path>' + last[line.end():]
    name = None if ends_at_user_folder(value) else AFTER_FILE_NAME.search(last)
    words = last[name.end():] if name else ''
    return '<path>' + (words if WORDS_AFTER_FILE.match(words) else file_reason(value))


# The pinned model lists FreeVideo ships. Their file names are public, and a report must say which one failed;
# some are long enough for TOKEN ("minimax_h3_latent_upscaler_3d_conv_v1_fp16.safetensors").
MODEL_MANIFESTS = ('dependencies.json', 'model_files.json', 'model_repos.json', 'prepared_models.json', 'fast_pack.json', 'video_parts/magi-2.json',
                   'image_gen/image_models.json')


@lru_cache(maxsize=1)
def _model_file_names():
    """A pattern for the pinned model file names TOKEN would take, each as a whole name; None when there are none."""
    names = set()
    def walk(value):
        if isinstance(value, dict):
            for key, item in value.items():
                if isinstance(item, str) and (key == 'file' or key.endswith('_file')):
                    names.add(Path(item).name)
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    for name in MODEL_MANIFESTS:
        try:
            walk(json.loads((Path(__file__).parent / name).read_text(encoding='utf-8')))
        except (OSError, ValueError):
            continue
    names = sorted((name for name in names if TOKEN.search(name)), key=len, reverse=True)
    if not names:
        return None
    return re.compile(r'(?<![A-Za-z0-9_.\-])(?:' + '|'.join(map(re.escape, names)) + r')(?![A-Za-z0-9_\-])')


def _tokens_removed(value):
    """TOKEN as it always was; only a pinned model file name, word for word, is held aside and put back."""
    pattern = _model_file_names()
    if '\0' in value:
        return TOKEN.sub('<token>', value)
    held = []
    def hold(match):
        held.append(match.group(0))
        return '\0%d\0' % (len(held) - 1)
    if LEVEL_CODE.search(value):
        # One that also says a name, or where a piece came from, goes whatever its length is.
        from .accel_report import public_code
        value = LEVEL_CODE.sub(lambda match: {True: lambda: hold(match), False: lambda: '<token>', None: lambda: match.group(0)}[public_code(match.group(0))](), value)
    value = TOKEN.sub('<token>', pattern.sub(hold, value) if pattern else value)
    return re.sub(r'\0(\d+)\0', lambda match: held[int(match.group(1))], value)


def scrub(value):
    value = AUTHORIZATION.sub(r'\1\2\3<redacted>', str(value))
    # One pass, so a path inside a kept address ("/-/binary/...") is not taken for a local one.
    value = sub_addresses(URL, site, value, other=PATH, other_replacement=_place)
    return _tokens_removed(EMAIL.sub('<email>', value))


def summary(report, machine=None, engine_exit=None, latest=False, unmatched=False, own=False, acceleration='', not_responding=()):
    """The diagnostic summary: the same redacted fields the report form uses, no prompt or picture.

    report is the parsed diagnostic report of the latest generation (or None);
    machine is the installation's machine record (or None);
    engine_exit is why the ComfyUI before this one stopped (engine_exit.public: numbers and fixed words), or None.
    latest says report was not asked for by name: it is whatever ran last, not necessarily what failed.
    unmatched says a failure was asked about and no generation record is its own; own, that nothing failed: it is
    about one finished generation (how long it took).
    acceleration is what the quality levels are now and what is missing for them, in one line (accel_report.line), or ''.
    not_responding: the times FreeVideo did not answer not long ago (loop_stall.recent: numbers and function names).
    """
    out = {}
    analysis = report.get('analysis') if isinstance(report, dict) else None
    if latest and isinstance(analysis, dict):
        # First, so an address cut to length keeps it.
        out['summary_of'] = 'latest generation, not necessarily the failed task'
    if unmatched:
        out['generation_record'] = 'no report of this generation' if own else 'none matching this failure'
    if isinstance(engine_exit, dict) and engine_exit:
        out['engine_exit'] = engine_exit
    if not_responding:
        out['not_responding'] = list(not_responding)
    hardware = {}
    if isinstance(machine, dict) and isinstance(machine.get('hardware'), dict):
        hardware.update({k: v for k, v in machine['hardware'].items() if k in HARDWARE_KEYS})
    if isinstance(analysis, dict):
        if isinstance(analysis.get('hardware'), dict):
            hardware.update({k: v for k, v in analysis['hardware'].items() if k in HARDWARE_KEYS})
        for key in ('version', 'status', 'request_seconds', 'choice', 'installation', 'geometry', 'config', 'stages', 'budgets', 'accel'):
            if key in analysis:
                out[key] = analysis[key]
        planning = analysis.get('resource_planning')
        memory = planning[-1].get('system_memory') if isinstance(planning, list) and planning and isinstance(planning[-1], dict) else None
        if isinstance(memory, dict):
            memory = {k: memory[k] for k in MEMORY_KEYS if type(memory.get(k)) is int}
            own = planning[-1].get('own_memory')
            if isinstance(own, dict):
                memory.update({k: own[k] for k in OWN_MEMORY_KEYS if type(own.get(k)) is int})
            if memory:
                out['memory'] = memory
        errors = analysis.get('errors')
        if isinstance(errors, list):
            out['errors'] = [scrub(e)[:300] for e in errors[:3]]
    if hardware:
        out['hardware'] = hardware
    if acceleration:
        out['acceleration'] = acceleration
    # Bound the whole summary; drop the largest optional parts first. Of the times it did not answer the last says most.
    if len(json.dumps(out, separators=(',', ':'), ensure_ascii=False)) > MAX_DIAGNOSTICS and len(not_responding) > 1:
        out['not_responding'] = out['not_responding'][:1]
    for key in ('stages', 'config', 'errors', 'budgets', 'geometry', 'acceleration', 'accel', 'memory'):
        if len(json.dumps(out, separators=(',', ':'), ensure_ascii=False)) <= MAX_DIAGNOSTICS:
            break
        out.pop(key, None)
    return out


def setup_hardware(machine):
    """The hardware the setup run recorded for this machine's device, or {}.

    machine.json carries only the device identity; the totals are in the plan of
    the setup run it names, the same place the progress forecast reads them from.
    """
    try:
        from pathlib import Path
        from .effort_forecast import same_device
        device = machine.get('device_identity') if machine.get('device_backend') == 'mps' else machine.get('gpu_uuid')
        with (Path(machine['setup_run']) / 'plan.json').open('rb') as stream:
            raw = stream.read(1024 * 1024 + 1)
        found = json.loads(raw).get('inventory', {}).get('hardware', {}) if len(raw) <= 1024 * 1024 else {}
        return found if isinstance(found, dict) and same_device(found, device) else {}
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return {}


def collect(report_id=None, failure=False, own=False):
    """The diagnostic summary for the latest generation, or for this machine alone before any.

    failure: the report is about something that failed, so only the generation named by report_id is its own; without
    one, no other generation stands in for it. own: the same for one that did not fail (the Generation speed page, a card's own report).
    """
    report = machine = None
    latest = unmatched = False
    try:
        from .comfy_progress import REPORTS
        with REPORTS.lock:
            named = report_id in REPORTS.runs
            unmatched = (failure or own) and not named
            latest = not failure and not own and not named
            token = report_id if named else next(reversed(REPORTS.runs), None) if latest else None
        if token:
            report = json.loads(REPORTS.snapshot(token))
    except (KeyError, OSError, RuntimeError, ValueError, TypeError):
        report = None
    try:
        from .comfy_bridge import installation
        machine = installation()[1]
        if not isinstance(machine.get('hardware'), dict):
            machine = dict(machine, hardware=setup_hardware(machine))
    except Exception:  # Setup problems must not stop a suggestion from being sent.
        machine = None
    stopped = None
    try:
        # A failure card's message cannot say why the engine stopped while it is gone; once it answers again, a
        # suggestion carries the stop of this launcher run, as a diagnostic report does. An earlier run's is left out.
        from .comfy_bridge import installation_root
        from .engine_exit import current, public
        stopped = public(current(installation_root()))
    except Exception:
        stopped = None
    acceleration = ''
    try:
        from .accel_report import line
        from .comfy_bridge import installation_root
        acceleration = line(installation_root())
    except Exception:   # it is read beside the report, and never instead of it
        pass
    stalls = []
    try:
        from .comfy_bridge import installation_root
        from .loop_stall import recent
        stalls = recent(installation_root())
    except Exception:   # as above
        pass
    # Named, but its record could not be read: the report has no generation of its own either.
    return summary(report, machine, stopped, latest, unmatched or (failure or own) and report is None, own, acceleration, stalls)
