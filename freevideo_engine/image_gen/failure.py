"""Image failure codes and bounded, redacted diagnostics. No GPU imports."""
from datetime import datetime, timezone
import math
import json
from pathlib import Path, PurePosixPath
import platform
import re
import time
import traceback

from .. import __version__
from ..disk_space import ran_out
from . import card_room
from .image_model import H3, QWEN

MODEL_IDS = (H3, QWEN)
from ..exit_diagnostics import clean_reading, clean_sample, clean_memory_during_request
from ..diagnostic_resources import CPU_ALLOCATOR, commit_exhausted
from ..failure_details import KERNEL_CHECKS_FAILED, Redactor, kernel_check_report
from ..log_tail import said
from .loras import ERRORS as LORA_ERRORS, MESSAGES as LORA_MESSAGES


ERRORS = frozenset(('no_memory', 'small_memory', 'busy_video', 'busy', 'pack_missing', 'model_unavailable', 'model_unreadable',
                    'device_unavailable', 'gpu_kernels_failed', 'worker_exit', 'worker_stuck', 'timeout', 'cancelled', 'disk_full',
                    'invalid_request', 'invalid_prompt', 'invalid_dimensions', 'invalid_seed', 'too_many_images', 'output_unwritable',
                    'invalid_media', 'invalid_points', 'segment_not_installed', 'expand_unpainted', 'generation_failed')) | LORA_ERRORS
# Causes the next picture meets too, whatever its seed: no room on the disk, a model that is missing or damaged, a graphics
# card that is gone, a reference picture or a LoRA that cannot be used. Only for these is the rest of a batch taken out (service.batch_ended).
LASTING = frozenset(('disk_full', 'output_unwritable', 'pack_missing', 'model_unavailable', 'model_unreadable', 'device_unavailable',
                     'gpu_kernels_failed', 'small_memory', 'invalid_media', 'invalid_dimensions', 'too_many_images')) | LORA_ERRORS
NO_REPORT = frozenset(('small_memory', 'busy', 'invalid_request', 'invalid_prompt', 'invalid_dimensions', 'invalid_seed',
                       'too_many_images', 'invalid_media', 'invalid_points', 'segment_not_installed', 'cancelled',
                       'disk_full', 'invalid_layout', 'expand_unpainted')) | LORA_ERRORS
STAGES = ('start', 'load', 'text', 'encode', 'denoise', 'decode')
KINDS = ('generate', 'edit', 'cast', 'compose', 'download', 'install')
# Each failure in English and Chinese. The image page writes the same sentences in imageGenError (a test keeps the
# codes both have equal); these reach API and agent callers as message_en and message_zh.
MESSAGES = {
    **LORA_MESSAGES,
    'no_memory': ('Not enough GPU memory to generate this image. Try again.',
                 '显存不足，无法生成这张图。请重试。'),
    'small_memory': ('This Mac has less than 16 GB of memory and cannot generate images.',
                    '这台 Mac 的内存不足 16 GB，无法生成图片。'),
    'busy_video': ('A video is generating. Try again when it finishes.',
                  '视频正在生成，完成后再试。'),
    'busy': ('Another image task is running. Wait for it to finish, then try again.',
            '还有图片任务在进行，完成后再试。'),
    'pack_missing': ('The image model is not installed. It can be downloaded under "Models" in Settings.',
                    '图像生成模型还没有安装，可以在“设置”的“模型”里下载。'),
    'model_unavailable': ('The chosen image model needs an NVIDIA graphics card, which this computer does not have. Use Qwen-Image 2.1 instead.',
                         '所选的图像模型需要 NVIDIA 显卡，这台电脑没有。请改用 Qwen-Image 2.1。'),
    'model_unreadable': ('The image model files could not be read. On the Launch page of the launcher, choose "Stop FreeVideo", click "Check files" or "Repair" in the image model row, then start FreeVideo and try again.',
                        '无法读取图像模型的文件。请在启动器的“启动”页点“停止 FreeVideo”，在图像模型一栏点“检查文件”或“修复”，完成后重新启动再试。'),
    'device_unavailable': ('The graphics card is not available. Restart the computer, then generate again. If it happens again, update the NVIDIA driver.',
                          '显卡无法使用。请重启电脑后重新生成；如仍然出现，请更新 NVIDIA 显卡驱动。'),
    'gpu_kernels_failed': ("The graphics card's computation check did not pass. Update the graphics card driver, then restart "
                           'FreeVideo. If the check still does not pass, download the report and report the problem.',
                           '显卡的计算检查未通过。请更新显卡驱动后重新启动 FreeVideo；如仍未通过，请下载报告并提交问题。'),
    'worker_exit': ('Image generation stopped unexpectedly. Try again.',
                   '图像生成意外停止，请重试。'),
    'worker_stuck': ('The previous generation has not fully ended, so this image was not started. Wait a moment and try again. If it happens again, restart FreeVideo.',
                    '上一次生成还没有完全结束，这张图片未能开始生成。请稍后重试；如再次出现，请重启 FreeVideo。'),
    'timeout': ('This image took too long and was stopped. Try again.',
               '这张图片用时过长，已停止。请重试。'),
    'expand_unpainted': ('Nothing was painted around it. Try again.', '外面没有画出来，请重试。'),
    'disk_full': ('Saving the image failed: the disk is full. Free some space, then generate again.',
                 '保存图片时出错：磁盘空间不够，空出空间后再生成。'),
    'generation_failed': ('Image generation ran into an error. Try again.',
                         '图像生成时出错，请重试。'),
    'invalid_request': ('The image settings are invalid. Adjust them and try again.',
                       '图片设置有误，请调整后重试。'),
    'invalid_prompt': ('Enter a prompt first.', '请先填写提示词。'),
    'invalid_dimensions': ('The image size is outside what the chosen model supports. Change the size and try again.',
                          '图片尺寸超出所选模型支持的范围。请调整尺寸后重试。'),
    'invalid_seed': ('The seed is not valid. Clear it or use a smaller whole number, then try again.',
                    '随机种子无效。请清空种子或改用较小的整数后重试。'),
    'too_many_images': ('There are more reference images than the chosen model supports. Remove some and try again.',
                       '参考图超过所选模型支持的数量。请减少参考图后重试。'),
    # The engine's sentence names no key: the image view's card, which has Retry and Report a problem, says its own.
    'output_unwritable': ('FreeVideo could not save this image. Try again.', 'FreeVideo 未能保存这张图片，请重试。'),
    'invalid_media': ('This image could not be read. Choose another image.',
                     '这张图无法读取。请重新选择一张。'),
    'invalid_points': ('Choose 1 to 16 points inside the image, with at least one to select (1 selects, 0 excludes).',
                      '请在图片内选 1 到 16 个点，其中至少一个是选中点（1 表示选中，0 表示排除）。'),
    'segment_not_installed': ('The click-select model is not installed. Download it first.',
                             '点选模型尚未安装，请先下载点选模型。'),
}
MESSAGE_EN = {code: pair[0] for code, pair in MESSAGES.items()}
MESSAGE_ZH = {code: pair[1] for code, pair in MESSAGES.items()}
_DEVICE = re.compile(
    r'cuda.*(?:initializ|device.*(?:lost|unavailable|removed)|invalid device ordinal|'
    r'driver.*(?:insufficient|too old|mismatch|shutting down)|context.*destroyed|system not yet initialized)|'
    r'(?:no|not any).*cuda(?:-capable)? (?:gpu|device)|'
    r'(?:no nvidia driver|found no nvidia driver|not compiled with cuda|'
    r'cuda-capable device\(s\) (?:is/are|is|are) busy or unavailable|cuda is not available)|'
    r'(?:gpu|device) (?:has been |was )?(?:lost|removed)|'
    r'nvidia driver.*(?:too old|initializ|not found|unavailable)|'
    # The driver's management library did not start: PyTorch asks it before it gives out the first memory.
    r'nvmlInit|NVML_SUCCESS.*INTERNAL ASSERT|'
    r'cudaError(?:InitializationError|DeviceUninitialized|DeviceLost|SystemNotReady|InsufficientDriver)', re.I)
_MODEL = re.compile(
    r'safetensors?|(?:deserializ|invalid|incomplete|too large).*header|'
    r'(?:checkpoint|weights?).*(?:cannot|could not|unable|failed|corrupt|unreadable|mismatch)|'
    r'pytorchstreamreader|unexpected (?:end of file|eof)', re.I)
_MODEL_FILE = re.compile(r'\S+\.safetensors\S*', re.I)
_MPS_MEMORY = re.compile(r'MPS backend out of memory', re.I)
_LIMIT = 16 * 1024
# On a Mac the GPU's memory is the machine's: the same failure, in its words.
UNIFIED_MESSAGES = {'no_memory': ('Not enough memory to generate this image. Try again.',
                                  '内存不足，无法生成这张图。请重试。')}
HOST_MESSAGE = ('The Windows paging file is too small to load the image model. '
                'To make the paging file larger: search the Start menu for “Advanced system settings”, open Performance › Settings › Advanced › Virtual memory › Change, choose “System managed size”, then restart the computer.', 'Windows 的分页文件太小，无法加载图像模型。如需调大分页文件：在开始菜单搜索“高级系统设置”，依次打开“性能”的“设置”、“高级”、“虚拟内存”的“更改”，选“系统管理的大小”，然后重启电脑。')
UNIFIED_MESSAGE_ZH = {code: pair[1] for code, pair in UNIFIED_MESSAGES.items()}
HOST_MESSAGE_ZH = HOST_MESSAGE[1]


def host_memory_shortage(error):
    """The machine's own memory ran out, not the card's."""
    return commit_exhausted(error)


def ended_short(error):
    """Which memory a process this one started ended for want of (H3's words are read in one of its own): 'gpu_oom',
    'ram_pressure' or None. Only its log says so; the video's own reading of it is used."""
    if type(error).__name__ != 'WorkerExit':
        return None
    from ..adaptive import classify_failure
    kind = classify_failure(error)['kind']
    return kind if kind in ('gpu_oom', 'ram_pressure') else None


def memory_need(context):
    """What a request refused at admission needs and what it was planned against (bytes), and how many reference pictures it
    carries, or None: a refusal that is not about the card's memory (host memory, a plan that fitted) has no such numbers."""
    plan = getattr(context, 'plan', None)
    if not isinstance(plan, dict) or plan.get('feasible') is not False or plan.get('host_mode') == 'insufficient':
        return None
    need, free = plan.get('need_bytes'), plan.get('budget_bytes')
    if type(need) is not int or type(free) is not int or not 0 <= free < need:
        return None
    references = (getattr(context, 'request', None) or {}).get('references')
    return dict(need_bytes=need, free_bytes=free, references=references if type(references) is int and references >= 0 else 0)


def append_other_usage(result, machine):
    from ..other_usage import at_failure, fact, join
    value = at_failure(result.get('error'), machine)
    result['other_usage'] = value
    for key, zh in (('message_zh', True), ('message_en', False)):
        if value and result.get(key):
            result[key] = join(result[key], fact(value, zh=zh), zh=zh)
    return result


class FailureError(ValueError):
    """Admission rejection with the same safe status as the HTTP reply."""
    def __init__(self, status):
        super().__init__(status['error'])
        self.status = dict(status)
        self.code = status['error']
        self.report_id = status['report_id']
        self.stage = status['stage']


def built_kernel_failed(error):
    """Whether a kernel built on this computer was refused by it, or did not compile or load: the same picture can be
    made with PyTorch's own kernels (local_build)."""
    from ..kernel_failure import compile_failed
    from ..local_build import refusal
    return refusal(error) or compile_failed(error)


def _said_of_model(error):
    """A process that ended without an error of its own names the files it was reading, and that is no fault of theirs."""
    words = said(error)
    return words if getattr(error, 'traced', True) else _MODEL_FILE.sub('', words)


def classify_exception(error, *, stage='start', cancelled=False):
    if cancelled:
        return 'cancelled'
    chain, seen = [], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        chain.append(error)
        error = error.__cause__ or (None if error.__suppress_context__ else error.__context__)
    if chain and isinstance(chain[0], ValueError) and str(chain[0]) == 'expand_unpainted':
        return 'expand_unpainted'
    if chain and commit_exhausted(chain[0]):
        return 'no_memory'
    for item in chain:
        names = {cls.__name__ for cls in type(item).__mro__}
        if isinstance(item, MemoryError) or names & {'OutOfMemoryError', 'ResourceBudgetError'} or _MPS_MEMORY.search(said(item)) or CPU_ALLOCATOR.search(said(item)):
            return 'no_memory'
    if any(ended_short(item) for item in chain):
        return 'no_memory'
    if chain and ran_out(chain[0]):
        return 'disk_full'
    # The GPU's own kernel checks found no working path (kernel_capabilities): nothing on this card can run until the
    # driver or the installation changes, so it is said as such, not as a step that failed.
    if any(str(item).startswith(KERNEL_CHECKS_FAILED) for item in chain):
        return 'gpu_kernels_failed'
    for item in chain:
        cuda_init = any(frame.f_globals.get('__name__') == 'torch.cuda'
                        and frame.f_code.co_name in ('_lazy_init', '_check_driver')
                        for frame, _ in traceback.walk_tb(item.__traceback__))
        if _DEVICE.search(said(item)) or type(item).__name__ == 'DeferredCudaCallError' or cuda_init:
            return 'device_unavailable'
    for item in chain:
        model_frame = any(frame.f_globals.get('__name__') in (
            'freevideo_engine.image_gen.qwen_weights', 'freevideo_engine.image_gen.qwen_te_weights',
            'freevideo_engine.streamed_weights') for frame, _ in traceback.walk_tb(item.__traceback__))
        if (type(item).__name__ in ('SafetensorError', 'SafetensorsError') or _MODEL.search(_said_of_model(item))
                or stage == 'load' and isinstance(item, (OSError, EOFError))
                or stage == 'load' and type(item).__name__ == 'JSONDecodeError'
                or model_frame and isinstance(item, (ValueError, KeyError, OSError, EOFError))):
            return 'model_unreadable'
    return 'generation_failed'


def _number(value):
    return (type(value) is int and 0 <= value < 2**64
            or type(value) is float and math.isfinite(value) and value >= 0)


def seed_redactor(redactor, value, names=True):
    """Seed before allowlisting; escaped and multiline echoes must also disappear.

    `names` is for a request, where a person's or scene's `name` is user text. The machine record has `name`
    fields of its own (a Mac's device name), which the report keeps."""
    redactor.structured(value)
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ('prompt', 'negative_prompt', 'prompt_text', 'scene', *(('name',) if names else ())) and isinstance(item, str) and item:
                redactor.prompts.update((item, repr(item)[1:-1], json.dumps(item, ensure_ascii=True)[1:-1],
                                         json.dumps(item, ensure_ascii=False)[1:-1]))
                redactor.prompts.update(line for line in item.splitlines() if line.strip())
            elif isinstance(item, (dict, list)):
                seed_redactor(redactor, item, names)
    elif isinstance(value, list):
        for item in value:
            seed_redactor(redactor, item, names)


def clean(value, redactor, depth=0):
    """Reapply redaction at the parent boundary; keep only bounded JSON values."""
    if depth > 8:
        return None
    if isinstance(value, str):
        return redactor.text(value)[:_LIMIT]
    if value is None or type(value) is bool or _number(value):
        return value
    if isinstance(value, dict):
        value = redactor.structured(value)
        return {redactor.text(str(key))[:128]: clean(item, redactor, depth + 1)
                for key, item in list(value.items())[:64]}
    if isinstance(value, (list, tuple)):
        return [clean(item, redactor, depth + 1) for item in value[:64]]
    return None


def safe_plan(value, redactor):
    from dataclasses import fields
    from .image_policy import ImagePlan
    if hasattr(value, 'to_dict'):
        value = value.to_dict()
    if not isinstance(value, dict):
        return None
    return {field.name: clean(value[field.name], redactor) for field in fields(ImagePlan) if field.name in value}


def exception_details(error, redactor, code):
    # Stack locations without source lines or locals: neither can safely enter a report.
    trace, seen = [], set()
    item = error
    while item is not None and id(item) not in seen and len(seen) < 8:
        seen.add(id(item))
        trace.append('Traceback (most recent call last):')
        for frame in traceback.extract_tb(item.__traceback__, limit=32):
            trace.append('  File "%s", line %d, in %s' % (redactor.path(frame.filename), frame.lineno, frame.name))
        trace.append('%s: %s' % (type(item).__name__, str(item)))
        item = item.__cause__ or (None if item.__suppress_context__ else item.__context__)
        if item is not None:
            trace.append('Caused by:')
    return dict(code=code, **{'class': redactor.text(type(error).__name__)[:128],
                            'message': redactor.text(str(error))[:2048],
                            'traceback': redactor.text('\n'.join(trace))[:_LIMIT]})


class StageTimes:
    def __init__(self, clock=None):
        self.clock = clock or time.monotonic
        self.started = self.entered = self.clock()
        self.stage = 'start'
        self.elapsed = {}

    def enter(self, stage):
        if stage not in STAGES or stage == self.stage:
            return
        now = self.clock()
        self.elapsed[self.stage] = self.elapsed.get(self.stage, 0.) + max(0., now - self.entered)
        self.stage, self.entered = stage, now

    def snapshot(self):
        now = self.clock()
        elapsed = dict(self.elapsed)
        elapsed[self.stage] = elapsed.get(self.stage, 0.) + max(0., now - self.entered)
        return [dict(stage=stage, seconds=round(seconds, 6)) for stage, seconds in elapsed.items()]

    def seconds(self):
        return max(0., self.clock() - self.started)


_H3_PLAN_INTS = ('resident_layers', 'kept_layers', 'vae_tile_size', 'planned_peak_bytes', 'budget_bytes', 'card_total_bytes',
                 'card_free_bytes', 'sequence_rows', 'pinned_layers', 'pinned_bytes')
_H3_PLAN_FLAGS = ('vae_tiling', 'feasible', 'shared_card', 'capped', 'sparing')
# The last steps of a picture whose seconds its report gives.
SHORTAGES_KEPT = 16
STEPS_KEPT = 32
_GPU_READING = ('total_bytes', 'used_bytes', 'budget_bytes', 'owned_credit_bytes', 'native_credit_bytes')


class Context:
    def __init__(self, action, value):
        self.redactor = Redactor()
        self.timing = StageTimes()
        self.kind = action if action in KINDS else 'generate'
        self.request = {}
        self.machine = {}
        self.plan = None
        self.pack = None
        self.start_memory = None
        # The card as the admission check read it (memory_budget): numbers only.
        self.gpu_reading = {}
        # H3 Image: the placement the worker planned with, and the last progress the service heard (numbers and
        # fixed words), kept for a report when the worker ends without answering.
        self.h3_plan = {}
        self.progress = None
        # The part of the text stage spent loading the text encoder: when it began, and the seconds so far.
        self.encoder_load_since = None
        self.encoder_load_seconds = None
        # Readings taken every few seconds while the worker runs (service.MemorySampler): numbers and fixed words only.
        self.memory_sampler = None
        # Windows: this process's share of the card while the picture was made (card_room.Watch), and how long each of
        # the last steps took: a picture that stands still leaves them too.
        self.card = {}
        self.step_at, self.step_seconds = None, []
        # Every try of this picture that ran out of memory, and what it was held to.
        self.shortages = []
        self.card_wait = {}     # how long it waited for room on the card (card_wait.Wait.record)
        self.asked = None   # what was asked for, and what was free on the card then (the service's as_it_worked)
        self.update_request(value)

    def note_start(self):
        """Memory readings when the request begins; the worker's own are lost if it is ended."""
        from ..exit_diagnostics import memory_sample
        self.start_memory = memory_sample()

    def note_plan(self, value):
        if not isinstance(value, dict):
            return
        facts = {key: value[key] for key in _H3_PLAN_INTS if type(value.get(key)) is int and value[key] >= 0}
        facts.update({key: value[key] for key in _H3_PLAN_FLAGS if type(value.get(key)) is bool})
        if value.get('host_mode') in ('pinned', 'pageable', 'insufficient'):
            facts['host_mode'] = value['host_mode']
        canvas = value.get('canvas')
        if (isinstance(canvas, list) and len(canvas) == 2 and all(type(item) is int and 0 < item < 2**20 for item in canvas)):
            facts['canvas'] = list(canvas)
        if facts:
            self.h3_plan = facts

    def note_encoder_load(self, loading):
        now = self.timing.clock()
        if loading and self.encoder_load_since is None:
            self.encoder_load_since = now
        elif not loading and self.encoder_load_since is not None:
            self.encoder_load_seconds = (self.encoder_load_seconds or 0.) + max(0., now - self.encoder_load_since)
            self.encoder_load_since = None

    def note_progress(self, stage, fraction):
        if stage in STAGES and _number(fraction):
            self.progress = dict(stage=stage, fraction=round(float(fraction), 3))
            now = self.timing.clock()
            if stage == 'denoise':
                if self.step_at is not None:
                    self.step_seconds = (self.step_seconds + [round(max(0., now - self.step_at), 2)])[-STEPS_KEPT:]
                self.step_at = now
            else:
                self.step_at = None

    def note_card(self, value):
        self.card.update({key: value[key] for key in card_room.FIELDS if type(value.get(key)) is int and value[key] >= 0})

    def note_shortage(self, value, row):
        """A try that ran out of memory: numbers and fixed words only."""
        fact = {key: value[key] for key in ('width', 'height') if type(value.get(key)) is int}
        fact['stage'] = row.get('stage') if row.get('stage') in STAGES else self.timing.stage
        edge = value['h3'].get('reference_edge') if isinstance(value.get('h3'), dict) else None
        if type(edge) is int:
            fact['reference_edge'] = edge
        fact.update({key: row[key] for key in ('limit_bytes', 'free_bytes') if type(row.get(key)) is int and row[key] >= 0})
        if row.get('memory') in ('host', 'ram'):
            fact['memory'] = row['memory']
        fact['without_limit'] = value.get('without_limit') is True
        self.shortages = (self.shortages + [fact])[-SHORTAGES_KEPT:]

    def update_request(self, value):
        if not isinstance(value, dict):
            return
        seed_redactor(self.redactor, value)
        images = value.get('images')
        references = len(images) if isinstance(images, list) else 0
        if self.kind == 'compose' and isinstance(value.get('people'), list):
            references = len(value['people']) + int(bool(value.get('scene_image')))
        if self.kind in ('generate', 'edit', 'cast'):
            self.kind = value.get('kind') if value.get('kind') in ('generate', 'edit', 'cast') else ('edit' if references else 'generate')
        self.request = dict(references=references)
        # Which model was asked for: one of the two fixed ids, never free text.
        if value.get('model') in MODEL_IDS:
            self.request['model'] = value['model']
        for key in ('width', 'height', 'steps', 'seed'):
            item = value.get(key)
            if type(item) is int and -2**63 <= item < 2**64 and (key == 'seed' or item > 0):
                self.request[key] = item

    def set_machine(self, machine):
        if isinstance(machine, dict):
            seed_redactor(self.redactor, machine, names=False)
            self.machine = machine

    def report(self, code, *, row=None, error=None, video_busy=False, worker_restarts=0, outcome='failed', forecast=None):
        row = row if isinstance(row, dict) else {}
        seed_redactor(self.redactor, row)
        stage = row.get('stage') if row.get('stage') in STAGES else self.timing.stage
        details = exception_details(error, self.redactor, code) if error is not None else row.get('error')
        details = details if isinstance(details, dict) else {}
        details = {key: self.redactor.text(str(details.get(key) or ''))[:limit]
                   for key, limit in (('class', 128), ('message', 2048), ('traceback', _LIMIT))}
        details['code'] = code
        stages = row.get('stages')
        if isinstance(stages, list):
            stages = [dict(stage=item['stage'], seconds=item['seconds']) for item in stages[:32]
                      if isinstance(item, dict) and item.get('stage') in STAGES and _number(item.get('seconds'))]
        if not stages:
            stages = self.timing.snapshot()
        observed = {}
        # Older installations keep this inventory in the setup receipt. Reuse
        # the video's device matching rule; never start a CUDA probe to report failure.
        if self.machine.get('setup_run'):
            try:
                from ..effort_forecast import same_device
                device = (self.machine.get('device_identity') if self.machine.get('device_backend') == 'mps'
                          else self.machine.get('gpu_uuid'))
                with (Path(self.machine['setup_run']) / 'plan.json').open('rb') as stream:
                    raw = stream.read(1024 * 1024 + 1)
                if len(raw) <= 1024 * 1024:
                    found = json.loads(raw).get('inventory', {}).get('hardware', {})
                    if isinstance(found, dict) and same_device(found, device):
                        observed = {key: found[key] for key in ('gpu_name', 'vram_total', 'ram_total', 'system') if key in found}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                pass
        if isinstance(self.machine.get('hardware'), dict):
            observed.update(self.machine['hardware'])
        device = self.machine.get('device_identity')
        device = device if isinstance(device, dict) else {}
        hardware = dict(gpu_name=observed.get('gpu_name') or self.machine.get('gpu_name') or device.get('name'),
                        system=observed.get('system') or self.machine.get('system') or platform.system())
        for key in ('vram_total', 'ram_total'):
            item = observed.get(key) or self.machine.get(key) or device.get('unified_ram_bytes')
            hardware[key] = item if _number(item) else None
        if hardware['ram_total'] is None:
            try:
                from ..system import system_memory
                hardware['ram_total'] = system_memory()['total_bytes']
            except (OSError, ValueError, KeyError):
                pass
        pack = None
        if isinstance(self.pack, dict):
            missing = self.pack.get('missing', [])
            missing = missing if isinstance(missing, list) else []
            pack = dict(ready=bool(self.pack.get('ready')), missing=[name for name in missing[:64]
                        if isinstance(name, str) and not PurePosixPath(name).is_absolute()
                        and not any(part in ('..', '.') for part in name.split('/'))
                        and not any(char in name for char in ('\\', ':'))])
            size = self.pack.get('total_bytes')
            if _number(size):
                pack['bytes'] = size
        hardware = {key: clean(value, self.redactor) for key, value in hardware.items()}
        geometry = {key: self.request[key] for key in ('width', 'height') if key in self.request}
        plan = safe_plan(row.get('plan') if row.get('plan') is not None else self.plan, self.redactor)
        # Macs only: which attention kernel ran and why it left MLX (mlx_attention.summary).
        attention = row.get('attention')
        extra = dict(attention=clean(attention, self.redactor)) if isinstance(attention, dict) else {}
        if isinstance(forecast, dict):
            extra['forecast'] = {key: value for key, value in forecast.items() if key in ('basis', 'typical_seconds', 'predicted') and clean(value, self.redactor) is not None}
        if code == 'gpu_kernels_failed':
            checks = kernel_check_report(self.redactor.text)
            if checks:
                extra['kernel_checks'] = checks
        return dict(schema='freevideo.image-report', schema_version=1, **extra,
                    created_at=datetime.now(timezone.utc).isoformat(), kind=self.kind,
                    analysis=dict(version=__version__, hardware=hardware, geometry=geometry),
                    summary=dict(request_seconds=self.timing.seconds()), request=dict(self.request),
                    outcome=outcome, plan=plan, stages=stages, stage_at_failure=stage if outcome == 'failed' else None,
                    current_stage=stage if outcome == 'running' else None, error=details if outcome == 'failed' else None, pack=clean(pack, self.redactor),
                    service=self.service(video_busy, worker_restarts, error))

    def service(self, video_busy, worker_restarts, error):
        service = dict(video_busy=bool(video_busy), worker_restarts=worker_restarts)
        if self.start_memory:
            service['memory_at_request_start'] = clean_sample(self.start_memory)
        gpu = {key: self.gpu_reading[key] for key in _GPU_READING if type(self.gpu_reading.get(key)) is int
               and self.gpu_reading[key] >= 0}
        if type(self.gpu_reading.get('owned_unreported')) is bool and gpu:
            gpu['owned_unreported'] = self.gpu_reading['owned_unreported']
        if gpu:
            from ..diagnostic_resources import card_room
            room = card_room(self.gpu_reading.get('card_room'))
            service['gpu_at_request_start'] = dict(gpu, card_room=room) if room else gpu
        if self.h3_plan:
            service['h3_plan'] = dict(self.h3_plan)
        if self.card:
            service['card'] = dict(self.card)
        if self.card_wait:
            service['card_wait'] = dict(self.card_wait)
        if self.shortages:
            service['shortages'] = [dict(fact) for fact in self.shortages]
        if self.step_seconds:
            service['step_seconds'] = list(self.step_seconds)
        if self.progress:
            service['progress_at_exit'] = dict(self.progress)
        # A load still going on is counted up to now: a request that failed in it, or a report made while it runs.
        since, seconds = self.encoder_load_since, self.encoder_load_seconds
        if since is not None:
            seconds = (seconds or 0.) + max(0., self.timing.clock() - since)
        if seconds is not None:
            service['text_encoder_load_seconds'] = round(seconds, 3)
        # Numbers and fixed words only, taken by the service when it saw the worker end.
        reading = clean_reading(getattr(error, 'exit_reading', None))
        if reading:
            service['worker_exit'] = reading
        sampler = self.memory_sampler
        if sampler is not None:
            cleaned = clean_memory_during_request(sampler.summary(is_failure=error is not None))
            if cleaned:
                service['memory_during_request'] = cleaned
        return service
