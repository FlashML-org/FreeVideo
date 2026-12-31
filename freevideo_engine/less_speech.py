"""Less speech: a video whose prompt has nobody speak and that talks all the same is made once more, when the person asks for it.

The model invents voices where the prompt says nothing of the sound (8 of 18 films of six scenes; with the words in the sections of its
own guide and one line on the sounds 1 of 18). The person's words stay as they are; what is put around them is part of the new video's
prompt, where it can be read, changed and deleted. Never done unasked: a voice that was wanted can be lost with it (1 of 4).
"""
import re

from .music_request import _SPOKEN, _requests

# The sections of the model's own guide, and one line on the sounds that is true of any scene.
DESCRIPTION = 'integrated_multimodal_description: [Shot 1] '
SECTION_NAME = re.compile(r'(?m)^[ \t]*[a-z]{2,40}(?:_[a-z]{2,40}){1,4}[ \t]*:', re.I)      # the name of any section, of a video with pictures too
PLACE = 'The natural ambience of the place and the sounds of what happens in the scene.'
_VOICED = re.compile(r"\b(?:talk\w*|speak\w*|spoke\w*|speech\w*|say\w*|said|tell\w*|told|ask\w*|answer\w*|repl(?:y|ies|ied)|chat\w*|convers\w*|discuss\w*|argu\w*|debat\w*|"
                     r"whisper\w*|shout\w*|yell\w*|scream\w*|call(?:s|ed|ing)?|cheer\w*|chant\w*|pray\w*|recit\w*|read(?:s|ing)?\s+(?:aloud|out)|interview\w*|podcast\w*|"
                     r"present(?:er|s|ing)\b|lectur\w*|announc\w*|report(?:er|s|ing)\b|host(?:s|ing)?\b|anchor\w*|vlog\w*|narrat\w*|voice\w*|dialog\w*|words?|lines?|lyric\w*|"
                     r"lip[- ]?sync\w*|sing\w*|sang|sung|song\w*|choir\w*|choral|vocal\w*|karaoke|opera\w*|rap(?:s|per|ping)?|hum(?:s|ming|med)?|phone\s+call|"
                     r"greet\w*|thank\w*|promis\w*|confess\w*|explain\w*|introduc\w*|comment\w*|jok(?:e|es|ing)|mutter\w*|murmur\w*|mouth(?:s|ed|ing))\b|"
                     r"说|讲(?!究)|话|聊|谈|问(?!题)|答(?!案)|喊|叫(?!声)|嚷|吼|骂|告诉|介绍|解释|宣布|播报|主持|采访|直播|演讲|朗[读诵]|诵|念|祷告|祈祷|欢呼|吆喝|呼唤|低语|耳语|"
                     r"旁白|对白|台词|人声|配音|唱|歌|合唱|哼|曲|戏(?!剧性)|语|道[：:]|嘴|口型", re.I)
LIMIT = 200_000                                    # characters
_NO_WORD = re.compile(r'\w{400,}', re.A)           # nothing anybody says, and slow to read
_SOUNDS = re.compile(r'(?m)^[ \t]*overall_soundscape[ \t]*:', re.I)
_SCORE = re.compile(r'(?m)^[ \t]*non_diegetic_music[ \t]*:', re.I)
# A film that is to have no sound at all: the line on the sounds would say the opposite. Not "snow falls without a sound".
_SILENT = re.compile(r"\bsilent\s+(?:film|movie|video|clip|picture|footage)\b|\b(?:no|without(?:\s+any)?|zero)\s+(?:sound|audio)(?=\s*(?:[.,;!\n]|at\s+all\b|track\b|$))|"
                     r"\bmuted?\s+(?:film|video|clip|audio|sound)\b|默片|無聲電影|无声(?:电影|影片|视频|短片|片)|無聲(?:影片|視頻|短片|片)|静音|靜音|全程无声|全程無聲|"
                     r"(?:不要|不需要|别有|別有)(?:任何|一点|一點)?(?:声音|聲音)(?=\s*(?:[。，,.；;！!\n]|$))", re.I)
_FIRST_SHOT = re.compile(r'\s*\[Shot\s*1\]', re.I)


def speaks(text):
    """Whether the prompt has words to be spoken, a narrator or a singer: the person is asked first. "No dialogue" is not one. Read widely,
    what it costs is a question; it cannot find every voice (an auctioneer, a roll call)."""
    from .prompt_vlm.rules import split_source
    if split_source(text)[2]:
        return True
    seen, rows = _requests(_NO_WORD.sub(' ', text))
    for a, b, _ in rows:
        seen = seen[:a] + ' ' * (b - a) + seen[b:]
    seen = SECTION_NAME.sub(' ', seen).replace(PLACE, ' ')
    return bool(_VOICED.search(seen) or _SPOKEN.search(seen))


def asked(text, references=False):
    """{text, speaks, added}: the prompt of the new video. `added` is false where nothing is left to add: the prompt says already which
    sounds there are, by this or by the enhancement, or that there is none, or its lines have times. `references`: pictures, videos or
    voices are used, whose prompts have other sections: only the line on the sounds is added."""
    if not isinstance(text, str) or not text.strip() or len(text) > LIMIT:
        raise ValueError('A prompt is required')
    body, told = text.rstrip(), dict(speaks=speaks(text), added=True)
    from .timed_prompt import parse
    if parse(text)[1]:          # written by times: a mark before the first of them would put it out of its place
        return dict(told, text=text, added=False)
    line = 'overall_soundscape: ' + PLACE
    sounds, score = _SOUNDS.search(body), _SCORE.search(body)
    if sounds:
        # What stands under the name counts too, up to the next section.
        after = SECTION_NAME.search(body, sounds.end())
        end = after.start() if after else len(body)
        if body[sounds.end():end].strip():
            return dict(told, text=text, added=False)
        return dict(told, text=body[:sounds.start()] + line + ('\n\n' + body[end:] if after else ''))
    if _SILENT.search(body):
        return dict(told, text=text, added=False)
    if score:
        return dict(told, text=body[:score.start()].rstrip() + '\n\n' + line + '\n\n' + body[score.start():])
    if not references and not SECTION_NAME.search(body):
        body = (DESCRIPTION[:DESCRIPTION.index('[Shot')] if _FIRST_SHOT.match(body) else DESCRIPTION) + body
    return dict(told, text=body + '\n\n' + line)


def same_words(own, sent):
    """Whether `sent` is `own` with only what this puts around it."""
    body = own.rstrip()
    return body in sent and any(asked(own, references)['text'].rstrip() == sent.rstrip() for references in (False, True)) and sent.rstrip() != body


def kept_loras(output_directory, identity, folders, listed=dict):
    """The LoRAs a saved video was made with, as rows of the LoRA list: [{name, strength, enabled}]. None when one of them cannot be named
    any more (its file is gone or is none of the list's), or the video kept no request. `listed()`: {name: file} of the
    LoRA list, asked only for a file that stands elsewhere, which a link in the folder may lead to."""
    from pathlib import Path
    from . import comfy_library as library
    root = Path(output_directory).resolve() / 'FreeVideo'
    folder = library._first_made(output_directory, library._video(output_directory, identity).parent)
    state = library._saved_json(folder / 'comfy-request.json', root)
    command = state.get('command') if isinstance(state, dict) and state.get('status') == 'complete' else None
    if not isinstance(command, list) or 'generate' not in command:
        return None
    if '--media' not in command:
        return []
    media = library._saved_json(folder / 'media.json', root)
    if not isinstance(media, dict) or not isinstance(media.get('loras') or [], list):
        return None
    found, places, linked = [], [Path(place).resolve() for place in folders], None
    for row in media.get('loras') or []:
        path, strength = (row.get('path'), row.get('strength', 1.)) if isinstance(row, dict) else (None, None)
        if not isinstance(path, str) or type(strength) not in (int, float):
            return None
        path = Path(path)
        name = next((path.relative_to(place) for place in places if path.is_relative_to(place)), None)
        if name is None and '..' not in path.parts and path.is_file():
            if linked is None:
                linked = {Path(file).resolve(): Path(name) for name, file in listed().items()}
            name = linked.get(path.resolve())
        if name is None or '..' in name.parts or not path.is_file():
            return None
        found.append(dict(name=str(name), strength=float(strength), enabled=True))
    return found


def add_routes(routes, folder_paths=None):
    """POST /freevideo/library/less-speech {text, references?, id?}: only reads and answers, nothing is saved. With `id`, a saved video,
    its LoRAs are told too."""
    import asyncio
    from aiohttp import web

    def listed():
        files = {name: folder_paths.get_full_path('loras', name) for name in folder_paths.get_filename_list('loras')}
        return {name: file for name, file in files.items() if file}

    @routes.post('/freevideo/library/less-speech')
    async def less_speech(request):
        try:
            body = await request.json()
            if not isinstance(body, dict) or type(body.get('references', False)) is not bool or not isinstance(body.get('id', ''), str):
                raise ValueError('Invalid request')
            value = await asyncio.to_thread(asked, body.get('text'), body.get('references', False))
        except ValueError:
            return web.json_response(dict(error='invalid_prompt'), status=400, headers={'Cache-Control': 'no-store'})
        if body.get('id') and folder_paths is not None:
            try:
                value['loras'] = await asyncio.to_thread(kept_loras, folder_paths.get_output_directory(), body['id'], folder_paths.get_folder_paths('loras'), listed)
            except (OSError, ValueError, KeyError):
                value['loras'] = None
        return web.json_response(value, headers={'Cache-Control': 'no-store'})
