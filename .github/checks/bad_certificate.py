"""One certificate that OpenSSL cannot read lies among the certificates of this Windows account: does FreeVideo's page open, and is every
other certificate still checked? (Windows)

    python bad_certificate.py <source of the release before> <this source> <new empty folder>
    python bad_certificate.py away          takes the certificate out where the first was ended in the middle

Only on a computer that is thrown away afterwards. It puts a certificate into this account's store, and stops at once anywhere but on GitHub's.

Python hands OpenSSL all certificates of a Windows store as one block, and one that cannot be read there fails the block. The certificate
made here is one Windows itself takes: only the text of its name is not whole, which Windows does not look at. It names nobody, signs
nothing, goes into this account's own store of intermediate certificates, and is taken out again at the end, also after a fault. It is the
same one each time, so that `away` knows it.

  control  the release before makes the packages its page runs in and its page opens. With the certificate there a plain Python cannot
           make a TLS context any more. What the earlier page does then is told; it opens all the same: there is nothing to compare with
  what must hold   this version brings its packages up to date with the certificate there, and its page opens; a process that begins
           with the launcher's own update code reaches a real site; a TLS context made in a process of the page asks for a certificate
           and for the right name, holds every readable certificate of the stores, reaches a real site, and refuses a site that signed
           its own certificate and one that answers under another name

How long the start of a process takes in both versions is measured before, and told.

Needs: Windows, a network. The last line is VERDICT: PASS, FAIL or CANNOT TELL; 0 for PASS alone."""
import json
import os
from pathlib import Path
import shutil
import ssl
import statistics
import subprocess
import sys
import time

from page_packages import Service, bad, clean, ensure, say

WORDS = ('cadata does not contain a certificate', 'nested asn1 error')      # the first where it is the first of its store
SITE = 'pypi.org'

STRICT = r'''import json, socket, ssl, sys, threading
sys.path.insert(0, sys.argv[1])
import freevideo_engine.page_service            # as the page's own process begins
context = ssl.create_default_context()
probe, readable = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT), 0
said = dict(verify=context.verify_mode == ssl.CERT_REQUIRED, name=context.check_hostname)
if sys.platform == 'win32':
    seen = set()
    for store in ('CA', 'ROOT'):
        for one, encoding, trust in ssl.enum_certificates(store):
            if encoding == 'x509_asn' and (trust is True or ssl.Purpose.SERVER_AUTH.oid in trust):
                try:
                    probe.load_verify_locations(cadata=one)
                except ssl.SSLError:
                    said['unreadable'] = said.get('unreadable', 0) + 1
    said['held'], said['readable'] = context.cert_store_stats()['x509'], probe.cert_store_stats()['x509']
def ask(address, name):
    try:
        with socket.create_connection(address, timeout=20) as plain, context.wrap_socket(plain, server_hostname=name):
            return 'taken'
    except ssl.SSLCertVerificationError as error:
        return 'refused: ' + str(error.verify_message)
    except OSError as error:
        return 'no answer: %s' % error
said['site'] = ask((sys.argv[2], 443), sys.argv[2])
said['other name'] = ask((sys.argv[2], 443), 'example.org')
if len(sys.argv) > 3:
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(sys.argv[3], sys.argv[4])
    listening = socket.create_server(('127.0.0.1', 0))
    def answer():
        try:
            server.wrap_socket(listening.accept()[0], server_side=True)
        except OSError:
            pass
    threading.Thread(target=answer, daemon=True).start()
    said['signed itself'] = ask(listening.getsockname(), 'localhost')
print('SAID ' + json.dumps(said))'''

UPDATES = r'''import sys
sys.path.insert(0, sys.argv[1])
import freevideo_engine.launcher_update, urllib.request
with urllib.request.build_opener().open('https://%s/' % sys.argv[2], timeout=30) as reply:
    print('reached', reply.status)'''


class CannotTell(Exception):
    pass


def block(tag, body):
    size = len(body)
    length = size.to_bytes((size.bit_length() + 7) // 8, 'big')
    return bytes([tag]) + (bytes([size]) if size < 128 else bytes([128 + len(length)]) + length) + body


def certificate(tag, text):
    """A certificate whose name is `text`, written as the kind of text `tag` says it is. Its key and signature are only the right length."""
    signed = block(0x30, block(6, bytes.fromhex('2a864886f70d01010b')) + b'\x05\x00')
    name = block(0x30, block(0x31, block(0x30, block(6, bytes.fromhex('550403')) + block(tag, text))))
    rsa = block(0x30, block(2, b'\0\xc1' + b'\x55' * 254 + b'\x01') + block(2, b'\x01\x00\x01'))
    key = block(0x30, block(0x30, block(6, bytes.fromhex('2a864886f70d010101')) + b'\x05\x00') + block(3, b'\0' + rsa))
    body = block(0x30, block(0xa0, block(2, b'\x02')) + block(2, b'\x01' + b'FreeVid' + bytes([tag])) + signed + name
                 + block(0x30, block(0x17, b'260101000000Z') + block(0x17, b'360101000000Z')) + name + key)
    return block(0x30, body + signed + block(3, b'\0' + b'\x01' * 256))


def candidates():
    # Two bytes to a letter with one missing, four with some missing, and bytes that are no text at all.
    return [certificate(0x1e, b'\0F\0r\0'), certificate(0x1c, b'\0\0\0F\0'), certificate(0x0c, b'Free\xff\xfeVideo')]


def unreadable(one):
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=one)
    except ssl.SSLError:
        return True
    return False


class Planted:
    """The certificate in this account's store of intermediate certificates, for as long as this lasts."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.crypt = crypt = ctypes.WinDLL('crypt32', use_last_error=True)
        crypt.CertOpenStore.argtypes, crypt.CertOpenStore.restype = [ctypes.c_void_p, w.DWORD, ctypes.c_void_p, w.DWORD, w.LPCWSTR], ctypes.c_void_p
        crypt.CertAddEncodedCertificateToStore.argtypes = [ctypes.c_void_p, w.DWORD, ctypes.c_char_p, w.DWORD, w.DWORD, ctypes.POINTER(ctypes.c_void_p)]
        crypt.CertAddEncodedCertificateToStore.restype = w.BOOL
        crypt.CertDeleteCertificateFromStore.argtypes, crypt.CertDeleteCertificateFromStore.restype = [ctypes.c_void_p], w.BOOL
        crypt.CertCreateCertificateContext.argtypes, crypt.CertCreateCertificateContext.restype = [w.DWORD, ctypes.c_char_p, w.DWORD], ctypes.c_void_p
        crypt.CertFindCertificateInStore.argtypes = [ctypes.c_void_p, w.DWORD, w.DWORD, w.DWORD, ctypes.c_void_p, ctypes.c_void_p]
        crypt.CertFindCertificateInStore.restype = ctypes.c_void_p
        crypt.CertFreeCertificateContext.argtypes = [ctypes.c_void_p]
        crypt.CertCloseStore.argtypes = [ctypes.c_void_p, w.DWORD]
        self.store, self.held = crypt.CertOpenStore(10, 0, None, 0x10000, 'CA'), ctypes.c_void_p()      # the system's store "CA" of this account
        if not self.store:
            raise CannotTell('the store was not opened: %s' % ctypes.WinError(ctypes.get_last_error()))

    def __enter__(self):
        import ctypes
        crypt = self.crypt
        for number, one in enumerate(candidates(), 1):
            assert unreadable(one)
            if not crypt.CertAddEncodedCertificateToStore(self.store, 1, one, len(one), 1, ctypes.byref(self.held)):     # a new one, or nothing
                print('NOTE Windows did not take certificate %d: %s' % (number, ctypes.WinError(ctypes.get_last_error())), flush=True)
                continue
            if one in [row[0] for row in ssl.enum_certificates('CA')]:
                print('certificate %d is in the store' % number, flush=True)
                return self
            self.take_out()
        crypt.CertCloseStore(self.store, 0)
        raise CannotTell('Windows took none of the certificates')

    def take_out(self):
        gone = self.crypt.CertDeleteCertificateFromStore(self.held)
        self.held.value = None
        return gone

    def away(self):
        """Every one of the certificates that is still in the store; how many there were, and how many are left."""
        found = left = 0
        for one in candidates():
            like = self.crypt.CertCreateCertificateContext(1, one, len(one))
            if like:
                there = self.crypt.CertFindCertificateInStore(self.store, 1, 0, 0xD0000, like, None)      # the very same one
                if there:
                    found, left = found + 1, left + (not self.crypt.CertDeleteCertificateFromStore(there))
                self.crypt.CertFreeCertificateContext(like)
        self.crypt.CertCloseStore(self.store, 0)
        return found, left

    def __exit__(self, *_):
        print('the certificate is taken out again' if self.take_out() else 'NOTE the certificate was not taken out', flush=True)
        self.crypt.CertCloseStore(self.store, 0)


def opened(python, source, base, engine, log):
    service = Service(python, source, base, engine, log)
    try:
        return service.opens()
    finally:
        service.close()


def starts(python, sources, module):
    """Milliseconds until a new process has the module, the middle of 15 each, taken in turns."""
    took = {source: [] for source in sources}
    for number in range(16):
        for source in sources:
            began = time.perf_counter()
            subprocess.run([python, '-B', '-c', 'import sys; sys.path.insert(0, sys.argv[1]); import ' + module, str(source)], env=clean(), check=True, timeout=120)
            if number:          # the first of each reads the files from the disk
                took[source].append((time.perf_counter() - began) * 1000)
    return ['%.0f (%.0f to %.0f)' % (statistics.median(rows), min(rows), max(rows)) for rows in took.values()]


def updates(python, source):
    done = subprocess.run([python, '-B', '-c', UPDATES, str(source), SITE], env=clean(), cwd=str(source), capture_output=True, encoding='utf-8', errors='replace', timeout=120)
    return (done.stdout.strip() if done.returncode == 0 else done.stderr.strip() or '?').splitlines()[-1][-300:]


def own_signed(work):
    """A certificate a site signed itself, and its key, made now; nothing where this computer has no openssl."""
    tool = shutil.which('openssl') or next((str(path) for path in (Path(os.environ.get('ProgramFiles', '/')) / 'Git' / part / 'bin/openssl.exe'
                                                                  for part in ('usr', 'mingw64')) if path.is_file()), None)
    if tool:
        files = [str(work / 'own.pem'), str(work / 'own.key')]
        done = subprocess.run([tool, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '2', '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
                               '-out', files[0], '-keyout', files[1]], capture_output=True, env=dict(os.environ, MSYS_NO_PATHCONV='1'))
        if done.returncode == 0:
            return files
        print('NOTE openssl made none: %s' % done.stderr[-300:], flush=True)
    return []


def run(before, now, work, planted):
    engine, base = work / '测试 1' / 'FreeVideo-engine', work / '测试 1' / 'FreeVideo-files'
    for folder in (engine, *(base / name for name in ('output', 'input', 'user', 'models'))):
        folder.mkdir(parents=True)
    made, said = ensure(before, engine)
    if not made:
        raise CannotTell('the release before did not make its packages: ' + said)
    python = made['python']
    if not opened(python, before, base, engine, work / 'before.log'):
        raise CannotTell('the page of the release before does not open here at all')
    for module in ('freevideo_engine', 'freevideo_engine.launcher_update'):
        print('NOTE a process that begins with %s, ms: the release before %s, this version %s' % (module, *starts(python, (before, now), module)), flush=True)
    own = own_signed(work)
    with planted(python):
        done = subprocess.run([python, '-I', '-c', 'import ssl; ssl.create_default_context()'], capture_output=True, encoding='utf-8', errors='replace', timeout=120)
        print('a plain Python with it: %s' % (done.stderr.strip().splitlines() or ['made a TLS context'])[-1], flush=True)
        if not any(word in done.stderr for word in WORDS):
            raise CannotTell('the certificate does not stop a plain Python')
        came = opened(python, before, base, engine, work / 'control.log')
        text = (work / 'control.log').read_text(encoding='utf-8', errors='replace')
        print('the page of the release before, with it: %s' % ('opens' if came else 'does not open: ' + (text.strip().splitlines() or [''])[-1][-300:]), flush=True)
        if came or not any(word in text for word in WORDS):
            raise CannotTell('the page of the release before is not stopped by it')
        print('the update code of the release before, with it: %s' % updates(python, before), flush=True)
        made, said = ensure(now, engine)
        if not say(bool(made), 'with the certificate there, this version brings its packages up to date'):
            print(said)
            return
        if not say(opened(made['python'], now, base, engine, work / 'after.log'), "with it, this version's page opens"):
            print((work / 'after.log').read_text(encoding='utf-8', errors='replace')[-2500:])
        said = updates(made['python'], now)
        say(said.startswith('reached'), 'with it, the update code of this version reaches a real site: ' + said)
        done = subprocess.run([made['python'], '-B', '-c', STRICT, str(now), SITE, *own], env=clean(FREEVIDEO_HOME=str(engine)), cwd=str(now), capture_output=True,
                              encoding='utf-8', errors='replace', timeout=300)
        said = next((json.loads(line[5:]) for line in done.stdout.splitlines() if line.startswith('SAID ')), None)
        print('that process: %s' % (said or done.stderr[-1500:]), flush=True)
        if not say(said is not None, 'a TLS context is made in it'):
            return
        say(said['verify'] and said['name'], 'it asks for a certificate, and for the right name')
        if 'held' in said:
            say(said.get('unreadable', 0) >= 1 and said['held'] >= said['readable'] > 0, 'it holds every certificate of the stores but that one')
        say(said['site'] == 'taken', 'it reaches a real site')
        say(said['other name'].startswith('refused'), 'it refuses a site under another name')
        if own:
            say(said['signed itself'].startswith('refused'), 'it refuses a site that signed its own certificate')
        else:
            raise CannotTell('there is no openssl to make a site that signed its own certificate')


def main(planted=None):
    if planted is None:
        if os.name != 'nt':
            raise SystemExit('This needs Windows.')
        if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
            raise SystemExit('Only on a computer that is thrown away afterwards.')
        if sys.argv[1:] == ['away']:
            found, left = Planted().away()
            print('%d certificates of this check were still there, %d are left' % (found, left))
            return bool(left)
        planted = lambda python: Planted()
    try:
        run(*(Path(path).resolve() for path in sys.argv[1:4]), planted)
    except CannotTell as error:
        print(error)
        print('VERDICT:', 'FAIL' if bad else 'CANNOT TELL', flush=True)
        return 1 if bad else 2
    print('VERDICT:', 'FAIL' if bad else 'PASS', flush=True)
    return bool(bad)


if __name__ == '__main__':
    sys.exit(main())
