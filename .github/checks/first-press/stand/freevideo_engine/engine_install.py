"""The components' installation without packages or a card: it tells its steps as the real one does, waits for walk/components-go,
and leaves the record an engine-only installation leaves. walk/components-fail (taken once): it ends as a failed one."""
import json, os, platform, sys, time
from pathlib import Path


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + '.part-%d' % os.getpid())
    part.write_text(json.dumps(value), encoding='utf-8')
    for _ in range(50):            # Windows: the service may be reading it
        try:
            return os.replace(part, path)
        except PermissionError:
            time.sleep(.05)
    raise SystemExit('cannot write ' + str(path))


def machine(engine, video):
    model, encoder = engine / 'models' / 'vdn', engine / 'models' / 'encoder'
    value = dict(schema_version=1, root=str(engine), ready=True, python=sys.executable, comfy_python=sys.executable, storage='compact',
                 environment_layout='unified', comfy_root=str(engine / 'vendor'), vdn_root=str(engine / 'vendor'), model_root=str(model),
                 encoder_model_root=str(encoder), base=str(model / 'h3-base'), checkpoint=str(model / 'dmd'), encoder='encoder.safetensors',
                 model_paths=str(engine / 'paths.yaml'), prepared_format='int8_convrot', system=platform.system())
    if sys.platform == 'darwin':
        device = dict(backend='mps', name='Apple M3 Max', id='walk')
        value.update(device_backend='mps', device_identity=device,
                     hardware=dict(system='Darwin', gpu_name='Apple M3 Max', ram_total=64 << 30, vram_total=64 << 30,
                                   metal_recommended_working_set_bytes=48 << 30, device_backend='mps', device_identity=device))
    else:
        card = 'GPU-00000000-0000-0000-0000-000000000001'
        value.update(gpu_uuid=card, hardware=dict(system=platform.system(), gpu_uuid=card, gpu_name='NVIDIA GeForce RTX 4090', capability=[8, 9],
                                                  vram_total=24 << 30, ram_total=64 << 30))
    if video:
        value['cache'] = str(engine / 'prepared' / 'cache')
        (engine / 'prepared' / 'cache').mkdir(parents=True, exist_ok=True)
        for file in (model / 'h3-base' / 'model.safetensors', model / 'dmd' / 'model.safetensors', encoder / 'encoder.safetensors'):
            file.parent.mkdir(parents=True, exist_ok=True)      # the service tells a model by its files, as they are on a real computer
            file.write_bytes(bytes(4096))
    else:
        value['video_model'] = False
    save(engine / 'machine.json', value)


def run(engine, extra=()):
    engine = Path(engine)
    at, status, phase = engine / 'walk', engine / 'launcher' / 'engine-install.json', engine / 'launcher' / 'engine-install-phase.json'
    tell = lambda state, **more: save(status, dict(dict(state=state, step='', done=0, total=5, reason=None, pid=os.getpid(), at=time.time()), **more))
    tell('installing')
    save(phase, dict(step='Installing', done=2, total=5))
    for _ in range(6000):
        if (at / 'components-fail').exists():
            os.replace(at / 'components-fail', at / 'components-failed')
            tell('failed', reason='exit_1')
            return 1
        if (at / 'components-go').exists():
            machine(engine, False)
            tell('ready', done=5)
            return 0
        time.sleep(.1)
    tell('failed', reason='timeout')
    return 1
