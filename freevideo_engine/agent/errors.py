"""Stable Agent error vocabulary. Backend exception text is never a public message.

Only implemented errors belong here. Future editor reasons (locked, overlap,
range, text, audio_full, MissingGlyphs) stay reserved until those routes exist.
"""
from contextvars import ContextVar
import errno
import math
from pathlib import Path
import re
import uuid
from ..image_gen.failure import STAGES as IMAGE_STAGES
from ..image_gen.loras import ERRORS as LORA_ERRORS, MESSAGE_EN as LORA_MESSAGE_EN, MESSAGE_ZH as LORA_MESSAGE_ZH

REQUEST_ID = ContextVar('agent_request_id', default=None)
# The work session a token request belongs to (sessions.py); jobs and productions record it.
SESSION = ContextVar('agent_session', default=None)
_UNREAD_USAGE = object()
# The operation digest a confirmation approves: method, route, path values and body without ref.
CONFIRM = ContextVar('agent_confirm', default=None)
# code: HTTP status, retryable, public message, concrete recovery action
ERRORS = {
    'forbidden': (403, False, 'This caller cannot write this session event.', 'Only the user may stop or continue a session or answer a confirmation; steps are written by the server.'),
    'session_full': (409, False, 'This session has reached its event limit.', 'Create a new session with POST /freevideo/agent/v1/sessions.'),
    'lan_unavailable': (409, False, 'LAN settings require a launcher installation.', 'Complete installation in the FreeVideo launcher on this computer. 请在本机 FreeVideo 启动器中完成安装。'),
    'page_session_required': (403, False, 'A valid page session and CSRF header are required.', 'Reload the page served by this FreeVideo instance and repeat the action.'),
    'page_only': (403, False, 'This is for the FreeVideo page only.', 'Ask the user to do this on the FreeVideo page themselves.'),
    'redirect_forbidden': (403, False, 'A credentialed request cannot follow a cross-origin redirect.', 'Connect directly to the intended FreeVideo instance using its verified HTTP or HTTPS endpoint.'),
    'method_not_allowed': (405, False, 'This method is not registered for the requested endpoint.', 'Read GET /freevideo/agent/v1/openapi.json and use the documented method.'),
    'unauthorized': (401, False, 'The bearer token is missing or incorrect.', 'Read the token file described by GET /freevideo/agent/v1/connect and send Authorization: Bearer <token>.'),
    'no_token': (0, False, 'The local bearer token is unavailable.', 'Start FreeVideo, then read GET /freevideo/agent/v1/connect.'),
    'unreachable': (0, True, 'The FreeVideo server could not be reached.', 'Start FreeVideo and retry the request.'),
    'invalid_json': (400, False, 'The request body must contain valid JSON; malformed JSON was received.', 'Send a JSON object with Content-Type: application/json.'),
    'invalid_request': (422, False, 'The request contains invalid fields.', 'Correct every field listed in details and resend the request.'),
    'invalid_media': (422, False, 'The supplied media is invalid or unreadable.', 'Upload a readable image, video or audio file with a supported extension using POST /freevideo/agent/v1/media.'),
    'invalid_edit': (422, False, 'The image edit recipe or document is invalid.', 'Read GET /freevideo/agent/v1/schema and correct the edit recipe before retrying.'),
    'invalid_screenplay': (400, False, 'The screenplay contains invalid fields.', 'Fix every listed problem, then call freevideo_drama_plan again.'),
    'too_large': (413, False, 'The request exceeds the permitted byte limit.', 'Reduce the upload to the limit_bytes value in details and retry.'),
    'unsupported_media_type': (415, False, 'Content-Type must be application/json or a supported media upload.', 'Send JSON with Content-Type: application/json; use multipart/form-data only for POST /media.'),
    'not_found': (404, False, 'The requested job, film or asset does not exist.', 'List /freevideo/agent/v1/jobs, /drama or /library and select an existing ID.'),
    'no_video': (409, False, 'The source job has no finished video.', 'GET /freevideo/agent/v1/jobs/{id} and wait for a succeeded job containing result.video.'),
    'not_ready': (503, True, 'The FreeVideo installation is not ready.', 'In Settings, under Models, select "Check installation", then "Install", and finish setup. If the installation token is unsafe or incomplete, restore a regular non-symlink agent/token owned by your account, or remove that token and restart FreeVideo.'),
    'page_required': (409, True, 'This needs the FreeVideo page open in a browser.', 'Ask the user to open FreeVideo in their browser, then retry.'),
    'busy': (409, True, 'The requested resource is currently in use.', 'Wait retry_after_seconds, read GET /freevideo/agent/v1/queue, then retry the request.'),
    'conflict': (409, False, 'The requested operation conflicts with the current state.', 'Read the current job with GET /freevideo/agent/v1/jobs/{id} before retrying.'),
    'dependency_failed': (409, False, 'A required job did not succeed.', 'Read the dependency jobs, resume failed generation, then submit the dependent job with a new ref.'),
    'cancelled': (409, False, 'The job was cancelled.', 'Resume the generation with POST /freevideo/agent/v1/jobs/{id}/resume if you want it to continue.'),
    'lost': (409, True, 'The backend no longer has this job result.', 'Read the job; resume generation or submit a new non-generation job with a new ref.'),
    'server_restarted': (409, False, 'The server restarted and cleared this run before the result was fetched.', 'Submit the request again.'),
    'expired': (409, False, 'The server keeps results for a limited time and cleared this one before it was fetched.', 'Submit the request again.'),
    'checksum': (409, True, 'The video fetched from the server was incomplete or damaged, so it was not saved.', 'Resume the job to fetch the result again.'),
    'canvas_interrupted': (409, False, 'The generation service restarted during this run, and nothing from it was kept.', 'Run it again.'),
    'director_stopped': (409, False, 'The built-in director stopped working on this film after repeated errors.', 'Choose a take for each remaining shot, or change the film: the director then tries again.'),
    'interrupted': (409, True, 'The job was interrupted; completed blocks are retained.', 'POST /freevideo/agent/v1/jobs/{id}/resume to continue generation.'),
    'generation_failed': (409, True, 'Generation failed; completed blocks are retained.', 'POST /freevideo/agent/v1/jobs/{id}/resume to retry unfinished blocks.'),
    'insufficient_memory': (409, False, 'The requested generation exceeds the available memory budget.', 'Use the alternatives in details, or wait until the graphics memory named there is free, then submit a new job with a new ref.'),
    'out_of_memory': (409, True, 'The backend ran out of memory.', 'POST /freevideo/agent/v1/jobs/{id}/resume using the existing job ID once more memory is free.'),
    'vlm_unavailable': (503, True, 'The local vision-language service is unavailable.', 'In Settings, under Models, install the prompt model, then retry.'),
    'vlm_failed': (409, True, 'The local vision-language request failed.', 'Submit the question again with a new ref.'),
    'model_missing': (503, False, 'The required local model is not installed.', 'In Settings, under Models, install the prompt model, then retry.'),
    'ram_space': (409, True, 'The local model has insufficient available system memory.', 'Retry with a new ref once more memory is free.'),
    'context_length': (422, False, 'The question and images exceed the local model context limit.', 'Shorten the question or send fewer images, then submit with a new ref.'),
    'invalid_output': (409, True, 'The backend output is invalid or unavailable.', 'Restore the saved output, then POST /freevideo/agent/v1/jobs/{id}/resume; for a vision-language job, submit a new request.'),
    'vlm_invalid_json': (409, True, 'The local model returned an answer that is not valid JSON.', 'Submit the question again with format=json and a new ref.'),
    'timeout': (504, True, 'The backend did not finish within its time limit.', 'Read the job before retrying; resume generation or resubmit the question with a new ref.'),
    'image_size': (422, False, 'The image exceeds the limit of 268 megapixels.', 'Resize the image to at most 268 megapixels, upload it, and submit with a new ref.'),
    'unsupported_media': (422, False, 'The local model accepts images, not this media type.', 'Use POST /freevideo/agent/v1/media/frame to extract an image before asking the model.'),
    'internal_error': (500, True, 'An internal error prevented this operation from completing.', 'Read the job list and report request_id if the error persists.'),
    'local_only': (403, False, 'This works only for programs on the computer that runs FreeVideo; this request came from another device. The token is not checked.', 'Run the client on that computer and use its own address (127.0.0.1), or reach that address from here through an SSH tunnel.'),
    'device_not_allowed': (403, False, 'The person at the computer that runs FreeVideo has not allowed other devices to use the assistant.', 'Ask them to allow it on that computer, then send it again.'),
    'file_not_allowed': (403, False, 'The person at the computer that runs FreeVideo has to allow this file first; nothing of it was kept.', 'details.reason ask: tell the user to choose "Allow" on that computer, then wait for the user as you always do (GET /inbox?wait=50, MCP: freevideo_wait): the wait ends once they have answered (files_answered), or when no answer came; send the same file again then, not before. closed: the same, but they have to open FreeVideo there first. full: other files wait for an answer; send this one again once one of them has it. refuse: do not send it again; go on without it and say so.'),
    'device_waits': (429, True, 'Too much this device asked for still waits.', 'Try again once the assistant has taken what was sent before.'),
    'origin_forbidden': (403, False, 'Origin must match this FreeVideo instance; a different origin was received.', 'Open the page served by this FreeVideo instance, or use a local command-line client without Origin.'),
    'continuation_unavailable': (409, False, 'This backend cannot continue video blocks.', 'Use POST /plan for a supported single block (unknown limit: seconds<=15), or enable continuation and resume.'),
    'not_resumable': (409, False, 'Only failed, interrupted or cancelled generation jobs can resume.', 'Read the job; wait for active jobs or submit a new job for a different request.'),
    'idempotency_conflict': (409, False, 'This idempotency key was already used for different request content.', 'Resend the original content with this key, or use a new ref for the changed request.'),
    'source_missing': (409, False, 'A completed source block is no longer available.', 'Restore the completed block before resuming, or submit a new job.'),
    'storage_unavailable': (503, True, 'The task receipt or media could not be stored.', 'Restore write access and free disk space, then retry the request.'),
    'invalid_range': (416, False, 'Range must select bytes inside this file; an invalid range was received.', 'Remove the Range header to download the complete file.'),
    'chain_unavailable': (503, True, 'The continuous generation backend is unavailable.', 'Start FreeVideo with the continuous generation backend enabled, then retry.'),
    'elsewhere': (503, True, 'Another FreeVideo is already running on this computer and handles generation.', 'Close the other FreeVideo, then try again.'),
    'chain_missing': (409, True, 'The saved chain receipt is unavailable.', 'Restore the chain receipt and retry resume, or submit a new job.'),
    'join_failed': (409, True, 'The generated blocks could not be joined; completed blocks are retained.', 'POST /freevideo/agent/v1/jobs/{id}/resume to retry joining the completed blocks.'),
    'chain_too_long': (422, False, 'One continuous shot can have up to 1440 parts. Make it shorter.', 'Submit a new job with a smaller seconds, or cut to a new shot with a new job without continue_from; continue_from counts the parts of the video it continues.'),
    'chain_short_parts': (422, False, 'With a part shorter than 10 seconds, one continuous shot can have up to 4 parts. Make every part at least 10 seconds long, or use fewer parts.', 'Submit a new job whose continuing parts are at least 10 seconds, with fewer parts, or with first_frame_reference true; continue_from counts the parts of the video it continues.'),
    'chain_rejected': (409, False, 'The continuous backend rejected this generation.', 'Read GET /freevideo/agent/v1/capabilities and submit a supported generation request.'),
    'invalid_wait': (422, False, 'wait must be a finite nonnegative number of seconds.', 'Use wait=0 or wait=25; larger valid values are clamped to 25 seconds.'),
    'invalid_resume': (422, False, 'resume accepts an empty object or an optional ref only.', 'Send {} or {"ref":"resume-1"}; submit a new job to change generation parameters.'),
    'invalid_library_id': (422, False, 'day and run must identify a saved library video.', 'GET /freevideo/agent/v1/library and use an existing YYYY-MM-DD/32-hex ID.'),
    'invalid_capabilities_query': (422, False, 'The capabilities query contains invalid size, task or material fields.', 'Use width=1344&height=768&task=t2va&adapters=0, or correct all fields in details.'),
    'unsupported_comfyui': (503, False, 'FreeVideo’s generation endpoint is not available.', 'In the FreeVideo launcher, open Settings and click Repair.'),
}

# Publishing plugins (internal; only reachable with FREEVIDEO_PLUGINS=1).
from .plugin_publish_tools import error_codes as _plugin_publish_codes  # noqa: E402
ERRORS.update(_plugin_publish_codes())


def listed():
    """The errors a client is told of: those of plugins only while plugins are open."""
    from ..plugin_routes import enabled
    return ERRORS if enabled() else {code: row for code, row in ERRORS.items() if not code.startswith('plugin_')}


# not_ready predates productions and also means installation-not-ready (503).
# Preserve that runtime contract while the pure production code keeps its 409.
PRODUCTION_STATUS = {'not_ready': 409}
ERRORS.update({
    'capabilities_computing': (503, True, 'This computer is still working out what it can generate.', 'Wait retry_after_seconds, then retry the request.'),
    'unknown_shot': (404, False, 'The shot does not exist.', 'Use a shot id from the production view.'),
    'unknown_take': (404, False, 'The take does not exist.', 'Use a take number from this shot in the production view.'),
    'take_not_ready': (409, False, 'The take is stale or has not succeeded.', 'Choose a succeeded, non-stale take, or reshoot this shot.'),
    'chosen_by_user': (409, False, 'This shot was chosen by the user.', 'Leave this shot unchanged; only the user may change it.'),
    'nothing_to_cancel': (409, False, 'There are no unfinished takes or joins to cancel.', 'Choose completed takes, reshoot a shot, or finish the production.'),
    'not_allowed': (409, False, 'Only the user may stop or continue this film.', 'Wait for the user to stop or continue the film.'),
    'already_ended': (409, False, 'This film has already ended.', 'Use an unfinished, uncancelled production.'),
    'needs_confirmation': (409, False, 'The user must approve this operation first.', 'Wait with freevideo_wait (no id) for the user\'s answer; once approved, repeat the same call unchanged.'),
    'declined_by_user': (409, False, 'The user declined this operation.', 'Do not repeat this call. Say in one sentence that it was not started, and wait for the next message.'),
    'stopped_by_user': (409, False, 'The user stopped this session.', 'Do not retry, start a new session or leave: wait for what the user says next (GET /freevideo/agent/v1/inbox?wait=50; MCP: freevideo_wait without id).'),
    'turn_abandoned': (409, False, 'The user gave up on this turn.', 'Stop working on it. Wait for the next message from the user; do not retry.'),
    'reshoot_limit': (409, False, 'This shot reached its generation limit.', 'Choose the best existing take and go on with the rest; say once at the end which shot it was.'),
    'production_limit': (409, False, 'This film reached its child job limit.', 'Choose the best existing takes and finish the film with them; say so once at the end.'),
    'managed_by_production': (409, False, 'This job belongs to a film and cannot be resumed on its own.', 'This take belongs to a film; reshoot the shot or wait for the user to continue.'),
    'submit_interrupted': (409, True, 'The server stopped before it confirmed whether this take was submitted.', 'Reshoot this shot.'),
})
ERRORS.update({
    'stale_revision': (409, False, 'The card changed since you read it.', 'Apply your change to error.card and send its revision.'),
    'changed_by_user': (409, False, 'The user changed this part of the card.', "Keep the user's change; do not change it back. Go on with the rest, and say once at the end what was left as it is."),
    'card_in_use': (409, False, 'An unfinished film uses this card.', 'Keep this card, go on, and say that it was kept.'),
    'already_generating': (409, False, 'Reference images for this card are already being made.', 'Wait for error.job to end, then get the card.'),
    'project_changed': (409, False, 'The project changed since you read it.', 'Apply your operations to error.project and send its revision.'),
    'canvas_changed': (409, False, 'The canvas changed since you read it; nothing was written.', 'Read the cards in error.changed again (the whole canvas when it is null), keep what others changed, and send a new request with error.current_revision.'),
    'card_in_hand': (409, True, 'The user is working on this card now; nothing was written.', 'Do the other changes first. Then read the cards in error.cards again and send the change; leave them as they are when it still answers this.'),
    'clip_in_hand': (409, True, 'The user has a part in this operation in hand or changed it since the message; nothing was written.', 'Leave the parts in error.clips as the user has them. Do the rest without them, and say once at the end what was left.'),
    'clip_busy': (409, True, 'A part in this operation is still generating.', 'Wait for its job to end, get the project, then send the operations again.'),
    'clip_locked': (409, False, 'A part in this operation is on a track the user locked.', 'Leave the locked track unchanged and go on with the rest; say once at the end what was not changed because it is locked.'),
    'audio_full': (409, False, 'There is no free sound track for this operation.', 'Move or remove sound in error.project at that place, then retry.'),
    'overlap': (409, False, 'The operation would overlap parts that cannot move.', 'Choose another frame or move the parts in the way first.'),
    'missing_glyphs': (422, False, 'Text in the project uses characters the bundled fonts cannot draw.', 'Change the text of the parts listed in details, then export the new revision.'),
    'image_changed': (409, False, 'The image changed since you read it.', 'Apply your operations to error.image and send its revision.'),
    'layer_locked': (409, False, 'An operation changes a layer the user locked.', 'Leave the locked layer unchanged and go on with the rest; say once at the end what was not changed because it is locked.'),
    'export_failed': (409, True, 'The export did not finish.', 'Read the project, then submit the export again with a new ref.'),
    'no_speech_model': (409, False, 'No speech model is installed on this machine.',
                        'Do not retry. Write the subtitle lines yourself with the subtitles edit, or tell the user the model is not installed.'),
    'speech_language': (409, False, 'The speech model does not cover the language of this sound.',
                        'Do not retry; tell the user the language is not supported, or write the lines yourself.'),
    'listen_failed': (409, True, 'Listening to the sound did not finish.',
                      'Read the project, then submit the listening job again with a new ref; if it fails again, write the lines yourself.'),
    'music_download_failed': (409, True, 'The music model could not be downloaded.',
                              'Tell the user the music model needs about 20 GB of free disk and a network connection, then '
                              'submit the music job again with a new ref; if it fails again, write the score yourself.'),
    'music_failed': (409, True, 'Composing the music did not finish.',
                     'Read the project, then submit the music job again with a new ref; if it fails again, write the score yourself.'),
    'stems_download_failed': (409, True, 'The sound separation model could not be downloaded.',
                              'Tell the user the model needs a network connection, then submit the job again with a new ref.'),
    'stems_failed': (409, True, 'Splitting the sound did not finish.',
                     'Read the project, then submit the job again with a new ref; if it fails again, leave the sound as it is.'),
    'sound_failed': (409, True, 'The sound of the cut was not finished.',
                     'Read the project, then submit the job again with a new ref; if it fails again, leave the sound as it is.'),
    'voice_failed': (409, True, 'Changing the voice did not finish.',
                     'Read the project, then submit the job again with a new ref; if it fails again, leave the sound as it is.'),
    'fast_not_ready': (409, False, 'The Fast level files are not downloaded on this machine.',
                       'Tell the user to choose Fast in the FreeVideo creation panel to download it, or submit '
                       'again with another quality such as "light"; do not retry with "fast" until it is downloaded.'),
    'level_not_here': (409, False, 'The chosen acceleration cannot be used now.',
                       'Read GET /freevideo/levels again and let the user choose; do not retry unchanged.'),
    'voice_model_missing': (409, False, 'The dubbing model is not ready on this machine.',
                            'Tell the user to install the dubbing model first; do not retry.'),
    'music_unavailable': (409, False, 'Music cannot be generated on a Mac yet.',
                          'Lay a music file the user has on the second sound track instead; do not retry.'),
    'no_speech': (409, False, 'No speech was found in the selection.',
                  'Do not retry; choose a stretch of sound with someone speaking.'),
    'shorten_unavailable': (409, False, 'Lines cannot be shortened here yet.',
                            'Write the shorter line yourself and send it with the other lines.'),
    'clip_source_unusable': (409, False, 'A clip\'s source is missing, or cannot be read as far as the clip uses it.',
                             'Read the project and check each clip\'s source: it must exist and play, and in + frames must stay '
                             'within its real length. Correct the project, then export the new revision.'),
})


# Static bilingual image reasons; backend exception strings never enter the API.
IMAGE_REASONS = {
    'small_memory': ('This Mac has less than 16 GB of memory and cannot generate images.',
                     '这台 Mac 的内存不足 16 GB，无法生成图片。'),
    'no_memory': ('Not enough GPU memory to generate this image. Try again.',
                  '显存不足，无法生成这张图。请重试。'),
    'busy_video': ('A video is generating. Try again when it finishes.', '视频正在生成，完成后再试。'),
    'pack_missing': ('The image model is not installed. It can be downloaded under "Models" in Settings.',
                     '图像生成模型还没有安装，可以在“设置”的“模型”里下载。'),
    'model_unavailable': ('The chosen image model needs an NVIDIA graphics card, which this computer does not have. Use Qwen-Image 2.1 instead.',
                          '所选的图像模型需要 NVIDIA 显卡，这台电脑没有。请改用 Qwen-Image 2.1。'),
    'model_unreadable': ('The image model files could not be read. On the Launch page of the launcher, choose "Stop FreeVideo", click "Check files" or "Repair" in the image model row, then start FreeVideo and try again.',
                         '无法读取图像模型的文件。请在启动器的“启动”页点“停止 FreeVideo”，在图像模型一栏点“检查文件”或“修复”，完成后重新启动再试。'),
    'device_unavailable': ('The graphics card is not available. Restart the computer, then generate again. If it happens again, update the NVIDIA driver.',
                           '显卡无法使用。请重启电脑后重新生成；如仍然出现，请更新 NVIDIA 显卡驱动。'),
    'gpu_kernels_failed': ("The graphics card's computation check did not pass. Update the graphics card driver, then restart FreeVideo. If the check still does not pass, download the report and report the problem.",
                           '显卡的计算检查未通过。请更新显卡驱动后重新启动 FreeVideo；如仍未通过，请下载报告并提交问题。'),
    'worker_exit': ('Image generation stopped unexpectedly. Try again.', '图像生成意外停止，请重试。'),
    'worker_stuck': ('The previous generation has not fully ended, so this image was not started. Wait a moment and try again. If it happens again, restart FreeVideo.',
                     '上一次生成还没有完全结束，这张图片未能开始生成。请稍后重试；如再次出现，请重启 FreeVideo。'),
    'timeout': ('This image took too long and was stopped. Try again.', '这张图片用时过长，已停止。请重试。'),
    'disk_full': ('Saving the image failed: the disk is full. Free some space, then generate again.',
                  '保存图片时出错：磁盘空间不够，空出空间后再生成。'),
    'generation_failed': ('Image generation ran into an error. Try again.', '图像生成时出错，请重试。'),
    'invalid_media': ('This image could not be read. Choose another image.',
                      '这张图无法读取。请重新选择一张。'),
    'invalid_request': ('The image settings are invalid. Adjust them and try again.', '图片设置有误，请调整后重试。'),
    'invalid_prompt': ('Enter a prompt first.', '请先填写提示词。'),
    'invalid_dimensions': ('The image size is outside what the chosen model supports. Change the size and try again.',
                           '图片尺寸超出所选模型支持的范围。请调整尺寸后重试。'),
    'invalid_seed': ('The seed is not valid. Clear it or use a smaller whole number, then try again.',
                     '随机种子无效。请清空种子或改用较小的整数后重试。'),
    'too_many_images': ('There are more reference images than the chosen model supports. Remove some and try again.',
                        '参考图超过所选模型支持的数量。请减少参考图后重试。'),
    'output_unwritable': ('FreeVideo could not save this image. Try again.',
                          'FreeVideo 未能保存这张图片，请重试。'),
    'expand_unpainted': ('Nothing was painted around it. Try again.', '外面没有画出来，请重试。'),
    'busy': ('Another image task is running. Wait for it to finish, then try again.',
             '还有图片任务在进行，完成后再试。'),
    'cancelled': ('The image was canceled.', '已取消这张图片。'),
}


def image_failure(code, report_id=None):
    """Only fixed sentences and a validated opaque report ID cross the image boundary."""
    code = code if isinstance(code, str) else 'generation_failed'
    en, zh = IMAGE_REASONS.get(code, IMAGE_REASONS['invalid_request'] if code.startswith('invalid_')
                             or code == 'too_many_images' else IMAGE_REASONS['generation_failed'])
    valid = isinstance(report_id, str) and re.fullmatch(r'[0-9a-f]{32}', report_id)
    return dict(reason=dict(en=en, zh=zh), report_id=report_id if valid and code not in LORA_ERRORS and code not in (
        'busy', 'cancelled', 'invalid_request', 'invalid_media', 'invalid_prompt', 'invalid_dimensions',
        'invalid_seed', 'too_many_images', 'disk_full', 'output_unwritable', 'expand_unpainted') else None)


# Recovery is a function of the committed task and phase, not just an error code.
IMAGE_ERRORS = {
    **LORA_MESSAGE_EN,
    'small_memory': IMAGE_REASONS['small_memory'][0],
    'invalid_request': 'The picture request contains invalid fields.',
    'invalid_prompt': 'The picture prompt must contain text.',
    'invalid_dimensions': 'Picture width and height must be integers of at least 256. More pixels than a model makes (Qwen-Image 2.1 about 16 megapixels, 4.3 with pictures; H3 Image about 24), or a side over 65472, are made smaller in the same shape, not refused.',
    'invalid_seed': 'The picture seed must be an integer from -9223372036854775808 to 18446744073709551615.',
    'invalid_media': 'A reference picture must be a regular file inside the input directory without symlinks.',
    'too_many_images': 'Too many reference pictures: Qwen-Image 2.1 takes at most 5 and H3 Image at most 16.',
    'busy': 'Another picture is being generated; this picture is waiting for it.',
    'busy_video': 'A video is being generated; this picture is waiting for it.',
    'pack_missing': 'The image model is not installed on this computer; tell the user to install it in FreeVideo first and do not retry.',
    'model_unavailable': 'This computer cannot run the chosen picture model (H3 Image or MOSS-Image on a Mac); submit again with model qwen-image-2.1-turbo or without a model.',
    'unknown_job': 'The image service no longer has this picture job.',
    'closed': 'The image service has shut down.',
    'image_unavailable': 'The image service is not loaded on this computer.',
    'no_memory': 'There is not enough GPU or system memory for this picture.',
    'model_unreadable': IMAGE_REASONS['model_unreadable'][0],
    'device_unavailable': IMAGE_REASONS['device_unavailable'][0],
    'gpu_kernels_failed': IMAGE_REASONS['gpu_kernels_failed'][0],
    'timeout': IMAGE_REASONS['timeout'][0],
    'generation_failed': IMAGE_REASONS['generation_failed'][0],
    'worker_exit': 'The image worker stopped before finishing this picture.',
    'worker_stuck': IMAGE_REASONS['worker_stuck'][0],
    'disk_full': IMAGE_REASONS['disk_full'][0],
    'output_unwritable': 'The image could not be saved (FreeVideo already moves aside a file in the way of its picture folder); submit again once with a new ref, and if it fails again tell the user in one sentence that FreeVideo could not save the image, with no folder names or paths.',
    'expand_unpainted': 'No try painted anything around the picture; submit it again with a new ref, or say in the prompt what is to be there.',
    'cancelled': 'The picture job was cancelled.',
}
IMAGE_REASONS.update({code: (LORA_MESSAGE_EN[code], LORA_MESSAGE_ZH[code]) for code in LORA_ERRORS})
for _code, _message in IMAGE_ERRORS.items():
    if _code not in ERRORS:
        ERRORS[_code] = (503 if _code in ('pack_missing', 'closed', 'image_unavailable') else 422,
                        _code in ('busy_video', 'unknown_job', 'closed', 'image_unavailable', 'worker_exit', 'worker_stuck'),
                        _message, 'Read the picture job before submitting a corrected request with a new ref.')
ERRORS['model_unavailable'] = (422, False, IMAGE_ERRORS['model_unavailable'],
                        'Submit the picture again with model qwen-image-2.1-turbo or without a model, using a new ref.')
ERRORS['pack_missing'] = (503, False, IMAGE_ERRORS['pack_missing'],
                        'Tell the user to install the image model in FreeVideo first; do not retry.')

RECOVERY = {
    'generate': 'POST /freevideo/agent/v1/jobs/{id}/resume to retry unfinished generation blocks.',
    'vlm': 'Submit the question again with a new ref.',
    'enhance': 'Submit the prompt enhancement again with a new ref.',
    'image': 'Submit the picture request again with a new ref.',
    'assemble': 'Submit the clip assembly again with a new ref.',
    'refine': 'Submit the second-pass generation again with a new ref.',
    'submission_unknown': 'Read the job list, then retry the original submission with the same ref.',
}
REPAIR = {
    'out_of_memory': 'Wait until more memory is free. ',
    'insufficient_memory': 'Use the alternatives in details, or wait until the graphics memory named there is free. ',
    'storage_unavailable': 'Restore write access and free disk space first. ',
    'source_missing': 'Restore the missing source first. ',
    'chain_missing': 'Restore the saved chain receipt first. ',
    'not_ready': 'In Settings, under Models, select "Check installation", then "Install" first. ',
    'model_missing': 'Install the required prompt model in Settings, under Models, first. ',
    'vlm_unavailable': 'Install or start the prompt model in Settings, under Models, first. ',
}


# A conversation that is not there: the user may delete one while the agent still works or waits in it.
SESSION_GONE = ('This conversation does not exist; the user may have deleted it.',
                'Do not repeat elsewhere what you were saying or doing for it. Call the wait again without a session '
                '(GET /freevideo/agent/v1/inbox?wait=50; MCP: freevideo_wait without id) and carry on in the session '
                'it names.')


def recovery(code, *, kind=None, stage='request', resumable=True):
    if kind == 'session' and code == 'not_found':
        return SESSION_GONE[1]
    if kind == 'image' and code in ('pack_missing', 'model_unavailable'):
        return ERRORS[code][3]
    if kind == 'image' and code == 'disk_full':
        return 'Tell the user to free disk space, then submit the picture again with a new ref.'
    if kind == 'music' and code == 'out_of_memory':
        return 'Submit the music job again with a new ref once more memory is free.'
    if kind in ('stems', 'sound', 'finish_sound', 'voice', 'voice_lines', 'voice_say') and code == 'out_of_memory':
        return 'Submit the job again with a new ref once more memory is free.'
    if kind == 'image' and code == 'no_memory':
        return 'Lower the picture dimensions or use fewer reference pictures, then submit with a new ref.'
    if kind in RECOVERY and stage == 'terminal':
        return REPAIR.get(code, '') + RECOVERY['refine' if kind == 'generate' and not resumable else kind]
    if stage == 'submission_unknown' and code in ('internal_error', 'storage_unavailable', 'unreachable'):
        return REPAIR.get(code, '') + RECOVERY['submission_unknown']
    action = ERRORS[code][3]
    if '/resume' in action:
        return 'Read the job status; submit a corrected new request with a new ref if no resumable generation exists.'
    return action


def request_id():
    return REQUEST_ID.get() or 'r-' + uuid.uuid4().hex


def safe_details(value):
    """Only schema-created diagnostics and numerical backend alternatives cross the boundary."""
    if isinstance(value, list):
        return [safe_details(v) for v in value]
    if isinstance(value, dict):
        return {k: (v if k == 'failure_kind' and v in ('allocation', 'gpu_oom', 'ram_pressure', 'invalid_inputs')
                    or k == 'confirm' and isinstance(v, str) and re.fullmatch(r'cf[0-9a-f]{10}', v)
                    # Why an address was refused (access.check): one of three fixed words, never request text.
                    or k == 'reason' and v in ('port', 'origin', 'name')
                    # Whether another device, or an assistant with a file, waits for the answer here, with or without a page to
                    # ask on, was told no, or too many wait (lan_assistant, asked_files).
                    or k == 'reason' and v in ('ask', 'closed', 'refuse', 'full')
                    # Whether a size that fits is at the asked length or the longest at the asked size.
                    or k == 'kind' and v in ('shorter', 'smaller')
                    else safe_details(v)) for k, v in value.items() if k == 'kind' and v in ('shorter', 'smaller') or k in {
            'field', 'path', 'allowed', 'got', 'limit_bytes', 'block', 'total',
            'width', 'height', 'frames', 'seconds', 'failure_kind', 'alternatives', 'system_memory', 'paging_stop',
            'free_vram', 'needed', 'free', 'vram_reserve',
            'owner', 'agent', 'ui', 'count',
            'confirm', 'reason', 'port'}}
    if value is None or type(value) in (bool, int):
        return value
    if type(value) is float:
        return value if math.isfinite(value) else str(value)
    # Backend strings can contain paths, tokens and prompts. Validators mark
    # their own messages separately; raw backend strings are never reflected.
    return '[redacted]'


# Picture-only codes: the people-facing sentence is the picture card's own (IMAGE_REASONS), word for word.
IMAGE_ONLY = ('small_memory', 'busy_video', 'model_unreadable', 'device_unavailable', 'gpu_kernels_failed', 'worker_stuck',
              'expand_unpainted')
# Program-facing codes: only an Agent or a command-line client meets them, never a person as a task's failure.
PROTOCOL_ONLY = ('forbidden', 'redirect_forbidden', 'method_not_allowed', 'unauthorized', 'no_token', 'invalid_json',
                 'unsupported_media_type', 'idempotency_conflict', 'invalid_range', 'invalid_wait', 'invalid_resume',
                 'invalid_library_id', 'invalid_capabilities_query', 'canvas_changed', 'card_in_hand', 'clip_in_hand',
                 # Publishing plugins: answered to the AI only, which says one sentence of its own to the person.
                 *_plugin_publish_codes())


# One public sentence shared by conversation cards, HTTP and MCP. Backend text
# is classified, never echoed: it can contain prompts, filenames or credentials.
FAILURE_REASONS = {
    **{code: (LORA_MESSAGE_EN[code], LORA_MESSAGE_ZH[code]) for code in LORA_MESSAGE_ZH},
    'too_large': ('This message is too long; shorten it or send it in two parts',
                  '这条消息太长，请缩短或分成两条发送'),
    'lan_unavailable': ('Phone access requires FreeVideo installed with the launcher',
                        '手机连接需要用启动器安装的 FreeVideo'),
    'capabilities_computing': ('Working out what this computer can generate; try again shortly',
                               '正在计算这台电脑的生成能力，稍后再试'),
    'out_of_memory': ('Graphics or system memory ran out during generation',
                      '生成时显存或内存不足'),
    'insufficient_memory': ('There is not enough free graphics or system memory for this generation',
                            '可用显存或内存不足，无法生成这段内容'),
    'no_memory': ('There is not enough free graphics or system memory for this image',
                  '可用显存或内存不足，无法生成这张图片'),
    'ram_space': ('System memory ran out while loading the model',
                  '加载模型时系统内存不足'),
    'model_missing': ('A required model is not installed yet',
                      '需要的模型尚未安装'),
    'pack_missing': ('The image model is not installed yet',
                     '图像模型尚未安装'),
    'model_unavailable': ('The chosen image model needs an NVIDIA graphics card',
                          '所选的图像模型需要 NVIDIA 显卡'),
    'not_ready': ('The generation environment is not installed yet',
                  '生成所需的环境尚未安装'),
    'cancelled': ('Generation was stopped',
                  '生成已被停止'),
    'stopped_by_user': ('Generation was stopped',
                        '生成已被停止'),
    'director_stopped': ('The AI could not go on with this film',
                         'AI 未能继续制作这部影片'),
    'interrupted': ('Generation was interrupted',
                    '生成中途被打断'),
    'server_restarted': ('The server restarted and cleared this run before the result was fetched',
                         '服务器重启时清除了这次运行，结果没有取回'),
    'expired': ('The server keeps results for a limited time and cleared this one before it was fetched',
                '服务器只保留结果一段时间，这次的结果在取回之前已被清除'),
    'checksum': ('The video fetched from the server was incomplete or damaged, so it was not saved',
                 '从服务器取回的视频不完整或已损坏，没有保存'),
    'elsewhere': ('Another FreeVideo is already running on this computer and handles generation',
                  '这台电脑上已经有另一个 FreeVideo 在运行，生成任务由它处理'),
    'canvas_interrupted': ('The generation service restarted during this run, and nothing from it was kept',
                           '这次运行进行中，生成服务重启了，结果没有保留'),
    'worker_exit': ('Image generation was interrupted',
                    '图片生成中途被打断'),
    'closed': ('The image generation service has closed',
               '图片生成服务已经关闭'),
    'image_unavailable': ('The image generation service has not started yet',
                          '图片生成服务尚未启动'),
    'vlm_unavailable': ('The model that reads pictures has not started yet',
                        '读取画面的模型服务尚未启动'),
    'vlm_failed': ('The picture could not be read',
                   '未能读取画面'),
    'vlm_invalid_json': ("The model's answer could not be used",
                         '没有得到可用的回答'),
    'context_length': ('The prompt and reference images are too long',
                       '提示词和参考图太长'),
    'dependency_failed': ('A task this one depends on did not finish',
                          '前面依赖的任务未完成'),
    'lost': ('The generation service no longer has the result of this task',
             '生成服务没有保留这次任务的结果'),
    'unknown_job': ('The image generation service cannot find this task',
                    '图片生成服务找不到这次任务'),
    'not_found': ('This task or media file cannot be found',
                  '找不到这次任务或素材'),
    'source_missing': ('The previous video needed to extend it is no longer available',
                       '找不到接着生成所需的上一段视频。'),
    'chain_missing': ('The generation record needed to extend the video is no longer available',
                      '找不到接着生成所需的生成记录。'),
    'not_resumable': ('This task cannot be continued',
                      '此任务无法继续生成'),
    'chain_unavailable': ('The part-by-part generation service has not started yet',
                          '分段生成服务尚未启动'),
    'continuation_unavailable': ('The current generation mode cannot extend a video',
                                 '当前生成方式不支持接着生成'),
    'join_failed': ('The parts were generated, but joining them into one video failed',
                    '片段已生成，但拼接成片时出错'),
    'invalid_output': ('The result could not be read or saved',
                       '生成的结果无法读取或保存'),
    'storage_unavailable': ('The task record or media could not be written to disk',
                            '任务记录或素材无法写入磁盘'),
    'disk_full': ('Saving the image failed: the disk is full',
                  '磁盘空间不足，图片未能保存'),
    'output_unwritable': ('FreeVideo could not save this image',
                          'FreeVideo 未能保存这张图片'),
    'submit_interrupted': ('The service stopped during submission, so it is not confirmed whether the task started',
                           '提交生成时服务中断，尚未确认任务是否开始'),
    'timeout': ('Generation took too long without a result',
                '生成等了太久没有结果'),
    'invalid_media': ('The reference media could not be read',
                      '参考素材无法读取'),
    'clip_unreadable': ('The generated character reference video could not be read',
                        '生成的角色参考视频无法读取'),
    'invalid_request': ('The generation settings are outside the supported range',
                        '生成参数不符合支持的范围'),
    'invalid_drama': ('The short drama settings are invalid',
                      '短剧设置有误'),
    'reshoot_limit': ('This shot has reached its generation limit',
                      '这个镜头已达到可生成的次数上限'),
    'production_limit': ('This short drama has reached its task limit',
                         '这部短剧已达到可生成的任务数量上限'),
    'export_failed': ('Exporting the video failed',
                      '导出成片时出错'),
    'invalid_prompt': ('The image prompt is empty',
                       '图片提示词为空'),
    'invalid_dimensions': ('The image size is outside the supported range',
                           '图片尺寸超出了支持的范围'),
    'too_many_images': ('There are more reference images than supported',
                        '参考图片数量超过了支持的范围'),
    'chain_too_long': ('The extended video has more parts than supported',
                       '接着生成后的视频超过了支持的段数'),
    'chain_short_parts': ('With a part shorter than 10 seconds, the extended video has more parts than supported',
                          '有短于 10 秒的段时，接着生成后的视频超过了支持的段数'),
    'chain_rejected': ('The generation service cannot use these settings',
                       '生成服务无法使用这组参数'),
    'generation_failed': ('An unexpected error stopped generation',
                          '生成过程中出现了意外错误'),
    'internal_error': ('An unexpected error stopped this task',
                       '处理过程中出现了意外错误'),
    'unreachable': ('The FreeVideo service did not respond',
                    'FreeVideo 服务没有响应'),
    'session_full': ('This chat has reached its message limit',
                     '这个对话的消息已达到上限'),
    'page_session_required': ('This page has expired',
                              '这个页面已过期'),
    'page_only': ('This can only be done on the FreeVideo page',
                  '这项操作只能在 FreeVideo 页面上进行'),
    'origin_forbidden': ('This action came from a different web address and was refused',
                         '这次操作来自其他网址，已被拒绝'),
    'device_not_allowed': ('Other devices are not allowed to use the AI assistant on this computer',
                           '这台电脑没有允许其他设备使用 AI 助手'),
    'file_not_allowed': ('This file needs to be allowed first', '使用这个文件要先得到允许'),
    'device_waits': ('What this device sent earlier is still waiting for the AI assistant',
                     '这台设备之前发送的内容还在等 AI 助手处理'),
    'local_only': ('This action is available only on the computer running FreeVideo',
                   '这项操作只能在运行 FreeVideo 的电脑上进行'),
    'page_required': ('This action needs the FreeVideo page open in a browser',
                      '这项操作需要在浏览器中打开 FreeVideo 页面'),
    'unsupported_comfyui': ('The installed generation component version is not supported',
                            '已安装的生成组件版本不受支持'),
    'busy': ('Another task is using the resources this one needs',
             '另一项任务正在占用所需的资源'),
    'conflict': ('This action conflicts with the current state of the task',
                 '这项操作与任务的当前状态冲突'),
    'no_video': ('The source task has no finished video yet',
                 '来源任务尚无生成完成的视频'),
    'invalid_edit': ('The image edit settings are invalid',
                     '图片编辑的设置有误'),
    'invalid_screenplay': ('The screenplay contains invalid content',
                           '剧本中有不符合要求的内容'),
    'invalid_seed': ('The image seed is outside the supported range',
                     '图片的随机种子超出了支持的范围'),
    'image_size': ('The image exceeds the 268-megapixel limit',
                   '图片超过了 2.68 亿像素的上限'),
    'unsupported_media': ('The model that reads pictures can read only images',
                          '读取画面的模型只能读取图片'),
    'unknown_shot': ('This shot cannot be found',
                     '找不到这个镜头'),
    'unknown_take': ('The chosen take cannot be found in this shot',
                     '这个镜头中找不到指定的那一条'),
    'take_not_ready': ('This take is out of date or did not succeed',
                       '这一条已过期或未能生成成功'),
    'chosen_by_user': ('This shot was chosen by hand and is not changed automatically',
                       '这个镜头已手动选定，不会自动更改'),
    'nothing_to_cancel': ('There is no unfinished task to cancel',
                          '没有可以取消的未完成任务'),
    'not_allowed': ('This short drama can be stopped or continued only by hand on the page',
                    '这部短剧只能在页面上手动停止或继续'),
    'already_ended': ('This short drama has already ended',
                      '这部短剧已经结束'),
    'needs_confirmation': ('This action needs approval first',
                           '这项操作需要先确认'),
    'declined_by_user': ('This action was declined',
                         '这项操作已被拒绝'),
    'turn_abandoned': ('This request was abandoned',
                       '这次请求已被放弃'),
    'managed_by_production': ('This take belongs to a short drama and cannot be continued on its own',
                              '这一条属于一部短剧，不能单独继续生成'),
    'stale_revision': ('The card has changed since it was read',
                       '卡片在读取后已有改动'),
    'changed_by_user': ('This part was changed by hand',
                        '这部分内容已被手动修改'),
    'card_in_use': ('An unfinished short drama uses this card',
                    '有未完成的短剧正在使用这张卡片'),
    'already_generating': ('Reference images for this card are already being made',
                           '这张卡片的参考图正在生成'),
    'project_changed': ('The project has changed since it was read',
                        '项目在读取后已有改动'),
    'image_changed': ('The image has changed since it was read',
                      '图片在读取后已有改动'),
    'clip_busy': ('A clip in this action is still generating',
                  '这次操作涉及的片段还在生成'),
    'clip_locked': ('A clip in this action is on a locked track',
                    '这次操作涉及的片段在已锁定的轨道上'),
    'layer_locked': ('This action changes a locked layer',
                     '这次操作要修改已锁定的图层'),
    'audio_full': ('There is no free sound track here',
                   '这里没有空闲的声音轨'),
    'overlap': ('This action would overlap clips that cannot move',
                '这次操作会与不能移动的片段重叠'),
    'missing_glyphs': ('Text in the project contains characters the built-in fonts cannot display',
                       '项目中的文字含有内置字体无法显示的字符'),
    'clip_source_unusable': ('A clip\'s source file is missing, or cannot be read over the part the clip uses',
                             '有片段的源文件缺失，或在片段使用的范围内无法读取'),
    'music_unavailable': ('Music cannot be generated on Mac yet',
                          'Mac 上暂不支持生成配乐'),
    'shorten_unavailable': ('Lines cannot be shortened automatically here yet',
                            '这里暂时不能自动缩短台词'),
    'no_speech_model': ('No speech recognition model is installed on this computer',
                        '这台电脑上没有安装语音识别模型'),
    'speech_language': ('The speech recognition model does not support the language of this sound',
                        '语音识别模型不支持这段声音的语言'),
    'listen_failed': ('An error stopped recognizing the lines',
                      '识别台词时中途出错'),
    'music_download_failed': ('The music model could not be downloaded',
                              '配乐模型未能下载'),
    'music_failed': ('An error stopped composing the music',
                     '生成配乐时中途出错'),
    'stems_download_failed': ('The sound separation model could not be downloaded',
                              '声音分离模型未能下载'),
    'stems_failed': ('An error stopped separating the sound',
                     '分离声音时中途出错'),
    'sound_failed': ('An error stopped finishing the sound of the cut',
                     '处理成片声音时中途出错'),
    'voice_failed': ('An error stopped changing the voice',
                     '更换人声时中途出错'),
    'fast_not_ready': ('The Fast level is not downloaded yet',
                       '极速档尚未下载'),
    'level_not_here': ('The chosen acceleration cannot be used now',
                       '选的加速现在不能用'),
    'voice_model_missing': ('The dubbing model is not installed yet',
                            '配音模型尚未安装'),
    'no_speech': ('No speech was found in the selection',
                  '所选范围内没有找到说话声'),
    # Image-only codes keep the sentences the picture card already shows.
    **{code: IMAGE_REASONS[code] for code in IMAGE_ONLY},
}
FAILURE_REASONS_EN = {code: pair[0] for code, pair in FAILURE_REASONS.items()}
FAILURE_REASONS_ZH = {code: pair[1] for code, pair in FAILURE_REASONS.items()}
# What a person can do next, for the reasons above whose remedy is not just running the task again. Shown after the
# reason only while the reason itself is the code's sentence (a more specific message keeps its own meaning).
FAILURE_NEXT = {
    'generation_failed': ('If it happens again, choose "Report a problem".',
                          '再次出现时，请点击“提交问题”。'),
    'internal_error': ('If it happens again, choose "Report a problem".',
                       '再次出现时，请点击“提交问题”。'),
    'unreachable': ('Make sure FreeVideo is running, then try again',
                    '确认 FreeVideo 已经启动后再试'),
    'session_full': ('Click "New chat" to continue',
                     '点击“新对话”后继续'),
    'page_session_required': ('Reload the page and repeat the action',
                              '刷新页面后再操作一次'),
    'page_only': ('Open FreeVideo and do it there',
                  '打开 FreeVideo，在页面上操作'),
    'origin_forbidden': ('Use the page served by FreeVideo',
                         '在 FreeVideo 提供的页面中操作'),
    'unsupported_comfyui': ('Repair the installation in the launcher or in Settings',
                            '在启动器或设置中修复安装'),
    'busy': ('Try again when that task finishes',
             '等该任务完成后再试'),
    'no_video': ('Try again after the source video finishes',
                 '等来源视频生成完成后再试'),
    'image_size': ('Make the image smaller, then try again',
                   '缩小图片后再试'),
    'managed_by_production': ('Reshoot this shot, or continue the short drama',
                              '重拍这个镜头，或继续这部短剧'),
    'already_generating': ('Try again when the reference images are finished',
                           '等参考图生成完成后再试'),
    'clip_busy': ('Try again when the clip finishes generating',
                  '等片段生成完成后再试'),
    'clip_locked': ('Unlock the track, then try again',
                    '解锁该轨道后再试'),
    'layer_locked': ('Unlock the layer, then try again',
                     '解锁该图层后再试'),
    'audio_full': ('Move or remove a sound clip here first',
                   '先挪开或删除这里的一段声音'),
    'overlap': ('Choose another position, or move the clips in the way first',
                '换一个位置，或先挪开挡住的片段'),
    'missing_glyphs': ('Change that text, then export again',
                       '修改这些文字后再导出'),
    'clip_source_unusable': ('Restore or replace the source file, then export again',
                             '找回或替换源文件后再导出'),
    'music_unavailable': ('Add a music file of your own to the timeline',
                          '可以把自己的音乐文件添加到时间线'),
    'shorten_unavailable': ('Write a shorter line by hand',
                            '手动改写较短的台词'),
    'no_speech_model': ('Write the subtitles by hand',
                        '请手动填写字幕'),
    'music_download_failed': ('The music model needs about 20 GB of free disk space and a network connection; check both, then try again',
                              '配乐模型需要约 20 GB 磁盘空间和网络连接，确认后再试'),
    'stems_download_failed': ('Check the network connection, then try again',
                              '检查网络连接后再试'),
    'fast_not_ready': ('Choose Fast in the creation panel to download it, or use another level',
                       '请在创作面板选择“极速”下载，或改用其他档位'),
    'level_not_here': ('Use the recommended acceleration, or choose another level',
                       '请用推荐的加速生成，或改选其他档位'),
    'voice_model_missing': ('Install the dubbing model first',
                            '先安装配音模型'),
    'no_speech': ('Choose a section of sound with someone speaking',
                  '选择有人说话的一段声音'),
    'invalid_prompt': ('Enter an image prompt, then try again',
                       '填写图片提示词后再试'),
    'invalid_dimensions': ('Change the image size, then try again',
                           '调整图片尺寸后再试'),
    'invalid_seed': ('Clear the seed or use a smaller whole number, then try again',
                     '清空种子或改用较小的整数后再试'),
    'too_many_images': ('Remove some reference images, then try again',
                        '减少参考图后再试'),
    'output_unwritable': ('Try again',
                          '重试'),
    'invalid_lora_strength': ('Set the strength between -100 and 100, then try again',
                              '把强度调到 -100 到 100 之间后再试'),
    'lan_unavailable': ('Install FreeVideo with the launcher first, then turn on Phone access',
                        '先用启动器安装 FreeVideo，再打开“手机连接”'),
    'turn_abandoned': ('Submit it again when needed',
                       '需要时重新提交'),
    'insufficient_memory': ('Use a smaller size or a shorter length, then try again', '缩小尺寸或缩短时长后再试'),
    'no_memory': ('Use a smaller image size, then try again', '缩小图片尺寸后再试'),
    'ram_space': ('Click "Clean up" in "Run status", then try again', '先在“运行状态”里点“一键清理”，再重试'),
    'model_missing': ('Install the required model in the launcher or in Settings, then try again',
                      '在启动器或设置中安装所需模型后再试'),
    'pack_missing': ('Download the image model under "Models" in Settings, then try again',
                     '在“设置”的“模型”里下载图像生成模型后再试'),
    'model_unavailable': ('Choose another image model, then try again',
                          '换一个图像模型后再试'),
    'not_ready': ('Finish the installation or repair in the launcher or in Settings, then try again',
                  '在启动器或设置中完成安装或修复后再试'),
    'cancelled': ('Submit it again when needed',
                  '需要时重新提交'),
    'stopped_by_user': ('Submit it again when needed',
                        '需要时重新提交'),
    'director_stopped': ('Choose a take for each remaining shot, or change the film to let the AI go on',
                         '可以自己为剩下的镜头选定版本，或修改影片后让 AI 继续'),
    'interrupted': ('Try again',
                    '重试'),
    'server_restarted': ('Generate it again',
                         '请重新生成'),
    'expired': ('Generate it again',
                '请重新生成'),
    'checksum': ('Try again',
                 '重试'),
    'elsewhere': ('Close the other FreeVideo, then try again',
                  '请先关闭另一个 FreeVideo，再重试'),
    'canvas_interrupted': ('Run it again',
                           '请重新运行'),
    'worker_exit': ('Try again; if it happens again, use "Report a problem"',
                    '请重试；再次出现时，请点击“提交问题”'),
    'closed': ('Restart FreeVideo from the launcher, then try again',
               '在启动器里重新启动 FreeVideo 后再试'),
    'image_unavailable': ('Wait a moment and try again; if it still fails, restart FreeVideo from the launcher',
                          '稍等片刻后再试；仍不行时，在启动器里重新启动 FreeVideo'),
    'vlm_unavailable': ('Wait a moment and try again; if it still fails, restart FreeVideo from the launcher',
                        '稍等片刻后再试；仍不行时，在启动器里重新启动 FreeVideo'),
    'vlm_failed': ('Try a clearer image, or try again',
                   '换一张更清晰的图片，或重试'),
    'vlm_invalid_json': ('Try again',
                         '重试'),
    'context_length': ('Shorten the prompt or use fewer reference images, then try again',
                       '缩短提示词或减少参考图后再试'),
    'dependency_failed': ('Fix the earlier task that failed, then submit this one again',
                          '先处理前面失败的任务，再重新提交'),
    'lost': ('Submit it again',
             '重新提交一次'),
    'unknown_job': ('Reload the page and check "Run status"; submit again if needed',
                    '刷新页面后查看“运行状态”，必要时重新提交'),
    'not_found': ('Reload the page and make sure it still exists, then try again',
                  '刷新页面后确认它还在，再重试'),
    'source_missing': ('Restore or regenerate the previous video, then extend it',
                       '找回或重新生成上一段视频后再接着生成'),
    'chain_missing': ('Extend from the finished video instead',
                      '改为从完整视频重新接着生成'),
    'not_resumable': ('Submit a new task',
                      '重新提交一个新任务'),
    'chain_unavailable': ('Restart FreeVideo from the launcher, then try again',
                          '在启动器里重新启动 FreeVideo 后再试'),
    'continuation_unavailable': ('Choose another way of generating, or generate the whole video again',
                                 '换一种生成方式，或重新生成整段视频'),
    'join_failed': ('Check the free disk space, then export the film again',
                    '检查磁盘空间后重新导出成片'),
    'invalid_output': ('Check the free disk space, then try again',
                       '检查磁盘空间后再试'),
    'storage_unavailable': ('Check the free disk space and the write access to the folder, then try again',
                            '检查磁盘空间和文件夹写入权限后再试'),
    'disk_full': ('Free up disk space, then try again',
                  '清理磁盘空间后再试'),
    'submit_interrupted': ('Check "Run status" to see whether it started; submit again if it did not',
                           '在“运行状态”里确认是否已开始，没有再重新提交'),
    'timeout': ('Try again; if it happens again, use a shorter length or a smaller size',
                '请重试；再次出现时，请缩短时长或降低尺寸'),
    'invalid_media': ('Use a file that plays normally, then try again',
                      '换一个能正常播放的文件后再试'),
    'clip_unreadable': ('Generate the character reference video again, then try again',
                        '重新生成这个角色参考视频后再试'),
    'invalid_request': ('Change the settings to a supported range, then try again',
                        '把设置改到可用范围内后再试'),
    'invalid_drama': ('Check the short drama settings, then try again',
                      '检查短剧设置后再试'),
    'reshoot_limit': ('Choose one of the existing takes, or add a new shot',
                      '改为选用已有的镜头，或新建一个镜头'),
    'production_limit': ('Finish or delete tasks you no longer need before continuing',
                         '继续前，先完成或删除不需要的任务'),
    'export_failed': ('Check the free disk space, then export again',
                      '检查磁盘空间后重新导出'),
    'chain_too_long': ('Shorten what you extend, or use fewer parts, then try again',
                       '缩短接着生成的内容，或减少段数后再试'),
    'chain_short_parts': ('Merge or regenerate the parts shorter than 10 seconds, then try again',
                          '把短于 10 秒的段合并或重新生成后再试'),
    'chain_rejected': ('Change the size or the length, then try again',
                       '更换尺寸或时长后再试'),
    'device_not_allowed': ('Choose "Allow" on the computer that runs FreeVideo, then send it again',
                           '在运行 FreeVideo 的电脑上点“允许”后再发送'),
    'file_not_allowed': ('Choose "Allow" on the computer that runs FreeVideo', '请在运行 FreeVideo 的电脑上点“允许”'),
    'device_waits': ('Send this once it is done', '处理完再发送'),
    'local_only': ('Do this on the computer that runs FreeVideo',
                   '在运行 FreeVideo 的电脑上操作'),
    'page_required': ('Open the FreeVideo page in the browser, then do this there',
                      '在浏览器中打开 FreeVideo 页面后再操作'),
    'conflict': ('Wait for the current task to end, or reload the page, then try again',
                 '等当前任务结束，或刷新页面后再试'),
    'invalid_edit': ('Check the edit settings, then try again',
                     '检查编辑设置后再试'),
    'invalid_screenplay': ('Change the screenplay as indicated, then try again',
                           '按提示修改剧本后再试'),
    'unsupported_media': ('Use an image instead, then try again',
                          '改用图片后再试'),
    'unknown_shot': ('Reload the page and choose an existing shot',
                     '刷新页面后选择现有的镜头'),
    'unknown_take': ('Reload the page and choose a take that this shot has',
                     '刷新页面后选择这个镜头里现有的一条'),
    'take_not_ready': ('Generate this take again, or choose another one',
                       '重新生成这一条，或选另一条'),
    'chosen_by_user': ('To change it, choose another take on the page',
                       '要更换时，请在页面上手动改选'),
    'nothing_to_cancel': ('Nothing to do; submit a new task when needed',
                          '无需操作，需要时再提交新任务'),
    'not_allowed': ('Stop or continue this short drama on the page',
                    '在页面上手动停止或继续这部短剧'),
    'already_ended': ('Start a new short drama when needed',
                      '需要时新建一部短剧'),
    'needs_confirmation': ('Confirm first, then run this action',
                           '确认后再执行这项操作'),
    'declined_by_user': ('Ask for this action again when needed',
                         '需要时重新提出这项操作'),
    'stale_revision': ('Reload the page to see the latest content, then change it again',
                       '刷新页面查看最新内容后再改'),
    'changed_by_user': ('Continue from the content you edited by hand, or reload the page and try again',
                        '按手动修改后的内容继续，或刷新页面后重新操作'),
    'card_in_use': ('Wait for the short drama to end, or stop it first, then change this card',
                    '等短剧结束，或先停止它后再改这张卡片'),
    'project_changed': ('Reload the page to see the latest content, then change it again',
                        '刷新页面查看最新内容后再改'),
    'image_changed': ('Reload the page to see the latest content, then change it again',
                      '刷新页面查看最新内容后再改'),
    'speech_language': ('Use a sound in a supported language, or write the subtitles by hand',
                        '换一段受支持语言的声音，或手动填写字幕'),
    'listen_failed': ('Try again, or write the subtitles by hand',
                      '重试，或手动填写字幕'),
    'music_failed': ('Try again',
                     '重试'),
    'stems_failed': ('Try again',
                     '重试'),
    'sound_failed': ('Try again',
                     '重试'),
    'voice_failed': ('Try again',
                     '重试'),
    'small_memory': ('Use image generation on a Mac with 16 GB of memory or more',
                     '在内存 16 GB 及以上的 Mac 上使用图片生成'),
}
FAILURE_NEXT_EN = {code: pair[0] for code, pair in FAILURE_NEXT.items()}
FAILURE_NEXT_ZH = {code: pair[1] for code, pair in FAILURE_NEXT.items()}
# The sentences an engine error may carry, with what the cards show for them.
FAILURE_MESSAGES = (
    ('The previous video is too short to extend; it needs to be at least 1.7 s long.',
     '要接着生成的上一段视频太短，至少需要 1.7 秒'),
    ('The previous video lacks the data needed to extend it. Generate it again with this version of FreeVideo.',
     '上一段视频缺少接着生成所需的数据，请用当前版本重新生成那段视频，再接着生成'),
    ('The previous video cannot be read.',
     '要接着生成的上一段视频无法读取，请换一段能正常播放的视频'),
    ("The previous video's frame rate is too low to extend; it needs at least 10 frames per second.",
     '要接着生成的上一段视频帧率太低，每秒至少需要 10 帧'),
    ('Use the same aspect ratio as the previous video.',
     '接着生成的画面比例与上一段视频不同'),
    ('The reference video is too short; it needs to be at least about 1 s long.',
     '参考视频太短，至少需要约 1 秒'),
)
FAILURE_MESSAGES_ZH = dict(FAILURE_MESSAGES)


def _failure_line(error):
    lines = str(error.get('message') or '').strip().splitlines()
    line = lines[0] if lines else ''
    if line.startswith('FreeVideo generation failed') and len(lines) > 1:
        # The engine puts the child's last error here as "Cause: <error>" (failure_details).
        line = re.sub(r'^Cause:\s+', '', lines[1].strip())
    return re.sub(r'^(?:[\w.]*Error|[\w.]*Exception):\s*', '', line)


# How the last error begins when memory ran out: Torch's own words, and a Mac pass's (macos_generate._stopped_for_memory).
MEMORY_LINES = ('CUDA out of memory', 'MPS backend out of memory', 'MPS generation reached')


def failure_reason(error):
    if isinstance(error.get('error_zh'), str) and error['error_zh'].strip():
        return error['error_zh']
    line = _failure_line(error)
    if line in FAILURE_MESSAGES_ZH:
        return FAILURE_MESSAGES_ZH[line]
    if line.startswith(MEMORY_LINES):
        return FAILURE_REASONS_ZH['out_of_memory']
    return FAILURE_REASONS_ZH.get(error.get('code'), '未完成')


# The same lookup in English for the page: the specific sentences are already written for people.
def failure_reason_en(error):
    if isinstance(error.get('error_en'), str) and error['error_en'].strip():
        return error['error_en']
    line = _failure_line(error)
    if line in FAILURE_MESSAGES_ZH:
        return line
    if line.startswith(MEMORY_LINES):
        return FAILURE_REASONS_EN['out_of_memory']
    return FAILURE_REASONS_EN.get(error.get('code'), 'Did not finish')


# The people-facing fields reasons() writes; next_zh/next_en only when the reason has a next step, reason_zh/reason_en
# (the reason without the note on other programs' memory) only when that note was added, so a page in another language
# looks the reason up whole and writes the note from its own template.
REASON_KEYS = ('error_zh', 'error_en', 'next_zh', 'next_en', 'reason_zh', 'reason_en')


# An invalid_request names its task: the video's settings, a picture's (image_failure) or the sentence of its own kind,
# so a question about pictures or a sound task never says the video's or the picture's settings are wrong.
INVALID_REQUEST_BY_KIND = {
    'vlm': ('The question about the images did not start: one of its settings was not accepted.',
            '这次看图提问未能开始：其中有一项设置不符合要求。'),
    'enhance': ('The prompt improvement did not start: one of its settings was not accepted.',
                '这次提示词优化未能开始：其中有一项设置不符合要求。'),
    **dict.fromkeys(('music', 'stems', 'finish_sound', 'voice', 'voice_say'),
                    ('The sound task did not start: one of its settings was not accepted.',
                     '这次声音任务未能开始：其中有一项设置不符合要求。')),
}
# No action sentence: these tasks are asked for by an assistant or by the page itself, which read the details and the next
# step and change the setting; a key is named only where the interface has one.
INVALID_REQUEST_OTHER = ('The request did not start: one of its settings was not accepted.', '这次请求未能开始：其中有一项设置不符合要求。')


def _names_an_input(error):
    """The engine named the setting (input_name): the table that names it keeps its own sentence."""
    rows = error.get('details')
    return bool(error.get('input_name')) or any(isinstance(row, dict) and row.get('input_name') for row in rows or ())


# A file of this computer that may not be used now, by why (asked_files.Asked.ask): what is wrong and what to do.
FILE_NOT_ALLOWED = {
    'closed': (('This file needs to be allowed first', '使用这个文件要先得到允许'),
               ('Open FreeVideo on the computer that runs it, then choose "Allow"', '请在运行 FreeVideo 的电脑上打开 FreeVideo，再点“允许”')),
    'refuse': (('This file was not allowed', '这个文件没有得到允许'),
               ('Do it another way, or try again in 10 minutes', '可以换一种做法，或 10 分钟后再试')),
}


def _why_file(error):
    row = next((row for row in error.get('details') or [] if isinstance(row, dict)), {}) if error.get('code') == 'file_not_allowed' else {}
    return FILE_NOT_ALLOWED.get(row.get('reason'))


def reasons(error, kind=None):
    from ..other_usage import fact, join
    result = dict(error_zh=failure_reason(error), error_en=failure_reason_en(error))
    code = error.get('code')
    if code == 'invalid_request' and kind not in (None, 'generate', 'image', 'image_edit') \
            and not (error.get('error_en') or error.get('error_zh')) and not _names_an_input(error):
        result.update(error_en=(INVALID_REQUEST_BY_KIND.get(kind) or INVALID_REQUEST_OTHER)[0],
                      error_zh=(INVALID_REQUEST_BY_KIND.get(kind) or INVALID_REQUEST_OTHER)[1])
    step = code in FAILURE_NEXT_ZH and result['error_zh'] == FAILURE_REASONS_ZH.get(code)
    plain = dict(reason_zh=result['error_zh'], reason_en=result['error_en'])
    for key, zh in (('error_zh', True), ('error_en', False)):
        suffix = fact(error.get('other_usage'), zh=zh)
        if suffix and suffix not in result[key]:
            result[key] = join(result[key], suffix, zh=zh)
    if all(result[key] != plain['reason_' + key[-2:]] for key in ('error_zh', 'error_en')):
        result.update(plain)
    if step:
        result.update(next_zh=FAILURE_NEXT_ZH[code], next_en=FAILURE_NEXT_EN[code])
        if (why := _why_file(error)) is not None:
            (result['error_en'], result['error_zh']), (result['next_en'], result['next_zh']) = why
    return result


# The codes that say no cause of their own: with them a job keeps the program's text (Jobs.program_text took the paths,
# prompts and names out), and a page can find the cause in it. Any other code is its own reason.
PROGRAM_TEXT = ('generation_failed', 'internal_error', 'out_of_memory', 'insufficient_memory', 'storage_unavailable')


# A file's name after a placeholder for its folder, and a weights file's name anywhere, in quotes or bare. The folder's
# kind and the ending stay, as does manifest.json: the page finds the cause by them. A bare name may hold spaces, but
# only up to its ending: without one it stops at the first space.
_PLACE, _WEIGHTS = r'<[A-Za-z]+>[/\\]+(?:(?:models|cache)[/\\]+)?', r'\.(?:safetensors|gguf|ckpt|pth?|bin)'
_KEPT = r'(?!(?:(?:models|cache)[/\\]+)?manifest\.json)'
_BARE = r"""(?:[^\s'"<>:]|'(?=\w))"""
_FILE_NAME = re.compile(
    r'''(?P<quote>['"])(?:(?P<place>''' + _PLACE + r''')''' + _KEPT + r'''(?:(?!(?P=quote))[^\n])*?(?P<ending>\.\w{1,12})?'''
    r'''|(?:(?!(?P=quote))[^\n])*?(?P<weights>''' + _WEIGHTS + r'''))(?P=quote)'''
    r'''|(?P<bare_place>''' + _PLACE + ')' + _KEPT + '(?:(?:' + _BARE + '{1,120} ){0,6}' + _BARE + r'''{0,120}(?P<bare_ending>\.\w{1,12})(?=[\s'"<>:,;)]|\.?$)|''' + _BARE + '+)'
    r'''|[^\s'"<>:/\\]+(?P<bare_weights>''' + _WEIGHTS + r''')\b''', re.I)


def _no_name(match):
    part = match.groupdict(default='')
    return part['quote'] + part['place'] + part['bare_place'] + '<FILE>' + part['ending'] + part['weights'] \
        + part['bare_ending'] + part['bare_weights'] + part['quote']


def without_file_names(text):
    """`text` (its folders already replaced by placeholders) without the names of files: people name them."""
    return _FILE_NAME.sub(_no_name, text)


def storage_failed(error, folders=()):
    """Whether an exception clearly is the disk's: no space left, or one of FreeVideo's own `folders` cannot be written.
    A refused file anywhere else, or one another program holds open, is not said to be the storage."""
    from ..disk_space import file_reason, ran_out
    if ran_out(error):
        return True
    if not isinstance(error, OSError) or error.errno not in (errno.EACCES, errno.EPERM, errno.EROFS) \
            or file_reason(error, write=True) != 'not_writable':
        return False
    names = [Path(name) for name in (error.filename, error.filename2) if isinstance(name, str) and name]
    return any(name.is_relative_to(folder) for name in names for folder in folders)


EXCEPTION_LINE = re.compile(r'(?:Cause:\s+)?(?:[A-Za-z_]\w*\.)*([A-Z]\w{0,60}(?:Error|Exception))(?::\s*(?:\[(Errno|WinError) (\d{1,10})\])?|\s*$)')


def exception_name(text):
    """The class name, with the system's number, that a failure's text starts with ('PermissionError 13', 'WinError 5'), as
    failure_details.error_name says it of an exception; '' when it starts with none. Never any of the words after it."""
    lines = str(text or '').strip().splitlines()
    if lines and lines[0].startswith('FreeVideo generation failed'):
        lines = lines[1:]
    found = EXCEPTION_LINE.match(lines[0].strip()) if lines else None
    if found is None:
        return ''
    name, system, number = found.groups()
    return 'WinError ' + number if system == 'WinError' else name + (' ' + number if number else '')


def capture_other_usage(error):
    from ..other_usage import at_failure, fact, join, MEMORY_ERRORS
    if error and error.get('code') in MEMORY_ERRORS and 'other_usage' not in error:
        error = dict(error, other_usage=at_failure(error['code']))
    if error and error.get('other_usage') and error.get('reason'):
        error = dict(error, reason=dict(error['reason']))
        for lang in ('en', 'zh'):
            suffix = fact(error['other_usage'], zh=lang == 'zh')
            if suffix and suffix not in error['reason'].get(lang, ''):
                error['reason'][lang] = join(error['reason'].get(lang, ''), suffix, zh=lang == 'zh')
    return error


def with_reason(error):
    return dict(error, **reasons(error)) if error else error


def build(code, *, details=None, request=None, validation=False, message=None, next_action=None,
          action_required=True, retry_after_seconds=None, owner=None, kind=None, stage='request', resumable=True,
          report_id=None, memory=None, image_stage=None, other_usage=_UNREAD_USAGE):
    code = code if code in ERRORS else 'internal_error'
    _, retryable, default_message, _ = ERRORS[code]
    action = recovery(code, kind=kind, stage=stage, resumable=resumable)
    if kind == 'image':
        default_message = IMAGE_ERRORS.get(code, default_message)
    if kind == 'session' and code == 'not_found':
        default_message = SESSION_GONE[0]
    result = dict(code=code, message=message if validation and message else default_message,
                  details=(details or []) if validation else safe_details(details or []),
                  retryable=retryable, request_id=request or request_id(),
                  docs='/freevideo/agent/v1/guide#errors')
    if kind == 'image':
        result.update(image_failure(code, report_id))
        if code == 'no_memory' and memory in ('host', 'ram'):
            result['memory'] = memory
        if image_stage in IMAGE_STAGES:
            result['stage'] = image_stage
    if other_usage is not _UNREAD_USAGE:
        result['other_usage'] = other_usage
    result = capture_other_usage(result)
    if action_required:
        result['next'] = next_action if validation and next_action else action
    if code == 'capabilities_computing':
        result['retry_after_seconds'] = retry_after_seconds or 1
    if code == 'busy':
        result['retry_after_seconds'] = retry_after_seconds or 1
        result['details'].append(dict(owner=owner if owner in ('agent', 'ui') else 'ui'))
        result['message'] += ' An Agent job is ahead.' if owner == 'agent' else ' A job in the user interface is ahead.'
    return with_reason(result)


def validation(errors, code='invalid_request'):
    from .schema import diagnostic
    rows = [e if e.get('_safe') else diagnostic('/<unknown>', 'a valid value', None) for e in errors]
    rows = [{k: v for k, v in e.items() if k != '_safe'} for e in rows]
    return build(code, details=rows, validation=True,
                 message='; '.join(e['message'] for e in rows),
                 next_action=' '.join(dict.fromkeys(e['next'] for e in rows)))


def text(error):
    """One line for the Agent; a plain-text error (a failed white-model scene) is its own message."""
    if not isinstance(error, dict):
        return str(error).strip() or 'failed: The request did not finish.'
    reason = error.get('reason') or {}
    code = error.get('code') or 'failed'
    message = reason.get('en') or error.get('message') or ''
    diagnostic = image_failure(code, error.get('report_id'))['report_id'] if reason else None
    return '%s: %s%s%s' % (code, message,
                          ' Diagnostic report: /freevideo/image-gen/report/' + diagnostic if diagnostic else '',
                          ' Next: ' + error['next'] if error.get('next') else '')
