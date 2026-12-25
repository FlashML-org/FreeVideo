"""Stands in for the installer that checks and downloads the video model (what comfy_setup.SetupRunner starts): the same output, no network,
no card. It keeps what it has "downloaded" in walk/part and goes on from there, as the real one does. Told by files in walk/:
plan-full (once): the check finds the disk full; plan-crash (once): the check breaks off; download-cut (once): the network goes;
download-go: the rest arrives; end: every stand-in ends."""
import json, os, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / 'stand'))
from freevideo_engine.engine_install import machine

engine, arguments = Path(sys.argv[1]), sys.argv[2:]
at, TOTAL = engine / 'walk', 48 * 10 ** 9


def taken(name):
    try:
        os.replace(at / name, at / (name + '-taken'))
        return True
    except OSError:
        return False


def note(what):
    with open(at / 'installer.txt', 'a', encoding='utf-8') as stream:
        stream.write(what + '\n')


if '--plan' in arguments:
    note('plan')
    if taken('plan-crash'):
        raise RuntimeError('The check broke off')
    errors = ['Insufficient disk space: need 44.70 GiB, available 1.00 GiB, short 43.70 GiB · %s' % engine] if taken('plan-full') else []
    print(json.dumps(dict(inventory={}, policy_estimate={}, model_download_bytes=TOTAL, licenses=['MIT'], errors=errors)), flush=True)
    raise SystemExit(1 if errors else 0)

part = at / 'part'
done = int(part.read_text()) if part.exists() else 0
note('setup from %d' % done)
for turn in range(6000):
    if (at / 'end').exists():
        raise SystemExit(1)
    if taken('download-cut'):
        raise ConnectionResetError(104, 'Connection reset by peer')
    if (at / 'download-go').exists():
        break
    if done < TOTAL * .3:
        done += TOTAL // 100
        part.write_text(str(done))
    print(json.dumps(dict(event='freevideo_ui', kind='models', source='modelscope',
                          groups=[dict(key='video', label='Video model', downloaded_bytes=done, download_bytes=TOTAL)])), flush=True)
    time.sleep(.1)
machine(engine, True)
note('ready')
