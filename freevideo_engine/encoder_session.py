"""Run one encode on the card: place the weights, plan the working room, recover from running out of it.

Recovery changes only how much of the weights sit on the card (and what is pinned); the whole-sequence or
block mode chosen for the request never changes, because the two do not produce bit-identical output on the
real checkpoint. A retry therefore gives the forward more room by placing less, and the layers left in host
memory are streamed in during the pass.
"""
from . import room, text_encoder
from .encoder_workspace import SMALLEST_CHUNK, SharedMemorySpill, dedicated_room


def room_cap_for(bank, keep_bytes=10**9):
    """What the resident models (ModelBank) leave the encoder: their available working room less ``keep_bytes`` for the rest
    of the plan; None without a bank (only the card's own free room limits it)."""
    return None if bank is None else max(0, int(bank.available() - keep_bytes))


def room_for(encoder, workspace, size, torch, reader, budget_bytes, reserve_bytes=0, room_cap_bytes=None):
    """Dedicated room with none of this encoder's weights on the card, and the two modes' needs.

    ``room_cap_bytes`` is what the caller's plan leaves this encoder (the resident models keep the rest of the card
    for their own working room); the room is never more than that, however much of the card is physically free."""
    capacity = dedicated_room(torch, reader, budget_bytes) + encoder.device_bytes() - int(reserve_bytes)
    if room_cap_bytes is not None:
        capacity = min(capacity, int(room_cap_bytes))
    return capacity, workspace.need('whole', size), workspace.need('blocks', size)


def encode_with_recovery(encoder, tokens, torch, phase, *, workspace, reader, guard, budget_bytes=None,
                         pin_bytes=None, check=None, max_attempts=4, on_placed=None, reserve_bytes=0, room_cap_bytes=None,
                         make_way=None):
    """Returns ``(conditioning, attempts)``; ``attempts`` holds one record per failed try.

    With ``make_way`` the encoder leaves the card to the video model: no more of its weights go there than there are, the pass
    streams the others. It is called once, where the whole sequence has no room beside the video model after all, before the
    mode is chosen, or after a try that ran out of memory: it lets the video model go and returns the new
    ``room_cap_bytes``, and what fits is placed as without it."""
    from .adaptive import classify_failure
    from .encoder_memory import snapshot
    size = tokens.input_size()
    attempts, mode, chunk, bare = [], None, None, False
    for index in range(max_attempts):
        if index and make_way is not None:
            room_cap_bytes, make_way = make_way(), None
        capacity, whole, blocks = room_for(encoder, workspace, size, torch, reader, budget_bytes, reserve_bytes, room_cap_bytes)
        if mode is None and make_way is not None and whole > capacity:
            room_cap_bytes, make_way = make_way(), None
            capacity, whole, blocks = room_for(encoder, workspace, size, torch, reader, budget_bytes, reserve_bytes, room_cap_bytes)
        if mode is None:
            mode = 'whole' if whole <= capacity else 'blocks'
        need = whole if mode == 'whole' else blocks
        # A retry asks for half again as much room as the last one.
        need = min(int(need * 1.5 ** index), max(capacity, 0))
        details = dict(whole_need_bytes=whole, blocks_need_bytes=blocks, capacity_bytes=int(capacity),
                       mode=mode, need_bytes=need, attempt=index + 1)
        if mode == 'blocks':
            phase('encoder_low_memory', **details)
        budget = max(0, capacity - need)
        if make_way is not None:
            budget = min(budget, encoder.device_bytes())
            details['beside_video_model'] = True
        placed = encoder.place('cuda', budget_bytes=budget, pin_bytes=pin_bytes, check=check)
        details['placed_bytes'] = placed['placed']
        if placed.get('drive'):
            details['around_file_cache'] = placed['drive']
        if on_placed is not None:
            on_placed(details)
        # With nothing of the encoder placed on the card another try would be the same one, but for smaller blocks.
        if mode == 'blocks' and (bare or 1 < max_attempts == index + 1):
            chunk = details['chunk'] = SMALLEST_CHUNK
        bare = need >= capacity
        stops = index + 1 < max_attempts and not bare
        guard.arm(stops=stops)
        capped = False
        try:
            # With another try after it, it takes no more of the card than there is: Windows would move the rest out without a word. The
            # last one runs to its end although it is over the budget, unless it stands still for it.
            with room.limited() if stops else room.pace.guard():
                capped = stops and room.held()
                conditioning = text_encoder.encode(encoder, tokens, mode=mode, **({'chunk': chunk} if chunk else {}))
            torch.cuda.synchronize()
            workspace.learn(mode, size, guard.used(), spilled=guard.spill is not None)
            return conditioning, attempts
        except SharedMemorySpill as error:
            workspace.learn(mode, size, error.used_bytes, spilled=True)
            record = snapshot(torch, encoder, windows_memory=True)
            record.update(attempt=index + 1, kind='shared_memory_spill', used_bytes=error.used_bytes,
                          spilled_bytes=error.spilled_bytes)
            attempts.append(record)
            phase('encoder_spill', gpu=record, encoder_attempts=list(attempts))
            if index + 1 == max_attempts:
                raise
            error_frames = error
        except room.pace.Stopped as error:
            record = snapshot(torch, encoder, windows_memory=True)
            record.update(attempt=index + 1, kind='held_up', **error.record)
            attempts.append(record)
            phase('encoder_spill', gpu=record, encoder_attempts=list(attempts))
            if index + 1 == max_attempts or mode != 'blocks' or chunk is not None:
                raise
            error_frames = error
        except Exception as error:
            failure = classify_failure(error)
            if failure['kind'] != 'gpu_oom':
                raise
            record = snapshot(torch, encoder, windows_memory=True)
            record.update(attempt=index + 1, kind='gpu_oom', exception=failure['exception'])
            if capped:
                # Refused by our own limit: the next prompt of this length is given more room at once.
                workspace.learn(mode, size, guard.used(), spilled=True)
                record['held_to_budget'] = True
            attempts.append(record)
            phase('encoder_oom', gpu=record, encoder_attempts=list(attempts))
            if index + 1 == max_attempts:
                raise
            error_frames = error
        finally:
            guard.disarm()
        # Release the failed forward's frames (and the tensors they hold) before the next attempt. A cleanup that
        # fails is attached to the failure that caused it, which is the one raised: the classifier and the report
        # keep reading the original out-of-memory text.
        try:
            tb = error_frames.__traceback__
            while tb is not None:
                try:
                    tb.tb_frame.clear()
                except RuntimeError:
                    pass
                else:
                    tb.tb_frame.f_locals.clear()
                tb = tb.tb_next
            import gc
            gc.collect()
            torch.cuda.empty_cache()
        except Exception as cleanup:
            error_frames.cleanup_errors = [repr(cleanup)]
            raise error_frames from cleanup
        del error_frames
        phase('encoder_retry')
    raise RuntimeError('unreachable')
