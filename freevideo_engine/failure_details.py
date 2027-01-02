"""Readable, copyable failures for interactive callers. No GPU imports."""
import json
import errno
from pathlib import Path
import os
import re
import sys
import zipfile

from .long_paths import io_path, plain_text
from .paths import INSTALL_UNREADABLE
from .locking import ENGINE_BUSY, OWN_HOLDER, OWN_TASKS
from .diagnostics import Redactor
from .i18n import fill
from .tiers import STEP_CACHES, TIERS, on_mac, table_level
from .two_pass import SCALES


STEP_OUTPUT = '\n\nFull step output:\n'
QUALITY_LEVELS = (('Light', '轻量'), ('Medium', '标准'), ('High', '精细'), ('Max', '极致'))  # tiers.TIERS order
# Marks a fastest mode failure. web/error_panel.js shows its card when no more specific one applies.
FAST_MODE_FAILED = 'FAST_MODE_FAILED: The fastest mode could not run.'
ENGINE_BUSY_TITLE = ('FreeVideo is busy with another task', 'FreeVideo 正在处理另一个任务')
ENGINE_BUSY_DETAIL = (
    'Try again when it finishes. If nothing else is running, close duplicate FreeVideo instances, then try again.',
    '请在它完成后重试。若没有其他任务在进行，请关闭重复运行的 FreeVideo 后重试。',
)
# What a task of this FreeVideo that holds the lock is doing (locking.OWN_TASKS; web/busy_tasks.js has the same words).
OWN_TASK_WORDS = dict(picture=('making an image', '生成图片'), prompt=('rewriting a prompt', '增强提示词'),
                      music=('making music', '制作配乐'), stems=('separating tracks', '分离音轨'),
                      dubbing=('dubbing', '配音'), preload=('preloading the video model', '预加载视频模型'),
                      compile=('preparing GPU acceleration', '准备显卡加速'),
                      setup=('installing, updating or repairing', '安装、更新或修复'))
OWN_BUSY_DETAIL = ('FreeVideo is {task}. Try again when it finishes.', 'FreeVideo 正在{task}，请在完成后重试。')


# These show beside keys of different names (the page's Retry; the launcher's Resume, Repair or Retry installation), so no
# sentence that both places show names a key. Each says what to do by itself: the page adds nothing after it.
IMAGE_PACK_FAILURES = {
    'disk_space': ('Not enough disk space to install the image model. Free up some space, then try again.', '磁盘空间不足，无法安装图像模型。请空出空间后重试。'),
    'offline': ('The network is unavailable; the image model could not be downloaded. Check the network connection, then try again.', '网络不通，无法下载图像模型。请检查网络连接后重试。'),
    'source_failed': ('The image model could not be downloaded completely. The part already downloaded is kept. Check the network connection, then try again.',
                      '图像模型未能下载完成，已下载的部分会保留。请检查网络连接后重试。'),
    'disk_failed': ('The disk that holds the models reported an error, so the download stopped. Check that the disk is connected, or keep the models on another disk, then try again.',
                    '存放模型的磁盘读写出错，下载已停下。请检查磁盘是否接好，或换一个磁盘存放模型，然后重试。'),
    'disk_away': ('The disk or network location that holds the models cannot be reached, so the download stopped. Connect it, then try again. The part already downloaded is kept.',
                  '找不到存放模型的磁盘或网络位置，下载已停下。请接好后重试，已下载的部分会保留。'),
    'integrity_failed': ('The image model files are incomplete or damaged. Repair them in the launcher.', '图像模型文件不完整或已损坏，请在启动器里修复。'),
    'write_failed': ('The image model files are in use or cannot be written or deleted. Close programs that may be using them (for example an antivirus scan), check that the model folder can be written to, then try again.',
                     '图像模型文件被占用，或无法写入／删除。请关闭可能正在使用它们的程序（例如杀毒软件扫描），确认模型文件夹可以写入，然后重试。'),
    'invalid_catalog': ('The image model package version is incompatible; update FreeVideo and try again.', '图像模型包版本不匹配，请更新 FreeVideo 后重试。'),
    'busy': ('Another task is using the image model package; try again when it finishes.', '图像模型包被其他任务占用，完成后再试。'),
    'busy_engine': ('FreeVideo is busy with a task or keeping the image model ready, so the image model cannot be repaired or removed now. Wait for it to finish, or close FreeVideo, then try again.', 'FreeVideo 正在执行任务或保持图像模型就绪，暂时无法修复或删除图像模型。请等待其结束，或关闭 FreeVideo 后再试。'),
    'busy_setup': ('FreeVideo is being installed, updated or cleaned up; try again when it finishes.', 'FreeVideo 正在安装、更新或清理，完成后再试。'),
    'busy_video': ('A video is using the graphics card; try again when it finishes.', '视频正在使用显卡，完成后再试。'),
    'needs_repair': ('The image model files are incomplete or damaged; repair them in the launcher.', '图像模型文件不完整或已损坏，请在启动器里修复。'),
    # The text is built in image_pack_failure from model_repair's sentence; this row only makes the code known.
    'shared_mismatch': ('The image model files are incomplete or damaged; repair them in the launcher.', '图像模型文件不完整或已损坏，请在启动器里修复。'),
    'changed': ('The image model files changed during the check; they were kept, so check again.', '图像模型文件在检查期间发生变化，已保留，请重新检查。'),
    'unsafe_path': ("The image model's download record could not be saved; try again.",
                    '图像模型的下载记录未能保存，请重试。'),
    'broken_link': ("The image model's files were not found; if they are on another drive, connect it and try again, otherwise they are downloaded again.",
                    '没有找到图像模型的文件；如果它存放在另一块硬盘上，请接上后重试，否则会重新下载。'),
    'models_away': ('The folder of the models was not found; if it is on another drive, connect it and try again.',
                    '没有找到存放模型的文件夹；如果它在另一块硬盘上，请接上后重试。'),
    'link_mismatch': ("The image model's files are damaged or the wrong version, and trying again downloads them while the original files are kept.",
                      '图像模型的文件已损坏或版本不对，重试时会重新下载，原来的文件会保留。'),
    'failed': ('The image model operation stopped because of an unexpected error. Send us the report and we\'ll tune FreeVideo for your device.',
               '图像模型操作因意外错误停止。把报告发给我们，我们会针对你的设备专门优化。'),
}


# The version whose files are gone: what happened is the card's title, what stays and what to do stand under it.
VERSION_INCOMPLETE = ('The files of {version} are incomplete, so FreeVideo cannot switch to it', '{version} 的文件不完整，无法切换到这个版本')
VERSION_INCOMPLETE_UNNAMED = ('The files of that version are incomplete, so FreeVideo cannot switch to it', '这个版本的文件不完整，无法切换过去')
VERSION_INCOMPLETE_NEXT = ('The current version is unchanged. To use that version, click "Download from the release page".',
                           '当前版本保持不变。如需使用那个版本，请点“去发布页手动下载”。')


def _busy_chain(error):
    """The exceptions of one failure, innermost last, without looping."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)


def image_pack_busy_lock(error):
    """Name, wait and holders of the lease a pack action was refused, else {}."""
    from .locking import busy_lock_details
    for item in _busy_chain(error):
        if getattr(item, 'busy_lock_path', None) is not None:
            return busy_lock_details(item)
    return {}


def _busy_reason(error):
    """Say what held the lease: an engine task (a generation, an idle image session, a background compile), a setup or cleanup, or another pack action."""
    for item in _busy_chain(error):
        path = getattr(item, 'busy_lock_path', None)
        if path is not None:
            if getattr(item, 'pack_lock_held', False):
                return 'busy'
            return {'engine.lock': 'busy_engine', 'setup.lock': 'busy_setup',
                    'host-setup.lock': 'busy_setup'}.get(Path(path).name, 'busy')
    return 'busy'


# Windows' numbers for a disk that reports errors (data error, device error, a damaged file system, a device that is gone) and
# for a place that cannot be reached (a network folder, a drive that is not ready). DISK_DROPS are the ones often over in a
# moment: a download tries again by itself first (image_pack._transfer). The others are not written to again and again.
# 64 and 121 are also what Windows says of an internet connection: only errors of files may be asked about here.
DISK_FAILED = (23, 433, 1117, 1167, 1392)
DISK_AWAY = (21, 53, 55, 59, 64, 67, 121)
DISK_DROPS = (55, 59, 64, 121, 433, 1167)


def disk_code(error):
    """'disk_failed' or 'disk_away' for an OSError that says so, else None."""
    number = getattr(error, 'winerror', None)
    if number in DISK_FAILED or error.errno == errno.EIO:
        return 'disk_failed'
    if number in DISK_AWAY:
        return 'disk_away'
    # A folder on a drive that is not there is only "not found": what says more is that the drive itself is missing.
    if isinstance(error, FileNotFoundError) and isinstance(error.filename, str):
        from .long_paths import plain
        drive = os.path.splitdrive(plain(error.filename))[0]
        if drive and not os.path.exists(drive + os.sep):
            return 'disk_away'
    return None


def image_pack_error_code(error):
    """Keep specific pack reasons and OS causes through wrapper exceptions."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        reason = getattr(error, 'reason', None)
        if reason == 'busy':
            return _busy_reason(error)
        if reason in IMAGE_PACK_FAILURES and reason != 'failed':
            return reason
        if isinstance(error, OSError):
            if error.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC)) or getattr(error, 'winerror', None) == 112:
                return 'disk_space'
            from . import windows_blocked
            disk = disk_code(error)
            if disk:
                return disk
            if (isinstance(error, PermissionError) or error.errno in (errno.EACCES, errno.EPERM, errno.EROFS, errno.EBUSY, errno.ETXTBSY)
                    or getattr(error, 'winerror', None) in (33, *windows_blocked.REASONS)
                    or windows_blocked.refuses_new(error)):
                return 'write_failed'
            if isinstance(error, BlockingIOError):
                return _busy_reason(error)
            if isinstance(error, (ConnectionError, TimeoutError)):
                return 'offline'
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    return 'failed'


# A file the video install shares differs from the tested version: the file and how it is renamed are on the launcher's
# confirmation page, so this says only what to do. It names no key: the picture page's is Retry, the launcher's is not.
SHARED_MISMATCH_ELSEWHERE = (
    'A model file needs to be downloaded again, and FreeVideo could not finish it. Please try again.',
    '一个模型文件需要重新下载，FreeVideo 未能完成。请重试。')
# A portable (offline package) installation has no Repair in its launcher.
SHARED_MISMATCH_PORTABLE = (
    'A model file differs from the tested version and was left unchanged. '
    'Extract the package again into a new folder and start FreeVideo from there.',
    '一个模型文件与测试过的版本不同，这次没有改动它。请把整合包重新解压到新文件夹，再从那里启动 FreeVideo。')


def _portable_installation():
    """Installed from an offline package (the launcher has no Repair there); the same test as bootstrap's."""
    try:
        from .paths import data_root
        return (data_root().parent / 'portable.json').is_file()
    except OSError:
        return False


def shared_mismatch_text(*, zh=False, portable=None):
    """The sentence for a differing shared file on the picture page."""
    if portable is None:
        portable = _portable_installation()
    return (SHARED_MISMATCH_PORTABLE if portable else SHARED_MISMATCH_ELSEWHERE)[bool(zh)]


# A write that failed (write_failed), by the step it failed in (image_pack._step).
IMAGE_PACK_WRITE_STEPS = {
    'folder': ('FreeVideo could not write to the image model folder', 'FreeVideo 未能写入图像模型文件夹'),
    'check': ('FreeVideo could not read or record an image model file while checking it', 'FreeVideo 检查图像模型文件时未能读取或记录该文件'),
    'download': ('The image model download could not be saved', '图像模型的下载内容未能保存'),
    'replace': ('The old model file could not be renamed, so the new file could not be put in place', '旧模型文件未能改名，新文件因此未能放入'),
    'record': ('FreeVideo could not save a record file', 'FreeVideo 未能保存记录文件'),
    'remove': ('An image model file could not be deleted', '一个图像模型文件未能删除'),
    None: ('An image model file could not be written', '一个图像模型文件未能写入'),
}
# What the system answered, in words of our own: the system's text is in its own language.
IMAGE_PACK_WRITE_ANSWERS = {
    'denied': ('access denied', '拒绝访问'),
    'permission': ('permission denied', '权限不足'),
    'read-only': ('the disk is read-only', '磁盘为只读'),
    'in-use': ('the file is in use by another program', '文件被其他程序占用'),
    'threat': ('security software reported the file as a threat', '安全软件将文件报为威胁'),
    'policy': ('a policy on this computer does not allow it', '这台电脑上的策略不允许'),
    'smart-app-control': ('Smart App Control in Windows stopped it', 'Windows 的“智能应用控制”阻止了写入'),
}
IMAGE_PACK_WRITE_ERRNOS = {'EACCES': 'permission', 'EPERM': 'permission', 'EROFS': 'read-only', 'EBUSY': 'in-use', 'ETXTBSY': 'in-use'}
# The next step by what the system answered; the Windows reasons are windows_blocked's ('permission' is the errno of
# Linux and macOS, where no security software is the usual cause).
IMAGE_PACK_WRITE_NEXT = {
    'denied': ('Check that this account can write to the model folder, or allow the FreeVideo install location in the security software '
               '(for Windows Security: Virus & threat protection → Manage ransomware protection → Controlled folder access), then try again.',
               '请确认当前账户可以写入模型文件夹，或在安全软件中允许 FreeVideo 的安装位置（Windows 安全中心：病毒和威胁防护 → '
               '管理勒索软件防护 → 受控文件夹访问），然后重试。'),
    'permission': ('Check that this account can write to the model folder (its owner and permissions), then try again.',
                   '请确认当前账户可以写入模型文件夹（检查文件夹的所有者和权限）后重试。'),
    'read-only': ('Make the disk or folder writable, or connect it again if it is a removable or network drive, then try again.',
                  '请把磁盘或文件夹改为可写入；如果是移动硬盘或网络盘，请重新连接后重试。'),
    'in-use': ('Close the programs that may be using it (for example an antivirus scan), or restart the computer, then try again.',
               '请关闭可能正在使用它的程序（例如杀毒软件扫描），或重新启动电脑，然后重试。'),
    'threat': ('Allow the file in the security software (for Windows Security: Virus & threat protection → Protection history, '
               'select the entry and allow it) and add the FreeVideo install location to the exclusions, then try again.',
               '请在安全软件中允许这个文件（Windows 安全中心：病毒和威胁防护 → 保护历史记录，选中这条记录后允许），'
               '并把 FreeVideo 的安装位置加入排除项，然后重试。'),
    'policy': ('Ask the administrator of this computer to allow the FreeVideo install location, then try again.',
               '请联系这台电脑的管理员允许 FreeVideo 的安装位置，然后重试。'),
    'smart-app-control': ('Smart App Control cannot make an exception for one program, so this can continue only if it is turned off. '
                          'Turning it off lowers Windows\' protection against unknown programs, and on some versions it can be turned on again '
                          'only by resetting Windows. To turn it off, search Windows for "Smart App Control" and open its settings, then try again.',
                          '智能应用控制不能为单个程序设置例外，关闭后才能继续。关闭会降低 Windows 对未知程序的防护，在部分版本上只有重置 Windows 才能重新打开。'
                          '如需关闭，请在 Windows 搜索中输入“智能应用控制”打开设置，然后重试。'),
    None: ('Check that the model folder can be written to, then try again.', '请确认模型文件夹可以写入，然后重试。'),
}
# FreeVideo's own check after curl 23 made a file it could not delete again (image_pack._write_answer).
# What is kept, where a retry continues from it.
IMAGE_PACK_WRITE_KEPT = {
    'download': ('The downloaded part is kept, and the download resumes from it when you try again.',
                 '已下载的部分会保留，重试时从中断处继续下载。'),
    'kept_new': ('The original file is unchanged and the new file is kept beside it, so trying again only renames it; '
                 'nothing is downloaded again.',
                 '原文件没有改动，新文件保留在旁边；重试时只需完成改名，无需重新下载。'),
}


def _write_chain(error):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)


def image_pack_write_details(error, folders=()):
    """What a write_failed carries for the card and the report line: the step (image_pack._step or the PackError's
    own), the file and what the system answered (errno name, Windows error, curl's exit). The file is named from the
    first of folders it lies in (fixed names only: image_gen/..., text_encoders/...), else with its folders removed as
    every report removes them. Nothing else of the error is kept."""
    step = path = curl = kept_new = check_left = None
    answer = None
    for item in _write_chain(error):
        details = getattr(item, 'details', None) or {}
        step = step or details.get('step') or getattr(item, 'pack_step', None)
        path = path or details.get('path')
        curl = curl or details.get('curl')
        kept_new = kept_new or details.get('kept_new')
        check_left = check_left or details.get('check_left')
        if answer is None and isinstance(item, OSError) and (item.errno is not None or getattr(item, 'winerror', None)):
            answer = item
    if answer is not None:
        path = path or answer.filename
    value = {}
    if step in IMAGE_PACK_WRITE_STEPS:
        value['step'] = step
    if path:
        value['file'] = _pack_file_name(str(path), folders)
    winerror = getattr(answer, 'winerror', None)
    if type(winerror) is int:
        value['winerror'] = winerror    # Windows' own code; the errno Python maps it to says less (5 and 32 are both EACCES)
    elif answer is not None and answer.errno in errno.errorcode:
        value['errno'] = errno.errorcode[answer.errno]
    if answer is not None:
        from . import windows_blocked
        if windows_blocked.refuses_new(answer):
            value['refused'] = True     # said as "not found", though the folder is there
    if type(curl) is int:
        value['curl'] = curl
    if kept_new:
        value['kept_new'] = True
    if check_left:
        value['check_left'] = _pack_file_name(str(check_left), folders)
    return value


def _pack_file_name(path, folders):
    from .long_paths import plain
    # monitoring.save writes <name>.<8 random characters>.tmp and renames it: the file it was saving is the one named.
    path = re.sub(r'\.[a-z0-9_]{8}\.tmp$', '', path)
    for folder in folders:
        try:
            inside = Path(plain(path)).relative_to(Path(plain(str(folder))))
        except (ValueError, TypeError, OSError):
            continue
        if inside.parts and '..' not in inside.parts:
            return inside.as_posix()
    return redacted_launcher_error(path)


def _write_answer_kind(write):
    from . import windows_blocked
    if write.get('winerror') in windows_blocked.REASONS:
        return windows_blocked.REASONS[write['winerror']]
    if write.get('refused') is True:
        return 'denied'
    return IMAGE_PACK_WRITE_ERRNOS.get(write.get('errno'))


def image_pack_write_known(write):
    """The system's answer names a cause with a next step of its own (access, a read-only disk, a file in use, the
    Windows reasons): the card then offers the report export only, not "Report a problem"."""
    return bool(write) and _write_answer_kind(write) is not None


def image_pack_write_text(write, *, zh=False):
    """The card for a write_failed that knows its step, file or answer; None leaves the general sentence."""
    if not write:
        return None
    language = 1 if zh else 0
    kind = _write_answer_kind(write)
    said = []
    # The card does not name the file (the report does): a person gets what happened and what to do.
    answer = []
    if kind:
        answer.append(IMAGE_PACK_WRITE_ANSWERS[kind][language])
    # The codes the system answered (errno name, Windows error, curl's exit) are not on the card: only the plain reason,
    # and no bracket at all when there is none; the codes go to the report (image_pack_report_line).
    if answer:
        said.append(('原因：' if zh else 'reason: ') + (('，' if zh else ', ').join(answer)))
    text = IMAGE_PACK_WRITE_STEPS[write.get('step')][language]
    if said:
        text += ('（%s）' % '；'.join(said)) if zh else ' (%s)' % '; '.join(said)
    text += '。' if zh else '.'
    kept = IMAGE_PACK_WRITE_KEPT['kept_new' if write.get('kept_new') else write.get('step')] \
        if write.get('kept_new') or write.get('step') in IMAGE_PACK_WRITE_KEPT else None
    parts = [text, IMAGE_PACK_WRITE_NEXT[kind][language]] + ([kept[language]] if kept else [])
    return ('' if zh else ' ').join(parts)


# An end nobody foresaw, by the step it came in (image_pack.Installer's `stage`). The error's name (KeyError, OSError 22) says
# nothing to the person: it stays in the state and the report.
IMAGE_PACK_UNEXPECTED = {
    'download': ('Downloading the image model stopped because of an unexpected error. Send us the report and we\'ll tune FreeVideo for your device.',
                 '下载图像模型时出现意外错误。把报告发给我们，我们会针对你的设备专门优化。'),
    'verify': ('Verifying the image model stopped because of an unexpected error. Send us the report and we\'ll tune FreeVideo for your device.',
               '校验图像模型时出现意外错误。把报告发给我们，我们会针对你的设备专门优化。'),
    'repair': ('Repairing the image model stopped because of an unexpected error. Send us the report and we\'ll tune FreeVideo for your device.',
               '修复图像模型时出现意外错误。把报告发给我们，我们会针对你的设备专门优化。'),
    'remove': ('Removing the image model stopped because of an unexpected error. Send us the report and we\'ll tune FreeVideo for your device.',
               '删除图像模型时出现意外错误。把报告发给我们，我们会针对你的设备专门优化。'),
    'check': ('Checking the image model stopped because of an unexpected error. Send us the report and we\'ll tune FreeVideo for your device.',
              '检查图像模型时出现意外错误。把报告发给我们，我们会针对你的设备专门优化。'),
    None: ('The image model operation stopped because of an unexpected error. Send us the report and we\'ll tune FreeVideo for your device.',
           '图像模型操作因意外错误停止。把报告发给我们，我们会针对你的设备专门优化。'),
}


def error_name(error):
    """An exception's name for the report: the class, or the system's answer with its number. One raised only to carry
    another (PackError('download_failed') from a missing folder) names that other."""
    seen = set()
    while error.__cause__ is not None and id(error) not in seen:
        seen.add(id(error))
        error = error.__cause__
    if type(getattr(error, 'winerror', None)) is int:
        return 'WinError %d' % error.winerror
    return type(error).__name__ + (' %d' % error.errno if isinstance(error, OSError) and type(error.errno) is int else '')


def image_pack_unexpected(code, stage, error):
    """(English, Chinese, name) of such an end, or None where the code has words of its own or nothing names the error."""
    if code in IMAGE_PACK_FAILURES and code != 'failed':
        return None
    name = error or (code if code != 'failed' else None)        # a code without words is the name itself
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.]{0,60}( \d{1,10})?', name):
        return None
    return (*(IMAGE_PACK_UNEXPECTED.get(stage) or IMAGE_PACK_UNEXPECTED[None]), name)


def image_pack_failure(code, *, zh=False, file=None, write=None, stage=None, error=None):
    if code == 'shared_mismatch':
        return dict(kind='image-pack', title=('图像模型操作未完成' if zh else 'Image model operation stopped'),
                    detail=shared_mismatch_text(zh=zh), action='')
    detail = image_pack_write_text(write, zh=zh) if code == 'write_failed' else None
    unexpected = image_pack_unexpected(code, stage, error)
    if unexpected:
        detail = fill(unexpected[bool(zh)], dict(error=unexpected[2]))
    return dict(kind='image-pack', title=('图像模型操作未完成' if zh else 'Image model operation stopped'),
                detail=detail or IMAGE_PACK_FAILURES.get(code, IMAGE_PACK_FAILURES['failed'])[bool(zh)], action='')


def sampling_table_details(value):
    """Read the worker's bounded, numeric sampling-table failure metadata."""
    from .sampling_assets import UNAVAILABLE
    for match in re.finditer(r'^(?:(?:[\w.]*(?:Error|Exception)|(?:[\w.]+\.)?SamplingTableUnavailable):\s*)?'
                             + re.escape(UNAVAILABLE) + r'(\{[^\n]*\})$',
                             str(value)[:65536], re.M):
        try:
            details = json.loads(match[1])
            if (type(details['base_steps']) is int and details['base_steps'] >= 1
                    and type(details['two_pass']) is bool
                    and type(details['refine_steps']) is int and 0 <= details['refine_steps'] <= 31
                    and type(details['missing_bytes']) is int and details['missing_bytes'] > 0
                    and type(details['decimal_sizes']) is bool and isinstance(details['available'], list)
                    and all(type(i) is int and 0 <= i <= 3 for i in details['available'])
                    and details.get('step_cache') in STEP_CACHES and details.get('scale', 2) in SCALES
                    and details.get('upscale', True) is True
                    and details.get('references', 'audio') in ('audio', 'images')):
                return {key: details[key] for key in
                        ('base_steps', 'two_pass', 'refine_steps', 'missing_bytes', 'available', 'decimal_sizes', 'step_cache',
                         'scale', 'upscale', 'references')
                        if key in details}
        except (ValueError, KeyError, TypeError):
            pass
    return None


def sampling_table_failure(value, *, zh=False):
    details = sampling_table_details(value)
    if details is None:
        return None
    from .launcher_copy import size_text
    language = 1 if zh else 0
    if details.get('upscale'):
        # An upscale of a finished video: not a quality level, and no other level would do instead.
        size = size_text(details['missing_bytes'], details['decimal_sizes'])
        if zh:
            return dict(kind='sampling-table', title='放大所需的文件尚未下载',
                        detail='第一次放大要先下载（约 %s），这次未能下载完成。请检查网络后再放大一次。' % size, action='')
        return dict(kind='sampling-table', title='The files for upscaling are not downloaded yet',
                    detail='The first upscale needs a download (about %s) that did not finish this '
                           'time. Check the network connection, then upscale again.' % size, action='')
    if details.get('references'):
        size, audio = size_text(details['missing_bytes'], details['decimal_sizes']), details['references'] == 'audio'
        if zh:
            what = '参考音频' if audio else '参考图'
            return dict(kind='sampling-table', title='%s所需的文件尚未下载' % what,
                        detail='使用%s要先下载（约 %s），这次未能下载完成。请检查网络后再生成一次。' % (what, size), action='')
        return dict(kind='sampling-table', title='The files for reference %s are not downloaded yet' % ('audio' if audio else 'images'),
                    detail='Reference %s a download (about %s) that did not finish this time. Check the network connection, '
                           'then generate again.' % ('audio needs' if audio else 'images need', size), action='')
    # Tables follow the step count: 16 steps is high, 20 steps is max.
    level = table_level(details['base_steps'], details['two_pass'], details['refine_steps'],
                        details.get('step_cache'), on_mac(), details.get('scale', 2))
    index = list(TIERS).index(level) if level else None
    names = [('“%s”' if zh else '%s') % QUALITY_LEVELS[i][language] for i in sorted(set(details['available']))]
    available = ''
    if names:
        available = names[0] if len(names) == 1 else ('、' if zh else ', ').join(names[:-1]) + ('或' if zh else ' or ') + names[-1]
    size = size_text(details['missing_bytes'], details['decimal_sizes'])
    # A custom step count is not a quality level: no "档" / "quality level" for it.
    if zh:
        if index is None:
            title = '“自定义（%d 步）”尚未下载' % details['base_steps']
            what = '这个步数需要的文件'
        else:
            title = '“%s”尚未下载' % QUALITY_LEVELS[index][1]
            what = '这一档需要的文件'
        detail = ('这次生成要先下载%s（约 %s），FreeVideo 已自动重试一次，仍未能下载完成。'
                  '请检查网络连接后再生成一次。') % (what, size)
        if available:
            detail += '也可以改用已经可以使用的%s档。' % available
    else:
        if index is None:
            title = 'The sampling table for Custom (%d steps) is not downloaded yet' % details['base_steps']
            what = 'the sampling table for this step count'
        else:
            title = "The %s quality level's sampling table is not downloaded yet" % QUALITY_LEVELS[index][0]
            what = "that level's sampling table"
        detail = ('This video first needs %s (about %s). FreeVideo tried the download again by itself, and it still did not finish. '
                  'Check the network connection, then generate again.') % (what, size)
        if available:
            detail += ' You can also switch to a quality level that is already available: %s.' % available
    return dict(kind='sampling-table', title=title, detail=detail, action='')


def redacted_launcher_error(value, replacements=()):
    redactor = Redactor(replacements)
    # Seed structured secrets (including GPU UUIDs) from a doctor's full JSON
    # before redacting the surrounding exception or retained launcher log.
    output = str(value).partition(STEP_OUTPUT)[2].lstrip()
    if output.startswith('{'):
        try:
            report, _ = json.JSONDecoder().raw_decode(output)
            redactor.structured(report)
        except ValueError:
            pass
    return redactor.text(value)


def display_launcher_error(value, *, zh=False, replacements=()):
    """UI text only; diagnostics retain redacted_launcher_error's full cause."""
    from .offline_errors import alias_failure, guidance
    if alias_failure(value):
        return guidance('runtime-alias', zh)
    text = redacted_launcher_error(value, replacements)
    if zh:
        text = re.sub(r'Missing curl, needed for downloads and proxy connections\. '
                      r'(In a terminal, run: ([^\r\n]+?), then check again\.|'
                      r'Ask your administrator to install curl, then check again\.)'
                      r'( You can also run \./setup\.sh in the source folder\.)?',
                      lambda match: '缺少 curl，下载和代理连接需要它。' +
                      ('请在终端运行：' + match.group(2) + '，然后重新检查。' if match.group(2) else
                       '请管理员安装 curl，然后重新检查。') +
                      ('也可以在源码目录运行 ./setup.sh。' if match.group(3) else ''), text)
    return text


KERNEL_CHECKS_FAILED = 'GPU kernel checks did not find a working linear and attention path.'


def _check_said(row, key):
    """The line of a kernel check's own text that names the cause, or None: the first of its error, which holds the message
    without its class; of its output the line of the last exception, else the last one. A CUDA error goes on below that with
    three lines that are always the same ("Compile with `TORCH_USE_CUDA_DSA` ...").
    """
    value = row.get(key)
    lines = [line.strip() for line in value.splitlines() if line.strip()] if isinstance(value, str) else []
    if not lines or key == 'error':
        return lines[0] if lines else None
    from .kernel_capabilities import _LAST_ERROR
    errors = _LAST_ERROR.findall('\n'.join(lines))
    return errors[-1] if errors else lines[-1]


STOPPED_BY = ('Required linear kernel did not pass.', 'No attention backend passed.')


def _check_reason(row):
    """Why one kernel check failed, in one line. A check that ended before it could say anything itself has the reason in its output."""
    from .kernel_capabilities import NO_RESULT
    said = [_check_said(row, key) for key in ('error', 'stderr_tail', 'stdout_tail')]
    if said[0] == NO_RESULT and (said[1] or said[2]):
        del said[0]
    return next(filter(None, said), None) or str(row.get('status', 'unknown'))


def kernel_check_lines(rows, limit=6, width=240):
    """Why each failed GPU kernel check failed, one line each, after the error of a request that cannot start.

    A report that arrives as pasted text holds only the error, not the saved checks, so
    the line that names the cause of each failed check stands in it.
    """
    rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
    if not rows:
        return ''
    lines = []
    if not any(row.get('backend') == 'linear' and row.get('status') == 'complete' for row in rows):
        lines.append('Required linear kernel did not pass.')
    if not any(row.get('backend') not in (None, 'linear', 'linear-int8') and row.get('status') == 'complete' for row in rows):
        lines.append('No attention backend passed.')
    failed = [row for row in rows if row.get('status') != 'complete']
    for row in failed[:limit]:
        lines.append('%s: %s' % (row.get('backend', 'unknown'), _check_reason(row)[:width]))
    if len(failed) > limit:
        lines.append('%d more failed checks are in the saved details.' % (len(failed) - limit))
    return ''.join('\n' + line for line in lines)


# The lines kernel_check_lines writes under the cause: one per failed check ("<backend>: <its last line>"), and the summary
# lines around them.
_KERNEL_CHECK_LINE = re.compile(r'(?:Required linear kernel did not pass\.|No attention backend passed\.'
                                r'|\d+ more failed checks are in the saved details\.|[a-z][a-z0-9-]*: .*)')


def _without_kernel_check_lines(text):
    """The failed kernel checks' cause without the lines kernel_check_lines put under it, when matching failure guidance.

    Those lines tell the reader why each check failed; one that mentions memory, a denied file or a missing package must
    not turn the card into that failure's guidance. The complete text stays in the caller's retained and copied output.
    """
    kept, below_cause = [], False
    # A traceback also quotes the raising source line, so every line holding the cause is followed.
    for line in text.split('\n'):
        if below_cause and _KERNEL_CHECK_LINE.fullmatch(line):
            continue
        below_cause = KERNEL_CHECKS_FAILED in line
        kept.append(line)
    return '\n'.join(kept)


def kernel_check_report(clean, limit=12, width=300):
    """What the saved GPU kernel checks say, for the report of a request they stopped; None when nothing is saved.

    Every check with how it ended and the lines that name its cause, so that the report alone tells why the card was
    refused. ``clean`` takes the report's private text out of a line; it sees the whole line, which is cut afterwards.
    """
    from .kernel_capabilities import receipt_path
    try:
        receipt = json.loads(io_path(receipt_path()).read_text(encoding='utf-8'))
        rows = [row for row in receipt['kernel_probes'] if isinstance(row, dict)]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    def said(row, key):
        line = _check_said(row, key)
        return clean(line)[:width] if line else None
    checks = []
    for row in rows[:limit]:
        item = dict(backend=said(row, 'backend'), status=said(row, 'status'))
        if row.get('status') != 'complete':
            item.update(error=said(row, 'error'), stderr=said(row, 'stderr_tail'))
        item.update({key: row[key] for key in ('returncode', 'attempts', 'loads', 'passed_before') if type(row.get(key)) in (int, bool)})
        if row.get('route') == 'compatible':
            item['route'] = 'compatible'
        checks.append({key: value for key, value in item.items() if value is not None})
    result = dict(scope='The GPU checks as they were saved when this report was made.', checks=checks)
    identity = receipt.get('identity')
    hardware = identity.get('hardware') if isinstance(identity, dict) else None
    for key in ('driver_version', 'torch_version', 'cuda_version'):
        value = said(hardware, key) if isinstance(hardware, dict) else None
        if value:
            result[key] = value
    if type(receipt.get('checks')) is int:
        result['times_checked'] = receipt['checks']
    return result


def with_kernel_check_lines(error, hardware):
    """The error of failed GPU kernel checks followed by what each failed check reported; any other error as it is."""
    if not str(error).startswith(KERNEL_CHECKS_FAILED):
        return error
    try:
        from .kernel_capabilities import matching_receipt
        receipt = matching_receipt(hardware)
        lines = kernel_check_lines(receipt.get('kernel_probes') if receipt else None)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return error
    return RuntimeError(str(error) + lines) if lines else error


def setup_command_failure(label, log, exit_code, report=None):
    """Keep the complete failed step, with required GPU failures before metadata."""
    log = Path(log)
    try:
        output = log.read_text(encoding='utf-8', errors='replace')
    except OSError as error:
        output = 'Could not read the retained step log: ' + str(error)
    lines = ['Failed step: %s (exit code %s)' % (label, exit_code)]
    if label == 'kernels':
        try:
            report = json.loads(Path(report or log.parent / 'kernel-capabilities.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            report = {}
        if isinstance(report, dict):
            probes = report.get('kernel_probes', [])
            probes = [row for row in probes if isinstance(row, dict)] if isinstance(probes, list) else []
            linear_ok = any(row.get('backend') == 'linear' and row.get('status') == 'complete' for row in probes)
            attention_ok = any(row.get('backend') not in (None, 'linear', 'linear-int8') and row.get('status') == 'complete' for row in probes)
            stopped = [line for line, ok in zip(STOPPED_BY, (linear_ok, attention_ok)) if probes and not ok]
            for row in sorted(probes, key=lambda row: row.get('backend') != 'linear'):
                # An optional backend failure is not the reason setup stopped
                # when another attention backend passed.
                if row.get('status') == 'complete' or (row.get('backend') != 'linear' and attention_ok):
                    continue
                # Said first: a report that has to be shortened keeps its beginning.
                lines.append('%s: %s' % (row.get('backend', 'unknown'), _check_reason(row)[:400]))
            lines += stopped
            paths = report.get('paths', {})
            if isinstance(paths, dict):
                for name, row in paths.items():
                    if isinstance(row, dict) and row.get('exists') is False:
                        lines.append('Required path missing (%s): %s' % (name, row.get('path', 'unknown')))
        if len(lines) == 1:
            # The doctor can fail before it writes a JSON report, e.g. during
            # an import. Keep that exception visible above the full traceback.
            causes = re.findall(r'^[\w.]+(?:Error|Exception):[^\n]*', output, re.M)
            if causes:
                lines.append(causes[-1])
    from .environment_aside import not_cleared
    # A folder of this computer that could not be deleted: a download that was cut off beside it did not cause that.
    lost = [] if not_cleared(output) else lost_downloads(log.parent / 'network.jsonl')
    if lost:
        # What the step needed could not be fetched: the network was gone. Said first, so the card names the network
        # (the 'download' guidance: check the network, then retry) and not what failed because of it (A9).
        lines.insert(1, 'Every download source failed for %s: Could not resolve host or connect; the network was unavailable'
                     % ', '.join(lost[:3]))
    lines.append('Retained step log: ' + str(log))
    return '\n'.join(lines) + STEP_OUTPUT + output


# A source's answer that says the connection itself was gone (network.py's curl codes and its own reasons).
_CONNECTION_LOST = re.compile(r'^(?:curl-(?:5|6|7|28|35|52|55|56)|network-fetch-failed|no-progress)$')


def lost_downloads(events):
    """The files this setup run tried to download whose last word was a source failing for want of a connection, and
    which no source delivered afterwards (network.jsonl: one line per attempt, no URLs). SageAttention itself is not
    among them: setup goes on without it (bootstrap.install_sage_optional), so a later step fails for another reason."""
    last = {}
    try:
        with Path(events).open(encoding='utf-8', errors='replace') as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get('file') and row.get('action') in ('fallback', 'route-retry', 'verified', 'complete', 'download-complete', 'left-out'):
                    last[str(row['file'])] = row
    except OSError:
        return []
    return [name for name, row in last.items() if not name.lower().startswith('sageattention')
            and row.get('action') in ('fallback', 'route-retry') and _CONNECTION_LOST.match(str(row.get('reason') or ''))]


BUNDLED_GIT_NOT_STARTED = 'The bundled Git could not start'


def bundled_git_failure(message, archive, directory, names):
    """The failed check of the unpacked Git, with what is on disk now compared with the verified archive.

    Exit code 0xFFFFFFFF with no output means Windows ended the process or never ran it.
    """
    head, mark, output = message.partition(STEP_OUTPUT)
    lines = []
    for name in names:
        try:
            data = io_path(Path(directory) / name).read_bytes()
        except FileNotFoundError:
            lines.append(name + ': missing')
            continue
        except OSError as error:
            lines.append('%s: present, could not be read: %s' % (name, error))
            continue
        try:
            with zipfile.ZipFile(archive) as zipped:
                same = 'matches' if zipped.read(name) == data else 'differs from'
        except (OSError, KeyError, zipfile.BadZipFile) as error:
            lines.append('%s: present, %d bytes, not compared: %s' % (name, len(data), error))
            continue
        lines.append('%s: present, %d bytes, %s the verified archive' % (name, len(data), same))
    silent = re.search(r'portable-git-check \(exit code (?:4294967295|-1)\)', head) and not output.strip()
    return '\n'.join(([BUNDLED_GIT_NOT_STARTED] if silent else []) + [head] + lines) + mark + output


# uv's error for an interpreter that exists but cannot be started, as in
# "error: Failed to run `C:\...\python.exe`" then "Caused by: <system language> (os error 5)".
PYTHON_START_DENIED = r'Failed to run [^\n]*python[^\n]*\s+Caused by:[^\n]*(?:os error 5|WinError 5)\b'
# managed_python: the isolated Python setup uses was installed again and still runs without answering. The same card.
MANAGED_PYTHON_NO_ANSWER = 'The isolated Python that setup uses does not start or gives no answer'


# Leads the error of a step that needed an environment's Python file after it
# disappeared, e.g. while security software was holding it in quarantine.
ENVIRONMENT_PYTHON_REMOVED = 'The Python file of the FreeVideo environment is missing'


# Windows' Python launcher, when an environment's python.exe cannot find the interpreter it forwards to.
ORPHANED_PYTHON = r"No Python at "


def lost_python_start(text):
    """Whether FreeVideo did not start because the Python of its environment is gone: Windows' own answer to that (exit
    code 103), or the launcher's look before the start. The same words in the log of a start that got further do not count."""
    text = str(text or '')
    return bool(text.startswith('FreeVideo could not start.') and re.search(ORPHANED_PYTHON, text)
                and re.search(r'^(?:Process exit code: 103|Environment: engine)[ \t\r]*$', text, re.M))


def environment_python_removed(args, pythons):
    """The line that opens a failed step's error when it used an environment Python that is gone, or ''."""
    used = {str(value) for value in args}
    for python in pythons:
        if str(python) in used and not io_path(python).exists():
            return '%s: %s\n' % (ENVIRONMENT_PYTHON_REMOVED, python)
    return ''


# Leads the error when a file of the earlier environment could be neither deleted nor moved, and the program that has it open is known.
ENVIRONMENT_HELD = 'A file of the earlier FreeVideo environment is in use by another program'


# Windows sharing violation: another program (often security software scanning
# a file that was just written) holds a file open. It is usually released within seconds.
FILE_IN_USE = r'os error 32\b|WinError 32\b|being used by another process|另一个程序正在使用'


def programs_to_close(text):
    """The programs a 'Held by:' line (file_holders.held_by) names, for the person to close. Those of FreeVideo itself, its Python
    and uv among them, are left out: nobody is told to close FreeVideo to install it. So is what nobody can close: a service
    (security software mostly), Windows Explorer, a part of Windows."""
    lines = re.findall(r'^Held by: (.+)$', str(text), re.M)
    rows = re.findall(r'(.+?) \(pid \d+(, [\w ]+)?\)(?:, |$)', lines[-1].strip()) if lines else []
    return list(dict.fromkeys(name for name, fixed in rows
                              if not fixed and not re.match(r'(?:unknown program$|freevideo|python|uv(?:\.exe)?$)', name, re.I)))[:3]


def file_in_use(text):
    return re.search(FILE_IN_USE, str(text)) is not None


# Checked before free space: freeing space cannot fix a disk that cannot hold the installation.
PLACE_RULES = (
    (r'The bundled Git could not start', 'bundled-git-start',
     ('The bundled Git could not start', '自带的 Git 未能启动'),
     ('Security software may have stopped it. Add the FreeVideo install location to the exclusions in the security software '
      '(for Windows Security: Virus & threat protection settings → Manage settings → Exclusions), then click '
      '"Retry installation".',
      '可能被安全软件拦下了。请把 FreeVideo 的安装位置加入安全软件的排除项（Windows 安全中心：病毒和威胁防护设置 → '
      '管理设置 → 排除项），然后点击“重试安装”。')),
    (r'Git is unavailable\. Check the network connection', 'git-unavailable',
     ('Git could not be set up', '无法准备 Git'),
     ('Check the network connection and click Check again, or install the Apple Command Line Tools.',
      '请检查网络连接后点击“重新检查”，或者安装 Apple 命令行工具。')),
    (r'The installation folder is on a FAT32 disk', 'disk-format',
     ('This disk cannot hold the models', '这块硬盘的格式无法存放模型'),
     ('It is formatted as FAT32, which stores files up to 4 GB; the prompt model alone is 15.7 GB. '
      'Choose a folder on an APFS or Mac OS Extended disk.',
      '它不能存放 4 GB 以上的文件。'
      '请选择其他硬盘上的文件夹。')),
    (r'The installation folder is on an exFAT disk', 'disk-format',
     ('This disk cannot hold the FreeVideo environment', '这块硬盘无法安装 FreeVideo 的运行环境'),
     ("It is formatted as exFAT, where FreeVideo's Python environment does not work. "
      'Choose a folder on an APFS or Mac OS Extended disk.',
      '它是 exFAT 格式，FreeVideo 的运行环境无法在上面工作。'
      '请选择其他硬盘上的文件夹。')),
    (r'The installation folder is on a disk that does not support file links', 'disk-format',
     ('This disk cannot hold the FreeVideo environment', '这块硬盘无法安装 FreeVideo 的运行环境'),
     ("It does not support the file operations that FreeVideo's Python environment needs. "
      "Choose a folder on the Mac's built-in disk.",
      '它不能安装 FreeVideo。'
      '请选择 Mac 内置硬盘上的文件夹。')),
    (r'The installation folder is on a disk that does not support the file names and links', 'disk-format',
     ('The FreeVideo environment cannot be installed in this location', '无法在这个位置安装 FreeVideo 的运行环境'),
     ('It does not support the file operations that the FreeVideo environment needs. '
      'Choose a folder in the home folder.',
      '它不支持 FreeVideo 运行环境需要的文件操作。'
      '请选择主文件夹里的文件夹。')),
    (r'The installation folder is on a disk formatted as FAT32', 'disk-format',
     ('This disk cannot hold the models', '这块硬盘的格式无法存放模型'),
     ('It is formatted as FAT32, which stores files up to 4 GB; the prompt model alone is 15.7 GB. '
      'Choose a folder on another disk.',
      '它不能存放 4 GB 以上的文件。'
      '请选择其他硬盘上的文件夹。')),
    (r'The installation folder is on a disk formatted as exFAT', 'disk-format',
     ('This disk cannot hold the FreeVideo environment', '这块硬盘无法安装 FreeVideo 的运行环境'),
     ("It is formatted as exFAT, where FreeVideo's Python environment does not work. "
      'Choose a folder on another disk.',
      '它是 exFAT 格式，FreeVideo 的运行环境无法在上面工作。'
      '请选择其他硬盘上的文件夹。')),
    (r'The installation folder is on a disk that does not allow programs to run', 'disk-format',
     ('FreeVideo cannot run from this disk', '这块硬盘上无法运行 FreeVideo'),
     ('It is mounted so that programs cannot run from it. Choose a folder on another disk.',
      '它挂载时设置为不允许运行程序。请选择其他硬盘上的文件夹。')),
    (r'The installation folder is on a disk that is not connected', 'disk-missing',
     ('The disk is not connected', '这块硬盘没有连接'),
     ('Connect the disk that holds the installation folder, then check again, or choose another folder.',
      '请接上安装位置所在的硬盘后重新检查，或选择其他文件夹。')),
    (r'Windows does not let this account create folders in', 'engine-folder-denied',
     ('This location cannot be used', '无法使用这个位置'),
     ('Windows does not let this account create folders in this location. Choose a folder in the user folder or on another drive.',
      'Windows 不允许当前账户在这个位置创建文件夹。请改选用户文件夹或其他硬盘上的文件夹。')),
    # install.prepare_diffusers: an old source folder that can be neither read nor renamed.
    # Only a refusal of access (WinError 5) is something the permission repair can help with: the key then says so.
    (r'FreeVideo could not move a folder in the installation(?s:.)*?\[WinError 5\]', 'folder-denied',
     ('A folder in the installation could not be moved', '安装目录中有一个文件夹未能移动'),
     ('Choose "Fix and retry"; Windows asks for your permission. If this appears again, restart the computer and try again. '
      'Models and videos are not affected.',
      '点“修复并重试”，Windows 会请求确认权限。再次出现时，请重启电脑后重试。模型和视频不受影响。')),
    (r'FreeVideo could not move a folder in the installation', 'folder-denied',
     ('A folder in the installation could not be moved', '安装目录中有一个文件夹未能移动'),
     ('If this appears again, restart the computer and try again. Models and videos are not affected.',
      '再次出现时，请重启电脑后重试。模型和视频不受影响。')),
    (r'Windows does not accept a folder name in the installation folder path', 'folder-name-invalid',
     ('A folder name in the install location is not valid', '安装位置中有无效的文件夹名'),
     ('A folder name in the install location contains a character Windows does not allow, is a name Windows '
      'reserves for devices, or ends with a space or a dot. Choose another folder.',
      '安装位置中有一个文件夹名含有 Windows 不允许的字符、是 Windows 为设备保留的名称，或以空格或句点结尾。'
      '请另选一个文件夹。')),
    (r'The path of the installation folder has a character such as', 'folder-name-invalid',
     ('Cannot install in this folder', '无法安装到这个文件夹'),
     ('The path has a character such as \u2160 or \u2460. Choose another folder.', '路径里有 \u2160、\u2460 这类字符，请另选一个文件夹。')),
    (r'Missing or incomplete bundled file: models/', 'model-files-missing',
     ('The installation files are incomplete', '安装文件不完整'),
     ('Extract the whole package again, and check that security software has not removed any files.',
      '请重新完整解压安装包，并检查安全软件是否删掉了文件。')),
    (r'Missing or incomplete bundled file: ', 'missing-file',
     ('The installation files are incomplete', '安装文件不完整'),
     ('Extract the whole package again, and check that security software has not removed any files.',
      '请重新完整解压安装包，并检查安全软件是否删掉了文件。')),
    (r'The installation folder is on a read-only disk', 'disk-read-only',
     ('This disk is read-only', '这块硬盘是只读的'),
     ('This Mac can read the disk but not write to it, as with NTFS disks. Choose a folder on another disk.',
      '这块硬盘只能读取、不能写入，请选择其他硬盘上的文件夹。')),
)


from .model_repair import CHANGED_WHY, CHANGED_WAYS  # noqa: E402


def _joined(head, tail):
    return tuple(first + (' ' if zh == 0 else '') + rest for zh, (first, rest) in enumerate(zip(head, tail)))




# Failures the launcher's Repair button fixes, and what to do where it has none, by
# why it has none (Session.repair_unavailable): a task still running ('busy'), an
# offline package ('bundled') or imported offline environment ('offline') it never
# repairs, or no installed engine yet ('none').
WITHOUT_REPAIR_NONE = ('Open Installation in the sidebar, keep the same folder and start the installation again; FreeVideo restores what is missing.',
                       '请打开左侧“安装”页，保持同一个安装目录，再次开始安装，FreeVideo 会补装缺失的组件。')
_KEPT = ('; the models and videos in the current folder are not deleted.', '；原文件夹里的模型和作品不会被删除。')
_EXTRACT = ('Extract the downloaded package again into a new folder and start FreeVideo from there' + _KEPT[0],
            '请把下载的整合包重新解压到一个新文件夹，再从新文件夹启动 FreeVideo' + _KEPT[1])
# An installation the launcher put together from offline packages lacks a file of its environment, or one was changed. Its own
# environment package brings it back in place: where that ZIP is still here Repair takes it from there, else the card asks for it.
OFFLINE_FILES_TITLE = ('The installation files are incomplete', '安装文件不完整')
OFFLINE_FILES = dict(
    repair=('Click "Repair" to restore the missing files from the environment package you imported. Your models and videos are kept.',
            '请点“修复”，会用之前导入的运行环境包补齐缺少的文件。模型和作品都会保留。'),
    choose=('Choose the environment package you downloaded to restore the missing files. Your models and videos are kept.',
            '请选择下载过的运行环境包，缺少的文件会补进原来的位置。模型和作品都会保留。'),
    other=('This is not the environment package this installation was made from. Choose the one you downloaded for it.',
           '这不是这份安装使用的运行环境包，请选择原来下载的那一个。'))
OFFLINE_FILE_KINDS = 'missing-file', 'dependencies', 'runtime-libraries', 'environment-python-orphaned'
OFFLINE_FILE_CHANGED = r'Bundled file failed verification: (?!models/)'


def offline_files(failure, text, archive, zh, other=False):
    """The card of such a failure, or None for any other one. `archive`: the package is still on this computer. `other`: the one that
    was chosen for it is not that package."""
    if failure.get('kind') not in OFFLINE_FILE_KINDS and not re.search(OFFLINE_FILE_CHANGED, str(text or '')):
        return None
    return dict(title=OFFLINE_FILES_TITLE[zh], detail=OFFLINE_FILES['repair' if archive else 'other' if other else 'choose'][zh], action='', kind='offline-files')


RESTORE_UNCONFIRMED = ('The previous version could not be confirmed as restored, so FreeVideo may not start.',
                       '未能确认原来的版本已经恢复，FreeVideo 可能无法启动。')
_BUNDLED_TAIL = ('The portable package cannot be repaired in one step. ' + _EXTRACT[0], '整合包版不能一键修复。' + _EXTRACT[1])
_OFFLINE_TAIL = ('An imported offline environment cannot be repaired in one step. ' + OFFLINE_FILES['choose'][0],
                 '离线导入的运行环境不能一键修复。' + OFFLINE_FILES['choose'][1])
# A model file that differs from the tested one and that FreeVideo could not repair by itself: one sentence and one key,
# without the file name, its path or the package it comes from.
MODEL_INCOMPLETE = ('A model file is incomplete, and FreeVideo could not repair it automatically.',
                    '有一个模型文件不完整，FreeVideo 未能自动修复。')
MODEL_MISMATCH_RETRY = _joined(MODEL_INCOMPLETE, ('Click "Retry launch"; if it still appears, use "Repair" in the launcher settings.',
                                                  '请点“重试启动”；如果仍然出现，请在启动器设置中使用“修复”。'))
_EXTRACT_AGAIN = ('Extract the whole package again, and check that security software has not removed any files.',
                  '请重新完整解压安装包，并检查安全软件是否删掉了文件。')
WITHOUT_REPAIR = {
    # An offline installation put together by the launcher has the missing ones added at its model step.
    'model-files-missing': dict(busy=_EXTRACT_AGAIN, bundled=_EXTRACT_AGAIN, none=_EXTRACT_AGAIN,
                                offline=('Missing files are added under "Models".', '缺少的文件在“模型”里补齐。')),
    'page-files-missing': dict.fromkeys(('busy', 'bundled', 'offline', 'none'), ('', '')),
    'model-mismatch': dict(
        busy=_joined(MODEL_INCOMPLETE, ('When the current task ends, use "Repair" in the launcher settings.',
                                        '当前任务结束后，请在启动器设置中使用“修复”。')),
        bundled=_joined(MODEL_INCOMPLETE, ('Extract the portable package again into a new folder and start FreeVideo from there.',
                                           '请把整合包重新解压到一个新文件夹，再从新文件夹启动 FreeVideo。')),
        offline=_joined(MODEL_INCOMPLETE, ('On the launcher\'s "Models" page, select "Offline packages" and import the offline package again.',
                                           '请在启动器“模型”页选择“离线包安装”，重新导入离线包。')),
        none=_joined(MODEL_INCOMPLETE, ('Click "Retry installation".', '请点“重试安装”。'))),
    # Confirmed, then something changed: setup stops.
    **{kind: dict(busy=_joined(CHANGED_WHY[why], CHANGED_WAYS['busy']),
                  **dict.fromkeys(('bundled', 'offline', 'none'), _joined(CHANGED_WHY[why], CHANGED_WAYS['none'])))
       for kind, why in (('plan-changed-files', 'files'), ('plan-changed', 'other'))},
    'dependencies': dict(
        busy=('When the current task ends, a Repair button appears here; it checks this installation and restores what is missing.',
              '当前任务结束后，这里会出现“修复”按钮，点击后会补装缺失的组件。'),
        bundled=('The portable package is missing components it needs and cannot restore them in one step. ' + _EXTRACT[0],
                 '整合包缺少运行所需的组件，不能一键补齐。' + _EXTRACT[1]),
        offline=('An imported offline environment is missing components it needs and cannot restore them in one step. ' + OFFLINE_FILES['choose'][0],
                 '离线导入的运行环境缺少运行所需的组件，不能一键补齐。' + OFFLINE_FILES['choose'][1]),
        none=WITHOUT_REPAIR_NONE),
    'runtime-libraries': dict(
        busy=('When the current task ends, a Repair button appears here; it reinstalls a complete copy of PyTorch and keeps your models and videos.',
              '当前任务结束后，这里会出现“修复”按钮，点击后会重新安装运行组件，模型和视频都会保留。'),
        bundled=('The portable package cannot be repaired in one step. ' + _EXTRACT[0],
                 '整合包版不能一键修复。' + _EXTRACT[1]),
        offline=('An imported offline environment cannot be repaired in one step. ' + OFFLINE_FILES['choose'][0],
                 '离线导入的运行环境不能一键修复。' + OFFLINE_FILES['choose'][1]),
        none=WITHOUT_REPAIR_NONE),
    # An engine update moved the editable install back after a failure (engine_binding).
    # Offline and portable installations never reach it; their lines only say where things stand.
    # The update failed and the previous version could not be confirmed either: never promise that it works.
    'update-restore-failed': dict(
        busy=('The previous version could not be confirmed as restored, so FreeVideo may not start again. When the current task ends, a Repair button appears here; '
              'it reinstalls the engine environment and keeps your models and videos. The details give the reason.',
              '未能确认原来的版本已经恢复，FreeVideo 下次可能无法启动。当前任务结束后，这里会出现“修复”按钮，点击后会重新安装运行环境，模型和视频都会保留；原因在详情里。'),
        bundled=_joined(RESTORE_UNCONFIRMED, (_BUNDLED_TAIL)),
        offline=_joined(RESTORE_UNCONFIRMED, (_OFFLINE_TAIL)),
        none=('The previous version could not be confirmed as restored, so FreeVideo may not start. To repair it, open Installation in the sidebar, keep the same folder, '
              'click Continue and then Check & continue, and finally click Install & launch on the confirmation page; the details give the reason.',
              '未能确认原来的版本已经恢复，FreeVideo 可能无法启动。要修复，请在“安装”页保持同一个安装目录，依次点“继续”“检查并继续”和“安装并启动”；原因在详情里。')),
    'update-unfinished': dict(
        busy=('FreeVideo is back on the previous version and works as before. When the current task ends, a Repair button appears here; '
              'clicking it reinstalls the engine environment and updates again. The details give the reason.',
              'FreeVideo 已退回原来的版本，可以照常使用。当前任务结束后，点这里出现的“修复”可以再次更新。'),
        **dict.fromkeys(('bundled', 'offline'), (
            'FreeVideo is back on the previous version and works as before; the details give the reason.',
            'FreeVideo 已退回原来的版本，可以照常使用；原因写在详情里。')),
        none=('FreeVideo is back on the previous version and works as before. To update again, open Installation in the sidebar, keep the same folder, '
              'click Continue and then Check & continue, and finally click Install & launch on the confirmation page; the details give the reason.',
              'FreeVideo 已退回原来的版本，可以照常使用。要再次更新，请在“安装”页保持同一个安装目录，依次点“继续”“检查并继续”和“安装并启动”。')),
}



# The failures whose card offers Repair (when the launcher can repair this installation).
REPAIR_KINDS = tuple(WITHOUT_REPAIR)


DEPENDENCIES = (('The environment needs repair', '运行环境需要修复'),
                ('Click Repair to check this installation and restore what is missing.',
                 '请点击“修复”，FreeVideo 将检查这份安装并补装缺失的组件。'))

# Added by the launcher when ComfyUI exits during startup and the environment it
# made has packages whose recorded files are missing or have another size. A
# missing file often surfaces as some other package's ImportError instead.
ENVIRONMENT_FILES = 'Files are missing or changed in these ComfyUI environment packages: '

# Windows refused to load a file (Smart App Control or another application control policy).
# A program it refused to start (python.exe) is named by its number only, or by Python's own words for the error.
APPLICATION_CONTROL = r'(?:WinError|Windows error) 4551\b|\bNone, 4551, None\)|Application Control policy has blocked'
# What happened, what can be done, and what turning it off costs: one line each, as the launcher looks each line up.
# Facts only; the card does not advise turning it off.
APPLICATION_CONTROL_LINES = (
    ('Smart App Control in Windows blocked files that FreeVideo needs, so FreeVideo cannot run on this computer.',
     'Windows 的“智能应用控制”拦截了 FreeVideo 需要的文件，FreeVideo 无法在这台电脑上运行。'),
    ('Smart App Control cannot make an exception for one program. FreeVideo can run only if it is turned off: '
     'search Windows for "Smart App Control" and open its settings.',
     '智能应用控制不能为单个程序设置例外。只有关闭它，FreeVideo 才能运行：在 Windows 搜索中输入“智能应用控制”，打开它的设置。'),
    ("Turning it off lowers Windows' protection against unknown programs. On some versions of Windows, "
     'it can be turned on again only by resetting Windows.',
     '关闭后，Windows 对未知程序的防护会降低；在部分 Windows 版本上，关闭后只有重置 Windows 才能重新打开。'),
)
APPLICATION_CONTROL_ACTION = tuple('\n'.join(line[zh] for line in APPLICATION_CONTROL_LINES) for zh in (0, 1))

# vc_runtime.require() before the first import of torch, or torch's own error when c10.dll could not be loaded or did not
# initialize (Windows error 126 or 1114), or torch_python.dll could not be loaded (126). c10.dll needs only the Visual C++
# runtime beside Windows' own libraries. torch loads every DLL in torch/lib as the folder lists them, which on NTFS is
# name order (exFAT and FAT32 are not sorted), so by torch_python.dll the torch libraries it imports have loaded, and so
# have VCRUNTIME140.dll and MSVCP140.dll: what is left is the runtime's MSVCP140_ATOMIC_WAIT.dll, which is missing, not
# failing to initialize. The codes are matched, not the text, which Windows writes in the system language.
TORCH_RUNTIME_ERRORS = (r'\[WinError (126|1114)\][^"]{0,400}?Error loading "[^"\r\n]*[\\/](c10\.dll)"',
                        r'\[WinError (126)\][^"]{0,400}?Error loading "[^"\r\n]*[\\/](torch_python\.dll)"')
VC_RUNTIME = r'\[VC_RUNTIME_UNAVAILABLE (?:x64|ARM64)\]|' + '|'.join(TORCH_RUNTIME_ERRORS)
VC_RUNTIME_TITLE = ('The Microsoft Visual C++ runtime is missing or not working', 'Microsoft Visual C++ 运行库缺失或无法使用')
# The card's "Download runtime" key opens Microsoft's page (Main.qml, vcRuntimeLink); the person installs it there.
VC_RUNTIME_NEXT = ('Choose "Download runtime", download and install the {arch} version from the Microsoft page, then choose "Retry installation".',
                   '请点击“下载运行库”，在微软页面下载并安装 {arch} 版本，然后点击“重试安装”。')
# local_models.CrowdedFolder: a model folder held too many files, or too many possible models, to check one by one. The
# folder is filled in after the sentence is translated ({folder}); a folder the person added under "Reuse models" on the
# launcher's Models page can also be removed there.
MODEL_FOLDER_CROWDED = r'^\[MODEL_FOLDER_CROWDED\] (.+)$'
MODEL_FOLDER_CROWDED_TITLE = ('Too many files to check in a model folder', '模型文件夹中的文件太多，无法检查')
MODEL_FOLDER_CROWDED_REUSED = (
    '"{folder}" holds too many files that could be models for FreeVideo to check one by one. Skip this folder and '
    'download the models instead, or remove it from "Reuse models" on the Models page.',
    '“{folder}”里可能是模型的文件太多，FreeVideo 无法逐个核对。可以跳过这个文件夹、改为下载需要的模型，或在“模型”页的“复用已有模型”里把它移除。')
MODEL_FOLDER_CROWDED_FOUND = (
    '"{folder}" holds too many files that could be models for FreeVideo to check one by one. Skip this folder and '
    'download the models instead.',
    '“{folder}”里可能是模型的文件太多，FreeVideo 无法逐个核对。可以跳过这个文件夹，改为下载需要的模型。')
# With offline packages nothing is downloaded: the folder is removed from "Reuse models", or a package's own folder tidied.
MODEL_FOLDER_CROWDED_OFFLINE_REUSED = (
    '"{folder}" holds too many files that could be models for FreeVideo to check one by one. Offline packages cannot '
    'download the models instead, so remove this folder from "Reuse models" on the Models page.',
    '“{folder}”里可能是模型的文件太多，FreeVideo 无法逐个核对。使用离线包时不能改为下载，请在“模型”页的“复用已有模型”里把它移除。')
MODEL_FOLDER_CROWDED_OFFLINE_PACKAGE = (
    '"{folder}" holds too many files that could be models for FreeVideo to check one by one. Move the files that are '
    'not models out of this folder, then try again.',
    '“{folder}”里可能是模型的文件太多，FreeVideo 无法逐个核对。请把不是模型的文件移出这个文件夹，然后重试。')
# What Windows says for the root of a drive that is not there (path not found, invalid drive, not ready); the report's form too.
DRIVE_AWAY = (r"\[WinError (?:3|15|21)\][^\n]*: '(?:\\*<PATH>/|(?:\\\\){2}\?\\\\)?([A-Za-z]:)(?:\\\\)?'|"
              r"on a disk that is not connected\. Connect it, or choose another folder: ([A-Za-z]:)")
VC_RUNTIME_FILES = ('Not loaded: %s', '未能加载：%s')
VC_RUNTIME_FILE = ('%s (Windows error %s)', '%s（Windows 错误 %s）')
VC_RUNTIME_JOIN = ('; ', '；')
# Every file that did not load was found but is built for another processor type (Windows error 193): installing the
# runtime does not change that, so this card has no "Download runtime" key and asks for a report instead.
VC_RUNTIME_ARCH_TITLE = ('A Visual C++ runtime file is for another type of processor',
                         'Visual C++ 运行库文件与这台电脑的处理器类型不符')
VC_RUNTIME_ARCH_NEXT_ONE = ('Windows found this file, but it is built for another type of processor and cannot be used. '
                            'Installing the runtime again does not change this. Choose "Report a problem" and send the report.',
                            '系统找到了这个文件，但它是为其他类型的处理器构建的，无法使用。重新安装运行库也无法解决。'
                            '请点击“提交问题”并发送报告。')
VC_RUNTIME_ARCH_NEXT = ('Windows found these files, but they are built for another type of processor and cannot be used. '
                        'Installing the runtime again does not change this. Choose "Report a problem" and send the report.',
                        '系统找到了这些文件，但它们是为其他类型的处理器构建的，无法使用。重新安装运行库也无法解决。'
                        '请点击“提交问题”并发送报告。')
# The one package that fits every FreeVideo computer. Microsoft's page: "The X64
# Redistributable package contains both ARM64 and X64 binaries. This package makes it easy to install required Visual C++
# ARM64 binaries when the X64 Redistributable is installed on an ARM64 device." So on Windows on Arm it serves a native ARM64
# Python and an x64 one alike, and the card never has to guess which one failed; the ARM64 package has no x64 files.
VC_RUNTIME_PACKAGE = 'x64'


def _a_gpu_check_passed(text):
    """Whether the output of the failed GPU checks says that one of them passed: it loaded PyTorch, so the Visual C++ runtime is there,
    and the one that did not load it had another reason."""
    return 'Failed step: kernels (' in text and re.search(r'"backend": "[\w-]+",\s*"status": "complete"', text) is not None


def vc_runtime_failure(text, zh=False):
    """The card for a Visual C++ runtime that did not load, or None. Its detail names the files and Windows' codes."""
    marked = re.search(r'\[VC_RUNTIME_UNAVAILABLE (x64|ARM64)\]: ([^\r\n]+)', text)
    if marked:
        rows = re.findall(r'([\w.-]+\.dll) \(Windows error (\w+)\)', marked.group(2))
    else:
        found = next(filter(None, (re.search(pattern, text) for pattern in TORCH_RUNTIME_ERRORS)), None)
        if not found:
            return None
        rows = [(found.group(2), found.group(1))]
    files = VC_RUNTIME_JOIN[zh].join(VC_RUNTIME_FILE[zh] % row for row in rows)
    if rows and all(code == '193' for _name, code in rows):
        next_step = (VC_RUNTIME_ARCH_NEXT_ONE if len(rows) == 1 else VC_RUNTIME_ARCH_NEXT)[zh]
        return dict(title=VC_RUNTIME_ARCH_TITLE[zh], detail=VC_RUNTIME_FILES[zh] % files + '\n' + next_step,
                    action='', kind='vc-runtime-arch')
    return dict(title=VC_RUNTIME_TITLE[zh], detail=VC_RUNTIME_FILES[zh] % files + '\n' + VC_RUNTIME_NEXT[zh].format(arch=VC_RUNTIME_PACKAGE),
                action='', kind='vc-runtime')


# torchvision's own error when its native library did not load (a missing or changed file, or a version that does not
# match the installed PyTorch); Repair compares the versions and puts the pinned files back.
TORCHVISION_UNLOADED = r'operator torchvision::\w+ does not exist'

# Error lines ComfyUI may end on, as a sentence for the card; any other line stays in the technical details.
STARTUP_ERRORS = (
    (r'CUDA (?:error: )?out of memory|OutOfMemoryError', ('Not enough video memory', '显存不足')),
    (r"^MemoryError|paging file is too small|页面文件太小|WinError 1455|DefaultCPUAllocator: (?:not enough|can't allocate) memory", ('Not enough memory', '内存不足')),
    (r'ModuleNotFoundError|No module named|DLL load failed|' + TORCHVISION_UNLOADED, ('A required component is missing', '缺少必需的组件')),
    (r'PermissionError|Access is denied|WinError 5\b', ('Access was denied', '访问被拒绝')),
)


# CUDA shows no device: the launcher's own check before ComfyUI starts, or Torch's sentence when ComfyUI quit on it.
NO_CUDA_DEVICES = r'\[CUDA_NO_DEVICES\]|^RuntimeError: No CUDA GPUs are available'
NO_CUDA_DEVICES_CARD = (
    ('CUDA found no usable graphics card', 'CUDA 没有找到可用的显卡'),
    ('CUDA found no NVIDIA graphics card that can be used, so FreeVideo did not start.',
     'CUDA 没有找到可以使用的 NVIDIA 显卡，FreeVideo 没有启动。'),
    ('Restart the computer and open FreeVideo again. Update the NVIDIA driver to version 580 or newer. '
     'On a laptop, make sure the NVIDIA graphics card is enabled and not switched off by the graphics mode of the laptop. '
     'If you are connected through Remote Desktop, open FreeVideo on the computer itself instead. Send us the report and we\'ll tune FreeVideo for your device.',
     '请重启电脑后重新打开 FreeVideo。请将 NVIDIA 显卡驱动更新到 580 或以上版本。'
     '笔记本电脑请确认 NVIDIA 显卡已启用，没有被笔记本的显卡模式关闭。'
     '通过远程桌面连接时，请在这台电脑本机上打开 FreeVideo。把报告发给我们，我们会针对你的设备专门优化。'))


# A setting on this computer that matches no device hides every card: the steps above cannot help then. The card does
# not name the setting or its value; both stay in the log and the report.
NO_CUDA_DEVICES_HIDDEN = (
    'A setting on this computer hides every graphics card from FreeVideo, and FreeVideo could not bypass it automatically. '
    'Send us the report and we\'ll tune FreeVideo for your device.',
    '这台电脑上的一项设置把所有显卡都对 FreeVideo 隐藏了，FreeVideo 未能自动绕过它。把报告发给我们，我们会针对你的设备专门优化。')


def _no_cuda_devices_card(summary, zh):
    title, cause, steps = (part[zh] for part in NO_CUDA_DEVICES_CARD)
    found = re.search(r'NVIDIA driver ([\w.]+) \(([^)]*)\)', summary)
    seen = fill(DETECTED_DRIVER[zh], dict(model=found[2], version=found[1])) + '\n' if found else ''
    # The launcher's own check names the variable it saw and whether the driver shows a card without it; the Torch
    # sentence in a log does neither. The card says neither the name nor the value.
    hidden = re.search(r'^CUDA devices: .*CUDA_VISIBLE_DEVICES (.+)\)[ \t\r]*$', summary, re.M)
    if hidden and hidden[1] != 'unset' and re.search(r'^CUDA devices without CUDA_VISIBLE_DEVICES: [1-9]', summary, re.M):
        steps = NO_CUDA_DEVICES_HIDDEN[zh]
    return dict(title=title, detail=seen + cause + '\n' + steps, action='', kind='gpu-no-cuda-devices')


def _startup_cause(summary, zh):
    """What the page service said when it quit: the exit code, the custom node that last failed to load and, when it is a
    known one, the last error as a sentence. The raw error line is not shown on the card."""
    code = re.search(r'^Process exit code: (-?\d+)', summary, re.M)
    errors = [line.strip() for line in summary.splitlines() if re.match(r'^[\w.]+(?:Error|Exception)\b', line.strip())]
    known = next((sentence[zh] for pattern, sentence in STARTUP_ERRORS if errors and re.search(pattern, errors[-1])), '')
    known = known.rstrip('.。')
    # ComfyUI names a custom node it could not load in either of these lines.
    nodes = re.findall(r'(?:Cannot import |\(IMPORT FAILED\): ).*?custom_nodes[\\/]([^\\/\r\n]+?)(?: module for custom nodes|\s*$)',
                       summary, re.M)
    node = nodes[-1].strip()[:80] if nodes else ''
    # A crash leaves no error line; Windows' own record names the module that failed (crash_event).
    from .crash_event import module_from, native
    module = module_from(summary)
    shown = code.group(1) if code else ''
    if code and native(int(shown)):
        # A Windows crash status reads as Windows writes it (0xC0000409); the number stays in the details.
        shown = '0x%08X' % (int(shown) & 0xFFFFFFFF)
    if zh:
        return ('FreeVideo 在启动时退出' + ('（退出码 %s）' % shown if code else '')
                + ('，自定义节点“%s”未能加载' % node if node else '')
                + ('，最后一条错误：%s。' % known if known else '。')
                + ('Windows 记录的出错模块为 %s。' % module if module else ''))
    return ('FreeVideo quit while starting' + (' (exit code %s)' % shown if code else '')
            + ('. The custom node "%s" did not load' % node if node else '')
            + ('. Last error: %s.' % known if known else '.')
            + (' Windows recorded %s as the module that failed.' % module if module else ''))


def _stopped_on_missing_module(text):
    """ComfyUI itself stopped on an import, not a custom node that logged one and loaded on. A library that found no memory
    to load is there: repairing changes nothing."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [i for i, line in enumerate(lines) if re.match(r'^[\w.]+(?:Error|Exception)\b', line)]
    return bool(errors) and bool(re.match(r'^(?:ModuleNotFoundError|ImportError): (?:No module named|DLL load failed)',
                                          lines[errors[-1]])) \
        and not re.search(r'paging file is too small|页面文件太小|WinError 1455', lines[errors[-1]]) \
        and not any('for custom nodes' in line for line in lines[errors[-1] + 1:])


def _stopped_on_application_control(text):
    """The import ComfyUI stopped on was refused by Windows, so reinstalling the package changes nothing."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    errors = [i for i, line in enumerate(lines) if re.match(r'^[\w.]+(?:Error|Exception)\b', line)]
    return bool(errors) and bool(re.search(APPLICATION_CONTROL, lines[errors[-1]])) \
        and not any('for custom nodes' in line for line in lines[errors[-1] + 1:])


def _without_ready_curl_diagnostics(text):
    """Ignore successful tool checks only when matching failure guidance.

    Candidate failures can be normal (e.g. Sysnative from a 64-bit process).
    The complete diagnostics stay in the caller's retained and copied output.
    """
    lines = []
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith('{'):
            try:
                report = json.loads(line)
            except ValueError:
                pass
            else:
                if isinstance(report, dict) and report.get('event') == 'curl_diagnostic' and report.get('status') == 'ready':
                    continue
        lines.append(line)
    return ''.join(lines)


def model_mismatch_package(value, zh=False):
    """Keep only the package's display name before diagnostic paths are redacted."""
    from .model_repair import MISMATCH_PATH
    from .offline_packages import pack_title
    paths = re.findall(MISMATCH_PATH + r': ([^\r\n]+)', str(value))
    return pack_title(paths[-1], zh) if paths else pack_title('models/encoder/', zh)


# The missing-driver card's text when the system's list of graphics adapters says more. Each is a title pair, then an
# action pair, then the action when FreeVideo is starting, whose button is "Retry launch" (card_text picks).
# Shown instead of the missing-driver card when the system lists no NVIDIA graphics card. It names no button.
UNSUPPORTED_VENDOR = (
    ('No NVIDIA graphics card was found', '未找到 NVIDIA 显卡'),
    ('FreeVideo requires an NVIDIA RTX 30 series or newer graphics card, including professional cards of the same '
     'generation, with 8 GB of graphics memory or more recommended. It also runs on Macs with Apple silicon. '
     'The graphics card in this computer cannot run FreeVideo.',
     'FreeVideo 需要 NVIDIA RTX 30 系列或更新的显卡（含同代专业卡，建议显存 8 GB 以上），或 Apple 芯片的 Mac。'
     '这台电脑的显卡无法运行 FreeVideo。'))

# The system lists an NVIDIA card but no driver answers.
DRIVER_FOR_LISTED_CARD = (
    ('No driver is installed for the NVIDIA graphics card', 'NVIDIA 显卡未安装驱动'),
    ('Install the NVIDIA driver, version 580 or newer, restart the computer, then click "Retry installation".',
     '请安装 580 或以上版本的 NVIDIA 显卡驱动，重启电脑后点击“重试安装”。'),
    ('Install the NVIDIA driver, version 580 or newer, restart the computer, then click "Retry launch".',
     '请安装 580 或以上版本的 NVIDIA 显卡驱动，重启电脑后点击“重试启动”。'))

# Windows lists the card under the model name its NVIDIA driver wrote, so a driver is installed, yet none answers.
DRIVER_NOT_WORKING = (
    ('The NVIDIA graphics driver is not working', 'NVIDIA 显卡驱动未正常工作'),
    ('Reinstall the NVIDIA driver, version 580 or newer, restart the computer, then click "Retry installation".',
     '请重新安装 580 或以上版本的 NVIDIA 显卡驱动，重启电脑后点击“重试安装”。'),
    ('Reinstall the NVIDIA driver, version 580 or newer, restart the computer, then click "Retry launch".',
     '请重新安装 580 或以上版本的 NVIDIA 显卡驱动，重启电脑后点击“重试启动”。'))


def step_title(en, zh):
    """The step's name (English, Chinese) in a title made from STEP_UNFINISHED; None for any other text."""
    found = [re.fullmatch(re.escape(text).replace('%s', '(.+)'), title) for text, title in zip(STEP_UNFINISHED, (en, zh))]
    return (found[0][1], found[1][1]) if all(found) else None


def card_text(card, zh, launch=False):
    """(title, action) of one of the tables above in one language; launch: FreeVideo is starting."""
    action = card[2] if launch and len(card) > 2 else card[1]
    return card[0][zh], action[zh]


# What each download source returned, as one short line per host and route on
# the failure card. The full lines stay in the copied error and the report.
SOURCE_REASONS = {
    'timeout': ('Connection timed out', '连接超时'),
    'dns': ('Host name could not be resolved', '无法解析域名'),
    'refused': ('Connection refused', '连接被拒绝'),
    'connect': ('Could not connect', '无法连接'),
    'reset': ('Connection interrupted', '连接中断'),
    'unreachable': ('Network unreachable', '网络不可达'),
    'proxy': ('Proxy connection failed', '代理连接失败'),
    'tls': ('Certificate check failed', '证书验证失败'),
    'http': ('Server returned HTTP {status}', '服务器返回 HTTP {status}'),
    'disk-full': ('Not enough disk space', '磁盘空间不足'),
    'write': ('Could not write the file', '无法写入文件'),
    'access-denied': ('Access denied, possibly by security software', '访问被拒绝，可能被安全软件拦截'),
    'file-in-use': ('A file is in use by another program', '文件被其他程序占用'),
    'no-progress': ('No data received for a long time', '长时间没有收到数据'),
    'slow': ('Download too slow', '下载速度过低'),
    'integrity': ('File checksum did not match', '文件校验不符'),
    'size': ('File size did not match', '文件大小不符'),
    'incomplete': ('Connection interrupted', '连接中断'),       # what came is the file's, only not all of it
    'web-page': ('The source returned a web page instead of the file', '下载源返回的是网页，不是文件'),
    'no-resume': ('Resume not supported', '不支持续传'),
    'faster-source': ('Dropped for a faster source', '速度较慢，已换用其他源'),
    'redirect': ('Redirect refused', '重定向被拒绝'),
    # network.GIT_REWRITE_MESSAGE: a url.<address>.insteadOf rule of this computer took the address FreeVideo needs.
    'git-rewrite': ("Address rewritten by this computer's Git settings", '地址被这台电脑的 Git 设置改写'),
    'exit': ('Exit code {code}', '退出代码 {code}'),
    'other': ('Other error', '其他错误'),
}
SOURCE_ROUTES = {'direct': ('direct', '直连'), 'inherited': ('current connection', '当前连接')}
# network.PROXY_FROM: where the current connection's proxy came from, shown beside the route.
SOURCE_PROXY_FROM = {'proxy from environment variables': ('proxy environment variables', '代理环境变量'),
                     'proxy from system settings': ('system proxy', '系统代理'),
                     'proxy from FreeVideo settings': ('proxy set in FreeVideo', 'FreeVideo 设置里的代理'),
                     'proxy from Git settings': ('Git proxy setting', 'Git 代理设置')}
# Every try through the current connection failed reaching a proxy on this computer itself: nothing listens there.
PROXY_NOT_RUNNING = ('FreeVideo could not connect to the network. Check the network connection, then try again.',
                     'FreeVideo 无法连接网络。请检查网络连接后重试。')
_LOCAL_PROXY = re.compile(r'\b(?:via|connect to) \[?(?:127(?:\.\d{1,3}){3}|localhost|::1)\]?(?![\w.-])', re.I)
SOURCE_CUSTOM = ('custom source', '自定义源')
SOURCE_CARD_LINES = 6
_SOURCE_LINE = re.compile(r'^\s*- (?P<source>[^/\s]+)/(?P<route>[^\s:(]+)(?: \((?P<host>[^)\s]*)\))?: '
                          r'(?P<cls>[\w-]+)(?P<rest>.*)$')


SETUP_TOOL_DOWNLOAD = 'setup-tool-download'


def _sources_block(text):
    """(text without the "Sources tried" block, its source lines)."""
    found = re.search(r'\nSources tried(?: for [^\n:]{1,80})?:\n', text)
    if not found:
        return text, []
    head, tail = text[:found.start()], text[found.end():]
    lines = tail.split('\n')
    count = next((i for i, line in enumerate(lines) if not line.startswith('  - ')), len(lines))
    rest = '\n'.join(lines[count:])
    return head + ('\n' + rest if rest.strip() else ''), lines[:count]


def source_lines(lines, zh=False):
    """One short line per host and route: what failed and how long it took."""
    rows = {}
    for line in lines:
        found = _SOURCE_LINE.match(line)
        if not found:
            continue
        rest = found['rest']
        status = re.search(r'\bHTTP (\d{3})\b|\b(?:error|status)\D{0,4}([1-5]\d\d)\b', rest)
        code = re.search(r'\bexit (-?\d+)\b|\(exit code (-?\d+)\)|\bcurl-(\d+)\b', rest)
        seconds = re.search(r', (\d+(?:\.\d+)?) s(?::|$)', rest)
        name = found['cls'] if found['cls'] in SOURCE_REASONS else 'other'
        if name == 'http' and not status:
            name = 'other'
        if name == 'exit' and not code:
            name = 'other'
        reason = SOURCE_REASONS[name][zh].format(status=status and (status[1] or status[2]),
                                                 code=code and next(filter(None, code.groups()), ''))
        host = found['host'] or (SOURCE_CUSTOM[zh] if found['source'].startswith('user') else found['source'])
        route = SOURCE_ROUTES.get(found['route'], (found['route'],) * 2)[zh]
        origin = next((names for text, names in SOURCE_PROXY_FROM.items() if ', ' + text + ',' in rest), None)
        if origin:
            route += ('（%s）' if zh else ' (%s)') % origin[zh]
        if seconds:
            value = float(seconds[1])
            value = ('%.1f' % value) if value < 10 else '%d' % round(value)
            reason += ('（%s 秒）' if zh else ' (%s s)') % value
        rows.pop((host, route), None)
        rows[host, route] = ('%s · %s：%s' if zh else '%s · %s: %s') % (host, route, reason)
    return list(rows.values())[-SOURCE_CARD_LINES:]


# The installed-but-not-running card when Windows says why the NVIDIA card does not run (device_status.nvidia_state):
# a title pair and an action pair for each state. The driver that did not start keeps the words of DRIVER_NOT_WORKING.
NVIDIA_DEVICE_CARDS = {
    'disabled': (
        ('The NVIDIA graphics card is disabled', 'NVIDIA 显卡已被禁用'),
        ('Open Device Manager, right-click the NVIDIA graphics card under "Display adapters", choose "Enable device", '
         'then click "Retry installation".',
         '请打开设备管理器，在“显示适配器”下右键点击 NVIDIA 显卡，选择“启用设备”，然后点击“重试安装”。')),
    'failed': (
        ('The NVIDIA graphics driver is not working', 'NVIDIA 显卡驱动未正常工作'),
        ('Reinstall the NVIDIA driver, version 580 or newer, restart the computer, then click "Retry installation".',
         '请重新安装 580 或以上版本的 NVIDIA 显卡驱动，重启电脑后点击“重试安装”。')),
    'absent': (
        ('The NVIDIA graphics card is not available right now', 'NVIDIA 显卡当前不可用'),
        ('Windows does not detect the NVIDIA graphics card right now. If the computer maker\'s control app sets a graphics '
         'mode, such as integrated graphics only, switch to a mode that uses the NVIDIA card; if the card is external, make '
         'sure it is connected. Then restart the computer and click "Retry installation".',
         'Windows 当前检测不到 NVIDIA 显卡。如果电脑厂商的控制软件设置了显卡模式（例如仅使用集成显卡），请切换到使用 NVIDIA 显卡的模式；'
         '如果是外接显卡，请确认已连接。然后重启电脑，点击“重试安装”。')),
}

# Graphics card families that all predate compute capability 8.0 (Ampere), by the name the driver reports.
BELOW_COMPUTE_FLOOR = re.compile(
    r'\b(?:GeForce\s+)?(?:GT|GTS|GTX)\s*\d'            # GeForce 8 to GTX 16 series, including GT 730
    r'|\bGeForce\s+(?:RTX\s*)?20[0-46-9]0\b'            # RTX 20 series (Turing); the laptop RTX 2050 is Ampere and stays supported
    r'|\bGeForce\s+(?:8|9|2|3)\d{2,3}\s*(?:GT|GS|M)?\b'  # older numbered GeForce cards
    r'|\bTITAN\s*(?:X|V|Xp|RTX|Black|Z)?\b'
    r'|\bQuadro\s+(?:RTX\s*)?[KMPT]?\d'
    r'|\bTesla\s+[KMPVT]\d'
    r'|\bGeForce\s+MX\s*(?:[1-4]\d0|550)\b'            # MX110 to MX550; the MX570 is Ampere and stays supported
    r'|\bNVS\s*\d', re.I)

# Card lines made with values. The launcher looks each line of a card up in the interface language's file; a line made
# with values is found by the pair it was made from (launcher_session.Session._paired), and the files keep the {names}.
DETECTED_DRIVER = ('Detected: {model}, driver {version}', '检测到：{model}，驱动 {version}')
DETECTED = ('Detected: {model}', '检测到：{model}')
DETECTED_TWO = ('Detected: {first}, {second}', '检测到：{first}、{second}')
INSTALLED_DRIVER = ('Installed driver: {version}', '当前驱动版本：{version}')
IN_USE_BY = ('In use by: {name}. Close and try again.', '占用文件的程序：{name}。关闭后再重试。')
# Too little disk space, and a disk that is gone: what there is, then what to do. The key beside them has a name of its own by
# what is tried again, so it is not named here.
DISK_ROOM = ('Need {need}; {free} available.', '需要 {need}，可用 {free}。')
DISK_FREE_UP = ('Free up another {short}, then try again.', '请再释放 {short} 后重试。')
DISK_FREE_UP_OR_MOVE = ('Free up another {short} and try again, or install on another disk.', '请再释放 {short} 后重试，或者改装到其他硬盘。')
DISK_AWAY_TITLE = ('The disk is not connected', '这块硬盘没有连接')
DISK_CONNECT = ('Connect "{name}", then try again.', '请接上“{name}”后重试。')
DISK_CONNECT_OR_MOVE = ('Connect "{name}" and try again, or install on another disk.', '请接上“{name}”后重试，或者改装到其他硬盘。')
# The lines of a GPU check that failed: the check's own text, and the pair a person reads for it.
GPU_CHECK_STEP = ('Failed step: GPU check (exit code {code})', '失败步骤：GPU 检查（退出码 {code}）')
GPU_CHECK_FOLDER = ('A required folder is missing ({name}): {path}', '缺少必需的文件夹（{name}）：{path}')
GPU_CHECK_LINES = (
    (r'Failed step: kernels \(exit code (?P<code>[^)]*)\)', GPU_CHECK_STEP),
    (r'Required linear kernel did not pass\.', ('A required GPU check did not pass.', '显卡必需的运算检查没有通过。')),
    (r'No attention backend passed\.', ('The GPU acceleration check did not pass.', '显卡加速检查没有通过。')),
    (r'Required path missing \((?P<name>[^)]*)\): (?P<path>.+)', GPU_CHECK_FOLDER))
VALUE_LINES = (DETECTED_DRIVER, DETECTED, DETECTED_TWO, INSTALLED_DRIVER, IN_USE_BY, GPU_CHECK_STEP, GPU_CHECK_FOLDER,
               DISK_ROOM, DISK_FREE_UP, DISK_FREE_UP_OR_MOVE, DISK_CONNECT, DISK_CONNECT_OR_MOVE)
# The title of a card that names the step; the name is itself a pair, so the two are looked up one by one (step_title).
STEP_UNFINISHED = ('The step "%s" did not finish', '“%s”这一步未完成')
# A card found only in the PCI list has no model name: the line names it in words of the interface language.
DETECTED_NVIDIA = ('Detected: NVIDIA graphics card', '检测到：NVIDIA 显卡')


PERMISSION_ACTION_MAC = (
    'Make sure this account can write to the FreeVideo install location. On a Mac, also open '
    'System Settings \u203a Privacy & Security \u203a Files and Folders and allow FreeVideo to access that folder. '
    'Then try again.',
    '请确认当前账户可以写入 FreeVideo 的安装位置。在 Mac 上，还请打开“系统设置 \u203a 隐私与安全性 \u203a 文件和文件夹”，'
    '允许 FreeVideo 访问该文件夹，然后重试。')
PERMISSION_ACTION_OTHER = (
    'Make sure this account can write to the FreeVideo install location, then try again.',
    '请确认当前账户可以写入 FreeVideo 的安装位置，然后重试。')
# The System Settings step is a Mac step: Windows and Linux are not told to open it.
PERMISSION_ACTION = PERMISSION_ACTION_MAC if sys.platform == 'darwin' else PERMISSION_ACTION_OTHER


DOWNLOAD_INTERRUPTED = (
    ('Download interrupted', '下载已中断'),
    ('Check your network or change the source or connection mode in Settings → Downloads, then retry.',
     '检查网络，或在“设置 → 下载”中切换下载源、连接模式后重试。'))

# A source answered with another file than the one asked for (its checksum or size), and no other source had the right one. By what
# the others did: away, or wrong as well; `one` where only one source was asked, as the connection mode has it.
WRONG_FILE_TITLE = ('The download source sent the wrong file', '下载源给的文件不对')
WRONG_FILE = {
    'one': (WRONG_FILE_TITLE, ('Check your network or proxy, or change the connection mode in Settings → Downloads, then retry.',
                               '检查网络或代理，或在“设置 → 下载”中切换连接模式后重试。')),
    'some': (WRONG_FILE_TITLE, ('The other sources could not be reached. Check your network or proxy, or change the connection mode in '
                                'Settings → Downloads, then retry.',
                                '其他下载源连不上。检查网络或代理，或在“设置 → 下载”中切换连接模式后重试。')),
    'all': (('Every download source sent the wrong file', '所有下载源给的文件都不对'),
            ('Other downloaded files are kept. Send us the report and we\'ll tune FreeVideo for your device.',
             '其他已下载的文件会保留。把报告发给我们，我们会针对你的设备专门优化。')),
}
_NOT_REACHED = {'timeout', 'dns', 'refused', 'connect', 'reset', 'unreachable', 'proxy', 'tls', 'no-progress', 'slow', 'incomplete'}


def wrong_file(lines):
    """Which of WRONG_FILE the sources tried come to; '' where something else stood in the way of one of them."""
    sources = {}
    for found in filter(None, map(_SOURCE_LINE.match, lines)):
        sources.setdefault(found['source'], set()).add(found['cls'])
    others = [classes for classes in sources.values() if not classes & {'integrity', 'size'}]
    if len(others) == len(sources) or any(classes - _NOT_REACHED for classes in others):
        return ''
    return 'some' if others else 'all' if len(sources) > 1 else 'one'


# A source answered, but its certificate was refused: a wrong clock, or a program that opens HTTPS connections with a
# certificate of its own. A revocation check that found no server is a network failure, and a handshake alone says nothing.
CERTIFICATE_REFUSED = re.compile(
    r'certificate (?:problem|verify failed|verify result|verification failed|has expired|is not yet valid|chain was issued)|'
    r'SSL certificate OpenSSL verify result|(?:invalid peer|self[- ]signed|local issuer) certificate|'
    r'certificate not trusted|no alternative certificate subject name|\bCERT_TRUST_IS_UNTRUSTED_ROOT\b|'
    r'\bSEC_E_(?:UNTRUSTED_ROOT|CERT_EXPIRED|CERT_UNKNOWN|WRONG_PRINCIPAL)\b|\bcurl-60\b|\bcurl: \(60\)', re.I)
# What else ends a download, as curl, Git, uv, pip and the model check (prepared_model.preflight_reason) write it.
OTHER_DOWNLOAD_REASON = re.compile(
    r'time(?:d[ -]?)?out|could not resolve|DNS lookup failed|failed to connect|connection (?:was )?(?:refused|reset|closed|aborted)|'
    r'handshake failed|SSL_ERROR_SYSCALL|unexpected eof|CRYPT_E_\w+|too many redirects|\bHTTP (?:error )?[45]\d\d\b', re.I)


def certificate_refused(text, lines):
    """Whether the last source tried refused its certificate: an earlier one that did is not why the download ended."""
    if lines:
        return bool(CERTIFICATE_REFUSED.search(lines[-1]))
    last = lambda pattern: max((found.start() for found in pattern.finditer(text)), default=-1)
    return last(CERTIFICATE_REFUSED) > last(OTHER_DOWNLOAD_REASON)


CERTIFICATE_FAILED = (
    ('The security certificate of a download source could not be verified', '下载源的安全证书未能通过验证'),
    ('Check that the date and time of this computer are correct, then retry. If it happens again, check whether security '
     'software or a proxy inspects HTTPS connections, or change the source or connection mode in Settings → Downloads.',
     '请检查这台电脑的日期和时间是否正确，然后重试。如果仍然出现，请检查安全软件或代理是否在扫描 HTTPS 连接，'
     '或在“设置 → 下载”中切换下载源、连接模式。'))


def away_drive(text):
    """The Windows drive ('E:') that an error says is not there, or ''."""
    found = re.search(DRIVE_AWAY, str(text or ''))
    return (found[1] or found[2]).upper() if found else ''


def launcher_failure(value, *, zh=False, **options):
    """Short guidance; a download that failed on every source also lists what each source returned."""
    text, lines = _sources_block(str(value)) if value else ('', [])
    if not lines:
        return _launcher_failure(value, zh=zh, certificate=certificate_refused(text, lines), **options)
    # The source lines never change which guidance applies, except where no other source can help: a full disk, and a
    # file of this computer that every source stopped at (refused, or in use), which is no matter of the network.
    classes = {found['cls'] for found in map(_SOURCE_LINE.match, lines) if found}
    if 'disk-full' in classes:
        text += '\nNot enough disk space'
    wrong = wrong_file(lines)
    if wrong:
        text += '\nWrong file from the download source: ' + wrong
    failure = _launcher_failure(text, zh=zh, certificate=certificate_refused(text, lines), **options)
    if failure.get('kind') == 'download' and classes and classes <= {'access-denied', 'file-in-use'}:
        failure = _launcher_failure('being used by another process' if 'file-in-use' in classes else 'Access is denied', zh=zh, **options)
    if wrong and failure.get('kind') == 'download':
        failure['wrong_file'] = wrong
    sources = source_lines(lines, zh) if failure.get('kind') != SETUP_TOOL_DOWNLOAD else []
    if sources:
        failure['sources'] = '\n'.join(sources)
    found = [m for m in map(_SOURCE_LINE.match, lines) if m and m['route'] == 'inherited']
    if found and all(m['cls'] == 'proxy' and _LOCAL_PROXY.search(m['rest']) for m in found):
        failure['detail'] = PROXY_NOT_RUNNING[zh] + ('\n' + failure['detail'] if failure.get('detail') else '')
    return failure


# The title of every card for a start that did not come up ("could not" is "未能" in every launcher card).
START_FAILED_TITLE = ('FreeVideo could not start', 'FreeVideo 未能启动')
# FreeVideo's own files for its page could not be prepared after every automatic repair (comfy_launcher_runtime
# PAGE_PREPARE_FAILED; the kind is page_environment.failure_kind). One sentence and the Retry launch key: no package,
# path or cause on the card, those stay in the details and the report.
PAGE_PREPARE_FAILED = re.compile(r'^FreeVideo could not prepare its files \((disk|permission|network|other|missing)\)\.')
PAGE_CARDS = {
    'disk': ('The disk is full, so FreeVideo could not finish preparing its files. Free some space and choose Retry launch; '
             'files already downloaded are kept.',
             '磁盘空间不足，FreeVideo 未能准备好所需的文件。请腾出空间后点“重试启动”，已下载的文件会保留。'),
    'permission': ('FreeVideo cannot write to its install location, so it could not finish preparing its files. Make sure '
                   'this account can write there, then click "Retry launch"; if this happens again, use "Repair" in the launcher settings.',
                   'FreeVideo 没有写入安装位置的权限，未能准备好所需的文件。请确认当前账户可以写入这个位置，然后点“重试启动”；'
                   '如果仍然出现，请在启动器设置中使用“修复”。'),
    'network': ('FreeVideo could not download the files it needs from any source. Check the network connection and choose '
                'Retry launch; files already downloaded are kept.',
                'FreeVideo 未能从任何下载源获取所需的文件。请检查网络连接后点“重试启动”，已下载的文件会保留。'),
    'other': ('FreeVideo could not finish preparing its files. Choose Retry launch. If this happens again, choose Report a '
              'problem to send a diagnostic report.',
              'FreeVideo 未能准备好所需的文件。请点“重试启动”；如果仍然出现，请点“提交问题”发送诊断报告。'),
}
# The installation's own Python is gone (the offline package path): where Repair can run, the card offers it and says so;
# where it cannot, the same sentence as any other preparation failure.
PAGE_MISSING_REPAIR = ('FreeVideo could not prepare the files it needs. Click "Repair".',
                       'FreeVideo 未能准备好所需的文件。请点“修复”。')
# A start that ended with no output even in a launcher opened afresh (launcher_session._recover_silent_start): one sentence.
SILENT_START_CARD = ('FreeVideo has already tried once more and still could not start. Click "Retry launch"; if this happens again, click "Report a problem".', 'FreeVideo 已自动重试一次，仍未能启动。请点“重试启动”；如果仍然出现，请点“提交问题”。')

# A start whose Python is gone (lost_python_start): what the launcher did about it by itself, and the one key.
LOST_PYTHON_TITLE = ('The FreeVideo Python environment cannot start', 'FreeVideo 的 Python 环境无法启动')
LOST_PYTHON_CARDS = {
    '': ('The Python program that FreeVideo runs on is missing. Click "Retry installation": FreeVideo sets its environment up again; '
         'your models and creations are kept.',
         '找不到 FreeVideo 运行所需的 Python 程序。请点“重试安装”，FreeVideo 会重新建立运行环境，模型和作品都会保留。'),
    'waiting': ('The Python program that FreeVideo runs on is missing. When the current task ends, FreeVideo sets its environment up '
                'again by itself; your models and creations are kept.',
                '找不到 FreeVideo 运行所需的 Python 程序。当前任务结束后，FreeVideo 会自动重新建立运行环境，模型和作品都会保留。'),
    'unfinished': ('The Python program that FreeVideo runs on is missing, and setting the environment up again did not finish. '
                   'Click "Retry installation" to continue; your models and creations are kept.',
                   '找不到 FreeVideo 运行所需的 Python 程序，自动重新安装没有完成。请点“重试安装”继续，模型和作品都会保留。'),
    'again': ('FreeVideo has already set its environment up again once, and the Python program it runs on is missing again. '
              'Click "Retry installation"; if this happens again, click "Report a problem".',
              'FreeVideo 已自动重新安装过一次，但运行所需的 Python 程序再次缺失。请点“重试安装”；如果仍然出现，请点“提交问题”。'),
}

# The page service ended because this computer does not get through to itself (loopback.ensure).
LOOPBACK_CARD = (("FreeVideo cannot connect to this computer's own address", 'FreeVideo 无法连接本机地址'),
                 ("The FreeVideo page uses 127.0.0.1, this computer's own address, and cannot connect to it. Usually a proxy, VPN or "
                  'firewall blocks it. Allow FreeVideo (it may be listed as Python) to connect to 127.0.0.1 in that program, then '
                  'click "Retry launch"; if this happens again, click "Report a problem".',
                  'FreeVideo 的页面使用本机地址 127.0.0.1，现在连接不上，通常是被代理、VPN 或防火墙拦截了。请在该程序中允许 FreeVideo'
                  '（可能显示为 Python）连接 127.0.0.1，然后点“重试启动”；如果仍然出现，请点“提交问题”。'))

# Starting an installed or offline FreeVideo: the launcher's button is "Retry launch", not "Retry installation".
LAUNCH_ACTIONS = {
    # The card has no retry key: its driver page opens NVIDIA's site and the window checks again when it comes back.
    'gpu-driver-old': ('Click "Open driver download page" and update the NVIDIA driver to version 580 or newer. When you come back to this window, FreeVideo checks again by itself.',
                       '请点“打开驱动下载页”，将 NVIDIA 显卡驱动更新到 580 或以上版本。回到这个窗口后，FreeVideo 会自动重新检查。'),
    'gpu-driver-missing': ('If this computer has an NVIDIA graphics card, install NVIDIA driver 580 or newer, '
                           'restart the computer, then click "Retry launch".',
                           '如果这台电脑有 NVIDIA 显卡，请安装 580 或以上版本的 NVIDIA 显卡驱动，重启电脑后点击“重试启动”。'),
}

# A setup that was stopped is no failure: this launcher stopped it (the Stop button, or closing the launcher), Windows signed
# out or shut down, or something else sent it a stop signal. Completed files are kept and "Check & resume" continues.
# The title already says it stopped, so a plain stop does not say it again; the card is neutral, not an error.
SETUP_STOPPED_TITLE = ('Installation stopped', '安装已停止')
SETUP_STOPPED = {
    'setup-stopped': ('Completed files are kept; select Check & resume to continue.',
                      '已完成的文件会保留，点“检查并继续”可继续安装。'),
    'setup-stopped-session': ('Installation stopped when Windows signed out or restarted. Completed files are kept; '
                              'select Check & resume to continue.',
                              '安装因 Windows 注销或重启而停止。已完成的文件会保留，点“检查并继续”可继续安装。'),
}
# The first install's process went away without a word (engine_install 'stopped'): this is the first line of that failure.
# Nobody stopped it and none of its steps failed, so its card names no step and asks for the report.
CUT_OFF = 'The installation ended without a result'
SETUP_CUT_OFF_TITLE = ('The installation was interrupted', '安装已中断')
SETUP_CUT_OFF = ('Completed files are kept. Click "Continue install" to go on. If it is interrupted again, click "Report a problem".',
                 '已完成的文件会保留，点“继续安装”可接着安装。如果再次中断，请点“提交问题”。')
# The label of a step whose process said how it ended and not which step that was.
UNKNOWN_STEP = 'unknown'
UNKNOWN_STEP_FAILED = ('This step did not finish. Try again; if it keeps failing, report the problem.', '这一步未完成。请重试；仍然失败请提交问题。')
_SETUP_INTERRUPTED = re.compile(r'^(?:KeyboardInterrupt: )?Setup interrupted by signal \d+(?:; Windows console event (\d+)\b.*)?$')


def setup_stopped(text):
    """'setup-stopped', 'setup-stopped-session' (Windows sign-out or shutdown) or '' for the first line of a failure."""
    first = next((line.strip() for line in str(text).splitlines() if line.strip()), '')
    if first in ('Stopped; files retained', 'RuntimeError: Stopped; files retained'):
        return 'setup-stopped'
    found = _SETUP_INTERRUPTED.match(first)
    if not found:
        return ''
    return 'setup-stopped-session' if found.group(1) in ('5', '6') else 'setup-stopped'


def _launcher_failure(value, *, zh=False, other_disk=False, disk_name='', can_repair=False, repairs_page=False,
                      unavailable='none', model_package='', exception=None, launch=False, reuse_folders=(), crowded_folder='', offline=False,
                      certificate=False, lost_python=''):
    """Short guidance for known failures; callers retain the full error separately.

    other_disk: the launcher can offer another disk with enough room (macOS).
    disk_name: the disconnected disk the launcher found; the error's paths are redacted.
    can_repair: the launcher's Repair button can fix this installation.
    repairs_page: FreeVideo's page runs in the environment the launcher made, which Repair reinstalls.
    unavailable: why Repair is missing when it cannot run (a key of WITHOUT_REPAIR's rows).
    exception: the launcher's record of the exception behind the message (diagnostic_resources.exception_details:
        class names and errno, no text), when the message is that exception's str(); it tells an unexpected
        failure from a message the launcher wrote itself.
    launch: the failure is of starting FreeVideo, whose button is "Retry launch" (LAUNCH_ACTIONS).
    reuse_folders: the folders the person added under "Reuse models" on the Models page; one of them that held too much to
        check can be removed there.
    crowded_folder: that folder as the unredacted error names it; the card shows it whole (the text handed in is redacted).
    offline: the failure is of preparing offline packages, which download nothing: the folder cannot be skipped there.
    lost_python: how far setting a lost Python up again by itself got (a key of LOST_PYTHON_CARDS).
    certificate: a source of the "Sources tried" block, which is not in the text handed in, had its certificate refused.
    """
    if not value:
        return dict(title='', detail='', action='', kind='')
    text = _without_kernel_check_lines(_without_ready_curl_diagnostics(str(value)))
    # Match only the cause position, never an echoed input or a log line below it.
    # Holder diagnostics follow this exact cause; they are not part of its signature.
    causes = [line.strip() for line in text.splitlines() if line.strip()]
    index = 1 if causes and re.fullmatch(r'FreeVideo generation failed(?: \(exit -?\d+\))?', causes[0]) else 0
    cause = re.sub(r'^(?:[A-Za-z_][\w.]*(?:Error|Exception)):\s*', '', causes[index]) if len(causes) > index else ''
    if cause == ENGINE_BUSY:
        own = next((line.strip()[len(OWN_HOLDER):].split(',')[0].strip() for line in text.splitlines()
                    if line.strip().startswith(OWN_HOLDER)), None)
        detail = (OWN_BUSY_DETAIL[zh].replace('{task}', OWN_TASK_WORDS[own][zh]) if own in OWN_TASK_WORDS
                  else ENGINE_BUSY_DETAIL[zh])
        return dict(title=ENGINE_BUSY_TITLE[zh], detail=detail, action='', kind='engine-busy')
    # The stop note names the installation's Check & resume; a launch failure keeps its own card and Retry launch.
    stopped = '' if launch else setup_stopped(text)
    if stopped:
        return dict(title=SETUP_STOPPED_TITLE[zh], detail=SETUP_STOPPED[stopped][zh], action='', kind=stopped)
    if not launch and cause.startswith(CUT_OFF):
        # Before every cause below: what the log says before its end is no reason for it.
        return dict(title=SETUP_CUT_OFF_TITLE[zh], detail=SETUP_CUT_OFF[zh], action='', kind='setup-interrupted')
    crowded = re.search(MODEL_FOLDER_CROWDED, text, re.M)
    if crowded:
        folder = crowded_folder or crowded.group(1).strip()
        same = lambda path: os.path.normcase(os.path.normpath(str(path)))
        removable = same(folder) in {same(path) for path in reuse_folders or ()}
        if offline:
            detail = MODEL_FOLDER_CROWDED_OFFLINE_REUSED if removable else MODEL_FOLDER_CROWDED_OFFLINE_PACKAGE
        else:
            detail = MODEL_FOLDER_CROWDED_REUSED if removable else MODEL_FOLDER_CROWDED_FOUND
        return dict(title=MODEL_FOLDER_CROWDED_TITLE[zh], kind='model-folder-crowded', folder=folder, removable=removable,
                    offline=bool(offline), detail=detail[zh], action='')
    drive = away_drive(text)
    if drive:
        return dict(title=DISK_AWAY_TITLE[zh], kind='disk-missing', detail='', disk=drive,
                    action=DISK_CONNECT_OR_MOVE[zh].replace('{name}', drive))
    from .offline_errors import alias_failure, guidance
    if alias_failure(text):
        return dict(title=guidance('title', zh), detail=guidance('runtime-alias', zh),
                    action='', kind='runtime-alias')
    summary = text.partition(STEP_OUTPUT)[0]
    from .comfy_launcher_runtime import OlderLauncher
    # Controller and offline Importer retain strings; direct callers keep the exception.
    downgrade = re.search(r'This launcher \(([^\r\n]*?)\) is older than the installed FreeVideo '
                          r'\(([^\r\n]*?)\); nothing was changed\.', summary)
    if isinstance(value, OlderLauncher) or downgrade:
        launcher, installed = ((value.launcher_label, value.installed_label)
                               if isinstance(value, OlderLauncher) else downgrade.groups())
        if launcher and installed:
            detail = (f'已安装的 FreeVideo 是 {installed}，这个启动器是 {launcher}。' if zh else
                      f'The installed FreeVideo is {installed} and this launcher is {launcher}. ')
        else:
            detail = ('已安装的 FreeVideo 比这个启动器新。' if zh else
                      'The installed FreeVideo is newer than this launcher. ')
        detail += ('为避免把 FreeVideo 换回旧版本，这次没有继续，已安装的文件均未改动。'
                   '请从桌面快捷方式打开 FreeVideo，或下载最新的启动器。' if zh else
                   'To avoid replacing FreeVideo with an older version, nothing was done and no installed files were changed. '
                   'Open FreeVideo from its desktop shortcut, or download the latest launcher.')
        return dict(title='启动器比已安装的 FreeVideo 旧' if zh else 'This launcher is older than the installed FreeVideo',
                    detail=detail, action='', kind='older-launcher', manual=True)
    incomplete = re.search(r'\[VERSION_INCOMPLETE ([^\]\s]+)\]', summary)
    if incomplete:
        # Going back or forward found the other version's files no longer whole; nothing was changed. The release
        # page has every version. The launcher words the title itself (the version goes in after translating).
        version = '' if incomplete[1] == '-' else incomplete[1]
        title = VERSION_INCOMPLETE[zh].replace('{version}', version) if version else VERSION_INCOMPLETE_UNNAMED[zh]
        return dict(title=title, detail=VERSION_INCOMPLETE_NEXT[zh], action='', kind='version-incomplete', version=version, manual=True)
    blocked = re.search(r'\[UPDATE_START_BLOCKED ([\w-]+)\]', summary)
    if blocked:
        # launcher_update.LauncherStartBlocked: the update is downloaded and this launcher keeps working; a folder
        # someone can write to has nothing to do with it. The session adds the folder of the downloaded launcher.
        cause = UPDATE_START_BLOCKED.get(blocked[1], UPDATE_START_BLOCKED['denied'])
        # reason: the card leads with the releases page when waiting or starting the same file again will not help.
        then = UPDATE_START_BLOCKED_NEXT_RELEASE_FIRST if blocked[1] in UPDATE_START_REFUSED else UPDATE_START_BLOCKED_NEXT
        return dict(title=UPDATE_START_BLOCKED_TITLE[zh], detail=cause[zh] + '\n' + then[zh],
                    action='', kind='update-start-blocked', manual=True,
                    reason=blocked[1] if blocked[1] in UPDATE_START_BLOCKED else 'denied')
    python_blocked = re.search(r'\[PYTHON_FILE_BLOCKED ([\w-]+)\]', text)
    if python_blocked:
        # windows_blocked.python_file_message (setup) and freevideo.ps1: Windows did not let setup write a Python file,
        # already tried again after short waits. Leads before the step's other lines (a timed-out source, a 403).
        reason = python_blocked[1] if python_blocked[1] in PYTHON_FILE_BLOCKED else 'denied'
        title = PYTHON_FILE_BLOCKED_TITLE.get(reason, PYTHON_FILE_BLOCKED_TITLE['default'])
        return dict(title=title[zh], detail=PYTHON_FILE_BLOCKED[reason][zh] + '\n' + PYTHON_FILE_BLOCKED_NEXT[reason][zh],
                    action='', kind='python-file-blocked', reason=reason)
    from .model_repair import MISMATCH, FAILURE_TITLE, CHANGED_TITLE, CHANGED_REPAIR
    mismatches = re.findall(MISMATCH + r': ([^\r\n]+)', text)
    bundled_models = re.findall(r'Bundled (?:file failed verification|model file has incorrect size): (models/[^\r\n]+)', summary)
    if mismatches or bundled_models:
        rows = WITHOUT_REPAIR['model-mismatch']
        action = MODEL_MISMATCH_RETRY[zh] if can_repair else rows.get(unavailable, rows['none'])[zh]
        failure = dict(title=FAILURE_TITLE[zh], detail='', kind='model-mismatch', action=action)
        if not can_repair and unavailable in ('offline', 'bundled'):
            # The way out is by hand (import again, or extract again): retrying the start does not help.
            failure['manual'] = True
        return failure
    if disk_name and 'on a disk that is not connected' in summary:
        return dict(title=DISK_AWAY_TITLE[zh], kind='disk-missing', detail='',
                    action=(DISK_CONNECT_OR_MOVE if other_disk else DISK_CONNECT)[zh].replace('{name}', disk_name))
    if re.search(r'Mac GPU check did not pass|Native GPU checks did not complete', summary):
        # The native check on macOS (Metal) failed: say so plainly; the report holds what it measured.
        return dict(title='这台 Mac 的 GPU 检查未通过' if zh else 'This Mac’s GPU check did not pass',
                    detail=('The graphics processor of this Mac did not pass FreeVideo’s check. '
                            'Send us the report and we\'ll tune FreeVideo for your device.',
                            '这台 Mac 的图形处理器未通过 FreeVideo 的运行检查。把报告发给我们，我们会针对你的设备专门优化。')[zh],
                    action='', kind='mac-gpu-check')
    for pattern, kind, title, action in PLACE_RULES:
        if re.search(pattern, summary):
            return dict(title=title[zh], detail='', action=action[zh], kind=kind)
    disk = re.search(r'Insufficient disk space: need ([\d.]+) GiB, available ([\d.]+) GiB, short ([\d.]+) GiB', summary, re.I)
    if disk:
        if sys.platform == 'darwin':
            # In Finder's units, so the numbers match what it shows for the disk.
            from .disk_space import size_text
            sizes = tuple(size_text(float(value) * 2**30) for value in disk.groups())
        else:
            sizes = tuple('%s GiB' % value for value in disk.groups())
        # The figures and what to do go on their own lines, so a narrow window breaks between them.
        detail = '\n'.join((DISK_ROOM[zh].replace('{need}', sizes[0]).replace('{free}', sizes[1]),
                            (DISK_FREE_UP_OR_MOVE if other_disk else DISK_FREE_UP)[zh].replace('{short}', sizes[2])))
        return dict(title='磁盘空间不足' if zh else 'Not enough disk space', kind='disk', detail=detail,
                    action='')
    found = PAGE_PREPARE_FAILED.match(text)
    if found:
        if found.group(1) == 'missing':
            # Repair is on this card only where the launcher can run it (REPAIR_KINDS); elsewhere the general sentence.
            detail = (PAGE_MISSING_REPAIR if can_repair else PAGE_CARDS['other'])[zh]
            return dict(title=START_FAILED_TITLE[zh], detail=detail, action='', kind='page-files-missing')
        return dict(title=START_FAILED_TITLE[zh], detail=PAGE_CARDS[found.group(1)][zh], action='', kind='page-files')
    # A block by Windows' application control is not a missing file: its own card applies (rules below).
    if lost_python_start(text):
        tail = dict(bundled=_BUNDLED_TAIL, offline=_OFFLINE_TAIL).get(unavailable) if not can_repair else None
        return dict(title=LOST_PYTHON_TITLE[zh], detail=tail[zh] if tail else LOST_PYTHON_CARDS[lost_python][zh], action='',
                    kind='environment-python-orphaned')
    if text.startswith('FreeVideo could not start.') and not _stopped_on_application_control(summary):
        from .loopback import BLOCKED
        if BLOCKED in summary:
            return dict(title=LOOPBACK_CARD[0][zh], detail=LOOPBACK_CARD[1][zh], action='', kind='loopback-blocked')
        if re.search(NO_CUDA_DEVICES, summary, re.M):
            return _no_cuda_devices_card(summary, zh)
        if can_repair and repairs_page and (_stopped_on_missing_module(summary) or ENVIRONMENT_FILES in summary):
            return dict(title=DEPENDENCIES[0][zh], detail='', action=DEPENDENCIES[1][zh], kind='dependencies')
        action = ('Open the details for the full log. Send us the report and we\'ll tune FreeVideo for your device.',
                  '完整日志在详情里；把报告发给我们，我们会针对你的设备专门优化。')[zh]
        # The cause and the next step are one text, as for every card: the card and the settings page show the
        # detail when the action is empty.
        return dict(title=START_FAILED_TITLE[zh],
                    detail=_startup_cause(summary, zh) + '\n' + action, action='', kind='comfy-startup')
    # A file Windows refused to load is no GPU result: the app-control guidance below applies, and the
    # code the engine adds to the message makes it recognisable in any system language.
    if ('Failed step: kernels (' in summary and not re.search(APPLICATION_CONTROL, summary) and (_a_gpu_check_passed(text) or not re.search(VC_RUNTIME, text))
            and not re.search(ORPHANED_PYTHON, summary) and not re.search(r'^Every download source failed for .*the network was unavailable$', summary, re.M)):
        # (A GPU check that failed because what it needed could not be downloaded is a network failure: guidance below.)
        detail = summary[summary.index('Failed step: kernels ('):]
        detail = detail.partition('\nRetained step log:')[0]
        # On the card the sentence comes first and the check's own words after it.
        step, *rest = detail.split('\n')
        detail = '\n'.join([step, *sorted(rest, key=lambda line: line not in STOPPED_BY)])
        for pattern, words in GPU_CHECK_LINES:
            detail = re.sub(pattern, lambda found: fill(words[zh], found.groupdict()), detail)
        action = ('Open the details for the complete results. Send us the report and we\'ll tune FreeVideo for your device.',
                  '展开详情查看完整检查结果。把报告发给我们，我们会针对你的设备专门优化。')[zh]
        return dict(title='GPU 检查未通过' if zh else 'GPU validation failed', detail=detail + '\n' + action,
                    action='', kind='kernels')
    if 'Download list error: read' in text.splitlines():
        from .model_guidance import DOWNLOAD_COPY
        return dict(title=DOWNLOAD_COPY['error_read'][zh], detail='', action='', kind='download-list-read')
    rules = (
        (r'This port is in use by another application', 'port-taken',
         ('The server port is in use', '服务端口被占用'),
         ('Another program is using this port. Change the server address in Settings, then start again.',
          '有其他程序占用了这个端口。请在设置里换一个服务地址，再重新启动。')),
        # Windows reserves whole port ranges (Hyper-V, WSL), so the ports after it may be unusable too.
        (r'This port and the next ones are in use or reserved by the system', 'port-taken',
         ('The server port cannot be used', '服务端口无法使用'),
         ('This port and the next ones are in use or reserved by the system. Change the server address in Settings, '
          'then start again.', '这个端口和后面的端口都已被占用或被系统保留。请在设置里换一个服务地址，再重新启动。')),
        # The older wording of this sentence ("The ports for LAN access are in use ...") is still recognised.
        (r'The ports for LAN access (?:and the ports after them )?are in use or reserved by the system', 'port-taken',
         ('The LAN access port cannot be used', '局域网访问的端口无法使用'),
         ('The ports for LAN access and the ports after them are in use or reserved by the system. Close the programs '
          'using these ports, then turn on LAN access again.',
          '局域网访问要用的端口和后面的端口都已被占用或被系统保留。请关闭占用这些端口的程序，再重新开启局域网访问。')),
        (r'The previous video lacks the data needed to extend it', 'continuation-missing',
         ('This video cannot be extended', '这个视频暂时不能接着生成'),
         ('Generate the previous video again, then extend it.', '请重新生成上一段视频，再接着生成。')),
        (r'The previous video is too short to extend', 'continuation-short',
         ('The previous video is too short', '上一段视频太短'),
         ('Choose a video that is at least 1.7 seconds long.', '请选择至少 1.7 秒的视频。')),
        (r'The previous video cannot be read', 'continuation-unreadable',
         ('The previous video cannot be read', '无法读取上一段视频'),
         ('Choose an MP4 video that plays normally.', '请选择能正常播放的 MP4 视频。')),
        (r"The previous video's frame rate is too low to extend", 'continuation-rate',
         ("The previous video's frame rate is too low", '上一段视频帧率太低'),
         ('Choose a video with at least 10 frames per second.', '请选择每秒至少 10 帧的视频。')),
        (r'Use the same aspect ratio as the previous video', 'continuation-size',
         ('The two videos have different aspect ratios', '两段视频的画面比例不同'),
         ('Choose a video size with the same aspect ratio as the previous video.', '请选择与上一段视频比例相同的画面大小。')),
        (r'Frame count must be 5 \+ 17n and at least 39', 'continuation-frames',
         ('Choose a supported frame count', '请选择支持的帧数'),
         ('Use 39, 56, 73, 90, or another value reached by adding 17. This includes the 22 repeated frames when extending a video.',
          '请使用 39、56、73、90 等每次增加 17 的帧数；接着生成时，这个数包含开头重复的 22 帧。')),
        (r'Extend from video cannot be used with these settings\. Extending a video needs an NVIDIA', 'continuation-route',
         ("This computer can't extend a video", '这台电脑无法接着生成视频'),
         ('Extending a video needs an NVIDIA GPU or a Mac. To make a new video, clear "Extend from video".', '接着生成视频需要 NVIDIA 显卡或 Mac。要生成新视频，请清空“接着生成”。')),
        (r'Extend from video cannot be used with these settings\. Turn on "Faster', 'continuation-passes',
         ('Extending needs the faster second pass', '接着生成需要二采加速'),
         ('Turn on "Faster second pass" and turn off the first-pass preview.', '请打开“二采加速”，并关闭先出预览。')),
        (r'audio_original_passes: ', 'audio-original-passes',
         ('This audio needs the faster second pass', '这段音频需要二采加速'),
         ('Turn on "Faster second pass" or set the audio to "Reference".', '请打开“二采加速”，或把音频改选“参考”。')),
        (r'audio_original_route: ', 'audio-original-route',
         ('"Use as is" is not available here', '这里还不能用“原样使用”'),
         ('Set the audio to "Reference".', '请把音频改选“参考”。')),
        (r'Extend from video cannot be used with these settings\. Clear either', 'continuation-refine',
         ('An extended part is made in full', '接着生成时会完整生成这一段'),
         ('Clear either "Second pass of preview" or "Extend from video".', '请清空“继续二采”或“接着生成”其中一项。')),
        (r'Extend from video cannot be used with these settings\. Use images as references', 'continuation-media',
         ('An extended part takes image references only', '接着生成时只能用图片参考'),
         ('Use images as references, and remove video, audio and pre-encoded inputs.', '参考素材只用图片，请移除视频、音频参考和预编码输入。')),
        (r'Choose an existing MP4 video using its absolute path', 'continuation-file',
         ('Choose the previous video', '请选择上一段视频'),
         ('Select an existing MP4 video generated by FreeVideo. Keep it inside FreeVideo’s output or input folder.',
          '请选择 FreeVideo 生成且仍存在的 MP4 视频，并放在 FreeVideo 的输出或输入文件夹内。')),
        # An engine update waits for a video being generated, whoever started this installation's ComfyUI.
        (r'FreeVideo is running a job, so the engine update waits', 'update-busy',
         ('A video is still generating', '还有视频正在生成'),
         ('Click Update now again when this video has finished. The video being generated is not interrupted.',
          '这个视频生成完成后，再点击“立即更新”。正在生成的视频不会被打断。')),
        # Setup or Repair never starts beside a job (a server another program started either), and Repair
        # runs into the same check, so the card offers Retry installation only.
        (r'FreeVideo is running a job\. Try again after it finishes', 'setup-busy',
         ('A video is still generating', '还有视频正在生成'),
         ('Setup stopped so that the video being generated is not interrupted. When it has finished, click "Retry installation" and confirm the installation again. Completed steps are kept.',
          '安装已停止，以免打断正在生成的视频。视频生成完成后，请点击“重试安装”，并再次确认安装。已完成的步骤会保留。')),
        # Moving the engine's editable install to the new source failed and was undone (engine_binding).
        (r'Cannot restore \S.*: ', 'update-restore-failed',
         ('The update did not finish', '这次更新未完成'),
         ('The previous version could not be confirmed as restored, so FreeVideo may not start. Click Repair to reinstall the engine environment; '
          'your models and videos are kept. The details give the reason.',
          '未能确认原来的版本已经恢复，FreeVideo 可能无法启动。点“修复”会重新安装运行环境，模型和视频都会保留；原因在详情里。')),
        (r'Editable install failed for|Editable verification failed for|The engine.s uv is missing', 'update-unfinished',
         ('The update did not finish', '这次更新未完成'),
         ('FreeVideo is back on the previous version and works as before. Click Repair to reinstall the engine environment and update again; the details give the reason.',
          'FreeVideo 已退回原来的版本，可以照常使用。点“修复”可以再次更新，原因在详情里。')),
        (r'Git \d+\.\d+ is too old to download the pinned sources', 'git-version',
         ('Git is too old', 'Git 版本过旧'),
         ('Click Retry installation; FreeVideo then installs its own Git. On macOS, update the Command Line Tools.',
          '请点击“重试安装”，FreeVideo 会改用自带的 Git；macOS 请更新命令行工具（Command Line Tools）。')),
        (r'installation from offline packages; automatic installation does not change it|'
         r'Existing dependency is not a Git checkout of the pinned source', 'offline-installation',
         ('This folder holds an offline installation', '这个位置是离线包安装'),
         ('Open it on the launch page; missing files are added under "Models".',
          '请在启动页打开这份安装，缺少的文件在“模型”里补齐。')),
        # offline_packages.inspect_archive and check_runtime_platform.
        (r'The file is not a FreeVideo offline package', 'not-offline-package',
         ('This is not a FreeVideo offline package', '这不是 FreeVideo 离线包'),
         ('Choose a FreeVideo model package or Environment ZIP.', '请选择 FreeVideo 的模型包或运行环境包（ZIP 文件）。')),
        (r'The Windows runtime package cannot be used on macOS', 'runtime-platform',
         ('This Environment ZIP is for Windows', '这个运行环境包只能用于 Windows'),
         ('Import only the model packages and continue; FreeVideo downloads the Mac environment automatically.',
          '请只导入模型包并继续安装，FreeVideo 会自动下载 Mac 的运行环境。')),
        # Carries the service's log, whose unrelated lines must not pick the card.
        (r'FreeVideo is still starting or could not load', 'comfy-nodes',
         ('FreeVideo did not finish starting', 'FreeVideo 没有启动完成'),
         ('Choose "Retry launch". Send us the report and we\'ll tune FreeVideo for your device.',
          '请点击“重试启动”。把报告发给我们，我们会针对你的设备专门优化。')),
        (r'FreeVideo is already running (?:on this computer|from another launcher)', 'comfy-restart',
         ('FreeVideo is already running', 'FreeVideo 已经在运行'),
         ('After its jobs finish, close the FreeVideo that is running, then click "Connect again".', '请等任务完成后，关闭正在运行的 FreeVideo，然后点击“重新连接”。')),
        # web/health.js lists the failed files and what to do on the page itself.
        (r'The browser page did not load FreeVideo completely|浏览器页面没有完整加载 FreeVideo', 'page',
         ('FreeVideo did not load completely in the browser', '浏览器里的 FreeVideo 没有完整加载'),
         ('The browser page names the files that failed and what to do. Follow it, then reload the page. Send us the report and we\'ll tune FreeVideo for your device.',
          '请按浏览器页面上的提示处理后刷新；把报告发给我们，我们会针对你的设备专门优化。')),
        (r'The browser has not opened FreeVideo yet|浏览器(?:尚未|还没有)打开 FreeVideo', 'page-silent',
         ('The browser has not opened FreeVideo', '浏览器尚未打开 FreeVideo'),
         ('Click “Open FreeVideo”. If the page stays blank or keeps loading, open it in a current Chrome or Edge.',
          '请点击“打开 FreeVideo”。如果页面空白或一直在加载，请用最新版 Chrome 或 Edge 打开。')),
        (r'NVIDIA driver/nvidia-smi is missing\.', 'gpu-driver-missing',
         ('No NVIDIA driver was found', '未找到 NVIDIA 显卡驱动'),
         ('If this computer has an NVIDIA graphics card, install NVIDIA driver 580 or newer, '
          'restart the computer, then click "Retry installation".',
          '如果这台电脑有 NVIDIA 显卡，请安装 580 或以上版本的 NVIDIA 显卡驱动，重启电脑后点击“重试安装”。')),
        # Setup reports an unsupported card and an old driver together; the first match is shown, and
        # a driver update cannot help a card below the hardware floor, so that card comes first.
        (r'CUDA_ARCH_UNSUPPORTED', 'gpu-architecture',
         ('This graphics card is not supported', '这张显卡不受支持'),
         ('FreeVideo requires an NVIDIA RTX 30 series or newer graphics card, including professional cards of the same '
          'generation, or a Mac with Apple silicon. This requirement does not depend on the amount of graphics '
          'memory, and a driver update cannot change it.',
          'FreeVideo 需要 NVIDIA RTX 30 系列或更新的显卡（含同代专业卡），或 Apple 芯片的 Mac。'
          '这一要求与显存大小无关，更新驱动也无法改变。')),
        # bootstrap.GPU_MEMORY_TOO_SMALL: not even the smallest video fits; a driver update would not help, so only the memory
        # is said, and setup reports no driver line with it.
        (r'This graphics card has \d+ GB of graphics memory, which is not enough for FreeVideo', 'gpu-memory',
         ('Not enough graphics memory', '显存不足'),
         ('This graphics card has {size} of graphics memory, which is not enough to run FreeVideo. 8 GB or more is recommended.',
          '这张显卡只有 {size} 显存，不够运行 FreeVideo，建议 8 GB 或以上。')),
        (r'NVIDIA driver(?: [\w.]+)?(?: \([^)]*\))? is older than 580', 'gpu-driver-old',
         ('The NVIDIA driver is too old', 'NVIDIA 显卡驱动版本过低'),
         ('Click "Open driver download page" and update the NVIDIA driver to version 580 or newer. When you come back to this window, FreeVideo checks again by itself.',
          '请点“打开驱动下载页”，将 NVIDIA 显卡驱动更新到 580 或以上版本。回到这个窗口后，FreeVideo 会自动重新检查。')),
        (r"GPU detection failed\. nvidia-smi: .*(?:exit status 9|couldn.t communicate)|cuInit failed", 'gpu-driver-not-loaded',
         ('The NVIDIA driver is installed but not running', 'NVIDIA 显卡驱动已安装但未运行'),
         ('Restart the computer, then click "Retry installation". If it still fails after the restart, reinstall the NVIDIA driver.',
          '请重启电脑后点击“重试安装”。重启后仍然失败时，请重新安装 NVIDIA 显卡驱动。')),
        (r'CUDA_CAPABILITY_UNKNOWN', 'gpu-detection',
         ('GPU information could not be read', '未能读取显卡信息'),
         ('Click Check again. Send us the report and we\'ll tune FreeVideo for your device.',
          '请点“重新检查”。把报告发给我们，我们会针对你的设备专门优化。')),
        # Windows PowerShell 5.1 itself failed to initialize (.NET), before any FreeVideo script ran.
        (r'The shell cannot be started\. A failure occurred during initialization', 'powershell-start',
         ('Windows PowerShell could not start', 'Windows PowerShell 无法启动'),
         ('FreeVideo uses Windows PowerShell to inspect this computer, but Windows PowerShell could not start. Restart the computer, then click "Retry installation". Send us the report and we\'ll tune FreeVideo for your device.',
          'FreeVideo 要用 Windows PowerShell 检查这台电脑，但 Windows PowerShell 未能启动。请重启电脑，然后点击“重试安装”。把报告发给我们，我们会针对你的设备专门优化。')),
        (r'\[CUDA_INIT_FAILED\]', 'gpu-cuda-init',
         ('CUDA could not start on this GPU', 'CUDA 未能在这张显卡上启动'),
         ('The NVIDIA driver is installed. Restart the computer, then open FreeVideo again. Send us the report and we\'ll tune FreeVideo for your device.',
          'NVIDIA 显卡驱动已安装。请重启电脑，然后重新打开 FreeVideo。把报告发给我们，我们会针对你的设备专门优化。')),
        (r'CURL_REPAIR_(?:TIMEOUT|HTTP|TLS|DNS|FAILED|PROXY_UNSUPPORTED|PROXY_MISSING|REDIRECT|SIZE|INTEGRITY)', 'download-tool-network',
         ('The download tool could not be prepared', '下载工具自动补齐失败'),
         ('Change the connection mode in Settings → Downloads, then retry. Send us the report and we\'ll tune FreeVideo for your device.',
          '请在“设置 → 下载”中切换连接模式后重试。把报告发给我们，我们会针对你的设备专门优化。')),
        (r'CURL_START_DENIED|CURL_REPAIR_STORAGE', 'download-tool-access',
         ('Windows blocked the download tool', '下载工具启动或保存被拒绝'),
         ('Check folder permissions and Windows Security protection history, then retry. Send us the report and we\'ll tune FreeVideo for your device.',
          '请检查安装目录的权限，并查看 Windows 安全中心的保护历史记录，然后重试。把报告发给我们，我们会针对你的设备专门优化。')),
        (r'CURL_[A-Z_]+|Windows curl\.exe was not found', 'download-tool',
         ('The download tool is unavailable', '下载工具不可用'),
         ('Click Retry installation; the launcher repairs the download tool automatically. Send us the report and we\'ll tune FreeVideo for your device.',
          '请点“重试安装”，启动器会自动修复下载工具。把报告发给我们，我们会针对你的设备专门优化。')),
        (r'FreeVideo is still running a job', 'busy',
         ('A video is still generating', '还有视频正在生成'),
         ('The update is installed. Click Connect again after the job finishes to restart FreeVideo with it.',
          '更新已装好。等当前任务完成后点“重新连接”，FreeVideo 会重启并使用新版。')),
        (r'WinError 206|The filename or extension is too long|is too long for Git to read', 'path-too-long',
         ("The installation folder's path is too long", '安装文件夹的路径太长'),
         ('Install FreeVideo in a folder with a shorter path, such as D:\\FreeVideo, then click "Retry installation".',
          '请把 FreeVideo 安装到路径较短的文件夹，例如 D:\\FreeVideo，然后点击“重试安装”。')),
        (r'Installation paused: Windows commit headroom', 'memory-commit',
         ('Windows is low on available memory', 'Windows 可用内存不足'),
         ('Click "Retry installation". If this happens again, restart the computer, then retry. Downloaded files are kept.',
          '请点“重试安装”；仍然出现时，请重启电脑后再试。已下载的文件会保留。')),
        (r'Installation paused: system RAM is nearly exhausted', 'memory-system',
         ('Available system RAM is low', '系统可用内存不足'),
         ('Click "Retry installation". If this happens again, restart the computer, then retry. Downloaded files are kept.',
          '请点“重试安装”；仍然出现时，请重启电脑后再试。已下载的文件会保留。')),
        (r'Installation RAM monitoring failed|Cannot read process-tree memory', 'memory-monitor',
         ('Memory usage could not be read', '暂时无法读取内存用量'),
         ('Downloaded files are kept. Click "Retry installation"; if this happens again, click "Report a problem".',
          '已下载的文件会保留。请点“重试安装”；如果仍然出现，请点“提交问题”。')),
        # uv ends its line with the number; the words before it are the system's, in its language.
        (r'No space left on device|WinError 112|(?<!Host is down \()os error 112\b|not enough space on the disk|磁盘空间不足|disk (?:is )?full|Not enough disk space|Insufficient disk space', 'disk',
         ('Not enough disk space', '磁盘空间不足'),
         ('Free up space on the installation drive, then retry.', '清理安装盘空间后，点击重试。')),
        (r'Could not reach the pinned prepared model sources', 'model-source',
         ('The model download sources cannot be reached', '无法连接模型下载源'),
         ('Check your network or proxy, or change the source or connection mode, then retry.',
          '请检查网络或代理，或切换下载源、连接模式后重试。')),
        # network.PackageResolutionError: every source answered that the versions do not fit this computer.
        (r'Required packages cannot be installed on this computer', 'package-resolution',
         ('No version of the required packages is available for this computer', '所需的软件包没有适用于这台电脑的版本'),
         ('Switching the download source or connection mode gives the same result. Send us the report and we\'ll tune FreeVideo for your device.',
          '更换下载源或连接方式后结果相同。把报告发给我们，我们会针对你的设备专门优化。')),
        # uv_bootstrap.DOWNLOAD_FAILED: every PyPI mirror and GitHub failed, round after round for minutes. One sentence and
        # Retry installation; the sources tried stay in the details and the report. Setup's own report puts the error's name
        # before the sentence, and the first installation's card the failed step's line above it.
        (r'(?m:^)(?:Setup failed: )?(?:[\w.]+: )?FreeVideo could not download its installation tool from any source', SETUP_TOOL_DOWNLOAD,
         ('Download interrupted', '下载已中断'),
         ('FreeVideo could not download a tool it needs for installation from any source. Check the network connection and '
          'click "Retry installation"; files already downloaded are kept.',
          'FreeVideo 未能从任何下载源获取安装所需的工具。请检查网络连接后点“重试安装”，已下载的文件会保留。')),
        *((r'(?m:^)Wrong file from the download source: %s(?m:$)' % which, 'download', *words) for which, words in WRONG_FILE.items()),
        (r'Model download paused|unexpected-transfer-size|ConnectionError|ConnectTimeout|ReadTimeout|HTTP probe failed|Could not resolve host|SSL certificate|Every download source failed|All Git sources failed|All package sources failed|Python download failed on every route', 'download',
         *DOWNLOAD_INTERRUPTED),
        (r'FreeVideo cannot read its program files', 'unreadable-files',
         ('FreeVideo cannot read its own files', 'FreeVideo 读不到自己的程序文件'),
         ('Windows denies this account access to them, usually because they were created while FreeVideo ran as administrator. '
          'Open FreeVideo normally and import the offline packages again; the files already there are reused.',
          'Windows 不允许当前账户读取它们，通常是因为这些文件是在“以管理员身份运行”时创建的。'
          '请正常打开 FreeVideo，重新导入一次离线包，已有的文件会直接复用。')),
        (r'A file in the installation folder changed after the review', 'plan-changed-files', CHANGED_TITLE,
         _joined(CHANGED_WHY['files'], CHANGED_REPAIR)),
        (r'The installation plan changed\. Detect configuration again', 'plan-changed', CHANGED_TITLE,
         _joined(CHANGED_WHY['other'], CHANGED_REPAIR)),
        (FILE_IN_USE + '|' + re.escape(ENVIRONMENT_HELD), 'file-in-use',
         ('A file is in use by another program', '文件被其他程序占用'),
         ('Security software or another program is holding a file that setup needs. Wait a moment and click Retry installation; '
          'if it happens again, allow the FreeVideo install location in the security software.',
          '安全软件或其他程序正在占用安装所需的文件。请稍候后点“重试安装”；仍然失败时，请在安全软件中允许 FreeVideo 的安装位置。')),
        # Windows' Python launcher: the environment's python.exe is there but the interpreter it forwards to is gone.
        (ORPHANED_PYTHON, 'environment-python-orphaned',
         ('The FreeVideo Python environment cannot start', 'FreeVideo 的 Python 环境无法启动'),
         ('The Python program that the environment relies on is missing, possibly removed by security software or a cleanup tool. '
          'Click "Retry installation": FreeVideo sets the environment up again.',
          '运行环境所依赖的 Python 程序已经不在，可能被安全软件或清理工具删除。请点“重试安装”，FreeVideo 会重新建立运行环境。')),
        (ENVIRONMENT_PYTHON_REMOVED, 'environment-python-removed',
         ('A program file is missing', '缺少一个程序文件'),
         ('It may have been quarantined by security software. Restore the file or allow the FreeVideo install location, '
          'then click "Retry installation".',
          '可能已被安全软件隔离。恢复这个文件或允许 FreeVideo 的安装位置后，点“重试安装”。')),
        # uv could not start an environment's Python and Windows answered "access denied". The error code
        # is matched, not the text, which Windows writes in the system language.
        (PYTHON_START_DENIED + '|' + re.escape(MANAGED_PYTHON_NO_ANSWER), 'python-start-denied',
         ('Windows refused to run the Python program', 'Windows 拒绝运行 Python 程序'),
         ('Security software or a Windows protection feature is blocking the Python file of the FreeVideo environment. '
          'Allow the FreeVideo install location there (for Windows Security: Virus & threat protection → Manage ransomware protection → '
          'Controlled folder access, and the exclusions list), then click Retry installation.',
          '安全软件或 Windows 的保护功能拦截了 FreeVideo 运行环境中的 Python 文件。请在其中允许 FreeVideo 的安装位置'
          '（Windows 安全中心：病毒和威胁防护 → 管理勒索软件防护 → 受控文件夹访问，以及排除项），然后点“重试安装”。')),
        # Windows refuses unsigned files under Smart App Control: PyTorch's DLLs, or the loader files Triton builds on
        # this computer. Reinstalling changes nothing, and it has no exception for one program.
        (APPLICATION_CONTROL, 'app-control',
         ('Windows blocked some runtime files', 'Windows 拦截了运行组件'), APPLICATION_CONTROL_ACTION),
        (r'PermissionError|Access is denied|Permission denied|WinError 5\b|(?<!Input/output error \()os error 5\b', 'permission',
         ('Access denied', '访问被拒绝'), PERMISSION_ACTION),
        # A worker's own check of the cuDNN files it loaded (runtime_libraries).
        (r"FreeVideo's PyTorch library files do not match", 'runtime-libraries',
         ('Runtime files have been changed', '运行组件已被更改'),
         ('Click Repair to reinstall a complete copy of PyTorch. Models and videos are kept.',
          '请点“修复”，FreeVideo 会重新安装运行组件，模型和视频都会保留。')),
        # Before the packages: a library that found no memory to load also says "DLL load failed".
        (r'CUDA (?:error: )?out of memory|torch\.OutOfMemoryError|Insufficient currently available memory|crossed its RAM budget|paging file is too small|页面文件太小|WinError 1455|os error 1455|'
         r"DefaultCPUAllocator: (?:not enough|can't allocate) memory", 'memory',
         ('Not enough memory for this step', '这一步可用内存不足'),
         ('Retry.', '请重试。')),
        # runtime_libraries.summary names packages whose files are gone (a numpy extension that cannot load).
        (r'ModuleNotFoundError|No module named|DLL load failed|Files of these Python packages are missing or have changed|'
         + TORCHVISION_UNLOADED, 'dependencies', *DEPENDENCIES),
        # POSIX "Operation not permitted" / [Errno 1|13]: after the specific causes above, so a missing module or an
        # out-of-memory line that also carries such a line keeps its own card.
        (r'Operation not permitted|\[Errno (?:1|13)\]', 'permission',
         ('Access denied', '访问被拒绝'), PERMISSION_ACTION),
    )
    if re.search(r'Installation crossed its RAM budget', text):
        # Only the installer's memory monitor says this. The sentence carries the amount; an
        # older retained error does not, and then the card names none.
        # The cards say what is needed; they do not tell people to close programs (0.7.3). macOS messages also carry
        # the memory free now, and then the card says it. The page writes GB, as the whole app does.
        free = re.search(r'At least ([\d.]+) GiB of RAM must be free', text)
        # Only the budget sentence's own reading (macOS: '…; N GiB total, M GiB available).'), never an earlier line of
        # the log that also says 'GiB available'.
        have = re.search(r'GiB total, ([\d.]+) GiB available\)', text)
        go_on = ('Installation will continue by itself once enough memory is free. Downloaded files are kept.',
                 '可用内存足够后，安装会自动继续，已下载的文件会保留。')
        if free and have:
            action = ('At least %s GB of free memory is needed. Only %s GB is free now. ' % (free.group(1), have.group(1)) + go_on[0],
                      '需要至少 %s GB 可用内存，当前可用 %s GB。' % (free.group(1), have.group(1)) + go_on[1])
        elif free:
            action = ('At least %s GB of free memory is needed. ' % free.group(1) + go_on[0],
                      '需要至少 %s GB 可用内存。' % free.group(1) + go_on[1])
        else:
            action = go_on
        return dict(title=('Not enough free memory; installation paused', '可用内存不足，安装已暂停')[zh],
                    detail='', action=action[zh], kind='memory-budget')
    # The Linux setup script names the missing basic tools and the command that installs them; without a terminal
    # that sentence is the whole next step, so it stays on the card with the command under it.
    tools = (re.search(r'^FreeVideo: (缺少基础工具：[^\r\n]*)(?:\r?\n  ([^\r\n]+))?', text, re.M) if zh else None) \
        or re.search(r'^FreeVideo: (Missing basic tools: [^\r\n]*)(?:\r?\n  ([^\r\n]+))?', text, re.M)
    if tools and tools.group(1).endswith((':', '：', '.', '。')):
        return dict(title=('缺少基础工具' if zh else 'Basic tools are missing'),
                    detail='\n'.join(part for part in tools.groups() if part), action='', kind='system-tools')
    # A driver too old to report the compute capability leaves it unknown, and the update card would then be shown for a
    # card no driver can help. When the card is named and belongs to a family below the floor, it is the unsupported card.
    if 'CUDA_ARCH_UNSUPPORTED' not in text:
        named = re.search(r'NVIDIA driver(?: [\w.]+)?(?: \(([^)]*)\))? is older than 580', text, re.I) \
            or re.search(r'\[CUDA_CAPABILITY_UNKNOWN\] Could not determine the CUDA architecture of (.+?) \(SM', text)
        if named and named.group(1) and BELOW_COMPUTE_FLOOR.search(named.group(1)):
            text += '\n[CUDA_ARCH_UNSUPPORTED] %s (SMunknown; compute capability unknown; driver unknown)' % named.group(1)
    vc_runtime = None if _a_gpu_check_passed(text) else vc_runtime_failure(text, zh)
    if vc_runtime:
        return vc_runtime
    for pattern, kind, title, action in rules:
        if re.search(pattern, text, re.I):
            if kind in WITHOUT_REPAIR and not can_repair:
                action = WITHOUT_REPAIR[kind].get(unavailable) or WITHOUT_REPAIR[kind].get('none', WITHOUT_REPAIR_NONE)
            if launch and kind in LAUNCH_ACTIONS:
                action = LAUNCH_ACTIONS[kind]
            detail = ''
            if kind == 'gpu-driver-old':
                version, model = re.search(r'NVIDIA driver(?: ([\w.]+))?(?: \(([^)]*)\))? is older than 580', text, re.I).groups()
                if model and version:
                    detail = fill(DETECTED_DRIVER[zh], dict(model=model, version=version))
                elif model:
                    # The CUDA fallback names the card but reads no driver version.
                    detail = fill(DETECTED[zh], dict(model=model))
                elif version:
                    detail = fill(INSTALLED_DRIVER[zh], dict(version=version))
                else:
                    detail = ''
                # The launcher's failure card shows the action only when there is no detail, so the
                # instruction goes under the detected driver instead of being hidden by it.
                return dict(title=title[zh], detail=(detail + '\n' if detail else '') + action[zh], action='', kind=kind)
            if kind == 'gpu-memory':
                found = re.search(r'This graphics card has (\d+) GB of graphics memory', text)
                return dict(title=title[zh], detail=fill(action[zh], dict(size='%s GB' % found[1])), action='', kind=kind)
            if kind == 'gpu-architecture':
                # The card names the model only; its compute capability stays in the exported report.
                found = re.search(r'\[CUDA_ARCH_UNSUPPORTED\]\s+(.+?)\s+\(SM\w+; compute capability ([\d.]+);', text)
                if found:
                    detail = fill(DETECTED[zh], dict(model=found[1]))
                    return dict(title=title[zh], detail=detail + '\n' + action[zh], action='', kind=kind)
                found = re.search(r'\[CUDA_ARCH_UNSUPPORTED\]\s+(.+?)\s+\(SMunknown;', text)
                if found:
                    detail = fill(DETECTED[zh], dict(model=found[1]))
                    return dict(title=title[zh], detail=detail + '\n' + action[zh], action='', kind=kind)
            if kind == 'file-in-use':
                names = programs_to_close(text)
                if names:
                    return dict(title=title[zh], detail=detail, action=fill(IN_USE_BY[zh], dict(name=('、' if zh else ', ').join(names))), kind=kind)
            if kind == 'package-resolution':
                found = re.search(r'Required packages cannot be installed on this computer: ([^\r\n]+?)\.(?:\r?\n|$)', text)
                if found:
                    detail = ('软件包：%s' if zh else 'Packages: %s') % found[1]
                    return dict(title=title[zh], detail=detail + '\n' + action[zh], action='', kind=kind)
            if kind == 'path-too-long':
                # A dependency folder Git cannot read is named, above the same next step.
                found = re.search(r'The path of the dependency folder (.+?) is too long for Git to read', text)
                if found:
                    detail = ('文件夹：%s' if zh else 'Folder: %s') % found[1]
                    return dict(title=title[zh], detail=detail + '\n' + action[zh], action='', kind=kind)
            if kind == 'gpu-cuda-init':
                found = re.search(r'\[CUDA_INIT_FAILED\] NVIDIA driver ([\w.]+) \(([^)]*)\)', text, re.I)
                if found:
                    version, model = found.groups()
                    detail = fill(DETECTED_DRIVER[zh], dict(model=model, version=version))
                    return dict(title=title[zh], detail=detail + '\n' + action[zh], action='', kind=kind)
            if kind in ('download', 'model-source', SETUP_TOOL_DOWNLOAD) and certificate:
                # Still a download that stopped (the kind); only the words name what to check.
                title, action = CERTIFICATE_FAILED
            if kind in ('download', 'model-source'):
                # A setup that stopped on its network names the step first; the cause and the next step follow.
                failed = re.search(r'^Failed step: ([\w.-]+) \(exit code (-?\w+)\)', text, re.M)
                name = _step_name(failed.group(1), zh) if failed and failed.group(1) != UNKNOWN_STEP else ''
                if not failed and re.search(r'Model download paused|download source failed for \S+\.(?:safetensors|pt|pth|bin|gguf|npz|npy)\b', text):
                    # The video model's own step has no step line; it names itself the same way.
                    name = ('Downloading video model', '下载视频模型')[zh]
                if name:
                    if not failed:
                        # The card shows no action beside a detail: the next step goes under the cause.
                        return dict(title=STEP_UNFINISHED[zh] % name,
                                    detail=title[zh] + '\n' + action[zh], action='', kind=kind, step=True)
                    return dict(title=STEP_UNFINISHED[zh] % name,
                                detail=title[zh] + '\n' + action[zh], action='', kind=kind)
            return dict(title=title[zh], detail=detail, action=action[zh], kind=kind)
    # Validation messages are already actionable. Show the cause, not a stack
    # trace or a guessed hardware diagnosis, and leave long details expandable.
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if lines and all(re.fullmatch(INSPECTION_SUMMARY, line) for line in lines):
        # The check printed nothing but its own summary line (once per place that kept it); that line
        # is for the report, not the card. The next step goes under it, as for an unexpected failure.
        return dict(title='暂时未能完成' if zh else 'Couldn’t complete this step',
                    detail=inspection_reason(lines[0], zh) + '\n' + UNKNOWN_NEXT_STEP[zh], action='', kind='unknown')
    if (len(lines) == 1 and re.fullmatch(r'[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt)', lines[0])
            and (launch or offline or not _transfer_broken(lines[0], exception))):
        # An exception without a message: its name is the only cause there is, so say that and give the next step.
        name = lines[0].rsplit('.', 1)[-1]
        detail = ('程序意外停止（%s，无附带说明）。' if zh else 'The program stopped unexpectedly (%s, with no message).') % name
        return dict(title='暂时未能完成' if zh else 'Couldn’t complete this step',
                    detail=detail + '\n' + UNKNOWN_NEXT_STEP[zh], action='', kind='unknown')
    causes = [line for line in lines if re.match(r'^(?:[\w.]+(?:Error|Exception):|ERROR[: ]|Failed step:|Setup failed:)', line)]
    detail = causes[-1] if causes else next((line for line in reversed(lines)
        if not line.startswith(('File ', 'Traceback', '^', 'All files retained.', 'Existing files are retained.', 'Rerun the same setup command'))), '')
    detail = re.sub(r'^(?:ValueError|RuntimeError|OSError):\s*', '', detail)
    from .launcher_copy import lan_error
    title = '暂时未能完成' if zh else 'Couldn’t complete this step'
    # The cause line is the last error line, which a traceback or pip's "ERROR:" can displace; the
    # failed step's own line is found anywhere in the text.
    step = re.search(r'^Failed step: ([\w.-]+) \(exit code (-?\w+)\)', text, re.M)
    if step:
        # The internal step id never reaches the card; the exit code stays in the technical details.
        name = _step_name(step.group(1), zh) if step.group(1) != UNKNOWN_STEP else ''
        if name:
            title = STEP_UNFINISHED[zh] % name
        # The step's own line is internal. The last other error line is raw text, so it shows only
        # when it has a known sentence in this language; otherwise it stays in the technical details.
        other = [line for line in causes if not line.startswith(('Failed step:', 'Setup failed:'))]
        raw = re.sub(r'^(?:[\w.]+(?:Error|Exception)|ERROR):?\s*', '', other[-1])[:200] if other else ''
        detail = raw if raw and lan_error(raw, zh) != raw else ''
    # A message the launcher raised itself (a ValueError, or its own RuntimeError/TimeoutError such as a cancellation)
    # keeps its words. Anything else is unexpected: a traceback says so, and so does the launcher's record of the
    # exception when the message is only its str().
    types = [row.get('exception_type') for row in exception or () if isinstance(row, dict)]
    if not launch and not offline and not step and _transfer_broken(causes[-1] if causes else detail, exception):
        return dict(title=DOWNLOAD_INTERRUPTED[0][zh], detail='', action=DOWNLOAD_INTERRUPTED[1][zh], kind='download')
    own = re.match(r'(?:[\w.]+\.)?ValueError:', causes[-1] if causes else '') or (types[:1] == ['ValueError'])
    if not own and exception:
        own = _raised_by_freevideo(exception)
    # A system's error alone, without the record of its exception, is nobody's message either.
    unexpected = not own and ('Traceback' in text or bool(types) or bool(re.fullmatch(r'\[(?:Errno|WinError) -?\d+\][^\r\n]*', text.strip())))
    if not own and unexpected and not exception and _traceback_raised_by_freevideo(text, causes):
        # A traceback of the launcher's own error keeps its words, with the next step, as before.
        return dict(title=title, detail=(lan_error(detail, zh) + '\n' if detail else '') + UNKNOWN_NEXT_STEP[zh],
                    action='', kind='unknown')
    if step and step.group(1) == UNKNOWN_STEP and not detail:
        return dict(title=title, detail=UNKNOWN_STEP_FAILED[zh], action='', kind='unknown')
    if step:
        # The launcher's failure card shows the action only when there is no detail, so the next
        # step goes under the detail rather than being hidden by it.
        return dict(title=title, detail=(lan_error(detail, zh) + '\n' if detail else '') + UNKNOWN_NEXT_STEP[zh],
                    action='', kind='unknown')
    if unexpected:
        # The raw error line (a path, "'python'") stays in the details; the card says what kind of problem it was.
        cause, next_step = _plain_cause(text, exception)
        return dict(title=title, detail=cause[zh] + '\n' + next_step[zh], action='', kind='unknown')
    return dict(title=title, detail=lan_error(detail, zh), action='', kind='unknown')


# comfy_setup.inspection_failed: the first line of a failed check.
INSPECTION_SUMMARY = r'Setup inspection failed(?: \([^()\r\n]*(?:\([^()\r\n]*\)[^()\r\n]*)*\))?'
CHECK_UNFINISHED = ('The check did not finish.', '这次检查未完成。')
# Windows did not let the downloaded launcher start (launcher_update.START_BLOCKED), by its reason.
UPDATE_START_BLOCKED_TITLE = ('The new version could not start', '新版本未能启动')
UPDATE_START_BLOCKED = {
    'denied': ('Windows or security software stopped the downloaded launcher from starting. This version of FreeVideo keeps working.',
               'Windows 或安全软件阻止了下载的启动器启动。当前版本的 FreeVideo 照常可用。'),
    'in-use': ('Another program kept the downloaded launcher open, so it could not start. This version of FreeVideo keeps working.',
               '下载的启动器被其他程序占用，未能启动。当前版本的 FreeVideo 照常可用。'),
    'threat': ('Security software reported the downloaded launcher as a threat and stopped it. This version of FreeVideo keeps working.',
               '安全软件把下载的启动器报为威胁并阻止了它。当前版本的 FreeVideo 照常可用。'),
    'policy': ('A policy on this computer does not allow the downloaded launcher to start. This version of FreeVideo keeps working.',
               '这台电脑上的策略不允许下载的启动器启动。当前版本的 FreeVideo 照常可用。'),
    'smart-app-control': ('Smart App Control in Windows stopped the downloaded launcher. This version of FreeVideo keeps working.',
                          'Windows 的“智能应用控制”阻止了下载的启动器。当前版本的 FreeVideo 照常可用。'),
}
UPDATE_START_BLOCKED_NEXT = ('Open the download location and start the new launcher by hand, or download the latest version from the releases page.',
                             '请打开下载位置手动启动新启动器，或到发布页下载最新版本。')
# A threat report, a policy or Smart App Control stops the same file again from that folder: the releases page comes first,
# in the order of the card's buttons (Main.qml updateStartRefused).
UPDATE_START_REFUSED = ('threat', 'policy', 'smart-app-control')
UPDATE_START_BLOCKED_NEXT_RELEASE_FIRST = (
    'Download the latest version from the releases page, or open the download location and start the new launcher by hand.',
    '请到发布页下载最新版本，或打开下载位置手动启动新启动器。')
# Windows did not let setup write a Python file (windows_blocked.PYTHON_FILE_MARKER), by its reason. Each reason has its
# own next step: allowing the folder does not help a file in use, a policy or Smart App Control.
# One card for a Python file and a package file such as a PyTorch DLL: it says "file", which is what the
# security software's records name.
PYTHON_FILE_BLOCKED_TITLE = {
    'default': ('A file was blocked during setup', '安装中的文件被拦截'),
    'in-use': ('A file was in use during setup', '安装中的文件被其他程序占用'),
}
PYTHON_FILE_BLOCKED = {
    'denied': ('Security software or a Windows protection feature did not let setup write a file into the FreeVideo install location.',
               '安全软件或 Windows 的保护功能不允许安装程序把文件写入 FreeVideo 的安装位置。'),
    'in-use': ('Another program kept a file in the FreeVideo install location open, so setup could not write it.',
               '其他程序正在占用 FreeVideo 安装位置中的文件，安装程序无法写入。'),
    'threat': ('Security software reported a file as a threat and stopped setup from writing it.',
               '安全软件把一个文件报为威胁，阻止了安装程序写入。'),
    'policy': ('A policy on this computer does not allow setup to write files into the FreeVideo install location.',
               '这台电脑上的策略不允许安装程序把文件写入 FreeVideo 的安装位置。'),
    'smart-app-control': ('Smart App Control in Windows stopped setup from writing a file.',
                          'Windows 的“智能应用控制”阻止了安装程序写入文件。'),
}
# Windows Security's menu names as Microsoft's support pages give them (zh-CN: 病毒和威胁防护, 保护历史记录).
PYTHON_FILE_BLOCKED_NEXT = {
    'denied': ('Allow the FreeVideo install location in the security software (for Windows Security: Virus & threat protection → Manage '
               'ransomware protection → Controlled folder access, and the exclusions list), then choose "Retry installation". '
               'You can also install FreeVideo in another folder.',
               '请在安全软件中允许 FreeVideo 的安装位置（Windows 安全中心：病毒和威胁防护 → 管理勒索软件防护 → 受控文件夹访问，'
               '以及排除项），然后点击“重试安装”。也可以把 FreeVideo 安装到其他文件夹。'),
    'threat': ('Allow the file in the security software (for Windows Security: Virus & threat protection → Protection history, '
               'select the entry and allow it) and add the FreeVideo install location to the exclusions, then choose "Retry installation".',
               '请在安全软件中允许这个文件（Windows 安全中心：病毒和威胁防护 → 保护历史记录，选中这条记录后允许），'
               '并把 FreeVideo 的安装位置加入排除项，然后点击“重试安装”。'),
    'in-use': ('Close the programs that may be using files in the FreeVideo install location, or restart the computer, then choose '
               '"Retry installation".',
               '请关闭可能正在使用 FreeVideo 安装位置中文件的程序，或重新启动电脑，然后点击“重试安装”。'),
    'policy': ('Ask the administrator of this computer to allow the FreeVideo install location, or install FreeVideo in another folder, '
               'then choose "Retry installation".',
               '请联系这台电脑的管理员允许 FreeVideo 的安装位置，或把 FreeVideo 安装到其他文件夹，然后点击“重试安装”。'),
    # As on the card for the runtime files: one line each.
    'smart-app-control': tuple('\n'.join(line[zh] for line in APPLICATION_CONTROL_LINES[1:]) for zh in (0, 1)),
}
# The way to send a failure to us, by the launcher's own button names (Main.qml: "Export report", "Report a problem").
REPORT_STEP = ('Send us the report and we\'ll tune FreeVideo for your device.',
               '把报告发给我们，我们会针对你的设备专门优化。')
UNKNOWN_NEXT_STEP = ('Try again. ' + REPORT_STEP[0], '请重试。' + REPORT_STEP[1])


# Unexpected launcher errors in one sentence each, by the exception's class and errno (or the "[Errno n]" /
# "[WinError n]" in its text), with the next step. Network first: a refused connection is also an OSError.
_NETWORK_TYPES = {'ConnectionError', 'ConnectionRefusedError', 'ConnectionResetError', 'ConnectionAbortedError',
                  'URLError', 'gaierror', 'timeout', 'RemoteDisconnected', 'SSLError', 'IncompleteRead'}
# A TimeoutError is a network one only from a network module (or with a network errno, below); the launcher's own
# deadlines raise it too.
_NETWORK_MODULES = ('socket', 'ssl', 'http.', 'urllib.', 'requests.', 'urllib3.', 'freevideo_engine.network')
# What the launcher raises with its own words (a cancellation, a refusal it explains); never with an OS error number.
_OWN_TYPES = {'ValueError', 'RuntimeError', 'TimeoutError'}


def raised_at(error):
    """Where an exception was raised, for a log line that leaves out its message (which can carry paths or prompt
    text): the innermost frame as file name, line and function, and FreeVideo's own innermost frame when that differs."""
    import traceback
    frames = traceback.extract_tb(getattr(error, '__traceback__', None))
    if not frames:
        return 'an unknown place'

    def place(frame):
        return '%s:%s in %s' % (Path(frame.filename).name, frame.lineno, frame.name)
    own = next((frame for frame in reversed(frames) if 'freevideo_engine' in Path(frame.filename).parts), None)
    return place(frames[-1]) if own in (None, frames[-1]) else '%s (from %s)' % (place(frames[-1]), place(own))


# Where one of our own lines gave up ("canvas_plan.py:412"): a source file of FreeVideo's and a line of it, nothing else.
RAISED_AT = re.compile(r'[a-z0-9_]{1,60}\.py:[1-9]\d{0,5}')


def own_line(error):
    """The innermost line of FreeVideo's own code an exception went through ("canvas_plan.py:412"), for a failure with no
    reason of its own: with the version it names the check that gave up. The file's name and the number only, never a
    folder, a value or the message. None when none of our code is in it, and for a worker that ended: the line that found it
    gone is no reason."""
    import traceback
    package, seen = os.path.join(os.path.abspath(os.path.dirname(__file__)), ''), set()
    if type(error).__name__ == 'WorkerExit':
        return None
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        for frame in reversed(traceback.extract_tb(getattr(error, '__traceback__', None))):
            line = '%s:%s' % (Path(frame.filename).name, frame.lineno)
            # In this package's own folder: another program's may be named as it is.
            if os.path.abspath(frame.filename).startswith(package) and RAISED_AT.fullmatch(line):
                return line
        error = error.__cause__
    return None


def own_line_of_run(report, engine=None):
    """The same from what a run left (its .request.json and .engine.json): the worker that failed is another process, and
    what is kept at the top is only that it ended (WorkerExit). Its own error is with the last attempt."""
    attempts = report.get('resource_attempts')
    last = attempts[-1] if isinstance(attempts, list) and attempts else None
    top = report.get('exception')
    ended = isinstance(top, list) and top and isinstance(top[0], dict) and top[0].get('exception_type') == 'WorkerExit'
    for holder in (last, engine):
        failure = holder.get('failure') if isinstance(holder, dict) else None
        found = _own_line_kept(failure.get('exception')) if isinstance(failure, dict) else None
        if found:
            return found
    return None if ended else _own_line_kept(top)


def _own_line_kept(record):
    """From one kept exception (diagnostic_resources.exception_details); a worker's end says nothing."""
    for row in record if isinstance(record, list) else []:
        if not isinstance(row, dict) or row.get('exception_type') == 'WorkerExit':
            continue
        for frame in reversed(row.get('frames') if isinstance(row.get('frames'), list) else []):
            if isinstance(frame, dict) and str(frame.get('module') or '').split('.')[0] == 'freevideo_engine':
                line = '%s:%s' % (frame.get('file'), frame.get('line'))
                if RAISED_AT.fullmatch(line):
                    return line
    return None


def _raised_by_freevideo(exception):
    """The launcher's record says FreeVideo's own code raised this, in its own words: the first exception is one of
    the types it raises itself, carries no OS error number, and its innermost frame (when known) is FreeVideo's."""
    first = next((row for row in exception or () if isinstance(row, dict)), None)
    if not first or first.get('exception_type') not in _OWN_TYPES or first.get('errno') is not None or first.get('winerror') is not None:
        return False
    frames = [frame for frame in first.get('frames') or () if isinstance(frame, dict)]
    return not frames or str(frames[-1].get('module') or '').startswith('freevideo_engine')


def _traceback_raised_by_freevideo(text, causes):
    """The same for a traceback: its last line is one of those types and its innermost file is FreeVideo's."""
    found = re.match(r'(?:[\w.]+\.)?(\w+):', causes[-1] if causes else '')
    files = re.findall(r'^\s*File "([^"]+)"', text, re.M)
    return bool(found and found.group(1) in _OWN_TYPES and files and 'freevideo_engine' in files[-1].replace('\\', '/'))
_NETWORK_ERRNO = {101, 104, 110, 111, 113, 10050, 10051, 10053, 10054, 10060, 10061, 10065, 11001, 11002}
_IN_USE_ERRNO, _IN_USE_WINERROR = {16, 26}, {32, 33}
_MISSING_ERRNO, _MISSING_WINERROR = {2}, {2, 3}
# Not allowed: EPERM (a Mac's privacy protection, a protected or locked folder), EACCES, EROFS; Windows' access denied.
_DENIED_ERRNO, _DENIED_WINERROR = {1, 13, 30}, {5}
# The words Python, Windows, curl, uv and Git use for a transfer that timed out, was cut off or found no way to its server.
# "timed out" only in their phrases: a command or a start of our own that took too long is no download.
_TRANSFER_BROKEN = re.compile(
    r'^(?:[\w.]+: )?timed out$|(?:read|operation|connection|connect|handshake)(?: operation)? timed out|<urlopen error timed out>|'
    r'operation too slow|connection (?:was |has been )?(?:reset|aborted|closed)|reset by peer|forcibly closed|'
    r'remote end (?:closed|hung up)|early eof|unexpected eof while reading|unexpected_eof_while_reading|incompleteread|incomplete message|transfer closed|'
    r'connection ?(?:reset|aborted) ?error|remotedisconnected|error sending request|error decoding response body|'
    r'getaddrinfo|name resolution|name or service not known|nodename nor servname|failed to lookup address|'
    r'network is unreachable|no route to host|cannot connect to proxy|failed to connect to \S+ port|'
    r'\bcurl: \((?:6|7|18|28|35|52|55|56)\)|\bwinerror (?:1005[01348]|10060|10065|1100[12])\b|'
    r'\berrno (?:101|104|110|113)\]', re.I)
# A file's own path after the system's error: a folder on a network drive that went away, which no download source replaces.
_FILE_ERROR = re.compile(r'\[(?:Errno|WinError) \d+\][^\r\n]*: ([\'"])[^\r\n]*[\\/][^\r\n]*\1\s*$')
_THIS_COMPUTER = re.compile(r'\blocalhost\b|\b127\.0\.0\.1\b|\[?::1\]?:\d', re.I)


def _transfer_broken(line, exception=None):
    """Whether the cause line, or the launcher's record of its exception, is a broken transfer. FreeVideo's own service is on
    this computer: no other source or network helps when that one does not answer."""
    if _THIS_COMPUTER.search(line) or _FILE_ERROR.search(line) or _raised_by_freevideo(exception):
        return False
    if _TRANSFER_BROKEN.search(line):
        # With a record, "timed out" has to come from a network module or carry a network error number.
        return not exception or _plain_cause(line, exception) is PLAIN_CAUSES['network']
    return False


def download_interrupted(error):
    """Whether a failed setup stopped on its downloads: Retry goes on from the files kept, and nothing else needs doing. The
    page says that in its own words, never with the error's. 'wrong-file' where the sources that
    answered sent another file, 'wrong-file-all' where every source did."""
    text = str(error or '')
    causes = [line.strip() for line in text.splitlines() if re.match(r'\s*[\w.]+(?:Error|Exception|timeout):', line)]
    failure = launcher_failure(text)
    kind = failure.get('kind')
    if failure.get('wrong_file'):
        return 'wrong-file-all' if failure['wrong_file'] == 'all' else 'wrong-file'
    return kind in ('download', 'model-source') or kind == 'unknown' and bool(causes) and _transfer_broken(causes[-1])


PLAIN_CAUSES = {
    'network': (('FreeVideo could not reach the network.', 'FreeVideo 无法连接网络。'),
                ('Check the network connection, then try again. ' + REPORT_STEP[0], '请检查网络连接后重试。' + REPORT_STEP[1])),
    'in-use': (('Another program is using a file FreeVideo needs.', '有其他程序正在使用 FreeVideo 需要的文件。'),
               ('Close programs that may be using FreeVideo\'s files, such as another FreeVideo window or a virus scan, '
                'then try again. ' + REPORT_STEP[0],
                '请关闭可能正在使用 FreeVideo 文件的程序，例如另一个 FreeVideo 窗口或病毒扫描，然后重试。' + REPORT_STEP[1])),
    'denied': (('FreeVideo does not have permission to change a file or folder it needs.', 'FreeVideo 没有权限修改所需的文件或文件夹。'),
               (PERMISSION_ACTION[0] + ' ' + REPORT_STEP[0], PERMISSION_ACTION[1] + REPORT_STEP[1])),
    'missing': (('A file or folder FreeVideo needs is missing.', '缺少 FreeVideo 需要的文件或文件夹。'), UNKNOWN_NEXT_STEP),
    'other': (('FreeVideo ran into an unexpected problem.', 'FreeVideo 遇到了意外问题。'), UNKNOWN_NEXT_STEP),
}


def _plain_cause(text, exception=None):
    """(sentence, next step) pairs, (English, Chinese), for an unexpected launcher error."""
    rows = [row for row in exception or () if isinstance(row, dict)]
    types = {row.get('exception_type') for row in rows}
    types.update(re.findall(r'^(?:[\w.]+\.)?(\w+(?:Error|Exception|timeout|gaierror)):', text, re.M))
    errnos = {row.get('errno') for row in rows} | {int(n) for n in re.findall(r'\[Errno (\d+)\]', text)}
    winerrors = {row.get('winerror') for row in rows} | {int(n) for n in re.findall(r'\[WinError (\d+)\]', text)}
    modules = {str(frame.get('module') or '') for row in rows for frame in row.get('frames') or () if isinstance(frame, dict)}
    network_frames = any(module.startswith(_NETWORK_MODULES) for module in modules)
    if types & _NETWORK_TYPES or (errnos | winerrors) & _NETWORK_ERRNO or ('TimeoutError' in types and network_frames):
        kind = 'network'
    elif errnos & _IN_USE_ERRNO or winerrors & _IN_USE_WINERROR:
        kind = 'in-use'
    elif 'PermissionError' in types or errnos & _DENIED_ERRNO or winerrors & _DENIED_WINERROR:
        kind = 'denied'
    elif 'FileNotFoundError' in types or errnos & _MISSING_ERRNO or winerrors & _MISSING_WINERROR:
        kind = 'missing'
    else:
        kind = 'other'
    return PLAIN_CAUSES[kind]


# What the installer's tools print without an exception's name or number.
_NETWORK_WORDS = re.compile(r'\bdns error\b|name resolution|getaddrinfo|error sending request|client error \(Connect\)|urlopen error'
                            r'|connection (?:was |has been )?(?:reset|refused|aborted|closed)|connection timed out|network is unreachable', re.I)


def network_trouble(text, exception=None):
    """Whether an error is a connection that failed or broke off."""
    text = str(text or '')
    return bool(_NETWORK_WORDS.search(text)) or _plain_cause(text, exception) is PLAIN_CAUSES['network']


def inspection_reason(summary, zh):
    """How the check ended, from its summary line (comfy_setup.inspection_failed): timed out, crashed, or quiet."""
    if 'timed out' in summary:
        return '检查超时，未完成。' if zh else 'The check timed out before it finished.'
    crashed = re.search(r'exit \d+ \((0x[0-9A-F]{8})\)', summary)
    if crashed:
        return (('检查程序崩溃（代码 %s）。' if zh else 'The check program crashed (code %s).') % crashed.group(1))
    code = re.search(r'exit (-?\d+)', summary)
    if code and code.group(1) != '0':
        return (('检查程序退出且无输出（退出码 %s）。' if zh else 'The check program exited without output (exit code %s).')
                % code.group(1))
    return CHECK_UNFINISHED[zh]


def _step_name(label, zh):
    """The name the progress card showed for a setup step, in the interface language, or ''."""
    try:
        from .bootstrap import setup_task
        from .launcher_copy import display
        return display(setup_task(label)[0], zh)
    except Exception:
        return ''


def _read(path, limit, *, tail=False):
    path = io_path(path)
    try:
        with path.open('rb') as stream:
            if tail:
                stream.seek(0, 2)
                start = max(0, stream.tell() - limit)
                stream.seek(start)
                value = stream.read(limit).decode('utf-8', errors='replace')
                return plain_text(value.partition('\n')[2] if start and '\n' in value else value)
            raw = stream.read(limit + 1)
            return plain_text(raw.decode('utf-8', errors='replace')) if len(raw) <= limit else ''
    except OSError:
        return ''


def _report(run):
    try:
        report = json.loads(_read(Path(run) / 'video.request.json', 512*1024))
    except (ValueError, TypeError):
        report = {}
    return report if isinstance(report, dict) else {}


def _checkpoint_change(report):
    """The file-identity fields a streamed checkpoint check found changed, or ''.

    Only the fixed names kept by the diagnostics: no paths or timestamp values.
    """
    from .diagnostic_resources import checkpoint_change
    encoding, attempts = report.get('encoding_failure'), report.get('resource_attempts')
    found = [report, encoding.get('failure') if isinstance(encoding, dict) else None]
    found += [row.get('failure') for row in attempts if isinstance(row, dict)] if isinstance(attempts, list) else []
    for holder in found:
        rows = holder.get('exception') if isinstance(holder, dict) else None
        for row in rows if isinstance(rows, list) else [rows]:
            if isinstance(row, dict) and row.get('category') == 'checkpoint_changed':
                change = checkpoint_change(row.get('checkpoint_change'))
                if change.get('source') and change['fields']:
                    return 'Checkpoint changed: %s (%s)' % (change['source'], ', '.join(change['fields']))
    return ''


# Labels of the resource-planning snapshots (generate.py), never stages of the run.
SNAPSHOT_LABEL = re.compile(r'(?:before|after)-encoding|retry-\d+')


def _attempt_phase(report):
    """The stage the last failed video attempt stopped in, or ''."""
    attempts = report.get('resource_attempts')
    for row in reversed(attempts) if isinstance(attempts, list) else ():
        phase = row.get('phase') if isinstance(row, dict) and row.get('failure') else None
        if isinstance(phase, str) and re.fullmatch(r'[a-z_]{1,32}', phase) and phase not in ('unknown', 'complete'):
            return phase
    return ''


# Stands in for the repair sentence until the report text is redacted: the
# redactor reads "Install / repair" as a path.
REPAIR_MARK = 'FREEVIDEO_REPAIR_SENTENCE'


def _runtime_explanation(report, repair=None):
    """What the request or a worker found when cuDNN files differed, or ''."""
    from .runtime_libraries import REINSTALL, summary
    encoding, attempts = report.get('encoding_failure'), report.get('resource_attempts')
    # The request's own check comes first: torch can fail to load before any worker starts.
    found = [report, encoding.get('failure') if isinstance(encoding, dict) else None]
    found += [row.get('failure') for row in attempts if isinstance(row, dict)] if isinstance(attempts, list) else []
    return next(filter(None, (summary(f.get('runtime_libraries'), repair or REINSTALL)
                              for f in found if isinstance(f, dict))), '')


def runtime_explanation(run, repair=None):
    """The changed-library sentence of a failed run, for the launcher's Repair card."""
    return _runtime_explanation(_report(run), repair)


# A traceback's final line names the error at the start of the line; the one a parent
# process raises about its failed child only repeats the exit code.
CHILD_ERROR = re.compile(r'[\w.]*(?:Error|Exception|OutOfMemory\w*)\b')
WRAPPING_ERROR = re.compile(r'(?:subprocess\.)?CalledProcessError\b')
ANSI = re.compile(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))')


PLAIN_FIELD = re.compile(r'[^\w .+()/-]')


def _plain(value, limit=40):
    return PLAIN_FIELD.sub('', '' if value is None else str(value))[:limit].strip()


def _mac_run(report, run, redactor):
    """The machine, size, length and settings of a Mac failure, and whether its stage was retried.

    One line of fixed fields; typed text is not part of it. The retried error is redacted whole
    before it is shortened: a prompt or credential is only recognized in full.
    """
    hardware = report.get('runtime_hardware')
    if report.get('device_backend') != 'mps' or not isinstance(hardware, dict):
        return ''
    ram = hardware.get('ram_total')
    machine = [_plain(hardware.get('gpu_name')) or 'Apple GPU']
    if type(ram) is int and ram > 0:
        machine.append('%d GiB' % round(ram / 2**30))
    software = report.get('runtime_software')
    if isinstance(software, dict):
        for key, label in (('macos', 'macOS'), ('mlx', 'MLX'), ('torch', 'torch')):
            if software.get(key):
                machine.append('%s %s' % (label, _plain(software[key], 20)))
    parts = [', '.join(machine)]
    canvas, plan = report.get('geometry'), report.get('sampling_plan')
    if isinstance(canvas, dict) and type(canvas.get('width')) is int and type(canvas.get('height')) is int:
        size = '%dx%d' % (canvas['width'], canvas['height'])
        if isinstance(canvas.get('seconds'), (int, float)):
            size += ' %.1f s' % canvas['seconds']
        first = plan.get('first') if isinstance(plan, dict) and plan.get('enabled') is True else None
        if isinstance(first, dict) and type(first.get('width')) is int and type(first.get('height')) is int:
            size += ' (first pass %dx%d)' % (first['width'], first['height'])
        parts.append(size)
    if isinstance(plan, dict) and type(plan.get('base_steps')) is int:
        two = plan.get('enabled') is True and type(plan.get('refine_steps')) is int
        parts.append('two-pass %d+%d' % (plan['base_steps'], plan['refine_steps']) if two else '%d steps' % plan['base_steps'])
    engine = (report.get('profile') or {}).get('engine') if isinstance(report.get('profile'), dict) else None
    if isinstance(engine, dict) and engine.get('task'):
        parts.append(_plain(engine['task']))
    if report.get('step_cache'):
        parts.append('step cache ' + _plain(report['step_cache']))
    metrics = _read(Path(run) / 'video.engine.json', 512*1024)
    try:
        metrics = json.loads(metrics)
    except ValueError:
        metrics = {}
    retries = metrics.get('memory_retries') if isinstance(metrics, dict) else None
    row = retries[0] if isinstance(retries, list) and retries and isinstance(retries[0], dict) else None
    if row is None:
        parts.append('not retried')
    else:
        stages = metrics.get('stages') if isinstance(metrics.get('stages'), dict) else {}
        key = row.get('phase')
        joined = stages.get(key)
        if (key == 'first-pass' and isinstance(joined, dict) and joined.get('joined_sampling') is True
                and joined.get('success') is False and joined.get('sampling_phase') in ('upscale', 'refinement')):
            # A joined child failed in a later pass; the retry ran that pass on its own.
            key = joined['sampling_phase']
        stage = stages.get(key)
        passed = isinstance(stage, dict) and stage.get('success') is True
        error = (redactor.text(str(row.get('error_message') or '')).strip().splitlines() or [''])[0][:160].replace('"', "'")
        times = 'twice' if sum(isinstance(r, dict) and r.get('phase') == row.get('phase') for r in retries) > 1 else 'once'
        parts.append('%s retried %s after "%s"; the retry %s' % (_plain(key, 20), times, error, 'passed' if passed else 'failed too'))
    return 'Run: ' + '; '.join(parts)


def missing_encoder(text):
    return re.search(r"ENCODER_MODEL_MISSING:|Model in folder ['\"]text_encoders['\"] "
                     r"with filename ['\"][^\r\n]+?['\"] not found\.", text, re.I) is not None


def generation_failure(run, exit_code=None, *, repair=None, own_holders=()):
    """Surface the cause, including a child traceback, even without a report.

    `repair` is the sentence that says where this user repairs an installation.
    """
    run = Path(run)
    redactor = Redactor()
    prompt = _read(run / 'prompt.txt', 128*1024).strip()
    if prompt:
        redactor.prompts.add(prompt)
    lines = ['FreeVideo generation failed' + (' (exit %s)' % exit_code if exit_code is not None else '')]
    report = _report(run)
    redactor.structured(report)  # Collect prompt values without showing the request.
    redactor.learn_names(report)
    # Read the whole bounded log, not a tail that could hide other output.
    # Managed failures contain only the exact busy sentence and optional holder
    # diagnostics. Other output must never acquire a busy classification.
    busy_lines = [line for line in _read(run / 'generate.log', 8192).splitlines() if line.strip()]
    busy = exit_code == 1 and busy_lines[:1] == [ENGINE_BUSY] \
        and all(line.startswith('Lock file open:') for line in busy_lines[1:])
    if busy:
        lines.extend(busy_lines)
        # One of this FreeVideo's own tasks holds the lock: the card names it (OWN_TASKS keys only, never free text).
        named = [task for task in own_holders if task in OWN_TASKS]
        if named:
            lines.append(OWN_HOLDER + ', '.join(named))
    # What the worker found when cuDNN refused its own files, ahead of the trace.
    explained = _runtime_explanation(report, REPAIR_MARK)
    if explained:
        lines.append(explained)
    changed = _checkpoint_change(report)
    if changed:
        lines.append(changed)
    error = report.get('error_message') or report.get('error')
    if isinstance(error, str):
        lines.append(error[:8192])
    planning = report.get('resource_planning')
    encoding_failure = report.get('encoding_failure')
    phase = encoding_failure.get('phase') if isinstance(encoding_failure, dict) else None
    phase = phase or report.get('phase')
    snapshot = None
    if isinstance(planning, list) and planning and isinstance(planning[-1], dict):
        snapshot = planning[-1].get('stage')
    if isinstance(phase, str) and SNAPSHOT_LABEL.fullmatch(phase):
        # A planning label is where the resources were last read, not where the run stopped.
        snapshot, phase = snapshot or phase, None
    phase = phase or _attempt_phase(report)
    if not phase and (snapshot or report.get('resource_attempts')):
        phase = 'generation'
    if phase:
        lines.append('Stage: ' + str(phase))
    if isinstance(planning, list) and planning and isinstance(planning[-1], dict):
        last = planning[-1]
        lines.append('\nLast resource-planning snapshot (%s, before this failure; not the stopping sample):'
                     % (re.sub(r'[^a-z0-9-]', '', str(snapshot))[:32] or 'unlabeled'))
        state = last.get('idle_cache') or {}
        accounting = state.get('ram_accounting', {}) if isinstance(state, dict) else {}
        if not isinstance(accounting, dict):
            accounting = {}
        for key, label in (('raw_available_bytes', 'System reported available RAM'),
                           ('credited_available_bytes', 'Available RAM including reclaimable idle cache')):
            value = accounting.get(key)
            if type(value) is int and value >= 0:
                lines.append('%s: %.2f GiB' % (label, value / 2**30))
        memory = state.get('memory') if isinstance(state, dict) else None
        if isinstance(memory, dict):
            for key, label in (('system_physical_available_bytes', 'Windows free physical RAM'),
                               ('system_commit_available_bytes', 'Windows commit headroom'),
                               ('reclaimable_mapped_bytes', 'Worker reclaimable mappings'),
                               ('guard_bytes', 'Worker private working RAM')):
                value = memory.get(key)
                if type(value) is int and value >= 0:
                    lines.append('%s: %.2f GiB' % (label, value / 2**30))
        recovery = next((r.get('recovery') for r in reversed(planning) if isinstance(r, dict) and r.get('recovery')), None)
        if recovery:
            lines.append('Idle cache release: ' + str(recovery.get('reason', recovery) if isinstance(recovery, dict) else recovery))
    # Child logs carry the actual CUDA/encoder error when the parent only knows
    # an exit code. Read bounded tails; do not read model data or entire logs.
    causes, known = [], redactor.text('\n'.join(lines))[:300]
    for name in ('generate.log', 'video.engine.log', 'video.encoding.log'):
        value = _read(run / name, 8192, tail=True)
        if not value:
            continue
        # Redact the whole tail first: a prompt or credential is only recognized in full.
        value = redactor.text(value)
        rows = [line for line in value.splitlines() if line.strip() and not line.lstrip().startswith('{"event":')]
        trace = '\n'.join(rows[-45:])
        causes += [line for line in (ANSI.sub('', row) for row in rows)
                   if CHILD_ERROR.match(line) and not WRAPPING_ERROR.match(line)]
        if trace:
            lines.extend(['\n' + name + ':', trace])
    # A long child traceback pushes its own last line out of a shortened copy of this text
    # (the report's error already holds the log's end), so the error it ends with also
    # stands near the top unless the text starts with it. It is taken from the redacted tails.
    promoted = bool(causes) and causes[-1] not in known
    if promoted:
        lines.insert(1, 'Cause: ' + causes[-1][:300])
    encoder_missing = missing_encoder('\n'.join(lines))
    if encoder_missing:
        lines.insert(1, 'ENCODER_MODEL_MISSING: The encoder model file is missing. ' + REPAIR_MARK)
    # Model files a run could not download again (MODEL_FILES_MISSING) have their own card, with Retry: no Repair line.
    manifest_missing = 'MODEL_MANIFEST_MISSING:' in '\n'.join(lines)
    if manifest_missing:
        # A portable installation has no Repair; its package is extracted again.
        lines.insert(1, 'The model is not fully installed. ' + (
            'Extract the package again into a new folder and start FreeVideo from there.'
            if _portable_installation() else REPAIR_MARK))
    unreadable = INSTALL_UNREADABLE in '\n'.join(lines)
    if unreadable:
        lines.insert(1, 'A folder in the installation cannot be read. ' + (
            'Extract the package again into a new folder and start FreeVideo from there.'
            if _portable_installation() else REPAIR_MARK))
    if len(lines) == 1:
        lines.append('The worker ended without a readable error report.')
    summary = _mac_run(report, run, redactor)
    if summary:
        lines.insert(1 + bool(promoted) + bool(encoder_missing) + unreadable, summary)
    if isinstance(report.get('fast_tier'), dict) and not busy:
        lines.append(FAST_MODE_FAILED)
    lines.append('\nRetained outputs: ' + str(run))
    # The table failure can be in a retained child log rather than the report.
    # Keep its numeric metadata ahead of technical output for all interactive callers.
    sampling = sampling_table_details('\n'.join(lines))
    value = redactor.text('\n'.join(lines))
    if sampling:
        from .sampling_assets import UNAVAILABLE
        marker = UNAVAILABLE + json.dumps(sampling, separators=(',', ':'))
        card = sampling_table_failure(marker)
        first, _, rest = value.partition('\n')
        value = '\n'.join((first, marker, card['title'], card['detail'], rest))
    if explained or encoder_missing or manifest_missing or unreadable:
        from .runtime_libraries import REINSTALL
        value = value.replace(REPAIR_MARK, repair or REINSTALL)
    value = re.sub(r'\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))', '', value)
    value = re.sub(r'[\x00-\x08\x0b-\x1f\x7f]', '', value)
    return value


def startup_failure(message, log, *, exit_code=None, context=None, crash=None, checks=None):
    detail = _read(Path(log), 8192, tail=True).strip()
    if exit_code is not None:
        message += '\nProcess exit code: ' + str(exit_code)
    if checks:
        # What the launcher's checks of the started ComfyUI found while it waited: no folder, only fixed words.
        message += '\nChecks over %d s: %s' % (checks['seconds'], ', '.join(
            '%s (%d)' % item for item in sorted(checks['found'].items())))
        # How far the service got, and what the system says of it (start_steps.stopped_at).
        message += ''.join('\n' + line for line in checks.get('stopped_at') or ())
    if crash:
        # The module Windows recorded for this process's crash (crash_event.read), or why it could not be read.
        from .crash_event import line
        message += '\n' + line(crash)
    if context:
        message += '\nEnvironment: ' + context['environment'] + '\nCustom nodes: ' + context['custom_nodes']
    return Redactor().text(message + ('\n\n' + detail if detail else '\nNo readable process output was produced.') + '\n\nLog: ' + str(log))
