"""The canvas for agents: the Agent API's routes and the MCP tools over the shared canvas operations.

An agent reads cards, adds a card, links cards, changes a card's fields, runs cards and reads what they made through
canvas_ops.CanvasOps, the same operations the built-in assistant uses, on the same store the page writes to. Every
answer carries the canvas revision; every write sends the revision it read. A write on an older revision is refused
with canvas_changed, which lists who changed which cards since: the agent reads those and decides again. The pages
that have the canvas open hear each change as it is committed.

This module holds the route table and the request shapes (schema.py builds the contract from them), the route
handlers (routes.py registers them behind its own checks), and the words of the guide.
"""
from __future__ import annotations

import asyncio
import hashlib
import uuid

# Imported by schema.py while the Agent modules load: nothing here may import jobs, spec or schema at the top.

# name: (method, path, summary). The summary is also the MCP tool's description.
CANVAS_OPERATIONS = {
    'list': ('GET', '/canvases', 'List canvases (projects\' cards and links).'),
    'create': ('POST', '/canvases', 'New canvas. It starts at revision 0.'),
    'read': ('GET', '/canvases/{id}', 'Read a canvas: revision (changes send it), a page of cards, their links and object states.'),
    'results': ('GET', '/canvases/{id}/results', 'Card results. Each version with its state and the job or library_id to look at or download.'),
    'wait': ('GET', '/canvases/{id}/changes', 'Wait for changes. After cursor: who changed which cards, and job states. again: call again; reset: read again.'),
    'add_card': ('POST', '/canvases/{id}/cards', 'Add a card and its links as one change, where no card lies; segment: the group it joins.'),
    'link': ('POST', '/canvases/{id}/links', 'Link cards. The target uses the source as use; a link runs nothing.'),
    'update_card': ('POST', '/canvases/{id}/cards/update', 'Change fields of a card; settings is replaced whole.'),
    'change': ('POST', '/canvases/{id}/operations', 'Raw operations, one or more, all or none: add {card}, update {id, set}, remove {id}, restore {id}, link {link}, unlink {id}, group {segment}, join {segment, cards}, ungroup {segment}, reorder {segment, cards}, title {segment, title}.'),
    'plan': ('POST', '/canvases/{id}/plan', 'Plan a run. Per card the estimate on this computer, problems, and the cards skipped; its revision is the one to run at.'),
    'propose': ('POST', '/canvases/{id}/proposals', 'Propose changes. Items {note, ops, run}. The canvas autonomy setting applies the step at once (decision apply) or keeps it for the user (decision propose); budget is the time left. Only the user accepts.'),
    'proposals': ('GET', '/canvases/{id}/proposals', 'Proposals. All, the open ones, or one, with each item\'s state.'),
    'waiting': ('GET', '/canvases/{id}/waiting', 'Waiting list. What waits on the user, as the page shows it.'),
    'run': ('POST', '/canvases/{id}/run', 'Run cards at the revision read; each gets a new version (freevideo_wait for its job).'),
}
# The connection guide's Chinese line for each route (guide.CAPABILITIES_ZH); the model reads the English summaries.
CAPABILITIES_ZH = {
    ('GET', '/canvases'): '查看画布列表：每张画布是一个项目里的卡片（镜头、图片、角色、素材、文本）和它们之间的连线',
    ('POST', '/canvases'): '新建一张空画布，返回它的标识和修订号 0',
    ('GET', '/canvases/{id}'): '读取画布：修订号、数量统计、一页卡片及相关连线和卡片所指任务或作品的状态；之后的每次修改都要带上这个修订号',
    ('GET', '/canvases/{id}/results'): '查看卡片生成的结果：每个版本的状态、进度和可查看或下载的任务或作品标识',
    ('GET', '/canvases/{id}/changes'): '等待画布在某个修订号之后的变化：谁改了哪些卡片，以及任务状态的变化',
    ('POST', '/canvases/{id}/cards'): '加一张卡片，可同时连到已有卡片，作为一次修改；不给位置时放在空处。要带读到的修订号',
    ('POST', '/canvases/{id}/links'): '把两张卡片连起来，目标卡片按用途使用来源卡片；连线本身不运行任何东西。要带读到的修订号',
    ('POST', '/canvases/{id}/cards/update'): '修改一张卡片的字段；画布在读取后被别人改过时什么都不写，返回 canvas_changed 并说明谁改了哪些卡片',
    ('POST', '/canvases/{id}/operations'): '一次应用一项或多项画布操作，全部成功才保存；修订号过期时返回 canvas_changed',
    ('POST', '/canvases/{id}/plan'): '预览运行这些卡片会做什么：每张卡片在本机的预计用时、问题和会被跳过的卡片',
    ('POST', '/canvases/{id}/run'): '按读到的修订号运行卡片，每张卡片得到一个新版本，不覆盖已有版本',
    ('POST', '/canvases/{id}/proposals'): '提出修改方案请用户确认；画布的自主程度设置决定直接应用还是等用户接受，接受、撤销和拒绝只能由用户来做',
    ('GET', '/canvases/{id}/proposals'): '查看方案：全部、未处理的，或按标识查看一个，含每一条的状态和冲突原因',
    ('GET', '/canvases/{id}/waiting'): '查看等用户处理的事项：未处理的方案、失败的运行、角色改过之后的镜头；和页面上的是同一份',
}
CANVAS_TOOLS = dict(list='freevideo_canvases', create='freevideo_canvas_create', read='freevideo_canvas_read',
                    results='freevideo_canvas_results', wait='freevideo_canvas_wait', add_card='freevideo_canvas_add_card',
                    link='freevideo_canvas_link', update_card='freevideo_canvas_update_card', change='freevideo_canvas_change',
                    plan='freevideo_canvas_plan', run='freevideo_canvas_run', propose='freevideo_canvas_propose',
                    proposals='freevideo_canvas_proposals', waiting='freevideo_canvas_waiting')
# Tools an MCP client reaches through freevideo_tool_help and freevideo_call: the largest schema and the least used.
# A job a run started is waited on with freevideo_wait like any other job.
CANVAS_HIDDEN = ('freevideo_canvas_change', 'freevideo_canvas_create', 'freevideo_canvas_plan', 'freevideo_canvas_link',
                 'freevideo_canvas_results', 'freevideo_canvas_wait', 'freevideo_canvas_propose', 'freevideo_canvas_proposals',
                 'freevideo_canvas_waiting')
CREATED = ('create',)
ID_PATTERN = r'^[A-Za-z0-9_-]{1,64}$'
IDS_PATTERN = r'^[A-Za-z0-9_-]{1,64}(,[A-Za-z0-9_-]{1,64}){0,199}$'
CARD_TYPES = ('shot', 'image', 'cast', 'media', 'text', 'script', 'segment', 'lora', 'enhance')
LINK_USES = ('reference', 'first', 'last', 'middle', 'continue', 'prompt', 'sound', 'refine', 'clip', 'lora')
CHANGE_OPERATIONS = ('add', 'update', 'remove', 'restore', 'link', 'unlink', 'group', 'join', 'ungroup', 'reorder', 'title')
WAIT_MOST = 25

GUIDE = [
    'The canvas holds the cards of a project (shot, image, cast, media, text, script, segment) and the links between them; the user sees it on the page while you work. GET /canvases lists canvases; GET /canvases/{id} reads one, a page of cards at a time (cards=a,b, types=shot,image, segment, region=x,y,w,h, after, limit, detail=brief).',
    'Every answer carries revision. Every write sends the revision you read: POST /canvases/{id}/cards adds a card (placed for you when rect is absent) with its links, /links joins two cards, /cards/update changes fields of one card, /operations applies any number of operations atomically.',
    'On 409 canvas_changed nothing was written. error.current_revision is the canvas now and error.changed lists each change since your revision: {revision, by, cards, links, segments, settings}; by is page (the user), assistant, or agent:<client name>. Read those cards again, keep what the user changed, and send a new request with the new revision. When error.changed is null, read the whole canvas again.',
    'A link means the target card uses the source as use: reference, first, last, middle (at seconds), continue, prompt, sound, refine, clip. Links run nothing. order is the place among links of the same use into the same card.',
    'POST /canvases/{id}/plan says what a run would do and how long it takes here; POST /canvases/{id}/run starts it with the plan\'s revision. Each card gets a new version; a locked card never runs, even when named (skipped with reason locked: ask the user to unlock it, do not retry). GET /canvases/{id}/results lists the versions of each card with state and the job or library_id to look at or download. A version\'s flag (pick or reject) is the user\'s own review mark: change it only when the user asks.',
    'When the user should decide first, POST /canvases/{id}/proposals with items {note, ops, run}: the canvas\'s autonomy setting applies the step at once (decision apply) or keeps it for the user (decision propose). A time budget adds up on the canvas from the setting\'s last change; budget {budget_s, spent_s, left_s} in the answer says what is left. Only the user accepts, reverts or declines; GET /canvases/{id}/proposals?proposal=<id> reads the outcome and GET /canvases/{id}/waiting what waits on the user.',
    'GET /canvases/{id}/changes?cursor=<revision>&wait=25 waits for changes by anyone and for job states. Reuse ref or Idempotency-Key only for the identical request: sent again it returns the first answer and changes nothing twice.',
]


def routes_guide():
    return [dict(operation=name, method=method, path=path, description=summary)
            for name, (method, path, summary) in CANVAS_OPERATIONS.items()]


# Shapes -------------------------------------------------------------------------------------------------------
def canvas_id():
    from .schema import string
    return string(64, pattern=ID_PATTERN)


def canvas_schema(name):
    """The query (GET) or body (POST) of one canvas operation. Kept short: an MCP client sends every listed schema
    with every request. What the store checks itself (card and operation contents) is described, not repeated."""
    from .schema import REF, WAIT, array, enum, nullable, number, obj, string
    identity = string(64, pattern=ID_PATTERN)
    # On a write: the canvas revision read, and the idempotency key (the guide says how keys are reused).
    revision = number(0, integer=True)
    key = {k: v for k, v in REF.items() if k != 'description'}
    settings = {'type': 'object', 'description': 'prompt, quality, seconds, aspect, seed, pass'}
    # Plain strings: the store checks lengths and content and says where a value is wrong.
    title = text = {'type': 'string'}
    ids = string(13000, pattern=IDS_PATTERN)
    scope = enum(('card', 'segment', 'downstream'), default='card')
    cards = array(identity, 1, 200)
    link_fields = dict(use=enum(LINK_USES), order=number(-1e7, 1e7), at=number(0, 3600),
                       mode=enum(('reference', 'original')), voice_only={'type': 'boolean'})
    if name == 'list':
        return obj(dict(project=identity))
    if name == 'create':
        return obj(dict(title=title, project=identity, episode=identity, ref=key))
    if name == 'read':
        # types and region are read in the handler, which names the part that is wrong.
        return obj(dict(cards=ids, types=string(64, pattern=r'^[a-z,]+$'), segment=identity,
                        region=string(64, pattern=r'^[-0-9.,]+$', description='x,y,w,h'), after=identity,
                        limit=number(0, 200, integer=True, default=50), detail=enum(('full', 'brief'), default='full')))
    if name == 'results':
        return obj(dict(cards=ids))
    if name == 'wait':
        return obj(dict(cursor=number(0, 2**53 - 1, integer=True), wait=number(0, WAIT_MOST, default=WAIT_MOST)), ('cursor',))
    if name == 'add_card':
        # A card's and a link's other fields are the store's to check (it names the one it refuses); locking a card,
        # and a link's order and time, are update_card's and link's.
        card = {'type': 'object', 'required': ['type'], 'properties': dict(
            type=enum(CARD_TYPES), title=title, text=text, settings=settings, ref={'type': 'string', 'description': 'cast:<id>, work:<library_id>'})}
        link = {'type': 'object', 'required': ['use'], 'description': 'from or to: the other card',
                'properties': {'from': identity, 'to': identity, 'use': link_fields['use']}}
        return obj(dict(revision=revision, card=card, links={'type': 'array', 'items': link, 'maxItems': 64}, near=identity, segment=identity, ref=key),
                   ('revision', 'card'))
    if name == 'link':
        return obj(dict({'revision': revision, 'from': identity, 'to': identity, 'ref': key}, **link_fields),
                   ('revision', 'from', 'to', 'use'))
    if name == 'update_card':
        fields = obj(dict(title=nullable(title), text=nullable(text), settings=nullable(settings),
                          locked={'type': 'boolean'}, current=nullable(identity)))
        return obj(dict(revision=revision, card=identity, set=fields, ref=key), ('revision', 'card', 'set'))
    if name == 'change':
        # Each operation's fields are the store's to check; it answers with the operation's path.
        operation = {'type': 'object', 'required': ['op'], 'properties': {'op': enum(CHANGE_OPERATIONS)}}
        return obj(dict(revision=revision, operations=dict(type='array', items=operation, minItems=1), ref=key), ('revision', 'operations'))
    if name == 'propose':
        item = obj(dict(note=string(500), ops=dict(type='array', items={'type': 'object'}), run=obj(dict(cards=cards, scope=scope), ('cards',))),
                   ('note',))
        return obj(dict(revision=revision, items=array(item, 1, 64), summary=string(500), ref=key), ('revision', 'items'))
    if name == 'proposals':
        return obj(dict(proposal=identity, state=enum(('all', 'open'), default='all')))
    if name == 'waiting':
        return obj({})
    if name == 'plan':
        return obj(dict(cards=cards, scope=scope), ('cards',))
    if name == 'run':
        return obj(dict(revision=revision, cards=cards, scope=scope, ref=key), ('revision', 'cards'))
    raise KeyError(name)


# Errors -------------------------------------------------------------------------------------------------------
class CanvasProblem(Exception):
    """A canvas error in the Agent API's vocabulary, with the sentence and the next step said here. The handler
    answers it itself (status and view), the way routes.py answers a JobError."""

    def __init__(self, code, message, next_action, *, details=(), extra=None):
        super().__init__(message)
        self.code, self.message = code, message
        from . import errors
        self.status = errors.ERRORS[code][0]
        self.next_action, self.rows, self.extra = next_action, list(details), dict(extra or {})

    def view(self):
        from . import errors
        value = errors.build(self.code, validation=True, details=self.rows, message=self.message, next_action=self.next_action)
        if self.code == 'busy':
            # The shared busy words are about the job queue and the image queue; here another run is starting.
            for name in errors.REASON_KEYS:
                value.pop(name, None)
            value.update(message=self.message, next=self.next_action, details=[], retry_after_seconds=1)
        value.update(self.extra)
        return value


def problem(error):
    """The Agent API error for a canvas_store.CanvasError."""
    from . import errors
    from .schema import diagnostic
    code = error.code
    if code == 'stale_revision':
        return CanvasProblem('canvas_changed', errors.ERRORS['canvas_changed'][2], errors.ERRORS['canvas_changed'][3],
                             extra=dict(current_revision=error.revision, changed=getattr(error, 'changed', None)))
    if code == 'not_found':
        return CanvasProblem('not_found', 'The canvas does not exist.', 'List canvases with GET /freevideo/agent/v1/canvases and use an id from the list.')
    if code == 'idempotency_conflict':
        return CanvasProblem('idempotency_conflict', errors.ERRORS[code][2], errors.ERRORS[code][3])
    if code == 'busy':
        return CanvasProblem('busy', 'Another run on this canvas is starting.',
                             'Send the same request again, with the same ref, in a second: it is not started twice.')
    if code == 'not_ready':
        return CanvasProblem('not_ready', 'Cards cannot be run from the canvas in this installation yet.',
                             'Tell the user; reading and changing the canvas still work.')
    # invalid, too_large, link_refused and whatever the store refuses for its content: say where and what it takes.
    # The store's sentences name limits and field kinds, never a value that was sent.
    path = named(error.path) if isinstance(getattr(error, 'path', None), str) else ''
    reason = getattr(error, 'reason', None)
    expected = error.message if code == 'invalid' else '%s%s' % (error.message, ' (%s)' % reason if isinstance(reason, str) else '')
    row = diagnostic(path, expected, None)
    row.pop('got')
    if code == 'invalid':
        row.update(message='%s must be %s.' % (row['path'], expected))
    else:
        row.update(message=expected, next='Change the request so that it holds: ' + expected)
    row = {k: v for k, v in row.items() if k != '_safe'}
    if code == 'link_refused' and reason in ('unknown_card', 'self_link', 'cycle'):
        row['reason'] = reason           # the same stable words the page gets for a link the store refuses
    return CanvasProblem('invalid_request', row['message'], row['next'], details=[row])


# Path parts an answer may name: indexes and the field names of the request and of what the store checks. Any other
# part came from the request (an unknown key) and is said as <unknown>, so no request text goes back in an error.
NAMED = frozenset(('operations', 'ops', 'items', 'run', 'note', 'summary', 'card', 'cards', 'links', 'link', 'set', 'segment',
                   'segments', 'settings', 'from', 'to', 'port', 'id', 'type', 'rect', 'x', 'y', 'w', 'h', 'z', 'title', 'text',
                   'locked', 'current', 'ref', 'versions', 'flag', 'legacy', 'use', 'order', 'at', 'mode', 'voice_only', 'production',
                   'revision', 'near', 'scope', 'key', 'base_revision', 'version', 'prefix', 'autonomy', 'types', 'region', 'after'))


def named(path):
    return '/'.join(part if part == '' or part.isdigit() or part in NAMED else '<unknown>' for part in path.split('/'))


def agent_key(client, ref):
    """The store's idempotency key for an agent's ref: its own space, apart from the page's keys and from another
    agent that happens to pick the same ref. Without a ref every request is its own change."""
    if ref is None:
        return 'a.' + uuid.uuid4().hex
    return 'a.' + hashlib.sha256(('%s\n%s' % (client, ref)).encode('utf-8')).hexdigest()[:40]


def for_agent(results):
    """Results as an agent uses them: the job or saved work behind each version by the id its other tools take,
    without the page's own addresses (those need the page's session, not the token)."""
    rows = []
    for row in results['results']:
        versions = []
        for version in row['versions']:
            item = {name: value for name, value in version.items() if name not in ('poster', 'video', 'image', 'preview', 'work')}
            refs = [version.get('ref'), version.get('work')]
            for ref in refs:
                if isinstance(ref, str) and ref.startswith('job:'):
                    item['job'] = ref[4:]
                elif isinstance(ref, str) and ref.startswith('work:'):
                    item['library_id'] = ref[5:]
            versions.append(item)
        rows.append(dict(row, versions=versions))
    return dict(results, results=rows)


# Routes -------------------------------------------------------------------------------------------------------
def register(routes, *, prefix, guarded, reply, body, query, server):
    """Add the canvas routes to the Agent API. `guarded` is routes.py's wrapper (token, contract, session record);
    `body` and `query` read the checked request."""
    from .. import canvas_ops
    from ..canvas_store import CanvasError

    def operations(request):
        canvases = getattr(server, '_freevideo_canvas', None)
        if canvases is None:
            raise CanvasProblem('not_ready', 'The canvas is not available in this installation.',
                                'Tell the user; the other tools still work.')
        # Messages to the pages and waits run on the server's loop.
        canvases.loop = asyncio.get_running_loop()
        return canvas_ops.shared(canvases)

    def split(value):
        return value.split(',') if value else None

    def types_of(value):
        found = split(value)
        if found is not None and not set(found) <= set(CARD_TYPES):
            raise CanvasError('invalid', 'card types separated by commas: ' + ', '.join(CARD_TYPES), path='/types')
        return found

    def region_of(value):
        if value is None:
            return None
        try:
            x, y, w, h = (float(part) for part in value.split(','))
        except ValueError:
            raise CanvasError('invalid', 'four numbers x,y,w,h', path='/region') from None
        if not all(abs(n) <= 1e7 for n in (x, y, w, h)) or w <= 0 or h <= 0:
            raise CanvasError('invalid', 'four numbers x,y,w,h within 10000000, w and h above 0', path='/region')
        return dict(x=x, y=y, w=w, h=h)

    async def call(request, operation):
        ops = operations(request)
        canvas = request.match_info.get('id')
        client = request.get('agent_client') or 'HTTP client'
        by = 'agent:' + client
        if operation in ('list', 'read', 'results', 'wait', 'proposals', 'waiting'):
            asked = query(request)
            if operation == 'proposals':
                if asked.get('proposal'):
                    return await asyncio.to_thread(ops.proposal, canvas, asked['proposal'])
                return await asyncio.to_thread(lambda: ops.proposal_list(canvas, open_only=asked.get('state') == 'open'))
            if operation == 'waiting':
                return await asyncio.to_thread(ops.waiting, canvas)
            if operation == 'list':
                return await asyncio.to_thread(ops.list, asked.get('project'))
            if operation == 'read':
                types, region = types_of(asked.get('types')), region_of(asked.get('region'))
                return await asyncio.to_thread(lambda: ops.read(
                    canvas, cards=split(asked.get('cards')), types=types, segment=asked.get('segment'),
                    region=region, after=asked.get('after'), limit=asked.get('limit', 50), detail=asked.get('detail', 'full')))
            if operation == 'results':
                return for_agent(await asyncio.to_thread(ops.results, canvas, split(asked.get('cards'))))
            return await ops.wait(canvas, asked['cursor'], min(WAIT_MOST, asked.get('wait', WAIT_MOST)))
        value = dict(await body(request))
        ref = value.pop('ref', None)
        header = request.headers.get('Idempotency-Key')
        if header is not None:
            from . import schema
            schema.validate(schema.REF, header)
        if header and ref and header != ref:
            from . import errors
            raise CanvasProblem('idempotency_conflict', errors.ERRORS['idempotency_conflict'][2], errors.ERRORS['idempotency_conflict'][3])
        key = agent_key(client, header or ref)
        if operation == 'create':
            return await asyncio.to_thread(lambda: ops.create(title=value.get('title'), project=value.get('project'),
                                                              episode=value.get('episode')))
        if operation == 'plan':
            return await asyncio.to_thread(ops.plan, canvas, value['cards'], value.get('scope', 'card'))
        revision = value.pop('revision')
        if operation == 'change':
            return await asyncio.to_thread(lambda: ops.change(canvas, revision, key, value['operations'], by=by))
        if operation == 'add_card':
            # The card's id and place are made up here: placed where no card lies, never on another one.
            for field in ('id', 'rect'):
                if isinstance(value['card'], dict) and field in value['card']:
                    raise CanvasError('invalid', 'absent: the id and the place of a new card are chosen for it', path='/card/' + field)
            return await asyncio.to_thread(lambda: ops.add_card(canvas, revision, key, value['card'], value.get('links', []),
                                                                by=by, near=value.get('near'), segment=value.get('segment')))
        if operation == 'link':
            try:
                return await asyncio.to_thread(lambda: ops.link(canvas, revision, key, value, by=by))
            except CanvasError as error:
                raise canvas_ops.renamed(error, {'/link/from/card': '/from', '/link/to/card': '/to', '/link': ''}) from None
        if operation == 'update_card':
            return await asyncio.to_thread(lambda: ops.update_card(canvas, revision, key, value['card'], value['set'], by=by))
        if operation == 'run':
            return await asyncio.to_thread(lambda: ops.run(canvas, revision, key, value['cards'], value.get('scope', 'card'), by=by))
        if operation == 'propose':
            return await asyncio.to_thread(lambda: ops.propose_or_apply(canvas, revision, key[:100], value['items'], by=by,
                                                                        summary=value.get('summary')))
        raise KeyError(operation)

    def handler(operation):
        async def handle(request):
            try:
                answer = await call(request, operation)
            except CanvasError as error:
                refused = problem(error)
            except CanvasProblem as error:
                refused = error
            else:
                return reply(answer, 201 if operation in CREATED else 200)
            return reply({'error': refused.view()}, refused.status)
        return guarded(handle)

    for operation, (method, suffix, _) in CANVAS_OPERATIONS.items():
        getattr(routes, method.lower())(prefix + suffix)(handler(operation))
