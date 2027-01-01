"""The form of a plugin's page part: the page loads its files (plugin.json web.files, then web.entry) as classic scripts
in a worker of its own, so a module's export or import statement does not load, and one of them must call
FreeVideo.registerExtension. Only `re`: the registry's tools carry this file on their own."""
import re


def problem(texts, entry):
    """(where, problem, fix) for the page part's files [(name, text)] in load order, or None when they are classic
    scripts and one registers. The plugin check (plugin_dev) reads them from the folder, the registry's review check
    from the archive."""
    registers = False
    for name, text in texts:
        code = re.sub(r'/\*.*?\*/', ' ', text, flags=re.S)
        code = re.sub(r'(?m)//.*$', '', code)
        module = re.search(r'(?m)^[ \t]*(export\b|import\s*[\w{*\'"])', code)
        if module:
            line = code[:module.start()].count('\n') + 1
            return ('%s:%d' % (name, line), 'an %s statement: the file is loaded as a classic script' % module.group(1).strip().split()[0][:6],
                    'write FreeVideo.registerExtension({ api: 1, setup(fv) { ... } }); with no export or import')
        registers = registers or 'FreeVideo.registerExtension' in code
    if not registers:
        return (entry, 'no FreeVideo.registerExtension call', 'wrap the plugin in FreeVideo.registerExtension({ api: 1, setup(fv) { ... } });')
    return None
