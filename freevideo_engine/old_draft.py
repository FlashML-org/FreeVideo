"""The creation draft FreeVideo 0.6 kept in the files folder (user/default/freevideo/prompt-draft.json): whether
somebody wrote in it. 0.6 also saved a draft by itself (its own settings and the guide's sample prompt, when a view was
left), and that one is not taken over."""

# What web/prompt_draft.js saved for the settings it keeps when nobody had changed them.
DEFAULTS = {
    'width': 1344, 'height': 768, 'seconds': 10, 'seed': 2026090903, 'control_after_generate': 'randomize', 'two_pass': True,
    'base_steps': 8, 'refine_steps': 3, 'preview': False, 'first_frame_reference': False, 'step_cache': 'none', 'upscale_factor': '2',
    # The level kept as the generate node keeps it (0.7 saves it; the node's own default).
    'fast_mode': 'none',
}
# The sample prompt the first-run guide filled the box with, in every language of the interface (web/locales/*.json, key
# "A fox walks through a sunlit forest."; tests/test_old_draft.py fails when a file has one that is not here). The last
# is what a Traditional Chinese page wrote up to 0.6.19 (the Simplified sample converted character by character).
SAMPLES = frozenset({
    'A fox walks through a sunlit forest.', 'Ein Fuchs geht durch einen sonnendurchfluteten Wald.',
    'Un zorro camina por un bosque iluminado por el sol.', 'Un renard marche dans une forêt ensoleillée.',
    'Seekor rubah berjalan melewati hutan yang bermandikan cahaya matahari.',
    'Uma raposa caminha por uma floresta iluminada pelo sol.', 'Лиса идет по залитому солнцем лесу.',
    'Bir tilki güneşli bir ormanda yürüyor.', 'Лисиця йде освітленим сонцем лісом.', '一只狐狸走过洒满阳光的森林。',
    '一隻狐狸走過灑滿陽光的森林。', '一只狐狸走過灑滿陽光的森林。',
    'Una volpe cammina in una foresta soleggiata.', 'Lis idzie przez nasłoneczniony las.',
})


def _same(value, default):
    # True is not 1 here: a switch and a number are different settings.
    return value == default and isinstance(value, bool) == isinstance(default, bool)


def written(value):
    """Whether ``value`` is a draft (schema 1) that holds anything a person wrote or changed: a prompt other than the
    guide's sample, a setting other than 0.6's own, a rewrite, media, LoRAs or any kept property."""
    if not isinstance(value, dict) or isinstance(value.get('schema'), bool) or value.get('schema') != 1:
        return False
    text = value.get('text')
    if not (text is None or isinstance(text, str) and (not text.strip() or text.strip() in SAMPLES)):
        return True
    widgets = value.get('widgets')
    if widgets is not None and (not isinstance(widgets, dict)
                                or any(name not in DEFAULTS or not _same(kept, DEFAULTS[name]) for name, kept in widgets.items())):
        return True
    versions = value.get('versions')
    if versions is not None and (not isinstance(versions, dict) or versions.get('enabled') is True
                                 or any(isinstance(versions.get(name), str) and versions[name] for name in ('original', 'rewritten'))):
        return True
    return any(value.get(name) not in (None, [], {}) for name in ('assets', 'loras', 'properties'))
