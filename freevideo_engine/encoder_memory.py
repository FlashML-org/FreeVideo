"""Counters the encoder reports about the card and its own placement (the retry loop is encoder_session)."""
import gc
import os
import sys

GiB = 2**30
GPU_FIELDS = ('free_bytes', 'total_bytes', 'allocated_bytes', 'reserved_bytes',
              'peak_allocated_bytes', 'peak_reserved_bytes', 'loaded_weight_bytes',
              'model_weight_bytes', 'extra_reserved_bytes', 'allocator_ooms',
              'allocator_retries', 'inactive_split_bytes', 'active_bytes',
              'requested_bytes', 'memory_fraction', 'pinned_bytes', 'pinned_limit_bytes',
              'readonly_pin_attempts', 'readonly_pin_successes', 'readonly_pin_failures',
              'readonly_pin_skips', 'readonly_pin_last_error_code', 'readonly_pin_flags',
              'readonly_pin_capacity_bytes', 'readonly_pin_nonlocal_limit_bytes', 'readonly_pin_memory_skips', 'readonly_pin_memory_query_failures',
              'host_pinned_allocated_bytes', 'host_pinned_active_bytes', 'host_pinned_peak_bytes',
              'local_budget_bytes', 'local_usage_bytes', 'nonlocal_budget_bytes', 'nonlocal_usage_bytes')


def snapshot(torch, clip=None, *, windows_memory=False):
    """Independent observations: one failed CUDA query must not hide the rest.

    Native registered model pages and PyTorch's host allocator are separate
    counters. Neither is inferred from free VRAM, RSS, or a pinning budget.
    This reads counters only; it never allocates tensors or synchronizes CUDA.
    """
    from .diagnostic_resources import exception_details
    result = {}
    def failed(section, error):
        details = exception_details(error)[:1]
        for row in details:
            row['frames'] = []  # The named counter identifies this optional query.
        result.setdefault('collection_errors', {}).setdefault(section, details)
    try:
        free, total = torch.cuda.mem_get_info()
        result.update(free_bytes=int(free), total_bytes=int(total))
    except Exception as error:
        failed('cuda_memory', error)
    try:
        stats = torch.cuda.memory_stats()
        for target, source in (
                ('allocated_bytes', 'allocated_bytes.all.current'), ('reserved_bytes', 'reserved_bytes.all.current'),
                ('peak_allocated_bytes', 'allocated_bytes.all.peak'), ('peak_reserved_bytes', 'reserved_bytes.all.peak'),
                ('allocator_ooms', 'num_ooms'), ('allocator_retries', 'num_alloc_retries'),
                ('inactive_split_bytes', 'inactive_split_bytes.all.current'), ('active_bytes', 'active_bytes.all.current'),
                ('requested_bytes', 'requested_bytes.all.current')):
            if type(stats.get(source)) is int and stats[source] >= 0:
                result[target] = stats[source]
    except Exception as error:
        failed('allocator_stats', error)
    try:
        result['memory_fraction'] = float(torch.cuda.get_per_process_memory_fraction())
    except Exception as error:
        failed('memory_fraction', error)
    try:
        stats = torch.cuda.memory.host_memory_stats()
        for target, source in (('host_pinned_allocated_bytes', 'allocated_bytes.current'),
                               ('host_pinned_active_bytes', 'active_bytes.current'),
                               ('host_pinned_peak_bytes', 'allocated_bytes.peak')):
            if type(stats.get(source)) is int and stats[source] >= 0:
                result[target] = stats[source]
    except Exception as error:
        failed('host_pinning', error)
    try:
        if clip is not None:
            result.update(loaded_weight_bytes=int(clip.device_bytes('cuda')), model_weight_bytes=int(clip.model_bytes()),
                          pinned_bytes=int(clip.pinned_bytes()))
    except Exception as error:
        failed('native_placement', error)
    if windows_memory and sys.platform == 'win32':
        reader = None
        try:
            from .windows_gpu_memory import AdapterMemory
            reader = AdapterMemory()
            observed = reader.sample()
            for segment in ('local', 'nonlocal'):
                for field in ('budget_bytes', 'usage_bytes'):
                    value = observed.get(segment, {}).get(field)
                    if type(value) is int and value >= 0:
                        result[segment + '_' + field] = value
        except Exception as error:
            failed('windows_memory', error)
        finally:
            if reader is not None:
                try:
                    reader.close()
                except Exception as error:
                    failed('windows_memory', error)
    return result


def failure_resources(torch, *, query_cuda=True):
    """Capture the failure endpoint before model cleanup releases its memory."""
    result = {'gpu': snapshot(torch, windows_memory=True) if query_cuda else {}}
    try:
        from .ram import ProcessMemory
        result['memory'] = ProcessMemory().sample(os.getpid())
    except Exception as error:
        from .diagnostic_resources import exception_details
        result['memory_collection_error'] = exception_details(error)
    return result


def token_counts(tokens):
    """The native H3 token container's lengths, never token IDs or content."""
    if hasattr(tokens, 'counts'):
        return tokens.counts()
    if not isinstance(tokens, dict):
        return {}
    sequences = tokens.get('qwen3vl_32b')
    if not isinstance(sequences, (list, tuple)) or not all(isinstance(row, (list, tuple)) for row in sequences):
        return {}
    lengths = [len(row) for row in sequences]
    return dict(sequences=len(lengths), max_sequence_tokens=max(lengths, default=0), total_tokens=sum(lengths))
