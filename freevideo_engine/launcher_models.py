"""The launcher's model list: one row per model, and the install / cancel / remove actions behind it.

A thin layer over the session's existing model actions. It owns no files: removal is the image pack's own
ownership-ledger removal (only files FreeVideo recorded as its own and still intact; links and anything the
user replaced are skipped), so nothing outside FreeVideo's model directory can be reached from here.
"""
from pathlib import Path
from . import component_licenses
from .model_shelf import MODEL as OWN_NAME

# key -> (group, image-pack model id or None, icon)
MODELS = {
    'video': ('video', None, 'video'),
    'qwen': ('image', 'image', 'image'),
    'h3': ('image', 'h3-image', 'image'),
    'prompt': ('extra', None, 'text'),
}
OTHER_VIDEO = 'video:'          # and the id of a video model that runs in a process of its own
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
    rows.append(_row('video', 'video', 'video', OWN_NAME,
                     # Installed with the environment alone: Install plans the video model, as the Models page's methods do.
                     dict(ready=engine and not missing, busy=False, can_act=bool(engine and missing and session.can_add_video()), total_bytes=video_bytes,
                          detail='' if engine and not missing else session.t('Not installed', '未安装'))))
    if engine and missing and session.video_queues():
        # Another model downloads: Install takes its place behind it.
        rows[0].update(can_act=True, queues=True, waiting=bool(session.video_waits))
    if engine and _others(session):
        rows += [_other_video(session, row) for row in _others(session).rows(session.installation_engine())]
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
        papers = component_licenses.MODELS.get(row['key'], ())
        row.update(licence=session.t(*papers[0][0]['license']) if papers else '', licences=len(papers))
    return rows


def licences(session, key):
    """The licences of one model, as the window that lists them draws them."""
    return session.licence_rows(component_licenses.of_model(key))


def _stopped(session, row):
    """Why a download of such a model ended, in the words of the page that makes videos with it (videoModel/words)."""
    short = row.get('short')
    if row['reason'] == 'disk_space' and short:
        return session.t('Not enough disk space: {need} GB needed, this disk has only {free} GB left.', '磁盘空间不够：需要 {need} GB，这个盘只剩 {free} GB。',
                         dict(need=-(-short['need'] // 10 ** 9), free=short['free'] // 10 ** 9))
    if row['reason'] == 'disk_space':
        return session.t('The disk is full. Free some space, then try again.', '磁盘空间不足，请清理出空间后重试。')
    return session.t('The download stopped; choose "Retry"', '下载已中断，请点击“重试”')


def _said(session, row):
    """(what is said in place of its size, the key that goes with it) of a model that is not where it should be: '' as a rule."""
    moving = row.get('moving')
    if row.get('away') and not row['away']['missing']:
        return session.t('"{name}" is not connected. Connect it to continue.', '“{name}”没有连接，请接上这块硬盘。', dict(name=row['away']['name'])), ''
    if moving and moving['state'] in ('failed', 'paused'):
        return session.t('The move did not finish. The files are still where they were.', '移动未完成，文件仍在原来的位置。'), 'install'
    if row.get('left') and not moving:
        return session.t('Moved, but {size} GB at the old place could not be deleted.', '已移动，原来位置的 {size} GB 未能删除。', dict(size='%.*f' % (row['left'] < 99.95 * 10 ** 9, row['left'] / 10 ** 9))), 'tidy'
    return '', ''


def _other_video(session, row):
    """A video model of a process of its own (launcher_video_models) as a row of the list. It can be installed in a folder a person chooses
    (`places`) and brought to another one: `moves` is how far that is, while it goes on."""
    blocked = getattr(session, 'model_actions_blocked', lambda: False)()
    moving, (said, key) = row.get('moving'), _said(session, row)
    view = dict(total_bytes=row['bytes'], can_act=not blocked, install={}, downloaded_bytes=row['done'], remaining_bytes=max(0, row['bytes'] - row['done']),
                own_bytes=row['done'])
    if row['state'] == 'ready' or said and key != 'install':
        view.update(ready=True)
    elif moving:
        view.update(state='partial')
    elif row['state'] in ('downloading', 'checking'):
        view.update(busy=True, can_act=True, install=dict(action='verify' if row['state'] == 'checking' else 'install', bytes_per_second=row['speed']))
    elif row['state'] in ('paused', 'failed'):
        view.update(state='partial')
        if row['state'] == 'failed':
            view.update(failure=_stopped(session, row))
    live = bool(moving) and not said
    return dict(_row(OTHER_VIDEO + row['id'], 'video', 'video', row['name'], view), own_place=row['place'], folder=row['folder'], places=True, begun=row.get('have', 0) > 0,
                said=said, said_key=key, gone=bool(said) and not key,
                **(dict(moves=dict(done=moving['done'], bytes=moving['total'])) if live and moving['state'] != 'queued' else {}),
                **(dict(waiting=True) if row['state'] == 'queued' or live and moving['state'] == 'queued' else {}))


def _others(session):
    return getattr(session, 'other_videos', None)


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


# Why nothing can be saved in a folder a person chose, by the word of beside_places.one.
PLACE_PROBLEMS = dict(
    fat32=('This disk is formatted as FAT32, which cannot hold model files larger than 4 GB. Choose another disk.', '这块磁盘的格式是 FAT32，放不下 4 GB 以上的模型文件。请换一块磁盘。'),
    disconnected=('The disk is not connected', '这块硬盘没有连接'),
    relative=('Enter the full path of the folder', '请填写完整的文件夹路径'))


def place(session, key, path=None):
    """Where a model's files go: {path, line, can, here}. `line`: why they cannot go there, '' as a rule. It may ask a slow disk, so the window
    asks it from a thread."""
    from . import launcher_video_models
    said = launcher_video_models.place(session.installation_engine(), key[len(OTHER_VIDEO):], path)
    line = ''
    if said['problem']:
        line = session.t(*PLACE_PROBLEMS.get(said['problem'], ('This folder cannot be written to. Choose another folder.', '该文件夹无法写入，请选择其他文件夹。')))
    elif said['short']:
        line = session.t('Not enough space, {size} GB more needed', '空间不足，还需要 {size} GB', dict(size=-(-said['short'] // 10 ** 9)))
    return dict(path=said['path'], line=line, can=not line, here=said['here'])


def install_at(session, key, path):
    """It is installed in this folder, and what is here of it is brought there."""
    if not key.startswith(OTHER_VIDEO) or not _others(session) or getattr(session, 'model_actions_blocked', lambda: False)():
        return False
    return _others(session).act(session.installation_engine(), key[len(OTHER_VIDEO):], 'install', path)


def model_action(session, key, action):
    """install / cancel / remove one model. Anything else, or a model without that action, does nothing."""
    if key.startswith(OTHER_VIDEO) and _others(session):
        if action == 'install' and getattr(session, 'model_actions_blocked', lambda: False)():
            return False
        return _others(session).act(session.installation_engine(), key[len(OTHER_VIDEO):], action)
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
