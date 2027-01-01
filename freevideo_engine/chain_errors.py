"""Readable reasons for long-video (chain) failures: a code, an English and a Chinese sentence.

The original exception text is never one of the sentences; it goes to `detail` (routes) or stays in the
record's own `error`/`output_error` field, for the technical details and the report."""
import errno
import logging
import re

# code: (English, Chinese). Each sentence says what happened and what to do next.
ROUTE = {
    'busy': ('This long video is busy with another action. Wait until it finishes, then try again.',
             '这个长视频正在进行另一项操作。请等它完成后再试。'),
    'invalid': ('This action on the long video could not start. Reload the page and try again; if it happens again, choose "Report a problem".',
                '长视频的这次操作未能开始。请刷新页面后重试；仍然出现时，请点“提交问题”。'),
    'disk_full': ('The disk is full, so the long video could not be saved. Free up disk space and try again.',
                  '磁盘空间不足，长视频未能保存。请清理磁盘空间后重试。'),
    'storage_unreadable': ('FreeVideo could not read or write the long video files. Check that the FreeVideo folder '
                           'can be opened and is not read-only, then try again.',
                           '长视频文件读写失败。请确认 FreeVideo 文件夹可以打开且不是只读，然后重试。'),
    'unknown_chain': ('This long video was not found. Reload the page to see the current list.',
                      '找不到这个长视频。请刷新页面查看当前列表。'),
    # The acceleration a page asked for is another one now, or cannot be used (accel_use.LevelNotHere); the page asks again.
    'level_not_here': ('Not started: the level has changed since. Generate again to use it.',
                       '未开始生成：档位刚才改过。请再生成一次，会按新的档位来。'),
    # The failure card shows it in its own words (web/error_panel.js REDO_CHANGED).
    'redo_request_changed': ('This redo was already submitted with the earlier settings. Check the queue first. '
                             'If you still want the current settings, choose "Redo from here" again.',
                             '这次重新生成已按之前的设置提交过。请先查看队列；'
                             '仍需要按现在的设置生成时，再点一次“从这段重新生成”。'),
}
# The page says the same in its own language, with the number of the part (app/src/chain/PartsList.tsx).
PART_GONE = ('The files of part {number} are missing. Choose "Redo from here" at part {number}.',
             '第 {number} 段的文件找不到了，请在第 {number} 段点“从这段重新生成”。')
SOURCE_GONE = ('The video it continues is missing. If you deleted it, you can restore it from "Recently deleted" in Creations.',
               '它接着的那个视频找不到了。如果删除过，可以在作品库的“最近删除”里恢复。')
HOST_UNAVAILABLE = {
    'after': ('Extend is not available in this version. Update FreeVideo and try again.',
              '当前版本不支持接着生成。请更新 FreeVideo 后重试。'),
    'other': ('Generating a new part before an existing part is not available in this version. Update FreeVideo and try again.',
              '当前版本不支持在已有片段前面生成新的一段。请更新 FreeVideo 后重试。'),
}
BLOCK = {
    'generation_failed': ('This part could not be generated. Continue from this part; if it fails again, choose "Report a problem".',
                          '这一段未能生成。请从这段继续；仍然失败时，请点“提交问题”。'),
    'disk_full': ('The disk is full, so this part could not be saved. Free up disk space, then continue from this part.',
                  '磁盘空间不足，这一段未能保存。请清理磁盘空间，然后从这段继续。'),
    'storage_unreadable': ('FreeVideo could not read or write the long video files, so this part did not start. '
                           'Check that the FreeVideo folder can be opened and is not read-only, then continue from this part.',
                           '长视频文件读写失败，这一段未能开始。请确认 FreeVideo 文件夹可以打开且不是只读，然后从这段继续。'),
}
JOIN = {
    'join_failed': ('The parts could not be joined into one video. Try again; if it fails again, choose "Report a problem".',
                    '各段未能接合成一个视频。请重试；仍然失败时，请点“提交问题”。'),
    'disk_full': ('The disk is full, so the joined video could not be saved. Free up disk space and try again.',
                  '磁盘空间不足，接合后的视频未能保存。请清理磁盘空间后重试。'),
}
# The same causes when only the text of an error is left, as from a prompt that failed in the host.
DISK_FULL_TEXT = re.compile(r'no space left on device|disk quota exceeded|winerror 112\b|errno 28\b|errno 122\b'
                            r'|not enough space on the disk|磁盘空间不足', re.I)


def _causes(error):
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        yield error
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)


def disk_full(error):
    if isinstance(error, str):
        return bool(DISK_FULL_TEXT.search(error))
    return any(isinstance(item, OSError) and (item.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', errno.ENOSPC))
                                              or getattr(item, 'winerror', None) == 112) for item in _causes(error))


def storage_code(error):
    """'disk_full' or 'storage_unreadable' for an OSError (or one in its causes), else None."""
    if disk_full(error):
        return 'disk_full'
    if any(isinstance(item, OSError) for item in _causes(error)):
        return 'storage_unreadable'
    return None


def route_body(code, detail=None, **extra):
    english, chinese = ROUTE[code]
    body = dict(error=english, error_zh=chinese, code=code)
    if detail:
        body['detail'] = str(detail)[:2000]
    body.update(extra)
    return body


def part_gone(number):
    return tuple(text.format(number=number) for text in (PART_GONE if number else SOURCE_GONE))


def refusal(failure, invalid_status=400):
    """(body, HTTP status) of what a chain route refuses: a code, an English and a Chinese sentence, and the original
    text only in `detail` (technical details and reports). Codes the engine already gives are kept as they are."""
    from . import chain_plan
    from .accel_use import LevelNotHere
    from .chain_runner import ChainBusy, ChainPartTooShort, ChainTooLong, PartGone, RedoRequestChanged
    if isinstance(failure, KeyError):
        return route_body('unknown_chain', 'Unknown chain or part: %s' % failure), 404
    if isinstance(failure, OSError):
        code = storage_code(failure)
        logging.warning('[FreeVideo] Long video storage failed (%s): %s', code, failure)
        return route_body(code, '%s: %s' % (type(failure).__name__, failure)), 507 if code == 'disk_full' else 500
    if isinstance(failure, ChainBusy):
        return route_body('busy', str(failure)), 409
    if isinstance(failure, LevelNotHere):
        return route_body('level_not_here', str(failure)), 409
    if isinstance(failure, RedoRequestChanged):  # Not 409: the part list reads that as another video generating.
        return route_body('redo_request_changed', str(failure)), 400
    if isinstance(failure, PartGone):       # Not 409, for the same reason.
        return {'error': str(failure), 'error_zh': failure.message_zh, 'code': failure.code, 'part': failure.number}, 410
    if isinstance(failure, ChainTooLong):
        return {'error': str(failure), 'error_zh': failure.message_zh, 'code': failure.code,
                'parts': failure.parts, 'max_parts': failure.limit}, 400
    if isinstance(failure, ChainPartTooShort):
        return {'error': str(failure), 'error_zh': failure.message_zh, 'code': failure.code,
                'min_seconds': failure.limit}, 400
    if isinstance(failure, chain_plan.PlanError):
        return {**failure.details, 'error': str(failure), 'code': failure.code}, 400
    if hasattr(failure, 'as_dict'):
        value = failure.as_dict()
        if isinstance(value.get('message_zh'), str):
            value.setdefault('error_zh', value['message_zh'])
        return {'error': str(failure), **value}, 400
    return route_body('invalid', str(failure)), invalid_status


def host_unavailable_body(direction):
    english, chinese = HOST_UNAVAILABLE['after' if direction == 'after' else 'other']
    return dict(error=english, error_zh=chinese, code='host_unavailable')


def block_failure(error):
    """The fields a failed part keeps next to its original `error` text: the engine's own code and sentences
    when the error carries them, else disk_full, storage_unreadable or generation_failed."""
    if isinstance(error, dict):  # a host status: {'error': text, 'code'?, 'error_en'?, 'error_zh'?}
        code, text = error.get('code'), error.get('error') or ''
        english, chinese = error.get('error_en'), error.get('error_zh')
    else:
        code, text = getattr(error, 'code', None), str(error)
        english = getattr(error, 'message_en', None) or getattr(error, 'error_en', None)
        chinese = getattr(error, 'message_zh', None) or getattr(error, 'error_zh', None)
        if not english and isinstance(chinese, str):
            english = text  # an engine error with a Chinese sentence says its English one as its message
    if not (isinstance(code, str) and re.fullmatch(r'[a-z][a-z0-9_]{0,63}', code)):
        code = (storage_code(error) if not isinstance(error, dict) else None) or (
            'disk_full' if disk_full(text) else 'generation_failed')
    if not (isinstance(english, str) and english and isinstance(chinese, str) and chinese):
        english, chinese = BLOCK.get(code, BLOCK['generation_failed'])
    return dict(code=code, error_en=english, error_zh=chinese)


def join_failure(error):
    code = 'disk_full' if disk_full(error) or disk_full(str(error)) else 'join_failed'
    english, chinese = JOIN[code]
    return dict(output_error_code=code, output_error_en=english, output_error_zh=chinese)


BLOCK_FIELDS = ('code', 'error_en', 'error_zh')
OUTPUT_FIELDS = ('output_error_code', 'output_error_en', 'output_error_zh')
