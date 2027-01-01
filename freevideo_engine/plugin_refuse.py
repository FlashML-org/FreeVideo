"""What a plugin's node says is wrong with what it was given, in its author's words (plugin interface 2):

    raise context.refuse({'en': 'Only {n} found.', 'zh': '只找到 {n} 处。', 'values': {'n': 2}},
                         next={'en': 'Lower "Which one".', 'zh': '请把“第几处”调小。'}, at='which')

The first sentence says what is wrong, `next` what to do about it, `at` which input it is about. It is the person's to put
right: not a failure of the plugin, so it neither counts among those that stop one nor clears that count.

The words are the plugin's. They are cleaned where the run's result is read (plugin_node_queue._told), since the result file
is the plugin's to write: one line, no address, no character that turns the writing round, cut to a length, only in languages
FreeVideo has, and always in English. They stay out of the log, the diagnostics and a problem report, which hold the code alone.
"""
import re

CODE = 'plugin_refused'
CAUSE, NEXT, VALUE = 120, 240, 40      # characters kept of each sentence (German needs half as many again as the 80 and 160 asked for), and of a word put into one
ADDRESS = re.compile(r'\S*://\S*|\bwww\.\S+', re.I)
PLACE = re.compile(r'\{(\w+)\}')


class Refusal(Exception):
    """What a node raises for something the person can put right."""

    def __init__(self, said, next=None, at=None):
        super().__init__('the node refused what it was given')      # never the words: this can reach a log
        self.said, self.next, self.at = said, next, at

    def answer(self):
        """The run's result file, or None when it says nothing in English: then it is a failure like any other."""
        said = shown(self.said, CAUSE)
        if said is None:
            return None
        return dict(error=CODE, said=said, said_next=shown(self.next, NEXT), port=self.at if isinstance(self.at, str) else None)


def refuse(said, *, next=None, at=None):
    return Refusal(said, next, at)


def _line(text, most):
    text = ' '.join(ADDRESS.sub('', ''.join(c if c.isprintable() else ' ' for c in text)).split())
    return text if len(text) <= most else text[:most - 1].rstrip() + '…'


def _filled(text, values):
    return PLACE.sub(lambda name: str(values.get(name[1], name[0])), text)


def shown(value, most):
    """A sentence as the page may show it, {'en': words, <language>: words, 'values'?}; None when it is not one, or has no English."""
    from .canvas_store import is_sentence
    from .plugin_host import ALSO, LOCALES
    value = {'en': value} if isinstance(value, str) else value
    if isinstance(value, dict):      # one far too long is cut like any other
        value = {name: one[:4 * NEXT] if isinstance(one, str) else one for name, one in value.items()}
    if not is_sentence(value):
        return None
    values = {name: _line(one, VALUE) if isinstance(one, str) else one for name, one in value.get('values', {}).items()}
    said = {}
    for name, text in sorted(value.items(), key=lambda item: item[0] in ALSO):      # a language's own tag before what stands for it
        name = ALSO.get(name, name)
        text = _line(text, most) if name in LOCALES and name not in said else ''
        if text:
            said[name] = text
    if 'en' not in said:
        return None
    if any(ADDRESS.search(_filled(text, values)) for text in said.values()):      # an address put together out of parts
        said, values = {name: _line(_filled(text, values), most) for name, text in said.items()}, {}
    return dict(said, **({'values': values} if values else {})) if said['en'] else None


def english(value, most=NEXT):
    """The sentence in English, filled in; '' when there is none."""
    said = shown(value, most)
    return _filled(said['en'], said.get('values', {})) if said else ''
