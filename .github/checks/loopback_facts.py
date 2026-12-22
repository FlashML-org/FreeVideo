"""How a request to this computer's own address fails on Windows, for the reasons the system may have. Standard library only.

    python loopback_facts.py

Prints one line of JSON for each case: the error a request ends with, its numbers and how long it took. It changes the
firewall and the range of ports for outgoing connections, so it runs on a machine that is thrown away afterwards."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import ProxyHandler, Request, build_opener

RULE = 'loopback facts'


class Answer(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Length', '2')
        self.end_headers()
        self.wfile.write(b'{}')

    def log_message(self, *args):
        pass


def ask(port, timeout=2):
    began, row = time.monotonic(), {}
    try:
        with build_opener(ProxyHandler({})).open(Request('http://127.0.0.1:%d/' % port), timeout=timeout) as reply:
            row = dict(answer=reply.status)
    except Exception as error:
        reason = getattr(error, 'reason', error)
        row = dict(error=type(error).__name__, reason=type(reason).__name__, winerror=getattr(reason, 'winerror', None),
                   errno=getattr(reason, 'errno', None))
    return dict(row, seconds=round(time.monotonic() - began, 2))


def tell(case, **row):
    print(json.dumps(dict(case=case, **row)), flush=True)


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def system(*command):
    done = subprocess.run(command, capture_output=True, text=True, errors='replace', timeout=120)
    return done.returncode


def child(port):
    """The same request from another program (curl), which a rule for this Python does not name."""
    return system('curl.exe' if os.name == 'nt' else 'curl', '-s', '-m', '3', '-o', os.devnull, 'http://127.0.0.1:%d/' % port)


def main():
    if not os.environ.get('GITHUB_ACTIONS') and os.name == 'nt':
        raise SystemExit('only on a machine that is thrown away')
    servers = [ThreadingHTTPServer(('127.0.0.1', 0), Answer) for _ in range(2)]
    for server in servers:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    first, second = (server.server_address[1] for server in servers)
    tell('a service answers', **ask(first))
    tell('nothing listens', **ask(free_port()))
    tell('port 0', **ask(0))
    if os.name != 'nt':
        return
    python = os.path.realpath(sys.executable)
    made = system('netsh', 'advfirewall', 'firewall', 'add', 'rule', 'name=' + RULE, 'dir=out', 'action=block',
                  'program=' + python, 'enable=yes', 'profile=any')
    time.sleep(2)
    tell('a firewall rule blocks this Python', rule=made, python=ask(first), curl=child(first))
    system('netsh', 'advfirewall', 'firewall', 'delete', 'rule', 'name=' + RULE)
    # No port left for an outgoing connection: does another address port help?
    small = system('netsh', 'int', 'ipv4', 'set', 'dynamicport', 'tcp', 'start=50000', 'num=255')
    held, end = [], time.monotonic() + 40
    while len(held) < 600 and time.monotonic() < end:
        try:
            held.append(socket.create_connection(('127.0.0.1', first), timeout=2))
        except OSError as error:
            tell('the last connection that could be made', range=small, held=len(held), winerror=getattr(error, 'winerror', None), errno=error.errno)
            break
    tell('no port left, the same service', **ask(first))
    tell('no port left, a service on another port', **ask(second))
    for connection in held:
        connection.close()


if __name__ == '__main__':
    main()
