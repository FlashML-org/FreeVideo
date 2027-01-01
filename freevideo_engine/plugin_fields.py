"""What a plugin says about itself in plugin.json or pyproject.toml, read the same way by the FreeVideo that publishes it and
by the registry that lists it."""
from __future__ import annotations

import json
from pathlib import Path

from . import plugin_adds, plugin_contents, plugin_fonts, plugin_licences, plugin_model_rules, plugin_needs, plugin_privacy, plugin_registry as registry


class Problem(Exception):
    """code: what the AI acts on (needs_login, needs_confirmation, declined, nothing_new, ...); sentence: plain words."""
    def __init__(self, code, sentence, **details):
        super().__init__(sentence)
        self.code, self.sentence, self.details = code, sentence, details

    def view(self):
        return dict(error=self.code, message=self.sentence, **self.details)


def _folder_names(plugin_id, login=None):
    """The folder names a plugin may live in: <owner>__<name>, and <name> when the owner is the signed-in login."""
    owner, name = plugin_id.split('/')
    return (registry.folder_name(plugin_id),) + ((name,) if login and owner == login else ())


def read_fields(folder, login=None):
    """id, name, version, sentence, permissions, requires, based_on, ported_from (repository, commit), porter, example from plugin.json or pyproject.toml.

    The id is <owner>/<name>; a bare <name> there means <login>/<name> (login: the signed-in account).
    The folder is named <owner>__<name>, or just <name> when the owner is the signed-in login."""
    folder = Path(folder)
    if (folder / 'plugin.json').is_file():
        value = json.loads((folder / 'plugin.json').read_text(encoding='utf-8'))
    elif (folder / 'pyproject.toml').is_file():
        from .plugin_rules import toml
        data = toml((folder / 'pyproject.toml').read_text(encoding='utf-8'))
        project = data.get('project') or {}
        value = dict((data.get('tool') or {}).get('freevideo') or {})
        value.setdefault('name', project.get('name'))
        value.setdefault('version', project.get('version'))
        value.setdefault('description', project.get('description'))
    else:
        raise Problem('not_a_plugin', 'This folder has no plugin description (plugin.json).')
    get = lambda *keys: next((value[k] for k in keys if value.get(k) not in (None, '')), None)
    plugin_id = get('id')
    if isinstance(plugin_id, str) and '/' not in plugin_id and registry.NAME.fullmatch(plugin_id):
        if not login:
            raise Problem('needs_login', 'Sign in to GitHub first.')
        plugin_id = '%s/%s' % (login, plugin_id)
    if not registry.ID.fullmatch(plugin_id or '') or folder.name not in _folder_names(plugin_id, login):
        raise Problem('not_a_plugin', 'The plugin description names another plugin than its folder.')
    version = get('version')
    try:
        registry.semver(version)
    except (TypeError, ValueError):
        raise Problem('bad_version', 'The plugin version must look like 1.0.0.')
    permissions = get('permissions') or []
    permissions = sorted(set(permissions)) if isinstance(permissions, list) and all(isinstance(p, str) for p in permissions) else permissions
    if registry.permissions_problem(permissions):
        raise Problem('bad_permissions', 'The plugin must say what it does with: network, files, commands.')
    domains = None
    if isinstance(permissions, list) and 'network' in permissions:   # the registry lists where a version goes online
        domains = get('domains')
        domains = sorted({d.strip().lower() for d in domains if isinstance(d, str)}) if isinstance(domains, list) else domains
        if registry.domains_problem(domains):
            raise Problem('bad_domains', 'A plugin that goes online must list the hostnames it goes to under domains in '
                                         'plugin.json, like "api.example.com".')
    based = get('based-on', 'based_on')
    if isinstance(based, str) and '@' in based:
        based = tuple(based.split('@', 1))
    elif isinstance(based, dict):
        based = (based.get('id'), based.get('version'))
    ported, porter = get('ported-from', 'ported_from'), get('porter')
    if ported is not None or porter is not None:       # the numbers beside them are GitHub's: the registry asks GitHub itself
        repository, commit = (ported.get('repository'), ported.get('commit')) if isinstance(ported, dict) else (None, None)
        porter = porter.get('login') if isinstance(porter, dict) else porter
        if not (isinstance(repository, str) and registry.GITHUB_REPO.fullmatch(repository) and isinstance(commit, str) and registry.HEX40.fullmatch(commit)
                and (porter is None or isinstance(porter, str) and registry.LOGIN.fullmatch(porter.lower()))):
            raise Problem('bad_port', 'ported_from in plugin.json names the original repository and its commit, and porter a GitHub account.')
        ported, porter = (repository, commit), porter and porter.lower()
    example = {k: v for k, v in (('video', get('example-video', 'example_video')),
                                 ('poster', get('example-poster', 'example_poster'))) if isinstance(v, str)}
    sentence = get('sentence', 'description')
    sentence = registry.plain_text(sentence) if isinstance(sentence, str) else sentence   # shown text: no hidden characters
    try:
        models = plugin_model_rules.declared(value)
    except ValueError as error:
        raise Problem('bad_models', 'The models in plugin.json cannot be used: %s.' % error)
    held = plugin_model_rules.unreviewed(models, {})
    if held:
        raise Problem('bad_models', 'These model files are in a format that can run code: %s. Use the .safetensors files of the model.' % ', '.join(held)[:200])
    try:
        fonts = plugin_fonts.declared(value)
    except ValueError as error:
        raise Problem('bad_fonts', 'The fonts in plugin.json cannot be used: %s.' % error)
    try:
        needs = plugin_needs.declared(dict(id=plugin_id, needs=value.get('needs')))
    except ValueError as error:
        raise Problem('bad_needs', '%s.' % str(error).capitalize())
    kinds = get('kinds') or ['feature']
    if not (isinstance(kinds, list) and kinds and all(k in KINDS for k in kinds) and len(set(kinds)) == len(kinds)):
        raise Problem('bad_kinds', 'kinds in plugin.json must name one or more of: %s.' % ', '.join(KINDS))
    declared = get('licence', 'license')
    highlights = get('highlights')
    if isinstance(highlights, list):
        highlights = [registry.plain_text(h).strip() if isinstance(h, str) else h for h in highlights]
    if highlights is not None and registry.highlights_problem(highlights):
        raise Problem('bad_highlights', registry.highlights_problem(highlights).capitalize() + '.')
    return dict(id=plugin_id, name=registry.plain_text(get('name') or plugin_id).strip()[:80], version=version, highlights=highlights,
                sentence=sentence.strip()[:200] if isinstance(sentence, str) else None, permissions=permissions,
                requires=get('requires-freevideo', 'requires_freevideo') or '>=' + registry.FIRST_VERSION, based_on=based or None, ported_from=ported, porter=porter,
                example=example, weights_licence=plugin_model_rules.licence(models), api=get('api') or 1, kinds=kinds, licence=declared if isinstance(declared, str) else None,
                workflows=workflow_files(value), skills=plugin_contents.skill_files(value), domains=domains, i18n=registry.directory_words(value.get('i18n'), plugin_id), usage=usage_of(value), icon=get('icon') if registry.icon_path(get('icon')) else None, fonts=fonts, named=plugin_privacy.named_in(value), needs=needs, adds=plugin_adds.of(value), manifest=value)


KINDS = ('feature', 'setting', 'model', 'node')   # plugin_host.KINDS


def workflow_files(value):
    """The files its example workflows name (plugin_workflows), or None when there is none or they are not written as they have to be."""
    rows = value.get('workflows') if isinstance(value, dict) else None
    try:
        named = [name for row in rows for name in (row['file'], *([row['picture']] if 'picture' in row else ()), *(one['file'] for one in row.get('media', {}).values()))]      # one that makes a sound has no picture
    except (KeyError, TypeError, AttributeError):
        return None
    return named if named and all(isinstance(name, str) for name in named) else None


def with_workflow(fields, files):
    """Raises when a plugin with a node is to be published without a workflow people can put on the canvas; files: those that go out."""
    plugin_contents.skills_going(fields, files)
    if 'node' not in (fields['kinds'] or ()):
        return
    if not fields['workflows']:
        raise Problem('bad_workflows', 'A plugin with a node comes with at least one example workflow ("workflows" in plugin.json), which people can put on the canvas and run.')
    gone = [name for name in fields['workflows'] if name not in files]
    if gone:
        raise Problem('bad_workflows', 'Files of its example workflows are not among the plugin files.', files=gone[:8])


def usage_of(value):
    """The manifest's usage (plugin_usage) as the registry lists it, {text, pictures?}, or None when there is none."""
    usage = value.get('usage') if isinstance(value, dict) else None
    if isinstance(usage, dict):   # shown text: no hidden characters
        usage = {k: v for k, v in dict(usage, text=registry.usage_text(usage.get('text'))).items() if k in ('text', 'pictures') and v}
        usage = usage if usage.get('text') else None
    if usage is not None and registry.usage_problem(usage):
        raise Problem('bad_usage', registry.usage_problem(usage).capitalize() + '.')
    return usage


def may_be_listed(licence):
    """Problem when the plugin list takes no plugin under this licence (plugin_licences.listed)."""
    if not plugin_licences.listed(licence):
        raise Problem('licence_not_listed', 'The plugin list takes plugins under licenses such as MIT, BSD and Apache-2.0, and this one is under %s. '
                      'It keeps working on this computer.' % licence)


def plugin_licence(declared, files):
    """The SPDX id of the plugin's own licence: what plugin.json names, else what its LICENSE file is; Problem when
    neither can be told. The caller adds an MIT LICENSE (and so MIT) when the plugin has no licence file at all."""
    if declared:
        found = plugin_licences._metadata_licence(declared)
        if len(found) == 1 and found[0] != 'unknown' and registry.LICENCE.fullmatch(found[0]):
            return found[0]
        raise Problem('unknown_licence', 'Name the licence in plugin.json by its SPDX id, like "licence": "MIT".')
    texts = [data for name, data in sorted(files.items()) if '/' not in name and name.upper().startswith(('LICENSE', 'LICENCE', 'COPYING'))]
    for data in texts:
        spdx = plugin_licences.fingerprint(data.decode('utf-8', 'replace'))
        if spdx != 'unknown':
            return spdx
    raise Problem('unknown_licence', 'FreeVideo cannot tell which licence the LICENSE file is; name it in plugin.json, '
                                     'like "licence": "MIT".')
