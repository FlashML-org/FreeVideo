"""The packages of this Python, listed once in a process.

Reading the metadata of some hundred packages takes a twentieth of a second, and one request asks for it about ten
times: for its history, its saved tuning, its text cache and its kernel checks. The list is read again as soon as a folder
of the import path changed, which every installation, update and removal of a package does."""
import copy
import functools
import importlib.metadata
import os
import sys


def _folders():
    stamps = []
    for entry in sys.path:
        try:
            stamps.append((entry, os.stat(entry or os.curdir).st_mtime_ns))
        except (OSError, TypeError, ValueError):
            stamps.append((str(entry), None))
    # The two readers themselves: a stand-in for either is asked, not answered for.
    return (os.getcwd() if '' in sys.path else None, *stamps, importlib.metadata.distributions, importlib.metadata.version)


def read_once(listing):
    """`listing`, a function without arguments that reads the installed packages, called again only after a change."""
    kept = None, None       # folders and result, changed together: threads ask at the same time

    @functools.wraps(listing)
    def listed():
        nonlocal kept
        try:
            folders = _folders()
        except OSError:     # the current folder is gone
            return listing()
        known, result = kept
        if known != folders:
            result = listing()
            kept = folders, result
        return copy.copy(result)
    return listed
