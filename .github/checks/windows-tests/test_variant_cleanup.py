"""Retired prepared-variant removal: only owned files, never links, shared data or the model in use."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from freevideo_engine import variant_cleanup as vc

ACTIVE, OLD, OTHER = 'int8_convrot', 'rowwise', 'per_tensor'
REVISIONS = {ACTIVE: 'b' * 40, OLD: 'a' * 40, OTHER: 'c' * 40}
PREFIXES = {ACTIVE: 'int8-convrot/cache', OLD: 'rowwise/cache', OTHER: 'cache'}


def body(name, size):
    seed = hashlib.sha256(name.encode()).digest()
    return (seed * (size // len(seed) + 1))[:size]


def make_catalog():
    variants = {}
    for name, prefix in PREFIXES.items():
        files = []
        for relative, size in ((prefix + '/manifest.json', 300), (prefix + '/root.safetensors', 4096),
                               (prefix + '/blocks/1.safetensors', 2048), (prefix + '/blocks/10.safetensors', 2048),
                               ('config/h3-base/config.json', 120), ('LICENSE', 64), ('bundle.json', 90)):
            data = body(name + relative, size)
            files.append(dict(file=relative, bytes=size, sha256=hashlib.sha256(data).hexdigest()))
        variants[name] = dict(revision=REVISIONS[name], cache_prefix=prefix, files=files)
    return dict(schema_version=1, repo='o/r', revision='d' * 40, format='f', variants=variants)


def install(root, catalog, name):
    folder = vc.variant_folder(root, catalog, name)
    for row in catalog['variants'][name]['files']:
        path = folder / row['file']
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body(name + row['file'], row['bytes']))
        sidecar = path.with_name(path.name + vc.SIDECAR)
        sidecar.write_text(json.dumps(dict(source='modelscope', expected=row['sha256'])), encoding='utf-8')
    return folder


def make_online(catalog, name, folder, key, strength=1.0):
    """An online LoRA folder as lora_online_cache builds it: factors, a manifest, hard links to the model's groups."""
    prefix = PREFIXES[name]
    base = folder / prefix
    online = (base.parent / ('vdn-online-lora-' + key * 24))
    groups = []
    for row in catalog['variants'][name]['files']:
        if row['file'].startswith(prefix + '/') and not row['file'].endswith('manifest.json'):
            relative = row['file'][len(prefix) + 1:]
            (online / relative).parent.mkdir(parents=True, exist_ok=True)
            os.link(folder / row['file'], online / relative)
            groups.append(dict(group=relative, file=relative, bytes=row['bytes']))
    (online / 'lora').mkdir(exist_ok=True)
    (online / 'lora' / '00.safetensors').write_bytes(b'f' * 700)
    groups.append(dict(group='lora/00', file='lora/00.safetensors', bytes=700))
    (online / 'manifest.json').write_text(json.dumps(dict(
        source_id=key * 64, groups=groups, online_lora=dict(version=1, blocks={}),
        lora_identity=dict(source_manifest_sha256='s', implementation_sha256='i', index_sha256='x',
                           names_sha256='n', adapters=[dict(strength=strength)]))), encoding='utf-8')
    return online


def tree(path):
    """Every file below path with its content digest."""
    out = {}
    for current, names, files in os.walk(path, followlinks=False):
        for name in files:
            item = Path(current) / name
            if item.is_symlink():
                out[str(item)] = 'link->' + os.readlink(item)
            else:
                out[str(item)] = hashlib.sha256(item.read_bytes()).hexdigest()
    return out


class VariantCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'FreeVideo-engine'
        (self.root / 'launcher').mkdir(parents=True)
        self.catalog = make_catalog()
        self.active_folder = install(self.root, self.catalog, ACTIVE)
        self.old = install(self.root, self.catalog, OLD)
        self.cache = self.active_folder / PREFIXES[ACTIVE]
        (self.root / 'machine.json').write_text(json.dumps(dict(cache=str(self.cache))), encoding='utf-8')
        self.outside = Path(self.tmp.name) / 'outside'
        self.outside.mkdir()
        (self.outside / 'precious.bin').write_bytes(b'user data')

    def tearDown(self):
        self.tmp.cleanup()

    def row(self, name, relative):
        return next(r for r in self.catalog['variants'][name]['files'] if r['file'] == relative)

    def planned(self, plan):
        return {Path(e['path']) for retired in plan['retired'] for e in retired['files']}

    def test_only_catalog_files_their_metadata_and_stages_are_planned(self):
        old = self.old
        prefix = PREFIXES[OLD]
        root_row = self.row(OLD, prefix + '/root.safetensors')
        (old / prefix / 'root.safetensors.partial').write_bytes(b'x' * 10)
        (old / prefix / 'root.safetensors.partial-1791290838123').write_bytes(b'x' * 11)
        stage = old / vc.STAGES / (root_row['sha256'][:16] + '-modelscope')
        (stage / 'ms-cache' / '.lock').mkdir(parents=True)
        (stage / 'ms-home' / 'credentials').mkdir(parents=True)
        (stage / 'ms-home' / 'credentials' / 'session').write_bytes(b's' * 32)
        (stage / 'rowwise' / 'cache' / 'blocks').mkdir(parents=True)
        decoys = {
            old / 'rowwise' / 'notes.txt': b'mine',
            old / 'rowwise' / 'vdn-online-lora-abc' / 'manifest.json': b'{}',
            old / prefix / 'root.safetensors.partial-abc': b'not ours',
            old / prefix / 'blocks' / 'extra.safetensors': b'unknown block',
            old / vc.STAGES / ('f' * 16 + '-modelscope') / 'session': b'other file stage',
            old / vc.STAGES / (root_row['sha256'][:16] + '-Model Scope') / 'session': b'bad source name',
        }
        for path, data in decoys.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        # A sidecar that names another file's hash is not this file's metadata.
        (old / ('LICENSE' + vc.SIDECAR)).write_text(json.dumps(dict(expected='0' * 64)), encoding='utf-8')
        # A catalog name at the wrong size is not the file this installer placed.
        (old / 'bundle.json').write_bytes(b'z' * 91)
        plan = vc.scan(self.root, self.catalog)
        self.assertEqual(plan['blockers'], [])
        self.assertEqual(plan['active'], ACTIVE)
        planned = self.planned(plan)
        expected = {old / r['file'] for r in self.catalog['variants'][OLD]['files'] if r['file'] != 'bundle.json'}
        expected |= {old / (r['file'] + vc.SIDECAR) for r in self.catalog['variants'][OLD]['files'] if r['file'] != 'LICENSE'}
        expected |= {old / prefix / 'root.safetensors.partial', old / prefix / 'root.safetensors.partial-1791290838123',
                     stage / 'ms-home' / 'credentials' / 'session'}
        self.assertEqual(planned, expected)
        kept = {Path(k['path']) for retired in plan['retired'] for k in retired['kept']}
        for path in decoys:
            self.assertIn(path, kept)
        self.assertIn(old / 'bundle.json', kept)
        self.assertIn(old / ('LICENSE' + vc.SIDECAR), kept)
        self.assertFalse(any(self.active_folder in p.parents for p in planned))

    def test_clean_removes_exactly_the_plan_and_keeps_everything_else(self):
        old = self.old
        user = old / 'rowwise' / 'vdn-online-lora-abc' / 'manifest.json'
        user.parent.mkdir(parents=True)
        user.write_bytes(b'{"lora": 1}')
        stage = old / vc.STAGES / (self.row(OLD, 'LICENSE')['sha256'][:16] + '-huggingface') / 'a' / 'b'
        stage.mkdir(parents=True)
        before_active = tree(self.active_folder)
        before_all = tree(Path(self.tmp.name))
        plan = vc.scan(self.root, self.catalog)
        planned = {str(p) for p in self.planned(plan)}
        receipt = self.root / 'logs' / 'retired-models.json'
        result = vc.clean(plan, self.catalog, receipt=receipt)
        after_all = tree(Path(self.tmp.name))
        removed = set(before_all) - set(after_all)
        self.assertEqual(removed, planned)
        leases = {str(self.root / 'setup.lock'), str(self.root / 'engine.lock'), str(self.root / 'launcher' / 'host-setup.lock')}
        self.assertLessEqual(set(after_all) - set(before_all), leases | {str(receipt)})
        for path in set(after_all) & set(before_all):
            self.assertEqual(after_all[path], before_all[path], path)
        self.assertEqual(tree(self.active_folder), before_active)
        self.assertEqual(result['skipped'], [])
        self.assertEqual(result['removed_files'], len(planned))
        self.assertEqual(result['released_bytes'], plan['bytes'])
        self.assertTrue(user.is_file())
        self.assertFalse((old / PREFIXES[OLD] / 'blocks').exists())
        self.assertFalse((old / vc.STAGES).exists())  # empty SDK work folders are gone
        self.assertTrue(old.is_dir())  # the user's LoRA folder keeps it
        saved = json.loads(receipt.read_text(encoding='utf-8'))
        self.assertEqual({r['path'] for r in saved['removed']}, planned)

    def test_replaced_originals_survive_catalog_and_staging_cleanup(self):
        row = self.row(OLD, PREFIXES[OLD] + '/root.safetensors')
        stage = self.old / vc.STAGES / (row['sha256'][:16] + '-official')
        stage.mkdir(parents=True)
        originals = []
        for folder in (self.old / PREFIXES[OLD], stage):
            for ending in ('', '-2'):
                path = folder / ('root.safetensors.replaced-20261010' + ending)
                path.write_bytes(b'user original')
                originals.append(path)
        plan = vc.scan(self.root, self.catalog)
        self.assertTrue(set(originals).isdisjoint(self.planned(plan)))
        vc.clean(plan, self.catalog, receipt=self.root / 'logs/retired-models.json')
        for path in originals:
            self.assertEqual(path.read_bytes(), b'user original')

    def test_an_entirely_owned_folder_is_removed_and_nothing_else(self):
        plan = vc.scan(self.root, self.catalog)
        vc.clean(plan, self.catalog)
        self.assertFalse(self.old.exists())
        self.assertTrue((self.root / 'prepared').is_dir())
        self.assertTrue(vc.complete(self.root, self.catalog, ACTIVE))
        self.assertTrue((self.outside / 'precious.bin').is_file())

    def test_unknown_or_incomplete_model_in_use_blocks_everything(self):
        cases = []
        (self.root / 'machine.json').write_text(json.dumps(dict(cache=str(self.outside))), encoding='utf-8')
        cases.append('active-variant-unknown')
        plan = vc.scan(self.root, self.catalog)
        self.assertEqual(plan['blockers'], ['active-variant-unknown'])
        self.assertEqual(plan['retired'], [])
        (self.root / 'machine.json').unlink()
        self.assertEqual(vc.scan(self.root, self.catalog)['blockers'], ['active-variant-unknown'])
        (self.root / 'machine.json').write_text(json.dumps(dict(cache=str(self.cache))), encoding='utf-8')
        (self.cache / 'blocks' / '10.safetensors').unlink()
        plan = vc.scan(self.root, self.catalog)
        self.assertEqual(plan['blockers'], ['active-variant-incomplete'])
        with self.assertRaises(ValueError):
            vc.clean(plan, self.catalog)
        self.assertTrue((self.old / PREFIXES[OLD] / 'root.safetensors').is_file())
        # It is not incomplete when that file is read from two others.
        from tests.two_folders import two       # here: the release parity worker imports this file beside an older engine
        name = 'blocks/10.safetensors'
        other, _ = two(self.cache, self.root / 'prepared/other', [name])
        self.assertEqual(vc.scan(self.root, self.catalog)['blockers'], [])
        (other / name).write_bytes(b'')
        self.assertEqual(vc.scan(self.root, self.catalog)['blockers'], ['active-variant-incomplete'])

    def test_switching_back_after_the_scan_refuses_removal(self):
        plan = vc.scan(self.root, self.catalog)
        (self.root / 'machine.json').write_text(json.dumps(dict(cache=str(self.old / PREFIXES[OLD]))), encoding='utf-8')
        with self.assertRaises(ValueError):
            vc.clean(plan, self.catalog)
        self.assertTrue(vc.complete(self.root, self.catalog, OLD))

    def test_replacement_damaged_after_the_scan_refuses_removal(self):
        plan = vc.scan(self.root, self.catalog)
        (self.cache / 'blocks' / '1.safetensors').unlink()
        with self.assertRaises(ValueError):
            vc.clean(plan, self.catalog)
        self.assertTrue(vc.complete(self.root, self.catalog, OLD))

    def test_a_blocked_plan_removes_nothing(self):
        plan = vc.scan(self.root, self.catalog)
        self.assertTrue(plan['retired'][0]['files'])
        plan['blockers'] = ['active-variant-incomplete']
        with self.assertRaises(ValueError):
            vc.clean(plan, self.catalog)
        self.assertTrue(vc.complete(self.root, self.catalog, OLD))

    def test_dot_dot_through_a_real_stage_cannot_escape(self):
        plan = vc.scan(self.root, self.catalog)
        identity = self.row(OLD, 'LICENSE')['sha256'][:16]
        stage = self.old / vc.STAGES / (identity + '-modelscope')
        stage.mkdir(parents=True)
        machine = self.root / 'machine.json'
        escape = Path(str(stage) + '/../../../../machine.json')
        self.assertTrue(escape.exists())
        plan['retired'][0]['files'].insert(0, dict(path=str(escape), kind='stage', bytes=0, stamp=vc.fingerprint(escape)))
        result = vc.clean(plan, self.catalog)
        self.assertTrue(machine.is_file())
        self.assertIn(str(escape), {s['path'] for s in result['skipped']})

    def test_a_file_changed_after_the_scan_is_kept(self):
        plan = vc.scan(self.root, self.catalog)
        target = self.old / PREFIXES[OLD] / 'root.safetensors'
        data = target.read_bytes()
        target.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))  # same size, new content and times
        os.utime(target, ns=(1, 1))
        result = vc.clean(plan, self.catalog)
        self.assertTrue(target.is_file())
        self.assertIn(str(target), {s['path'] for s in result['skipped']})

    def test_a_variant_with_fused_lora_variants_is_kept_whole(self):
        lora = self.old / 'rowwise' / 'vdn-fp8-lora-0123456789abcdef01234567'
        (lora / 'blocks').mkdir(parents=True)
        os.link(self.old / PREFIXES[OLD] / 'blocks' / '1.safetensors', lora / 'blocks' / '1.safetensors')
        before = tree(self.old)
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        self.assertEqual(plan['retired'], [])
        self.assertEqual(plan['kept_variants'][0]['variant'], OLD)
        self.assertEqual(plan['kept_variants'][0]['lora_variants'], [str(lora)])
        vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.old), before)

    def test_files_shared_with_a_lora_variant_are_kept(self):
        source = self.old / PREFIXES[OLD] / 'blocks' / '1.safetensors'
        lora = self.old / 'rowwise' / 'vdn-fp8-lora-123' / 'blocks' / '1.safetensors'
        lora.parent.mkdir(parents=True)
        os.link(source, lora)
        plan = vc.scan(self.root, self.catalog)
        self.assertNotIn(source, self.planned(plan))
        vc.clean(plan, self.catalog)
        self.assertTrue(source.is_file() and lora.is_file())
        self.assertEqual(source.read_bytes(), lora.read_bytes())

    def test_online_lora_folders_on_the_old_model_go_with_it_and_release_it(self):
        online = [make_online(self.catalog, OLD, self.old, key) for key in 'ab']
        factor_bytes = sum(700 + (f / 'manifest.json').stat().st_size for f in online)
        fresh = make_online(self.catalog, ACTIVE, self.active_folder, 'c')
        fresh_before = tree(fresh)
        active_before = tree(self.active_folder)
        for name in ('root.safetensors', 'blocks/1.safetensors'):
            self.assertEqual(os.stat(self.old / PREFIXES[OLD] / name).st_nlink, 3)
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        self.assertEqual(plan['kept_variants'], [])
        planned = self.planned(plan)
        self.assertIn(self.old / PREFIXES[OLD] / 'root.safetensors', planned)
        self.assertTrue(all((folder / 'lora' / '00.safetensors') in planned for folder in online))
        result = vc.clean(plan, self.catalog)
        self.assertEqual(result['skipped'], [])
        self.assertFalse(self.old.exists())
        self.assertEqual(tree(fresh), fresh_before)
        self.assertEqual(tree(self.active_folder), active_before)
        counted = {kind: sum(e['bytes'] for e in plan['retired'][0]['files'] if e['kind'] == kind)
                   for kind in ('online-lora', 'catalog', 'sidecar')}
        self.assertEqual(counted['online-lora'], factor_bytes)
        self.assertEqual(counted['catalog'], sum(row['bytes'] for row in self.catalog['variants'][OLD]['files']))
        self.assertEqual(result['released_bytes'], sum(counted.values()))

    def test_an_online_lora_folder_that_is_not_ours_keeps_the_model_files_it_links(self):
        linked = self.old / PREFIXES[OLD] / 'root.safetensors'
        foreign = self.old / 'rowwise' / ('vdn-online-lora-' + 'd' * 24)
        foreign.mkdir()
        os.link(linked, foreign / 'root.safetensors')
        (foreign / 'notes.txt').write_text('mine', encoding='utf-8')
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        self.assertNotIn(linked, self.planned(plan))
        vc.clean(plan, self.catalog)
        self.assertEqual(linked.read_bytes(), body(OLD + PREFIXES[OLD] + '/root.safetensors', 4096))
        self.assertTrue((foreign / 'notes.txt').is_file())

    def test_a_foreign_file_hardlinked_into_an_owned_online_folder_keeps_its_model_file(self):
        online = make_online(self.catalog, OLD, self.old, 'a')
        extra = online / 'copy.bin'
        os.link(self.old / PREFIXES[OLD] / 'root.safetensors', extra)
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        self.assertNotIn(self.old / PREFIXES[OLD] / 'root.safetensors', self.planned(plan))
        self.assertNotIn(extra, self.planned(plan))
        vc.clean(plan, self.catalog)
        self.assertTrue(extra.is_file() and (self.old / PREFIXES[OLD] / 'root.safetensors').is_file())

    def test_a_changed_online_lora_file_is_kept_and_its_model_file_with_it(self):
        online = make_online(self.catalog, OLD, self.old, 'a')
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        factors = online / 'lora' / '00.safetensors'
        factors.write_bytes(b'g' * 900)
        result = vc.clean(plan, self.catalog)
        self.assertIn(str(factors), [row['path'] for row in result['skipped']])
        self.assertTrue(factors.is_file())

    @unittest.skipIf(os.name == 'nt' or os.geteuid() == 0, 'needs a directory the process cannot write')
    def test_a_folder_with_a_file_that_stays_keeps_its_manifest(self):
        online = make_online(self.catalog, OLD, self.old, 'a')
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        os.chmod(online / 'lora', 0o500)
        try:
            result = vc.clean(plan, self.catalog)
        finally:
            os.chmod(online / 'lora', 0o700)
        self.assertTrue((online / 'manifest.json').is_file())
        self.assertIn(str(online / 'manifest.json'), [row['path'] for row in result['skipped']])

    def test_a_tampered_plan_cannot_name_other_files_below_an_online_folder(self):
        online = make_online(self.catalog, OLD, self.old, 'a')
        (online / 'keep.txt').write_text('mine', encoding='utf-8')
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        retired = plan['retired'][0]
        retired['files'].append(dict(path=str(online / 'keep.txt'), kind='online-lora', bytes=4,
                                     stamp=vc.fingerprint(online / 'keep.txt')))
        retired['files'].append(dict(path=str(self.old / 'rowwise' / 'cache-other.bin'), kind='online-lora', bytes=1, stamp=None))
        result = vc.clean(plan, self.catalog)
        self.assertTrue((online / 'keep.txt').is_file())
        self.assertIn(str(online / 'keep.txt'), [row['path'] for row in result['skipped']])

    @unittest.skipIf(os.name == 'nt', 'POSIX symbolic links; Windows junctions are checked on the test machine')
    def test_links_are_never_followed(self):
        prefix = PREFIXES[OLD]
        # A catalog file replaced by a link to the user's data.
        target = self.old / prefix / 'blocks' / '10.safetensors'
        target.unlink()
        (self.outside / '10.safetensors').write_bytes(body(OLD + prefix + '/blocks/10.safetensors', 2048))
        target.symlink_to(self.outside / '10.safetensors')
        # A staging folder that contains a link to the user's data.
        stage = self.old / vc.STAGES / (self.row(OLD, 'LICENSE')['sha256'][:16] + '-modelscope')
        stage.mkdir(parents=True)
        (stage / 'escape').symlink_to(self.outside, target_is_directory=True)
        before = tree(self.outside)
        plan = vc.scan(self.root, self.catalog)
        planned = self.planned(plan)
        self.assertNotIn(target, planned)
        self.assertFalse(any(stage in p.parents for p in planned))
        vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.outside), before)
        self.assertTrue(target.is_symlink())

    @unittest.skipIf(os.name == 'nt', 'POSIX symbolic links; Windows junctions are checked on the test machine')
    def test_a_walk_that_enters_links_still_plans_nothing_behind_them(self):
        # Windows Python 3.12 os.walk descends into junctions; model that here.
        from unittest import mock
        real_walk = os.walk
        stage = self.old / vc.STAGES / (self.row(OLD, 'LICENSE')['sha256'][:16] + '-modelscope')
        stage.mkdir(parents=True)
        (stage / 'junction').symlink_to(self.outside, target_is_directory=True)
        before = tree(self.outside)
        with mock.patch.object(vc.os, 'walk', lambda top, followlinks=False: real_walk(top, followlinks=True)):
            plan = vc.scan(self.root, self.catalog)
            self.assertFalse(any(self.outside in Path(os.path.realpath(p)).parents or stage in p.parents
                                 for p in self.planned(plan)))
            vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.outside), before)

    @unittest.skipIf(os.name == 'nt', 'POSIX symbolic links; Windows junctions are checked on the test machine')
    def test_redirected_folders_plan_nothing_below_them(self):
        prefix = PREFIXES[OLD]
        blocks = self.old / prefix / 'blocks'
        moved = self.outside / 'blocks'
        blocks.rename(moved)
        blocks.symlink_to(moved, target_is_directory=True)
        before = tree(self.outside)
        plan = vc.scan(self.root, self.catalog)
        self.assertFalse(any(blocks in p.parents for p in self.planned(plan)))
        vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.outside), before)
        # The whole variant folder behind a link: nothing at all.
        whole = self.outside / 'variant'
        self.old.rename(whole)
        self.old.symlink_to(whole, target_is_directory=True)
        before = tree(self.outside)
        plan = vc.scan(self.root, self.catalog)
        self.assertEqual(self.planned(plan), set())
        vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.outside), before)
        # The prepared folder itself behind a link: blocked.
        prepared = self.root / 'prepared'
        moved_prepared = self.outside / 'prepared'
        prepared.rename(moved_prepared)
        prepared.symlink_to(moved_prepared, target_is_directory=True)
        plan = vc.scan(self.root, self.catalog)
        self.assertEqual(plan['blockers'], ['prepared-folder-redirected'])

    def test_a_tampered_plan_cannot_widen_removal(self):
        plan = vc.scan(self.root, self.catalog)
        retired = plan['retired'][0]
        machine = self.root / 'machine.json'
        precious = self.outside / 'precious.bin'
        sneaky = [dict(path=str(machine), kind='catalog'), dict(path=str(precious), kind='partial'),
                  dict(path=str(self.old / vc.STAGES / ('0' * 16 + '-x') / '..' / '..' / '..' / 'machine.json'), kind='stage'),
                  dict(path=str(self.cache / 'root.safetensors'), kind='catalog'),
                  dict(path=str(self.cache / 'blocks' / '1.safetensors'), kind='adaln'),
                  dict(path=str(self.old / 'rowwise' / 'notes.txt'), kind='adaln'),
                  dict(path=str(self.old / PREFIXES[OLD] / 'user-notes.txt'), kind='adaln'),
                  dict(path=str(self.old / 'rowwise' / 'notes.txt'), kind='sidecar')]
        (self.old / 'rowwise' / 'notes.txt').write_bytes(b'mine')
        (self.old / PREFIXES[OLD] / 'user-notes.txt').write_bytes(b'mine too')
        for entry in sneaky:
            path = Path(entry['path'])
            entry.update(bytes=0, stamp=vc.fingerprint(path) if path.exists() else None)
        retired['files'] = sneaky + retired['files']
        result = vc.clean(plan, self.catalog)
        self.assertTrue(machine.is_file() and precious.is_file() and (self.old / 'rowwise' / 'notes.txt').is_file())
        self.assertTrue((self.old / PREFIXES[OLD] / 'user-notes.txt').is_file())
        self.assertTrue(vc.complete(self.root, self.catalog, ACTIVE))
        self.assertGreaterEqual(len(result['skipped']), len(sneaky))
        # A plan that names the model in use as retired removes nothing at all.
        renamed = vc.scan(self.root, self.catalog)
        self.assertEqual(len(renamed['retired']), 1)  # the folder stays for the kept notes.txt
        renamed['retired'][0]['variant'] = ACTIVE
        with self.assertRaises(ValueError):
            vc.clean(renamed, self.catalog)
        self.assertTrue(vc.complete(self.root, self.catalog, ACTIVE))

    def test_removal_waits_for_generation_to_release_the_engine_lease(self):
        plan = vc.scan(self.root, self.catalog)
        holder = subprocess.Popen([sys.executable, '-c', (
            'import sys, time\n'
            'from freevideo_engine.locking import runtime_lock\n'
            'with runtime_lock(sys.argv[1], inherit=False):\n'
            '    print("held", flush=True)\n'
            '    time.sleep(30)\n'), str(self.root / 'engine.lock')],
            stdout=subprocess.PIPE, text=True, cwd=str(Path(__file__).resolve().parents[1]))
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'held')
            with self.assertRaises(BlockingIOError):
                vc.clean(plan, self.catalog)
            self.assertTrue(vc.complete(self.root, self.catalog, OLD))
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()

    def test_folders_match_the_installer_for_the_shipped_catalog(self):
        from freevideo_engine import prepared_model
        from tests import listed
        for repo in ('', listed.ADDRESS):       # the models installed beside the own are in the catalog once they can be downloaded
            with self.subTest(repo), listed.at(repo) as spec:
                self.assertEqual(len(prepared_model.catalog()['variants']), 3 + len(spec['models']) * bool(repo))
                self.folders_match(prepared_model.catalog())

    def folders_match(self, catalog):
        from freevideo_engine import prepared_model
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name, variant in catalog['variants'].items():
                # A model beside the installation's own is no scale of its own: it is asked for by its name.
                selected = prepared_model.select((8, 9), root, **(dict(scale_granularity='int8_convrot', variant=name) if variant.get('beside') else dict(scale_granularity=name)))
                self.assertEqual(vc.variant_folder(root, catalog, name), Path(selected['directory']))
                self.assertEqual(vc.variant_folder(root, catalog, name) / catalog['variants'][name]['cache_prefix'],
                                 Path(selected['cache']))
            folders = {vc.variant_folder(root, catalog, name) for name in catalog['variants']}
            self.assertEqual(len(folders), len(catalog['variants']))  # no two variants share a folder

    def test_a_model_installed_beside_is_never_left_over(self):
        """Moving to INT8 releases the FP8 model alone, and a set made with the other model keeps every file of it."""
        name = 'second'
        PREFIXES[name], REVISIONS[name] = 'base/cache', 'e' * 40
        self.addCleanup(REVISIONS.pop, name)
        self.addCleanup(PREFIXES.pop, name)
        self.catalog = make_catalog()
        self.catalog['variants'][name].update(beside=True, folder='second-base-0123456789abcdef')
        folder = install(self.root, self.catalog, name)
        self.assertEqual(folder, self.root / 'prepared' / 'second-base-0123456789abcdef')
        kept = tree(folder)
        for expected in (None, ACTIVE):
            self.assertEqual([row['variant'] for row in vc.scan(self.root, self.catalog, expect_active=expected)['retired']], [OLD])
        vc.clean(vc.scan(self.root, self.catalog), self.catalog)
        self.assertEqual((tree(folder), vc.complete(self.root, self.catalog, ACTIVE), self.old.exists()), (kept, True, False))
        # Nor is anything where it is the installation's own, whatever else is there.
        old = install(self.root, self.catalog, OLD)
        (self.root / 'machine.json').write_text(json.dumps(dict(cache=str(folder / PREFIXES[name]))), encoding='utf-8')
        plan = vc.scan(self.root, self.catalog)
        self.assertEqual((plan['active'], plan['retired'], plan['blockers'], old.is_dir()), (name, [], [], True))

    def test_generated_adaln_tables_go_only_when_bound_to_their_identity(self):
        from freevideo_engine.adaln_assets import FORMAT, directory
        cache = self.old / PREFIXES[OLD]
        def table(base, identity, files):
            folder = base / directory(identity)
            folder.mkdir()
            (folder / 'identity.json').write_text(json.dumps(identity), encoding='utf-8')
            for name, data in files.items():
                (folder / name).write_bytes(data)
            return folder
        good = table(cache, dict(format=FORMAT, weights='w1', timesteps=[[0.1]]), {'00.safetensors': b't' * 64, '00.json': b'{}'})
        extra = table(cache, dict(format=FORMAT, weights='w2', timesteps=[[0.2]]), {'00.safetensors': b't', 'notes.txt': b'mine'})
        shared = table(cache, dict(format=FORMAT, weights='w3', timesteps=[[0.3]]), {'00.safetensors': b't'})
        os.link(shared / '00.safetensors', self.old / 'rowwise' / 'shared-table.safetensors')
        forged = cache / ('adaln-tables-v2-' + '0' * 24)
        forged.mkdir()
        (forged / 'identity.json').write_text(json.dumps(dict(format=FORMAT, weights='w4')), encoding='utf-8')
        other = table(cache, dict(format='other-format', weights='w5'), {'00.json': b'{}'})
        nested = table(self.old / 'rowwise', dict(format=FORMAT, weights='w7', timesteps=[[0.7]]), {'00.json': b'{}'})
        in_use = table(self.cache, dict(format=FORMAT, weights='w6', timesteps=[[0.6]]), {'00.json': b'{}'})
        keep = [extra, shared, forged, other, nested, in_use]
        before = {str(k): tree(k) for k in keep}
        plan = vc.scan(self.root, self.catalog)
        tables = {p for p in self.planned(plan) if 'adaln-tables' in str(p)}
        self.assertEqual(tables, {good / 'identity.json', good / '00.safetensors', good / '00.json'})
        vc.clean(plan, self.catalog)
        self.assertFalse(good.exists())
        for folder in keep:
            self.assertEqual(tree(folder), before[str(folder)], folder)

    def test_cleanup_for_a_switch_that_did_not_happen_plans_nothing(self):
        plan = vc.scan(self.root, self.catalog, expect_active=OLD)
        self.assertEqual(plan['blockers'], ['unexpected-active-variant'])
        self.assertEqual(plan['retired'], [])
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        self.assertEqual(plan['blockers'], [])
        plan['expect_active'] = OLD
        with self.assertRaises(ValueError):
            vc.clean(plan, self.catalog)
        self.assertTrue(vc.complete(self.root, self.catalog, OLD))

    def test_scan_changes_nothing(self):
        before = tree(Path(self.tmp.name))
        vc.scan(self.root, self.catalog)
        self.assertEqual(tree(Path(self.tmp.name)), before)


if __name__ == '__main__':
    unittest.main()
