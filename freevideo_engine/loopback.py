"""Whether this computer gets through to itself at 127.0.0.1, asked before the page service waits for it.

On Windows, Python makes its event loop with a connection to itself there, and waits for it without a time limit. A proxy,
VPN or firewall that drops such connections left a service that never opened and never said why. Standard library only.
"""
import os
import socket
import time

TRY_SECONDS, WAIT_SECONDS = 2., 8.     # a computer that is only busy gets through at one of the tries
BLOCKED = 'This computer does not get through to itself at 127.0.0.1'      # known to failure_details


def problem(seconds=TRY_SECONDS):
    """None when a connection gets through, else what happened to it in a few words."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(seconds)
            with socket.create_connection(listener.getsockname(), timeout=seconds):
                listener.accept()[0].close()
        return None
    except TimeoutError:
        return 'no answer in time'
    except OSError as error:
        return 'error %s' % (getattr(error, 'winerror', None) or error.errno)


def ensure():
    """End the service with BLOCKED when none of the tries gets through; at once when one does."""
    if os.name != 'nt':
        return      # the event loop needs no connection there
    end = time.monotonic() + WAIT_SECONDS
    while True:
        began = time.monotonic()
        found = problem()
        if found is None:
            return
        if time.monotonic() >= end:
            raise SystemExit('[FreeVideo] %s (%s).' % (BLOCKED, found))
        time.sleep(max(0., TRY_SECONDS - (time.monotonic() - began)))      # one that is refused at once is tried as slowly
