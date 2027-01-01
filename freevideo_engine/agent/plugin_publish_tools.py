"""The AI's plugin publishing tools (internal; only with FREEVIDEO_PLUGINS=1).

freevideo_github_login, freevideo_plugin_status, freevideo_plugin_publish, freevideo_plugin_update and
freevideo_plugin_unpublish run plugin_publishing.Publisher; freevideo_plugin_port_check runs plugin_port.check (read-only,
without the sign-in). Publishing and stopping wait for the person: the first call
writes a confirmation (type confirm, action publish or unpublish) into the work conversation and answers
needs_confirmation; the page shows the confirmation card from GET .../plugins/publishing/preview; the person's approval
lets exactly that content through once, so a changed plugin is asked about again. Without approval nothing is uploaded.
The sign-in card reads GET .../plugins/publishing/login while a sign-in is waiting.
"""
from __future__ import annotations

import asyncio
import secrets
import threading

from .schema import PUBLISH_BY_PERSON

# Whether the page shows cards for a sign-in and an approval an assistant starts. It has none yet: a publish approval would
# land on the card that asks about starting a film, and publishing is public. While this is False every tool that signs in or
# changes what is public is refused before anything happens (nothing asked in the conversation, nothing sent); the person
# does it with the page's own keys, which do not come through here (plugin_publish_page). Opening it needs those cards first.
ASSISTANT_CARDS = False
BY_PERSON = frozenset(('login', 'publish', 'update', 'unpublish'))

PROBLEMS = {
    # code: (HTTP status, retryable, what the AI does next)
    'needs_login': (409, False, 'Call freevideo_github_login, wait until signed_in, then repeat the call.'),
    'login_failed': (409, False, 'Start the sign-in again with freevideo_github_login.'),
    'remote_changed': (409, False, 'Tell the person in one sentence that the repository on GitHub was changed elsewhere and nothing was sent; whether to publish over it is theirs to choose, with the keys on the page.'),
    'workflows_there': (409, False, 'Tell the person in one sentence to delete the folder .github/workflows in the repository on GitHub; nothing was sent.'),
    'no_repository_name': (409, False, 'Tell the person in one sentence that GitHub did not make the repository; the plugin needs another name.'),
    'repository_taken': (409, False, 'Tell the person in one sentence; the name is theirs to choose on the page.'),
    'bad_repository_name': (422, False, 'Tell the person in one sentence; the name is theirs to choose on the page.'),
    'already_published': (409, False, 'Publish an update with freevideo_plugin_publish instead.'),
    'unavailable': (409, False, 'Tell the person in one sentence that publishing is not available in this version.'),
    'git_missing': (409, False, 'Tell the person in one sentence that publishing needs Git: install it, restart FreeVideo, then publish.'),
    'offline': (503, True, 'Wait a minute and repeat the call; if it fails again, tell the person in one sentence.'),
    'busy': (503, True, 'Wait a minute and repeat the call; if it fails again, tell the person in one sentence.'),
    'github_failed': (502, True, 'Repeat the call once; if it fails again, tell the person in one sentence.'),
    'nothing_new': (409, False, 'Tell the person nothing changed since the published version; do not publish again.'),
    'not_published': (409, False, 'Publish it first with freevideo_plugin_publish.'),
    'not_owner': (409, False, 'Only the owner of an id can publish it: use an id that starts with the signed-in GitHub account (<login>/<name>), then publish again.'),
    'removed': (409, False, 'Tell the person in one sentence; do not repeat the call.'),
    'unreadable_files': (422, False, 'Remove or replace the files named in the message (a text file of an unusual kind may be named in plugin.json under files instead), then repeat the call.'),
    'key_in_files': (422, False, 'Take the key out of the files named in the message: the plugin asks the person for it in its settings. Never show the key. Then repeat the call.'),
    'example_missing': (422, False, 'Add the example file to the plugin folder or take it out of plugin.json, then repeat.'),
    'bad_fonts': (422, False, 'Each font file needs a row in fonts of plugin.json with a licence that lets it be passed on and that licence\'s text in the plugin; do what the message says. When the licence cannot be found, take the file out and draw with a font the plugin downloads (plugin-make, "Video, audio and pictures"). Then repeat.'),
    'bad_version': (422, False, 'Fix the version in plugin.json as the message says, then repeat.'),
    'bad_permissions': (422, False, 'Set permissions in plugin.json to what the plugin does (network, files, commands), then repeat.'),
    'not_a_plugin': (422, False, 'Fix plugin.json as the message says, then repeat.'),
    'bad_highlights': (422, False, 'Send 1 to 3 highlights of at most 16 Chinese characters or 32 letters each, then repeat.'),
    'bad_workflows': (422, False, 'Fix the example workflow as the message says, or have one written: try each node with example true and no picture, video or sound in inputs. Then repeat.'),
    'bad_usage': (422, False, 'Fix usage in plugin.json as the message says, then repeat.'),
    'based_on': (422, False, 'Take based-on out of plugin.json or name a published version, then repeat.'),
    'not_accepted': (422, False, 'Fix plugin.json as the message says, then repeat.'),
    'bad_kinds': (422, False, 'Set kinds in plugin.json to what the plugin adds (feature, setting, model, node), then repeat.'),
    'unknown_licence': (422, False, 'Name the plugin\'s licence in plugin.json by its SPDX id (like "licence": "MIT"), then repeat.'),
    'licence_not_listed': (409, False, 'Tell the person in one sentence; never change the licence yourself: that is its author\'s to decide.'),
    'on_page': (409, False, PUBLISH_BY_PERSON),
    'no_plugin': (404, False, 'Use the id of a plugin on this computer.'),
}


def error_codes():
    """errors.ERRORS rows for the publishing problems: plugin_<code>."""
    return {'plugin_' + code: (status, retryable, 'The plugin could not be published or changed.', step)
            for code, (status, retryable, step) in PROBLEMS.items()}


def _job_error(problem):
    from .jobs import JobError
    files = problem.details.get('files')
    sentence = problem.sentence + (' ' + ', '.join(files) if files else '')
    return JobError('plugin_' + problem.code, sentence, show=True)


class Tools:
    def __init__(self, publisher, sessions):
        self.publisher, self.sessions = publisher, sessions
        self.previews = {}
        self.lock = threading.Lock()

    def ask(self, sid, action, question):
        """confirm() for Publisher: returns once the person approved this exact preview; asks otherwise."""
        def confirm(preview):
            from .jobs import JobError
            digest = preview['digest']
            self.previews[digest] = preview
            store = self.sessions()
            if store is None or sid is None:
                raise JobError('page_required', 'Publishing needs the FreeVideo conversation open')
            with self.lock:
                row = store.confirmation(sid, digest)
                if row is not None and row['state'] == 'approved' and store.use_approval(sid, row['id']):
                    return
                if row is not None and row['state'] == 'declined':
                    raise JobError('declined_by_user', 'The user declined this operation')
                if row is None or row['state'] != 'asked':
                    row = store.append(sid, dict(
                        type='confirm', id='cf' + secrets.token_hex(5), state='asked', action=action, digest=digest,
                        question=question % preview, plugin=dict(id=preview['id'], card=preview['card'], preview=digest)),
                        by='system')
            raise JobError('needs_confirmation', 'Waiting for the user', details=[dict(confirm=row['id'])])
        return confirm

    async def run(self, function, *args, **kw):
        from ..plugin_publishing import Problem
        try:
            return await asyncio.to_thread(function, *args, **kw)
        except Problem as problem:
            raise _job_error(problem) from None


def add_routes(routes, *, prefix, contract, guarded, reply, body, query_key, sessions, publisher):
    from .jobs import JobError
    tools = Tools(publisher, sessions)

    def port_check(url):
        from .. import plugin_port
        # Without the person's sign-in, which is for publishing alone: public projects are read without it.
        return plugin_port.check(url, request=publisher.request, root=publisher.plugins_root)

    def handler(operation):
        async def handle(request):
            if operation in BY_PERSON and not ASSISTANT_CARDS:
                raise JobError('plugin_on_page', 'The person signs in and publishes with the keys on the page.', show=True)
            if operation == 'status':
                return reply(await tools.run(publisher.status, request[query_key].get('id')))
            if operation == 'port_check':
                return reply(await asyncio.to_thread(port_check, request[query_key].get('url')))
            if operation == 'login':
                value = await body(request)
                if value.get('wait'):
                    return reply(await tools.run(publisher.login_wait))
                return reply(await tools.run(publisher.login_start))
            value = await body(request)
            plugin_id = '%s/%s' % (request.match_info['owner'], request.match_info['name'])
            sid = request.get('agent_session')
            if operation == 'unpublish':
                confirm = tools.ask(sid, 'unpublish', 'Stop sharing %(name)s?')
                return reply(await tools.run(publisher.unpublish, plugin_id, confirm=confirm))
            confirm = tools.ask(sid, 'publish', 'Publish %(name)s %(version)s?')
            return reply(await tools.run(publisher.publish, plugin_id, confirm=confirm, readme=value.get('readme'),
                                         notes=value.get('notes'), update=operation == 'update',
                                         sentence=value.get('sentence'), highlights=value.get('highlights')), 201)
        return guarded(handle)

    for operation, (method, suffix, _) in contract.PLUGIN_PUBLISH_OPERATIONS.items():
        getattr(routes, method.lower())(prefix + suffix)(handler(operation))

    # What the page's cards show: the waiting sign-in, and the content a confirmation asks about.
    async def login_card(request):
        # step: 'code' while the sign-in code waits, 'done' after - the page then goes back to the confirm card.
        pending = publisher._login
        step = 'code' if pending is not None else 'done'
        return reply(dict(step=step, waiting=step != 'done', user_code=pending.get('user_code') if pending else None,
                          verification_uri=pending.get('verification_uri') if pending else None))

    async def preview(request):
        found = tools.previews.get(request[query_key].get('digest'))
        if found is None:
            raise JobError('not_found', 'No such preview')
        return reply(found)

    routes.get(prefix + '/plugins/publishing/login')(guarded(login_card))
    routes.get(prefix + '/plugins/publishing/preview')(guarded(preview))
    return tools
