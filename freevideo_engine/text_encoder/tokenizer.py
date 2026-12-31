"""MiniMax H3 prompt presentation: tokenization, reference labels and vision blocks.

Clean-room implementation, written from these upstream sources only:

- Hugging Face ``tokenizers`` (Apache-2.0): the byte-level BPE engine, built here from the Qwen2 vocabulary and merges.
- Qwen3-VL-32B-Instruct, (c) The Qwen Team, Apache-2.0: ``merges.txt`` (its text unchanged in ``tokenizer_data/merges.json``; its
  ``vocab.json`` follows from it, see ``vocabulary``), the Qwen2 pre-tokenizer pattern and the 26 added tokens ``<|endoftext|>`` .. ``</think>``
  (ids 151643..151668).
- Hugging Face ``transformers`` (Apache-2.0), ``Qwen2VLImageProcessor`` / ``Qwen3VLVideoProcessor``: the smart-resize
  rule that turns a picture or a clip into a patch grid, hence into a number of vision tokens.
- MiniMax-H3's published model files (tokenizer settings: seven further special tokens ``<d>`` .. ``<|caption_end|>``
  at ids 151669..151675; ``preprocessor_config.json`` / ``video_preprocessor_config.json``: patch 16, merge 2,
  temporal patch 2, pixel limits) and the reference pipeline MiniMax contributed to Diffusers (Apache-2.0,
  (c) 2026 The MiniMax and HuggingFace Teams), ``src/diffusers/modular_pipelines/minimax_h3/encoders.py``: the layout
  of one request's presentation. Read as a specification; no code from it is copied.

This file is an original rewrite for FreeVideo (Apache-2.0), not a copy or a translation of any of the sources above.
Nothing here is derived from ComfyUI.

The presentation of a request (no chat template, no BOS/EOS, no system prompt):

- text-to-video: the prompt verbatim;
- first/last frames (``images``): per keyframe ``<Picture i>: `` then a vision block, then the prompt;
- references (``ref_items``), in request order, numbered per modality:
    - image:  ``<Picture i>: `` + vision block
    - audio:  ``<Audio j>: `` only (a waveform never reaches the language model)
    - video:  ``<Video k>: `` then, per merged pair of the 2 fps sampled frames, ``<T seconds>`` + vision block, T being
      the pair's mean timestamp printed with one decimal (``format(.25, '.1f')`` is ``0.2``)
    - the sound of a video is its own ``audio`` item placed just before the video and takes the next ``<Audio j>``
  then the prompt;
- H3 Image edit (``image_edit``): per reference ``Picture i: `` (no angle brackets) + vision block, then the prompt.

A vision block is ``<|vision_start|>`` + n * pad + ``<|vision_end|>``; the pad is ``<|image_pad|>`` for a picture and
``<|video_pad|>`` for a clip frame pair, and n = (grid_h * grid_w) / merge_size**2 of the block.
"""
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .. import packed_text

DATA_DIR = Path(__file__).with_name('tokenizer_data')

# Qwen3-VL's added tokens in id order (ids 151643..151668), then the seven MiniMax H3 adds (151669..151675).
# (content, special): the first 14 and H3's seven are special, the tool/fim/think tokens are plain added tokens.
_QWEN_ADDED = (
    ('<|endoftext|>', True), ('<|im_start|>', True), ('<|im_end|>', True), ('<|object_ref_start|>', True),
    ('<|object_ref_end|>', True), ('<|box_start|>', True), ('<|box_end|>', True), ('<|quad_start|>', True),
    ('<|quad_end|>', True), ('<|vision_start|>', True), ('<|vision_end|>', True), ('<|vision_pad|>', True),
    ('<|image_pad|>', True), ('<|video_pad|>', True), ('<tool_call>', False), ('</tool_call>', False),
    ('<|fim_prefix|>', False), ('<|fim_middle|>', False), ('<|fim_suffix|>', False), ('<|fim_pad|>', False),
    ('<|repo_name|>', False), ('<|file_sep|>', False), ('<tool_response>', False), ('</tool_response>', False),
    ('<think>', False), ('</think>', False),
)
_H3_ADDED = ('<d>', '</d>', '<|cutoff|>', '<|lyrics_start|>', '<|lyrics_end|>', '<|caption_start|>', '<|caption_end|>')

FIRST_ADDED_ID = 151643
ENDOFTEXT = 151643      # <|endoftext|>
VISION_START = 151652   # <|vision_start|>
VISION_END = 151653     # <|vision_end|>
IMAGE_PAD = 151655      # <|image_pad|>
VIDEO_PAD = 151656      # <|video_pad|>
LAST_ID = 151675        # <|caption_end|>

TEXT_TAG = 1     # modality tag of a text row (what the transformer's AdaLN keys off)
VISION_TAG = 0   # modality tag of a vision block's rows, vision_start/end included: the transformer treats them as video

# Qwen2 pre-tokenizer pattern (Qwen3-VL tokenizer.json).
_SPLIT = (r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}| ?[^\s\p{L}\p{N}]+[\r\n]*|\s*[\r\n]+"
          r"|\s+(?!\S)|\s+")

# MiniMax-H3 preprocessor_config.json / video_preprocessor_config.json.
PATCH = 16
MERGE = 2
TEMPORAL_PATCH = 2
FACTOR = PATCH * MERGE
IMAGE_MIN_PIXELS, IMAGE_MAX_PIXELS = 65536, 16777216
VIDEO_MIN_PIXELS, VIDEO_MAX_PIXELS = 4096, 25165824
VIDEO_SAMPLE_FPS = 2.0


def smart_resize(height, width, factor=FACTOR, min_pixels=IMAGE_MIN_PIXELS, max_pixels=IMAGE_MAX_PIXELS):
    """Size a picture is resized to before patching: multiples of ``factor``, area within the limits."""
    if max(height, width) / min(height, width) > 200:
        raise ValueError('absolute aspect ratio must be smaller than 200, got %s' % (max(height, width) / min(height, width)))
    h_bar, w_bar = round(height / factor) * factor, round(width / factor) * factor
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt(height * width / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar, w_bar = math.ceil(height * beta / factor) * factor, math.ceil(width * beta / factor) * factor
    return h_bar, w_bar


def smart_resize_video(frames, height, width, temporal=TEMPORAL_PATCH, factor=FACTOR,
                       min_pixels=VIDEO_MIN_PIXELS, max_pixels=VIDEO_MAX_PIXELS):
    """Size every frame of a clip of ``frames`` frames is resized to; the clip's volume is what the limits bound."""
    if frames < temporal:
        raise ValueError('t:%d must be larger than temporal_factor:%d' % (frames, temporal))
    if height < factor or width < factor:
        scale = max(factor / height, factor / width)
        height, width = int(height * scale), int(width * scale)
    if max(height, width) / min(height, width) > 200:
        raise ValueError('absolute aspect ratio must be smaller than 200, got %s' % (max(height, width) / min(height, width)))
    h_bar, w_bar = round(height / factor) * factor, round(width / factor) * factor
    t_bar = round(frames / temporal) * temporal
    if t_bar * h_bar * w_bar > max_pixels:
        beta = math.sqrt(frames * height * width / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif t_bar * h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (frames * height * width))
        h_bar, w_bar = math.ceil(height * beta / factor) * factor, math.ceil(width * beta / factor) * factor
    return h_bar, w_bar


def image_grid(height, width):
    """(t, h, w) patch grid of one picture."""
    h_bar, w_bar = smart_resize(height, width)
    return 1, h_bar // PATCH, w_bar // PATCH


def video_grid(frames, height, width):
    """(t, h, w) patch grid of a clip of ``frames`` sampled frames (a last odd frame is repeated)."""
    h_bar, w_bar = smart_resize_video(frames, height, width)
    return -(-frames // TEMPORAL_PATCH), h_bar // PATCH, w_bar // PATCH


def tokens_per_block(grid):
    """Vision tokens of one block: a picture has one block, a clip one per temporal patch."""
    return grid[1] * grid[2] // (MERGE * MERGE)


@dataclass
class VisionBlock:
    """One ``<|vision_start|>`` .. ``<|vision_end|>`` run.

    ``start`` is the index in ``Tokens.ids`` of the first pad, ``length`` the number of pads. ``source`` is the index
    of the picture or clip in ``Tokens.vision_sources`` this block belongs to and ``frame_pair`` the temporal patch of
    a clip (0 for a picture). ``grid`` is the (t, h, w) patch grid of the whole source; a clip's blocks are its
    temporal patches, in order, each ``tokens_per_block(grid)`` pads long.
    """
    kind: str
    start: int
    length: int
    source: int
    frame_pair: int
    grid: tuple


@dataclass
class VisionSource:
    """The pixels behind the blocks of one picture or clip, as the caller handed them over (no resize here)."""
    kind: str
    data: object
    grid: tuple
    timestamps: tuple = ()


@dataclass
class Tokens:
    ids: list
    tags: list
    vision: list = field(default_factory=list)
    vision_sources: list = field(default_factory=list)

    def __len__(self):
        return len(self.ids)

    def input_size(self):
        """Sequence length split as the memory planner reads it (vision pads vs every other token)."""
        pads = sum(block.length for block in self.vision)
        return dict(text_tokens=len(self.ids) - pads, vision_tokens=pads, sequence=len(self.ids),
                    largest_patches=max((s.grid[1] * s.grid[2] for s in self.vision_sources), default=0),
                    vision_entries=len(self.vision))

    def counts(self):
        """Lengths only, never ids or content (what the encoder report keeps)."""
        return dict(sequences=1, max_sequence_tokens=len(self.ids), total_tokens=len(self.ids))


def vocabulary(merges):
    """{token: id} of the model's ``vocab.json``: the 256 bytes, then what each merge makes, in the order of the merges.

    Not shipped as a file of its own (2.7 MB that say nothing more); tests/test_vocabulary.py holds the file's fingerprint."""
    shown = [*range(ord('!'), ord('~') + 1), *range(0xa1, 0xad), *range(0xae, 0x100)]      # bytes written as themselves
    names = [chr(one) for one in shown] + [chr(256 + n) for n in range(256 - len(shown))]     # then the others, in order
    names += [left + right for left, right in merges]
    return {name: number for number, name in enumerate(names)}


class H3Tokenizer:
    """Qwen2 byte-level BPE with the MiniMax H3 special tokens, built from the model's merges."""

    def __init__(self, directory=None):
        from tokenizers import AddedToken, Regex, Tokenizer, decoders, models, normalizers, pre_tokenizers
        directory = Path(directory) if directory else DATA_DIR
        merges = []
        for number, line in enumerate(packed_text.read(directory / 'merges.json').splitlines()):
            if number == 0 and line.startswith('#version'):
                continue
            if line:
                left, right = line.split(' ')
                merges.append((left, right))
        vocab = vocabulary(merges)
        tokenizer = Tokenizer(models.BPE(vocab=vocab, merges=merges, dropout=None, unk_token=None,
                                         continuing_subword_prefix='', end_of_word_suffix='', fuse_unk=False,
                                         byte_fallback=False))
        tokenizer.normalizer = normalizers.NFC()
        tokenizer.pre_tokenizer = pre_tokenizers.Sequence([
            pre_tokenizers.Split(Regex(_SPLIT), behavior='isolated', invert=False),
            pre_tokenizers.ByteLevel(add_prefix_space=False, use_regex=False)])
        tokenizer.decoder = decoders.ByteLevel(add_prefix_space=False, trim_offsets=False, use_regex=False)
        added = [AddedToken(content, special=special, normalized=False, lstrip=False, rstrip=False, single_word=False)
                 for content, special in _QWEN_ADDED]
        added += [AddedToken(content, special=True, normalized=False, lstrip=False, rstrip=False, single_word=False)
                  for content in _H3_ADDED]
        tokenizer.add_tokens(added)
        self._tokenizer = tokenizer
        self._vocab_size = len(vocab)
        if self._vocab_size != FIRST_ADDED_ID:
            raise ValueError('The tokenizer vocabulary has %d entries, expected %d' % (self._vocab_size, FIRST_ADDED_ID))
        for expected, (content, _) in enumerate(_QWEN_ADDED, FIRST_ADDED_ID):
            if self.token_id(content) != expected:
                raise ValueError('Added token %s has id %s, expected %d' % (content, self.token_id(content), expected))
        for expected, content in enumerate(_H3_ADDED, FIRST_ADDED_ID + len(_QWEN_ADDED)):
            if self.token_id(content) != expected:
                raise ValueError('Added token %s has id %s, expected %d' % (content, self.token_id(content), expected))
        for name, expected in (('<|vision_start|>', VISION_START), ('<|vision_end|>', VISION_END),
                               ('<|image_pad|>', IMAGE_PAD), ('<|video_pad|>', VIDEO_PAD)):
            if self.token_id(name) != expected:
                raise ValueError('%s is not token %d' % (name, expected))

    def token_id(self, token):
        return self._tokenizer.token_to_id(token)

    def encode(self, text):
        """Ids of ``text`` as the model reads it: no BOS/EOS; added tokens written in the text stay single tokens."""
        return self._tokenizer.encode(text, add_special_tokens=False).ids

    def decode(self, ids):
        return self._tokenizer.decode(list(ids), skip_special_tokens=False)


_lock = threading.Lock()
_default = None


def default_tokenizer():
    """The shared tokenizer; built once per process (about 0.3 s)."""
    global _default
    with _lock:
        if _default is None:
            _default = H3Tokenizer()
        return _default


def _hw(array):
    """(height, width) of a channels-last picture ``[1, H, W, 3]`` or a clip ``[N, H, W, 3]`` (numpy or torch)."""
    shape = tuple(int(n) for n in array.shape)
    if len(shape) != 4 or shape[3] != 3:
        raise ValueError('Expected pixels shaped [frames, height, width, 3], got %s' % (shape,))
    return shape[1], shape[2]


def _frame_pair_timestamps(timestamps):
    """Mean timestamp of every merged pair; an odd last frame pairs with itself."""
    values = list(timestamps)
    values += [values[-1]] * (-len(values) % TEMPORAL_PATCH)
    return [sum(values[i:i + TEMPORAL_PATCH]) / TEMPORAL_PATCH for i in range(0, len(values), TEMPORAL_PATCH)]


class _Builder:
    def __init__(self, tokenizer):
        self.tokenizer = tokenizer
        self.tokens = Tokens(ids=[], tags=[])

    def text(self, value):
        ids = self.tokenizer.encode(value)
        self.tokens.ids.extend(ids)
        self.tokens.tags.extend([TEXT_TAG] * len(ids))

    def block(self, kind, pad, grid, source, frame_pair=0):
        count = tokens_per_block(grid)
        ids = self.tokens.ids
        self.tokens.vision.append(VisionBlock(kind, len(ids) + 1, count, source, frame_pair, tuple(grid)))
        ids.append(VISION_START)
        ids.extend([pad] * count)
        ids.append(VISION_END)
        self.tokens.tags.extend([VISION_TAG] * (count + 2))

    def source(self, kind, data, grid, timestamps=()):
        self.tokens.vision_sources.append(VisionSource(kind, data, tuple(grid), tuple(timestamps)))
        return len(self.tokens.vision_sources) - 1

    def picture(self, label, data):
        grid = image_grid(*_hw(data))
        self.text(label)
        self.block('image', IMAGE_PAD, grid, self.source('image', data, grid))

    def clip(self, label, data, timestamps):
        frames = int(data.shape[0])
        times = list(timestamps) if timestamps else [index / VIDEO_SAMPLE_FPS for index in range(frames)]
        if len(times) != frames:
            raise ValueError('A reference video has %d sampled frames and %d timestamps' % (frames, len(times)))
        grid = video_grid(frames, *_hw(data))
        source = self.source('video', data, grid, times)
        self.text(label)
        for pair, stamp in enumerate(_frame_pair_timestamps(times)):
            # format() rounds half to even: the mean of the first 2 fps pair, .25 s, reads "0.2".
            self.text('<%.1f seconds>' % stamp)
            self.block('video', VIDEO_PAD, grid, source, pair)


def tokenize(prompt, *, images=None, ref_items=None, image_edit=None, tokenizer=None):
    """Token ids, modality tags and vision blocks of one request.

    ``images``: keyframes, each ``[1, H, W, 3]`` (numpy or torch, any dtype; only the shape is read here).
    ``ref_items``: the references in request order: ``{'type': 'image', 'data': [1, H, W, 3]}``,
    ``{'type': 'audio'[, 'video_sound': True]}``, ``{'type': 'video', 'data': [N, H, W, 3], 'timestamps': [...]}``
    (``timestamps`` default to ``i / 2``, the 2 fps the frames are sampled at).
    ``image_edit``: pictures of an H3 Image edit, each ``[1, H, W, 3]``, labelled ``Picture i: ``.
    At most one of the three; none is a plain text-to-video prompt.
    """
    if not isinstance(prompt, str):
        raise ValueError('MiniMax H3 packs one request into one sequence, so the prompt must be a single string')
    if sum(1 for given in (images, ref_items, image_edit) if given) > 1:
        raise ValueError('Keyframes, references and an image edit are separate presentations')
    build = _Builder(tokenizer or default_tokenizer())
    if images:
        for index, data in enumerate(images, 1):
            build.picture('<Picture %d>: ' % index, data)
    elif image_edit:
        for index, data in enumerate(image_edit, 1):
            build.picture('Picture %d: ' % index, data)
    elif ref_items:
        numbers = {'image': 0, 'video': 0, 'audio': 0}
        for item in ref_items:
            kind = item.get('type') if isinstance(item, dict) else None
            if kind not in numbers:
                raise ValueError('Unknown reference type: %r' % (kind,))
            numbers[kind] += 1
            if kind == 'audio':
                build.text('<Audio %d>: ' % numbers[kind])
            elif kind == 'image':
                build.picture('<Picture %d>: ' % numbers[kind], item['data'])
            else:
                build.clip('<Video %d>: ' % numbers[kind], item['data'], item.get('timestamps'))
    build.text(prompt)
    if not build.tokens.ids:
        # An empty request is one <|endoftext|> row (what the language model has always been given for it).
        build.tokens.ids.append(ENDOFTEXT)
        build.tokens.tags.append(TEXT_TAG)
    return build.tokens
