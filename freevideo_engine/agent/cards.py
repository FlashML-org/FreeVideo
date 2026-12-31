"""How many graphics cards make videos at the same time on this computer, and what that means for an assistant.

FreeVideo shares videos out over the cards by itself, but only those it has been given: an assistant that hands in one video,
waits for it and then hands in the next leaves every other card idle. Nothing else tells it how many there are."""


def reading(server=None):
    """{making: cards that make videos at the same time, off: left to other programs by the user, stopped: whose process ended,
    missed: not every card came up when FreeVideo started}."""
    from ..tasks.engine_executor import pool
    cards = pool()
    if cards is None:
        return dict(making=1, off=0, stopped=0, missed=isinstance(getattr(server, '_freevideo_pool_fallback', None), dict))
    rows = cards.card_rows()
    stopped = sum(row['state'] == 'exited' for row in rows)
    off = sum(row['state'] != 'exited' and not row['use'] for row in rows)
    return dict(making=len(rows) - stopped - off, off=off, stopped=stopped, missed=bool(getattr(cards, 'missed', 0)))


def said(value, zh=False):
    """The same for an assistant to read; '' where there is nothing to say: one card, and no other."""
    making, lines = value['making'], []
    if making > 1:
        lines.append('这台电脑有 %d 张显卡同时生成视频。互不依赖的视频要一次全部提交，不要等上一条做完；哪条用哪张卡由 FreeVideo 自己分，'
                     '不用你分，也不用问用户。只有接着另一条拍的（用它的最后一帧，或 continue_from）才等那一条。' % making if zh else
                     '%d graphics cards make videos at the same time on this computer. Submit all videos that do not depend on each other '
                     'at once, without waiting for the one before; FreeVideo gives each a card by itself, so do not assign cards and do '
                     'not ask the user about it. Only a video that goes on from another one (from its last frame, or continue_from) '
                     'waits for that one.' % making)
    why = []
    if value['off']:
        why.append('用户在 FreeVideo 的设置里把 %d 张显卡让给了其他程序，在那里可以改回来。' % value['off'] if zh else
                   'The user has left %d graphics card(s) to other programs in the settings of FreeVideo, and can take them back there.' % value['off'])
    if value['stopped']:
        why.append('有 %d 张显卡意外停止了，重新启动 FreeVideo 后恢复。' % value['stopped'] if zh else
                   '%d graphics card(s) stopped unexpectedly; restarting FreeVideo brings them back.' % value['stopped'])
    if value['missed']:
        why.append('FreeVideo 启动时未能用上全部显卡，重新启动 FreeVideo 会再找一次。' if zh else
                   'FreeVideo could not use all graphics cards when it started; restarting it looks for them again.')
    if why:
        if not making:
            lines.append('现在没有显卡能生成视频。' if zh else 'No graphics card can make videos now.')
        elif making == 1:
            lines.append('现在只有一张显卡在生成视频，一条做完再做下一条。' if zh else
                         'One graphics card makes videos now, one after another.')
        lines += why + ['用户问起为什么没有用上全部显卡时，照这个说。' if zh else 'Say this when the user asks why not every card is used.']
    return ('' if zh else ' ').join(lines)


def told(server=None):
    """What an answer of the API carries: the count, and the words where there are any."""
    value = reading(server)
    words = said(value)
    return dict(making_videos=value['making'], **({'next': words} if words else {}))
