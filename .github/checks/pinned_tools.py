"""The pinned files the Linux package is built with, fetched before the build into the folder it looks in. (Linux, macOS)

    python pinned_tools.py <folder>        from the root of the source

build_linux.py asks each address once, and a busy server ends the whole build. Here each address is asked five times with pauses, one
that does not answer at all only twice, then a second one. The build's own checksum decides about every file, wherever it came from; build_linux.py checks it once more. When a
file cannot be had, the last lines name each address and what it answered, and the step is red."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time

PAUSES = (0, 5, 15, 30, 60)
SPARE = (('https://raw.githubusercontent.com/notofonts/noto-cjk/Sans2.004/', 'https://cdn.jsdelivr.net/gh/notofonts/noto-cjk@Sans2.004/'),
         ('https://github.com/', 'https://gh-proxy.com/https://github.com/'))


def addresses(url):
    return [url] + [spare + url[len(start):] for start, spare in SPARE if url.startswith(start)]


def fetch(url, path):
    """None when the file is there, else what went wrong. A server that takes the call and then sends nothing is left after 30 s."""
    done = subprocess.run(['curl', '-fsSL', '--connect-timeout', '20', '--speed-limit', '2000', '--speed-time', '30', '--max-time', '300',
                           '-o', str(path), url], stdin=subprocess.DEVNULL, capture_output=True, text=True, errors='replace')
    return None if done.returncode == 0 else (done.stderr.strip().splitlines() or ['curl ended with %d' % done.returncode])[-1]


def get(name, spec, folder):
    path = folder / Path(spec['url']).name
    stage, said = path.with_name(path.name + '.part'), []
    for url in addresses(spec['url']):
        silent = 0
        for number, pause in enumerate(PAUSES, 1):
            time.sleep(pause)
            wrong = fetch(url, stage)
            if wrong is None:
                found = hashlib.sha256(stage.read_bytes()).hexdigest()
                if found == spec['sha256']:
                    os.replace(stage, path)
                    print('OK   %s, %d bytes, try %d: %s' % (name, path.stat().st_size, number, url), flush=True)
                    return True
                wrong = 'its sha256 is %s, not %s' % (found, spec['sha256'])
            print('     %s, try %d: %s: %s' % (name, number, url, wrong), flush=True)
            said.append((url, wrong))
            silent += wrong.startswith('curl: (28)')
            if silent == 2:
                break
    for url, wrong in dict(said).items():
        print('BAD  %s could not be fetched from %s: %s' % (name, url, wrong), flush=True)
    return False


def main():
    folder = Path(sys.argv[1]).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, os.getcwd())
    from scripts.build_linux import TOOLS
    missing = [name for name, spec in TOOLS.items() if not get(name, spec, folder)]
    if missing:
        print('::error::Not fetched: %s. The addresses are above.' % ', '.join(missing), flush=True)
    return bool(missing)


if __name__ == '__main__':
    sys.exit(main())
