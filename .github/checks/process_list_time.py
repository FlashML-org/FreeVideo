"""How long the list of all processes takes on this computer, read twenty times. It is measured, not judged by a limit.

    python process_list_time.py <source>"""
import os
import statistics
import sys
import time

sys.path.insert(0, sys.argv[1])
from freevideo_engine.background_room import parents

took, bad = [], []
for _ in range(20):
    began = time.perf_counter()
    table = parents()
    took.append((time.perf_counter() - began) * 1000)
    if table.get(os.getpid()) != os.getppid():
        bad.append('the list does not have this process and its parent')
print('20 readings of %d processes: median %.1f ms, slowest %.1f ms, first %.1f ms' % (len(table), statistics.median(took), max(took), took[0]))
print('the driver\'s part: not measured, there is no graphics card here')
for row in bad:
    print('BAD', row)
print('VERDICT:', 'FAIL' if bad else 'PASS')
sys.exit(bool(bad))
