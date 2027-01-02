"""Local ComfyUI queue adapter and optional background-chain routes."""
import asyncio
import json
import logging
import math
import os
from pathlib import Path, PurePosixPath
import platform
import re
import ssl
import time
from urllib import error, request

from .chain_runner import ChainRunner
from . import chain_plan, chain_store, slept
from .prompt_vlm.rules import PROMPT_CHARS
from .chain_errors import host_unavailable_body, refusal

RUNNER = None
CONTINUE_INPUTS = {'after': 'continue_from', 'before': 'continue_to'}


def _generate_inputs():
    """A host's input schema where none is given: nothing (EngineChainHost.schema has the page service's)."""
    return {}


def seconds_for_frames(frames, minimum=1.625, maximum=chain_plan.MAX_SECONDS, step=.1):
    """Pick a legal duration inside the requested VAE cell, below its upper edge."""
    from .geometry import geometry
    value = (frames - .5) / 24
    if step is not None and step > 0:
        value = round(math.floor(value / step) * step, 10)
    if minimum is not None:
        value = max(minimum, value)
    if maximum is not None:
        value = min(maximum, value)
    if geometry(seconds=value)['frames'] != frames:
        raise ValueError('Block frames cannot be represented by the node duration input')
    return value


class ComfyHost:
    continuation_inputs = (*CONTINUE_INPUTS.values(), 'voice_reference', 'hide_tail')
    # Inputs a continued part drops. The media panel and references stay: the Generate node keeps their pictures.
    media_inputs = ('first', 'last', 'conditioning')

    def __init__(self, server):
        self.server = server

    concurrent = False

    @staticmethod
    def _media(prompt, node):
        """The inputs of the media panel linked to a Generate node, or None."""
        link = prompt[node]['inputs'].get('media')
        if not (isinstance(link, list) and len(link) == 2 and link[0] in prompt):
            return None
        media = prompt[link[0]]
        if not isinstance(media, dict) or media.get('class_type') != 'FreeVideoMedia':
            return None
        return media.setdefault('inputs', {})

    @staticmethod
    def _one_voice(inputs):
        """Whether the panel holds exactly one reference sound: a continued part takes one, and with several the
        first part keeps them all as before."""
        from .comfy_assets import voices
        return len(voices(inputs.get('assets'))) + (inputs.get('reference_audio') is not None) == 1

    @staticmethod
    def _gone(row):
        """Whether a panel row's file is no longer in the input folder."""
        from . import host
        try:
            return not (Path(host.folders().get_input_directory()) / row['file']).is_file()
        except ImportError:
            return False  # no page service: nowhere to look

    def part_media(self, prompt, node, begin, seconds, *, final=True, hidden=0):
        """What of the media is for the part that shows `seconds` of the video from `begin` on. `final`: the video ends with it.
        `hidden`: the frames the joined video leaves out of the end of its last part."""
        from .comfy_assets import part_assets
        inputs = ComfyHost._media(prompt, node)
        assets = inputs.get('assets') if inputs is not None else None
        if isinstance(assets, str):
            inputs['assets'] = part_assets(assets, begin, seconds, final=final, hidden=hidden)
        if not final:
            for own in filter(None, (prompt[node]['inputs'], inputs)):
                own.pop('last', None)

    def continued(self, prompt, node, voice=False, whole=None, foreign=False):
        """A continued part's media panel keeps only the references it uses (prompt is this submission's copy), the
        recording of the one character who speaks in it (continued_voice.one_voice, `whole` too), and else with voice the
        one reference sound (chain_runner.voice_part); on NVIDIA all its sounds where one would not do
        (continued_voice.all_sounds, `foreign` too). The prompt names no recording that is not sent."""
        from .comfy_assets import references_in_use
        from .continuation import references_supported
        from .continued_voice import all_sounds, one_voice, unvoiced
        inputs, own, given, sent = ComfyHost._media(prompt, node), prompt[node]['inputs'], None, []
        text = own.get('text')
        if isinstance(text, str):
            # Only a part that is asked for a voice can take one (inputs below).
            rows = references_in_use((inputs or {}).get('assets'))
            if own.get('voice_reference') is not True:
                text = unvoiced(text)
            elif references_supported():
                socket = [dict(file='socket.wav', socket=True)] if (inputs or {}).get('reference_audio') is not None else []
                text, sent = all_sounds(text, rows + socket, whole, foreign=foreign)
            else:
                text, given = one_voice(text, rows, whole)
                sent = [given] if given is not None else []
            if any(not row.get('socket') and ComfyHost._gone(row) for row in sent):
                text, sent = unvoiced(text), []
        # With several people the one sound may be somebody's who does not speak here.
        voice = (inputs is not None and not sent and voice and ComfyHost._one_voice(inputs)
                 and len(set(re.findall(r'<Subject (\d+)> is ', whole or str(text)))) < 2)
        if isinstance(text, str) and not voice:
            own['text'] = text
        if inputs is None:
            return
        # A last frame is still here only in the part the video ends with (part_media).
        for name in ('first', *(() if references_supported() else ('last',)), *(() if voice or any(row.get('socket') for row in sent) else ('reference_audio',))):
            inputs.pop(name, None)
        if isinstance(inputs.get('assets'), str):
            from .comfy_assets import continued_assets
            inputs['assets'] = continued_assets(inputs['assets'], voice=voice, sounds=sent)

    def voice_waits(self, prompt, node):
        """A first part without a spoken line leaves the one reference sound to the parts that speak."""
        inputs = ComfyHost._media(prompt, node)
        if inputs is None or not ComfyHost._one_voice(inputs):
            return
        inputs.pop('reference_audio', None)
        if isinstance(inputs.get('assets'), str):
            from .comfy_assets import without_voices
            inputs['assets'] = without_voices(inputs['assets'])
        own = prompt[node]['inputs']
        if isinstance(own.get('text'), str):
            from .chain_store import VOICE_TAG
            own['text'] = VOICE_TAG.sub('', own['text'])

    def schema(self):
        """The All-in-One node's inputs by name, as this host runs it."""
        return _generate_inputs()

    def join_options(self):
        """Extra join_outputs keywords of this host."""
        return {}

    def inputs(self, block_inputs):
        schema = self.schema()
        values = {key: block_inputs[key] for key in ('text', 'seed')}
        if 'frames' in schema:
            values['frames'] = block_inputs['frames']
        else:
            seconds = schema.get('seconds')
            values['seconds'] = seconds_for_frames(block_inputs['frames'],
                getattr(seconds, 'min', 1.625), getattr(seconds, 'max', chain_plan.MAX_SECONDS), getattr(seconds, 'step', .1))
        independent = os.environ.get('FREEVIDEO_CHAIN_INDEPENDENT') == '1'
        for key, name in CONTINUE_INPUTS.items():
            # Each direction is filled once the node offers its input.
            if name in schema:
                values[name] = '' if independent else block_inputs[key]
        # A part that plays its range of a sound used as is takes no first frame of the film, no voice
        # reference and no hidden tail: the engine declines all three for it (generate.py).
        original = bool(block_inputs.get('original_audio'))
        if original and 'first_frame_reference' in schema:
            values['first_frame_reference'] = False
        if 'voice_reference' in schema and values.get('continue_from') and not original:
            values['voice_reference'] = True
        if ('hide_tail' in schema and not independent and not original
                and block_inputs.get('index', 0) < block_inputs.get('count', 0) - 1 and continuation_supported()):
            # Only a backend that continues videos makes the extra tail frames; others ignore the option.
            values['hide_tail'] = True
        return values

    def work_exists(self, path):
        from . import host
        folder_paths = host.folders()
        root = Path(folder_paths.get_output_directory()).resolve()
        output = (root / path).resolve()
        return output.is_relative_to(root) and output.is_file()

    def work_missing(self, path):
        """Whether there surely is no such file: one that cannot be looked at counts as there. So does every file of a drive
        that is busy or unplugged: then the folder of all videos is away too."""
        from . import host
        root, path = Path(host.folders().get_output_directory()), Path(path)
        try:
            (root / path).stat()
        except (FileNotFoundError, NotADirectoryError):
            try:
                return (root / path.parts[0] if len(path.parts) > 1 else root).is_dir()
            except OSError:
                return False
        except (OSError, ValueError):
            pass
        return False

    def submit(self, prompt_id, prompt, extra_data):
        from . import host
        try:
            args = host.cli_args()
        except ImportError:
            args = None
        address = getattr(self.server, 'address', None) or getattr(args, 'listen', None) or '127.0.0.1'
        port = getattr(self.server, 'port', None) or getattr(args, 'port', None) or 8188
        address = address.split(',')[0].strip('[]')
        address = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(address, address)
        if ':' in address:
            address = '[' + address + ']'
        tls = bool(getattr(args, 'tls_keyfile', None))
        url = '%s://%s:%s/prompt' % ('https' if tls else 'http', address, port)
        body = dict(prompt=prompt, prompt_id=prompt_id, extra_data=extra_data)
        if extra_data.get('client_id') is not None:
            body['client_id'] = extra_data['client_id']
        message = request.Request(url, data=json.dumps(body).encode('utf-8'),
                                  headers={'Content-Type': 'application/json'}, method='POST')
        # This request belongs to our own server, even with an inherited proxy.
        handlers = [request.ProxyHandler({})]
        if tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            handlers.append(request.HTTPSHandler(context=context))
        opener = request.build_opener(*handlers)
        try:
            with opener.open(message, timeout=30) as response:
                response.read()
        except error.HTTPError as failure:
            if failure.code != 400:
                raise
            try:
                value = json.loads(failure.read())
                parts = [(value.get('error') or {}).get('message') or 'Prompt validation failed']
                first = next(iter((value.get('node_errors') or {}).values()), None)
                if first:
                    parts.append(json.dumps(first, ensure_ascii=False))
                raise RuntimeError('; '.join(parts)) from None
            except (ValueError, TypeError, AttributeError):
                raise RuntimeError('Prompt validation failed') from None

    def status(self, prompt_id):
        queue = self.server.prompt_queue
        running, pending = queue.get_current_queue()
        from . import comfy_queue
        for rows, state in ((running, 'running'), (pending, 'pending')):
            if comfy_queue.has(rows, prompt_id):
                return dict(state=state, error=None, output=None)
        history = queue.get_history(prompt_id=prompt_id).get(prompt_id)
        if history is None:
            return dict(state='missing', error=None, output=None)
        status = history.get('status')
        outputs = history.get('outputs') or {}
        output = None
        for node in outputs.values():
            summaries = node.get('freevideo_summary') or []
            if summaries:
                output = summaries[0].get('video')
                break
            for row in node.get('videos', node.get('images', [])):
                if row.get('type') == 'output' and row.get('filename', '').lower().endswith('.mp4'):
                    output = str(PurePosixPath(row.get('subfolder', '')) / row['filename'])
                    break
        if status and status.get('status_str') == 'success' or status is None and outputs:
            return dict(state='success', error=None, output=output)
        messages = (status or {}).get('messages', [])
        if any(comfy_queue.message_name(row) == 'execution_interrupted' for row in messages):
            return dict(state='interrupted', error=None, output=None)
        message = next((comfy_queue.message_data(row).get('exception_message') for row in messages
                        if comfy_queue.message_name(row) == 'execution_error'), None)
        return dict(state='error', error=message or 'Prompt execution failed', output=None)

    def cancel(self, prompt_id, node):
        return self.server.prompt_queue.cancel(prompt_id, node)

    def join(self, record, cancelled):
        try:
            from .chain_join import join_outputs
        except ImportError:
            raise RuntimeError('Joining is not available in this version') from None
        planned = record.get('plan')
        blocks = chain_store.leading_blocks(record)
        shown = {'progress': record['join_progress']} if record.get('join_progress') is not None else {}
        # A planned chain shows exactly the requested length: what the last block made beyond it is left out.
        frames = planned['frames'] if planned and not planned['single'] and len(blocks) == len(record['blocks']) else None
        if record.get('original_audio') is not None:
            # The original selection replaces every part's sound: seam leads and voice levels do not apply.
            from .original_audio_chain import joined_info
            info = joined_info(record, blocks)
            frames = ((info['end_sample'] - info['start_sample']) * 24 + info['sample_rate'] - 1) // info['sample_rate']
            if len(blocks) < len(record['blocks']):
                frames = sum(block['new_frames'] for block in blocks)
            return join_outputs([block['output'] for block in blocks], record['id'], cancelled,
                                frames=frames, replace=record.get('output'), original_audio=info, **shown,
                                **self.join_options())
        kept = {'leads': record['lead_reader'], 'expected_seams': record.get('expected_seams')} \
            if record.get('lead_reader') is not None else {}
        if kept and record.get('allow_unrepaired'):
            # The runner joins a seam whose sound record is missing the ordinary way and names it.
            kept.update(allow_unrepaired=True, result=record.get('join_result'))
        from .chain_level import voiced
        # Parts with spoken lines keep their voice level and fullness to the first part's.
        speaking = [voiced(block.get('inputs', {}).get('text')) for block in blocks]
        return join_outputs([block['output'] for block in blocks], record['id'], cancelled,
                            frames=frames, replace=record.get('output'), speaking=speaking,
                            **shown, **kept, **self.join_options())

    def split_texts(self, value, cancelled):
        """One description per part from the local prompt model: (parts, None), (parts, 'spread') when the story was
        spread over more parts than it fills, or (None, reason)."""
        service = getattr(self.server, '_freevideo_prompt_vlm', None)
        if service is None:
            return None, 'unavailable'
        # A rewrite or a single video the user started a moment ago finishes first; busy is said only after
        # ten minutes of waiting. Up to ten minutes waiting plus fifteen splitting hold the runner thread; there
        # is one active chain, so nothing else waits behind it.
        waited = slept.Awake()
        while True:
            try:
                job = service.start('split', value)['job']
            except ValueError as failure:
                if str(failure) != 'busy' or waited() > 600 or cancelled():
                    too_long = str(failure) == 'invalid_prompt' and len(value.get('text') or '') > PROMPT_CHARS
                    return None, 'too_long' if too_long else {'model_missing': 'model_missing', 'busy': 'busy',
                                                              'context_length': 'too_long'}.get(str(failure), 'failed')
                time.sleep(2)
                continue
            parts, reason = self._split_job(service, job, cancelled)
            if reason != 'busy' or waited() > 600 or cancelled():
                return parts, reason
            time.sleep(2)

    def _split_job(self, service, job, cancelled):
        clock = slept.Awake()
        while True:
            try:
                row = service.status(job)
            except ValueError:
                return None, 'failed'
            phase = row.get('phase')
            if phase == 'complete':
                return row.get('parts'), 'spread' if row.get('spread') is True else None
            if phase in ('failed', 'cancelled'):
                error = row.get('error')
                return None, ('memory' if error in ('ram_space', 'disk_space') else 'busy' if error == 'busy'
                              else 'unusable' if error == 'split_failed' else 'too_long' if error == 'context_length'
                              else 'failed')
            if phase == 'waiting_gpu':          # other programs hold the card: it goes on by itself, and that time is not its own
                clock = slept.Awake()
            if cancelled() or clock() > 900:
                service.cancel(job)
                stopping = time.monotonic() + 30
                try:
                    while (time.monotonic() < stopping
                           and service.status(job).get('phase') not in ('complete', 'failed', 'cancelled')):
                        time.sleep(.2)
                except ValueError:
                    pass
                return None, 'failed'
            time.sleep(.5)

    def lead(self, output, previous):
        """A finished block's seam sound, read while its record is still in the shared store."""
        from .comfy_continuation import audio_lead_in
        return audio_lead_in(output, previous=previous)

    def lead_check(self, output, previous):
        """(the seam sound, None), or (None, why it could not be read), for the message of a lost seam."""
        from .comfy_continuation import audio_lead_in_checked
        return audio_lead_in_checked(output, previous=previous)


def continuation_directions():
    """'after' and 'before', each once FreeVideoGenerate has the input that carries it, as the host that runs this
    process's chains runs it (ComfyUI's node, or generation.run in the engine executor)."""
    schema = getattr(getattr(RUNNER, 'host', None), 'schema', None)
    schema = schema() if callable(schema) else _generate_inputs()
    return {key for key, name in CONTINUE_INPUTS.items() if name in schema}


def continuation_supported():
    from .continuation import supported
    return supported()[0]


def continuation_preview():
    """Whether a part that continues can be made as a preview first, on this device."""
    from .continuation import previews_supported
    return continuation_supported() and previews_supported()


def continue_seconds():
    """The length a new continuation starts with where this device sets it: short parts on Apple silicon, where
    a full part takes long and often does not fit; None elsewhere, where the page goes by the measured limits."""
    if platform.system() == 'Darwin' and platform.machine().lower() in ('arm64', 'aarch64'):
        return chain_plan.SHORT_CONTINUE_SECONDS
    return None


def continuation_available():
    return 'after' in continuation_directions() and continuation_supported()


def report_fields(chain):
    def source(value):
        if isinstance(value, str):
            return dict(type='block', id=value)
        return dict(type='work') if value is not None else None
    value = dict(index=chain['index'], count=chain['count'],
                 after=source(chain['after']), before=source(chain['before']))
    if chain.get('_dispatch'):
        value['freevideo_dispatch'] = deepcopy_dispatch(chain['_dispatch'])
    return value


def deepcopy_dispatch(dispatch):
    from copy import deepcopy
    return deepcopy({key: dispatch[key] for key in ('task_id', 'executor_id', 'device', 'logical_device')
                     if key in dispatch})


def execution_dispatch(server):
    """Private workers receive context in the prompt, never a second durable runner."""
    if server is None or not os.environ.get('FREEVIDEO_EXECUTOR_DEVICE'):
        return None
    from . import comfy_queue
    running, _ = server.prompt_queue.get_current_queue()
    row = next((row for row in running if comfy_queue.prompt_id(row) == server.last_prompt_id), None)
    return comfy_queue.extra(row).get('freevideo_dispatch') if row is not None else None


def block_context(server, node_id):
    try:
        dispatch = execution_dispatch(server)
        if dispatch is not None:
            chain = dispatch.get('chain_context')
            if dispatch.get('chain_node', str(node_id)) != str(node_id):
                return None
            return dict(chain, _prompt_id=server.last_prompt_id, _remote=True,
                        _dispatch=deepcopy_dispatch(dispatch)) if chain is not None else None
        if RUNNER is not None and server is not None:
            prompt_id = server.last_prompt_id
            chain = RUNNER.context(prompt_id, node_id)
            return dict(chain, _prompt_id=prompt_id) if chain is not None else None
    except Exception:
        pass
    return None


def block_finished(chain, node_id, output, report_id, continuation=None):
    try:
        if chain is not None and chain.get('_remote'):
            from . import host
            data = dict(
                prompt_id=chain['_prompt_id'], task_id=chain['_dispatch']['task_id'],
                node=str(node_id), output=output, report_id=report_id, continuation=continuation)
            dispatch = execution_dispatch(host.server())
            if dispatch is not None:
                dispatch.setdefault('finished', {})[str(node_id)] = data
            host.server().send_sync('freevideo_chain_finished', data)
            return
        if RUNNER is not None and chain is not None:
            # Capture the executing attempt, so a late callback cannot finish a retry.
            RUNNER.finished(chain['_prompt_id'], node_id, output, report_id, continuation)
    except Exception:
        pass


def _exists_in(root):
    root = Path(root).resolve()
    def exists(output):
        path = (root / output).resolve()
        return path.is_relative_to(root) and path.is_file()
    return exists


def hidden_outputs(root):
    try:
        return RUNNER.hidden(_exists_in(root)) if RUNNER is not None else set()
    except Exception:
        return set()


def first_part(identity):
    """The run folder of the part a joined video begins with, or None."""
    try:
        name = RUNNER.first_part_of('FreeVideo/%s/video.mp4' % identity) if RUNNER is not None else None
        if name and name.startswith('FreeVideo/') and name.endswith('/video.mp4'):
            return name[len('FreeVideo/'):-len('/video.mp4')]
    except Exception:
        pass
    return None


def part_videos(identity):
    """The run folders of the parts a joined video was put together from, in order; [] for any other video."""
    try:
        names = RUNNER.parts_of('FreeVideo/%s/video.mp4' % identity) if RUNNER is not None else []
        return [name[len('FreeVideo/'):-len('/video.mp4')] for name in names
                if name.startswith('FreeVideo/') and name.endswith('/video.mp4')]
    except Exception:
        return []


def description(identity):
    """The one description a joined video was divided from ('' when no longer kept), or None."""
    try:
        return RUNNER.description_of('FreeVideo/%s/video.mp4' % identity) if RUNNER is not None else None
    except Exception:
        return None


def segment_identities(identities):
    """The run folders of the hidden part videos that the given creations were joined from: deleting a long video
    takes them with it, in the same undo batch."""
    try:
        if RUNNER is None:
            return []
        outputs = {'FreeVideo/%s/video.mp4' % identity for identity in identities}
        return sorted(name[len('FreeVideo/'):-len('/video.mp4')] for name in RUNNER.segments_of(outputs)
                      if name.startswith('FreeVideo/') and name.endswith('/video.mp4'))
    except Exception:
        return []


def shared_segments(identities, root):
    """The run folders of the part videos another long video is made of too, or one being made needs, when these
    creations are deleted: they stay (`root`: the output folder)."""
    if RUNNER is None:
        return set()
    outputs = {'FreeVideo/%s/video.mp4' % identity for identity in identities}
    return {name[len('FreeVideo/'):-len('/video.mp4')] for name in RUNNER.parts_kept(outputs, _exists_in(root))
            if name.startswith('FreeVideo/') and name.endswith('/video.mp4')}


def needed(identity):
    """Whether a long video being made, or waiting to be, still needs this creation."""
    return RUNNER is not None and RUNNER.needs('FreeVideo/%s/video.mp4' % identity)


def discard_chains(runs):
    """Forget the chain records and seam sound of works deleted for good."""
    try:
        return RUNNER.discard_for(runs) if RUNNER is not None else []
    except Exception:
        logging.warning('[FreeVideo] Could not remove the chain record of a deleted creation.', exc_info=True)
        return []


class _Current:
    """The routes' chain runner while another process holds the chains (chain_lock): RUNNER once this process takes
    them over, until then a clear refusal."""

    def __getattr__(self, name):
        runner = RUNNER
        if runner is None:
            from .chain_lock import retry
            retry()
            runner = RUNNER
        if runner is None:
            from .chain_lock import Unavailable, held_reason
            raise Unavailable(held_reason())
        return getattr(runner, name)


class CannotContinue(ValueError):
    """This installation cannot make one part go on from another; `body` says so to the page."""

    def __init__(self, body):
        super().__init__('Not available')
        self.body = body


def register(host_factory=None):
    """Routes and runner. The package never passes `host_factory`; only a test harness supplies another host."""
    global RUNNER
    from aiohttp import web
    from .host import server as host_server
    from .comfy_bridge import installation, installation_root
    server = host_server()
    if server is None or getattr(server, '_freevideo_chain', False) or os.environ.get('FREEVIDEO_EXECUTOR_DEVICE'):
        return
    fake = host_factory is not None
    from . import host as hosts
    try:
        root = installation_root() if fake else installation()[0]
    except ValueError:
        # FreeVideo's own service opens before the components of a new installation are in: its routes are made now, as
        # none can be added later, and a video in parts can be made in that same session.
        if not hosts.own():
            raise
        root = installation_root()
    from . import chain_lock, setup_under_way
    from .tasks import page_chain

    def make():
        global RUNNER
        made = ChainRunner(Path(root) / 'chains', host, estimate=None, hold=lambda: setup_under_way.held() or page_chain.paused(server),
                           max_parts=getattr(host, 'max_parts', None) if fake else None,
                           min_part_frames=getattr(host, 'min_part_frames', None) if fake else None)
        if fake or hasattr(host, 'executor'):
            host.runner = made
        if hasattr(host, 'executor'):
            host.executor.runner = made
        RUNNER = made
        # Only the process that runs the chains brings earlier versions' misplaced lines in: at startup, or once it
        # takes the chains over from another FreeVideo (chain_lock retries this function then).
        from . import job_record
        job_record.adopt_misplaced(made.store_dir)
        return made
    try:
        chain_lock.acquire(Path(root) / 'chains', retry=make)
        held = None
    except chain_lock.Held as error:
        # FreeVideo runs these chains in another process (without ComfyUI): this ComfyUI leaves them alone until
        # that process ends (the job store and the routes try again when asked).
        logging.warning('[FreeVideo] %s', error)
        held = error
    if fake:
        host = host_factory(server)
    elif hosts.own():
        # FreeVideo's own page service: the parts run in the engine executor, not in a ComfyUI queue.
        from .tasks.engine_chain import EngineChainHost
        from .tasks.engine_executor import shared
        host = EngineChainHost(shared())
    else:
        host = ComfyHost(server)
    if fake:
        logging.warning('[FreeVideo] Test background chain host is enabled')
    # Only the test host may lift the limits on parts, never the package (make, above).
    runner = make() if held is None else _Current()
    server._freevideo_chain = True

    def response(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    async def body(request):
        try:
            value = await request.json()
        except (ValueError, TypeError):
            raise ValueError('A JSON object is required') from None
        if not isinstance(value, dict):
            raise ValueError('A JSON object is required')
        return value

    @server.routes.post('/freevideo/chain/plan')
    async def plan(request):
        try:
            value = await body(request)
            result = chain_plan.plan(
                value.get('seconds'), value.get('single', False), value.get('max_frames'),
                value.get('single_limit_seconds'), value.get('block_seconds'), max_parts=runner.max_parts)
            if not result['single'] and not continuation_supported():
                # A device that cannot continue a video has one block to give: never a plan in parts.
                raise chain_plan.PlanError('device_limit', 'This device cannot generate this length at this size')
            return response({'plan': result})
        except chain_plan.PlanError as failure:
            return response({**failure.details, 'error': str(failure), 'code': failure.code}, 400)
        except ValueError as failure:
            return response({'error': str(failure), 'code': 'invalid'}, 400)

    def refused(failure, invalid_status=400):
        return response(*refusal(failure, invalid_status))

    STORED = (KeyError, ValueError, OSError)

    @server.routes.post('/freevideo/chain/lineage')
    async def lineage(request):
        try:
            value = await body(request)
            works = value.get('works')
            if set(value) != {'works'} or not isinstance(works, list) or len(works) > 16:
                raise ValueError('works must be an array of at most 16 work references')
            result = []
            for work in works:
                if not isinstance(work, dict) or set(work) != {'work'} or not isinstance(work['work'], str):
                    raise ValueError('Each work reference must contain a work path')
                chain_store.reference(work)
                parts, short, known = runner.work_lineage(work['work'])
                result.append(dict(parts=parts, short=short, known=known))
            return response({'lineage': result})
        except (ValueError, OSError) as failure:
            return refused(failure)

    async def begin(value, request=None):
        """The chain made of what the page sends; `request`: its own, None for one that was asked for earlier (later.py)."""
        task = page_chain.take(value)
        if task['view'] and isinstance(value.get('extra_data', {}), dict):
            # Kept with the chain, so each part's queue row and progress message say which view asked: they reach
            # every view, and can come before the task list's entry does.
            value = dict(value, extra_data=dict(value.get('extra_data', {}), freevideo_view=task['view']))
        from .audio_use_request import graph_audio, prepare_chain
        if isinstance(value.get('prompt'), dict) and value.get('node') in value['prompt']:
            if graph_audio(value['prompt'], value['node']):
                from . import host
                folder_paths = host.folders()
                value = await asyncio.to_thread(prepare_chain, value, folder_paths.get_input_directory())
        normalized = chain_store.validate(value)
        if not fake and os.environ.get('FREEVIDEO_CHAIN_INDEPENDENT') != '1':
            missing = {key for row in normalized['blocks'] for key in CONTINUE_INPUTS
                       if row[key] is not None} - continuation_directions()
            if missing:
                raise CannotContinue(host_unavailable_body('after' if 'after' in missing else 'other'))
        chain = await asyncio.to_thread(runner.create, value, True)
        await asyncio.to_thread(page_chain.record, server, runner, chain['id'], task, request)
        return chain
    server._freevideo_begin_chain = begin

    @server.routes.post('/freevideo/chain')
    async def create(request):
        try:
            return response({'chain': await begin(await body(request), request)})
        except CannotContinue as failure:
            return response(failure.body, 409)
        except (ValueError, OSError) as failure:
            return refused(failure)

    def said(value):
        """The `task` of a request that continues or redoes a chain; None when it says nothing."""
        return page_chain.take(value) if value.get('task') is not None else None

    def asking(request):
        # ?client_id=... marks each chain as this page's own or not.
        query = getattr(request, 'query', None)
        return query.get('client_id') if query is not None else None

    if getattr(server, 'app', None) is not None:
        from aiohttp import web as aiohttp_web
        from .chain_lock import Unavailable

        @aiohttp_web.middleware
        async def chains_held(request, handler):
            # Another process runs these chains (chain_lock): every chain route says so, with what to do.
            try:
                return await handler(request)
            except Unavailable as failure:
                if not request.path.startswith(('/freevideo/chain', '/api/freevideo/chain')):
                    raise
                return response({'error': failure.reason, 'code': 'chain_unavailable', 'next': failure.next}, 503)
        server.app.middlewares.append(chains_held)

    @server.routes.get('/freevideo/chains')
    async def listing(request):
        from .chain_lock import Unavailable
        try:
            chains, working = runner.list(asking(request)), runner.working()
        except Unavailable as failure:
            # The editor asks for this as it opens: an empty list that says why, never an error page.
            return response({'chains': [], 'unavailable': dict(code='chain_unavailable', reason=failure.reason,
                                                               next=failure.next)})
        # `working` is for the launcher: one word about every chain, those this page is not listed included.
        value = {'chains': chains, 'working': working, 'continuation': continuation_available(),
                 'continue_seconds': continue_seconds(), 'continuation_preview': continuation_preview()}
        if fake:
            value['fake'] = True
        return response(value)

    @server.routes.get('/freevideo/chain/{id}')
    async def get(request):
        try:
            return response({'chain': runner.get(request.match_info['id'], asking(request))})
        except KeyError as failure:
            return refused(failure)

    @server.routes.post('/freevideo/chain/{id}/cancel')
    async def cancel(request):
        try:
            return response({'chain': runner.cancel(request.match_info['id'])})
        except (KeyError, OSError) as failure:
            return refused(failure)

    @server.routes.post('/freevideo/chain/{id}/blocks/{block}/text')
    async def text(request):
        try:
            value = await body(request)
            chain = runner.set_text(request.match_info['id'], request.match_info['block'],
                                    value.get('text') if isinstance(value, dict) else None)
            await asyncio.to_thread(page_chain.words_changed, server, chain['id'], request)
            return response({'chain': chain})
        except STORED as failure:
            return refused(failure)

    @server.routes.post('/freevideo/chain/{id}/blocks/{block}/redo')
    async def redo(request):
        # A new chain from this part on; the original chain and its video are kept.
        try:
            value = await body(request) if request.can_read_body else {}
            identity, block = request.match_info['id'], request.match_info['block']
            task = said(value)
            if not fake and os.environ.get('FREEVIDEO_CHAIN_INDEPENDENT') != '1':
                missing = {key for row in runner.get(identity)['blocks'] for key in CONTINUE_INPUTS
                           if row[key] is not None} - continuation_directions()
                if missing:
                    return response(host_unavailable_body('after'), 409)
            chain = await asyncio.to_thread(runner.redo, identity, block, value.get('text'),
                                            value.get('client_id'), value.get('request_id'), True)
            await asyncio.to_thread(page_chain.record, server, runner, chain['id'], task, request)
            return response({'chain': chain})
        except STORED as failure:
            return refused(failure)

    @server.routes.post('/freevideo/chain/{id}/resume')
    async def resume(request):
        try:
            value = await body(request) if request.can_read_body else {}
            try:
                task = said(value)
            except ValueError as failure:
                return refused(failure)  # A malformed request, not a chain in the wrong state.
            chain = runner.resume(request.match_info['id'], value.get('client_id'), page=True)
            await asyncio.to_thread(page_chain.record, server, runner, chain['id'], task, request)
            return response({'chain': chain})
        except STORED as failure:
            # A chain that cannot be resumed was answered 409, as a conflict with its state; it still is.
            return refused(failure, invalid_status=409)
