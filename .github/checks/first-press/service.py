"""FreeVideo's real page service on a new, empty installation, with two seams: the installer the model's download starts is download.py, and
a video that is asked for is written down (walk/sent.jsonl) and stays in the queue. Everything between them is the product's.
    python service.py <source> <engine folder> --base <works folder> --port N"""
import json, os, sys
from pathlib import Path
HERE, source, engine = Path(__file__).resolve().parent, Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(source))
from freevideo_engine import comfy_setup, engine_prompt, page_service
from freevideo_engine.tasks import engine_executor

comfy_setup.SetupRunner.command = lambda self, root, arguments: [sys.executable, '-X', 'utf8', str(HERE / 'download.py'), str(root), *arguments]
comfy_setup.SetupRunner.prepare = lambda self, action, root, env, progress: env
comfy_setup.SetupRunner.entry_script = lambda self: None

real_submit, real_add = engine_prompt.PromptQueue.submit, engine_executor.EngineExecutor.add


def submit(self, body):
    try:
        os.replace(engine / 'walk' / 'refuse', engine / 'walk' / 'refuse-taken')
    except OSError:
        return real_submit(self, body)
    raise engine_prompt.Refused('FreeVideo could not add this video')


def add(self, inputs, *args, **kwargs):
    with open(engine / 'walk' / 'sent.jsonl', 'a', encoding='utf-8') as stream:
        stream.write(json.dumps(dict(text=inputs.get('text'), seconds=inputs.get('seconds'))) + '\n')
    return real_add(self, inputs, *args, **kwargs)


engine_prompt.PromptQueue.submit = submit
engine_executor.EngineExecutor.add = add
engine_executor.EngineExecutor._ensure_thread = lambda self: None
page_service.main(sys.argv[3:])
