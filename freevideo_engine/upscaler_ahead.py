"""The latent upscaler's weights, read into host memory while the first pass is in its last step.

The upscaler runs for a fraction of a second between the two passes, and reading its file took longer than that. Only the
reading moves: the same tensors go to the card when the first pass is done, so the card holds nothing earlier than before.
Its 0.66 GiB are read ahead only where this process may take many times that much; elsewhere the upscaler reads its own
file one tensor at a time, as it always could.
"""
import threading

from .two_pass import UPSCALER

HOST_ROOM = 8 * 2**30      # what must be free for it: twelve times the file


class UpscalerAhead:
    def __init__(self, checkpoint, steps, room):
        """`steps`: of the first pass. `room(bytes)`: whether this process may take that much more host memory."""
        self.checkpoint, self.steps, self.room = checkpoint, steps, room
        self.done, self.thread, self.state, self.stop = 0, None, None, False

    def step_done(self):
        self.done += 1
        if self.done == self.steps - 1 and self.checkpoint and self.thread is None:
            self.thread = threading.Thread(target=self.read, name='upscaler-ahead', daemon=True)
            self.thread.start()

    def read(self):
        """Any failure leaves nothing, and the upscaler then reads the file itself and says what is wrong with it."""
        try:
            from pathlib import Path
            from .streamed_weights import _open_safetensors
            from .two_pass import verified_checkpoint
            path = Path(self.checkpoint)
            if path.stat().st_size != UPSCALER['bytes'] or not self.room(HOST_ROOM) or not verified_checkpoint(path):
                return
            state = {}
            with _open_safetensors(path, framework='pt', device='cpu') as handle:
                for name in handle.keys():
                    if self.stop:
                        return
                    # A mapped file is read when its tensor is first used: used here.
                    state[name] = handle.get_tensor(name).clone()
            self.state = state
        except Exception:
            self.state = None

    def take(self):
        """The tensors by name, or None. They belong to the caller from then on."""
        if self.thread is not None:
            self.thread.join()
        state, self.state = self.state, None
        return state

    def close(self):
        self.stop = True
        self.take()
