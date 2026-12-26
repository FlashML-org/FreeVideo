"""Decoded frames leave the card while the next clip is computed.

The card used to wait after every clip until its frames were converted, copied to host memory and written where they are
kept: 0.1 to 0.2 s for a clip that takes 0.6 s. Now the calling thread only puts the conversion to 8 bits and the copy into
the card's queues and goes on with the next clip. The copy has a CUDA stream of its own and ends in a locked buffer. A
thread waits for it, stores the frames and hands them to the encoder, in order.

The frames are the same bits: the same FP32 operations on the same eight frames at a time. Values that are not numbers are
counted on the card and travel with the frames, so an unusable clip is refused by the thread and reported to the calling
thread when the next one is ready.

Memory is bounded. SLOTS clips have a place in locked memory, and one that finds none free waits for the encoder; on the
card there are the 8-bit frames of one clip at most. Without locked memory, on a card without room for the conversion, on a
Mac and for 10-bit files the frames are moved as before (decode_stream). FREEVIDEO_FRAMES_BESIDE=off turns it off.
"""
import collections
import os
import threading
import time

SWITCH = 'FREEVIDEO_FRAMES_BESIDE'
DEVICE = 'cuda'
# One clip on its way beside one that is being stored. The encoder has a queue of its own behind them.
SLOTS = 2
PART = 8        # frames converted at a time: what the FP32 values take on the card


def switched_off():
    return os.environ.get(SWITCH, '1').lower() in ('0', 'off', 'false')


def begin(latents, pixel_mean, pixel_std, clip_shape, store, stored=None):
    """A FramesBeside for clips of up to clip_shape() [frames, height, width, channels], or None: moved as before.

    store(frames, at) runs on the thread, in order, with a few uint8 frames of a buffer that is used again; stored() after the
    last ones of every clip."""
    if switched_off() or latents.device.type != DEVICE:
        return None
    try:
        buffers = locked(clip_shape(), latents.device)
    except RuntimeError:        # no more memory may be locked
        return None
    return FramesBeside(pixel_mean, pixel_std, buffers, Copies(latents.device), store, stored)


def locked(clip_shape, device):
    """[(frames, invalid values of each)], one for every slot, in locked memory."""
    import math
    import torch
    from .residual import locked_plane
    size = math.prod(clip_shape)
    frames = locked_plane(SLOTS * size, torch.uint8, device)
    counts = torch.empty((SLOTS, clip_shape[0]), dtype=torch.int64, pin_memory=True)
    return [(frames[slot * size:(slot + 1) * size].view(*clip_shape), counts[slot]) for slot in range(SLOTS)]


class Copies:
    """The card's second queue: copies run beside what the calling thread computes."""

    def __init__(self, device):
        import torch
        self.stream = torch.cuda.Stream(device)

    def start(self, pairs):
        """Copy every (host, card) once the calling thread's work so far is done; the event of the last one."""
        import torch
        self.stream.wait_stream(torch.cuda.current_stream(self.stream.device))
        with torch.cuda.stream(self.stream):
            for host, card in pairs:
                host.copy_(card, non_blocking=True)
            return self.stream.record_event(torch.cuda.Event(blocking=True))


class _Clip:
    def __init__(self, slot, at, count, event, card):
        self.slot, self.at, self.count, self.event, self.card, self.lock = slot, at, count, event, card, threading.Lock()

    def copied(self):
        """Waits for the copy; the frames on the card are gone when this returns, also where the other thread is letting them go."""
        self.event.synchronize()
        with self.lock:
            self.card = None


class FramesBeside:
    """put() every clip in order, then finish(); stop() in any case. All on the calling thread.

    seconds: how long the calling thread was held up by the frames; encoder_seconds: by the encoder behind them; invalid: the
    values that were not numbers. All three are read after finish() or stop()."""

    def __init__(self, pixel_mean, pixel_std, buffers, copies, store, stored=None):
        self.mean, self.std, self.buffers, self.copies, self.store, self.stored = pixel_mean, pixel_std, buffers, copies, store, stored
        self.free = collections.deque(range(len(buffers)))
        self.waiting, self.last, self.error = collections.deque(), None, None
        self.complete = self.stopped = False
        self.seconds = self.encoder_seconds = 0.
        self.invalid = 0
        self._encoding, self._since = 0., None
        self.changed = threading.Condition()
        self.thread = threading.Thread(target=self._run, name='freevideo-move-frames', daemon=True)
        self.thread.start()

    # ---- the calling thread

    def put(self, clip, at):
        """`clip` [1, channels, frames, height, width] on the card holds the video's frames from `at` on. False: the card has no
        room to convert it; every frame before it is stored, and this object is done. What went wrong with earlier frames is raised."""
        import torch
        with self._held_up():
            with self.changed:
                self.changed.wait_for(lambda: self.free or self.error is not None)
                if self.error is not None:
                    raise self.error
                slot = self.free.popleft()
            if self.last is not None:
                self.last.copied()      # long over
            try:
                card = self._convert(clip)
            except torch.cuda.OutOfMemoryError:
                card = None
            if card is not None:
                frames, invalid = card
                count = len(frames)
                host, counts = self.buffers[slot]
                event = self.copies.start([(host[:count], frames), (counts[:count], invalid)])
                self.last = _Clip(slot, at, count, event, card)
                with self.changed:
                    self.waiting.append(self.last)
                    self.changed.notify_all()
                return True
        torch.cuda.empty_cache()
        self.finish()
        return False

    def finish(self):
        """Returns when every frame is stored; what stopped the thread is raised here."""
        with self._held_up():
            with self.changed:
                self.complete = True
                self.changed.notify_all()
            self.thread.join()
        self._release()
        if self.error is not None:
            raise self.error

    def stop(self):
        """The thread is gone afterwards, and nothing uses the buffers. Frames that are not stored yet are let go of."""
        with self.changed:
            self.stopped = True
            self.changed.notify_all()
        self.thread.join()
        self._release()

    def _release(self):
        if self.buffers is None:
            return
        last, self.last = self.last, None
        if last is not None:
            try:
                last.copied()
            except RuntimeError:        # the card itself failed, and what called stop() says so
                pass
        self.waiting.clear()
        self.buffers = self.copies = self.store = self.stored = last = None
        # PyTorch would keep the locked memory, and may give such a block to a larger request (residual.locked_plane).
        import torch
        from .torch_compat import empty_host_cache
        if torch.cuda.is_initialized():
            empty_host_cache(torch)

    def _convert(self, clip):
        """(uint8 [frames, height, width, channels], invalid values [frames]) on the card, the values of decode_stream.ToBytes."""
        import torch
        mean, std = (torch.tensor(value, device=clip.device).view(1, -1, 1, 1, 1) for value in (self.mean, self.std))
        count = clip.shape[2]
        frames = torch.empty((count, *clip.shape[3:], clip.shape[1]), dtype=torch.uint8, device=clip.device)
        invalid = torch.empty(count, dtype=torch.int64, device=clip.device)
        for start in range(0, count, PART):
            part = clip[:, :, start:start + PART].float() * std + mean
            invalid[start:start + PART] = (~torch.isfinite(part)).sum(dim=(0, 1, 3, 4))
            part.nan_to_num_(nan=0., posinf=1., neginf=0.).clamp_(0, 1)
            frames[start:start + PART] = (part[0].permute(1, 2, 3, 0) * 255).round().to(torch.uint8)
        return frames, invalid

    def _held_up(self):
        return _HeldUp(self)

    def _encoder_time(self):
        with self.changed:
            return self._encoding + (0. if self._since is None else time.perf_counter() - self._since)

    # ---- the thread

    def handing_over(self, call, frames):
        """call(frames) for store(): the time it takes is the encoder's."""
        with self.changed:
            self._since = time.perf_counter()
        try:
            call(frames)
        finally:
            with self.changed:
                self._encoding += time.perf_counter() - self._since
                self._since = None

    def _run(self):
        try:
            while True:
                with self.changed:
                    self.changed.wait_for(lambda: self.stopped or self.waiting or self.complete)
                    if self.stopped or not self.waiting:
                        return
                    clip = self.waiting.popleft()
                self._store(clip)
                with self.changed:
                    self.free.append(clip.slot)
                    self.changed.notify_all()
                del clip
        except BaseException as error:          # noqa: BLE001 - raised by put() and finish()
            with self.changed:
                self.error = error
                self.changed.notify_all()

    def _store(self, clip):
        from .decoded_pixels import judge
        clip.copied()
        frames, counts = (buffer[:clip.count] for buffer in self.buffers[clip.slot])
        values = frames[0].numel()
        for start in range(0, clip.count, PART):
            if self.stopped:
                return
            part = frames[start:start + PART]
            self.invalid += judge(counts[start:start + PART], values, clip.at + start)
            self.store(part, clip.at + start)
        if self.stored is not None:
            self.stored()


class _HeldUp:
    """Counts the time inside as the encoder's as far as the thread waited for the encoder meanwhile, the rest as the frames'."""

    def __init__(self, owner):
        self.owner = owner

    def __enter__(self):
        self.encoding, self.began = self.owner._encoder_time(), time.perf_counter()

    def __exit__(self, *_error):
        took = time.perf_counter() - self.began
        encoder = min(took, self.owner._encoder_time() - self.encoding)
        self.owner.encoder_seconds += encoder
        self.owner.seconds += took - encoder
