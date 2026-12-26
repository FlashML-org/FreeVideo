"""An update to a release that is public and not the latest yet: github.com answers one question differently.

    python before_latest.py <vX.Y.Z> <new folder> [port]

/releases/latest/download/update-*.json is answered with a redirect to the same file of the release named here. Every other
request goes to the real github.com, whose certificate is checked, and its answer comes back as it is, redirects too. So the
list of the update, its signature and the update itself are the published ones. No other host is touched.

It listens on this computer only, with a certificate of its own, written to <new folder>/ca.pem: the caller makes the computer
trust it and lets the name github.com lead here, after <new folder>/ready is there. Only for a computer that is thrown away.
Every request is a line in <new folder>/requests.txt: LATEST or REAL, the status, the program that asked, the address."""
import datetime
import http.client
import http.server
from pathlib import Path
import re
import socket
import ssl
import sys
import threading

REPOSITORY = '/FlashML-org/FreeVideo'
QUESTION = re.compile(re.escape(REPOSITORY) + r'/releases/latest/download/(update-[a-z0-9-]+\.json)')
HERE, LISTS = '127.0.0.1', 8099       # LISTS: the port of the revocation list, which Windows asks for
HOP = {'connection', 'keep-alive', 'transfer-encoding', 'upgrade', 'proxy-connection', 'te', 'trailer', 'host'}


def certificates(folder):
    """An issuer for one day, its certificate for github.com and its empty revocation list."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    now, day = datetime.datetime.now(datetime.timezone.utc), datetime.timedelta(days=1)
    issuer, server = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    who, whom = (x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, text)]) for text in ('Check of an update, for one day', 'github.com'))
    use = dict(digital_signature=False, content_commitment=False, key_encipherment=False, data_encipherment=False, key_agreement=False,
               key_cert_sign=False, crl_sign=False, encipher_only=False, decipher_only=False)

    def made(subject, key):
        return (x509.CertificateBuilder().subject_name(subject).issuer_name(who).public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - day).not_valid_after(now + day)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.public_key()), False))
    top = (made(who, issuer).add_extension(x509.BasicConstraints(True, 0), True)
           .add_extension(x509.KeyUsage(**dict(use, key_cert_sign=True, crl_sign=True)), True).sign(issuer, hashes.SHA256()))
    address = x509.UniformResourceIdentifier('http://%s:%d/list.crl' % (HERE, LISTS))
    leaf = (made(whom, server).add_extension(x509.BasicConstraints(False, None), True)
            .add_extension(x509.KeyUsage(**dict(use, digital_signature=True)), True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName('github.com')]), False)
            .add_extension(x509.CRLDistributionPoints([x509.DistributionPoint([address], None, None, None)]), False).sign(issuer, hashes.SHA256()))
    revoked = (x509.CertificateRevocationListBuilder().issuer_name(who).last_update(now - day).next_update(now + day)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer.public_key()), False)
               .add_extension(x509.CRLNumber(1), False).sign(issuer, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (folder / 'ca.pem').write_bytes(top.public_bytes(pem))
    (folder / 'server.pem').write_bytes(leaf.public_bytes(pem) + server.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return revoked.public_bytes(serialization.Encoding.DER)


class Real(http.client.HTTPSConnection):
    """The real github.com, at the addresses it had before its name led here."""
    addresses = ()

    def connect(self):
        for left, address in enumerate(reversed(self.addresses)):
            try:
                plain = socket.create_connection((address, 443), 10)
                break
            except OSError:
                if left + 1 == len(self.addresses):
                    raise
        self.sock = self._context.wrap_socket(plain, server_hostname='github.com')


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version, version, trust, log, one = 'HTTP/1.1', '', None, None, threading.Lock()

    def say(self, *words):
        with self.one, open(self.log, 'a', encoding='utf-8') as file:
            print(*words, (self.headers.get('User-Agent') or '-').split(' ')[0], self.command, self.path, file=file)

    def do_GET(self):
        self.close_connection = True
        asked = QUESTION.fullmatch(self.path.split('?')[0])
        if asked:
            self.say('LATEST', self.version)
            self.send_response_only(302)
            for name, value in (('Location', 'https://github.com%s/releases/download/%s/%s' % (REPOSITORY, self.version, asked[1])),
                                ('Cache-Control', 'no-cache'), ('Content-Length', '0'), ('Connection', 'close')):
                self.send_header(name, value)
            return self.end_headers()
        real = Real('github.com', timeout=30, context=self.trust)
        try:
            real.request(self.command, self.path, headers=dict({name: value for name, value in self.headers.items() if name.lower() not in HOP},
                                                               Connection='close'))
            got = real.getresponse()
        except OSError as error:                # like a line that breaks: the launcher deals with it
            return self.say('REAL', type(error).__name__)
        self.say('REAL', got.status)
        self.send_response_only(got.status, got.reason)
        for name, value in got.getheaders():
            if name.lower() not in HOP:
                self.send_header(name, value)
        self.send_header('Connection', 'close')
        self.end_headers()
        while self.command != 'HEAD' and (part := got.read(1 << 18)):
            self.wfile.write(part)

    do_HEAD = do_GET

    def log_message(self, *_):
        pass


def main(version, folder, port='443'):
    if not re.fullmatch(r'v\d+\.\d+\.\d+', version):
        raise SystemExit(__doc__)
    folder = Path(folder).resolve()
    folder.mkdir(parents=True)
    revoked = certificates(folder)

    class List(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response_only(200)
            self.send_header('Content-Type', 'application/pkix-crl')
            self.send_header('Content-Length', str(len(revoked)))
            self.end_headers()
            self.wfile.write(revoked)

        def log_message(self, *_):
            pass
    Handler.version, Handler.log = version, folder / 'requests.txt'
    Handler.trust = ssl.create_default_context()       # what this computer trusts now, without the certificate made here
    if not Handler.trust.cert_store_stats()['x509_ca']:
        Handler.trust.load_verify_locations(ssl.get_default_verify_paths().cafile)
    Real.addresses = sorted({row[4][0] for row in socket.getaddrinfo('github.com', 443, socket.AF_INET, socket.SOCK_STREAM)})
    if any(address.startswith('127.') for address in Real.addresses):
        raise SystemExit('github.com leads to this computer already')
    shown = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    shown.load_cert_chain(folder / 'server.pem')
    threading.Thread(target=http.server.ThreadingHTTPServer((HERE, LISTS), List).serve_forever, daemon=True).start()
    server = http.server.ThreadingHTTPServer((HERE, int(port)), Handler)
    server.socket = shown.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    Handler.log.touch()
    (folder / 'ready').touch()
    server.serve_forever()


if __name__ == '__main__':
    main(*sys.argv[1:])
