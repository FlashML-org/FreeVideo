"""The launcher's model list: one row per model, and the install / cancel / remove actions behind it.

A thin layer over the session's existing model actions. It owns no files: removal is the image pack's own
ownership-ledger removal (only files FreeVideo recorded as its own and still intact; links and anything the
user replaced are skipped), so nothing outside FreeVideo's model directory can be reached from here.
"""
from pathlib import Path
from .model_status import NAMES

# key -> (group, image-pack model id or None, icon)
MODELS = {
    'video': ('video', None, 'video'),
    'qwen': ('image', 'image', 'image'),
    'h3': ('image', 'h3-image', 'image'),
    'prompt': ('extra', None, 'text'),
}
VIDEO_GROUPS = ('text', 'decoder', 'video')
ACTIONS = ('install', 'cancel', 'remove')


def _state(view):
    action = (view.get('install') or {}).get('action', 'install')
    if view.get('busy'):
        # Only a download is "downloading"; removing or checking has its own word. A prompt model's install has no action.
        return {'remove': 'removing', 'verify': 'checking', 'repair': 'repairing'}.get(action, 'downloading')
    if view.get('ready'):
        return 'installed'
    if view.get('state') == 'partial' or view.get('install', {}).get('state') in ('cancelled', 'paused_for_generation'):
        return 'paused'
    # A model whose files are not intact ('invalid') counts as missing here: the list has no Repair state, only Install.
    return 'missing'


def _failure(value):
    """The image pack's failure is a dict with a detail, the prompt model's a string: the page gets one string."""
    if isinstance(value, dict):
        return str(value.get('detail') or '')
    return str(value or '')


def _row(key, group, icon, name, view, removable=0):
    install = view.get('install') or {}
    total = int(view.get('total_bytes') or view.get('bytes') or 0)
    done = int(view.get('downloaded_bytes') or 0)
    state = _state(view)
    # What an unconfirmed model still needs to download, and how much of its total other installed models already hold
    # (the files they share): the page says "about {need} to download" and "{shared} of it shared".
    need = int(view['remaining_bytes']) if 'remaining_bytes' in view else total
    shared = max(0, total - need - int(view.get('own_bytes') or 0)) if 'remaining_bytes' in view else 0
    if state == 'installed':
        need = shared = 0
    return dict(key=key, need=need, shared=shared, group=group, icon=icon, name=name, state=state, bytes=total,
                done=total if state == 'installed' else done, left=max(0, total - done) if state != 'installed' else 0,
                removable_bytes=int(removable), removable=int(removable) > 0 and state == 'installed',
                can_act=bool(view.get('can_act', not view.get('busy'))), detail=view.get('detail', ''),
                failure=_failure(view.get('failure')), phase=install.get('phase', ''),
                rate=int(install.get('bytes_per_second') or 0) if state == 'downloading' else 0, parts=[])


# image pack component -> (English, Chinese); the text encoder's config file counts with the text encoder.
PARTS = (('dit', ('Main model', '主模型')), ('text_encoder', ('Text encoder', '文本编码器')),
         ('vae', ('Decoder', '解码器')), ('processor', ('Tokenizer', '分词器')))


def parts(session, model, done, phase):
    """A download's components in the order the pack fetches them, each with its share of the bytes done so far.

    The pack reports one running total and fetches its files one after another, so the total is laid over the
    files in catalog order: complete ones first, the one being fetched, then those still waiting."""
    from .image_gen import image_pack
    try:
        group = session.h3_group() if model == 'h3-image' else 'image'
        rows = image_pack.rows(group=group)
    except (image_pack.PackError, OSError, ValueError, AttributeError):
        return []
    size, filled = {}, {}
    left = int(done)
    for row in rows:
        name = 'text_encoder' if row['component'] == 'text_encoder_config' else row['component']
        take = min(left, int(row['bytes']))
        left -= take
        size[name] = size.get(name, 0) + int(row['bytes'])
        filled[name] = filled.get(name, 0) + take
    out = []
    for name, words in PARTS:
        if name not in size:
            continue
        got = filled[name]
        state = ('checking' if phase == 'verify' else 'done' if got >= size[name] else 'active' if got > 0 else 'queued')
        out.append(dict(name=session.t(*words), bytes=size[name], done=got, state=state))
    return out


def place_of(session, model, root):
    """The folder holding this image model's main weights, under the model directory (the directory itself when unknown)."""
    from .image_gen import image_pack
    try:
        group = session.h3_group() if model == 'h3-image' else 'image'
        for row in image_pack.rows(group=group):
            if row['component'] == 'dit':
                folder = (Path(root) / row['file']).parent
                return str(folder)
    except (image_pack.PackError, OSError, ValueError, AttributeError):
        pass
    return str(root)


def model_list(session, image=None, prompt=None):
    """Rows for the models this installation can hold. Every number is a byte count; the page words them.

    `image` (the plain image pack's view) and `prompt` may be passed when the caller already has them."""
    rows = []
    engine = bool(session.installation_engine())
    try:
        place = str(session._image_location()[0]) if engine else ''
    except (OSError, ValueError):
        place = ''
    lacks = session.video_lacks()
    missing = bool(lacks)
    # The video model's size is shown only when the setup's own file groups report it; never a guess.
    groups = [g for g in (getattr(session, 'model_groups', None) or []) if g.get('id') in VIDEO_GROUPS]
    video_bytes = sum(int(g.get('total_bytes') or 0) for g in groups) if engine and not missing and len(groups) == len(VIDEO_GROUPS) else 0
    if lacks == 'shared' and engine:
        from .video_needs import left
        video_bytes = left(engine, lacks) or 0
    rows.append(_row('video', 'video', 'video', session.t(*NAMES['video']),
                     # Installed with the environment alone: Install plans the video model, as the Models page's methods do.
                     dict(ready=engine and not missing, busy=False, can_act=bool(engine and missing and session.can_add_video()), total_bytes=video_bytes,
                          detail='' if engine and not missing else session.t('Not installed', '未安装'))))
    if engine and missing and session.video_queues():
        # Another model downloads: Install takes its place behind it.
        rows[0].update(can_act=True, queues=True, waiting=bool(session.video_waits))
    for key in ('qwen', 'h3'):
        group, model, icon = MODELS[key]
        view = image if image is not None and model == 'image' else session.image_pack_view(model, kept=True)
        if not view.get('visible'):
            continue
        row = _row(key, group, icon, view['title'], view, view.get('removable_bytes', 0))
        row['own_place'] = place_of(session, model, place) if place else ''
        if row['state'] == 'downloading':
            row['parts'] = parts(session, model, row['done'], row['phase'])
        rows.append(row)
    view = prompt if prompt is not None else session.prompt_model_view()
    if not view.get('unavailable'):
        rows.append(_row('prompt', 'extra', 'text', session.t('Prompt enhancer model', '提示词增强模型'), dict(view, can_act=bool(view.get('can_act', not view.get('checking'))))))
    for row in rows:
        row['place'] = row.get('own_place') or place
    return rows


def replacement(session, key):
    """The image model that stays the default when `key` is removed: the other installed image model, else ''."""
    for row in model_list(session):
        if row['group'] == 'image' and row['key'] != key and row['state'] == 'installed':
            return row['name']
    return ''


def remove_preview(session, key):
    """What removing a model frees, for the confirmation: bytes and, for an image model, the default that takes over."""
    row = next((r for r in model_list(session) if r['key'] == key), None)
    if not row or not row['removable']:
        return dict(key=key, removable=False, bytes=0, replacement='')
    return dict(key=key, removable=True, bytes=row['removable_bytes'],
                replacement=replacement(session, key) if row['group'] == 'image' else '')


def model_action(session, key, action):
    """install / cancel / remove one model. Anything else, or a model without that action, does nothing."""
    if key not in MODELS or action not in ACTIONS:
        return False
    group, model, _ = MODELS[key]
    if key == 'prompt':
        if action == 'remove':
            return False  # The prompt model has no removal.
        session.prompt_model_action(action)
        return True
    if key == 'video':
        if action == 'cancel':
            session.video_waits = False
            return True
        if action != 'install' or not session.video_lacks():
            return False  # Added by the installer, never removed here.
        if session.video_queues():
            session.video_waits = True
            return True
        session.action('install-models')   # planned and reviewed by the installer, as on the model step
        return True
    if action == 'remove' and not remove_preview(session, key)['removable']:
        return False
    session.image_pack_action(('h3:' if model == 'h3-image' else '') + action)
    return True
