"""The model of "Remove background" (BiRefNet, MIT licence): which of its two sizes this computer has or fetches.

It is fetched before the node takes the graphics card, its size told beforehand (plugin_models.OWN). One size is enough: with
either here nothing more is downloaded, however much memory happens to be free at the moment, so it goes on working
without a connection.
"""
PLUGIN = 'freevideo/remove-background'
FULL_FROM = 5.5     # GiB of graphics memory: a card this large nearly always has the room the full model is run in; one sold as 6 GB says a little less
FULL_NEEDS = 3 * 10 ** 9      # free graphics memory the full model is picked at (measured peak 1.8 GB at 1024 px, half precision)
FULL_LEAST = 23 * 10 ** 8     # and where it is the one that is here
LIGHT_NEEDS = 2 * 10 ** 9
MIRROR = 'https://modelscope.cn/models/BowenXue/FreeVideo-releases/resolve/master/models/birefnet/'
VARIANTS = {
    'full': dict(backbone='swin_v1_l', file='BiRefNet-fp16.safetensors', bytes=444473596,
                 sha256='9ab37426bf4de0567af6b5d21b16151357149139362e6e8992021b8ce356a154',
                 urls=['https://huggingface.co/ZhengPeng7/BiRefNet/resolve/main/model.safetensors']),
    'light': dict(backbone='swin_v1_t', file='BiRefNet_lite.safetensors', bytes=177634392,
                  sha256='4417d89795250e698c3cb0ae8df15743810065f646f48a694fdfa7ca052d0815',
                  urls=['https://huggingface.co/ZhengPeng7/BiRefNet_lite/resolve/main/model.safetensors']),
}


def here(root=None):
    """The sizes on this computer, by the files' lengths (download checks the one that is used)."""
    from . import paths, plugin_download
    folder = (paths.model_root() if root is None else root) / plugin_download.folder_for(PLUGIN)

    def whole(row):
        try:
            return (folder / row['file']).stat().st_size == row['bytes']
        except OSError:
            return False
    return [name for name, row in VARIANTS.items() if whole(row)]


def _amd():
    """Whether FreeVideo was set up on an AMD card, whose memory nvidia-smi cannot tell. Those it runs on are all larger than FULL_FROM."""
    try:
        from .image_gen.service import get_service
        return str(get_service().installation()[1].get('gpu_vendor')).casefold() == 'amd'
    except Exception:   # noqa: BLE001 - nothing is set up yet
        return False


def wanted():
    """The size to fetch on a computer with neither."""
    from .stems.service import gpu_total_gib
    return 'full' if (gpu_total_gib() or 0) >= FULL_FROM or _amd() else 'light'


def pick(free_graphics_bytes, there=('full', 'light')):
    """(size, device) for a run: the full model when the card has room, else the light one on the card or the processor; with
    one of them alone here, that one."""
    free = free_graphics_bytes or 0
    if 'full' in there and (free >= FULL_NEEDS or 'light' not in there):
        return 'full', 'cuda' if free >= FULL_LEAST else 'cpu'
    return 'light', 'cuda' if free >= LIGHT_NEEDS else 'cpu'


def about():
    """What the page says before a run (plugin_models.about)."""
    there = here()
    row = VARIANTS[there[0] if there else wanted()]
    lacking = 0 if there else row['bytes']
    return dict(bytes=row['bytes'], missing_bytes=lacking, at_most=lacking, unreviewed=[], licences=[dict(name='MIT', restricted=False)])


def ensure(progress, stopped):
    """Fetches the model when neither size is here. The errors are those of a plugin's declared model (plugin_models)."""
    if not here():
        row = VARIANTS[wanted()]
        from . import disk_space, paths, plugin_download, plugin_models
        root = paths.model_root()
        needed = row['bytes'] + plugin_models.SPARE - min(row['bytes'], plugin_models._partial(root / plugin_download.folder_for(PLUGIN) / row['file']))
        free = disk_space.free_bytes(root)
        if free < needed:      # asked first: a download that fills the disk is not told from one that broke off
            raise plugin_models.NoSpace(needed, free)
        plugin_download.download(PLUGIN, row['urls'], row['sha256'], row['bytes'], MIRROR + row['file'], row['file'], progress=progress, stopped=stopped)
