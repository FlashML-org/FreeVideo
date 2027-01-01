"""What FreeVideo's own code does between its start and the first picture of its window: each piece with its seconds and what it read.

    python opening_pieces.py <unpacked files of a release, the folder with engine-source in it> [program=<its FreeVideo.exe>] [profile]

It starts the code of the release from that folder, with this Python. Nothing is installed: the folders of the person come from the
environment and should be stand-ins. With program= the code takes that file for itself, as it does when it was started by it; without, this
Python. It ends by itself at the first picture."""
import os, sys, time
T0 = time.perf_counter()
place, profile = os.path.abspath(sys.argv[1]), 'profile' in sys.argv
import psutil
ME = psutil.Process()
def io(): return ME.io_counters().read_bytes / 1e6 if os.name == 'nt' else int(open('/proc/self/io').read().split()[1]) / 1e6
def at(name): print('%6.2f s  %6.1f MB  cpu %5.2f  %s' % (time.perf_counter() - T0, io(), time.process_time(), name), flush=True)
program = next((one[8:] for one in sys.argv[2:] if one.startswith('program=')), None)
sys.argv = [program or os.path.join(place, 'FreeVideo.exe' if os.name == 'nt' else 'FreeVideo')]
sys.path.insert(0, os.path.join(place, 'engine-source'))
import freevideo_engine.desktop_runtime as D, freevideo_engine.launcher_update as U
sys.frozen, sys._MEIPASS, sys.executable = True, place, program or sys.executable
if os.name != 'nt':
    import freevideo_engine.linux_bundle as B; B.prepare = lambda: None
def wrap(module, name):
    if not hasattr(module, name): return
    old = getattr(module, name)
    def new(*a, **k):
        t, r, c = time.perf_counter(), io(), time.process_time()
        try: return old(*a, **k)
        finally: print('          %-28s %5.2f s %6.1f MB  cpu %5.2f' % (name, time.perf_counter() - t, io() - r, time.process_time() - c), flush=True)
    setattr(module, name, new)
at('before main')
for m, names in ((D, ('materialize_source', 'source_damaged')), (U, ('forward_approved', 'opened_under_update', 'handed_over', 'current_build', 'authenticode', 'checksum'))):
    for n in names: wrap(m, n)
import freevideo_engine.modern_launcher as M
at('modern_launcher in')
for n in ('window_ahead', 'own_name', '_give_foreground', 'launcher_icon', 'create_ui'): wrap(M, n)
import freevideo_engine.windows_ux as X
wrap(X, 'taskbar_identity')
import freevideo_engine.launcher_session as S; at('launcher_session in')
import freevideo_engine.comfy_launcher_runtime as R
for m in (S, R):
    for n in ('materialize_source', 'source_damaged'):
        if hasattr(m, n): setattr(m, n, getattr(D, n))
wrap(S.Session, '__init__')
import freevideo_engine.launcher_opens as O
for n in ('begin', 'note'): wrap(O, n)
from PySide6.QtWidgets import QApplication
real = QApplication.exec
def done(*a):
    at('event loop')
    if profile:
        p.disable(); s = pstats.Stats(p); s.sort_stats('tottime').print_stats(25); s.sort_stats('cumulative').print_stats(60); sys.stdout.flush(); os._exit(0)
    app = QApplication.instance(); w = next(x for x in app.topLevelWindows() if x.isVisible())
    w.frameSwapped.connect(lambda: (at('first picture'), sys.stdout.flush(), os._exit(0))); w.requestUpdate(); real()
QApplication.exec = staticmethod(done)
if profile:
    import cProfile, pstats; p = cProfile.Profile(); p.enable()
M.main()
