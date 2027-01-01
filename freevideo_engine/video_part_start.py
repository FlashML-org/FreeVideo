"""Starts the program of another video model on Windows the way every process of the engine starts there, then is that program.

    python video_part_start.py PROGRAM ARGUMENT...

What FreeVideo's own processes do at their import (freevideo_engine/__init__.py) is done here for a program that does not import it:
Windows is asked about itself without its management service, paths may be deep, libraries are found through the short folder. And
the commands are read through a handle of their own: a thread that waits at the standard input holds up every library the program
loads meanwhile (win32.private_stdin), so a model would stay at its loading for good. The program finds itself first on the path, as if
started by its name, and the engine's folder nowhere on it."""
import os
import sys


def own_input():
    """What the program reads from number 0 comes through the private handle; for everything else the standard input is empty."""
    from freevideo_engine.win32 import private_stdin
    stream, read = private_stdin(), os.read

    def through(number, length, /):
        return read(stream.fileno() if number == 0 else number, length)
    os.read = through


def prepare(source):
    sys.path.insert(0, source)
    try:
        import freevideo_engine  # noqa: F401  what it does when it is imported
        if os.name == 'nt':
            own_input()
    except Exception as error:      # noqa: BLE001 - the program is started all the same, and says itself what it cannot do
        print('[FreeVideo] Started without its preparation: %s: %s' % (type(error).__name__, error), file=sys.stderr, flush=True)
    finally:
        sys.path.remove(source)


def main():
    here, program = os.path.dirname(os.path.abspath(__file__)), sys.argv[1]
    # Python put this file's folder first: the engine's modules would stand in for packages of the same name.
    sys.path[:] = [entry for entry in sys.path if entry and os.path.normcase(os.path.abspath(entry)) != os.path.normcase(here)]
    prepare(os.path.dirname(here))
    sys.argv[:] = sys.argv[1:]
    sys.path.insert(0, os.path.dirname(os.path.abspath(program)))
    import runpy
    runpy.run_path(program, run_name='__main__')


if __name__ == '__main__':
    main()
