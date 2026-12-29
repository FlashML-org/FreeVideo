"""A whole first installation without the video model, in a folder of a given name, on a computer without a graphics card.

    python whole_install.py <engine source> <new empty folder> numeral|chinese|space|signs

The setup command is the real one, as the launcher starts it: its plan, downloads, uv, environment, PyTorch and every package,
the dependency check and machine.json. Only what needs the card is replaced: what nvidia-smi says, the CUDA part of the import
check and the probes of the kernels (and, on Linux, the build of SageAttention, which needs the compiler of CUDA). Then setup runs once more over it, as a repair does. The last line is the verdict.
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

NAMES = dict(numeral='测试 Ⅰ/①', chinese='测试 视频', space='My Videos',
             signs='测试 a,b %23 (1)')      # uv cuts a plain folder name at a comma; one with # no installation may have
CARD = {'index': '0', 'uuid': 'GPU-00000000-0000-0000-0000-000000000001', 'name': 'NVIDIA GeForce RTX 4080', 'compute_cap': '8.9',
        'memory.total': '16376', 'memory.free': '15800', 'driver_version': '591.44', 'pci.bus_id': '00000000:01:00.0'}


def without_card():
    """What needs the card is replaced in this process, before setup runs in it."""
    from types import SimpleNamespace
    from unittest.mock import patch
    from freevideo_engine import bootstrap
    detect, command = bootstrap.inventory, bootstrap.Installer.command

    def inventory(gpu=None):
        said = SimpleNamespace(stdout=', '.join(CARD.values()) + '\n', stderr='', returncode=0)
        with patch.object(bootstrap, 'nvidia_smi', lambda: 'nvidia-smi'), patch.object(bootstrap.subprocess_output, 'run_external', lambda *a, **k: said), \
                patch.dict(os.environ):
            os.environ.pop('CUDA_VISIBLE_DEVICES', None)
            return detect(None)

    def run(self, label, args, *rest, **more):
        args = [str(item) for item in args]
        if label == 'windows-runtime-check':
            # Only the question for the card goes; what it asks of the Visual C++ runtime and the imports stay.
            args[-1], gone = re.subn(r'assert torch\.cuda\.is_available\(\), "[^"]*"; ', '', args[-1])
            if gone != 1:
                print('NOTE the runtime check of this source is another one: only its imports are tried', flush=True)
                args[-1] = 'import torch, triton, safetensors; print("imports passed", torch.__version__)'
        print('STEP %s' % label, flush=True)
        return command(self, label, args, *rest, **more)

    def kernels(self, python, report, **unused):
        bootstrap.save(Path(report), dict(kernel_probes=[], usable_attention_backends=[]))
    if os.name != 'nt':
        bootstrap.Installer.install_sage_optional = lambda self, uv, python: None
    bootstrap.inventory, bootstrap.Installer.command = inventory, run
    bootstrap.Installer.check_kernels, bootstrap.require_int8_kernels = kernels, lambda *a: None


def child(source, engine):
    sys.path.insert(0, source)
    without_card()
    from freevideo_engine import bootstrap
    raise SystemExit(bootstrap.main(['--root', engine, '--only', 'engine', '--yes', '--accept-model-license', '--plain', '--no-launch']))


def main():
    bundle, base, name = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), NAMES[sys.argv[3]]
    engine = base.joinpath(*name.split('/')) / 'FreeVideo' / 'FreeVideo-engine'
    engine.mkdir(parents=True)
    sys.path.insert(0, str(bundle))
    from freevideo_engine.desktop_runtime import materialize_source
    source = materialize_source(bundle, engine / 'launcher' / 'source')
    env = dict(os.environ, FREEVIDEO_HOME=str(engine), PYTHONPATH=str(source), PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    env.pop('CUDA_VISIBLE_DEVICES', None)
    wrong = []
    for time_ in ('first', 'again'):
        print('== %s installation in %s' % (time_, engine), flush=True)
        began = time.time()
        code = subprocess.run([sys.executable, '-B', __file__, '--child', str(source), str(engine)], env=env, cwd=str(base)).returncode
        print('== exit code %d after %d s' % (code, time.time() - began), flush=True)
        if code:
            wrong.append('%s installation: exit code %d' % (time_, code))
            for log in sorted(engine.glob('setup-runs/*/*.log'), key=lambda path: path.stat().st_mtime)[-2:]:
                print('--- %s\n%s' % (log.name, log.read_text(encoding='utf-8', errors='replace')[-3000:]), flush=True)
            break
    if not wrong:
        machine = json.loads((engine / 'machine.json').read_text(encoding='utf-8'))
        for text, good in (('machine.json is ready', machine.get('ready') is True), ('its Python is in this folder', Path(machine['python']).is_relative_to(engine))):
            print('OK' if good else 'BAD', text, flush=True)
            wrong += [] if good else [text]
        # Started as FreeVideo starts it: on Windows by the short name of the folder, where it has one. That name may also be what the
        # environment noted as its source, so the folder itself is compared.
        from freevideo_engine import launch_view
        ask = [machine['python'], '-I', '-X', 'utf8', '-c', 'import torch, transformers, av, freevideo_engine; from pathlib import Path; '
               'print(torch.__version__, freevideo_engine.__file__); print(Path(freevideo_engine.__file__).resolve())']
        view, start = launch_view.for_engine(engine), None
        if view.used:
            ask, start, _ = launch_view.execution(ask, None, None, view)
        said = subprocess.run(ask, env=start, capture_output=True, encoding='utf-8', errors='replace', timeout=300)
        print(said.stdout.strip() or said.stderr[-1500:], flush=True)
        if said.returncode or not Path((said.stdout.strip().splitlines() or [''])[-1]).is_relative_to(Path(source).resolve()):
            wrong.append('the installed environment does not open FreeVideo from this folder')
    print('VERDICT:', 'FAIL: ' + '; '.join(wrong) if wrong else 'PASS', flush=True)
    return 1 if wrong else 0


if __name__ == '__main__':
    if sys.argv[1] == '--child':
        child(sys.argv[2], sys.argv[3])
    raise SystemExit(main())
