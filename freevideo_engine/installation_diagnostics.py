"""Collect the current installation's evidence into a local, redacted report."""
import json
import re
from pathlib import Path

from .long_paths import io_path, resolved, plain_data, plain_errors
from . import diagnostic_resources as d


@plain_errors
def _json(path, limit=2*1024*1024):
    with io_path(path).open('rb') as stream:
        raw = stream.read(limit+1)
    return plain_data(d.mapping(json.loads(raw))) if len(raw) <= limit else {}


def collect(root, since):
    """Never pick a different/old installation merely because it is the latest."""
    try:
        root = resolved(root)
        run = resolved(_json(root/'machine.json')['setup_run'])
        if run.parent != (root/'setup-runs').resolve() or (run/'plan.json').stat().st_mtime < since-1:
            return {}
        state = _json(run/'status.json')
        rows = []
        try:
            with (run/'ram.jsonl').open('rb') as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size-65536))
                lines = stream.read(65536).splitlines()
            if size > 65536:
                lines = lines[1:]
            for line in lines[-32:]:
                try:
                    rows.append(d.mapping(json.loads(line)))
                except (ValueError, UnicodeError):
                    pass
        except OSError:
            pass
        # What each download source returned, from structured network events:
        # Python and Git downloads in the setup run, and ComfyUI dependency
        # preparation in launcher/host-runs. The command output remains in the
        # local manual bundle.
        package_attempts, native_tls_sources, revocation_sources, reinstalls, foreign = [], [], [], [], []
        git_rewrite = False
        folders = [run]
        host_root = root / 'launcher' / 'host-runs'
        if host_root.is_dir():
            folders += sorted((path for path in host_root.iterdir() if path.is_dir()),
                              key=lambda path: path.name)[-3:]
        for folder in folders:
            try:
                if folder != run and folder.stat().st_mtime < since - 1:
                    continue
                package_attempts += source_failures(folder / 'network.jsonl')
                native_tls_sources += native_tls_fallbacks(folder / 'network.jsonl')
                revocation_sources += revocation_best_effort(folder / 'network.jsonl')
                reinstalls += python_reinstalls(folder / 'network.jsonl')
                foreign += foreign_checkouts(folder / 'network.jsonl')
                git_rewrite = git_rewrite or git_url_rewritten(folder / 'network.jsonl')
            except OSError:
                continue
        return plain_data(dict(state=state, samples=rows, package_attempts=package_attempts[-16:],
                               native_tls_fallback=list(dict.fromkeys(native_tls_sources))[-8:],
                               revocation_best_effort=list(dict.fromkeys(revocation_sources))[-8:],
                               python_reinstall=list(dict.fromkeys(reinstalls))[-4:],
                               foreign_checkout=[list(row) for row in dict.fromkeys(foreign)][-4:],
                               git_url_rewrite=git_rewrite))
    except (OSError, ValueError, KeyError, TypeError):
        return {}


# The steps that build or install SageAttention, as a report may name them.
SAGE_STEPS = ('portable-gcc', 'portable-gcc-check', 'sage2-toolchain-check', 'sage2-build', 'sage2-wheel-install',
              'sage2-windows-wheel-install')
SOURCE_KEYS = ('category', 'source', 'route', 'host', 'error_class', 'message', 'elapsed_seconds',
               'error_type', 'returncode', 'summary', 'proxy_from')


def source_failures(path):
    """The last failed download attempts in a network event log, one row per source and route tried."""
    with io_path(path).open('rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 256 * 1024))
        lines = stream.read(256 * 1024).splitlines()
    if size > 256 * 1024:
        lines = lines[1:]
    rows = []
    for line in lines:
        try:
            item = d.mapping(json.loads(line))
        except (ValueError, UnicodeError):
            continue
        if item.get('action') in ('package-failed', 'python-failed') or (
                item.get('category') == 'git' and item.get('action') == 'fallback' and 'error_class' in item):
            rows.append({key: item[key] for key in SOURCE_KEYS if key in item})
    return rows[-16:]


REINSTALL_KINDS = ('missing', 'silent', 'failed')


def python_reinstalls(path):
    """Why setup installed the isolated Python again (managed_python's kinds), from the network log; nothing else is read."""
    with io_path(path).open('rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 256 * 1024))
        lines = stream.read(256 * 1024).splitlines()
    kinds = []
    for line in lines:
        try:
            item = d.mapping(json.loads(line))
        except (ValueError, UnicodeError):
            continue
        if item.get('action') == 'python-reinstall' and item.get('reason') in REINSTALL_KINDS:
            kinds.append(item['reason'])
    return kinds


FOREIGN_KINDS = ('other-origin', 'worktree', 'sparse')  # network.FOREIGN_KINDS


def foreign_checkouts(path):
    """(folder, kind) for each dependency folder setup left alone because FreeVideo did not download it.

    Only the folder's own name (a short word) and the kind are read, never an address."""
    with io_path(path).open('rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 256 * 1024))
        lines = stream.read(256 * 1024).splitlines()
    rows = []
    for line in lines:
        try:
            item = d.mapping(json.loads(line))
        except (ValueError, UnicodeError):
            continue
        folder, kind = item.get('file'), item.get('reason')
        if (item.get('action') == 'foreign-checkout' and kind in FOREIGN_KINDS
                and isinstance(folder, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', folder)):
            rows.append((folder, kind))
    return rows


def git_url_rewritten(path):
    """Whether this computer's Git settings rewrote one of FreeVideo's Git addresses (network.clone); only that is read."""
    with io_path(path).open('rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 256 * 1024))
        lines = stream.read(256 * 1024).splitlines()
    for line in lines:
        try:
            if d.mapping(json.loads(line)).get('action') == 'git-url-rewrite':
                return True
        except (ValueError, UnicodeError):
            continue
    return False


def native_tls_fallbacks(path):
    """The names of the sources where setup retried a download with the system certificate store.

    Only the source name is read, and only as a short lowercase word: nothing else of the event is kept."""
    return _event_sources(path, lambda action: action.endswith('-system-certificates'))


def revocation_best_effort(path):
    """The names of the sources where Windows curl was retried without a certificate revocation answer, read as above."""
    return _event_sources(path, lambda action: action == 'revocation-best-effort')


def _event_sources(path, wanted):
    with io_path(path).open('rb') as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - 256 * 1024))
        lines = stream.read(256 * 1024).splitlines()
    if size > 256 * 1024:
        lines = lines[1:]
    names = []
    for line in lines:
        try:
            item = d.mapping(json.loads(line))
        except (ValueError, UnicodeError):
            continue
        action, source = item.get('action'), item.get('source')
        if (isinstance(action, str) and wanted(action)
                and isinstance(source, str) and re.fullmatch(r'[a-z0-9_.-]{1,40}', source)):
            names.append(source)
    return names


def _errors(rows):
    result = []
    for row in d.sequence(rows)[:16]:
        row = d.mapping(row)
        item = d.numbers(row, ('pid', 'parent_pid', 'winerror', 'errno'))
        if type(row.get('exited')) is bool:
            item['exited'] = row['exited']
        # Keep stable error codes separate from the redacted error details.
        item['function'] = ('ProcessVmCounters' if 'ProcessVmCounters' in str(row.get('error', ''))
                            else 'process_memory')
        result.append(item)
    return result


def resources(value):
    state = d.mapping(d.mapping(value).get('state'))
    memory = d.mapping(state.get('memory'))
    result = d.resources(dict(ram=memory))
    result['ram'].update(d.numbers(memory, ('monitor_unreadable_samples', 'monitor_recoveries',
                                           'monitor_consecutive_unreadable')))
    result['memory_read_errors'] = _errors(memory.get('process_tree_memory_errors'))
    samples = [d.mapping(row) for row in d.sequence(d.mapping(value).get('samples'))]
    # Preserve the failure endpoint plus a few preceding read failures.
    selected = [row for row in samples[:-1] if row.get('guard_bytes', row.get('pss_bytes')) is None][-7:]
    if samples:
        selected.append(samples[-1])
        result['ram_last'] = d.numbers(samples[-1], d.RAM_SAMPLE)
    result['ram_samples'] = []
    for row in selected:
        item = d.numbers(row, d.RAM_SAMPLE + ('elapsed_seconds', 'consecutive_unreadable'))
        item['sample_complete'] = row.get('guard_bytes', row.get('pss_bytes')) is not None
        item['unreadable_memory_pids'] = [pid for pid in d.sequence(row.get('unreadable_memory_pids'))[:16]
                                           if type(pid) is int and pid >= 0]
        item['memory_read_errors'] = _errors(row.get('memory_read_errors'))
        result['ram_samples'].append(item)
    return result


def enrich(result, value):
    """Summarize installation resources, stages and failures."""
    value = d.mapping(value)
    if not value:
        result['coverage']['installation_memory'] = False
        return result
    state = d.mapping(value.get('state'))
    result['worker_resources'] = resources(value)
    result['request_memory_peaks'] = {key: amount for key, amount in result['worker_resources']['ram'].items()
                                      if key.startswith('process_tree_peak_') and type(amount) in (int, float)}
    result['hardware_stage'] = 'installation_start'
    result['coverage']['installation_memory'] = bool(result['worker_resources']['ram'] or
                                                     result['worker_resources']['ram_samples'])
    result['coverage']['worker_memory'] = bool(result['worker_resources']['ram'])
    plan = d.mapping(state.get('plan'))
    estimate = d.mapping(plan.get('installation_resources') or plan.get('policy_estimate'))
    result['budgets'].update(d.numbers({'ram': estimate.get('ram_budget_bytes')}, ('ram',)))
    sage = d.mapping(state.get('sage'))         # there only when the optional SageAttention was left out
    for row in d.sequence(state.get('steps'))[-32:]:
        row = d.mapping(row)
        # Step labels are implementation-owned, but still use an explicit list.
        stage = row.get('label') if row.get('label') in (
            'models', 'prepare', 'kernels', 'storage', 'torch', 'packages', 'unified-packages',
            'encoder-packages', 'engine-packages', 'dependency-check', 'freeze') else 'installation'
        item = dict(stage=stage, **d.numbers(row, ('seconds',)))
        item['resources'] = d.resources(dict(ram=row.get('memory')))
        item['state'] = row.get('status') if row.get('status') in ('running', 'complete', 'failed') else 'unknown'
        result['stages'].append(item)
        if item['state'] == 'failed' and not (sage and row.get('log') == sage.get('log')):
            result['failure_stage'] = stage
    reason = str(state.get('resource_guard', ''))
    if 'RAM monitoring failed' in reason:
        result['errors'].append(dict(kind='memory_monitor_unavailable', phase=result.get('failure_stage', 'installation')))
    elif 'crossed its RAM budget' in reason:
        result['errors'].append(dict(kind='memory_pressure', phase=result.get('failure_stage', 'installation')))
    for row in d.sequence(value.get('package_attempts'))[-16:]:
        row = d.mapping(row)
        item = dict(kind='package_source_failure')
        for key in SOURCE_KEYS:
            if key in row and (key == 'returncode' or isinstance(row[key], (str, int, float, bool))):
                item[key] = row[key]
        result['errors'].append(item)
    # Only a fixed phrase and the source name: the certificate, its issuer and the machine stay out of the report.
    notes = [dict(note='native-tls fallback used', source=name)
             for name in d.sequence(value.get('native_tls_fallback'))[:8]
             if isinstance(name, str) and re.fullmatch(r'[a-z0-9_.-]{1,40}', name)]
    notes += [dict(note='revocation check best effort used', source=name)
              for name in d.sequence(value.get('revocation_best_effort'))[:8]
              if isinstance(name, str) and re.fullmatch(r'[a-z0-9_.-]{1,40}', name)]
    notes += [dict(note='isolated python installed again', reason=kind)
              for kind in d.sequence(value.get('python_reinstall'))[:4] if kind in REINSTALL_KINDS]
    notes += [dict(note='dependency folder not from FreeVideo', folder=row[0], reason=row[1])
              for row in d.sequence(value.get('foreign_checkout'))[:4]
              if isinstance(row, (list, tuple)) and len(row) == 2 and row[1] in FOREIGN_KINDS
              and isinstance(row[0], str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,40}', row[0])]
    if value.get('git_url_rewrite') is True:
        notes.append(dict(note="git addresses rewritten by this computer's settings"))
    if sage.get('installed') is False:
        notes.append(dict(note='SageAttention not installed', step=sage.get('step') if sage.get('step') in SAGE_STEPS else 'other'))
    if notes:
        result['notes'] = notes
    result['diagnostic_revision'] = 6
    return result


def write(root, since, report):
    """Retain complete structured evidence without changing installation status."""
    try:
        from .diagnostics import Redactor
        from .diagnostic_summary import summary_report
        from .monitoring import save
        root = Path(root)
        evidence = collect(root, since)
        from .download_notes import collect as downloads
        came = downloads(root, since=since - 1)
        payload = dict(report, schema_version=1, kind='installation', installation=evidence, **({'downloads': came} if came else {}))
        redactor = Redactor([(str(root), '<INSTALL>')])
        cleaned = json.loads(redactor.data(json.dumps(payload).encode('utf-8'), '.json'))
        cleaned['analysis'] = enrich(summary_report(cleaned), cleaned['installation'])
        cleaned['analysis']['kind'] = 'installation'
        target = root / 'launcher' / 'installation.debug.json'
        save(target, cleaned)
        return target
    except Exception:
        return None
