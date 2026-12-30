"""What the new version makes of an address of this computer it cannot reach, with errors the system itself gives (Windows).

    python cannot_reach_check.py <source of the new version>

It narrows the range of ports for outgoing connections and uses them up, so it runs on a machine that is thrown away afterwards.
The last line is VERDICT: PASS, FAIL or CANNOT TELL."""
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

if os.name == 'nt' and (os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted'):
    raise SystemExit('only on a machine that is thrown away')
sys.path.insert(0, sys.argv[1])
from freevideo_engine.comfy_launcher_runtime import cannot_reach, server_info  # noqa: E402
failed = []


class Answer(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Length', '2')
        self.end_headers()
        self.wfile.write(b'{}')

    def log_message(self, *args):
        pass


def told(case, port, wanted, reasons=None):
    began = time.monotonic()
    row = server_info('http://127.0.0.1:%d' % port)
    good = cannot_reach(row) is wanted and (reasons is None or row.get('reason') in reasons)
    print('PASS' if good else 'FAIL', case, '|', row.get('status'), row.get('reason'), '%.1f s' % (time.monotonic() - began), flush=True)
    if not good:
        failed.append(case)
    return good


def talks_otherwise(server):
    while True:
        try:
            connection = server.accept()[0]
        except OSError:
            return
        with connection:
            connection.recv(4096)
            connection.sendall(b'SSH-2.0-other\r\n')


def main():
    service = ThreadingHTTPServer(('127.0.0.1', 0), Answer)
    threading.Thread(target=service.serve_forever, daemon=True).start()
    here = service.server_address[1]
    told('a program that answers', here, False)
    with socket.socket() as free:
        free.bind(('127.0.0.1', 0))
        nobody = free.getsockname()[1]
    told('nothing listens: a service still starting is not unreachable', nobody, False, ('refused', 'no_answer_in_time'))
    other = socket.create_server(('127.0.0.1', 0))
    threading.Thread(target=talks_otherwise, args=(other,), daemon=True).start()
    told('a program that speaks something else', other.getsockname()[1], False)
    if os.name != 'nt':
        print('VERDICT: CANNOT TELL (the errors of Windows were not made)')
        return 1
    subprocess.run(['netsh', 'int', 'ipv4', 'set', 'dynamicport', 'tcp', 'start=50000', 'num=255'], stdout=subprocess.DEVNULL, timeout=60)
    held, end, full = [], time.monotonic() + 60, False
    while not full and len(held) < 600 and time.monotonic() < end:
        try:
            held.append(socket.create_connection(('127.0.0.1', here), timeout=2))
        except OSError as error:
            full = getattr(error, 'winerror', None) in (10048, 10055)       # Windows says either once every port is taken
            print('after %d connections: %s' % (len(held), error), flush=True)
            break
    if full:
        told('no port is left for a connection', here, True, ('failed_10055', 'failed_10048'))
    for connection in held:
        connection.close()
    print('VERDICT:', 'FAIL' if failed else 'PASS' if full else 'CANNOT TELL (the ports were not used up)')
    return 1 if failed or not full else 0


sys.exit(main())
