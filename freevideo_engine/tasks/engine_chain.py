"""Chains in the engine executor: the chain runner's host when FreeVideo runs the engine itself, without ComfyUI.

The chain runner (chain_runner.py) and its receipts are the same as in ComfyUI: it plans the parts, keeps each part's
receipt on disk, joins the parts and resumes a chain after a restart, whichever host made the parts. Only where a
part runs differs: ComfyHost posts the part's node graph to ComfyUI's /prompt, EngineChainHost queues it in the
engine executor, which runs generation.run (the code the node runs).

A chain's snapshot is a node graph (the one spec.comfy_prompt builds), so each part's inputs are read back from it
(graph_inputs). This is a debt: chains should keep a request document per part that both hosts read.
"""
from copy import deepcopy
from pathlib import Path

from .. import generation
from ..chain_runner import ChainRunner, node_prompt
from ..comfy_chain import ComfyHost

# The nodes a FreeVideo task's graph is made of; a graph with any other node needs ComfyUI to run it.
NODES = ('FreeVideoGenerate', 'FreeVideoMedia', 'FreeVideoLoRAStack')


class NeedsComfyUI(RuntimeError):
    """A part's graph holds a node FreeVideo does not have (one of ComfyUI's, in a video started in an earlier version)."""

    def __init__(self, what):
        super().__init__('This part uses %s, which FreeVideo does not have. Start the video again from FreeVideo\'s page.' % what)


def _link(value, graph):
    return isinstance(value, list) and len(value) == 2 and value[0] in graph and type(value[1]) is int


def graph_inputs(graph, node, folders):
    """generation.run's inputs (without chain) for the FreeVideoGenerate node `node` of `graph`, as ComfyUI would
    hand them to the node: media read through the Media node's functions, LoRAs through the LoRA node's."""
    row = graph.get(node)
    if not isinstance(row, dict) or row.get('class_type') != 'FreeVideoGenerate':
        raise NeedsComfyUI('a node other than FreeVideo · Video + Audio')
    from .engine_executor import _inputs
    from ..queued_rewrite import ENHANCE_KEY, request_left
    inputs = _inputs()
    # What the node reads from its own graph rather than as an input: the time the page showed beside Generate
    # (for the report only), a queued rewrite no queue made (the part is made with the prompt as it is), the level the
    # request names for itself, and the attention and the model it was queued with (accel_use.stamp).
    model, model_lora = generation.chosen_model(graph, node)
    inputs.update(shown_estimate=generation.shown_estimate(graph, node), not_rewritten=request_left(graph, node),
                  requested_level=generation.requested_level(graph, node), attention=generation.chosen_attention(graph, node),
                  chosen_set=generation.chosen_set(graph, node), model=model, model_lora=model_lora,
                  model_sparse=generation.chosen_sparse(graph, node), not_used=generation.not_used(graph, node),
                  step_rule=generation.chosen_rule(graph, node))
    for name, value in (row.get('inputs') or {}).items():
        if name in (*generation.GRAPH_ONLY_KEYS, ENHANCE_KEY):
            continue
        if name not in inputs and name not in ('text', 'width', 'height', 'seconds', 'seed'):
            # A part saved by another version of FreeVideo: its node had an input this one does not know.
            raise ValueError('This part was saved by another version of FreeVideo (its input %r is unknown here). '
                             'Make the video again.' % name)
        if not _link(value, graph):
            inputs[name] = value
        elif name == 'media':
            inputs[name] = _media(graph, value[0], folders, generation.own_video_model(row['inputs']))
        elif name == 'loras':
            inputs[name] = _loras(graph, value[0], folders)
        else:
            raise NeedsComfyUI('a %s connected to %r' % (graph[value[0]].get('class_type'), name))
    missing = [name for name in ('text', 'width', 'height', 'seconds', 'seed') if name not in inputs]
    if missing:
        raise ValueError('The part has no %s' % ', '.join(missing))
    return inputs


def _media(graph, key, folders, own_model=False):
    row = graph[key]
    if row.get('class_type') != 'FreeVideoMedia':
        raise NeedsComfyUI('a %s connected to the media' % row.get('class_type'))
    values = dict(row.get('inputs') or {})
    linked = [name for name, value in values.items() if _link(value, graph)]
    if linked:
        raise NeedsComfyUI('pictures or sound connected in the canvas (%s)' % ', '.join(sorted(linked)))
    if set(values) - {'assets', 'audio_use'}:
        raise NeedsComfyUI('the media inputs %s' % ', '.join(sorted(set(values) - {'assets', 'audio_use'})))
    from ..comfy_assets import connect_assets, resolve_assets
    from ..original_audio import audio_use_option
    return connect_assets(resolve_assets(values.get('assets', '[]'), folders.get_input_directory(), sound_asked=own_model),
                          audio_use=audio_use_option(values.get('audio_use')))


def _loras(graph, key, folders):
    row = graph[key]
    if row.get('class_type') != 'FreeVideoLoRAStack':
        raise NeedsComfyUI('a %s connected to the LoRAs' % row.get('class_type'))
    values = dict(row.get('inputs') or {})
    previous = values.get('previous')
    previous = _loras(graph, previous[0], folders) if _link(previous, graph) else None
    from ..comfy_assets import resolve_loras
    from ..lora_check import require_usable
    result = resolve_loras(values.get('adapters', '[]'), folders.get_filename_list('loras'),
                           lambda name: folders.get_full_path_or_raise('loras', name), previous)
    for adapter in result[len(previous or []):]:
        require_usable(adapter['path'])
    return result


class EngineChainHost(ComfyHost):
    """The chain runner's host for parts that run in the engine executor. What a part asks of ComfyUI in ComfyHost
    (submit, status, cancel, the output folder) goes to the executor here; continued parts, joining and splitting
    texts are ComfyHost's own, which need no ComfyUI."""
    @property
    def concurrent(self):
        # One engine, one part at a time; with a card per run (engine_pool), a part of each chain at once, as
        # ComfyHost.concurrent with 0.6's multi-GPU front.
        return bool(getattr(self.executor, 'pooled', False))

    def __init__(self, executor):
        super().__init__(executor.server)
        self.executor = executor
        self.runner = None

    def schema(self):
        return {name: None for name in generation.FIELDS if name != 'chain'}

    def join_options(self):
        return dict(output_root=self.executor.folders.get_output_directory())

    def work_exists(self, path):
        root = Path(self.executor.folders.get_output_directory()).resolve()
        output = (root / path).resolve()
        return output.is_relative_to(root) and output.is_file()

    def begin(self, record):
        """A video in parts is queued: every part has the attention chosen now."""
        from .. import accel_use, comfy_bridge
        accel_use.stamp(record['snapshot']['prompt'], record['node'], comfy_bridge.installation_root, parts=True)

    def submit(self, prompt_id, prompt, extra_data):
        nodes = [key for key, row in prompt.items() if isinstance(row, dict) and row.get('class_type') == 'FreeVideoGenerate']
        if len(nodes) != 1:
            raise NeedsComfyUI('more than one video node' if nodes else 'a graph without a video node')
        others = sorted({row.get('class_type') for key, row in node_prompt(prompt, nodes[0]).items()} - set(NODES))
        if others:
            raise NeedsComfyUI(', '.join(str(name) for name in others))
        inputs = graph_inputs(prompt, nodes[0], self.executor.folders)
        # GET /queue shows the part as ComfyUI's queue did: its graph and its extra data (client id, freevideo_chain).
        self.executor.add(inputs, extra_data, node=nodes[0], run_id=prompt_id, runner=self.runner,
                          shown=(deepcopy(prompt), deepcopy(extra_data or {})))

    def status(self, prompt_id):
        handle = dict(run_id=prompt_id)
        state = self.executor.state(handle)
        if state in ('pending', 'running', 'missing'):
            return dict(state=state, error=None, output=None)
        history = self.executor.history(handle) or {}
        if state == 'succeeded':
            return dict(state='success', error=None, output=(history.get('summary') or {}).get('video'))
        if state in ('cancelled', 'interrupted'):
            return dict(state='interrupted', error=None, output=None)
        return dict(state='error', error=(history.get('error') or {}).get('message') or 'The part did not finish',
                    output=None)

    def cancel(self, prompt_id, node):
        return self.executor.cancel(dict(run_id=prompt_id))


def runner(executor, root, **options):
    """The chain runner whose parts run in `executor`, keeping its receipts in <root>/chains (the same folder ComfyUI's
    runner uses, so a chain started either way is found and resumed by the other). Raises chain_lock.Held while
    another process runs that folder's chains."""
    from .. import chain_lock
    chain_lock.acquire(Path(root) / 'chains', retry=lambda: _build(executor, root, options))
    return _build(executor, root, options)


def _build(executor, root, options):
    host = EngineChainHost(executor)
    chains = ChainRunner(Path(root) / 'chains', host, estimate=None, **options)
    host.runner = executor.runner = chains
    return chains
