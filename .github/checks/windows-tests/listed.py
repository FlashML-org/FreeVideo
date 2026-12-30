"""Another video model beside the installation's own, as it is before and after it can be downloaded. Tests that ask for both say what
holds whichever of the two is shipped."""
import contextlib
import copy
import re
from unittest import mock

from freevideo_engine import adaln_assets, beside_install, sampling_assets
from freevideo_engine.schemes import read

ADDRESS = 'owner/name'


@contextlib.contextmanager
def at(repo):
    """The shipped list of such models with this address: '' before they can be downloaded, ADDRESS after."""
    spec = dict(beside_install.catalog(), repo=repo, revision='a' * 40 if repo else None, modelscope=None, since='0.8.0' if repo else None)
    sampling_assets.total_bytes.cache_clear()
    try:
        with mock.patch.object(beside_install, 'catalog', lambda: copy.deepcopy(spec)), mock.patch.object(read, 'packages', lambda: copy.deepcopy(spec)):
            yield spec
    finally:
        sampling_assets.total_bytes.cache_clear()


def own_tables():
    """The sampling tables of the installation's own model."""
    with at(''):
        return sampling_assets.tables()


def other_tables():
    """Those of the other models, which come after them."""
    own = own_tables()
    with at(ADDRESS):
        every = sampling_assets.tables()
    assert every[:len(own)] == own, 'the own ones stay as they are, and first'
    return every[len(own):]


def bundled(model, weights, times):
    """Whether the base of a model brings the table of these times: its folder is called by them."""
    folder = adaln_assets.directory(adaln_assets.identity(weights, times, 5376))
    files = [re.fullmatch(re.escape('%s/%s/' % (model['cache'], folder)) + r'(\d\d)\.safetensors', row['file']) for row in model['packages']['base']['files']]
    return sorted(int(found[1]) for found in files if found) == list(range(50))
