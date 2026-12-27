"""Does the example that is copied with “Let programs on the network use FreeVideo” go through as a person puts it into Command Prompt?

    python lan_example.py <source> <new work folder>

The line is the one this source makes, with keys as it makes them. Each is sent twice: from a file, and given to an open Command Prompt
the way typed text comes in. Pasting with the mouse into a console window is not done here: Command Prompt reads the same line then.
The same request with the quotes other terminals take is sent too and has to arrive wrong, or this check could not tell.
Elsewhere than on Windows it uses sh in place of Command Prompt.
The last line is VERDICT: PASS, ARRIVED WRONG or CANNOT TELL."""
import http.server
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading

ASKED = dict(kind='video', prompt='A lighthouse by the sea at dusk', seconds=5)
came = []


class Answer(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        came.append((self.path, self.headers.get('Authorization'), self.headers.get('Content-Type'), self.rfile.read(int(self.headers.get('Content-Length') or 0))))
        said = b'{"id":"t0","status":"waiting"}'
        self.send_response(201)
        self.send_header('Content-Length', str(len(said)))
        self.end_headers()
        self.wfile.write(said)

    def log_message(self, *more):
        pass


def send(line, folder, how):
    """What arrived of one line, or None."""
    came.clear()
    windows = os.name == 'nt'
    shell = [str(Path(os.environ['SystemRoot']) / 'System32/cmd.exe'), '/d'] if windows else ['/bin/sh']
    if how == 'from a file':
        file = folder / ('example.cmd' if windows else 'example.sh')
        file.write_bytes((('@echo off\r\n%s\r\n' if windows else '%s\n') % line).encode('ascii'))
        done = subprocess.run([*shell, *(['/c'] if windows else []), str(file)], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    else:
        done = subprocess.run([*shell, *(['/q'] if windows else [])], cwd=folder, input=(line + '\r\nexit\r\n' if windows else line + '\nexit\n').encode('ascii'),
                              capture_output=True, timeout=60)
    if not came:
        print(how, 'nothing arrived; it said', (done.stdout + done.stderr).decode('utf-8', 'replace')[-400:].strip(), flush=True)
    return came[0] if len(came) == 1 else None


def right(row, key, prefix):
    if row is None:
        return False
    path, authorization, kind, body = row
    try:
        value = json.loads(body)
    except ValueError:
        value = None
    good = (path, authorization, kind, value) == (prefix + '/jobs', 'Bearer ' + key, 'application/json', ASKED)
    if not good:
        print('  arrived:', path, 'the right key' if authorization == 'Bearer ' + key else 'another key', kind, body[:200], flush=True)
    return good


def main():
    source, work = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
    if work.exists():
        raise SystemExit('the work folder must be new')
    work.mkdir(parents=True)
    sys.path.insert(0, str(source))
    try:
        from freevideo_engine import lan_programs
        service = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Answer)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        address = 'http://127.0.0.1:%d%s' % (service.server_address[1], lan_programs.PREFIX)
        # Whatever a key may hold; the last two begin and end with the signs in it that are neither letter nor digit.
        keys = ['fvp_' + secrets.token_urlsafe(32) for _ in range(3)] + ['fvp_-_' + 'k' * 39 + '-_', 'fvp___' + '-' * 41]
        assert all(lan_programs.KEY.fullmatch(key) for key in keys)
        good = True
        for number, key in enumerate(keys):
            for how in ('from a file', 'typed in'):
                arrived = right(send(lan_programs.example(address, key), work, how), key, lan_programs.PREFIX)
                print('key %d, %s: %s' % (number, how, 'as it should' if arrived else 'WRONG'), flush=True)
                good &= arrived
        # Command Prompt takes no single quotes, and sh would take these: the other way round there.
        body = json.dumps(ASKED)
        other = "'%s'" % body if os.name == 'nt' else '"%s"' % body
        line = 'curl -H "Authorization: Bearer %s" -H "Content-Type: application/json" -d %s %s/jobs' % (keys[0], other, address)
        told = [not right(send(line, work, how), keys[0], lan_programs.PREFIX) for how in ('from a file', 'typed in')]
        print('with the other quotes, which must arrive wrong:', 'they did' if all(told) else 'THEY DID NOT', flush=True)
        verdict = 'CANNOT TELL' if not all(told) else 'PASS' if good else 'ARRIVED WRONG'
        service.shutdown()
    except Exception as error:       # noqa: BLE001 - said, never a pass
        print('STOPPED %r' % error, flush=True)
        verdict = 'CANNOT TELL'
    print('VERDICT: ' + verdict, flush=True)
    return {'PASS': 0, 'ARRIVED WRONG': 1}.get(verdict, 2)


if __name__ == '__main__':
    sys.exit(main())
