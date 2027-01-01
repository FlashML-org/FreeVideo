"""The launcher's "Report a problem" page: the installation/launcher form with the failure already in it.

Only the sentence the failure card shows travels. It has gone through the launcher's redaction already;
paths and long tokens are removed once more here, and the end of a long log gives way to fit the address.
"""
import re
from urllib.parse import urlencode

from .feedback import scrub
from .long_paths import io_path

ISSUE_FORM = 'https://github.com/FlashML-org/FreeVideo/issues/new'
# GitHub refuses very long addresses.
MAX_ADDRESS = 7000
MAX_PROBLEM = 600
MAX_REPORT = 2500
# The update failure card: the report page carries the last lines of the per-source failure log.
UPDATE_TITLES = ('Update', '更新')
# Ten: a finished download also writes a line (launcher_update.fetch), the failures before it stay in view.
UPDATE_SOURCE_LINES = 10
UPDATE_SOURCE_LINE_CHARS = 240
# IPv4 first (so ::ffff:192.0.2.1 leaves no part of the address), then IPv6 in the full form (four groups or more,
# so a time such as 23:00:00 stays) and in the compressed form (::).
_IPV4 = re.compile(r'\b\d{1,3}(?:\.\d{1,3}){3}\b')
_IPV6 = re.compile(r'(?<![\w:])(?:[0-9A-Fa-f]{1,4}:){3,7}[0-9A-Fa-f]{0,4}\b'
                   r'|(?<![\w:])[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{1,4})*::[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{1,4})*(?![\w:])')
# Below this many characters of error text the log lines give way first, oldest first.
MIN_REPORT_WITH_LOG = 500


# What a check's printed report says of each source file: a name and a checksum, which the redaction turns into <token>.
_CHECKSUM = re.compile(r'^\s*"[^"]*"\s*:\s*"(?:<token>|[0-9A-Fa-f]{32,})",?$')
_CHECKSUMS = re.compile(r'^\s*"\w*sha256\w*"\s*:\s*\{$')
# A line that says what went wrong, looked for in the part of a long text that has to give way.
_CAUSE = re.compile(r'(?:Error|Exception|Traceback|FAILED)\b|(?i:\b(?:failed|failure|missing|not found|denied|refused|cannot|could not|timed out|no space|killed)\b)'
                    r'|"(?:status|error)": "(?!complete"|ok"|")')


def _lines(error):
    lines = [line for line in scrub(error).splitlines() if line.strip()]
    kept = []
    for line in lines:
        if _CHECKSUM.match(line):
            continue
        # A table of checksums is empty now: its first line goes with its last.
        if kept and _CHECKSUMS.match(kept[-1]) and line.strip() in ('}', '},'):
            kept.pop()
            continue
        kept.append(line)
    return kept


def _shortened(report, limit):
    """The report in `limit` characters: its beginning and its end and, from what is left out between them, the lines that
    say what went wrong (the last of them first)."""
    if len(report) <= limit:
        return report
    third = limit // 3
    said, room = [], third
    for line in reversed(report[third:len(report) - third].splitlines()[1:-1]):
        line = line.strip()[:300]
        if not _CAUSE.search(line) or line in said:
            continue
        if len(line) >= room:
            break
        said.append(line)
        room -= len(line) + 1
    if not said:
        return report[:third] + '\n...\n' + report[-(limit - third - 5):]
    return report[:third] + '\n...\n' + '\n'.join(reversed(said)) + '\n...\n' + report[-(third - 10):]


def product_version(fallback=None):
    """The 0.4.x release of this launcher; the fallback (the build number) only when no release says."""
    try:
        from pathlib import Path
        from .release_notes import installed_details
        return installed_details(Path(__file__).parent, fallback).get('product_version') or fallback
    except Exception:
        return fallback


def machine_hardware(engine):
    """The hardware record of the installation at engine (machine.json), or {} when it is not readable."""
    try:
        import json
        from pathlib import Path
        from .long_paths import io_path
        hardware = json.loads(io_path(Path(engine) / 'machine.json').read_text(encoding='utf-8'))['hardware']
        return hardware if isinstance(hardware, dict) else {}
    except Exception:
        return {}


def environment_line(version=None, hardware=None):
    """One line about this computer: release, system, GPU, driver and memory. No paths, user names or build numbers.

    The system is named even before setup has recorded the hardware: the launcher runs on that computer.
    """
    import platform
    hardware = hardware if isinstance(hardware, dict) else {}

    def gib(key):
        value = hardware.get(key)
        return '%.1f GiB' % (value / 2**30) if type(value) is int and value > 0 else ''

    gpu = ', '.join(part for part in (str(hardware.get('gpu_name') or ''), gib('vram_total') + ' VRAM' if gib('vram_total') else '') if part)
    parts = ['FreeVideo ' + str(version).lstrip('v') if version else '', str(hardware.get('system') or platform.system() or ''), gpu,
             'driver ' + str(hardware['driver_version']) if hardware.get('driver_version') else '',
             gib('ram_total') + ' RAM' if gib('ram_total') else '']
    return scrub(' · '.join(part for part in parts if part))[:300]


def acceleration_line(engine):
    """The quality levels that are not as we made them and the downloads that did not end, in one line; '' without an installation
    or where there is no such page."""
    if not engine:
        return ''
    try:
        from .accel_report import line
        return scrub(line(engine))
    except Exception:
        return 'Acceleration: not available'


def adapter_line():
    """The display-adapter line the report ZIP carries: model names only, or that they could not be read."""
    try:
        from .display_adapters import adapters, report_line
        return scrub(report_line(adapters()))[:300]
    except Exception:
        return 'Display adapters: not available'


# Errors a CUDA device count helps to read; for any other error the report stays as it was.
GPU_ERROR = re.compile(r'CUDA|NVIDIA|\bGPU\b|nvidia-smi|graphics card|FreeVideo could not start', re.I)


def cuda_lines(error, read=False):
    """The CUDA device count line for an error about the GPU or the start of ComfyUI: [] for any other error.

    It says how many devices the driver showed this program and the CUDA_VISIBLE_DEVICES it was started with: the
    answer of the latest ComfyUI start when there is one. Without one, nothing is read unless `read` is true, and only
    a worker thread passes that: cuInit can take seconds on a driver that is not well, and the window must not wait.
    A machine without a CUDA driver library says so in the same line; a failed read says it could not read.
    """
    import os
    if not GPU_ERROR.search(str(error)) or 'CUDA devices:' in str(error):
        return []
    try:
        from . import cuda_inventory
        seen = cuda_inventory.LAST
        if seen is None:
            if not read:
                return []
            seen = (cuda_inventory.count_devices(timeout=5), os.environ.get('CUDA_VISIBLE_DEVICES'))
        return [scrub(cuda_inventory.report_line(*seen))[:300]]
    except Exception:
        return ['CUDA devices: not available']


def update_source_lines(root, count=UPDATE_SOURCE_LINES):
    """A heading and the last lines of the update-source failure log, redacted once more; [] when there is no readable line."""
    try:
        from .launcher_update import SOURCE_LOG
        path = io_path(root) / 'updates' / SOURCE_LOG
        if not path.is_file() or path.is_symlink():
            return []
        with open(path, 'rb') as handle:
            handle.seek(0, 2)
            handle.seek(max(0, handle.tell() - 16384))
            text = handle.read().decode('utf-8', errors='replace')
        lines = [' '.join(_IPV6.sub('<ip>', _IPV4.sub('<ip>', scrub(line))).split())[:UPDATE_SOURCE_LINE_CHARS]
                 for line in text.splitlines() if line.strip()]
        # A heading and a list: the report page strips each line, so the entries start with "- ", not with spaces.
        return ['Update sources:'] + ['- ' + line for line in lines[-count:]] if lines else []
    except Exception:
        return []


def update_report_lines(title):
    """The diagnostic lines for the report page of an update failure; [] for any other failure or when anything goes wrong."""
    try:
        if str(title).strip() not in UPDATE_TITLES:
            return []
        from .desktop_runtime import launcher_root
        return update_source_lines(launcher_root())
    except Exception:
        return []


def issue_url(error, version=None, title=None, zh=False, environment='', diagnostics=()):
    lines = _lines(error)
    # A successful download-tool check can open the text (its Sysnative "not found" is normal); the cause is not that line.
    from .failure_details import _without_ready_curl_diagnostics
    causes = _lines(_without_ready_curl_diagnostics(str(error))) or lines
    first = (causes[-1] if causes and causes[0].startswith('Traceback') else (causes[0] if causes else '')).strip()
    if re.match(r'(?:[\w.]+: )?Failed step: ', first) and len(causes) > 1 and not causes[1].startswith(('Retained step log', 'Full step output', '{')):
        first = first[:140] + '\n' + causes[1].strip()   # The step alone does not say why.
    place = '启动器' if zh else 'Launcher'
    problem = ('FreeVideo 启动器显示了一个错误。\n' if zh else 'The FreeVideo launcher showed an error.\n') + first[:300]
    report = '\n'.join(lines)
    # The environment line is for triage, so it stays English in either language and is kept whole;
    # only the error text gives way to fit the address.
    # The diagnostic lines (adapter model) come first and are kept whole, whatever the error is.
    notes = [scrub(line).strip() for line in diagnostics if str(line).strip()]

    def build(body):
        params = {'template': 'bug_launcher.yml', 'title': f'[{place}] ' + (' '.join(scrub(title).split())[:200] if title else place),
                  'problem': problem[:MAX_PROBLEM], 'report': body}
        if version:
            params['version'] = 'v' + str(version).lstrip('v')
        return ISSUE_FORM + '?' + urlencode(params)

    def attempt(lines, floor):
        head = '\n'.join(([('Environment: ' + scrub(environment).strip())] if str(environment).strip() else []) + lines)
        head += '\n\n' if head else ''

        def fit(limit):
            return head + _shortened(report, limit)

        limit = MAX_REPORT
        while len(build(fit(limit))) > MAX_ADDRESS and limit > floor:
            limit = int(limit * 0.8)
        return build(fit(limit))

    # The log lines (a heading, then "- " entries) are the first to give way: a long line, or one in Chinese, whose
    # address form is nine times as long, must not make the address too long for GitHub. Oldest entries go first.
    if 'Update sources:' in notes:
        heading = notes.index('Update sources:')
        count = 0
        while heading + 1 + count < len(notes) and notes[heading + 1 + count].startswith('- '):
            count += 1
        before, after = notes[:heading], notes[heading + 1 + count:]
        entries = notes[heading + 1:heading + 1 + count]
        for dropped in range(count + 1):
            kept = before + (['Update sources:'] + entries[dropped:] if dropped < count else []) + after
            url = attempt(kept, MIN_REPORT_WITH_LOG)
            if len(url) <= MAX_ADDRESS:
                return url
        notes = before + after
    return attempt(notes, 50)
