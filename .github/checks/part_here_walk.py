"""The video model with a program of its own, brought to this computer and taken away again, by the product's own download.

    python part_here_walk.py <source> <new empty folder>

Its catalogue names files of a hundred gigabytes; here only the small ones of it are fetched, over the network, from where a person's
computer fetches them: the program, the weights for few steps, the model that finds speech. As long as the model's own library is not
open to everybody, the weights for few steps come from their author, and a program of two lines stands in; which it was is printed.
Everything is in folders with a space and Chinese characters, below a path of more than 260 characters.
Stopped in the middle, it goes on with what it had; brought once more, nothing is fetched. While another program holds one of the files,
as Windows lets nobody delete it then, deleting takes nothing at all; let go, everything goes but a file that is the person's own.
Not seen here: a video, the large files, the page. Where Windows is not there nothing refuses, and that part says so.
The last line is VERDICT: PASS or FAIL; 0 for PASS alone."""
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

WINDOWS = os.name == 'nt'
LORA, SPEECH = 'magi2_dmd2_v3_4-6step_WIP_g0042.safetensors', 'silero-vad/model.onnx'
AUTHOR = dict(repo='Alissonerdx/MAGI-2-ComfyUI', revision='07b64bd1a3f910c009a642e51affde25d1b72329', remote_file='loras/' + LORA)
SLOW = b'limit-rate = "4M"\n'      # of each connection, for the download that is stopped: a fast line would bring the file whole before that
bad = []


def say(good, text, *facts):
    print('PASS' if good else 'FAIL', text, *([] if good else facts), flush=True)
    if not good:
        bad.append(text)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def is_open(row):
    try:
        with urlopen(Request('https://huggingface.co/%s/resolve/%s/%s' % (row['repo'], row['revision'], row['remote_file']), method='HEAD'), timeout=60):
            return True
    except HTTPError as error:
        if error.code in (401, 403, 404):
            return False
        raise


def stand_in(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as packed:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            packed.addfile(info, io.BytesIO(body))
    return data.getvalue()


def main():
    source, work = (Path(word).resolve() for word in sys.argv[1:3])
    if work.exists() and any(work.iterdir()):
        raise SystemExit('the folder must be new')
    place = work / '测试 视频'
    while len(str(place)) < 270:
        place = place / 'a folder of a person with a long name'
    root, base = place / 'installation', place / 'models'
    os.environ.update(FREEVIDEO_HOME=str(root), FREEVIDEO_DOCUMENTS_HOME=str(work / 'documents'), FREEVIDEO_LAUNCHER_HOME=str(work / 'launcher'), CUDA_VISIBLE_DEVICES='')
    sys.path.insert(0, str(source))
    from freevideo_engine import network, video_models, video_part_pack as pack
    from freevideo_engine.image_gen.image_pack import _transfer
    from freevideo_engine.long_paths import io_path, long_path_process
    from freevideo_engine.model_store import ModelError
    io_path(root).mkdir(parents=True)
    long_path_process()         # as the page's own program does when it starts
    io_path(root / 'machine.json').write_text(json.dumps(dict(device_backend='cuda', model_root=str(base))), encoding='utf-8')
    model = video_models.row('magi-2')
    spec = json.loads((source / 'freevideo_engine/video_parts' / (model['part'] + '.json')).read_text(encoding='utf-8'))
    rows = {row['file']: row for row in spec['files']}
    listed = {name: dict(rows[name], **({} if 'repo' in rows[name] else dict(repo=spec['repo'], revision=spec['revision']))) for name in (spec['program'], LORA, SPEECH)}
    ours = bool(spec['revision']) and is_open(listed[spec['program']]) and is_open(listed[LORA])
    body = None
    if ours:
        files = list(pack._linked(rows[name], spec) for name in listed)
    else:
        body = stand_in({'serve.py': b'import sys\nprint("a stand-in")\n', 'LICENSE': b'the agreement', 'magi2/deeper/model.py': b'x = 1\n'})
        author = {key: value for key, value in dict(listed[LORA], **AUTHOR).items() if key != 'modelscope'}
        files = [dict(file=spec['program'], bytes=len(body), sha256=digest(body), repo='nobody/nothing', revision='0' * 40), author, listed[SPEECH]]
    print('THE PROGRAM IS', 'THE PUBLISHED ONE' if ours else 'A STAND-IN: the library is not open to everybody', flush=True)
    spec.update(files=files)
    first, second = files[0]['bytes'], files[1]['bytes']
    fetched, slowly, told = [], [False], network.curl_config
    network.curl_config = lambda *words, **more: told(*words, **more) + (SLOW if slowly[0] else b'')

    def fetch(plan, row, path, progress, check):
        fetched.append(row['file'])
        if body is not None and row['file'] == spec['program']:
            io_path(path).write_bytes(body)
            return
        _transfer(plan, row, path, progress, check)

    def provider():
        return pack.PartPack(base, root, model, spec, fetch)
    weights, home, total = video_models.weights(base, model), video_models.folder(root, model), sum(row['bytes'] for row in files)
    held = lambda: provider().rows()[0]
    files_of = lambda folder: sorted(str(path.relative_to(io_path(folder))) for path in io_path(folder).rglob('*') if path.is_file()) if io_path(folder).is_dir() else []

    def bring(stop=False):
        seen = []

        def check():
            if stop and seen and seen[-1] > first + second / 4:
                raise InterruptedError('stopped by the person')
        fetched.clear()
        slowly[0] = stop
        began = time.monotonic()
        try:
            provider().run(model['id'], lambda done, whole: seen.append(done), check)
            how = 'to its end'
        except InterruptedError:
            how = 'stopped'
        print('%s after %.1f s, from %d to %d of %d bytes, asked for %s' % (how, time.monotonic() - began, seen[0], seen[-1], total, fetched), flush=True)
        return how, seen
    # Of several parts fetched at once only what stands without a gap from the beginning is kept (download_parts.py).
    how, seen = bring(stop=True)
    had = held()
    print('of %d bytes that had come, %d are kept' % (seen[-1], had['have_bytes']), flush=True)
    say(how == 'stopped' and first < had['have_bytes'] < first + second and not had['ready'], 'stopped in the middle of a file, it keeps the beginning and is not called installed', how, had)
    how, seen = bring()
    say(how == 'to its end' and seen[0] == had['have_bytes'], 'it goes on there, with what was kept of the file', how, seen[:1], had)
    say(held()['ready'] and video_models.installed(root, model), 'it is installed', held())
    for row in files:
        with open(io_path(weights / row['file']), 'rb') as stream:
            right = hashlib.file_digest(stream, 'sha256').hexdigest() == row['sha256']
        say(right, 'whole and the published one: ' + row['file'])
    said = json.loads(io_path(home / 'part.json').read_text(encoding='utf-8'))
    program = home / Path(next(word for word in said['command'] if word.endswith('serve.py'))).parent
    with tarfile.open(io_path(weights / spec['program'])) as packed:
        members = [one for one in packed if one.isfile()]
        same = all(io_path(program / one.name).read_bytes() == packed.extractfile(one).read() for one in members)
    say(same and len(members) >= 3, 'its program is unpacked, byte for byte, %d files' % len(members))
    how, _ = bring()
    say(how == 'to its end' and not fetched, 'brought once more, nothing is fetched', fetched)

    mine = weights / '我的 own file.safetensors'
    io_path(mine).write_bytes(b'mine')
    before = files_of(weights), files_of(home)
    with open(io_path(weights / LORA), 'rb') as other:      # as another program has it open
        other.read(1)
        if WINDOWS:
            try:
                provider().remove(model['id'])
                answer = 'it was deleted'
            except ModelError as error:
                answer = error.args[0]
            except OSError as error:
                answer = repr(error)
            say(answer == 'in_use', 'while a program holds a file, deleting says that it is in use', answer)
            say((files_of(weights), files_of(home)) == before and held()['ready'], 'and nothing of it is gone', set(before[0]) ^ set(files_of(weights)))
        else:
            print('NOT SEEN: only Windows refuses to delete a file that is held', flush=True)
    # A scanner: it holds the file for a moment and lets go.
    scanner = open(io_path(weights / LORA), 'rb')
    threading.Timer(1, scanner.close).start()
    provider().remove(model['id'])
    say(files_of(weights) == [mine.name] and not files_of(home), 'let go after a second, all of it goes, and the person\'s own file stays', files_of(weights), files_of(home))
    say(not held()['ready'] and not video_models.installed(root, model), 'it is offered again')


if __name__ == '__main__':
    try:
        main()
    except (Exception, SystemExit) as error:        # noqa: BLE001 - whatever ends it before its end is red
        import traceback
        traceback.print_exc()
        bad.append(repr(error))
    print('VERDICT: FAIL' if bad else 'VERDICT: PASS', *bad, flush=True)
    sys.exit(bool(bad))
