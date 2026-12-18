"""Which page the launcher, the service and their links open on a running FreeVideo.

FreeVideo's page opens on its creation panel, ``/app/create`` on the server's address and port (``/app/`` is the canvas).
``freevideo=launch`` marks a visit the launcher opened.
"""

CREATE = '/app/create'
APP_PAGE = CREATE + '?freevideo=launch'


def page_url(base):
    """base (scheme://host:port, no trailing slash) with the page to open."""
    return base.rstrip('/') + APP_PAGE


def base_url(url):
    """scheme://host:port of an address the launcher opened (its page and query left out)."""
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    return '%s://%s' % (parts.scheme, parts.netloc) if parts.scheme and parts.netloc else url.split('/?')[0]
