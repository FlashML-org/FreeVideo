"""NTFS behaviour of retired-variant removal: junctions, hard links, read-only and open files."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from freevideo_engine import variant_cleanup as vc
from tests.test_variant_cleanup import ACTIVE, OLD, PREFIXES, body, install, make_catalog, make_online, tree


def junction(link, target):
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)], check=True, capture_output=True)


@unittest.skipUnless(os.name == 'nt', 'NTFS junctions and sharing modes')
class WindowsVariantCleanupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.root = base / 'FreeVideo-engine'
        (self.root / 'launcher').mkdir(parents=True)
        self.catalog = make_catalog()
        self.active_folder = install(self.root, self.catalog, ACTIVE)
        self.old = install(self.root, self.catalog, OLD)
        self.cache = self.active_folder / PREFIXES[ACTIVE]
        (self.root / 'machine.json').write_text(json.dumps(dict(cache=str(self.cache))), encoding='utf-8')
        self.outside = base / 'outside'
        self.outside.mkdir()
        (self.outside / 'precious.bin').write_bytes(b'user data')

    def tearDown(self):
        # Remove junctions first so cleanup never walks through them.
        for current, names, files in os.walk(self.tmp.name, topdown=True):
            for name in list(names):
                path = Path(current) / name
                if vc.redirected(path.lstat()):
                    os.rmdir(path)
                    names.remove(name)
        self.tmp.cleanup()

    def planned(self, plan):
        return {Path(e['path']) for retired in plan['retired'] for e in retired['files']}

    def test_online_lora_hard_links_are_counted_and_the_old_model_is_released(self):
        model = self.old / PREFIXES[OLD] / 'root.safetensors'
        online = [make_online(self.catalog, OLD, self.old, key) for key in 'ab']
        self.assertEqual(os.stat(model).st_nlink, 3)
        fresh = make_online(self.catalog, ACTIVE, self.active_folder, 'c')
        fresh_before = tree(fresh)
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        self.assertIn(model, self.planned(plan))
        result = vc.clean(plan, self.catalog)
        self.assertEqual(result['skipped'], [])
        self.assertFalse(self.old.exists())
        self.assertEqual(tree(fresh), fresh_before)

    def test_a_link_from_a_folder_that_is_not_ours_keeps_the_model_file_on_ntfs(self):
        model = self.old / PREFIXES[OLD] / 'root.safetensors'
        foreign = self.old / 'rowwise' / ('vdn-online-lora-' + 'd' * 24)
        foreign.mkdir()
        os.link(model, foreign / 'root.safetensors')
        plan = vc.scan(self.root, self.catalog, expect_active=ACTIVE)
        self.assertNotIn(model, self.planned(plan))
        vc.clean(plan, self.catalog)
        self.assertTrue(model.is_file() and (foreign / 'root.safetensors').is_file())

    def test_junction_below_the_variant_is_never_entered(self):
        blocks = self.old / PREFIXES[OLD] / 'blocks'
        moved = self.outside / 'blocks'
        blocks.rename(moved)
        junction(blocks, moved)
        before = tree(self.outside)
        plan = vc.scan(self.root, self.catalog)
        self.assertFalse(any(str(p).startswith(str(blocks)) for p in self.planned(plan)))
        vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.outside), before)

    def test_junction_inside_a_stage_skips_that_stage(self):
        row = next(r for r in self.catalog['variants'][OLD]['files'] if r['file'] == 'LICENSE')
        stage = self.old / vc.STAGES / (row['sha256'][:16] + '-modelscope')
        stage.mkdir(parents=True)
        (stage / 'session').write_bytes(b's')
        junction(stage / 'escape', self.outside)
        before = tree(self.outside)
        plan = vc.scan(self.root, self.catalog)
        self.assertFalse(any(str(p).startswith(str(stage)) for p in self.planned(plan)))
        vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.outside), before)
        self.assertTrue((stage / 'session').is_file())

    def test_junctioned_variant_or_prepared_folder_removes_nothing(self):
        moved = self.outside / 'variant'
        self.old.rename(moved)
        junction(self.old, moved)
        before = tree(self.outside)
        plan = vc.scan(self.root, self.catalog)
        self.assertEqual(self.planned(plan), set())
        vc.clean(plan, self.catalog)
        self.assertEqual(tree(self.outside), before)
        prepared = self.root / 'prepared'
        os.rmdir(self.old)
        moved_prepared = self.outside / 'prepared'
        prepared.rename(moved_prepared)
        junction(prepared, moved_prepared)
        self.assertEqual(vc.scan(self.root, self.catalog)['blockers'], ['prepared-folder-redirected'])

    def test_hard_links_read_only_and_open_files_are_kept(self):
        prefix = PREFIXES[OLD]
        shared = self.old / prefix / 'blocks' / '1.safetensors'
        os.link(shared, self.old / 'rowwise' / 'lora-copy.safetensors')
        readonly = self.old / prefix / 'blocks' / '10.safetensors'
        os.chmod(readonly, 0o444)
        busy = self.old / prefix / 'root.safetensors'
        holder = subprocess.Popen([sys.executable, '-c', 'import sys,time\nf=open(sys.argv[1],"rb")\nprint("open",flush=True)\ntime.sleep(60)', str(busy)],
                                  stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), 'open')
            plan = vc.scan(self.root, self.catalog)
            self.assertNotIn(shared, self.planned(plan))
            result = vc.clean(plan, self.catalog)
            skipped = {s['path'] for s in result['skipped']}
            self.assertIn(str(busy), skipped)
            self.assertIn(str(readonly), skipped)
            self.assertTrue(shared.is_file() and readonly.is_file() and busy.is_file())
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
            os.chmod(readonly, 0o666)
        self.assertTrue(vc.complete(self.root, self.catalog, ACTIVE))

    def test_case_variants_of_planned_names_are_the_same_file(self):
        plan = vc.scan(self.root, self.catalog)
        entry = next(e for e in plan['retired'][0]['files'] if e['path'].endswith('root.safetensors'))
        entry['path'] = entry['path'].replace('root.safetensors', 'ROOT.safetensors')
        result = vc.clean(plan, self.catalog)
        self.assertIn(entry['path'], {s['path'] for s in result['skipped']})
        self.assertTrue((self.old / PREFIXES[OLD] / 'root.safetensors').is_file())


if __name__ == '__main__':
    unittest.main()
