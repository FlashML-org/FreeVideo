"""The writing styles that come with FreeVideo (skill_store.SOURCES): they say how to film and word something, never what happens in it.

Each language has its own text and its own id, so that a card or a request that names one reads the same words whatever language
the page is in later. The page lists those of its language ('zh', else 'en').
"""
# Id without its language, then the name and the text in each. The prompt model is a small one: a thing named here as an example is
# written into every scene, and so is what a text forbids ("no fade" ends up in the prompt). So they name no thing that can be seen or
# heard, and say only what to write; and they are short, since with more rules it loses what the scene says happens. Nor do
# they speak of the shape of the picture: the size of the video says that, and a prompt that says it too can get lettering drawn into the video.
STYLES = (
    ('action', {
        'zh': ('动作戏', '''一句话写一个动作，按发生的次序：起势、碰到、结果。
写清是哪只手哪只脚、往画面哪个方向去，前后一致。
碰到的那一下用中景或全景，带一个短促的声音。
提示词里的动作从头到尾都写到，结果和提示词说的一样。'''),
        'en': ('Action', '''One movement in one sentence, in the order it happens: the start, the contact, the result.
Say which hand or foot moves and which way it goes across the picture, the same all along.
The contact is seen at a medium or full shot and has one short sound.
Write every movement of the prompt from start to end, with the result the prompt gives.''')}),
)


def rows():
    return [dict(id='b-%s-%s' % (key, lang), name=name, text=text, source='builtin', lang=lang)
            for lang in ('zh', 'en') for key, words in STYLES for name, text in (words[lang],)]
