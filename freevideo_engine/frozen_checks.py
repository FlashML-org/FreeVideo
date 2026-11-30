"""What the packaged launcher's own smoke test checks about starting itself.

In the packaged Windows launcher sys.executable is FreeVideo.exe. A child it starts with its environment shares its
PyInstaller extraction and runs the startup hooks again instead of running Python. self_start() reads, inside the real
packaged process: the CUDA count must start no child there, and the onefile hook that restores data aliases must run a
second time in this extraction, as such a child would, without failing.
"""
import os
from pathlib import Path
import sys


def self_start():
    from . import cuda_inventory, subprocess_output
    calls, run = [], subprocess_output.run_python

    def counted(*args, **kwargs):
        calls.append(args[0] if args else kwargs.get('command'))
        return run(*args, **kwargs)
    subprocess_output.run_python = counted
    try:
        found = cuda_inventory.count_devices(dict(os.environ))
    finally:
        subprocess_output.run_python = run
    result = dict(count=found, count_children=len(calls))
    bundle = getattr(sys, '_MEIPASS', None)
    if bundle and (Path(bundle) / '_freevideo-data-links.json').is_file():
        import runpy
        hook = runpy.run_path(str(Path(bundle) / 'engine-source' / 'scripts' / 'pyi_rth_bundle_data.py'), run_name='freevideo_hook_again')
        hook['restore_data_links'](bundle)
        result['hook_again'] = 'ok'
    else:
        result['hook_again'] = 'no onefile extraction'
    return result
