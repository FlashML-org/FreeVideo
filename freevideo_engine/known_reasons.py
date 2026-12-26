"""What stopped a download, and the one place outside the page that puts an unforeseen error's name into a sentence.

Used by the launcher window too: only the standard library and light modules may be imported here.
"""
import re

# The reasons image_pack_error_code gives that the pages have words for. Any other end stays 'download_failed'.
DOWNLOAD_REASONS = ('disk_space', 'disk_failed', 'disk_away', 'write_failed', 'offline', 'integrity_failed')
# curl could not find or reach a host (image_pack.OFFLINE_TRANSFER_REASONS), as a transfer's rows also call it.
OFFLINE = ('curl-5', 'curl-6', 'curl-7', 'dns', 'connect')
NAME = r'(?:[A-Z][A-Za-z0-9_]{0,60}(?: \d{1,10})?|exit code -?\d{1,10})'     # app/src/core/errorName.ts reads the same


def _chain(error):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)


def _transfer(error):
    """What every source of a network.DownloadError answered, in one word, or None."""
    rows = [str(row.get('reason') or '') for row in getattr(error, 'attempts', None) or ()]
    classes = [str(row.get('error_class') or '') for row in getattr(error, 'package_attempts', None) or ()]
    if getattr(error, 'integrity', False):
        return 'integrity_failed'
    if 'disk-full' in classes:
        return 'disk_space'
    if 'curl-23' in rows or 'write' in classes:
        return 'write_failed'
    if rows and all(row in OFFLINE for row in rows) or not rows and classes and all(row in OFFLINE for row in classes):
        return 'offline'
    return None


def stopped_writing(error):
    """Whether curl stopped because it could not write the file (its exit 23), whatever kept it from writing."""
    return any(_transfer(item) == 'write_failed' for item in _chain(error))


def written(error, path, size):
    """`error`, or what the system answers to a write of FreeVideo's own where curl could not write (its exit 23 names
    no cause): a full disk, a folder without permission, a file in use. `error` as it is when that write works."""
    if _transfer(error) != 'write_failed':
        return error
    from .image_gen.image_pack import _download_write_failure
    failure = _download_write_failure(path, size, error)[0]
    if failure.reason == 'disk_space':
        return failure
    answer = failure.__cause__
    if answer is error:
        return error
    # The system's answer is the cause to name (error_name follows causes to the last); curl's stays with it in the log.
    answer.__cause__, answer.__context__, answer.__suppress_context__ = None, error, False
    return failure


def download_reason(error):
    """One of DOWNLOAD_REASONS, or 'download_failed' when nothing says why."""
    import socket
    from urllib.error import HTTPError, URLError
    from .disk_space import ran_out
    from .failure_details import image_pack_error_code
    if str(error) == 'disk_space' or ran_out(error):
        return 'disk_space'
    code = image_pack_error_code(error)
    if code in DOWNLOAD_REASONS:
        return code
    for item in _chain(error):
        found = _transfer(item)
        if found and found != 'write_failed':      # curl's exit 23 alone names no cause: see written
            return found
        if isinstance(item, socket.gaierror) or isinstance(item, URLError) and not isinstance(item, HTTPError) \
                and isinstance(item.reason, (OSError, TimeoutError)):
            return 'offline'
    return 'download_failed'


def exception_name(error):
    """The name to send beside a reason nobody foresaw ('PermissionError 13'); None for an error of our own making,
    whose class says nothing to anyone."""
    from .failure_details import error_name
    name = error_name(error)
    system = next((item for item in _chain(error) if isinstance(item, OSError)
                   and (item.errno is not None or getattr(item, 'winerror', None))), None)
    if system is not None:          # what the system answered says more than what was made of it
        return shown(_system_name(system))
    if name == 'DownloadError':     # curl's own number says more than the class
        while error.__cause__ is not None:
            error = error.__cause__
        code = next((row['reason'] for row in reversed(getattr(error, 'attempts', None) or ())
                     if re.fullmatch(r'curl-\d+', str(row.get('reason')))), None)
        return 'exit code ' + code[5:] if code else None
    return shown(name)


def _system_name(error):
    winerror = getattr(error, 'winerror', None)
    return 'WinError %d' % winerror if type(winerror) is int else '%s %d' % (type(error).__name__, error.errno)


def file_answer(error):
    """{reason?, exception?} for an answer about files: disk_space.file_reason's word where the system named the cause (it
    calls everything else a folder that cannot be written), and the error's name."""
    import errno
    from .disk_space import file_reason, ran_out
    system = next((item for item in _chain(error) if isinstance(item, OSError)), None)
    known = ran_out(error) or system is not None and (
        getattr(system, 'winerror', None) in (5, 19, 32, 33) or getattr(system, 'winerror', None) is None
        and system.errno in (errno.EACCES, errno.EPERM, errno.EROFS, errno.EBUSY, getattr(errno, 'ETXTBSY', errno.EBUSY)))
    answer = dict(reason=file_reason(error, write=True)) if known else {}
    name = exception_name(error)
    return dict(answer, exception=name) if name else answer


# Classes FreeVideo raises only to carry a reason: their name says nothing to anyone.
OURS = ('PackError', 'AddError', 'DownloadError', 'UpdateUnavailable', 'VersionSwitchFailed', 'JobError', 'ModelError', 'MusicError', 'MusicFailed', 'StemsError')


def shown(name):
    """`name` where it can stand in a sentence, else None."""
    return name if isinstance(name, str) and re.fullmatch(NAME, name) and name not in OURS else None


def row_exception(store, row_id):
    """The name of the error that ended a row of the model table (model_store.Provider.failed keeps it beside the row)."""
    import errno
    kept = (store.read().get('rows') or {}).get(row_id) or {}
    if kept.get('state') != 'failed':
        return None
    more = kept.get('more') or {}
    write = more.get('write') or {}         # failure_details.image_pack_write_details: what the system answered
    if type(write.get('winerror')) is int:
        return 'WinError %d' % write['winerror']
    number = getattr(errno, str(write.get('errno')), None)
    if type(number) is int:
        return '%s %d' % ('PermissionError' if number in (errno.EACCES, errno.EPERM) else 'OSError', number)
    return shown(more.get('error'))


def with_error_name(text, name, *, zh=False):
    """`text` with the name before the end of its first sentence, as the page writes it (app/src/core/errorName.ts):
    in Chinese before "，请", as the name belongs to what failed. The text as it is without a name."""
    if not isinstance(name, str) or not re.fullmatch(NAME, name):
        return text
    end = re.search(r'，[请請]|[。！？]' if zh else r'[。！？؟।]|[.!?](?=\s|$)', text)
    at = end.start() if end else len(text)
    before, after = ('（', '）') if zh or text[at:at + 1] in ('。', '！', '？') else (' (', ')')
    return text[:at] + before + name + after + text[at:]
