"""What a card was really made with (GET canvases/{id}/cards/{card}/sent), and changing it for a video made in parts.

The words on a card are the person's. The model may be given others: a long video is divided and each part has its own,
and with prompt enhance on, the words are written again first. Here the page reads the ones that were given, changes a
part that has not started, goes on with a stopped video and makes one again from a part (a new version of the card).

A part's words that were changed are kept for the card too (CanvasStore.part_words): made again with the same prompt,
length and division, the video takes them as they are and is not divided anew."""
from copy import deepcopy

from . import canvas_origin
from .chain_plan import MAX_PARTS

MOST = MAX_PARTS                # parts kept: as many as any video has
LETTERS = 20000                 # letters of one part's words, at most
WRITING = ('pending', 'running')


def flat(words):
    return ' '.join(words.split()) if isinstance(words, str) else ''


def canvas_of(row):
    origin = ((row.get('spec') or {}).get('metadata') or {}).get('canvas')
    return origin if isinstance(origin, dict) else {}


def job_of(jobs, canvas, card, version):
    """The newest job that made this version of the card, also once the version names the saved video; None without one
    (an imported work, a version of a copied canvas, a job long gone)."""
    for row in reversed(jobs.rows()):
        origin = canvas_of(row)
        if origin.get('canvas') == canvas and origin.get('card') == card and origin.get('version') == version:
            return row
    return None


def chain_of(jobs, row):
    """(the runner, the video's parts as the page reads them), the second None for a video that is not made in parts."""
    ask = getattr(getattr(jobs, 'port', None), 'chain_runner', None)
    runner = ask() if ask is not None and isinstance(row.get('chain_id'), str) else None
    try:
        chain = runner.get(row['chain_id']) if runner is not None else None
    except KeyError:
        chain = None
    return runner, chain if chain is not None and len(chain.get('blocks') or ()) > 1 else None


def said(row):
    """(the words as the card had them, the rewrite job whose words were taken instead or None)."""
    prompt = (row.get('spec') or {}).get('prompt')
    if isinstance(prompt, dict):
        return prompt.get('fallback') or '', prompt.get('from_job')
    from .agent.jobs import Jobs
    return prompt if isinstance(prompt, str) else '', Jobs.rewrite_first(row)


def rewritten(jobs, row):
    """What a rewrite made of the words, when one did and it was taken; else None."""
    from . import canvas_words
    before, job = said(row)
    try:
        other = jobs.get(job) if job else None
    except KeyError:
        other = None
    words = (other.get('result') or {}).get('text') if other is not None and other.get('status') == 'succeeded' else None
    if not isinstance(words, str) or row.get('prompt_fallback'):
        return None
    frame = canvas_of(row).get('words')
    words = canvas_words.finished(words, frame if isinstance(frame, dict) else None, canvas_words.shared_with(row.get('spec') or {}))
    return words if flat(words) != flat(before) else None


def sent(jobs, canvas, card, version):
    """{chain} of a video made in parts, once it is divided; {text} of one whose words were written again; {} when the
    words sent are the card's own."""
    row = job_of(jobs, canvas, card, version)
    if row is None:
        return {}
    _, chain = chain_of(jobs, row)
    if chain is not None:
        return {} if (chain.get('split') or {}).get('state') in WRITING else dict(chain=chain['id'])
    words = rewritten(jobs, row)
    return {} if words is None else dict(text=words)


def without_triggers(texts, before, loras):
    """The texts without the LoRA trigger words put in front of them: those of the LoRAs of the next run are put there then."""
    from .lora_triggers import get_trigger_words
    words = []
    for row in loras or ():
        if isinstance(row, dict) and row.get('enabled', True) and row.get('strength', 1.) != 0:
            phrase = get_trigger_words(row.get('name'))
            if phrase and phrase not in before:
                words.append(phrase + ', ')
    found = []
    for text in texts:
        while True:
            lead = next((phrase for phrase in words if text.startswith(phrase) and text != phrase), None)
            if lead is None:
                break
            text = text[len(lead):]
        found.append(text)
    return found


def kept(jobs, row, chain):
    """What is kept for the card: the parts' words, and what they are the parts of."""
    before, _ = said(row)
    # Made again, the words are the card's own with the rewrite still asked for, or a rewrite's that now stand on a card.
    of = [dict(prompt=before, enhance=isinstance((row.get('spec') or {}).get('prompt'), dict))]
    after = rewritten(jobs, row)
    if after is not None:
        of.append(dict(prompt=after, enhance=False))
    texts = without_triggers([str(block['inputs'].get('text') or '') for block in chain['blocks']], before,
                             (row.get('spec') or {}).get('loras'))
    return dict(of=of, frames=[block['inputs'].get('frames') for block in chain['blocks']], texts=texts)


def given(held, request, frames):
    """The words of each part for a request made of the same words, in the same parts, as the ones changed by hand; None
    otherwise. `frames(request)`: the lengths of its parts."""
    prompt = request.get('prompt')
    if not isinstance(held, dict) or not isinstance(prompt, str) or request.get('kind', 'generate') != 'generate':
        return None
    texts, enhance = held.get('texts'), 'freevideo_enhance' in request
    if (not isinstance(texts, list) or not 1 < len(texts) <= MOST
            or any(not isinstance(text, str) or not text.strip() or len(text) > LETTERS for text in texts)):
        return None
    if not any(isinstance(of, dict) and flat(of.get('prompt')) == flat(prompt) and bool(of.get('enhance')) == enhance
               for of in held.get('of') or () if flat(prompt)):
        return None
    return list(texts) if frames(request) == held.get('frames') else None


def as_changed(changed, requests, rows, frames):
    """Puts the parts' own words into the requests of the cards whose parts were changed by hand ({card: kept}), in place."""
    for request, row in zip(requests, rows):
        texts = given(changed.get(row['card']), request, frames)
        if texts is not None:
            request.pop('freevideo_enhance', None)      # they were divided from its words already
            request['part_prompts'] = texts


class Parts:
    """The parts of a card's video, changed from the canvas. `runner` is canvas_objects.Runner."""

    def __init__(self, runner):
        self.runner = runner

    def of(self, canvas, card, version):
        from .canvas_objects import RunError, card_table
        jobs = self.runner.jobs
        if jobs is None:
            raise RunError('not_ready', 'Generation is not available yet.')
        row = job_of(jobs, canvas, card, version)
        found, chain = chain_of(jobs, row) if row is not None else (None, None)
        if chain is None:
            raise RunError('not_found', 'This version has no parts.')
        here = card_table(self.runner.store.get(canvas)['document']).get(card)
        if here is None:
            raise RunError('not_found', 'The card does not exist.')
        if here.get('locked'):
            raise RunError('locked', 'The card is locked.')
        return row, found, chain

    def set_text(self, canvas, card, version, block, text):
        """New words for a part that has not started. They go to the video first: refused there, nothing is kept."""
        row, found, _ = self.of(canvas, card, version)
        chain = found.set_text(row['chain_id'], block, text)
        jobs = self.runner.jobs
        jobs.words_changed(row['chain_id'])
        store = self.runner.store
        if canvas_origin.wrote():
            store.device_wrote([text])
        store.keep_part_words(canvas, card, kept(jobs, row, chain))
        return chain

    def resume(self, canvas, card, version):
        """The stopped video goes on from its first unfinished part, as the same version."""
        row, found, _ = self.of(canvas, card, version)
        found.check_files(row['chain_id'])      # said in the video's own words, with the part's number
        self.runner.jobs.resume(row['id'])
        self.runner.watch(row['id'], canvas, card, version)
        return found.get(row['chain_id'])

    def redo(self, canvas, card, version, block, request_id):
        """The video made again from a part on: the parts before it are taken as they are, and it is a new version."""
        from .canvas_objects import card_table, next_version
        row, found, chain = self.of(canvas, card, version)
        jobs = self.runner.jobs
        with self.runner.canvas_lock(canvas):
            made = found.redo(row['chain_id'], block, client_id='canvas', request_id=request_id, page=True)
            before = next((other for other in jobs.rows() if other.get('chain_id') == made['id']), None)
            if before is None:      # not the same press asked twice
                now = card_table(self.runner.store.get(canvas)['document'])[card]
                spec = deepcopy(row['spec'])
                origin = {key: value for key, value in canvas_of(row).items() if key != 'repeat'}
                spec['metadata'] = dict(spec.get('metadata') or {}, canvas=dict(origin, version=next_version(now)))
                before = jobs.adopt_chain(made['id'], spec)
            name, ref = canvas_of(before)['version'], 'job:' + before['id']

            def build(table):
                now = table.get(card)
                if now is None or any(row['id'] == name for row in now.get('versions') or ()):
                    return []
                return [dict(op='update', id=card, set=dict(versions=[*(now.get('versions') or ()), dict(id=name, ref=ref)], current=name))]
            self.runner.write(canvas, 'parts.' + before['id'], build, 'saved')
        self.runner.watch(before['id'], canvas, card, name)
        if self.runner.carry_inputs is not None:
            try:
                self.runner.carry_inputs(canvas, card, version, name)
            except Exception:  # noqa: BLE001 - a note for the page's mark; the video itself is being made
                pass
        return dict(made, version=name)


def routes(router, prefix, guarded, reply, failed, parts):
    """GET what a version was made with; POST a part's words, going on, and making again from a part."""
    import asyncio
    from .agent.jobs import JobError
    from .canvas_objects import RunError
    from .canvas_origin import asked_by
    from .chain_errors import refusal

    async def done(request, work, *values):
        try:
            with asked_by(request):
                return reply(dict(chain=await asyncio.to_thread(work, *values)))
        except RunError as error:
            return failed(error)
        except JobError as error:
            return reply(dict(error=str(error), code=error.code), 409)
        except (KeyError, ValueError, OSError) as error:    # what the video's own routes refuse, in their words
            return reply(*refusal(error))

    at = prefix + '/canvases/{id}/cards/{card}/sent'
    part = at + '/%s'

    def named(request):
        return request.match_info['id'], request.match_info['card']

    @router.get(at)
    @guarded(False)
    async def read(request, body):
        jobs = parts.runner.jobs
        found = {} if jobs is None else await asyncio.to_thread(sent, jobs, *named(request), request.query.get('version'))
        return reply(found)

    @router.post(part % 'text')
    @guarded(True)
    async def text(request, body):
        return await done(request, parts.set_text, *named(request), body.get('version'), body.get('block'), body.get('text'))

    @router.post(part % 'resume')
    @guarded(True)
    async def resume(request, body):
        return await done(request, parts.resume, *named(request), body.get('version'))

    @router.post(part % 'redo')
    @guarded(True)
    async def redo(request, body):
        return await done(request, parts.redo, *named(request), body.get('version'), body.get('block'), body.get('request_id'))
