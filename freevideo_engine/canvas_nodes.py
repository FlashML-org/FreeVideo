"""A plugin node's card on a canvas ("<plugin>.node-<name>"): what its links and settings send to Jobs, what it gives the
cards after it, and how what it made is written back. No server, no store: canvas_objects.Runner calls these.

`nodes` is {card type: the node as plugin_host.nodes() lists it}. A link into a node ends at an input (to.port) and one out
of it starts at an output (from.port); an older link names neither ("reference", "out") and means the first input that
takes its kind, and the main output. What a node made last is on its card (canvas_store.results)."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re

from .canvas_box import CARD_SIZE, card_size, over
from .canvas_store import EARLIER_MOST, earlier_runs, is_node, results, running_jobs
from .plugin_models import would_fetch

MEDIA = ('image', 'video', 'audio', 'mask')
TAKES = dict(image=('image',), mask=('image',), video=('video',), audio=('audio', 'video'), text=('text',))


def takes(port):
    """The kinds of card an input can be linked to: a mask of a video is a video itself."""
    return ('video',) if port.get('over') == 'video' else TAKES.get(port['type'], ())


FIELD_DEFAULTS = dict(number=0, boolean=False, text='')
# Whether an assistant's run may run plugin cards at all (Asked); while it may not, they are skipped as plugin_here_only.
ASSISTANT_RUNS_PLUGINS = False
SAME_RUNS, SENTENCE_RUNS = 3, 200     # for one sentence of the person's: runs of one card with the same inputs, and of plugin cards in all
LIMIT_SAID = 'The limit of plugin runs for one message is reached. Stop running plugin cards for this message and tell the person how far you got.'
NOT_USED_SAID = ('These cards belong to plugins the person has not used themselves yet, or that ask for more than they did then. Do not run them another way. '
                 'Finish the rest and tell the person which cards they can run on the canvas themselves.')
FETCH_SAID = ('These cards need a model that is not on this computer yet: `download_bytes` says how large it is. Do not run them another way. Finish the rest, '
              'then tell the person how much each one downloads, and that it is downloaded when they press Generate on the card themselves.')
VERSION = re.compile(r'[0-9]{1,6}(?:\.[0-9]{1,6}){0,3}(?:[-.+]?(?:a|b|rc|alpha|beta|dev|post)\.?[0-9]{0,6})?')
PICTURES = 'image:freevideo-image/'   # a node names a picture with its folder, a canvas by its name alone


def running():
    """The nodes there are to run, by the type of their cards: those the page is offered."""
    from .plugin_routes import offered_nodes
    return {f"{row['plugin']}.node-{row['name']}": row for row in offered_nodes()}


def declared(card, nodes):
    return (nodes or {}).get(card.get('type')) if is_node(card) else None


def port_named(ports, name):
    return next((port for port in ports if port['name'] == name), None)


def main_output(node):
    """The output the node's own card shows: the one its author marked, else the first that is a result to look at (not a
    mask, not a note about the result)."""
    shown = [port for port in node['outputs'] if port['type'] != 'mask' and (port['type'] != 'text' or port.get('as') == 'card')]
    return next((port for port in node['outputs'] if port.get('main')), None) or next(iter(shown), None)


def own_version(node):
    """Whether a run is a version of the card itself: its main result is one picture, video or sound."""
    port = main_output(node)
    return bool(port and port['type'] in ('image', 'video', 'audio') and not port.get('many'))


EARLIER_LETTERS = 200000    # the most the earlier runs of one card take on its canvas, whatever words they gave
SOUNDS = 4      # as many sounds as a node's card shows itself, one over the other (app/src/plugins/canvasNodes soundsOf)


def sounds(node):
    """The sounds a node's card shows together (a voice over its music): what it gives when that is a few sounds, one each."""
    main = main_output(node)
    found = [port for port in node['outputs'] if port['type'] == 'audio' and not port.get('many')] if main and main['type'] == 'audio' and not main.get('many') else []
    return found if 1 < len(found) <= SOUNDS else []


def lands(node):
    """The outputs that come down as cards of their own: all but the main one, masks, notes, files and the sounds its own card shows."""
    main, together = main_output(node), sounds(node)
    return [port for port in node['outputs'] if port is not main and port not in together
            and (port['type'] in ('image', 'video', 'audio') or port['type'] == 'text' and port.get('as') == 'card')]


def made_places(document):
    """{card: (the node's card that made it, output, place in it)}, from what each node's card made last."""
    cards = document.get('cards') or {}
    return {made: (identity, port, index) for identity, card in (cards.items() if isinstance(cards, dict) else ((c['id'], c) for c in cards))
            for port, row in results(card).get('made', {}).items() for index, made in enumerate(row)}


def as_list(value):
    return [] if value is None else list(value) if isinstance(value, list) else [value]


def kept_runs(runs, versions):
    """Those of `runs` ({output: what it gave}) a card of these `versions` can be put back to and that gave more than the version
    itself, in the order of the versions; the first of them go when they are too many."""
    refs = [version.get('ref') for version in versions]
    place = lambda run: next((index for index, ref in enumerate(refs) if ref in run.values()), None)
    kept = sorted((run for run in runs if len(run) > 1 and place(run) is not None), key=place)[-EARLIER_MOST:]
    while len(json.dumps(kept)) > EARLIER_LETTERS:
        kept.pop(0)
    return kept


def run_shown(card, now):
    """{output: what it gave} of the run whose version `now` the card shows; the last run's while it shows none. Nothing when that
    run is not known (a canvas from before they were kept): what two runs made is never given together."""
    last = results(card).get('outputs', {})
    return last if now is None else next((run for run in (last, *earlier_runs(card)) if now in run.values()), {})


def brought_off(link, source, current_ref, kind_of):
    """What a node's card gives while its plugin is off, from the card alone: its version as it stands, or, from another of
    its outputs, what the run of that version gave there."""
    outputs, name, now = results(source).get('outputs', {}), link['from'].get('port'), current_ref(source)
    refs, given = [version.get('ref') for version in source.get('versions') or []], run_shown(source, now).get(name)
    if not any(run.get(name) is not None and run[name] not in refs and any(ref in run.values() for ref in refs) for run in (outputs, *earlier_runs(source))):
        given = now or given      # the version itself: no run gave anything of this name beside one
    if given is None and name in (None, 'out'):      # a list or words, with no version: the one that has not come down as cards
        given = next((item for port, item in outputs.items() if port not in results(source).get('made', {})), None)
    items = [item for item in as_list(given) if not is_file(item) and not str(item).startswith('job:')]
    told = items or [item for item in as_list(outputs.get(name)) if not is_file(item)]      # the kind is known where that run gave none
    if not told:
        return None, []
    return ('text' if text_of(told[0]) is not None else 'image' if told[0].startswith('image:') else kind_of(told[0])), items


def brought(link, table, nodes, names, places, current_ref, kind_of):
    """What a link brings when it starts at a node's card, or at a card a node of this same run makes again: (kind, items),
    each item a reference, {'text'} or {'from_job', 'port', 'index'?}; None for any other source. No items: nothing yet."""
    identity = link['from']['card']
    source = table.get(identity)
    if source is None:
        return None
    if is_node(source):
        node = declared(source, nodes)
        if node is None:
            return brought_off(link, source, current_ref, kind_of)
        main = main_output(node)
        port = port_named(node['outputs'], link['from'].get('port')) or main
        if port is None:
            return None, []
        kind = 'image' if port['type'] == 'mask' else port['type']
        if identity in names:
            return kind, [dict(from_job='@' + names[identity], port=port['name'])]
        now = current_ref(source) if own_version(node) else None
        if port is main and own_version(node) or (now or '').startswith('job:'):   # still being made: the other outputs come with it
            return kind, [dict(from_job=now[4:], port=port['name'])] if (now or '').startswith('job:') else as_list(now)
        return kind, [item for item in as_list(run_shown(source, now).get(port['name'])) if not is_file(item)]
    maker, name, index = places.get(identity) or (None, None, None)
    if maker not in names or identity in names or source.get('locked'):      # locked: it keeps what it shows, and gives that
        return None
    node = declared(table[maker], nodes)
    port = node and port_named(node['outputs'], name)
    if port is None or port['type'] == 'text' and source.get('text') != text_of(results(table[maker]).get('outputs', {}).get(name)):
        return None   # words the person has changed since are the person's
    item = dict(from_job='@' + names[maker], port=name, **(dict(index=index) if port.get('many') else {}))
    return ('image' if port['type'] == 'mask' else port['type']), [item]


def on_canvas(value):
    """An output's references as a canvas writes them."""
    if isinstance(value, list):
        return [on_canvas(one) for one in value]
    return 'image:' + value[len(PICTURES):] if isinstance(value, str) and value.startswith(PICTURES) else value


def text_of(value):
    return value.get('text') if isinstance(value, dict) else None


def is_file(value):
    """A file to look at and save (a GIF): nothing takes it."""
    return isinstance(value, dict) and 'file' in value


def one(items, many=False):
    """The one item a place that takes one is given: the first of several."""
    item = items[0]
    return dict(item, index=0) if many and isinstance(item, dict) and 'from_job' in item and 'index' not in item else item


def is_many(link, table, nodes):
    source = table.get(link['from']['card']) or {}
    node = declared(source, nodes)
    if node is None:
        return isinstance(results(source).get('outputs', {}).get(link['from'].get('port')), list)
    port = node and (port_named(node['outputs'], link['from'].get('port')) or main_output(node))
    return bool(port and port.get('many'))


AGENT = 'agent'      # the type of the card that stands for the person's own AI agent


def input_of(node, link, kind):
    """The input a link ends at; an older link, which names none, at the first that takes its kind. One an update of the plugin
    named anew (app/src/links/uses.ts portOf): at the only one that takes its kind, else at none."""
    name = link['to'].get('port')
    found = port_named(node['inputs'], name)
    if found:
        return found
    fit = [port for port in node['inputs'] if kind in takes(port) and port['type'] in MEDIA]
    return fit[0] if fit and (name in (None, 'reference') or len(fit) == 1) else None


def field(port, given):
    """A setting as it is sent: what the card holds when it is one the input takes, else the input's default."""
    kind, default = port['type'], port.get('default')
    if kind == 'number':
        real = lambda value: type(value) in (int, float) and value == value
        value = given if real(given) else default if real(default) else port.get('min', 0)
        return min(port.get('max', value), max(port.get('min', value), value))
    if kind == 'choice':
        options = port.get('options') or []
        return given if given in options else default if default in options else next(iter(options), '')
    if kind == 'color':
        from . import plugin_host as host
        return given if isinstance(given, str) and host.COLOR.fullmatch(given) else default
    if kind == 'time':     # '' is one the person left empty; None, one the card has never had
        from . import plugin_host as host
        try:
            return default if given is None else host.time_of(given)
        except ValueError:
            return default
    fits = bool if kind == 'boolean' else str
    return given if isinstance(given, fits) else default if isinstance(default, fits) else FIELD_DEFAULTS.get(kind, '')


def shown_elsewhere(value, rows, cards):
    """Whether what was chosen on a video was chosen on another than the one that is linked in now. `of`: what the card it came
    from was showing then, a version's reference or its own (the page writes it: canvasNodes.tsx editedOn)."""
    from .canvas_export import current_ref
    of = value.get('of') if isinstance(value, dict) else None
    row = next(((link, found[0]) for link, found in rows if found), None)
    if not isinstance(of, str) or row is None:
        return False
    link, item = row
    if isinstance(item, dict) and str(item.get('from_job') or '').startswith('@'):      # made again in this same run: nobody has seen it yet
        return True
    return current_ref(cards.get(link['from']['card']) or {}) != of


def request_of(document, card, links, node, bring):
    """(request, problems) of a node's card. `bring(link)` gives (kind, items) of any source, items empty when it has
    nothing to give yet; problems name the input (`port`) they are about."""
    from . import plugin_edit, plugin_finds, plugin_host as host
    problems, into, agent = [], {}, None
    for link in links:
        if link.get('enabled') is False:
            continue
        if node.get('agent') and link['to'].get('port') == node['agent']['name'] and (document['cards'].get(link['from']['card']) or {}).get('type') == AGENT:
            agent = link['from']['card']       # it gives nothing: it answers while the node runs
            continue
        kind, items = bring(link)
        port = input_of(node, link, kind)
        if port is None or link['use'] != 'reference':
            problems.append(dict(code='wrong_use', link=link['id'], use=link['use']))
        elif kind not in takes(port):
            problems.append(dict(code='wrong_kind', link=link['id'], use=link['use'], kind=kind, port=port['name']))
        else:
            into.setdefault(port['name'], []).append((link, items))
    inputs, given = [], (card.get('settings') or {}).get('fields')
    given = given if isinstance(given, dict) else {}
    hidden = host.unseen(node['inputs'], {port['name']: field(port, given.get(port['name'])) for port in node['inputs'] if port['type'] not in MEDIA + host.PICKS})
    for port in node['inputs']:
        name, rows = port['name'], into.get(port['name'], [])
        if (plugin_edit.painted(port) or port['type'] == 'range') and not rows:      # chosen on the video, kept on the card
            try:
                chosen = plugin_edit.read(port, given.get(name))
            except ValueError:
                chosen = None
            if chosen is not None and shown_elsewhere(given[name], into.get(port.get('of') or plugin_edit.edited(node.get('kind'), node['inputs']), []), document['cards']):
                chosen = None
            if chosen is not None:
                inputs.append(dict(name=name, value=chosen))
            elif not port.get('optional') and not port.get('find') and not (agent and plugin_finds.findable(node, port)):
                problems.append(dict(code='missing_input', port=name))
            continue
        if port['type'] not in MEDIA and not rows:
            value = field(port, given.get(name))
            if port['type'] == 'file' and not value and name not in hidden:
                problems.append(dict(code='missing_input', port=name))
            else:
                inputs.append(dict(name=name, value=value))
            continue
        many, items = port.get('many'), []
        for link, found in rows:
            if not found:
                problems.append(dict(code='nothing_yet', link=link['id'], use=link['use'], port=name))
            elif many:
                items.extend(found)
            else:
                items.append(one(found, is_many(link, document['cards'], bring.nodes)))
        if len(items) > (many['max'] if many else 1):
            problems.append(dict(code='port_full', port=name, max=many['max'] if many else 1))
        elif items:
            inputs.append(dict(name=name, items=items))
        if len(items) < (many.get('min', 1) if many else 0 if port.get('optional') else 1) and all(found for _, found in rows):
            problems.append(dict(code='missing_input', port=name))
    # What it is made from: the first picture or video linked, and that card's title, for the library.
    first = next(((link, item) for rows in into.values() for link, found in rows for item in found if isinstance(item, str) and item.startswith(('work:', 'image:'))), None)
    title = first and (document['cards'][first[0]['from']['card']].get('title') or '').strip()
    return dict(kind='plugin_node', plugin=node['plugin'], node=node['name'], inputs=inputs, **(dict(agent=True) if agent else {}), **(dict(source=first[1]) if first else {}),
                **(dict(title=title) if title else {})), problems


# An assistant's run ----------------------------------------------------------------------------------------------
def assistant_may_run(plugin):
    """Whether an assistant may run this plugin's cards, which plugin_host says; no while it does not say."""
    from . import plugin_host
    asked = getattr(plugin_host, 'assistant_may_run', None)
    return asked is not None and asked(plugin) is True


def version_of(plugin):
    """The version of the plugin that is loaded, or None: what an author wrote instead of a version is not passed on."""
    from . import plugin_host
    loaded = plugin_host._loaded.get(plugin)
    version = loaded.manifest.get('version') if loaded is not None else None
    return version if isinstance(version, str) and VERSION.fullmatch(version) else None


class Asked:
    """The plugin cards of one run an assistant makes for `sentence`, something the person said on this computer: which of
    them may run, and how often. What ran for the sentence before is read from the tasks, each keeping what it was asked
    for in its metadata ({turn, same, version}), so it is known after a restart too. A run holds Runner.asked_lock from
    reading them until its own are among them."""

    def __init__(self, sentence, canvas, jobs):
        self.sentence, self.canvas, self.made_from = sentence, canvas, {}
        kept = [(row.get('spec') or {}).get('metadata') for row in (jobs.list(limit=None) if jobs is not None else ()) if row.get('kind') == 'plugin_node']
        ran = [row['asked'].get('same') for row in kept if isinstance(row, dict) and isinstance(row.get('asked'), dict) and row['asked'].get('turn') == sentence]
        self.total, self.same = len(ran), Counter(ran)

    def refuses(self, node):
        """Why this card is left out, or None. An assistant never starts a download: the person hears how large it is and
        starts it on the card, where the licence of the model is shown too."""
        if not assistant_may_run(node['plugin']):
            return 'plugin_not_used'
        return 'plugin_model_missing' if would_fetch(node.get('models')) else None

    def takes(self, name, card, request, node):
        """Count `request` (`name` in the batch) in and write down what it is for; 'plugin_run_limit' when it is one too many.
        What an earlier card of the batch makes is the same when that card is made from the same."""
        what = {k: v for k, v in request.items() if k not in ('ref', 'metadata')} if node is None else [
            self.canvas, card, node['plugin'], node['name'], request['inputs']]
        text = json.dumps(what, sort_keys=True, default=str)
        for other, digest in self.made_from.items():
            text = text.replace('"@%s"' % other, '"=%s"' % digest)
        same = hashlib.sha256(text.encode()).hexdigest()[:32]
        if node is not None:
            if self.total >= SENTENCE_RUNS or self.same[same] >= SAME_RUNS:
                return 'plugin_run_limit'
            self.total += 1
            self.same[same] += 1
            request['metadata'] = dict(asked=dict(turn=self.sentence, same=same, version=version_of(node['plugin'])))
        self.made_from[name] = same
        return None


def files_of(request, node):
    """[(input, its file, plugin_node_queue.file_mark)] of the files chosen on a node's card."""
    from .plugin_node_queue import file_mark
    files = {port['name'] for port in node['inputs'] if port['type'] == 'file'}
    return [(row['name'], row['value'], file_mark(row['value'])) for row in request['inputs'] if row['name'] in files and row.get('value')]


class Here:
    """The plugin cards of a run the person asked for on this computer, in the place of Asked: all run, and the task keeps which
    files it had, for Away."""

    @staticmethod
    def refuses(node):
        return None

    @staticmethod
    def takes(name, card, request, node):
        marks = {name: mark for name, _, mark in files_of(request, node) if mark} if node is not None else None
        if marks:
            request['metadata'] = dict(files=marks)
        return None


class Away:
    """The plugin cards of a run asked for from another device on the network, in the place of Asked: only what the person has run on
    this computer as it is now (plugin_host.another_device_may_run), with its models here and with the files chosen here."""

    def __init__(self, jobs):
        self.jobs, self.known = jobs, None

    @staticmethod
    def refuses(node):
        return away_refuses(node['plugin'], node['name'])

    def takes(self, name, card, request, node):
        if node is None:
            return None
        files = files_of(request, node)
        if any((node['plugin'], node['name'], *one) not in self.chosen_here() for one in files):
            return 'plugin_use_here_first'
        # Asked again as it starts (agent/plugin_jobs.start, plugin_node_queue).
        request['metadata'] = dict(away=True, files={name: mark for name, _, mark in files})
        return None

    def chosen_here(self):
        """{(plugin, node, input, file, its mark)} of the runs asked for on this computer: a card's settings say nothing of who chose
        its file, and another device can put another file under the same name."""
        if self.known is None:
            specs = [row.get('spec') or {} for row in (self.jobs.list(limit=None) if self.jobs is not None else ()) if row.get('kind') == 'plugin_node']
            kept = [(spec, spec.get('metadata') or {}) for spec in specs]
            self.known = {(spec.get('plugin'), spec.get('node'), one.get('name'), one['value'], meta['files'][one['name']]) for spec, meta in kept
                          if isinstance(meta.get('files'), dict) and not meta.get('away') and not meta.get('asked')
                          for one in spec.get('inputs') or () if isinstance(one.get('value'), str) and one.get('name') in meta['files']}
        return self.known


def away_refuses(plugin, name):
    """Why another device may not run this node now, or None."""
    from . import plugin_host, plugin_models
    why = plugin_host.another_device_may_run(plugin, name)
    if why is None:
        loaded = plugin_host._loaded.get(plugin)
        needs = (plugin_models.about(loaded.api.models, name) if loaded is not None else None) or plugin_models.own_about(plugin, name)
        if needs and needs.get('missing_bytes'):
            return 'plugin_model_here_first'
    return why


def told(requests, skipped=()):
    """What the answer of an assistant's run says of plugins, in FreeVideo's words alone: {plugins: [{plugin, version, cards}]} of
    the requests an assistant asked for, and {next}: what to do when a card was over the limit, or its plugin is not one to run."""
    ran = {}
    for request in requests:
        metadata = request.get('metadata') or {}
        if request.get('kind') == 'plugin_node' and isinstance(metadata.get('asked'), dict):
            ran.setdefault((request['plugin'], metadata['asked'].get('version')), []).append(metadata['canvas']['card'])
    return dict(dict(plugins=[dict(plugin=plugin, version=version, cards=cards) for (plugin, version), cards in ran.items()]) if ran else {},
                **(dict(next=' '.join(said)) if (said := [text for reason, text in (('plugin_run_limit', LIMIT_SAID), ('plugin_not_used', NOT_USED_SAID), ('plugin_model_missing', FETCH_SAID))
                                                          if any(row['reason'] == reason for row in skipped)]) else {}))


LANDS_AS = dict(image='image', video='shot', audio='media', text='text')


# What a run made, written back -----------------------------------------------------------------------------------
def card_name(job, port, index):
    return 'n' + hashlib.sha256(f'{job}/{port}/{index}'.encode()).hexdigest()[:20]


def natural(view, ref):
    """The {width, height} a card of the file `ref` is drawn by; None when not known, or larger than the canvas store keeps."""
    from .canvas_store import NATURAL_MAX
    size = (view(ref) if view else None) or {}
    if not all(type(size.get(side)) is int and 0 < size[side] <= NATURAL_MAX for side in ('width', 'height')):
        return None
    return dict(width=size['width'], height=size['height'])


def _same_shape(card, size):
    """Whether a card is as good as in the shape of `size`: a film is made in sizes of its own, a hair off the frame it was made
    from, and the card stays as it is rather than become two pixels narrower as its film comes (app canvasNodes.tsx sameShape)."""
    was, now = over(card.get('natural')) or CARD_SIZE['w'] / CARD_SIZE['h'], size['width'] / size['height']
    return now != was and abs(now / was - 1) < .03


def tries_of(answer):
    """{tries} of a run whose result was looked at and never was as asked for: the best of so many is kept (plugin_look)."""
    looked = answer.get('looked')
    return dict(tries=looked['takes']) if isinstance(looked, dict) and looked.get('good') is False and type(looked.get('takes')) is int and 1 < looked['takes'] <= 99 else {}


def finished(document, identity, job, at, answer, node, *, view=None):
    """The operations that write a finished run on the canvas: the card's own new version, what each output gave, and the
    cards that came down before given a new version, or new ones beside the node's card. [] when the card is gone; its
    version alone when the card shows a later run already. `answer`: {outputs, main} as Jobs keeps it; view(ref) gives {width, height} of a file, when known."""
    from .canvas_ops import free_place
    from .canvas_objects import next_version
    cards = dict(document['cards'])
    card = cards.get(identity)
    if card is None:
        return []
    held = results(card)
    outputs = {name: on_canvas(value) for name, value in (answer.get('outputs') or {}).items() if value is not None}
    operations = []
    shown = main_output(node) if node else None
    # As it was named when the run was handed over: the plugin may have been updated since, and its output renamed.
    main = outputs.get(answer.get('main') or (shown['name'] if shown else None))
    was = card.get('versions') or []
    if isinstance(main, str):
        versions = [dict(version, ref=main) if version.get('ref') == 'job:' + job else version for version in was]
        change = dict(versions=versions)
    else:   # a GIF, a list or words: no version can hold it, so none is left waiting for it
        versions = [version for version in was if version.get('ref') != 'job:' + job]
        kept = any(version['id'] == card.get('current') for version in versions)
        change = dict(versions=versions, **({} if kept else dict(current=versions[-1]['id'] if versions else None)))
    showing = next((version['ref'] for version in versions if version['id'] == card.get('current')), None)
    size = natural(view, main) if isinstance(main, str) and showing == main else None
    if size and not _same_shape(card, size):   # a tall result makes the card tall, and what comes down stands beside it as it is then
        change['natural'] = size
        cards[identity] = dict(card, natural=size)
    if versions != was:
        operations.append(dict(op='update', id=identity, set=change))
    jobs = running_jobs(card)
    left = [other for other in jobs if other != job]
    left = dict(running=dict(jobs=left)) if left else {}
    if (held.get('ran') or {}).get('at', float('-inf')) >= at:
        # A later run is on the card already: this one is a version of it, with what it gave beside that, and nothing else.
        earlier = earlier_runs(card) if versions == was else kept_runs([*earlier_runs(card), outputs], versions)
        if job in jobs or earlier != earlier_runs(card):
            operations.append(dict(op='results', id=identity, **{name: value for name, value in held.items() if name not in ('running', 'earlier')}, **left,
                                   **(dict(earlier=dict(runs=earlier)) if earlier else {})))
        return operations
    made, before = {}, held.get('outputs', {})
    top = max((other.get('z') or 0 for other in cards.values()), default=0)
    for port in lands(node) if node else ():
        name = port['name']
        standing, told = held.get('made', {}).get(name, []), as_list(before.get(name))
        for index, item in enumerate(as_list(outputs.get(name))):
            if is_file(item):
                continue      # no card holds it: it stays with the node's own card
            words = text_of(item)
            old = cards.get(standing[index]) if index < len(standing) else None
            # Which cards an output came down as is only what the canvas says, and a canvas may be someone else's.
            if old is not None and (old.get('type') != LANDS_AS[port['type']] or old.get('locked') or words is not None and (old.get('text') or '') != (text_of(told[index]) if index < len(told) else None)):
                old = None   # kept as the person has it; what was made now stands beside it
            if old is not None and words is not None:
                change = dict(text=words)
            elif old is not None:
                version = next_version(old)
                change = dict(versions=[*(old.get('versions') or []), dict(id=version, ref=item)], current=version, **(dict(ref=item) if old.get('ref') else {}))
                if size := natural(view, item):
                    change['natural'] = size
            if old is not None:
                operations.append(dict(op='update', id=old['id'], set=change))
                made.setdefault(name, []).append(old['id'])
                continue
            top += 1
            new = dict(id=card_name(job, name, index), z=top, locked=False, current=None, versions=[])
            if words is not None:
                new.update(type='text', text=words)
            else:
                new.update(type=LANDS_AS[port['type']], current='v1', versions=[dict(id='v1', ref=item)])
                if new['type'] == 'media':
                    new['ref'] = item
                if size := natural(view, item):
                    new['natural'] = size
            new['rect'] = free_place(dict(cards=cards), card_size(new), identity)
            cards[new['id']] = new
            operations.append(dict(op='add', card=new))
            made.setdefault(name, []).append(new['id'])
    earlier = kept_runs([*earlier_runs(card), before], versions)
    operations.append(dict(op='results', id=identity, outputs=outputs, made=made, ran=dict(job=job, at=at, **tries_of(answer), **(dict(unasked=True) if answer.get('unasked') is True else {})), **left, **(dict(earlier=dict(runs=earlier)) if earlier else {})))
    return operations
