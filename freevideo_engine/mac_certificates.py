"""On a Mac, HTTPS from Python with the root certificates of macOS when Python has none of its own. Runs itself when it is
loaded: with the first import of freevideo_engine in each process (__init__), before anything makes a TLS context."""
import importlib
import os
import ssl
import sys

SYSTEM = '/etc/ssl/cert.pem'            # a part of macOS; its own curl reads it too


def _others():
    """Files with root certificates, the one to try first in front."""
    yield SYSTEM
    for name in ('certifi',):           # by its name in a variable, so that no launcher package begins to carry it
        try:
            yield importlib.import_module(name).where()
        except Exception:
            pass


def use_system_certificates():
    """The Python inside the app looks for root certificates where the Python from python.org puts them
    (/Library/Frameworks/Python.framework/...). A Mac without that Python has no such file, and every HTTPS request of
    ours then ends in CERTIFICATE_VERIFY_FAILED, the look for updates first of all.

    Only a context that found no root certificate at all is given others. What is checked stays the same: the
    certificate, its chain and the host name. SSL_CERT_FILE and SSL_CERT_DIR are a person's own choice and are left alone."""
    original = ssl.SSLContext.load_default_certs
    if sys.platform != 'darwin' or getattr(original, 'freevideo_system', False):
        return False

    def load_default_certs(self, purpose=ssl.Purpose.SERVER_AUTH):
        original(self, purpose)
        if purpose != ssl.Purpose.SERVER_AUTH or os.environ.get('SSL_CERT_FILE') or os.environ.get('SSL_CERT_DIR'):
            return
        if self.cert_store_stats()['x509_ca']:
            return
        for file in _others():
            try:
                self.load_verify_locations(cafile=file)
            except OSError:             # not there, not readable, or no certificate in it (ssl.SSLError is one too)
                continue
            if self.cert_store_stats()['x509_ca']:
                return

    load_default_certs.freevideo_system = True
    ssl.SSLContext.load_default_certs = load_default_certs
    return True


def check():
    """For the check of a finished app: what this process has by itself and with the above, and whether the two places the
    launcher asks for updates answer. An answer of any kind says that the connection was made and verified."""
    import urllib.error
    import urllib.request
    from . import launcher_update
    alone = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    alone.set_default_verify_paths()
    paths, context = ssl.get_default_verify_paths(), ssl.create_default_context()
    reached = {}
    for name, url in (('github', launcher_update.API), ('mirror', launcher_update.MIRROR_BASE + '/README.md')):
        opener = urllib.request.build_opener(*launcher_update._handlers(False))
        for _ in range(3):
            try:
                with opener.open(urllib.request.Request(url, headers={'User-Agent': 'FreeVideo-launcher', 'Range': 'bytes=0-0'}), timeout=20):
                    reached[name] = 'yes'
            except urllib.error.HTTPError:
                reached[name] = 'yes'
            except Exception as error:
                reached[name] = '%s: %s' % (type(error).__name__, error)
            if reached[name] == 'yes':
                break
    return dict(default_file=paths.openssl_cafile, default_roots=alone.cert_store_stats()['x509_ca'],
                roots=context.cert_store_stats()['x509_ca'], verified=context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname,
                reached=reached)


try:
    use_system_certificates()
except Exception as error:
    print('[FreeVideo] The certificates of macOS were not looked for: %s' % error)
