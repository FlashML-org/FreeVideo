"""A report packed into a private temporary file, to be read before it is saved."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
import uuid
import zipfile

from .long_paths import io_path


# A line longer than this is shown in pieces, so that one unbroken file stays quick to scroll.
LINE_LIMIT = 4000
PREFIX = 'freevideo-report-'
# A folder this old was left by a run that could not remove it (ended by force, power cut, a file still open).
LEFTOVER_SECONDS = 86400
# Logs can hold runs of NUL after a crash or a power cut and are shown all the same; another file that is
# largely NUL is not text.
TEXT_SUFFIXES = ('.log', '.txt', '.json', '.jsonl', '.csv', '.ini', '.toml', '.yaml', '.yml')
NUL_SHARE = .3


def _sweep(parent):
    """Remove report folders left behind long ago: only ones holding nothing but what a draft writes."""
    try:
        found = list(io_path(parent).glob(PREFIX + '*'))
    except OSError:
        return
    for folder in found:
        try:
            if (not folder.is_symlink() and folder.is_dir() and time.time() - folder.stat().st_mtime > LEFTOVER_SECONDS
                    and all(item.name in ('report.zip', 'recent.json') for item in folder.iterdir())):
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue


def lines(text):
    return [part for line in text.split('\n') for part in
            ([line[i:i + LINE_LIMIT] for i in range(0, len(line), LINE_LIMIT)] or [''])]


def summary(text, t):
    """One block of short lines per generation, made from the record text; empty when it cannot be read."""
    kinds = dict(gpu_oom=t('out of graphics memory', '显存不足'), ram_pressure=t('out of system memory', '内存不足'),
                 cuda_error=t('graphics card error', '显卡错误'), cancelled=t('canceled', '已取消'),
                 timeout=t('timed out', '超时'), invalid_pixels=t('invalid picture', '画面无效'))
    other = t('other error', '其他错误')
    try:
        rows = json.loads(text)['generations']
        return [_block(row, t, kinds, other) for row in rows]
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
        return []


def _block(row, t, kinds, other):
    first = [time.strftime('%m-%d %H:%M', time.localtime(row['written_epoch']))]
    if row.get('version'):
        first.append(row['version'])
    if row.get('status') in ('complete', 'reused'):
        first.append(t('complete', '完成'))
    elif row.get('error_kind'):
        first.append(t('not completed: {kind}', '未完成：{kind}', dict(kind=kinds.get(row['error_kind'], other))))
    else:
        first.append(t('not completed', '未完成'))
    result = [' · '.join(first)]
    geometry, hardware = row.get('geometry') or {}, row.get('hardware') or {}
    request = []
    if geometry.get('width') and geometry.get('height'):
        request.append('%d×%d' % (geometry['width'], geometry['height']))
    if geometry.get('frames') and geometry.get('fps'):
        request.append(t('{seconds} s', '{seconds} 秒', dict(seconds='%g' % round(geometry['frames'] / geometry['fps'], 1))))
    card = [hardware['gpu_name']] if hardware.get('gpu_name') else []
    if hardware.get('vram_total'):
        card.append('%d GB' % round(hardware['vram_total'] / 2**30))
    stages = {item.get('stage'): item.get('seconds') for item in row.get('stages') or []}
    sampled = row.get('sampling_passes') or []
    passes = [(item.get('timing') or {}).get('sample_seconds') for item in sampled]
    earlier = None      # the first pass's seconds when they were spent by the preview or stopped run this one went on from
    timed = [(t('encoding {seconds} s', '编码 {seconds} 秒', dict(seconds='{}')), stages.get('text_encoding'))]
    if len(passes) > 1 and passes[0] is not None:
        if sampled[0].get('from_earlier_request') == 'preview':
            earlier = t('First pass reused from an earlier preview: {seconds} s, not part of this time',
                        '沿用之前预览的一采：{seconds} 秒，不算在这次用时里', dict(seconds=round(passes[0])))
        elif sampled[0].get('from_earlier_request') == 'stopped_run':
            earlier = t('First pass reused from an earlier stopped run: {seconds} s, not part of this time',
                        '沿用之前停下那次的一采：{seconds} 秒，不算在这次用时里', dict(seconds=round(passes[0])))
        else:
            timed.append((t('first pass {seconds} s', '一采 {seconds} 秒', dict(seconds='{}')), passes[0]))
        timed.append((t('second pass {seconds} s', '二采 {seconds} 秒', dict(seconds='{}')), passes[1]))
    else:
        alone = passes[0] if len(passes) == 1 and passes[0] is not None else stages.get('sampling')
        timed.append((t('sampling {seconds} s', '采样 {seconds} 秒', dict(seconds='{}')), alone))
    timed.append((t('decoding {seconds} s', '解码 {seconds} 秒', dict(seconds='{}')), stages.get('decode_save')))
    for part in (request, card, [words.format(round(seconds)) for words, seconds in timed if seconds is not None]):
        if part:
            result.append(' · '.join(part))
    return result + ([earlier] if earlier else [])


class ReportDraft:
    def __init__(self, fallback=None):
        """In the temporary folder; in fallback (a folder of the installation) when that cannot be used."""
        self.fallback = Path(fallback) if fallback is not None else None
        self.discarded = False
        self.moved = False
        self.collection_errors = 0
        try:
            _sweep(tempfile.gettempdir())
            if self.fallback is not None:
                _sweep(self.fallback)
            self._place(Path(tempfile.mkdtemp(prefix=PREFIX)))
        except OSError:
            if not self.relocate():
                raise

    def _place(self, folder):
        self.folder, self.path = folder, folder / 'report.zip'

    def relocate(self):
        """Start again in the fallback folder. False when there is none, it was already used, or cannot be."""
        if self.discarded or self.moved or self.fallback is None:
            return False
        self.moved = True
        try:
            io_path(self.fallback).mkdir(parents=True, exist_ok=True)
            folder = Path(tempfile.mkdtemp(prefix=PREFIX, dir=str(self.fallback)))
        except OSError:
            return False
        if getattr(self, 'folder', None) is not None:
            shutil.rmtree(io_path(self.folder), ignore_errors=True)
        self._place(folder)
        return True

    def entries(self):
        """Every file in the report with its size, in the order it was packed."""
        with zipfile.ZipFile(io_path(self.path)) as archive:
            return [(item.filename, item.file_size) for item in archive.infolist()]

    def text(self, name):
        """The whole of one file; None when it is not text."""
        with zipfile.ZipFile(io_path(self.path)) as archive:
            data = archive.read(name)
        if b'\0' in data and Path(name).suffix.lower() not in TEXT_SUFFIXES and data.count(0) > len(data) * NUL_SHARE:
            return None
        return re.sub('\0+', lambda run: '\u2400' + ('\u00d7%d' % len(run[0]) if len(run[0]) > 1 else ''),
                      data.decode('utf-8', errors='replace'))

    def save(self, output, overwrite=False):
        """Copy the file as it is. Without overwrite an existing file is never written over."""
        target = Path(output)
        partial = target.with_name('.%s.%s.partial.zip' % (target.name, uuid.uuid4().hex[:8]))
        if not overwrite and io_path(target).exists():
            raise FileExistsError(str(target))
        io_path(target).parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(io_path(self.path), io_path(partial))
            os.replace(io_path(partial), io_path(target))
        finally:
            try:
                io_path(partial).unlink()
            except OSError:
                pass

    def discard(self):
        self.discarded = True
        shutil.rmtree(io_path(self.folder), ignore_errors=True)
