"""Which of the things that make a video faster were at work in one, which were not, and why, from what its records already
hold. For the diagnostic report only: fixed names, fixed reasons and numbers, nothing a person wrote and no path."""
from .diagnostic_resources import ATTENTION_BACKENDS, mapping

HEADS = 56          # attention heads of the video model
BLOCKS = 50
NAMES = frozenset('two_passes acceleration_lora quantized_attention sparse_attention step_cache all_heads_at_once weights_on_the_card '
                  'results_stay_on_the_card next_block_read_ahead drive_read_directly weights_locked_in_memory decoder_kernels '
                  'saved_while_decoding decoder_on_the_card model_was_kept_loaded own_kernels usual_settings'.split())
WHYS = frozenset('not_asked_for graphics_memory computer_memory commit_memory_limit physical_memory_limit nonlocal_memory_limit '
                 'computed_beside_the_weights part_of_the_model_or_none another_kernel_was_chosen some_steps_in_full no_step_was_alike '
                 'rows_not_named the_video_is_not_one_run_of_rows small_picture residual_offload streamed_forward_unavailable '      # sparse_attention, runtime
                 'host_headroom host_allocation_refused live_host_pressure device_prefetch pinned_layers no_direct_read converted_weights '
                 'staging_refused loaded_for_this_one plain_kernels no_local_build compatibility_level'.split())


def _row(name, state, why=None, **more):
    """state: on, partly or off. why: None where it is on, or where the records do not say."""
    return dict(name=name, state=state, **({'why': why} if why and state != 'on' else {}), **{key: value for key, value in more.items() if value is not None})


def _count(value):
    return value if type(value) is int and value >= 0 else 0


def _code(value):
    """A recorded reason as one of WHYS; None without one, 'another' for a text that is none of them and is not handed on."""
    if not value:
        return None
    text = str(value).strip().lower().replace(' ', '_').replace('-', '_')
    return text if text in WHYS else 'another'


def _passes(engine):
    rows = engine.get('sampling_passes')
    return [mapping(row) for row in rows] if isinstance(rows, list) and rows else [engine]


def _lora(engine, report):
    if engine.get('weight_delta') or mapping(engine.get('config')).get('weight_delta'):
        return _row('acceleration_lora', 'on')
    if mapping(report.get('model_lora')) or mapping(report.get('fast_tier')):       # the Fastest mode's own is computed so too
        return _row('acceleration_lora', 'partly', 'computed_beside_the_weights')
    return _row('acceleration_lora', 'off', 'part_of_the_model_or_none')


def _attention(engine):
    calls = {name: count for name, count in mapping(engine.get('attention_backend_calls')).items() if _count(count) and name in ATTENTION_BACKENDS}
    if not calls:
        return []
    fast = sum(count for name, count in calls.items() if 'sage2' in name)
    return [_row('quantized_attention', 'on' if fast == sum(calls.values()) else 'partly' if fast else 'off', 'another_kernel_was_chosen', calls=calls)]


def _sparse(engine):
    out = []
    for number, row in enumerate(_passes(engine), 1):
        said = mapping(row.get('sparse_attention'))
        steps, taken = _count(said.get('steps')), _count(said.get('sparse_steps'))
        state = 'on' if taken and taken >= steps else 'partly' if taken else 'off'
        why = 'not_asked_for' if not said else _code(said.get('not_used')) or ('some_steps_in_full' if taken else None)
        out.append(_row('sparse_attention', state, why, sampling_pass=number, sparse_steps=taken or None))
    return out


def _step_cache(engine):
    # Only the first pass has one, and what stands above both passes is the second's (two_pass_metrics.combine).
    said = mapping(_passes(engine)[0].get('step_cache'))
    skipped = said.get('cached_steps')
    skipped = len(skipped) if isinstance(skipped, list) else 0
    return _row('step_cache', 'on' if skipped else 'off', 'not_asked_for' if not said else _code(said.get('disabled_reason')) or 'no_step_was_alike',
                skipped_steps=skipped or None)


def _placement(row, number, pin_limit):
    """What did not fit on the card in one pass, and how the rest was brought to it."""
    set_up, moved = mapping(row.get('compute_configuration')), mapping(row.get('offload'))
    if not set_up:
        return []
    heads, here = _count(set_up.get('head_chunk')), _count(set_up.get('resident_blocks')) + _count(moved.get('pass_cache_layer_count'))
    whole = not heads or heads >= HEADS
    staged = bool(set_up.get('attention_cpu_outputs') or set_up.get('residual_offload'))
    out = [_row('all_heads_at_once', 'on' if whole else 'partly', 'graphics_memory', sampling_pass=number, heads=heads or None),
           _row('weights_on_the_card', 'on' if here >= BLOCKS else 'partly' if here else 'off', 'graphics_memory', sampling_pass=number, blocks=min(here, BLOCKS)),
           _row('results_stay_on_the_card', 'off' if staged else 'on', 'graphics_memory', sampling_pass=number)]
    if here >= BLOCKS:
        return out                  # nothing is read while it samples
    stopped = _code(moved.get('host_prefetch_disabled_reason')) or _code(moved.get('host_prefetch_shared_reason'))
    # Two places on the card, or one that takes a block in halves: the next block arrives there while this one computes. Else it waits in host memory.
    arriving = moved.get('prefetch') is True or bool(_count(moved.get('split_slot_layers')))
    ahead = arriving or moved.get('host_prefetch') is True
    stopped = None if arriving else stopped
    out.append(_row('next_block_read_ahead', ('partly' if stopped else 'on') if ahead else 'off', stopped, sampling_pass=number))
    direct, locked = _count(moved.get('direct_read_layers')), _count(moved.get('pinned_layer_count'))
    # Without locked blocks every one that is not on the card is read again at each step: from the drive, past the system's cache or through it.
    if direct or not locked:
        out.append(_row('drive_read_directly', 'on' if direct else 'off', None, sampling_pass=number, reads=direct or None))
    out.append(_row('weights_locked_in_memory', 'on' if locked >= BLOCKS - here else 'partly' if locked else 'off', '%s_memory_limit' % pin_limit if pin_limit else 'computer_memory',
                    sampling_pass=number, blocks=locked or None))
    return out


def _decoder(engine):
    out = []
    if type(engine.get('vae_compiled_blocks')) is bool:
        out.append(_row('decoder_kernels', 'on' if engine['vae_compiled_blocks'] else 'off'))
    if type(engine.get('streamed_video_output')) is bool:
        out.append(_row('saved_while_decoding', 'on' if engine['streamed_video_output'] else 'off'))
    if type(engine.get('streamed_vae_weights')) is bool:
        # Its blocks are brought to the card one after another, from the file or from host memory, but for those that stay there.
        moved, here = engine['streamed_vae_weights'] or bool(mapping(engine.get('vae_offload'))), _count(engine.get('vae_resident_blocks'))
        out.append(_row('decoder_on_the_card', 'on' if not moved else 'partly' if here else 'off', 'graphics_memory', blocks=here if moved and here else None))
    return out


def used(engine, report=None):
    """[{name, state, why, …}] of one video; [] for one that never came to sampling."""
    engine, report = mapping(engine), mapping(report)
    if not mapping(engine.get('config')):
        return []
    plan = mapping(engine.get('sampling_plan')) or mapping(report.get('sampling_plan'))
    kept, level = engine.get('resident_engine_cache_hit'), _count(mapping(report.get('compatibility')).get('level'))
    out = [_row('two_passes', 'on' if plan.get('enabled') else 'off', 'not_asked_for' if plan.get('requested') is False else None,
                steps=[_count(plan.get(name)) for name in ('base_steps', 'refine_steps')] if plan.get('enabled') else None),
           _lora(engine, report), *_attention(engine), *_sparse(engine), _step_cache(engine)]
    limit = mapping(engine.get('load_breakdown')).get('host_pin_limit')
    limit = limit if limit in ('commit', 'physical', 'nonlocal') else None
    for number, row in enumerate(_passes(engine), 1):
        out += _placement(row, number, limit)
    out += _decoder(engine)
    if type(kept) is bool:
        out.append(_row('model_was_kept_loaded', 'on' if kept else 'off', 'loaded_for_this_one'))
    route = _code(report.get('compat_route'))
    out.append(_row('own_kernels', 'off' if route else 'on', route))
    out.append(_row('usual_settings', 'partly' if level else 'on', 'compatibility_level', level=level or None))
    return out


def public(rows):
    """The rows of `used` that were read back from a report: our own words and whole numbers, whatever the file says."""
    out = []
    for row in rows[:64] if isinstance(rows, list) else []:
        row = mapping(row)
        if not (isinstance(row.get('name'), str) and row['name'] in NAMES and row.get('state') in ('on', 'partly', 'off')):
            continue
        item = dict(name=row['name'], state=row['state'])
        if _code(row.get('why')):
            item['why'] = _code(row['why'])
        for key in ('sampling_pass', 'heads', 'blocks', 'reads', 'sparse_steps', 'skipped_steps', 'level'):
            if type(row.get(key)) is int and row[key] >= 0:
                item[key] = row[key]
        if isinstance(row.get('steps'), list):
            item['steps'] = [_count(steps) for steps in row['steps'][:2]]
        if mapping(row.get('calls')):
            item['calls'] = {name: count for name, count in row['calls'].items() if name in ATTENTION_BACKENDS and _count(count)}
        out.append(item)
    return out
