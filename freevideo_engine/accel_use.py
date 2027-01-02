"""The set chosen on the launcher's acceleration page, as the service that makes videos needs it.

A set is chosen for all videos to come and may be one nobody has tried on this computer. So a video it fails for is made
again without it (fast_fallback), and a set that fails for two videos one after the other is given up: videos are made as
recommended again until something else is chosen. Each request says which choice it was queued with (accel_sets `at`), so a
failure counts against that one alone, and what still waits with one given up is made without it from the start.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import os
from pathlib import Path
import sys
import threading
import time

SWITCH = 'FREEVIDEO_ACCEL_PAGE'
LEVEL = 'acceleration'          # what such a request names itself (generation.REQUESTED_LEVELS)
IN_A_ROW = 2
GIVEN_UP = 8                    # choices given up that are remembered, for what still waits with them
# What a request is made with when the model its steps were meant for is not used.
RECOMMENDED = dict(two_pass=True, base_steps=8, refine_steps=3, step_cache='none', upscale_factor='2')
_lock, _machine = threading.Lock(), {}
_with_model = set()             # the choices (`at`) seen since this process started whose set names a model


def shown():
    """Whether there is an acceleration page at all: the launcher asks this for the page, and everything here asks it for what was
    chosen there. Without the page nothing says so anywhere, and a set chosen while there was one stays in its file and
    counts for nothing: every video is made as recommended."""
    return os.environ.get(SWITCH, '1') == '1' and sys.platform != 'darwin'       # no piece of it runs on a Mac


class LevelNotHere(ValueError):
    """A page asked for a level that is another one now, or cannot be used: it is asked again, and nothing else is made instead."""


class NotKnown(RuntimeError):
    """It cannot be said now which set is in use, or what computer this is. That is not the recommended set: a page keeps
    what it has."""


def _sets(root, family='h3'):
    from .accel_sets import Sets
    return Sets(root, family)


def added(root):
    """The pieces a person added on the page; none without the page."""
    return (_sets(root).read().get('added') or []) if shown() else []


ANSWER = 60.        # seconds the installation's Python may take to say what computer this is
AGAIN = 60.         # and before it is asked again when it could not
WAIT = 2.5          # and how long a page waits for the very first answer, when nothing was remembered either (a video: ready)


def _asked(root):
    """What accel_facts says in the Python that makes the videos, as the launcher's page asks it. This service has a Python of
    its own without the attention packages: asked here, a chosen attention would be one the computer does not have."""
    from .launcher_accel import facts
    said, stops = {}, []
    late = threading.Timer(ANSWER, lambda: [stop() for stop in stops])
    late.daemon = True
    late.start()
    try:
        facts(root, said.update, stops, 'machine')
    finally:
        late.cancel()
    if not said.get('machine'):
        raise RuntimeError('The installation could not be asked what computer this is (%s)' % (said.get('error') or 'NoAnswer'))
    return said['machine']


class _Computer:
    """What is known of one installation's computer, and the asking that goes on behind the requests."""

    def __init__(self):
        self.facts = None               # the last answer
        self.record = ''                # both files (_files) as they were when that was asked for ('': never)
        self.page = None                # the answer the launcher's page kept, as it was when it was read here
        self.failed = None              # when it could not be asked last; None once it answered
        self.begun, self.asking = 0., False
        self.first = threading.Event()  # it was asked once, with an answer or without


def _written(path):
    """Changes whenever the file does; None when there is none."""
    from .long_paths import io_path
    try:
        said = io_path(path).stat()
    except OSError:
        return None
    return said.st_mtime_ns, said.st_size


def _files(root):
    """What an answer was asked for: the installation's record, and what the launcher's page heard last."""
    from .accel_sets import FACTS
    return _written(root / 'machine.json'), _written(root / FACTS)


def _ask(root, kept, record):
    said = None
    try:
        said = _asked(root)
    except Exception as error:                      # noqa: BLE001 - what is known stays, and it is asked again later
        logging.warning('[FreeVideo] The installation could not be asked what computer this is: %s', error)
    with _lock:
        kept.asking = False
        if said:
            kept.record, kept.failed = record, None
            if kept.page == record[1] or kept.facts is None:
                kept.facts = said               # else the page heard something newer meanwhile, and it is asked again
        else:
            kept.failed = time.monotonic()
    kept.first.set()


def machine(root, wait=None):
    """The computer as the acceleration page knows it. It is asked for behind the requests, once and again when the
    installation's record was written since (weights of another precision are recorded there) or the launcher's page heard
    something else (a package was added), and what is known is used meanwhile: the last answer, or the page's when that is
    newer. Only the very first answer is waited for, and not for long (`wait`, else WAIT). NotKnown when there is nothing at all."""
    if not shown():
        raise NotKnown('There is no acceleration page')     # nobody is asked and nothing is waited for
    root = Path(root)
    record = _files(root)
    page = record[1]
    with _lock:
        kept = _machine.setdefault(str(root), _Computer())
        read = page != kept.page
    said = _sets(root).remembered().get('machine') if read else None
    with _lock:
        if read:
            kept.page = page
            kept.facts = said or kept.facts
        now = time.monotonic()
        if not kept.asking and (kept.record != record if kept.failed is None else now - kept.failed >= AGAIN):
            threading.Thread(target=_ask, args=(root, kept, record), name='freevideo-acceleration-computer', daemon=True).start()
            kept.begun, kept.asking = now, True
        left = kept.begun + (WAIT if wait is None else wait) - now if kept.facts is None and kept.failed is None else 0
    if left > 0:
        kept.first.wait(left)
    if kept.facts is None:
        raise NotKnown('It is not known what computer this is')
    return kept.facts


def _read(root, family='h3'):
    try:
        return _kept(root, family)
    except OSError as error:
        raise NotKnown('The chosen acceleration cannot be read now (%s)' % type(error).__name__) from error


def _in_use(root):
    return _read(root)['using'] if shown() else None


def ready(root):
    """For a video that is about to be made: wait until it can be said which set is in use and what computer this is. A video
    is worth more time than a page's reading, up to the first answer's own. Call it with no lock held."""
    until = time.monotonic() + WAIT
    while True:
        try:
            if _in_use(root):
                machine(root, ANSWER)
            return
        except NotKnown as error:
            # The file may only be on its way to be replaced: a moment later it can be read. The computer was waited for already.
            if not isinstance(error.__cause__, OSError) or time.monotonic() >= until:
                logging.warning('[FreeVideo] A video is made before the chosen acceleration could be looked at: %s', error)
                return
        time.sleep(.1)


def _kept(root, family='h3'):
    """What is kept, with a set that waited for its files taken into use once they are here."""
    sets = _sets(root, family)
    kept = sets.read()
    if kept.get('wanted') and _here(root, kept['wanted']):
        try:
            if sets.arrived(kept['wanted']):
                kept = sets.read()
        except OSError as error:            # it cannot be written now: the one in use goes on, and the next video asks again
            logging.warning('[FreeVideo] The acceleration that was waited for could not be taken into use: %s', type(error).__name__)
    return kept


def _here(root, wanted):
    """Whether the files a chosen set waited for have come since. The launcher's page looks as well, while it is open; the
    download goes on without it."""
    from .accel_page import here
    from .comfy_bridge import engine_model_root
    from .model_providers import default_providers
    from .model_store import Store
    from . import video_needs
    try:
        if video_needs._record(root) is None:
            return False                    # which files belong to every video cannot be said now
        base = engine_model_root(environ=dict(FREEVIDEO_HOME=str(root)))
        return here(wanted, Store(root, default_providers(base, root)).table()['models'])
    except Exception:                       # noqa: BLE001 - it is asked again with the next video
        logging.exception('[FreeVideo] Whether the chosen acceleration is here could not be read')
        return False


def _data(kept, family='h3'):
    """The pieces there are for a video model, with those that were added with a link."""
    from .accel_link import base, readable
    from .schemes import read
    data = read.load() if family == read.OWN else read.load(family=family)
    if base(data) is None or not kept.get('added'):
        return data
    return dict(data, pieces=dict(data['pieces'], **readable(data, kept['added'])))


def _facts(root, data):
    """The computer; while it cannot be said what it is, one that can use everything there is. A set is then made as it was chosen, like
    a quality level (levels.here): not to be asked is not to be unable, and a video that does fail is finished with Light and says so."""
    from .accel_page import any_machine
    try:
        return machine(root)
    except NotKnown:
        return any_machine(data)


def request(root, data=None, facts=None, using=None):
    """What a video's request says for the chosen set (accel_page.as_request); None: the recommended one, nothing to say.
    A set that names a model says nothing while that model or its LoRA is not installed: its steps are for that one alone.
    NotKnown when the file cannot be read now."""
    using = using or _in_use(root)
    if not using:
        return None
    from .accel_page import as_request
    if data is None:
        data = _data(_read(root))
    if any('package' in data['pieces'].get(entry.get('id'), {}) for entry in using['stack']):
        _with_model.add(str(using.get('at') or ''))
    said = as_request(data, using['stack'], facts or _facts(root, data))
    if said and said.get('model') and not _fits(said, _installed(_record(root), said['model'], said['model_lora'])):
        return None
    return said


def _record(root):
    from .long_paths import io_path
    try:
        value = json.loads(io_path(Path(root) / 'machine.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _installed(record, model, lora):
    """The machine record and the `generate` arguments of a named model (chosen_model.choose); None: it cannot be used here."""
    from .chosen_model import choose
    if record.get('device_backend') == 'mps':
        return None                 # a Mac makes videos with the installation's own model only
    try:
        return choose(record, model, lora)
    except (ValueError, KeyError, TypeError):
        return None


def there(root, model, lora):
    """Whether a named model and its LoRA are on this computer; without a name nothing is missing, and a record that cannot be
    read at the moment says nothing about them."""
    if not model:
        return True
    from .long_paths import io_path
    from .lora_repo import Added
    try:
        io_path(Path(root) / 'machine.json').read_bytes()
        Added(root).read(strict=True)
    except FileNotFoundError:
        pass
    except OSError:
        return True
    return _installed(_record(root), model, lora) is not None


def _fits(values, found):
    """Whether these steps can run with a model that was found: two passes need the count its LoRA was made for."""
    from .chosen_model import made_for
    from .two_pass import first_pass_steps
    return bool(found) and (values.get('two_pass') is False or values.get('base_steps') == first_pass_steps(made_for(found[1])))


def _with(root, using, said):
    """What model_in_use says of a set's request; None: its files are not on this computer."""
    from .chosen_model import lora_file, made_for, second_pass
    found = _installed(_record(root), said['model'], said['model_lora'])
    return found and dict(at=str(using.get('at') or ''), request=said, machine=found[0], made_for=made_for(found[1]), lora=lora_file(found[1]),
                           second=second_pass(found[0], said['model'], said['model_lora']))


def model_in_use(root, values=None):
    """The model of the set in use, for what is worked out before a request is queued: {at, request, machine, made_for,
    lora, second}, `machine` the record with its weights, `lora` its LoRA's file (chosen_model.lora_file) and `second` the
    second-pass count that LoRA names, or None. With `values`, only
    when a request with those steps is made with it. None: the installation's own model."""
    try:
        using = _in_use(root)
        said = request(root, using=using) if using else None
        if not said or not said.get('model'):
            return None
        found = _with(root, using, said)
    except NotKnown:
        return None                         # it is asked again with the next question
    except Exception:                       # noqa: BLE001 - worked out as recommended
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return None
    return found if found and (values is None or _suits(values, found)) else None


def chosen(root, data=None, facts=None):
    """The chosen set as Create shows it: {at, name, original, request}; None: the recommended one. `at` changes with every
    choice, `name` is the person's own ('' when it was never saved). `references` False is there only where a piece of it is not
    made for requests with references: such a request is made with the set all the same. NotKnown when neither can be said now."""
    if not shown():
        return None
    from .accel_bench import Bench
    from .accel_known import for_references
    kept = _read(root)
    using = kept['using']
    if not using:
        return None
    data, facts = data or _data(kept), facts or machine(root)
    said = request(root, data, facts, using)
    if said is None:
        return None                 # a piece of it is not usable any more: videos are made as recommended
    bench = Bench(data, facts)
    original = bench.ready_made('original')
    # `timed` is false where the expected times say nothing about this set: a piece of it was never measured.
    return dict(at=str(using.get('at') or ''), request=said, timed=not bench.unlike(using['stack']), original=bool(original) and bench.alike(original, using['stack']),
                name=next((row['name'] for row in kept['sets'] if bench.alike(row['stack'], using['stack'])), ''),
                **({} if all(for_references(data['pieces'].get(entry['id'], {})) for entry in using['stack']) else dict(references=False)))


def first_word(root):
    """The chosen set for the page's first document: what chosen() says and whether its steps are a level's; None: the
    recommended one."""
    if not _in_use(root):
        return None                     # nearly always: nothing else is read
    said = chosen(root)
    return said and dict(said, level=card_start(lambda: root).get('quality') is not None)


def _row(values):
    two, cache = values.get('two_pass') is not False, values.get('step_cache')
    fast = values.get('fast_mode')
    return (None if fast in (None, '', 'none') else fast, int(values.get('base_steps') or 8), two,
            int(values.get('refine_steps') or 3) if two else 3, None if cache in (None, '', 'none') else cache,
            float(values.get('upscale_factor') or 2) if two else 2.)


def models_for(root, record, values):
    """The names of the models that a request with these steps can be made with: its level was saved or changed, or the set in use is
    asked for by its steps, and several of them may have the same. It raises where one of them cannot be read now."""
    from . import levels
    from .chosen_model import usual
    row = _row(values)
    said = [level['request'] for level in levels.here(root).listing()['levels'] if (level['own'] or level['changed']) and level['usable']]
    found = {one.get('model') or usual(record, own=True)[0] or 'vdn' for one in (*said, _in_use(root) and request(root)) if one and _row(one) == row}
    return found or {model_for(root, record, values)}


def model_for(root, record, values, levels_too=False):
    """The name of the video model a request with these steps is made with (accel_record names a first installation's 'vdn'), as
    stamp and comfy_bridge.generate choose it, for what is said of a request before it is queued. `record`: machine.json's.
    With `levels_too` they may be those of a level that was saved or changed; None where two such levels, or one and the set
    in use, have the same steps and not the same model."""
    from .chosen_model import usual
    row = _row(values)

    def own():
        return usual(record, own=True)[0] or 'vdn'
    if levels_too:
        found = models_for(root, record, values)
        return found.pop() if len(found) == 1 else None
    use = None if row[0] else model_in_use(root, values)
    if use:
        return use['request']['model']
    return own() if row[0] or own_in_use(root) else usual(record)[0] or 'vdn'


def own_steps(inputs, said):
    """Whether a request's steps are the set's and no level's."""
    if inputs.get('continue_from'):
        return False
    try:
        mine = _row(inputs)
        return mine == _row(said) and _level(*mine) is None
    except (TypeError, ValueError):
        return False


def only_with_its_model(root, inputs):
    """Whether these steps are those of the set in use, which names a model, and no level's. A video that goes on from another has that
    one's model and not the set's (settle), and the steps are no picture without it."""
    use = model_in_use(root)
    return bool(use) and own_steps({key: value for key, value in inputs.items() if key != 'continue_from'}, use['request'])


def _its_steps(inputs, said):
    """Whether a request has the steps of this set, which names no model: they are for the installation's own."""
    try:
        return bool(said) and not said.get('model') and _row(inputs)[:4] == _row(said)[:4]      # a preview has a size and no cache of its own
    except (TypeError, ValueError):
        return False


def _suits(inputs, use):
    """Whether a request can be made with the model of the set in use (model_in_use): its steps are the set's, or it runs
    the two passes its LoRA was made for. A level of other steps, Fast and a redrawn area stay on the installation's own
    model, and a continued part has the model of the video it goes on from (settle)."""
    from .two_pass import first_pass_steps
    if inputs.get('continue_from') or inputs.get('region_edit'):
        return False
    try:
        mine = _row(inputs)
        return mine == _row(use['request']) or bool(
            use['lora'] and mine[0] is None and mine[2] and mine[1] == first_pass_steps(use['made_for']))
    except (TypeError, ValueError):
        return False


def steps_of_a_set(root, base):
    """Whether two passes with this count in the first can only be left from a set with a model: the installation's own
    has none but the usual count, or those of a level that names no model, and a LoRA on this computer was made for this one. A card or an older work keeps the
    steps, not the set."""
    from .chosen_model import step_counts
    return base in step_counts(_record(root))


def _left_over(inputs, level, seen, root):
    """Whether a request that gets no model has the steps of a set that names one. Two passes at another count than 8
    say so by themselves: without such a set they are never asked for in a set's name, nor by a card that kept them. So does
    the acceleration of an earlier video, taken for this one, which a service started since does not know any more: one pass of
    a few steps without its model is no picture."""
    from .accel_again import ONCE
    if inputs.get('continue_from'):
        return False
    try:
        fast, base, two = _row(inputs)[:3]
    except (TypeError, ValueError):
        return False
    if fast is not None:
        return False
    if level != LEVEL:
        return two and root is not None and steps_of_a_set(root, base)
    return (isinstance(seen, str) and (seen in _with_model or seen.startswith(ONCE)) or two and base != RECOMMENDED['base_steps'])


# What a waiting job kept of the set in use when it was added (kept), for the video in parts that is begun with it now.
_waited = ContextVar('freevideo_acceleration_kept', default=None)


def kept(root):
    """What a job that waits for its turn keeps of the chosen set: {at, request}, {} where the recommended one is in use; None: not
    known now, or no page: then it is read as the video is begun. Call it with no lock held: a first answer is waited for."""
    if not shown():
        return None
    try:
        folder = root()
        ready(folder)
        using = _in_use(folder)
        said = using and request(folder, using=using)
    except Exception as error:              # noqa: BLE001 - the job is taken all the same
        if not isinstance(error, NotKnown):
            logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return None
    return dict(at=str(using.get('at') or ''), request=said) if said else {}


@contextmanager
def waited(row):
    """The videos begun within it have the set their job was added with, not the one in use now."""
    token = _waited.set(row if isinstance(row, dict) else None)
    try:
        yield
    finally:
        _waited.reset(token)


def _keeps_a_sound(prompt, inputs):
    """Whether a sound among the request's media is used as it is: no way of one run makes such a video."""
    media = inputs.get('media')
    held = (prompt.get(str(media[0])) or {}).get('inputs') if isinstance(media, list) and media else None
    try:
        rows = json.loads((held or {}).get('assets') or '[]')
        return any(row.get('use') == 'original' and row.get('enabled') is not False for row in rows)
    except (AttributeError, TypeError, ValueError):     # the request is refused for it where it is read
        return False


def stamp(prompt, node, root, parts=False):
    """Write the chosen attention and model, and which choice it was, into a request as it is queued. The attention goes with
    every level, the model with the steps it is for (_suits), and a set chosen later changes nothing already waiting. A page
    that has not yet seen the set in use sends the steps of an earlier one with its `at`: those are made as they are, without
    the attention of a set they do not belong to, or as recommended when they were for a model. Where it cannot be said now
    what is in use, such steps are still those of the set the page names, and a failure counts against it; its attention stays
    out, as nobody can say that it is here. A second pass and an upscale go on from a finished video and take what that one
    had. With MUST_KEY a page says that a person chose it there: LevelNotHere is raised where it is no more, instead of making
    another. What was chosen and is not used is written down beside it (NOT_USED_KEY)."""
    from .generation import (ASIDE_KEY, ATTENTION_KEY, LORA_KEY, MODEL_KEY, MUST_KEY, NOT_USED_KEY, REQUESTED_LEVEL_KEY, RULE_KEY, SET_KEY, SPARSE_KEY,
                             not_used, requested_level)
    from .chosen_video_model import OWN, of_request
    inputs = (prompt.get(node) or {}).get('inputs')
    if not isinstance(inputs, dict):
        return
    for key in (ATTENTION_KEY, MODEL_KEY, LORA_KEY, SPARSE_KEY, RULE_KEY):
        inputs.pop(key, None)               # only what is chosen here, never what a file or another program says
    if of_request(inputs) != OWN:
        return _of_model(inputs, root, prompt, node)
    seen, must, aside = inputs.pop(SET_KEY, None), inputs.pop(MUST_KEY, None) is True, inputs.pop(ASIDE_KEY, None)
    level = requested_level(prompt, node)
    if not shown() and level == LEVEL:
        inputs.pop(REQUESTED_LEVEL_KEY)     # its steps are left, like any others
    if inputs.get('refine_from') or inputs.get('upscale_from'):
        return
    named = isinstance(seen, str) and seen and requested_level(prompt, node) == LEVEL
    before = _waited.get()
    folder = using = said = use = None
    left = not_used(prompt, node)           # what a waiting job says of itself (agent/spec.py), else worked out here
    inputs.pop(NOT_USED_KEY, None)
    try:
        folder = root()
        if shown():
            if before is None:
                ready(folder)
                using = _in_use(folder)
            else:
                using = before
            if named and seen != (using or {}).get('at'):
                # A quality level the person changed or saved: what it says goes with this one video, whatever is in use.
                from .levels import kept as of_level
                using = of_level(folder, seen) or using
                before = using if using and using.get('at') == seen else before
        if must and named and shown() and seen != (using or {}).get('at'):
            raise LevelNotHere('The chosen acceleration is another one now')
        if using and not (named and seen != using.get('at')):
            said = request(folder, using=using) if before is None else using.get('request')
            if said and said.get('model'):
                # A job that waited may name files that are gone since: its turn says so (settle).
                use = _with(folder, using, said)
                if must and named and use is None:
                    raise LevelNotHere('The files of the chosen acceleration are gone')
                use = use or dict(request=said, made_for=None, lora=None)
                use = use if _suits(inputs, use) else None
            elif said is None and before is None:
                left = lost(folder, inputs)
        if isinstance(aside, str) and aside and shown():
            from .levels import not_used as of_name
            from .comfy_continuation import optional_text
            alone = any(optional_text(inputs.get(key)) for key in ('continue_from', 'region_edit'))
            left = of_name(folder, aside, parts=parts or alone or _keeps_a_sound(prompt, inputs))
    except LevelNotHere:
        raise
    except Exception as error:              # noqa: BLE001 - the video is made all the same
        if not isinstance(error, NotKnown):
            logging.exception('[FreeVideo] The chosen acceleration could not be read')
        said = use = None
        if named:
            inputs[SET_KEY] = seen
    if left:
        inputs[NOT_USED_KEY] = {name: left[name] for name in ('name', 'why')}
    none = (None, '', 'none')
    if said and named and not parts and not inputs.get('continue_from') and said.get('fast_mode') not in none and inputs.get('fast_mode') in none \
            and _row(dict(inputs, fast_mode=said['fast_mode']))[:3] == _row(said)[:3]:
        # The page sent the steps of the level it names and not that they are Fast's: without its adapter they are no picture.
        # Parts have two passes of eight steps and never those (part_steps).
        if _keeps_a_sound(prompt, inputs):      # nor does a video on a sound used as it is (generate.py): Light, as the pages ask for it
            inputs.pop(REQUESTED_LEVEL_KEY, None)
            inputs.update(RECOMMENDED)
            from .levels import not_used_at
            left = not_used_at(folder, using.get('at'), 'this_video')
            if left:
                inputs[NOT_USED_KEY] = left
            return
        inputs['fast_mode'] = said['fast_mode']
    if said:
        inputs[SET_KEY] = str(using.get('at') or '')
        if not requested_level(prompt, node) and own_steps(inputs, said) and (
                said.get('model') or not said['two_pass'] or said['base_steps'] == RECOMMENDED['base_steps']):
            inputs[REQUESTED_LEVEL_KEY] = LEVEL     # a canvas card or a program with the set's steps: the set, as in Create
        if said['attention']:
            inputs[ATTENTION_KEY] = said['attention']
        if said.get('step_rule') and requested_level(prompt, node) == LEVEL:
            inputs[RULE_KEY] = said['step_rule']        # with the steps of its set, never with others: some steps are no start for it
    if use:
        inputs[MODEL_KEY] = said['model']
        if said['model_lora']:
            inputs[LORA_KEY] = said['model_lora']
        if not said['model_sparse']:
            inputs[SPARSE_KEY] = False
    elif said and not said.get('model') and _own_name(folder):
        inputs[MODEL_KEY] = _own_name(folder)
    elif not (named and _its_steps(inputs, said)) and _left_over(inputs, requested_level(prompt, node) or level, inputs.get(SET_KEY) or seen, folder):
        if requested_level(prompt, node) == LEVEL:      # else a card's own steps: the attention goes with every level
            for key in (ATTENTION_KEY, SET_KEY, REQUESTED_LEVEL_KEY, RULE_KEY):
                inputs.pop(key, None)
        inputs.update(RECOMMENDED)


def _of_model(inputs, root, prompt, node):
    """stamp() of a request for another video model than the usual one: the steps of its level (`base_steps`) and the way they are
    made (`video_options`), where the request does not say them itself. Nothing of the usual model's acceleration goes with it."""
    from .generation import ASIDE_KEY, MUST_KEY, NOT_USED_KEY, SET_KEY, requested_level
    seen = inputs.pop(SET_KEY, None)
    for key in (MUST_KEY, ASIDE_KEY, NOT_USED_KEY):
        inputs.pop(key, None)
    if inputs.get('base_steps') and inputs.get('video_options') is not None:
        return
    from . import levels
    family, said = inputs['video_model'], None
    try:
        said = (levels.kept(root, seen) or {}).get('request') if isinstance(seen, str) and seen else None
        said = (said['base_steps'], said.get('video_options') or {}) if said and said.get('video_model') == family else None
        own = inputs.get('base_steps')          # steps of the request's own are made the way that is for so many
        if said is None or own and own != said[0]:
            said = next(filter(None, (levels.video_steps(root, name, family, own or None) for name in (requested_level(prompt, node) or 'light', 'light'))), None)
    except Exception:                       # noqa: BLE001 - made with the steps its model is usually made with
        logging.exception('[FreeVideo] The quality level of a video could not be read')
    if said is None:
        return
    if not inputs.get('base_steps'):
        inputs['base_steps'] = said[0]
    if inputs.get('video_options') is None and inputs['base_steps'] == said[0]:
        inputs['video_options'] = said[1]


def own_in_use(root):
    """Whether requests that name no model are made with the installation's own weights now, though the usual model is another
    one: the set in use has them (stamp). Their times and files are those of its own weights then."""
    try:
        using = _in_use(root)
        said = request(root, using=using) if using else None
        return bool(said) and not said.get('model') and bool(_own_name(root))
    except NotKnown:
        return False                        # it is asked again with the next question
    except Exception:                       # noqa: BLE001 - worked out as recommended
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return False


def named_for(root, values, at=''):
    """{model, model_lora} a request with these values will name once it is queued (stamp), for what is worked out before that.
    `at`: the quality level it is for, as the pages know it (levels.kept); without one, or one nobody knows any more, it goes by
    the set in use. {}: the usual model."""
    from .chosen_model import OWN
    from .levels import kept as of_level
    try:
        level = of_level(root, at) if at and shown() else None
    except (OSError, ValueError, KeyError, TypeError):
        level = None                        # held just now, or not to be read
    said = level['request'] if level else (model_in_use(root, values) or {}).get('request')
    if said and said.get('model'):
        return dict(model=said['model'], model_lora=said.get('model_lora') or '')
    return dict(model=OWN) if (_own_name(root) if level else own_in_use(root)) else {}


def _own_name(root):
    """chosen_model.own_name; '' where that cannot be read now, as for a computer with one model."""
    from .chosen_model import own_name
    try:
        return own_name(_record(root))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ''


def _names_of(root, at, names):
    """Whether the set in use, by its `at`, is made with this (model, lora)."""
    use = model_in_use(root)
    if not use or use['at'] != at:
        from .levels import kept as of_level
        try:
            use = of_level(root, at)
        except OSError:
            return False
    return bool(use) and (use['request'].get('model'), use['request'].get('model_lora')) == names


def _made_with(video, output_root):
    """((model, lora), sparse, gone, second) a finished video was made with, by the request saved beside it; ('', '') for the
    installation's own, also when there is none or that model is `gone`. `sparse`: False when it left the sparse attention of
    its model out, else None. `second`: the steps of its second pass, None where it had none. A video joined from parts is
    asked for its first one, a larger copy for the video it was made from."""
    from . import chosen_model, comfy_bridge, comfy_chain, moved_works
    from .long_paths import io_path
    folder = Path(video).parent
    for _ in range(8):
        try:
            state = json.loads(io_path(folder / 'comfy-request.json').read_text(encoding='utf-8'))
        except (OSError, ValueError):
            state = None
        larger = moved_works.work(state.get('upscaled_work'), output_root) if isinstance(state, dict) else None
        if larger is not None and io_path(larger.parent / 'comfy-request.json').is_file():
            folder = larger.parent              # enlarging takes no model, or the installation's own
            continue
        command = state.get('command') if isinstance(state, dict) else None
        if isinstance(command, list):
            names, gone = ('', ''), False
            try:
                if '--cache' in command:
                    names = chosen_model.names(comfy_bridge.installation()[1], command)
            except chosen_model.NotInstalled:
                gone = True
            except (OSError, ValueError, KeyError):
                pass
            count = comfy_bridge.argument(command, '--refine-steps') if '--two-pass' in command else None
            return names, False if state.get('model_sparse') is False else None, gone, int(count) if str(count).isdigit() else None
        root = Path(output_root).resolve() / 'FreeVideo'
        first = comfy_chain.first_part(folder.relative_to(root).as_posix()) if folder.is_relative_to(root) else None
        if not first:
            break
        folder = root / first
    return ('', ''), None, False, None


def settle(inputs, output_root):
    """(inputs, made_for, gone, second) of a request whose turn it is, with the model it is made with: the one it was queued with, for a
    continued part the one of the video it goes on from, at that one's steps. A model that is no longer there takes the
    steps of its set with it. `made_for`: the count its LoRA was made for, None for the usual one. `gone`: whether files of
    the model it was queued with, or its film was begun with, are not on this computer any more, which is said to the person.
    `second`: the second-pass count its LoRA names, or None. A second pass and an upscale read theirs from the finished video themselves (comfy_bridge.generate)."""
    from . import comfy_bridge
    from .chosen_model import OWN
    from .comfy_continuation import optional_text
    names = inputs.get('model') or '', inputs.get('model_lora') or ''
    if names[0] == OWN:
        names = '', ''
    named, gone, own = bool(names[0]), False, ''
    from .tiers import STEP_CACHES
    if inputs.get('chosen_set') and inputs.get('step_cache') not in (None, '', 'none', *STEP_CACHES):
        from .plugin_pieces import there
        if not there(inputs['step_cache']):         # its plugin was turned off while this video waited: made without it, which its record says
            inputs = dict(inputs, step_cache='none')
    if inputs.get('step_rule'):
        from .plugin_pieces import there
        if not there(inputs['step_rule']):
            inputs = dict(inputs, step_rule='')
    others = any(optional_text(inputs.get(key)) for key in ('refine_from', 'upscale_from', 'region_edit'))
    previous, sparse, film = None if others else optional_text(inputs.get('continue_from')), None, None
    if previous:
        from .generation import request_options
        names, sparse, gone, film = _made_with(request_options(previous).get('continue_from') or '', output_root())
        if not names[0] and not gone:           # begun with the installation's own weights: it goes on with them
            own = _own_name(comfy_bridge.installation()[0])
            inputs = dict(inputs, model=own) if own and not named else inputs
        gone = gone and shown()
    elif not named:
        return inputs, None, False, None
    if names[0] and not others:
        from . import levels
        from .chosen_model import lora_file, made_for, second_pass
        from .two_pass import first_pass_steps, second_pass_steps
        root, machine = comfy_bridge.installation()
        # Without the page no set counts, nor its model; a film keeps the model it was begun with.
        found = _installed(machine, *names) if previous or shown() else None
        gone = found is None and shown()
        if found and lora_file(found[1]) is None and (previous or (inputs.get('chain') or {}).get('count', 1) > 1):
            # A model as published has no LoRA for the few steps of the two passes a film in parts is made in: the
            # installation's own makes it, and the steps stay as they were asked for, so that the change is said (part_steps).
            if named:
                said = None if previous or inputs.get('not_used') else levels.not_used_at(root, inputs.get('chosen_set'), 'this_video')
                inputs = dict(inputs, model='', model_lora='', model_sparse=None, attention='', chosen_set='', step_rule='',
                              **({'not_used': said} if said else {}), requested_level=None if inputs.get('requested_level') == LEVEL else inputs.get('requested_level'))
            return inputs, None, False, None
        if found:
            count, values = made_for(found[1]), dict(inputs, model=names[0], model_lora=names[1])
            second = second_pass(found[0], *names)
            # Where its LoRA names a count, a film goes on with the one it has: a page extends every video with the
            # recommended steps, which nobody chose.
            theirs = second_pass_steps() if second is None else film or second
            if previous:
                values['model_sparse'] = sparse         # as the film has it so far, whichever set is in use
                if inputs.get('base_steps') != first_pass_steps(count):
                    values.update(two_pass=True, base_steps=first_pass_steps(count), refine_steps=theirs, step_cache='none')
                if inputs.get('chosen_set') and (given_up(root, inputs['chosen_set'])
                                                 or not _names_of(root, inputs['chosen_set'], names)):
                    # The set is not tried again, or it is about another model than the film's: how this part ends says
                    # nothing about it.
                    values.update(attention='', chosen_set='', step_rule='')
            if second is not None and values.get('refine_steps') == RECOMMENDED['refine_steps']:
                values['refine_steps'] = theirs         # nobody chose those: a level without a second pass made in parts, or one kept before its LoRA named its own
            if _fits(values, found):
                return values, count, False, second
    if not named:
        return inputs, None, gone, None
    values = dict(inputs, model=own, model_lora='', model_sparse=None, attention='', chosen_set='', step_rule='')
    if inputs.get('requested_level') == LEVEL or inputs.get('base_steps') != RECOMMENDED['base_steps']:
        values.update(RECOMMENDED, requested_level=None)
    return values, None, gone, None


def own_points(model, lora):
    """Whether a video with these names (settle) has the last noise levels of its first pass in the second one too."""
    from . import chosen_model, comfy_bridge
    try:
        machine = comfy_bridge.installation(standing=True)[1]
    except (OSError, ValueError, RuntimeError):         # the video itself says so
        return False
    # Without a name it is made with the usual model, which may have an acceleration LoRA of its own.
    found = _installed(machine, model, lora or '') if model and model != chosen_model.OWN else chosen_model.for_usual(machine, own=bool(model))
    return bool(found) and chosen_model.own_points(found[1])


def any_first_pass(level, model):
    """Whether two passes may have any first-pass count (two_pass.level_steps): for the steps of a set, which a person chose, and
    not with an acceleration LoRA, which was made for one count, nor with another model."""
    if level != LEVEL:
        return False
    from . import chosen_model, comfy_bridge
    if model and model != chosen_model.OWN:
        return False
    try:
        machine = comfy_bridge.installation(standing=True)[1]
    except (OSError, ValueError, RuntimeError):         # the video itself says so
        return False
    return not chosen_model.for_usual(machine, own=bool(model))[1]


def queued(level, attention, at):
    """What a request says of a set (the level it names, the attention, which choice), as it counts now. Queued while there was
    a page, or by a browser that still has one open, it says nothing without the page: its steps are left, like any others."""
    return (level, attention, at) if shown() else (None if level == LEVEL else level, '', '')


def _level(fast, steps, two_pass, refine, cache, upscale):
    """The level with exactly these steps. 20 steps without a step cache were Max once; here they are not, as Max has one."""
    from . import tiers
    from .comfy_bridge import request_level
    name = request_level(fast, steps, two_pass, refine, cache, upscale)
    return None if name in tiers.TIERS and tiers.TIERS[name]['step_cache'] != cache else name


def card_start(root):
    """The set in use as a canvas card keeps a quality (canvas_objects.SAMPLING_SETTINGS), for a card nobody has chosen one
    on: the name of a level where its steps are one, else its steps. None: the recommended set, the card's own default."""
    try:
        said = request(root())
    except NotKnown:
        return None
    except Exception:                       # noqa: BLE001 - the card is made as recommended
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return None
    if not said:
        return None
    two, cache = said['two_pass'], said.get('step_cache') or 'none'
    fast = None if said.get('fast_mode') in (None, '', 'none') else said['fast_mode']
    level = _level(fast, said['base_steps'], two, said['refine_steps'], None if cache == 'none' else cache,
                   float(said['upscale_factor']) if two else 2)
    if level:
        return {'quality': level, 'pass': 'on' if two else 'off'}
    return {'pass': 'on' if two else 'off', 'base_steps': said['base_steps'], 'step_cache': cache,
            **({'refine_steps': said['refine_steps'], 'upscale_factor': str(said['upscale_factor'])} if two else {})}


def _gone(value):
    return [at for at in value.get('given_up') or [] if isinstance(at, str)] if isinstance(value.get('given_up'), list) else []


def _failing(value, at):
    return _failings(value).get(at, 0)


def _failings(value):
    """{at: failures in a row}. The last one stands as {at, count}, as it did when there was one at a time; the others beside it."""
    row = value.get('failing') if isinstance(value.get('failing'), dict) else {}
    others = row.get('others') if isinstance(row.get('others'), dict) else {}
    return {at: count for at, count in {**others, row.get('at'): row.get('count')}.items() if isinstance(at, str) and type(count) is int and count > 0}


def given_up(root, at):
    """Whether this choice failed for two videos in a row, so that one still waiting with it is made without it."""
    try:
        return bool(at) and at in _gone(_sets(root).read())
    except OSError:
        return False


def ended(root, at, failed):
    """A video queued with the choice `at` ended. `failed`: the set did not finish it, and the video was made without it.
    Returns whether the set in use was given up for it: another one chosen since stays."""
    def change(value):
        count = _failing(value, at) + 1 if failed else 0
        others = {one: said for one, said in _failings(value).items() if one != at}
        value.pop('failing', None)
        if 0 < count < IN_A_ROW:
            value['failing'] = dict(at=at, count=count, **(dict(others=dict(list(others.items())[-GIVEN_UP:])) if others else {}))
        elif others:
            last = list(others)[-1]
            value['failing'] = dict(at=last, count=others.pop(last), **(dict(others=others) if others else {}))
        if count < IN_A_ROW:
            return False
        value['given_up'] = ([one for one in _gone(value) if one != at] + [at])[-GIVEN_UP:]
        if (value.get('using') or {}).get('at') != at:
            return False
        value['using'] = None
        return True
    if not at or not shown():
        return False
    sets = _sets(root)
    try:
        if not failed and not _failing(sets.read(), at):
            return False            # nothing to write after every video
        gone = sets.change(change)
    except OSError as error:
        logging.warning('[FreeVideo] How the chosen acceleration did could not be kept: %s', type(error).__name__)
        return False
    if gone:
        logging.warning('[FreeVideo] The chosen acceleration failed for %d videos; videos are made as recommended again.', IN_A_ROW)
    return gone


def lost(root, inputs=None):
    """{name, why, missing} (levels.lost) of the set in use where no video can be made with it now; None where one can, or none is chosen.
    With the `inputs` of a request, None too where that would not be made with it anyway: its steps are not the set's (_suits)."""
    using = _in_use(root)
    if not using or request(root, using=using) is not None or inputs is not None and not _would_have(root, using, inputs):
        return None
    from .levels import lost as of_stack
    return of_stack(root, using['stack'])


def _would_have(root, using, inputs):
    """Whether a request would be made with a set, were it usable here: one without a model goes with every level, and one with a model
    with its own steps, or with two passes of the count its LoRA is for. That LoRA may be gone: its count is the set's."""
    from .levels import here
    levels = here(root)
    if not any({'package', 'source'} & set(levels.data['pieces'].get(entry.get('id'), {})) or str(entry.get('id')).startswith('user/') for entry in using['stack']):
        return not inputs.get('region_edit')
    if inputs.get('continue_from') or inputs.get('region_edit'):
        return False
    try:
        fast, base, two, *_ = mine = _row(inputs)
        said = levels.values(using['stack'])
        own = _row(dict(base_steps=said['first'], two_pass=bool(said['second']), refine_steps=said['second'] or None, step_cache=said['cache'], upscale_factor=said['size']))
    except (TypeError, ValueError, KeyError):
        return False
    return mine == own or fast is None and two and base == own[1]


def left_out(root, inputs):
    """{name, why} of the set in use for a job that is made without it (levels.not_used), or None."""
    try:
        said = lost(root(), inputs)
    except NotKnown:
        return None
    except Exception:                       # noqa: BLE001 - the job is taken all the same
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
        return None
    return said and dict(name=said['name'], why=said['why'])


def told(root):
    """What a page is told: {chosen}, null for the recommended one, with `lost` beside it where another one was chosen that cannot be
    used; {chosen: null, unknown: true} when it cannot be said now, and the page keeps what it has."""
    try:
        said = dict(chosen=chosen(root()))
        gone = lost(root()) if said['chosen'] is None else None
        return dict(said, **({'lost': gone} if gone else {}))
    except NotKnown:
        pass                                # said in the log where it is asked
    except Exception:                       # noqa: BLE001
        logging.exception('[FreeVideo] The chosen acceleration could not be read')
    return dict(chosen=None, unknown=True)


def in_grid(root):
    """The same as the capability grid carries it: what is to be added to its answer, nothing for the recommended set."""
    said = told(root)
    if said['chosen']:
        return dict(acceleration=said['chosen'])
    if said.get('unknown'):
        return dict(acceleration_unknown=True)
    if said.get('lost'):        # chosen, and no video can be made with it now
        return dict(acceleration_lost={name: said['lost'][name] for name in ('name', 'why')})
    gone = last_given_up(root)
    return dict(acceleration_given_up=gone) if gone else {}


def last_given_up(root):
    """The choice given up last, '' for none, for a page that still follows it: a level the person chose stays then."""
    if not shown():
        return ''
    try:
        return (_gone(_sets(root()).read()) or [''])[-1]
    except Exception:                       # noqa: BLE001
        return ''


def _lacks(root, using, queue):
    """{id: its row in the download queue} of what the set in use lacks."""
    from .accel_page import rows_of
    rows = rows_of(_data(_sets(root).read()), queue.table()['models'])
    return {rows[entry['id']]['id']: rows[entry['id']] for entry in using['stack'] if entry['id'] in rows and rows[entry['id']]['state'] != 'ready'}


def gone(root, queue=None):
    """{download, local}: what the set in use lacks, by name: what again() downloads, and the files of this computer that only
    the person can bring back."""
    from .accel_link import Links, local, loras
    using = _in_use(root)
    if not using:
        return dict(download=[], local=[])
    if queue is None:
        from .model_routes import build
        queue, _ = build(engine_root=root)
    links, on = Links(root, queue, lambda: loras(root)), {entry['id'] for entry in using['stack']}
    return dict(download=sorted(_lacks(root, using, queue)),
                local=sorted(row['piece']['id'] for row in added(root) if row['piece']['id'] in on and local(row['piece']) and not links.has(row)))


def again(root, queue=None, wake=None):
    """Download the files of the set in use that are not here any more; how many downloads that is. ModelError: one cannot
    begin. The set stays the one in use, and the videos after the last file are made with it."""
    using = _in_use(root)
    if not using:
        return 0
    if queue is None:
        from . import model_downloader
        from .model_routes import build
        queue, base = build(engine_root=root)
        wake = lambda: model_downloader.ensure_running(queue.folder, base)
    from .model_store import LIVE
    lacks = _lacks(root, using, queue)
    for identity, row in lacks.items():
        if row['state'] not in LIVE:
            queue.act(identity, 'install' if 'install' in row['can'] else 'resume')
    if lacks:
        wake()
    return len(lacks)


def register_routes(server, web, root):
    @server.routes.post('/freevideo/acceleration/again')
    async def download_again(_request):
        import asyncio
        try:
            count = await asyncio.to_thread(lambda: again(root()))
        except Exception as error:              # noqa: BLE001 - the page says that it did not start
            logging.warning('[FreeVideo] The files of the chosen acceleration could not be asked for: %s', type(error).__name__)
            return web.json_response(dict(reason=getattr(error, 'reason', None) or 'failed'), status=409, headers={'Cache-Control': 'no-store'})
        return web.json_response(dict(started=count), headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/acceleration/gone')
    async def what_is_gone(_request):
        import asyncio
        try:
            said = await asyncio.to_thread(lambda: gone(root()))
        except Exception as error:              # noqa: BLE001 - the page then offers no download
            logging.warning('[FreeVideo] What the chosen acceleration lacks could not be read: %s', type(error).__name__)
            return web.json_response(dict(reason='failed'), status=409, headers={'Cache-Control': 'no-store'})
        return web.json_response(said, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/acceleration')
    async def acceleration(_request):
        import asyncio
        return web.json_response(await asyncio.to_thread(told, root), headers={'Cache-Control': 'no-store'})
