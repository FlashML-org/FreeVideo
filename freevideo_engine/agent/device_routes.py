"""Which page routes of the assistant another device may use (access.check): one list, every route in one of the two.

A route the page has for itself (schema.contracts: local) is written here before it answers anybody: tests/
test_device_routes.py fails for one that is in neither list. What is not in OPEN is answered on this computer only.
The assistant's own routes (/v1) take its token, which no device is ever given.
"""
OPEN = frozenset((
    ('GET', '/chat'), ('POST', '/chat'), ('GET', '/chat/now'), ('POST', '/chat/confirm'), ('POST', '/chat/abandon'), ('POST', '/chat/stop'),
    ('GET', '/chat/list'), ('POST', '/chat/new'), ('GET', '/chat/video'),
    ('GET', '/activity'), ('POST', '/activity/cancel'), ('POST', '/activity/resume'),
    ('GET', ''),                # whether it is on, and nothing of where or how (routes.discover)
    ('POST', '/chat/attach'), ('GET', '/chat/attachment'), ('POST', '/chat/attachment/release'), ('POST', '/chat/rename'),
    # Only the scenes made for that device (whitebox.Whitebox).
    ('GET', '/whitebox/next'), ('GET', '/whitebox/presets'), ('GET', '/whitebox/{id}'), ('POST', '/whitebox/try'),
    ('POST', '/whitebox/{id}/video'), ('POST', '/whitebox/{id}/failed'),
    ('POST', '/drama/{id}/pause'), ('POST', '/drama/{id}/resume'),
    ('GET', '/cast'), ('POST', '/cast'), ('GET', '/cast/{id}'), ('PATCH', '/cast/{id}'), ('POST', '/cast/{id}/generate'),
    ('POST', '/cast/{id}/duplicate'),
))
HERE = frozenset((
    # The connection, its token and its instructions; another FreeVideo on this computer.
    ('GET', '/session'), ('GET', '/connect'), ('POST', '/connect/reset'), ('POST', '/connect/disconnect'),
    ('GET', '/connect/other'), ('POST', '/connect/other'),
    # Files of this computer an assistant asks for: seen and answered by the person at it.
    ('GET', '/files/asked'), ('POST', '/files/asked'), ('GET', '/files/asked/{id}/{part}'),
    # Which card asks the assistant something now.
    ('GET', '/card-tasks'),
    # What plugins bring for the assistant: picked by the person at this computer.
    ('GET', '/chat/guides'),
    # Gone for good once deleted, or only until its time is over.
    ('POST', '/chat/delete'), ('DELETE', '/cast/{id}'),
    ('POST', '/cast/delete'), ('GET', '/cast/deleted'), ('GET', '/cast/deleted/picture'), ('POST', '/cast/restore'), ('POST', '/cast/purge'),
))


def is_open(method, suffix):
    """Whether another device may use the page route /freevideo/agent<suffix>."""
    return (method, suffix) in OPEN
