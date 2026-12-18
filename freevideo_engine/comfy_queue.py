"""ComfyUI's queue and history rows, read by name in one place.

ComfyUI keeps a queued prompt as a bare tuple (number, prompt id, graph, extra data, outputs to execute) and a
history message as a (name, data) pair. Every FreeVideo reader goes through these helpers, so a change in
that layout is fixed here once instead of in each module that looked at row[1] or row[3].
"""

NUMBER, PROMPT_ID, GRAPH, EXTRA = 0, 1, 2, 3


def prompt_id(row):
    return row[PROMPT_ID]


def number(row):
    return row[NUMBER]


def graph(row):
    value = row[GRAPH] if len(row) > GRAPH else None
    return value if isinstance(value, dict) else {}


def extra(row):
    value = row[EXTRA] if len(row) > EXTRA else None
    return value if isinstance(value, dict) else {}


def node_class(row, node_id):
    return (graph(row).get(str(node_id)) or {}).get('class_type')


def renumbered(row, value):
    """The same row with another queue number (ComfyUI runs the smallest first)."""
    return (value,) + tuple(row[NUMBER + 1:])


def ids(rows):
    return [prompt_id(row) for row in rows]


def has(rows, identity):
    return any(prompt_id(row) == identity for row in rows)


def message_name(message):
    return message[0]


def message_data(message):
    value = message[1] if len(message) > 1 else None
    return value if isinstance(value, dict) else {}
