"""Decode with original tiles and FP32 normalization; optional Linear compute cache or INT8 decoder matrices."""
import functools
import gc
import json
from pathlib import Path
import time

import torch

from .checkpoint_files import checkpoint_files
from .decoded_pixels import InvalidPixels
from .offload import LayerOffloader, pin_layer_weights
from .vae_tiles import TileDecoder, compile_blocks


DECODE_LABELS = {
    'vae_load': 'Loading video VAE',
    'video_decode': 'Decoding the video',
    'video_postprocess': 'Processing video colors',
    'rgb_save': 'Saving decoded video',
    'audio_load_decode': 'Loading and decoding audio',
    'audio_save': 'Saving decoded audio',
    'mp4_save': 'Saving MP4 and audio',
}


@torch.no_grad()
def decode_to_file(latents, audio_latents, out_path, *, base, offload=False, prefetch=True, tile_group=False,
                   preload=False, pin_weights=False, artifacts_dir=None, phase_callback=None,
                   stream_output=False, stream_weights=False, resident_blocks=0, model_cache=None,
                   linear_compute_cache=False, continuation=None, audio_lead_in_callback=None, output_size=None,
                   hide_tail_frames=0, ram_budget_bytes=None, original_audio=None, output_10bit=None, wide_numbers=False,
                   compile_decoder=True, decoder_int8=True, decoded_sound=None, give_way=None):
    # give_way: lets go of the models no part of this decode uses, where other programs take the card while it runs.
    # decoded_sound: dict(audio, rate, decoder_was_resident), the sound of audio_latents as decode_ahead has decoded it.
    from .continuation import validate_hide_tail
    validate_hide_tail(hide_tail_frames)
    from .decode_paging import DecodePaging
    paging = DecodePaging()

    def phase(name):
        paging.mark(name)
        if phase_callback is not None:
            phase_callback(name)
        print(json.dumps({'event': 'decode_phase', 'phase': DECODE_LABELS[name]}), flush=True)
    # The optional 10-bit file: output_10bit = dict(path=..., codec='h264'|'hevc'). The usual
    # 8-bit file is written exactly as before; this one is made from the same float frames.
    wide_path = wide = wide_map = None
    if output_10bit is not None:
        if original_audio is not None:
            raise ValueError('10-bit output is not available with the original sound')
        wide_path = Path(output_10bit['path']).with_name(Path(output_10bit['path']).stem + '.rgb16.partial.npy')
        wide_path.parent.mkdir(parents=True, exist_ok=True)
    phase('vae_load')
    from diffusers import AutoencoderKLMiniMaxH3
    from .video_threads import encode_video
    from src.inference.render import PIXEL_MEAN, PIXEL_STD, FPS

    started = time.perf_counter()
    vae = None
    weight_source = None
    compute_cache_metrics = None
    if type(linear_compute_cache) is not bool:
        raise ValueError('linear_compute_cache must be a boolean')
    if type(resident_blocks) is not int or resident_blocks < 0:
        raise ValueError('VAE resident block count is outside this decoder')
    if resident_blocks and not offload:
        raise ValueError('Partial VAE residency requires decoder offloading')
    if pin_weights and not offload:
        raise ValueError('Pinned VAE weights require layer offloading')
    if stream_weights and (not offload or pin_weights or preload):
        raise ValueError('Streamed VAE weights require offloading without host preload or whole-model pinning')
    keep_decoder = model_cache is not None and not offload
    from . import vae_int8
    int8, int8_metrics = vae_int8.asked() if decoder_int8 else None, {}
    if int8:
        reason = vae_int8.unusable(linear_compute_cache=linear_compute_cache, wide_numbers=wide_numbers,
                                   ten_bit=wide_path is not None, compile_decoder=compile_decoder)
        if reason is not None:
            int8, int8_metrics = None, dict(vae_int8=False, vae_int8_not_used=reason)
        elif getattr(model_cache, 'decoder_for_int8', None) is False:
            int8, int8_metrics = None, dict(vae_int8=False, vae_int8_not_used='kept_models')
    if not int8 and getattr(model_cache, 'decoder_for_int8', None) is True:
        # Room was made for the smaller decoder, and this decode, or this second try, is one it cannot do.
        resident_blocks = min(resident_blocks, model_cache.room_without_int8().get('resident_blocks', resident_blocks))
    if int8:
        # Half the size: it lies on the card whole, whatever part of the FP16 decoder the plan keeps there.
        offload = stream_weights = pin_weights = preload = False
        resident_blocks = 0
    if keep_decoder or int8 and model_cache is not None:
        # Where the plan streams the decoder it is not kept for the next video, but it may have been loaded beside sampling.
        from .decode_ahead import decoder_key
        vae_key = decoder_key(base, linear_compute_cache=linear_compute_cache, int8=int8)
        vae = model_cache.take('video_vae', vae_key)
    vae_cache_hit = vae is not None
    if vae is None and int8:
        vae, compute_cache_metrics = vae_int8.load(base, device='cuda', kept=model_cache)
    if vae is None:
        # Decode runs after sampling has consumed most of the RAM budget.
        # from_pretrained would hold the whole 9.7 GiB VAE on the CPU (Windows:
        # whole 4.71 GiB shard reads); read only decoder tensors, one at a time,
        # straight to their device. Without the Linear cache all stay FP32.
        from .vae_weights import load_video_decoder
        layers = AutoencoderKLMiniMaxH3.load_config(
            str(Path(base)/'vae'), local_files_only=True)['decoder_num_layers']
        count = resident_blocks if offload else layers
        if stream_weights:
            from .streamed_weights import SafetensorLayers
            room = None
            if ram_budget_bytes is not None:
                # Converted layers are private memory: keep them inside the request's own
                # working-memory budget, so they can neither trip an explicit budget nor
                # lift the peak that later plans take as demonstrated.
                def room():
                    import os
                    from .ram import ProcessMemory
                    from .system import memory_sample
                    used = memory_sample(ProcessMemory().sample(os.getpid()))
                    return ram_budget_bytes - used if type(used) is int and used >= 0 else None
            files = checkpoint_files(Path(base) / 'vae')
            from .checkpoint_files import FP16_SUFFIX
            stored_fp16 = all(path.name.endswith(FP16_SUFFIX) for path in files)
            weight_source = SafetensorLayers(files,
                [f'decoder.transformer_blocks.{index}.' for index in range(count, layers)],
                # FP16 shards hold the Linear values as computed and the rest as published: nothing to convert, so
                # layers are read straight into their staging buffers and none are kept converted.
                intermediate_dtype=torch.float32 if linear_compute_cache and not stored_fp16 else None,
                keep_converted=True, converted_room=room,
                converted_store=getattr(model_cache, 'converted_store', None))
        vae, compute_cache_metrics = load_video_decoder(base, resident_blocks=count, weight_source=weight_source,
                                                       linear_fp16=linear_compute_cache)
    from .ram import release_freed_heap
    release_freed_heap()
    vae.eval().requires_grad_(False)
    if type(resident_blocks) is not int or not 0 <= resident_blocks <= len(vae.decoder.transformer_blocks):
        raise ValueError('VAE resident block count is outside this decoder')
    vae.encoder = None
    vae.quant_conv = None
    vae.post_quant_conv.to('cuda')
    if offload:
        for name, child in vae.decoder.named_children():
            if name != 'transformer_blocks':
                child.to('cuda')
        vae.decoder.register_tokens.data = vae.decoder.register_tokens.data.to('cuda')
        offloaded_blocks = list(vae.decoder.transformer_blocks)[resident_blocks:]
        pinned_bytes = pin_layer_weights(offloaded_blocks) if pin_weights else 0
        if pin_weights:
            # The text-to-video decoder never calls these modules. Releasing
            # their mappings also drops references to shards shared with the
            # now-pinned decoder weights.
            vae.encoder = None
            vae.quant_conv = None
            gc.collect()
        tile_decoder = TileDecoder(vae.decoder, prefetch=prefetch, weight_source=weight_source,
                                   resident_blocks=resident_blocks) if tile_group else None
        if tile_decoder is not None:
            tile_decoder.install(vae)
        offloader = tile_decoder.offloader if tile_decoder is not None else LayerOffloader(offloaded_blocks, prefetch=prefetch, weight_source=weight_source)
    else:
        pinned_bytes = 0
        vae.decoder.to('cuda')
        offloader = None
        tile_decoder = vae_int8.Int8Tiles(vae.decoder, form=int8, kept=model_cache) if int8 else None
        if tile_decoder is not None:
            tile_decoder.install(vae)
        # Release unused encoder views of the checkpoint shards. Otherwise
        # they keep CPU mappings alive after all decoder weights move to GPU.
        vae.encoder = None
        vae.quant_conv = None
        gc.collect()
        if keep_decoder:
            model_cache.put('video_vae', vae_key, vae)
    preload_seconds = 0.
    if offload and preload:
        # Touch the immutable files sequentially after allocating transfer
        # buffers, avoiding small random page faults in the offload thread.
        read_started = time.perf_counter()
        buffer = bytearray(8 * 1024 * 1024)
        for path in checkpoint_files(Path(base) / 'vae'):
            with path.open('rb', buffering=0) as stream:
                while stream.readinto(buffer):
                    pass
        del buffer
        preload_seconds = time.perf_counter() - read_started
    if int8:
        compiled_blocks = tile_decoder.work.compiled
    else:
        compiled_blocks = compile_blocks(vae.decoder) if compile_decoder else False
    mean = torch.tensor(vae.config.latents_mean, device='cuda').view(1, -1, 1, 1, 1)
    std = torch.tensor(vae.config.latents_std, device='cuda').view(1, -1, 1, 1, 1)
    torch.cuda.synchronize()
    load_seconds = time.perf_counter() - started
    decode_started = time.perf_counter()
    phase('video_decode')
    offload_stats = None
    rgb_mapping = None
    streamed_timings = {}
    chunks, chunk_reader = [], _ChunkReader()
    from .decode_write import Later, begin
    from .shared_file import replace
    destination = Path(out_path)
    temporary = destination.with_name(destination.stem + '.partial' + destination.suffix)
    # The usual video is encoded while it is decoded. One whose frames are cut, scaled or kept in 16 bits is written afterwards.
    writer = begin(base, temporary, FPS, wide_path is not None, hide_tail_frames, continuation is not None,
                   original_audio is not None, output_size is not None, held=64 if stream_output else None)
    if writer is not None and decoded_sound is not None and decoded_sound['rate'] == writer.rate:
        writer.sound(decoded_sound['audio'])        # encoded beside the picture
    way = _Way(give_way, tile_decoder, smallest=offload and not resident_blocks)
    try:
        # Autocast follows the original renderer. The opt-in Linear cache stores
        # its existing FP16 compute values once; all other weights stay FP32.
        with torch.autocast(device_type='cuda', dtype=torch.bfloat16 if wide_numbers else torch.float16,
                            cache_enabled=not offload), way:
            def decoded(done, total, elapsed):
                print(json.dumps(dict(event='decode_progress', done=done, total=total,
                                      elapsed_seconds=elapsed)), flush=True)
                row = chunk_reader.read(done, elapsed)
                if getattr(tile_decoder, 'together', None) is not None:
                    row['tiles_together'] = tile_decoder.together
                chunks.append(row)
                way.clip_done(done, total, elapsed)
            if stream_output:
                from .decode_stream import render_rgb
                directory = Path(artifacts_dir) if artifacts_dir else Path(out_path).with_suffix('.artifacts')
                frames, rgb_mapping, streamed_timings = render_rgb(vae, latents * std + mean,
                    PIXEL_MEAN, PIXEL_STD, directory/'rgb.npy', progress=decoded,
                    **({'wide_path': wide_path} if wide_path is not None else {}),
                    **({'finished': writer.put} if writer is not None else {}))
            elif writer is not None:
                from .decode_stream import render_frames
                frames, streamed_timings = render_frames(
                    vae, latents * std + mean, PIXEL_MEAN, PIXEL_STD, writer.put, progress=decoded)
            else:
                from .decode_stream import count_decoded_clips
                uncount = count_decoded_clips(vae, latents.shape[2], decoded)
                try:
                    video = vae.decode(latents * std + mean, return_dict=False)[0]
                finally:
                    uncount()
                video = video.cpu()
        if writer is not None:
            writer.end()            # the encoder finishes the picture while the sound is decoded
        if offloader is not None:
            offload_stats = offloader.stats()
        if int8:
            int8_metrics = tile_decoder.report()
        int8_metrics = dict(int8_metrics, **way.report())
    except BaseException as error:
        if writer is not None:
            writer.stop()
        if wide_path is not None:
            from .video_10bit import discard_store
            discard_store(None, wide_path)
        if isinstance(error, InvalidPixels):
            error.report = dict(vae_compiled_blocks=compiled_blocks, wide_numbers=wide_numbers,
                                invalid_share=error.share, decode_chunks=chunks[-CHUNK_RECORDS // 2:])
        failed = vae_int8.failure(error) if int8 else None
        if failed is not None and failed is not error:
            raise failed from error
        raise
    finally:
        chunk_reader.close()
        if offloader is not None:
            offloader.close()
        if tile_decoder is not None:
            tile_decoder.close()
    saving = None
    try:
        del vae, offloader, tile_decoder, mean, std
        if offload:
            del offloaded_blocks
        if int8 and not keep_decoder and model_cache is not None:
            model_cache.drop('video_vae', 'The plan keeps no video decoder on the card')     # one loaded beside sampling
        gc.collect()
        torch.cuda.empty_cache()
        video_decode_seconds = streamed_timings.get('video_decode_seconds', time.perf_counter() - decode_started)
        # Bound postprocessing memory by frame chunks; use the same FP32 operations
        # and rounding before converting to uint8. Do this on CPU after decoding.
        invalid_values = streamed_timings.get('decoded_nonfinite_values', 0)
        if not stream_output and writer is None:
            phase('video_postprocess')
            from .decoded_pixels import count_invalid
            frames = torch.empty((video.shape[2], video.shape[3], video.shape[4], 3), dtype=torch.uint8)
            if wide_path is not None:
                from .video_10bit import open_store, to_rgb16
                wide = wide_map = open_store(wide_path, *frames.shape[:3])
            pixel_mean = torch.tensor(PIXEL_MEAN).view(1, -1, 1, 1, 1)
            pixel_std = torch.tensor(PIXEL_STD).view(1, -1, 1, 1, 1)
            for start in range(0, video.shape[2], 8):
                chunk = video[:, :, start:start + 8].float() * pixel_std + pixel_mean
                invalid_values += count_invalid(chunk, 2, start)
                chunk.nan_to_num_(nan=0., posinf=1., neginf=0.).clamp_(0, 1)
                frames[start:start + chunk.shape[2]] = (chunk[0].permute(1, 2, 3, 0) * 255).round().to(torch.uint8)
                if wide is not None:
                    wide[start:start + chunk.shape[2]] = to_rgb16(chunk[0].permute(1, 2, 3, 0))
            del video
        if wide_path is not None and wide is None:
            import numpy as np
            wide = wide_map = np.load(wide_path, mmap_mode='r', allow_pickle=False)
        if hide_tail_frames:
            kept_frames = len(frames) - hide_tail_frames
            frames = frames[:kept_frames]
            if wide is not None:
                wide = wide[:kept_frames]
        if continuation is not None:
            from .continuation import OVERLAP_FRAMES
            frames = frames[OVERLAP_FRAMES:]
            if wide is not None:
                wide = wide[OVERLAP_FRAMES:]
        if original_audio is not None and 'segment' not in original_audio:
            from .original_audio import verify
            verify(original_audio)
            count = original_audio['end_sample'] - original_audio['start_sample']
            rate = original_audio['sample_rate']
            frames = frames[:(count * FPS + rate - 1) // rate]
        artifact_seconds = streamed_timings.get('decoded_artifact_save_seconds', 0.)
        if artifacts_dir and writer is not None:
            import numpy as np
            artifacts_dir = Path(artifacts_dir)
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            if not stream_output:
                saving = Later(lambda: np.save(artifacts_dir / 'rgb.npy', frames.numpy(), allow_pickle=False))
        elif artifacts_dir:
            import numpy as np
            phase('rgb_save')
            tick = time.perf_counter()
            artifacts_dir = Path(artifacts_dir)
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            if not stream_output or continuation is not None or hide_tail_frames or original_audio is not None:
                # A streamed mapping still contains overlap/hidden frames. Replace its
                # retained artifact after the mapping closes, below.
                rgb_path = artifacts_dir / ('rgb-new.npy' if stream_output else 'rgb.npy')
                np.save(rgb_path, frames.numpy() if hasattr(frames, 'numpy') else frames, allow_pickle=False)
            artifact_seconds += time.perf_counter() - tick
        elif stream_output and hide_tail_frames:
            # render_rgb also retains a mapping when no explicit artifacts directory was requested.
            import numpy as np
            np.save(directory / 'rgb-new.npy', frames.numpy() if hasattr(frames, 'numpy') else frames,
                    allow_pickle=False)
        original_receipt = None
        if original_audio is not None:
            # The clip used as is is the sound; the model's audio is not decoded.
            audio, rate, audio_seconds, audio_cache_hit, audio_level = None, original_audio['sample_rate'], 0., False, {}
        else:
            audio_start = time.perf_counter()
            phase('audio_load_decode')
            audio_vae = None
            if decoded_sound is not None:
                audio, rate, audio_cache_hit = (decoded_sound[name] for name in ('audio', 'rate', 'decoder_was_resident'))
            else:
                from .decode_ahead import decode_sound, sound_key, within_room
                if model_cache is not None:
                    audio_key = sound_key(base)
                    audio_vae = model_cache.take('audio_vae', audio_key)
                    model_cache.make_room('audio_vae', 1*2**30, model=audio_vae, ram_need=256*2**20)
                audio_cache_hit = audio_vae is not None
                if audio_vae is None:
                    from .vae_weights import load_audio_vae
                    audio_vae, _ = load_audio_vae(base)
                if model_cache is not None:
                    model_cache.put('audio_vae', audio_key, audio_vae)
                audio_vae.eval().requires_grad_(False)
                print(json.dumps({'event': 'decode_phase', 'phase': 'Decoding audio'}), flush=True)
                audio = within_room(lambda: decode_sound(audio_vae, audio_latents, 'cuda'), give_way=give_way)
                rate = audio_vae.config.sampling_rate
            if continuation is not None:
                if audio_lead_in_callback is not None:
                    from .continuation import capture_audio_lead_in
                    audio_lead_in_callback(capture_audio_lead_in(audio, continuation, rate))
            if hide_tail_frames:
                audio = audio[:, :round(kept_frames * 40 / 24) * 800]
            if continuation is not None:
                audio = audio[:, continuation['audio_latents'] * 800:]
            audio_level = {'audio_rms': float(audio.square().mean().sqrt()) if audio.numel() else 0.,
                           'audio_peak': float(audio.abs().max()) if audio.numel() else 0.,
                           'audio_samples': int(audio.shape[-1])}
            del audio_vae
            if decoded_sound is None:
                gc.collect()
                torch.cuda.empty_cache()
            audio_seconds = time.perf_counter() - audio_start
            if artifacts_dir:
                import wave
                phase('audio_save')
                tick = time.perf_counter()
                np.save(artifacts_dir / 'audio.npy', audio.numpy(), allow_pickle=False)
                # Preserve exact float audio above; WAV is an independently playable copy.
                pcm = (audio.clamp(-1, 1).t().contiguous().numpy() * 32767).round().astype('<i2')
                with wave.open(str(artifacts_dir / 'audio.wav'), 'wb') as wav:
                    wav.setnchannels(audio.shape[0])
                    wav.setsampwidth(2)
                    wav.setframerate(rate)
                    wav.writeframes(pcm.tobytes())
                artifact_seconds += time.perf_counter() - tick
        destination.parent.mkdir(parents=True, exist_ok=True)
        encode_started = time.perf_counter()
        phase('mp4_save')
        picture = frames
        if output_size is not None:
            # The model rendered a larger size; only the picture is scaled.
            from .output_fit import fit_frames
            picture = fit_frames(frames, *output_size)
        if writer is not None:
            if rate != writer.rate:
                raise ValueError('The sound decoder and its configuration name different sampling rates')
            if saving is not None:
                saving.result()
                artifact_seconds += time.perf_counter() - encode_started
                streamed_timings['frames_saved_beside_seconds'] = saving.seconds
                encode_started = time.perf_counter()
            writer.finish(audio)
            replace(temporary, destination)
        elif original_audio is not None:
            from .original_audio import mux
            # Encode picture only; audio never enters the model decoder or AAC encoder.
            try:
                encode_video(picture, fps=FPS, output_path=str(temporary))
                if 'segment' in original_audio:
                    # Keep the complete new picture grid for the ordinary
                    # join. Standalone/editor block playback still has its
                    # exact source sound; the final join ignores this track.
                    info = dict(original_audio, start_sample=original_audio['segment']['start_sample'],
                                end_sample=original_audio['segment']['end_sample'], full_source=False)
                    original_receipt = mux(temporary, destination, info, trim_video=False)
                    original_receipt['segment'] = original_audio['segment']
                else:
                    original_receipt = mux(temporary, destination, original_audio)
                if artifacts_dir:
                    from .monitoring import save
                    save(artifacts_dir / 'original-audio.json', original_receipt)
            finally:
                temporary.unlink(missing_ok=True)
        else:
            encode_video(picture, fps=FPS, output_path=str(temporary), audio=audio, audio_sample_rate=rate)
            replace(temporary, destination)
        frame_count = len(frames)
        if wide is not None:
            tenbit = _write_10bit(wide, output_10bit, output_size, audio, rate, FPS, phase)
    except InvalidPixels as error:
        if int8:
            raise vae_int8.failure(error) from error
        raise
    finally:
        if writer is not None:
            writer.stop()                       # a finished file was renamed
            if saving is not None:
                saving.thread.join()
        if wide_path is not None:
            from .video_10bit import discard_store
            wide = picture = None
            discard_store(wide_map, wide_path)
        if rgb_mapping is not None:
            del frames
            rgb_mapping._mmap.close()
            retained = Path(artifacts_dir) if artifacts_dir else directory
            if (continuation is not None or hide_tail_frames or original_audio is not None) and (retained / 'rgb-new.npy').is_file():
                replace(retained / 'rgb-new.npy', retained / 'rgb.npy')
    paging.mark(None)
    return {**({'original_audio': original_receipt} if original_receipt is not None else {}),
            **({'output_10bit': tenbit} if output_10bit is not None else {}),
            'vae_load_seconds': load_seconds, 'video_decode_seconds': video_decode_seconds,
            'vae_linear_compute_cache': linear_compute_cache, 'vae_compute_cache_preparation': compute_cache_metrics,
            'resident_vae_cache_hit': vae_cache_hit, 'resident_audio_vae_cache_hit': audio_cache_hit,
            'vae_preload_seconds': preload_seconds,
            **audio_level,
            'audio_load_decode_seconds': audio_seconds, 'encode_seconds': time.perf_counter() - encode_started,
            'decoded_artifact_save_seconds': artifact_seconds,
            'video_written_while_decoding': writer is not None,
            'encoder_wait_seconds': streamed_timings.get('encoder_wait_seconds'),
            'frames_saved_beside_seconds': streamed_timings.get('frames_saved_beside_seconds'),
            'frames_moved_beside': streamed_timings.get('frames_moved_beside', False),
            'streamed_video_output': stream_output, 'streamed_vae_weights': stream_weights,
            'vae_resident_blocks': resident_blocks,
            'decoded_nonfinite_values': invalid_values,
            'vae_compiled_blocks': compiled_blocks, **int8_metrics,
            'video_postprocess_seconds': streamed_timings.get('video_postprocess_seconds'),
            'vae_pinned_weight_bytes': pinned_bytes,
            'decode_save_seconds': time.perf_counter() - started,
            'decode_paging': paging.rows,
            'decode_chunks': chunks if len(chunks) <= CHUNK_RECORDS else chunks[:CHUNK_RECORDS // 2] + chunks[-(CHUNK_RECORDS // 2):],
            'vae_offload': offload_stats, 'frames': frame_count, 'output': str(destination)}


# For a decoder that was planned whole on the card and now comes from the disk, layer by layer.
BY_LAYERS = dict(offload=True, pin_weights=False, preload=False, stream_weights=True, tile_group=True, prefetch=True)


def fp16_within_the_card(latents, options, budget=None):
    """The options of an FP16 decode that begins where the INT8 one ran out: with as many blocks on the card as it has room for now. The plan
    was made for an emptier card, and its blocks alone may be more than the INT8 decoder took. The picture does not depend on their number.
    `budget`: the least Windows gave this process while that decode ran. To a process that holds next to nothing, as this one does now, it
    offers the whole card again, and takes it back as soon as it is used."""
    from . import room
    from .policy import decoder_block_bytes
    from .resident_models import DECODE_SLACK_BYTES, DECODE_SLACK_FRACTION, STREAMED_DECODE_BYTES
    from .vae_int8 import card_room, tiles_of
    options, kept = dict(options), options.get('model_cache')
    if getattr(kept, 'decoder_for_int8', None) is True:
        # First what it may put off the card.
        options['resident_blocks'] = min(options.get('resident_blocks', 0), kept.room_without_int8().get('resident_blocks', 0))
    left = room.left()
    if left is None:
        return options
    left = min(left, card_room(kept))
    if budget is not None and (said := room.read()) is not None:
        left = max(0, min(left, budget - max(said['local']['usage_bytes'], room.reserved())))
    clip = STREAMED_DECODE_BYTES * max(1, tiles_of(dict(width=latents.shape[-1] * 16, height=latents.shape[-2] * 16)) / 28)
    fit = max(0, int((min(left - DECODE_SLACK_BYTES, left / (1 + DECODE_SLACK_FRACTION)) - clip)
                     // decoder_block_bytes(linear_compute_cache=bool(options.get('linear_compute_cache')))))
    if options.get('offload'):
        options['resident_blocks'] = min(options['resident_blocks'] if 'resident_blocks' in options else 0, fit)
    elif fit < 36:
        # By layers, as a plan that reads blocks does: each one that is off the card comes once for a clip, not once for each of its tiles.
        options.update(BY_LAYERS, resident_blocks=fit)
    print(json.dumps(dict(event='decode_fp16_within', left_bytes=int(left), resident_blocks=options.get('resident_blocks', 0))), flush=True)
    return options


def decode_without_int8_when_it_fails(decode):
    """A failure of the INT8 decoder (vae_int8) does not lose the sampled video: the FP16 decoder decodes it from the start."""
    @functools.wraps(decode)
    def run(latents, audio_latents, out_path, **options):
        from . import room, vae_int8
        try:
            return decode(latents, audio_latents, out_path, **options)
        except vae_int8.Failed as error:
            reason, text = error.reason, str(error)[:300]
            vae_int8.remember('separate', reason, error.__cause__ or error)
        # Outside the handler: the failed decode's frames, and the weights they hold, are released before loading.
        print(json.dumps(dict(event='decode_without_int8', reason=reason, error=text)), flush=True)
        budget = room.facts().get('budget_bytes') if reason == 'gpu_memory' else None      # asked before the card is emptied

        def release():
            if options.get('model_cache') is not None:
                options['model_cache'].drop('video_vae', 'Decoding without the INT8 decoder')
            gc.collect()
            torch.cuda.empty_cache()
        release()
        if reason == 'gpu_memory':
            options = fp16_within_the_card(latents, options, budget)
        said = dict(vae_int8=False, vae_int8_not_used=reason)
        try:
            return dict(decode(latents, audio_latents, out_path, **dict(options, decoder_int8=False)), **said)
        except Exception as error:
            smallest = options.get('offload') and not options.get('resident_blocks')
            if reason != 'gpu_memory' or smallest or not room.card_full(error):
                raise
        if not options.get('offload'):
            options = dict(options, **BY_LAYERS)
        # Less than was counted on: with no block staying on the card there is no smaller decoder.
        print(json.dumps(dict(event='decode_fp16_within', left_bytes=None, resident_blocks=0)), flush=True)
        release()
        return dict(decode(latents, audio_latents, out_path, **dict(options, decoder_int8=False, resident_blocks=0)), **said)
    return run


def decode_again_when_invalid(decode):
    """A decode that returns non-numbers is checked, then run once more without compiled blocks.

    The decoder's weight files are hashed first: a file that differs from the tested one is named and no second decode
    runs (the launcher's repair then hashes and downloads it again). Otherwise the second decode keeps full-precision
    weights, computes in bfloat16 (the same activation size as float16, with the range of float32), compiles no
    decoder block and holds none resident, so it asks the card for little more than the first. A sound decode is not
    affected. When the second one is invalid too, nothing is saved and the first error is what is reported, with what
    both decodes knew; any other failure of the second one is raised as it is. Latents that are not numbers are not
    decoded again.

    A kernel that cannot be compiled, or whose compiled file the driver refuses (#1582), does not lose the sampled
    video either: the decode runs once more with its own settings and no compiled block. Its values then differ from a
    compiled decode's by the rounding vae_tiles.compile_blocks describes.
    """
    @functools.wraps(decode)
    def run(latents, audio_latents, out_path, **options):
        failed = None
        if options.get('compile_decoder', True):
            try:
                return checked(latents, audio_latents, out_path, **options)
            except Exception as error:
                from .kernel_failure import compile_failed
                if not compile_failed(error):
                    raise
                failed = kernel_failure(error)
            # Outside the handler: the failed decode's frames, and the weights they hold, are released before loading.
            release(options.get('model_cache'), 'Decoding without compiled blocks')
            options = dict(options, compile_decoder=False)
        result = checked(latents, audio_latents, out_path, **options)
        return result if failed is None else dict(result, decode_without_compiling=failed)

    def kernel_failure(error):
        """The sampled video is kept: decoding goes on without compiling, and later processes compile into a clean folder."""
        reason = f'{type(error).__name__}: {error}'.split('\n\nSet TORCH')[0][:300]
        from .kernel_failure import clean_next_time
        clean_next_time(error, reason)
        print(json.dumps(dict(event='decode_without_compiling', reason=reason)), flush=True)
        return reason

    def release(cache, reason):
        if cache is not None:
            for role in ('video_vae', 'audio_vae'):
                cache.drop(role, reason)
        gc.collect()
        torch.cuda.empty_cache()

    def checked(latents, audio_latents, out_path, **options):
        try:
            return decode(latents, audio_latents, out_path, **options)
        except InvalidPixels as error:
            # Not the error itself: it holds the failed decode's frames.
            first, share, report = str(error), error.share, error.report
        if latents is not None and not bool(torch.isfinite(latents).all()):
            raise InvalidPixels(first)
        # Outside the handler: the failed decode's frames, and the weights they hold, are released before loading again.
        print(json.dumps(dict(event='decode_retry', reason=first)), flush=True)
        release(options.get('model_cache'), 'Decoding again without compiled blocks')
        from . import decoder_files
        damaged = decoder_files.damaged(options.get('base'))
        if damaged:
            decoder_files.forget(options.get('base'), damaged)
            raise decoder_files.DecoderFilesDamaged(damaged, report)
        again = dict(dict(options, **BY_LAYERS), resident_blocks=0, linear_compute_cache=False, model_cache=None, wide_numbers=True,
                     compile_decoder=False)
        try:
            result = decode(latents, audio_latents, out_path, **again)
        except InvalidPixels as error:
            raised = InvalidPixels(first)
            raised.share = share
            raised.report = dict(first=report, second=error.report, decoder_files_verified=damaged is not None)
            raise raised from error
        return dict(result, decode_retried=True, decode_retry_reason=first, decoder_files_verified=damaged is not None)
    return run


decode_to_file = decode_again_when_invalid(decode_without_int8_when_it_fails(decode_to_file))


CHUNK_RECORDS = 64


class _Way:
    """What a decode gives up while it runs, clip by clip, where other programs take the card: models it does not use, then clips of fewer
    tiles at once. The picture is the same either way. The finished latents are kept, so a decode that stands still can begin again.
    give(bytes): what else of its own may leave the card with the picture the same to the bit, before anything is made smaller."""
    def __init__(self, give_way, tiles, smallest, give=None):
        from . import room
        self.give = give
        self.room, self.give_way, self.tiles, self.smallest, self.done = room, give_way, tiles, smallest, 0

    def idle(self, size):
        held = torch.cuda.memory_reserved()
        self.give_way(size)
        torch.cuda.empty_cache()
        return max(0, held - torch.cuda.memory_reserved())

    def smaller(self):
        fewer = getattr(self.tiles, 'fewer', None)
        return fewer is not None and fewer()

    def __enter__(self):
        from contextlib import ExitStack
        self.room.facts()       # the account of the card starts here: what was before was another stage's
        self.open = ExitStack()
        self.open.enter_context(self.room.limited())
        self.guard = self.open.enter_context(self.room.pace.guard(give=self.give, smaller=self.smaller, idle=None if self.give_way is None else self.idle))
        if self.smallest:
            # No smaller decoder is left to try where this one runs out: it is not limited, only watched.
            self.room.let_go()
        return self

    def __exit__(self, *failed):
        self.open.close()
        self.tiles = self.give = self.give_way = None       # the decoder leaves the card before the sound is decoded; this stays for its report

    def clip_done(self, done, total, elapsed):
        size, self.done, first = done - self.done, done, not self.done
        # The first clip also compiles; the last one is often a shorter one and is nobody's measure.
        self.room.beat('decode', done, 'clip', fresh=first, left=(total - done) / size if size > 0 else None, lost=elapsed)

    def report(self):
        memory = self.room.facts()
        return dict(**(dict(decode_gave_way=self.guard.done[:16]) if self.guard.done else {}), **(dict(decode_memory=memory) if memory else {}))


class _ChunkReader:
    """One decoded chunk for the report: frames done, seconds since the decode began, and the device's memory, clock,
    power and clock-limit reasons at that moment, so a decode that slows part way can be told apart (memory running
    short, or the clock held down). NVML is opened once, as the GPU monitor does; a reading the driver does not offer is
    left out, and none of this may stop the decode. On Windows also what this process has on the card and what the system
    grants it, and what all programs hold: the driver's free memory does not show that part of it was moved to the host."""
    def __init__(self):
        self.windows = False        # whether Windows has said anything so far
        try:
            from .monitoring import nvml_device
            self.lib, self.handle, _ = nvml_device()
        except Exception:
            self.lib = self.handle = None

    def read(self, done, elapsed):
        import ctypes
        import torch
        from . import room
        row = dict(done=done, elapsed_seconds=round(float(elapsed), 3))
        for name, read in (('allocated_bytes', torch.cuda.memory_allocated), ('reserved_bytes', torch.cuda.memory_reserved),
                           ('device_free_bytes', room.free)):
            try:
                row[name] = int(read())
            except Exception:
                pass
        said = room.read()
        if said is not None:
            self.windows = True
            row.update(local_usage_bytes=int(said['local']['usage_bytes']), local_budget_bytes=int(said['local']['budget_bytes']))
        if self.lib is None:
            return row
        if self.windows:
            from .monitoring import Memory
            memory = Memory()
            try:
                if self.lib.nvmlDeviceGetMemoryInfo(self.handle, ctypes.byref(memory)) == 0:
                    row['device_used_bytes'] = int(memory.used)
            except Exception:
                pass
        for name, call, extra in (('sm_clock_mhz', 'nvmlDeviceGetClockInfo', (1,)), ('power_mw', 'nvmlDeviceGetPowerUsage', ()),
                                  ('clock_reasons', 'nvmlDeviceGetCurrentClocksEventReasons', ())):
            value = ctypes.c_ulonglong() if name == 'clock_reasons' else ctypes.c_uint()
            try:
                if getattr(self.lib, call)(self.handle, *extra, ctypes.byref(value)) == 0:
                    row[name] = int(value.value)
            except Exception:
                pass
        return row

    def close(self):
        lib, self.lib = self.lib, None
        if lib is not None:
            try:
                lib.nvmlShutdown()
            except Exception:
                pass


def _write_10bit(wide, output_10bit, output_size, audio, rate, fps, phase):
    """Encode the 16-bit frames as the 10-bit file. The 8-bit file is already saved, so a
    failure here is reported in the result and does not fail the generation."""
    started = time.perf_counter()
    destination = Path(output_10bit['path'])
    temporary = destination.with_name(destination.stem + '.partial' + destination.suffix)
    try:
        from . import video_10bit
        from .shared_file import replace
        phase('mp4_save')
        picture = video_10bit.fit_frames16(wide, *output_size) if output_size is not None else wide
        video_10bit.write(picture, temporary, fps=fps, codec=output_10bit.get('codec', 'h264'),
                          audio=audio, audio_sample_rate=rate)
        replace(temporary, destination)
        return dict(saved=True, path=str(destination), codec=output_10bit.get('codec', 'h264'),
                    seconds=time.perf_counter() - started)
    except Exception as error:
        if isinstance(error, MemoryError) or type(error).__name__ in (
                'OutOfMemoryError', 'CancelledError', 'InterruptProcessingException'):
            raise
        return dict(saved=False, error=type(error).__name__, seconds=time.perf_counter() - started)
    finally:
        temporary.unlink(missing_ok=True)
