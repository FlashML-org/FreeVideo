"""How much some cells of the picture look at some words of the prompt, and how to make that more or less.

The attention kernels stay as they are and are only asked twice. The second time the values say which word they come from
instead of what it means, so the answer is the share each cell gives each word. With that share known, a word can count
`strength` times as much in the cell's average, exactly as if it had been that much louder before the softmax:

    new = (old + sum((strength - 1) * share * value)) / (1 + sum((strength - 1) * share))

Strength 1 changes nothing. A word of strength 0 is not subtracted this way: the kernels work with rounded numbers, and what they
round away counts most where a share is taken off. It is left out of the question instead. Only the picture's cells are changed,
never the sound's or the text's.
"""
import torch

from .word_places import places

LEAST = 1 / 1024        # of a cell's attention, where it looked at almost nothing but the words left out


def rows_of(prompt, text, tokenizer=None):
    """The rows of the encoded prompt that hold `text`; empty where the prompt does not say it."""
    spans = places(text, prompt)
    if not spans:
        return []
    if tokenizer is None:
        from .text_encoder.tokenizer import default_tokenizer
        tokenizer = default_tokenizer()
    offsets = tokenizer._tokenizer.encode(prompt, add_special_tokens=False).offsets
    return [row for row, (first, end) in enumerate(offsets) if any(first < stop and end > start for start, stop in spans)]


def windowed(attend):
    """`ask` (reweigh) over an attention that takes the prompt as a whole, `attend(values)` for every row: what is left out
    counts for nothing, and the rest is divided by its own share."""
    def ask(rows, values, without=None):
        if without is None:
            return attend(values)[rows]
        there = torch.ones_like(values)
        there[without] = 0
        return attend(values * there)[rows].float() / attend(there)[rows].float().clamp_min(LEAST)
    return ask


def dense(attend, count):
    """The same over one that takes any rows, `attend(rows, kept, values)`, `kept` None for all `count` rows of the prompt and picture."""
    def ask(rows, values, without=None):
        if without is None:
            return attend(rows, None, values)
        kept = torch.ones(count, dtype=torch.bool, device=values.device)
        kept[without] = False
        kept = torch.nonzero(kept).reshape(-1)
        return attend(rows, kept, values[kept])
    return ask


def reweigh(attended, values, ask, rows, marks, strengths):
    """`attended` [rows, heads, size] with the picture's `rows` looking at the text rows `marks` that much more or less.

    `ask(rows, values, without)` is the same attention once more for those rows with other values, and without those rows to look
    at; `strengths` is [rows, marks].
    """
    if not len(rows) or not len(marks):
        return attended
    kinds, kind = torch.unique(strengths == 0, dim=0, return_inverse=True)
    for index, silent in enumerate(kinds):
        here = torch.nonzero(kind == index).reshape(-1)
        without = marks[silent] if bool(silent.any()) else None
        louder = ~silent & (strengths[here] != 1).any(0)
        if without is None and not bool(louder.any()):
            continue
        out = (attended[rows[here]] if without is None else ask(rows[here], values, without)).float()
        if bool(louder.any()):
            out = _louder(out, values, lambda which: ask(rows[here], which, without), marks[louder], strengths[here][:, louder])
        attended[rows[here]] = out.to(attended.dtype)
    return attended


def _louder(out, values, ask, marks, strengths):
    size, total = values.shape[2], torch.ones(out.shape[:2], device=out.device)
    for start in range(0, len(marks), size):
        some = marks[start:start + size]
        which = torch.zeros_like(values)
        which[some, :, torch.arange(len(some), device=some.device)] = 1
        share = ask(which)[..., :len(some)].float()
        del which
        share = share * (strengths[:, start:start + size, None].permute(0, 2, 1) - 1)
        out += torch.einsum('qhm,mhd->qhd', share, values[some].float())
        total += share.sum(-1)
    return out / total.clamp_min(LEAST)[..., None]


class Emphasis:
    """The words of one pass. `words`: dict(rows=, strength=, cells=bool (tokens,) or None, until=)."""

    def __init__(self, policy, words, *, video_offset=0):
        self.policy, self.words, self.video_offset = policy, words, video_offset
        self.now, self.steps, self._kept = None, 0, {}

    def before(self, model, args, kwargs):
        video, text = kwargs['video_indices'][self.video_offset:], kwargs['text_indices']
        t = float(kwargs['timestep'][kwargs['timestep_indices']][video].min())     # what is kept may be marked as clean
        active = tuple(index for index, one in enumerate(self.words) if 1 - t > one['until'] and one['strength'] != 1)
        self.now = None
        if active:
            if active not in self._kept:
                self._kept[active] = self._plan([self.words[index] for index in active], video, text)
            self.now = self._kept[active]
            self.steps += 1
        self.policy.emphasis = self if self.now is not None else None

    def _plan(self, words, video, text):
        device = video.device
        taken = torch.zeros(len(video), dtype=torch.bool, device=device)
        where = []
        for one in words:
            cells = one.get('cells')
            cells = (torch.ones(len(video), dtype=torch.bool, device=device) if cells is None
                     else torch.as_tensor(cells, dtype=torch.bool).reshape(-1).to(device))
            if len(cells) != len(video):
                raise ValueError('The area of a word does not fit the sampled clip')
            where.append(cells)
            taken |= cells
        marks = sorted({row for one in words for row in one['rows']})
        if not marks or marks[-1] >= len(text):
            raise ValueError('The words do not fit the encoded prompt')
        chosen = torch.nonzero(taken).reshape(-1)
        strengths = torch.ones(len(chosen), len(marks), device=device)
        for one, cells in zip(words, where):
            columns = torch.tensor([marks.index(row) for row in one['rows']], device=device)
            strengths[:, columns] *= torch.where(cells[chosen], float(one['strength']), 1.)[:, None]
        return video[chosen], text[torch.tensor(marks, device=device)], strengths

    def after(self, *_):
        self.now = self.policy.emphasis = None

    def stop(self):
        self.after()
        self._kept.clear()

    def __call__(self, attended, values, ask):
        return reweigh(attended, values, ask, *self.now)
