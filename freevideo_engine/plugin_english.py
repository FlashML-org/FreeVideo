"""Words for a node that reads English only.

A text input of interface 2 may say `english: true`. What a person wrote there in another script is put into English by the
model that already does it for the video prompt (prompt_english) before the node runs, so that no plugin has to bring a
translation model of its own. The card keeps the person's words; only the run gets the English.

Asked before the run waits for the graphics card: the question needs the card too, and a run holding it would wait for itself.
When the model is not installed or gives no English, the node gets the words as written, and the job says so.
"""
import logging
import re

from . import prompt_english

log = logging.getLogger(__name__)

PIECE = 160         # characters of one sentence asked at a time: its English must fit the 600 an answer may have
ASKED = 480         # characters in one question, whose whole answer has 1500 tokens
MOST = 4000         # a longer text is not asked about: it would hold the line of plugins for minutes
# A full stop ends a sentence only before a space: "3.5" and "a.png" stay whole.
SENTENCE = re.compile(r'(?:[^。！？!?；;।؟۔.\n]|\.(?!\s|$))*(?:[。！？!?；;।؟۔.]+["”」』»]?|\n+|$)')


def ports(node):
    return [port['name'] for port in node['inputs'] if port.get('english')]


def known(text):
    """The text as a node may have it at once: its English when that is kept, else as written (the live preview)."""
    return prompt_english.sent(text) if isinstance(text, str) else text


def pieces(text):
    """The text in sentences of at most PIECE characters; joined they are the text."""
    found = []
    for match in SENTENCE.finditer(text):
        part = match.group()
        while part:
            cut = len(part)
            if cut > PIECE:
                # at a comma, else between two words, else (a script written without spaces) where it is full
                comma = max(part.rfind(mark, 0, PIECE) for mark in '，、,،')
                space = part.rfind(' ', 0, PIECE)
                cut = comma + 1 if comma > 0 else space + 1 if space > 0 else PIECE
            found.append(part[:cut])
            part = part[cut:]
    return found


def _joined(parts, english):
    out = ''
    for part in parts:
        words = english.get(part.strip(), part.strip()) if part.strip() else ''
        if words and out and not out[-1].isspace():
            out += ' '
        out += words + '\n' * part[len(part.rstrip()):].count('\n')
    return out.strip()


def put(text, ask):
    """(the text for the node, why it is as written or None). `ask`: the local model's, or None when it is not installed."""
    if not prompt_english.needs(text):
        return text, None
    kept = prompt_english.sent(text)
    if kept != text:
        return kept, None
    if ask is None:
        return text, 'no_model'
    if len(text) > MOST:
        return text, 'too_long'
    memory, parts = prompt_english.memory(), pieces(text)
    wanted, group = [part.strip() for part in parts if prompt_english.needs(part)], []
    for index, part in enumerate(wanted):
        group.append(part)
        if index + 1 == len(wanted) or sum(map(len, group)) + len(wanted[index + 1]) > ASKED:
            prompt_english.translate(group, ask)
            if not all(memory.get(one) for one in group):
                return text, 'failed'       # half of it in English would read worse than all of it as written
            group = []
    english = {part: memory.get(part) for part in wanted}
    made = _joined(parts, english)
    prompt_english.told(text, made)
    return made, None


def local_ask(plugin, stopped):
    """The local model's ask on this process's job queue; None when it is not installed."""
    import threading
    from . import host
    from .agent import builtin_director
    from .agent.productions import _JobTools
    from .canvas_script_routes import model_installed
    server = host.server(load=False)
    if server is None or not model_installed(server):
        return None

    class Tools(_JobTools):
        def submit(self, request):
            # The run's turn has come: its question goes next, not behind the videos asked for after it.
            with self.jobs.lock:
                row = self.jobs.submit(request, client=self.client)[0]
                self.jobs.touch(row, order=0.)
            return self.jobs.view(row)
    return builtin_director.JobAsk(Tools(server._freevideo_agent, 'plugin:' + plugin, stopped, threading.Event()), stop=stopped)


def for_run(node, values, plugin, stopped):
    """({input: its English} for the inputs that say english, {input: why it is as written})."""
    english, written, ask = {}, {}, None
    for name in ports(node):
        text = values.get(name)
        if stopped() or not prompt_english.needs(text):
            continue
        ask = ask or local_ask(plugin, stopped)
        try:
            words, why = put(text, ask)
        except Exception:   # noqa: BLE001 - the words as written are better than no run
            log.warning('Plugin %s: its words could not be put into English', plugin, exc_info=True)
            words, why = text, 'failed'
        if why:
            written[name] = why
        else:
            english[name] = words
    return english, written
