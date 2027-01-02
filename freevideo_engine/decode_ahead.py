"""Work that decoding needs, done beside the second pass: the sound is decoded and the video decoder is loaded.

The second pass keeps the first pass's sound (two_pass: audio_policy), so the sound's latents are final before it begins.
A thread of its own loads the sound decoder, decodes them and then loads the video decoder. After sampling the sound goes
into decode_to_file and the decoders into the table of resident models, where decode_to_file looks for them anyway.

Only what does not change a bit of the video is done here:
- The thread has a CUDA stream of its own, waits for it before it hands anything over, and uses no autocast, as decode.py
  does for the sound.
- PyTorch's TF32 switch belongs to the whole process, and sampling turns it on for some of its products. The conversion of
  the video decoder to INT8 needs it off, so that part (0.2 s) stays with the calling thread, after sampling. The sound
  decoder has convolutions only, which another switch governs that nothing changes while sampling.
- The sound is used only if the latents sampling returns are the ones it was decoded from, bit for bit.
- Anything that goes wrong in the thread is let go of, and decoding does its work itself as before.

The table of resident models is not safe for threads: it is read and written by the calling thread only.

It runs only where the whole video model lies on the card and the memory is there (fits). FREEVIDEO_FINISH_AHEAD=off
turns it off.
"""
import json
import os
from pathlib import Path
import threading
import time

GiB = 1 << 30
SWITCH = 'FREEVIDEO_FINISH_AHEAD'
DEVICE = 'cuda'
# The sound decoder's weights (0.6 GB) and what decoding with it takes beside them.
SOUND_BYTES = 2 * GiB
# What stays free beside the planned peak of sampling and the bytes asked for. The plan of a first video is an estimate, the
# memory one stream has freed cannot serve another before the allocator gives it back, and other programs may take some.
MARGIN_BYTES = 3 * GiB
# How long a stopped request waits for the thread. It looks for the end after every 256 MB it has read.
STOP_SECONDS = 1.
# Longer than any load that is still worth waiting for once sampling is over.
WAIT_SECONDS = 60.

_ran_out = False    # sampling ran out of memory beside this work in this process: not tried again


class Stopped(Exception):
    """The request does not need this work any more."""


def switched_off():
    return os.environ.get(SWITCH, '').lower() in ('0', 'off', 'false')


def sound_key(base):
    """The resident table's identity of the sound decoder."""
    from .resident_models import file_identity, key
    return key([file_identity(path) for path in sorted((Path(base)/'audio_vae').iterdir()) if path.is_file()])


def decoder_key(base, *, linear_compute_cache, int8):
    """The resident table's identity of the video decoder in the form a decode uses."""
    from .resident_models import file_identity, key
    identity = key([file_identity(path) for path in sorted((Path(base)/'vae').iterdir()) if path.is_file()])
    return key([identity, 'decoder-int8-convrot-v1' if int8 else 'decoder-fp16-linear-v1']) if linear_compute_cache else identity


def decode_sound(audio_vae, audio_latents, device):
    """The sound of these latents as float samples in host memory, [channels, samples]."""
    import torch
    audio_mean = torch.tensor(audio_vae.config.latents_mean, device=device).view(1, -1, 1)
    audio_std = torch.tensor(audio_vae.config.latents_std, device=device).view(1, -1, 1)
    audio = audio_vae.decode(audio_latents * audio_std + audio_mean, return_dict=False)[0]
    return audio.float().permute(1, 0, 2)[0].cpu()


def within_room(work, device='cuda', give_way=None):
    """work(), a sound decode, with no more of the card than there is for it. Where that is not enough, what this decode does not use leaves
    (give_way(bytes)) and it is done again without that limit: a finished video is not lost for its sound."""
    import torch
    from . import room
    with room.limited(device):
        try:
            return work()
        except Exception as error:
            if not room.card_full(error):
                raise
        # Out here the error is gone, and with it what its frames held.
        print(json.dumps(dict(event='sound_decoded_again', reason='card_full')), flush=True)
        if give_way is not None:
            give_way(SOUND_BYTES)
        torch.cuda.empty_cache()
        room.let_go(device)
        return work()


def not_for(request, engine, bank, *, pixel_head=False):
    """Why nothing is done ahead for this request, or None. Decided without PyTorch and without the card."""
    global _ran_out
    if switched_off():
        return 'switched_off'
    if request.get('decode_ahead') is False:
        _ran_out = True                 # in the process before this one, for this very request
    if bank is None:
        return 'one_shot'               # nothing holds the models between sampling and decoding
    if _ran_out:
        return 'memory_ran_out'
    if getattr(engine, 'offload_layers', None) != []:
        return 'model_not_whole'        # a small card: its memory is planned to the end, and its bus is busy
    if pixel_head:
        return 'pixel_head'             # the fastest mode does not read the video VAE
    if request.get('preview') is True:
        return 'preview'                # no second pass
    if request.get('resume_refine'):
        return 'retry'                  # an attempt after a failure stays as plain as it was
    for name in ('continuation', 'original_audio', 'redo_audio', 'region_edit'):
        # A continuation's ending goes back into the sound after sampling; the others use another sound or another picture.
        if request.get(name) is not None:
            return name
    return None


def room(bank):
    """Bytes the resident table may still give out on the card, other programs included where they can be read."""
    import torch
    free, ceiling = bank.available(), bank.device_ceiling()
    if ceiling is not None:
        free = min(free, ceiling - torch.cuda.memory_allocated() - max(bank.gpu_reserve, bank.device_reserve))
    return max(0, int(free))


def planned_peak(bank, request, engine_bytes):
    """(bytes, source): the most sampling holds on the card, the video model included and idle models not.

    What a complete request with the same options and size measured in this process, else what the resident table plans the
    video model's admission with: the model's bytes on the card and the workspace of its attention heads and tokens."""
    measured = bank.peaks.get(('engine', bank.engine_peak_key(request)))
    if measured is not None:
        return int(measured), 'measured'
    from .resident_models import sampling_workspace
    return int(engine_bytes + sampling_workspace(request['engine_options'], request.get('geometry') or {})[0]), 'estimate'


def fits(room_bytes, *, peak, engine_bytes, wanted, margin=MARGIN_BYTES):
    """Whether `wanted` bytes lie beside sampling: the model is on the card already, the rest of its peak is still to come."""
    return room_bytes >= max(0, peak - engine_bytes) + wanted + margin


def decoder_config(base):
    return json.loads((Path(base) / 'vae' / 'config.json').read_text(encoding='utf-8'))


def decoder_bytes(config, linear_compute_cache):
    """What the whole video decoder takes while it is read: FP16 or FP32 matrices, the rest in FP32."""
    from .vae_int8 import LOAD_BYTES, expected_weight_bytes
    return expected_weight_bytes(config) * (2 if linear_compute_cache else 4) + LOAD_BYTES


class DecodeAhead:
    """One request's work ahead. start() before the second pass, take() after it, close() always; all on the calling thread."""

    def __init__(self, base, bank, engine, request, decoder, *, pixel_head=False):
        self.base, self.bank, self.engine, self.request, self.options = base, bank, engine, request, decoder
        self.pixel_head = pixel_head
        self.cancelled = threading.Event()
        self.thread = self.stream = self.latents = None
        self.jobs = []
        self.audio_vae = self.vae = None        # made by the thread, not in the table yet
        self.kept_audio_vae = None              # the table's own
        self.sound = None
        self.ended = self.sampled = None
        self.held = 0
        self.closed = False
        self.result = dict(sound=dict(state='skipped'), decoder=dict(state='skipped'))

    @property
    def loads_decoder(self):
        return 'decoder' in self.jobs

    # The calling thread, before the second pass

    def start(self, audio):
        """`audio`: the first pass's sound latents, which the second pass is about to start from."""
        reason = not_for(self.request, self.engine, self.bank, pixel_head=self.pixel_head)
        if reason is None:
            try:
                self._plan()
            except Exception as error:      # nothing here may end a request
                self.jobs, reason = [], 'error'
                self.result['error'] = f'{type(error).__name__}: {error}'[:300]
        if reason is not None:
            for part in ('sound', 'decoder'):
                self.result[part]['reason'] = reason
        if self.jobs:
            self._begin(audio)
        return self

    def _plan(self):
        from . import vae_int8
        from .resident_models import gpu_bytes
        base, bank = self.base, self.bank
        engine_bytes = gpu_bytes(self.engine)
        peak, source = planned_peak(bank, self.request, engine_bytes)
        free = room(bank)
        self.result['memory'] = dict(room_bytes=free, model_bytes=engine_bytes, planned_peak_bytes=peak, planned_from=source,
                                     margin_bytes=MARGIN_BYTES)
        wanted = 0

        def admit(part, need):
            nonlocal wanted
            self.result[part]['needed_bytes'] = need
            if not fits(free, peak=peak, engine_bytes=engine_bytes, wanted=wanted + need):
                self.result[part]['reason'] = 'gpu_memory'
                return
            wanted += need
            self.jobs.append(part)
            self.result[part]['state'] = 'planned'
        self.sound_key = sound_key(base)
        held = bank.entries.get('audio_vae')
        if held is not None and held['identity'] == self.sound_key:
            self.kept_audio_vae = held['model']
        admit('sound', SOUND_BYTES)
        linear = self.options.get('linear_compute_cache', False)
        self.int8 = vae_int8.bytes_wanted(self.options, self.request.get('geometry') or {},
                                          ten_bit=bool(self.request.get('output_10bit'))) is not None
        self.decoder_key = decoder_key(base, linear_compute_cache=linear, int8=self.int8)
        if self.options.get('offload') and not self.int8:       # the INT8 decoder lies on the card whole in every plan
            self.result['decoder']['reason'] = 'decoder_not_whole'      # its blocks are brought in while it decodes
        elif 'video_vae' in bank.entries:
            self.result['decoder']['reason'] = ('already_resident' if bank.entries['video_vae']['identity'] == self.decoder_key
                                                else 'another_is_resident')
        else:
            self.result['decoder']['int8'] = self.int8
            admit('decoder', decoder_bytes(decoder_config(base), linear))

    def _begin(self, audio):
        try:
            # A copy, so that nothing sampling does to its input reaches the sound.
            self.latents = audio.detach().clone()
            self.stream = side_stream()
            self.thread = threading.Thread(target=self._run, name='FreeVideo decode ahead', daemon=True)
            self.thread.start()
        except Exception as error:
            self.thread, self.jobs = None, []
            for part in ('sound', 'decoder'):
                if self.result[part]['state'] == 'planned':
                    self._failed(part, error)

    # The thread

    def _run(self):
        import torch
        try:
            # no_grad, autocast and the current stream belong to a thread: this one begins with the defaults.
            with torch.no_grad(), torch.cuda.stream(self.stream):
                for part in self.jobs:
                    started = time.perf_counter()
                    try:
                        self._check()
                        self.result[part]['state'] = 'started'
                        getattr(self, '_' + part)()
                        self._wait()
                        self.result[part].update(state='ready', seconds=round(time.perf_counter() - started, 4))
                    except Stopped:
                        self.result[part].update(state='dropped', reason='stopped')
                        return
                    except Exception as error:
                        self._failed(part, error)
                        if isinstance(error, torch.cuda.OutOfMemoryError):
                            return          # no room for the next part either
        finally:
            self.ended = time.perf_counter()

    def _check(self, *_model):
        if self.cancelled.is_set():
            raise Stopped()

    def _wait(self):
        if self.stream is not None:
            self.stream.synchronize()

    def _failed(self, part, error):
        """The error as text: its traceback would keep the frames, and the memory they hold."""
        if part == 'sound':
            self.sound = None
        self.result[part].update(state='failed', reason='error', error=f'{type(error).__name__}: {error}'[:300])

    def _sound(self):
        from .vae_weights import load_audio_vae
        started = time.perf_counter()
        audio_vae = self.kept_audio_vae
        if audio_vae is None:
            audio_vae, _ = load_audio_vae(self.base, before_upload=self._check, device=DEVICE)
            audio_vae.eval().requires_grad_(False)
            self._check()
        self.result['sound'].update(load_seconds=round(time.perf_counter() - started, 4),
                                    decoder_was_resident=self.kept_audio_vae is not None)
        audio = decode_sound(audio_vae, self.latents, DEVICE)
        self._wait()
        if self.kept_audio_vae is None:
            self.audio_vae = audio_vae
        self.sound = dict(audio=audio, rate=audio_vae.config.sampling_rate, decoder_was_resident=self.kept_audio_vae is not None)

    def _decoder(self):
        from .vae_weights import load_video_decoder
        vae, _ = load_video_decoder(self.base, resident_blocks=decoder_config(self.base)['decoder_num_layers'], device=DEVICE,
                                    linear_fp16=self.options.get('linear_compute_cache', False), placed=self._check)
        self._check()
        self.vae = vae

    # The calling thread again

    def finished(self, receipt):
        """The last step is over. `receipt` is the second pass's; returned without the bytes that lay here."""
        if self.sampled is None:
            self.sampled = time.perf_counter()
            steps = receipt.get('step_seconds') or [0.]
            if self.thread is not None and self.ended is not None and self.ended <= self.sampled - steps[-1]:
                # They lay on the card for the whole last step, so sampling alone held at least that much less at its
                # peak. Otherwise the peak stays as it was measured, too high rather than too low.
                from .resident_models import gpu_bytes
                self.held = sum(gpu_bytes(model) for model in (self.audio_vae, self.vae) if model is not None)
                self.result['held_bytes'] = self.held
        if not self.held:
            return receipt
        less = lambda row, *names: dict(row, **{name: max(0, row[name] - self.held) for name in names if type(row.get(name)) is int})
        receipt = less(receipt, 'torch_peak_allocated_bytes', 'torch_peak_reserved_bytes')
        if isinstance(receipt.get('pass_cache_admission'), dict):
            receipt['pass_cache_admission'] = less(receipt['pass_cache_admission'], 'workspace_peak_bytes', 'measured_peak_reserved_bytes')
        return receipt

    def take(self, audio):
        """The decoded sound for decode_to_file, or None; the decoders go into the resident table. `audio`: the latents of the
        finished video."""
        if self.thread is None or self.closed:
            return None
        import torch
        started = time.perf_counter()
        # What still runs would have to be done now anyway. In short waits, or Windows delivers no interrupt.
        while self.thread.is_alive() and time.perf_counter() - started < WAIT_SECONDS:
            self.thread.join(.1)
        self.result['waited_seconds'] = round(time.perf_counter() - started, 4)
        if self.thread.is_alive():
            self.let_go('too_slow')
            return None
        if self.audio_vae is not None:
            # take() lets go of one with another identity.
            if self.bank.take('audio_vae', self.sound_key) is None:
                self.bank.put('audio_vae', self.sound_key, self.audio_vae)
            self.audio_vae = None
        if self.vae is not None:
            self._hand_over_decoder()
        sound, self.sound = self.sound, None
        if sound is not None:
            same = audio.shape == self.latents.shape and audio.dtype == self.latents.dtype and torch.equal(
                audio.to(self.latents.device), self.latents)
            self.result['sound']['state'] = 'used' if same else 'dropped'
            if not same:
                sound = None
                self.result['sound']['reason'] = 'latents_changed'
        self.latents = None
        return sound

    def _hand_over_decoder(self):
        from . import vae_int8
        vae, self.vae = self.vae, None
        said = self.result['decoder']
        try:
            if self.int8:
                started = time.perf_counter()
                vae_int8.convert(vae)
                said['convert_seconds'] = round(time.perf_counter() - started, 4)
            if self.bank.take('video_vae', self.decoder_key) is None:
                self.bank.put('video_vae', self.decoder_key, vae)
            said['state'] = 'used'
        except Exception as error:
            self._failed('decoder', error)
            self._release(vae)

    def let_go(self, reason='gpu_memory'):
        """Give the memory back now: sampling, or another program, needs it. A sound that is ready stays; it is in host memory."""
        if self.thread is None or self.closed:
            return
        self.cancelled.set()
        self.thread.join(STOP_SECONDS)
        if self.thread.is_alive():
            # Its result is never used: what it reads may be gone by now.
            self.closed = True
            self.result['still_stopping'] = True
            for part in self.jobs:
                self.result[part].update(state='dropped', reason=reason)
            return
        for part, name in (('sound', 'audio_vae'), ('decoder', 'vae')):
            model = getattr(self, name)
            setattr(self, name, None)
            if model is not None:
                self._release(model)
                if part == 'decoder':
                    self.result[part].update(state='dropped', reason=reason)
        from .gpu_memory import empty_cache
        empty_cache()       # also what a load that was stopped half way has freed

    @staticmethod
    def _release(model):
        import torch
        with torch.no_grad():
            model.to('meta')

    def close(self, *, ran_out=False, touch_card=True):
        """End the work and return the report. `ran_out`: the request ended for want of memory on the card."""
        global _ran_out
        if self.thread is not None and not self.closed:
            if ran_out:
                _ran_out = True
            if touch_card:
                self.let_go('stopped')
            else:
                self.cancelled.set()
            for part in self.jobs:
                if self.result[part]['state'] in ('planned', 'started', 'ready'):
                    self.result[part].update(state='dropped', reason='stopped')
        self.closed = True
        self.sound = self.audio_vae = self.vae = self.kept_audio_vae = self.latents = None
        self.engine = self.bank = None
        return self.result


def side_stream():
    """A stream of its own that begins after what the calling thread has launched so far."""
    import torch
    stream = torch.cuda.Stream()
    stream.wait_stream(torch.cuda.current_stream())
    return stream
