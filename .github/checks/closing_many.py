"""closing_many.py SOURCE_TREE WORK_FOLDER KIND=TIMES ...: launcher_end.py with each of its windows under crash_seen.py, so that one that does not end
with 0 also says where it went down. A debugger changes the times a little: how often one goes down is counted without it."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import launcher_end

told = Path(tempfile.mkdtemp())
os.environ['CRASH_SEEN_TO'] = str(told)
plain = subprocess.run


def run(command, *words, **more):
    if isinstance(command, list) and command[0] == sys.executable and '-c' in command:
        command = [sys.executable, '-B', str(Path(__file__).with_name('crash_seen.py')), *command]
        if more.get('env') is not None:
            more['env'] = dict(more['env'], CRASH_SEEN_TO=str(told))
    return plain(command, *words, **more)


subprocess.run = run
code = launcher_end.main()
for file in sorted(told.iterdir()):
    print('----', file.name, file.read_text(encoding='utf-8'), sep='\n', flush=True)
sys.exit(code)
