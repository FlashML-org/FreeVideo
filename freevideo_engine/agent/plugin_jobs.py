"""A plugin's node as a task of the queue, for a canvas that runs several cards one after another.

The plugin queue (plugin_node_queue) stays the only place a node runs, with its own turn on the graphics card. A task here
waits for the cards before it, hands the node over, and keeps what it made for the cards after it, with no page open.

A request (one row of a batch the canvas sends; Jobs.submit_request(..., nodes=True)):

    {kind: 'plugin_node', ref, plugin, node, inputs: [entry...], source, title, label, project, metadata, after}
    entry: {name, value}   a setting
           {name, items}   what is linked to a media or text input, in order: a reference (work:, image:, input:), the
                           words of a text card as {text}, or {from_job, port, index}: what an earlier task makes (port: a
                           node's output, its main one when left out; index: one of a list, from 0)

Inputs are a list, not an object: an author may call an input anything, "edit" or "after" too, and those names mean
something in a request. A video or picture of the same batch takes a node's output the same way, {from_job, port, index,
frame} in its media or images, and its prompt from one that writes words, {from_job, port} (prepare, fill).

The public interface does not take this kind: which node runs, and on what, is the canvas's to say.

A task's result is {outputs: {port: a reference, a list of them, {text} or {file}}}, as the canvas stores it, main (the port its
card shows, or None), and {files: {port: name}} for what no reference names. A failure is {code, message} and what of TOLD is known.
"""
import hashlib
import json
import re
import uuid
from pathlib import Path

from . import schema, spec as specs
from .. import plugin_edit
from ..canvas_words import with_shared

KIND = 'plugin_node'
REFERENCE = re.compile(r'(?:work|image|input):(?!/)[^\\:\x00-\x1f]{1,290}')
PENDING = 'freevideo/agent/pending/'      # stands for a file an earlier task has yet to make
SUFFIX = dict(image='.png', mask='.png', video='.mp4', audio='.wav')
FIELDS = {'kind', 'plugin', 'node', 'inputs', 'source', 'title', 'label', 'project', 'metadata', 'after', 'agent'}
ROW_KIND = dict(generate='video', assemble='video', image='image')
TAKES = dict(image=('image', 'mask'), mask=('mask', 'image'), video=('video',), audio=('audio', 'video'), text=('text',))
RETRY = ('interrupted', 'host_failed', 'out_of_memory', 'ram_pressure', 'no_space', 'download_failed', 'packages_offline')
MESSAGES = {
    'interrupted': 'FreeVideo stopped while this step ran. Run it again.',
    'cancelled': 'Cancelled',
    'dependency_failed': 'The step before this one did not finish.',
    'missing_upstream': 'The step before this one made nothing for this input.',
    'plugin_off': 'The plugin is turned off.',
    'plugin_paused': 'The plugin is paused for now and cannot run.',
    'plugin_withdrawn': 'The plugin was withdrawn and cannot run.',
    'plugin_not_used': 'The plugin asks for more than when the person last used it, so an assistant may not run it. Run the card on the canvas.',
    'plugin_model_missing': 'The model this card needs is not on this computer, and an assistant may not download it. Tell the person how large it is; the card downloads it when they run it on the canvas.',
    'plugin_packages': 'The plugin has packages to install before its first run, which an assistant may not start. Run the card on the canvas.',
    'plugin_gone': 'The plugin is not installed.',
    'plugin_here_only': 'This plugin only runs on the computer FreeVideo runs on.',
    'plugin_use_here_first': 'Another device can run this plugin once it has run on the computer FreeVideo runs on, as it is now.',
    'plugin_model_here_first': 'The model of this plugin is downloaded on the computer FreeVideo runs on first.',
    'not_found': 'The plugin no longer has this node.',
    'host_failed': 'FreeVideo could not run the plugin.',
    'plugin_failed': 'The plugin stopped with an error.',
    'out_of_memory': 'The graphics card has too little free memory for this step.',
    'ram_pressure': 'The computer has too little free memory for this step.',
    'no_space': 'The disk has no room for what this step needs.',
    'packages_offline': 'What the plugin needs could not be downloaded: there is no connection.',
    'download_failed': 'The model this step needs could not be downloaded.',
    'not_here': 'The model this step needs does not run on this computer.',
    'plugin_refused': 'The plugin cannot use what it was given.',
    'bad_value': 'An input or setting cannot be used (a file that is no longer there, a value outside what it takes), or the node gave back something it did not declare.',
    'stopped': 'The step was stopped.',
    'missing_input': 'An input this node needs is empty, or has fewer files than it needs.',
    'no_area': 'Nothing was chosen on the video, or nothing was found where it was chosen.',
    'find_none': 'What to change was not found in the video. Mark it on the card.',
    'find_several': 'The video shows several things that fit. Mark the one to change on the card.',
    'find_unanswered': 'What to change could not be looked for. Mark it on the card, or run it again.',
    'find_no_model': 'The prompt model, which looks for what to change, is not on this computer. Mark it on the card.',
    'agent_off': 'No agent is connected. Connect one, or mark what to change on the card.',
    'agent_away': 'The agent did not take the question.',
    'agent_busy': 'The agent is at work on something else.',
    'agent_late': 'The agent did not answer in time.',
    'agent_declined': 'The agent could not do this.',
    'wrong_kind': 'An input was given a file of another kind than it takes.',
    'not_media': 'A file this node was given cannot be read as a picture, a video or a sound.',
    'no_sound': 'The video this node was given has no sound.',
    'mask_size': 'The mask and its picture differ in size.',
    'too_many': 'The node was given more files than it takes.',
    'too_many_pixels': 'A picture this node was given is too large.',
}


# What goes with an error's code. limit: how many (files, pixels of one); needed, free: bytes (no_space);
# mask, image: the sizes that do not agree, [width, height] each (mask_size). said, said_next: what the node itself says is wrong and
# what to do about it, in the languages it gives, and by: which plugin (plugin_refused; plugin_refuse). agent: what the person's own
# agent is called, agent_said: why it could not do what it was asked, as it said it. at, boxes: where each of several things is that
# the words may mean, and when in the video, in seconds (find_several).
TOLD = ('port', 'index', 'limit', 'needed', 'free', 'mask', 'image', 'said', 'said_next', 'by', 'agent', 'agent_said', 'at', 'boxes')


def is_reference(value):
    return isinstance(value, str) and bool(REFERENCE.fullmatch(value)) and '..' not in value.split(':', 1)[1].split('/')


def queue():
    from .. import plugin_node_queue
    return plugin_node_queue.QUEUE


def _most(port):
    """How many an input takes."""
    return port['many'].get('max', 1) if isinstance(port.get('many'), dict) else 1


def _ports(plugin, node):
    """The node's (inputs, outputs) by name, or None when no such node runs now."""
    from .. import plugin_host
    try:
        found = queue()._node(plugin_host.plugin_id(plugin), node)
    except (LookupError, ValueError):
        return None
    return None if found is None else tuple({port['name']: port for port in found[side]} for side in ('inputs', 'outputs'))


def main(outputs):
    """The name of the output a node's card shows, by the canvas's own rule (canvas_nodes.main_output); None: it has none."""
    from ..canvas_nodes import main_output
    found = main_output(dict(outputs=list(outputs.values())))
    return found and found['name']


def _node_row(identity, rows, jobs):
    """The request of the plugin node an earlier task (a "@name" of the batch, or a task's id) is, or None."""
    row = (rows.get(identity[1:]) if identity.startswith('@') else (jobs.get(identity) or {}).get('spec')) if isinstance(identity, str) else None
    return row if isinstance(row, dict) and row.get('kind') == KIND else None


def _named(item, rows, jobs):
    """`item` with the port it takes from a plugin node written out."""
    row = _node_row(item.get('from_job'), rows, jobs) if isinstance(item, dict) and item.get('port') is None else None
    ports = row and _ports(row.get('plugin'), row.get('node'))
    return dict(item, port=main(ports[1])) if ports else item


def _makes(identity, port, rows, jobs):
    """What an earlier task gives: 'image', 'mask', 'video', 'audio', 'text', or None."""
    row = (rows.get(identity[1:]) if identity.startswith('@') else (jobs.get(identity) or {}).get('spec')) if isinstance(identity, str) else None
    if not isinstance(row, dict):
        return None
    if row.get('kind') != KIND:
        return ROW_KIND.get(row.get('kind', 'generate')) if port is None else None
    ports = _ports(row.get('plugin'), row.get('node'))
    made = ports and isinstance(port, str) and ports[1].get(port)
    return made['type'] if made and made['type'] in TAKES else None


# Submitting ------------------------------------------------------------------------------------------------------

def prepare(inputs, jobs):
    """(rows, nodes): the batch with every {from_job, port} of a video's or picture's own media put as a file still to
    come, and for each row the {file: {from_job, port, index, frame}} those stand for. SpecError names what does not fit."""
    rows, nodes, problems, names = [], [], [], {}
    for at, raw in enumerate(inputs):
        path, awaited = '/jobs/%d' % at, {}
        if isinstance(raw, dict) and raw.get('kind') == KIND:
            if isinstance(raw.get('inputs'), list):
                raw = dict(raw, inputs=[dict(entry, items=[_named(item, names, jobs) for item in entry['items']])
                                        if isinstance(entry, dict) and isinstance(entry.get('items'), list) else entry for entry in raw['inputs']])
            problems += _problems(raw, path, names, jobs)
        elif isinstance(raw, dict):
            def one(item, where, still):
                item = _named(item, names, jobs)
                if not isinstance(item, dict) or item.get('port') is None:
                    return item
                made = _makes(item.get('from_job'), item['port'], names, jobs)
                index, frame = item.get('index'), item.get('frame')
                if made not in SUFFIX or index is not None and (type(index) is not int or index < 0) \
                        or still and not (made in ('image', 'mask') and frame is None or made == 'video' and frame is not None):
                    problems.append(schema.diagnostic(where, "an earlier node's output of this kind", item.get('port')))
                    return item
                name = PENDING + uuid.uuid4().hex + ('.png' if frame is not None else SUFFIX[made])
                awaited[name] = {k: item[k] for k in ('from_job', 'port', 'index', 'frame') if item.get(k) is not None}
                return dict({k: v for k, v in item.items() if k not in awaited[name] and k != 'index'}, file=name)
            raw = dict(raw)
            words = _named(raw.get('prompt'), names, jobs)
            if isinstance(words, dict) and words.get('port') is not None:
                then = words.get('then', '')     # the user's own words that go after it
                if set(words) - {'from_job', 'port', 'then'} or not isinstance(then, str) or _makes(words.get('from_job'), words['port'], names, jobs) != 'text':
                    problems.append(schema.diagnostic(path + '/prompt', "an earlier node's words", words.get('port')))
                else:
                    raw['prompt'] = '\n'.join(filter(None, ('Words still to come', then)))      # for the checks below; submit_request keeps where they come from
                    awaited['prompt'] = words
            media = raw.get('media')
            if isinstance(media, dict):
                raw['media'] = {role: ([one(item, '%s/media/%s/%d' % (path, role, i), role == 'middle') for i, item in enumerate(value)]
                                       if isinstance(value, list) else one(value, '%s/media/%s' % (path, role), True))
                                for role, value in media.items()}
            if raw.get('kind') == 'image' and isinstance(raw.get('images'), list):
                raw['images'] = [one(item, '%s/images/%d' % (path, i), True) for i, item in enumerate(raw['images'])]
        if isinstance(raw, dict) and isinstance(raw.get('ref'), str):
            names[raw['ref']] = raw
        rows.append(raw)
        nodes.append(awaited)
    if problems:
        raise specs.SpecError(problems)
    return rows, nodes


def validate(value, rows, nodes):
    """The checks submit_request makes of a public batch, for one with nodes in it (`rows` and `nodes` of prepare)."""
    problems = [] if isinstance(value, dict) and set(value) <= {'jobs', 'ref'} and 1 <= len(rows) <= schema.MAX_BATCH else [
        schema.diagnostic('/jobs', '1 to %d jobs' % schema.MAX_BATCH, len(rows))]
    for at, row in enumerate(rows):
        if not (isinstance(row, dict) and row.get('kind') == KIND):
            problems += schema.issues(schema.job_schema.shared(local=True, refs=True, batch=True), row, '/jobs/%d' % at)
        elif row.get('ref') is not None:
            problems += schema.issues(schema.REF, row['ref'], '/jobs/%d/ref' % at)
    if problems:
        raise specs.SpecError(problems)
    schema.preflight_submission(dict(jobs=[dict(row, awaited=list(awaited.values())) for row, awaited in zip(rows, nodes)]))


def _problems(raw, path, names, jobs):
    found, bad = [], lambda where, allowed, got=None: found.append(schema.diagnostic(path + where, allowed, got))
    for field in sorted(set(raw) - FIELDS - {'ref'}):
        bad('/' + field, 'absent')
    for field in ('title', 'label', 'project'):
        if raw.get(field) is not None and not isinstance(raw[field], str):
            bad('/' + field, 'text', raw[field])
    if raw.get('source') is not None and not (is_reference(raw['source']) and not raw['source'].startswith('input:')):
        bad('/source', 'a work: or image: reference', raw['source'])
    if raw.get('agent') not in (None, True):
        bad('/agent', 'true or absent', raw['agent'])
    if not isinstance(raw.get('metadata') or {}, dict):
        bad('/metadata', 'an object')
    after = raw.get('after') or []
    if not isinstance(after, list) or not all(isinstance(one, str) for one in after):
        bad('/after', 'a list of jobs')
    ports = _ports(raw.get('plugin'), raw.get('node'))
    if ports is None:
        bad('/node', 'a node of a plugin that is on')
        return found
    given, inputs = set(), raw.get('inputs')
    for at, entry in enumerate(inputs if isinstance(inputs, list) else [None]):
        where = '/inputs/%d' % at
        port = ports[0].get(entry.get('name')) if isinstance(entry, dict) and isinstance(entry.get('name'), str) else None
        if port is None or port['name'] in given or ('value' in entry) == ('items' in entry) or set(entry) - {'name', 'value', 'items'}:
            bad(where, "one of the node's inputs, once, with value or items")
            continue
        given.add(port['name'])
        if 'value' in entry:
            if plugin_edit.painted(port) or port['type'] in plugin_edit.PICKS:
                try:
                    plugin_edit.read(port, entry['value'])
                except ValueError:
                    bad(where + '/value', 'what was chosen on the video')
            elif not (entry['value'] is None or type(entry['value']) in (str, int, float, bool)):
                bad(where + '/value', 'a plain value')
            continue
        items = entry['items']
        if not isinstance(items, list) or not 1 <= len(items) <= _most(port):
            bad(where + '/items', '1 to %d items' % _most(port))
            continue
        for place, item in enumerate(items):
            spot = '%s/items/%d' % (where, place)
            if isinstance(item, str):
                if not is_reference(item) or port['type'] == 'text':
                    bad(spot, 'a work:, image: or input: reference; words are {text}', item)
                continue
            if isinstance(item, dict) and set(item) == {'text'}:
                if port['type'] != 'text' or not isinstance(item['text'], str):
                    bad(spot, 'words, for a text input')
                continue
            index = item.get('index') if isinstance(item, dict) else None
            made = (_makes(item['from_job'], item.get('port'), names, jobs) if isinstance(item, dict) and isinstance(item.get('from_job'), str)
                    and not set(item) - {'from_job', 'port', 'index'} and (index is None or type(index) is int and index >= 0) else None)
            if made is None or made not in (('video',) if plugin_edit.painted(port) else TAKES.get(port['type'], ())):
                bad(spot, 'something of this kind an earlier job makes')
    for name, port in ports[0].items():
        if name not in given and port['type'] in SUFFIX and not port.get('optional') and (port.get('many') or {}).get('min', 1) > 0:
            bad('/inputs', 'the input ' + name)
    return found


def normalize(item):
    """The spec a task keeps: the request as sent, and the tasks it waits for."""
    result = {k: v for k, v in item.items() if k in FIELDS and v is not None}
    result['depends_on'] = specs.dependencies(result)
    return result


def awaiting(spec, awaited):
    """`spec`, a normalized video or picture, with what it waits for: `awaited` of prepare, the names put as ids."""
    spec['awaited'] = {name: item for name, item in awaited.items() if name != 'prompt'}
    if 'prompt' in awaited:
        spec['prompt'] = awaited['prompt']
    spec['depends_on'] = specs.dependencies(spec)


def waits(spec):
    """Whether a video or picture has something to be filled in before it starts."""
    return 'awaited' in spec


def checkable(spec):
    """`spec` without the files still to come, for the checks that look at the files a request names."""
    if not spec.get('awaited'):
        return spec
    gone = lambda value: value in spec['awaited'] if isinstance(value, str) else isinstance(value, dict) and value.get('file') in spec['awaited']

    def rest(value):
        if isinstance(value, dict):
            return {k: rest(v) for k, v in value.items() if not gone(v)}
        return [rest(v) for v in value if not gone(v)] if isinstance(value, list) else value
    return dict(spec, media=rest(spec.get('media') or {}))


# Running ---------------------------------------------------------------------------------------------------------

def _failed(code, **more):
    from .jobs import JobError
    return JobError(code, MESSAGES.get(code, 'The step could not run: ' + code), **more)


def made(jobs, item):
    """What an earlier task made for `item` ({from_job, port, index}): a list of references, or one {text}."""
    row = jobs.jobs.get(item['from_job']) or {}
    result = row.get('result') if row.get('status') == 'succeeded' else None
    result = result if isinstance(result, dict) else {}
    if row.get('kind') == KIND:
        value = (result.get('outputs') or {}).get(item.get('port'))
        if isinstance(value, dict) and 'file' in value:      # a GIF: to look at, nothing takes it
            value = None
    elif row.get('kind') == 'image':
        file = result.get('file')
        value = None if not isinstance(file, str) else 'image:' + file[16:] if file.startswith('freevideo-image/') else 'input:' + file
    else:
        from .jobs import JobError, library_id
        try:
            value = 'work:' + library_id(result['video']['file'])
        except (JobError, KeyError, TypeError):
            value = None
    values = value if isinstance(value, list) else [] if value is None else [value]
    if item.get('index') is not None:
        values = values[item['index']:item['index'] + 1]
    if not values:
        raise _failed('missing_upstream')
    return values


def values(jobs, spec):
    """{input: value} as the plugin queue takes them, what earlier tasks made put in place."""
    ports = _ports(spec['plugin'], spec['node'])
    if ports is None:
        from .. import plugin_host
        raise _failed(plugin_host.why_not(spec['plugin']) or 'not_found')
    found = {}
    for entry in spec.get('inputs') or ():
        if 'value' in entry:
            found[entry['name']] = entry['value']
            continue
        port, items = ports[0].get(entry['name'], {}), []
        for index, item in enumerate(entry['items']):
            try:
                items += made(jobs, item) if isinstance(item, dict) and 'from_job' in item else [item]
            except Exception as error:
                if hasattr(error, 'details'):
                    error.details.update(port=entry['name'], index=index)
                raise
        items = [item['text'] if isinstance(item, dict) else item for item in items]
        if len(items) > _most(port):      # an earlier node's list, put in whole, may be longer than what was linked
            raise _failed('too_many', port=entry['name'], limit=_most(port))
        found[entry['name']] = items if port.get('many') else items[0]
    return found


def room():
    from .. import plugin_node_queue
    return len(queue().pending) < plugin_node_queue.WAITING


def on_card(row=None):
    """Whether a node takes the graphics card, as FreeVideo's own pictures and prompts do, and so waits for its turn and holds
    back what comes after it; not while it only fetches its model. No row: whether any run of the plugin queue is on it,
    those a page started by itself too."""
    from .. import plugin_host
    if row is None:
        return queue().on_card()
    if row['kind'] != KIND or (row.get('_plugin') or {}).get('stage') in ('model', 'packages'):
        return False
    try:
        node = queue()._node(plugin_host.plugin_id(row['spec']['plugin']), row['spec']['node'])
    except (LookupError, ValueError):
        node = None
    return bool(node and node['gpu'])      # one that cannot run says why when it starts


def holding(row):
    """{run, plugin, node} of the plugin run that has the card a waiting task waits for, else None: the page can then say
    which plugin it is and stop it (POST /freevideo/plugins/jobs/<run>/stop)."""
    found = queue().holder()
    return None if found is None or found['run'] == row.get('plugin_run') else found


def named(plugin):
    """{plugin, name}: a plugin as the page says it."""
    from .. import plugin_host
    loaded = plugin_host._loaded.get(plugin)
    return dict(plugin=plugin, name=(getattr(loaded, 'manifest', None) or {}).get('name') or plugin)


def preparing(row):
    """Whether a node's packages are being installed, before it takes the card."""
    return row['kind'] == KIND and row['status'] == 'running' and (row.get('_plugin') or {}).get('stage') == 'packages'


def asking(row):
    """{agent: {name, state, about}} while the person's own agent is asked for a node, {found: what was found on its video} and {take, takes: which
    attempt it is from the second on, of how many at most}; each only where there is one. {finding: True}: FreeVideo itself looks for the place."""
    state = (row.get('_plugin') or {}) if row.get('status') in ('queued', 'running') else {}
    agent = dict(agent=dict(state['agent'], about=state.get('stage') or 'words')) if state.get('agent') else dict(finding=True) if state.get('stage') == 'find' else {}
    return dict(agent, **{key: state[key] for key in ('found', 'take', 'takes') if state.get(key)})


def quiet(row):
    """{quiet: minutes} of a node at work that has not said for long how far it is, else {}."""
    state = row.get('_plugin') or {} if row['kind'] == KIND and row['status'] == 'running' else {}
    return dict(quiet=state['quiet']) if state.get('quiet') else {}


def plugin_id_of(row):
    from .. import plugin_host
    return plugin_host.plugin_id(row['spec']['plugin'])


def another(jobs, row, given):
    """{plugin_same, plugin_again} for a node that has another way of the same thing, else {}. A card asked again with nothing
    changed is meant as another try: one more than the last time the same was made."""
    from .. import plugin_host, plugin_node_queue
    spec, loaded = row['spec'], plugin_host._loaded.get(plugin_id_of(row))
    if not ((loaded.api.nodes.get(spec['node']) if loaded else None) or {}).get('again'):
        return {}
    same = hashlib.sha256(json.dumps([plugin_id_of(row), spec['node'], spec.get('source'), given], sort_keys=True).encode()).hexdigest()
    with jobs.lock:
        made = [one.get('plugin_again', 0) for one in jobs.jobs.values() if one is not row and one.get('plugin_same') == same and one['status'] == 'succeeded']
    return dict(plugin_same=same, plugin_again=(max(made) + 1) % (plugin_node_queue.AGAIN + 1) if made else 0)


def _asking(spec):
    """The card a run is for, as the person's agent is told of it (agent_ask)."""
    place = (spec.get('metadata') or {}).get('canvas') or {}
    return dict(canvas=place.get('canvas'), id=place.get('card'), title=spec.get('label') or spec.get('title'))


def start(jobs, row):
    """Hand the node to the plugin queue. The row is saved as handed over first: one a restart finds so is not run again."""
    from .. import canvas_nodes, plugin_node_queue
    spec = row['spec']
    if (spec.get('metadata') or {}).get('asked') and not canvas_nodes.assistant_may_run(spec['plugin']):
        # Asked for by an assistant, and while it waited the plugin was updated to ask for more, or taken out of use.
        from .. import plugin_host
        raise _failed(plugin_host.why_not(spec['plugin']) or 'plugin_not_used')
    metadata = spec.get('metadata') or {}
    if metadata.get('away'):
        # Asked for on another device, and while it waited the plugin was updated, taken out of use, or its model deleted.
        why = canvas_nodes.away_refuses(plugin_id_of(row), spec['node'])
        if why:
            raise _failed(why)
    given = values(jobs, spec)
    other = another(jobs, row, given)
    outputs = (_ports(spec['plugin'], spec['node']) or ({}, {}))[1]
    # What its outputs are is kept with the row: when it ends the plugin may be off, changed or gone, with nothing to ask.
    jobs.touch(row, status='queued', queued_at=jobs.clock(),
               plugin_makes=dict(main=main(outputs), types={name: port['type'] for name, port in outputs.items()}), **other)
    try:
        run = queue().submit(spec['plugin'], spec['node'], given, spec.get('source'), title=spec.get('title'), canvas=True,
                             person=not metadata.get('asked') and not metadata.get('away'), fetch=not metadata.get('asked') and not metadata.get('away'),
                             away=metadata.get('files') or {} if metadata.get('away') else None, **({'again': other['plugin_again']} if other else {}),
                             **(dict(agent=_asking(spec)) if spec.get('agent') else {}))
    except plugin_node_queue.Busy:
        jobs.touch(row, status='waiting', queued_at=None)      # another took the last place: its turn comes again
        return
    except plugin_node_queue.Off as error:
        raise _failed(str(error.args[0])) from None
    except LookupError:
        raise _failed('not_found') from None
    except ValueError as error:
        code = str(error.args[0]) if error.args and re.fullmatch(r'[a-z_]{3,40}', str(error.args[0])) else 'bad_value'
        raise _failed(code, **{k: getattr(error, k) for k in TOLD if getattr(error, k, None) is not None}) from None
    with jobs.lock:
        jobs.touch(row, plugin_run=run)
        stopped = row.get('_cancel') or row.get('cancel_requested')
    if stopped:
        queue().stop(run)


def stop(row):
    if row.get('plugin_run'):
        try:
            queue().stop(row['plugin_run'])
        except LookupError:
            pass


def poll(jobs, row):
    """Follow the node in the plugin queue. That queue keeps what it answered across a restart: a node that finished
    while this process was stopping is read here, one that was cut short is answered interrupted."""
    try:
        state = queue().get(row.get('plugin_run'))
    except LookupError:
        state = dict(state='failed', error='interrupted')
    if state['state'] in ('queued', 'running'):
        row['_plugin'] = state
        if state['state'] == 'running' and row['status'] == 'queued':
            jobs.touch(row, status='running', started_at=jobs.clock())
    elif state['state'] == 'done':
        jobs.finish(row, 'succeeded', result=dict(result(row.get('plugin_makes') or {}, state.get('outputs')),
                                                **{name: state[name] for name in ('looked', 'unasked') if state.get(name)}))
    elif state['state'] == 'stopped' or state.get('error') == 'interrupted' and row.get('cancel_requested'):
        jobs.finish(row, 'cancelled', error=dict(code='cancelled'))
    else:
        by = dict(by=row['spec']['plugin']) if state.get('said') else {}
        jobs.finish(row, 'failed', error=dict({k: state[k] for k in TOLD if state.get(k) is not None}, **by,
                                             code=state.get('error') or 'plugin_failed'))


def _words(value):
    """A text output as the canvas keeps it, {text}. A plugin may give a sentence in several languages, {en, zh, ...,
    values: {name: what stands in its {name}}}: the English one, filled in, is the text (else the first), and the sentence as
    it was given is in `said`, for the page to say it in its own language. One the canvas would not keep is not filled in."""
    from ..canvas_store import is_sentence, RESULT_TEXT
    if not isinstance(value, dict):
        return dict(text=(str(value).lower() if isinstance(value, bool) else str(value))[:RESULT_TEXT])
    kept = is_sentence(value)
    values = value.get('values', {}) if kept else {}
    said = [one for one in (value.get('en'), *(one for name, one in value.items() if name != 'values')) if isinstance(one, str) and one.strip()]
    text = re.sub(r'\{(\w+)\}', lambda name: str(values.get(name[1], name[0])), said[0]) if said else ''
    return dict(text=text[:RESULT_TEXT], **(dict(said=value) if said and kept else {}))


def result(makes, outputs):
    """The plugin queue's {port: value} as the canvas stores it. `makes`: {main, types}, kept when the node was handed over.
    Words go in {text}: a caption may well begin "image: ". A file no card can take (a GIF) goes in {file}, its path in the
    output folder: to look at and save, never a reference."""
    types, found, files = makes.get('types') or {}, {}, {}
    for port, value in (outputs or {}).items():
        if value is None:
            continue
        if types.get(port) not in SUFFIX and types.get(port) != 'file':
            found[port] = _words(value)
            continue
        from ..canvas_store import is_kept_file
        path = value[5:] if isinstance(value, str) and value.startswith('file:') else None
        if path is not None and is_kept_file(path):
            found[port] = dict(file=path)
            continue
        many = [one[:6] + one[22:] if isinstance(one, str) and one.startswith('image:freevideo-image/') else one
                for one in (value if isinstance(value, list) else [value])]
        if many and all(map(is_reference, many)):
            found[port] = many if isinstance(value, list) else many[0]
        else:
            files[port] = [Path(str(one)).name for one in many] if isinstance(value, list) else Path(str(value)).name
    return dict(outputs=found, main=makes.get('main'), **({'files': files} if files else {}))


def progress(row):
    state = row.get('_plugin') or {}
    take = dict(take=state['take'], takes=state['takes']) if state.get('take') else {}      # from the second one on: which, of how many at most
    if state.get('stage') in ('find', 'words', 'look') and state.get('agent'):       # without the card, the agent is asked
        return dict(phase='agent', agent=dict(state['agent'], about=state['stage']), **take)
    if state.get('state') != 'running':
        return dict(phase='queued', **({'queue_position': state['position']} if state.get('position') else {}))
    return dict(phase=state['stage'] if state.get('stage') in ('model', 'packages') else 'running',
                **({'fraction': state['progress']} if state.get('progress') is not None else {}), **take)


def failure(error, request):
    """What a failed node's row says. The page words the code; TOLD tells it where, how many, and how much room is missing."""
    code = error.get('code') or 'plugin_failed'
    # Its author's words stay in `said`, with whose they are, apart from ours: a message goes into reports, and an assistant reads
    # it as FreeVideo's (canvas_words sets the author's apart for it).
    return dict({k: error[k] for k in TOLD if error.get(k) is not None}, code=code,
                message=MESSAGES.get(code, 'The step could not run: ' + code), retryable=code in RETRY, request_id=request, details=[])


def fill(jobs, row):
    """Before a video or picture starts: the files it waited for, taken from the nodes that made them, in the row's own
    folder. From here on it is a request like any other."""
    from .. import plugin_node_queue
    from .jobs import JobError
    spec, files = row['spec'], {}
    for number, (name, item) in enumerate(spec['awaited'].items(), 1):
        try:
            refs = made(jobs, item)
        except JobError:
            refs = []
        if len(refs) != 1 or not isinstance(refs[0], str):
            raise _failed('dependency_failed')
        kind = 'video' if 'frame' in item else {'.png': 'image', '.mp4': 'video', '.wav': 'audio'}[Path(name).suffix]
        try:
            source = Path(plugin_node_queue._resolve(dict(type=kind), refs[0]))
        except ValueError:
            raise _failed('dependency_failed') from None
        file = 'freevideo/agent/%s/made-%02d%s' % (row['id'], number, '.png' if 'frame' in item else source.suffix.lower())
        target = jobs.port.input_path(file, create=True)
        target.unlink(missing_ok=True)      # a first attempt's, under this row's own name
        if 'frame' in item:
            jobs.port.extract_frame(source, target, item['frame'])
        else:
            jobs.port.import_file(source, target)
        files[name] = file

    def put(value):
        if isinstance(value, dict):
            return {k: put(v) for k, v in value.items()}
        return [put(v) for v in value] if isinstance(value, list) else files.get(value, value) if isinstance(value, str) else value
    filled = put({k: v for k, v in spec.items() if k != 'awaited'})
    if isinstance(spec.get('prompt'), dict) and 'port' in spec['prompt']:
        try:
            words = made(jobs, spec['prompt'])[0]
        except JobError:
            words = None
        if not isinstance(words, dict) or not words['text'].strip():
            raise _failed('dependency_failed')
        then = [spec['prompt']['then']] if spec['prompt'].get('then') else []
        filled['prompt'] = '\n'.join([words['text'].strip(), *then]) if spec.get('kind') == 'image' else with_shared(words['text'].strip(), then)
    jobs.touch(row, spec=filled)
