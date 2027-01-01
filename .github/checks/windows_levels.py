"""Every level of every video model on what the PyTorch of this installation really has. (Windows, with the engine's own Python)

    python windows_levels.py <source> <folder with the test files>

PyTorch for Windows says itself whether Flash Attention was built in; no graphics card is needed for that. The source's own cases
(test_levels_windows_kernels.py) are then run with that answer in place of the one they assume."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest

source, folder = (Path(value).resolve() for value in sys.argv[1:3])
sys.path[:0] = [str(source), str(folder)]
home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update({name: os.path.join(home.name, name) for name in ('FREEVIDEO_DOCUMENTS_HOME', 'FREEVIDEO_LAUNCHER_HOME')})
import torch                                        # noqa: E402

import test_levels_windows_kernels as cases         # noqa: E402

flash = torch.backends.cuda.is_flash_attention_available()
here = ['cudnn', *(['sage2'] if importlib.util.find_spec('sageattention') else []), *(['torch-flash'] if flash else [])]
print('PyTorch', torch.__version__, 'on', sys.platform, '; Flash Attention built in:', flash, '; taken as this computer\'s kernels:', here, flush=True)
assert Path(cases.levels.__file__).resolve().is_relative_to(source), cases.levels.__file__
cases.WINDOWS = here
found = unittest.TextTestRunner(stream=sys.stdout, verbosity=2).run(unittest.defaultTestLoader.loadTestsFromModule(cases))
good = found.wasSuccessful() and found.testsRun >= 3 and not found.skipped
print('VERDICT:', 'PASS' if good else 'RED', flush=True)
raise SystemExit(not good)
