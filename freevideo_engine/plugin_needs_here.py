"""Which of the plugins another one needs (plugin_needs) are on this computer (internal)."""
from pathlib import Path

from . import plugin_host, plugin_needs, plugin_row_actions


def of(folder):
    """{id: range} of the plugin in `folder`, {} where it says none or cannot be read."""
    try:
        return plugin_needs.declared(plugin_host._manifest_value(Path(folder)))
    except (OSError, ValueError):
        return {}


def here(plugin_id):
    """(version, on) of the plugin installed here, or None. One of FreeVideo's own that waits for its one press is not here yet."""
    folder = plugin_host.folder_of(plugin_id)
    if folder is None or not folder.is_dir() or folder.name in plugin_row_actions.leaving() or plugin_host.is_available(plugin_id):
        return None
    try:
        return plugin_host.read_manifest(folder)['version'], plugin_host.why_not(plugin_id) is None
    except (OSError, ValueError):
        return None


def missing(needs):
    """[id] of those that are not here at all. One that is off or of another version is here: lacking() says it, and it is the person's to change."""
    return [one for one in needs if here(one) is None]
