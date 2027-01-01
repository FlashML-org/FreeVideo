"""The plugins a plugin needs beside it. In plugin.json:

    "needs": {"ada/depth": ">=1.2.0", "freevideo/remove-background": ""}

Each id is a plugin of the list, each range comparators on that plugin's version as in requires_freevideo ("" is any version).
At most MOST of them, and never the plugin itself. A plugin without the field is read, listed and installed as before.

Nothing is installed because another plugin names it: prepare() (plugin_install) gives the missing ones beside the plugin, with
what each may do, the page lists them in the same confirmation, and install() puts in what that confirmation named and nothing
else. A plugin whose needs are neither here nor in the same confirmation is not put in: `needs`, with their ids.

What is here stays the person's: one that others need can be turned off, uninstalled and updated as any other. Their rows say
what they lack (`lacking`), and its own row who needs it (`needed_by`), so that the page can say so before.

The plugin list checks with this too, on a computer without FreeVideo: what looks at the plugins here is in plugin_needs_here."""
from . import plugin_registry

MOST = 8


def declared(value):
    """{id: range} of a manifest, {} without the field; ValueError when it is not written as above."""
    needs = value.get('needs') if isinstance(value, dict) else None
    if needs is None:
        return {}
    problem = problem_of(needs, value.get('id'))
    if problem:
        raise ValueError(problem)
    return dict(sorted(needs.items()))


def problem_of(needs, plugin_id=None):
    """What is wrong with the field, in a manifest or in the list, or None."""
    if not (isinstance(needs, dict) and 0 < len(needs) <= MOST):
        return 'needs must name one to %d plugins, like {"ada/depth": ">=1.0.0"}' % MOST
    for one, text in needs.items():
        if not plugin_registry.ID.fullmatch(one):
            return 'needs must name plugins by their id, like "ada/depth"'
        if not isinstance(text, str) or plugin_registry.parse_range(text) is None:
            return 'needs must give each plugin a range of its versions, like ">=1.0.0", or "" for any'
        if one == plugin_id:
            return 'a plugin cannot need itself'
    return None


def fits(version, text):
    """Whether a plugin's `version` is in the range. One before a release (1.2.0-beta) is before 1.2.0."""
    have, ranges = plugin_registry.semver(version), plugin_registry.parse_range(text)
    if have is None or ranges is None:
        return False
    for sign, bound in ranges:
        bound = (*bound, (1, ()))
        if not {'>=': have >= bound, '>': have > bound, '<=': have <= bound, '<': have < bound, '==': have == bound}[sign]:
            return False
    return True


def beside(rows):
    """What the needs of installed plugins mean for their rows (plugin_host.listing): `lacking` [{id, why: missing | version | off}] and
    `needed_by` [id]. `rows`: {id: (version, on, needs)} of all that are here."""
    lacking, needed_by = {}, {}
    for plugin_id, (_, _, needs) in rows.items():
        for one, text in needs.items():
            there = rows.get(one)
            why = 'missing' if there is None else 'version' if not fits(there[0], text) else None if there[1] else 'off'
            if why:
                lacking.setdefault(plugin_id, []).append(dict(id=one, why=why))
            if there is not None:
                needed_by.setdefault(one, []).append(plugin_id)
    return {plugin_id: dict(dict(lacking=lacking[plugin_id]) if plugin_id in lacking else {}, **(dict(needed_by=sorted(needed_by[plugin_id])) if plugin_id in needed_by else {}))
            for plugin_id in {*lacking, *needed_by}}


def in_order(items, needs_of):
    """The items with what each needs before it; a circle is left as it was asked for."""
    out, open_ = [], set()

    def take(item):
        if item in out or item in open_:
            return
        open_.add(item)
        for one in needs_of(item):
            if one in items:
                take(one)
        out.append(item)
    for item in items:
        take(item)
    return out
