"""The packages of beside_models.json on the acceleration page: chosen, downloaded, and named in the request that uses them."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from freevideo_engine import accel_code, accel_file, accel_known, accel_link, accel_page, accel_sets, accel_use, beside_install, chosen_model, generation, level_choices, levels, lora_check, lora_repo, method_tables, model_downloader, model_store, sampling_assets
from freevideo_engine.accel_bench import Bench
from freevideo_engine.fast_pack import PackError
from freevideo_engine.model_providers import Beside
from freevideo_engine.schemes import read
from tests import accel_files

FILES = {'base': {'cache/manifest.json': b'{}', 'cache/blocks/00.safetensors': b'weights 0'}, 'turbo-8step': {'change.safetensors': b'one'},
         'pika-8step': {'change.safetensors': b'other'}, 'sparse-attention': {'sparse.json': b'{"path": "selector.safetensors"}', 'selector.safetensors': b's'}}
ABOUT = {'base': {}, 'turbo-8step': dict(lora=dict(change='change.safetensors', shifts=[6, 3])),
         'pika-8step': dict(lora=dict(change='change.safetensors', shifts=[6, 3])),
         'sparse-attention': dict(sparse=dict(settings='sparse.json', frames=[216, 264]))}
CARD = {'vendor': 'nvidia', 'arch': 'ada', 'installed': 'int8', 'kernels': ['torch-flash', 'sage2', 'cudnn']}
MODEL, TURBO, PIKA, DMAD, SPARSE = 'model/h3', 'sampler/h3-turbo', 'sampler/h3-pika', 'sampler/h3-dmad-8', 'attention/h3-sparse'


def published():
    rows = lambda files: [dict(file=name, bytes=len(data), sha256=hashlib.sha256(data).hexdigest()) for name, data in files.items()]
    return dict(repo='owner/name', revision='a' * 40, modelscope=None, default=None, models=dict(h3=dict(cache='cache', packages={
        name: dict(ABOUT[name], folder=name, files=rows(files)) for name, files in FILES.items()})))


class Installation(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {accel_use.SWITCH: '1'}))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root, self.fetched, self.fails = Path(folder.name), [], None
        (self.root / 'machine.json').write_text(json.dumps(dict(root=str(self.root), cache=str(self.root / 'own'), device_backend='cuda')))
        self.spec = published()
        self.enterContext(mock.patch.object(beside_install, 'catalog', lambda: self.spec))
        self.enterContext(mock.patch.object(read, 'packages', lambda: self.spec))
        self.enterContext(mock.patch.object(beside_install, 'AT_ONCE', (1, 1)))
        self.enterContext(mock.patch('freevideo_engine.sparse_attention.requested', lambda value: value))
        self.provider = Beside(self.root, fetch_file=self.fetch)
        self.store = model_store.Store(self.root, [self.provider])
        self.data = read.load()
        self.page = accel_page.Page(self.root, self.data, self.store)
        self.page.fact(dict(machine=CARD))

    def fetch(self, root, row, path, check, progress):
        check()
        if self.fails:
            raise self.fails
        folder, name = row['file'].split('/', 1)
        self.fetched.append(row['file'])
        Path(path).write_bytes(FILES[folder][name])
        progress(row['bytes'])

    def rows(self):
        return {row['id']: row for row in self.store.table()['models']}

    def download(self):
        while (row := self.store.claim()) is not None:
            model_downloader.run_one(self.store, row)

    def choose(self, *pieces):
        self.assertTrue(self.page.act('put', 'model', MODEL))
        for slot, identity in pieces:
            self.assertTrue(self.page.act('put', slot, identity), identity)
        self.assertTrue(self.page.use())
        self.download()
        self.page.poll()

    def stamped(self, **inputs):
        """What a video of the level on the page is made with, as Create, a card, the assistant and a program ask for one."""
        prompt = {'1': dict(class_type='FreeVideoGenerate', inputs=inputs)}
        with mock.patch.object(accel_use, 'machine', lambda root, wait=None: CARD), \
                mock.patch('freevideo_engine.model_providers.default_providers', lambda base, root: [self.provider]), \
                mock.patch('freevideo_engine.comfy_bridge.engine_model_root', return_value=self.root):
            said = levels.numbers(self.root, 'light')
            if said:
                inputs.update({generation.REQUESTED_LEVEL_KEY: accel_use.LEVEL, generation.SET_KEY: said['at']})
            accel_use.stamp(prompt, '1', lambda: self.root)
        model, lora = generation.chosen_model(prompt, '1')
        return '/'.join([model, lora, *([] if generation.chosen_sparse(prompt, '1') is False else ['sparse-attention'])]) if model else ''

    def there(self, name):
        """Whether all that stamped() may say is on this computer."""
        model, lora, *sparse = name.split('/')
        machine = accel_use._record(self.root)
        return accel_use.there(self.root, model, lora) and (not sparse or chosen_model.sparse(machine, model) is not None)


class Packages(Installation):
    def test_nothing_of_it_is_offered_before_it_is_published(self):
        self.spec['repo'] = ''
        data = read.load()
        self.assertEqual({data['pieces'][identity].get('state') for identity in (MODEL, TURBO, PIKA, SPARSE)}, {'planned'})
        self.assertEqual((self.provider.rows(), [row['id'] for row in Bench(data, CARD).options('model')]), ([], ['model/vdn']))

    def test_chosen_downloaded_and_named_in_the_next_request(self):
        self.assertEqual(self.stamped(base_steps=8), '')
        self.choose()
        self.assertEqual(sorted(self.fetched), ['base/cache/blocks/00.safetensors', 'base/cache/manifest.json', 'turbo-8step/change.safetensors'])
        self.assertEqual(self.stamped(base_steps=8, two_pass=True, refine_steps=3), 'h3/turbo-8step')
        machine, arguments = chosen_model.choose(json.loads((self.root / 'machine.json').read_text()), 'h3', 'turbo-8step')
        self.assertEqual(Path(arguments[1]), Path(machine['cache']))
        self.assertEqual(Path(arguments[3]).read_bytes(), b'one')

    def test_the_second_pass_a_package_names_goes_from_the_page_to_the_request(self):
        self.spec['models']['h3']['packages']['pika-8step']['lora'] = dict(change='change.safetensors', shifts=[6, 3], refine_steps=1)
        self.data['pieces'][PIKA] = piece = copy.deepcopy(self.data['pieces'][PIKA])
        piece['params']['refine_steps'].update(min=1, default=1)
        self.page = accel_page.Page(self.root, self.data, self.store)
        self.page.fact(dict(machine=CARD))
        load = read.load
        with mock.patch.object(read, 'load', lambda **of: load(**of) if of else self.data):
            self.choose(('sampler', PIKA))
            accel_files.in_use(self.page.sets, self.page.bench.using)       # as an earlier version kept it
            with mock.patch.object(accel_use, 'machine', lambda root, wait=None: CARD):
                use = accel_use.model_in_use(self.root)
                self.assertEqual((use['request']['model_lora'], use['request']['base_steps'], use['request']['refine_steps'], use['second']), ('pika-8step', 8, 1, 1))
            for count in (1, 3):            # the set's, and one the person chose
                self.assertEqual(self.stamped(base_steps=8, two_pass=True, refine_steps=count), 'h3/pika-8step')

    def test_the_original_set_has_no_acceleration(self):
        original = lambda: next(row for row in self.page.bench.sets() if row['id'] == 'original')
        self.assertTrue(original()['can'])
        self.assertTrue(self.page.bench.wear(self.page.bench.ready_made('original')))
        self.assertEqual({row['id'] for row in self.page.bench.stack}, {MODEL, 'precision/h3-int8', 'sampler/h3-plain', 'attention/torch-flash'})
        self.assertEqual((original()['current'], self.page.view()['state']), (True, 'original'))
        self.assertTrue(self.page.use())
        self.download()
        self.page.poll()
        self.assertEqual({file.split('/')[0] for file in self.fetched}, {'base'})               # no LoRA is even fetched
        said = accel_use.request(self.root, self.data, CARD, dict(at='', stack=self.page.bench.using))
        self.assertEqual({key: said[key] for key in ('two_pass', 'base_steps', 'step_cache', 'fast_mode', 'model', 'model_lora', 'model_sparse')},
                         dict(two_pass=False, base_steps=20, step_cache='none', fast_mode='none', model='h3', model_lora='', model_sparse=False))
        one = dict(two_pass=False, base_steps=20, refine_steps=3, step_cache='none', upscale_factor='2')
        self.assertEqual(self.stamped(**one), 'h3/')
        _, arguments = chosen_model.choose(json.loads((self.root / 'machine.json').read_text()), 'h3', '')
        self.assertEqual((arguments[0], len(arguments)), ('--cache', 2))
        for other in (dict(one, two_pass=True, base_steps=8), dict(one, step_cache='easycache-av'), dict(one, base_steps=16)):
            self.assertEqual(self.stamped(**other), '', other)          # those steps are not this model's
        # With the acceleration it is another set.
        self.page.act('put', 'sampler', TURBO)
        self.assertEqual((original()['current'], self.page.view()['state'], self.page.view()['picture']), (False, 'untested', 'changes'))

    def test_the_original_set_of_an_earlier_version_is_a_level_with_its_name(self):
        original = Bench(self.data, CARD).ready_made('original')
        opened = lambda: accel_page.Page(self.root, self.data, self.store, words=lambda english, chinese, **more: chinese.format(**more))
        accel_files.in_use(self.page.sets, original)
        page = opened()
        self.assertEqual([row['name'] for row in page.view()['sets'] if row['own']], ['原版'])
        self.assertTrue(page.bench.alike(page.bench.stack, original))
        accel_files.in_use(self.page.sets, original + [dict(slot='attention_view', id=SPARSE, by='person')])
        self.assertEqual([row['name'] for row in opened().view()['sets'] if row['own']], ['原版', '我的 2'])

    def test_the_original_set_cannot_be_chosen_before_its_model_is_published(self):
        self.spec['repo'] = ''
        row = next(row for row in Bench(read.load(), CARD).sets() if row['id'] == 'original')
        self.assertEqual((row['can'], row['why']), (False, 'planned'))

    def test_it_is_used_once_it_is_here_with_the_page_closed(self):
        self.assertTrue(self.page.act('put', 'model', MODEL))
        self.assertTrue(self.page.use())
        self.assertEqual(self.stamped(base_steps=8), '')
        self.download()
        self.assertEqual(self.stamped(base_steps=8), 'h3/turbo-8step')              # nobody opened the page
        self.assertNotIn('waiting', self.page.sets.read())
        self.page.poll()                                                # it sees it when it is opened again
        self.assertEqual(self.page.view()['apply']['state'], 'same')
        # What was chosen since is not replaced by what the level waited for before.
        old = dict(stack=self.page.bench.stack, rows=['beside-h3-base'], ours=[])
        self.page.restore_level('light')
        self.page.levels.arrived('light', old)
        self.assertNotIn('levels', self.page.sets.read())

    def test_what_came_and_cannot_be_kept_leaves_the_level_as_it_is(self):
        self.choose()
        self.page.act('put', 'sampler', PIKA)
        self.assertTrue(self.page.use())
        self.download()
        with mock.patch.object(levels.Levels, 'arrived', side_effect=OSError('full')):
            self.assertEqual(self.stamped(base_steps=8), 'h3/turbo-8step')
        self.assertEqual(self.stamped(base_steps=8), 'h3/pika-8step')               # the next video, once it can be written

    def test_a_set_that_is_not_made_for_references_says_so_and_is_used_for_them(self):
        said = lambda rows: {row['id']: row['references'] for row in rows if 'references' in row}
        for identity, lora, word in ((PIKA, 'pika-8step', {'references': False}), (TURBO, 'turbo-8step', {})):
            with self.subTest(identity):
                self.choose(('sampler', identity))
                self.assertEqual(said(self.page.view()['layers']), {PIKA: False} if word else {})
                with mock.patch.object(accel_use, 'machine', lambda root, wait=None: CARD):
                    rows = {row['id']: row for row in levels.here(self.root).listing()['levels']}
                self.assertEqual({name: value for name, value in rows['light'].items() if name == 'references'}, word)
                self.assertNotIn('references', rows['medium'])
                for row in (dict(file='a.png', role='reference'), dict(file='a.mp4', role='reference'), dict(file='a.wav', role='reference', use='original')):
                    inputs = {'base_steps': 8, 'refine_steps': 3, 'two_pass': True, 'media': ['2', 0], generation.REQUESTED_LEVEL_KEY: accel_use.LEVEL, generation.SET_KEY: rows['light']['at']}
                    graph = {'1': dict(class_type='FreeVideoGenerate', inputs=inputs), '2': dict(class_type='FreeVideoMedia', inputs=dict(assets=json.dumps([row])))}
                    with mock.patch.object(accel_use, 'machine', lambda root, wait=None: CARD):
                        accel_use.stamp(graph, '1', lambda: self.root)
                    self.assertEqual((inputs.get('freevideo_model'), inputs.get('freevideo_model_lora')), ('h3', lora))
        options = said(self.page.options('sampler'))
        self.assertEqual((options.get(PIKA), TURBO in options, options.get(DMAD), 'sampler/h3-lightx2v-8' in options), (False, False, False, False))

    def test_the_page_sees_that_a_video_took_the_set_into_use_first(self):
        self.choose()
        self.store.act('beside-h3-turbo-8step', 'delete')
        self.assertEqual(self.page.view()['apply']['state'], 'download')
        self.assertTrue(self.page.use())
        self.page.poll()
        self.download()
        self.page.levels.arrived('light', self.page.sets.read()['waiting']['light'])    # as a request does
        self.assertTrue(self.page.poll())
        self.assertEqual(self.page.view()['apply']['state'], 'same')

    def test_the_files_of_the_set_in_use_are_fetched_again_from_create(self):
        woken = []
        again = lambda: accel_use.again(self.root, self.store, lambda: woken.append(1))
        self.assertEqual((again(), woken), (0, []))             # no set
        self.choose()
        accel_files.in_use(self.page.sets, self.page.bench.using)       # as an earlier version kept it
        at = self.page.sets.read()['using']['at']
        self.assertEqual((again(), woken), (0, []))             # all of it is here
        self.store.act('beside-h3-turbo-8step', 'delete')
        self.fetched.clear()
        self.assertEqual((again(), again(), woken), (2, 2, [1, 1]))     # it and what it stood on; pressed twice is one download
        self.download()
        self.assertEqual((sorted(self.fetched), self.stamped(base_steps=8)), (['base/cache/blocks/00.safetensors', 'base/cache/manifest.json', 'turbo-8step/change.safetensors'], 'h3/turbo-8step'))
        self.assertEqual(self.page.sets.read()['using']['at'], at)

    def test_what_is_gone_is_told_by_whether_it_can_be_downloaded(self):
        sparse = 'beside-h3-sparse-attention'
        gone = lambda: accel_use.gone(self.root, self.store)
        self.assertEqual(gone(), dict(download=[], local=[]))           # no set
        self.choose(('attention_view', SPARSE))
        accel_files.in_use(self.page.sets, self.page.bench.using)       # as an earlier version kept it
        self.assertEqual(gone(), dict(download=[], local=[]))
        mine, stack = 'user/' + 'a' * 12, self.page.sets.read()['using']['stack']
        file = self.root / 'mine.safetensors'
        file.write_bytes(b'mine')
        self.page.sets.add(dict(piece=dict(id=mine, source=dict(file=file.name, bytes=4, sha256='a' * 64)), file=file.name, folder=str(self.root)))
        self.assertEqual(gone(), dict(download=[], local=[]))
        accel_files.in_use(self.page.sets, [entry for entry in stack if entry['slot'] != 'sampler'] + [dict(slot='sampler', id=mine, by='person')])
        self.assertEqual(gone(), dict(download=[], local=[]))
        with mock.patch('freevideo_engine.accel_link.loras', side_effect=FileNotFoundError):
            file.unlink()
            self.assertEqual(gone(), dict(download=[], local=[mine]))
            self.assertEqual(accel_use.again(self.root, self.store, lambda: None), 0)               # nothing to download it from
            self.store.act(sparse, 'delete')
            self.assertEqual(gone(), dict(download=[sparse], local=[mine]))
        accel_files.in_use(self.page.sets, stack)
        self.assertEqual(gone(), dict(download=[sparse], local=[]))                       # only of the set in use

    def test_a_record_that_cannot_be_read_now_is_no_missing_file(self):
        self.choose()
        real = Path.read_bytes
        with mock.patch.object(Path, 'read_bytes', lambda path: (_ for _ in ()).throw(PermissionError()) if path.name == 'machine.json' else real(path)):
            self.assertTrue(accel_use.there(self.root, 'h3', 'turbo-8step'))
        self.store.act('beside-h3-turbo-8step', 'delete')
        self.assertFalse(accel_use.there(self.root, 'h3', 'turbo-8step'))

    def test_another_acceleration_fetches_only_itself(self):
        self.choose()
        self.fetched.clear()
        self.assertEqual(self.page.look('sampler', PIKA)['bytes'], len(b'other'))
        self.page.act('put', 'sampler', PIKA)
        self.page.act('put', 'attention_view', SPARSE)
        self.assertTrue(self.page.use())
        self.assertEqual(self.stamped(base_steps=8), 'h3/turbo-8step')      # the one in use, until the other is here
        self.download()
        self.page.poll()
        self.assertEqual({name.split('/')[0] for name in self.fetched}, {'pika-8step', 'sparse-attention'})
        self.assertEqual(self.stamped(base_steps=8), 'h3/pika-8step/sparse-attention')
        self.assertTrue(self.there('h3/pika-8step/sparse-attention'))

    def test_steps_it_was_not_trained_for_are_made_with_the_usual_model(self):
        self.choose()
        for inputs in (dict(base_steps=20, two_pass=False, step_cache='easycache-av'), dict(base_steps=8, fast_mode='fast2'),
                       dict(base_steps=8, refine_from='a.mp4'), dict(base_steps='x'), dict(base_steps=8, two_pass=False)):
            self.assertEqual(self.stamped(**{generation.MODEL_KEY: 'h3', **inputs}), '', inputs)
        self.assertEqual(self.stamped(base_steps=8, upscale_factor='1.5'), 'h3/turbo-8step')

    def test_the_set_of_an_earlier_video_that_is_not_known_any_more_leaves_none_of_its_steps(self):
        usual = tuple(accel_use.RECOMMENDED[name] for name in ('two_pass', 'base_steps', 'refine_steps'))
        def stamped(at, two, steps, **patched):
            inputs = {'two_pass': two, 'base_steps': steps, 'refine_steps': 3, 'step_cache': 'none', 'fast_mode': 'none', 'upscale_factor': '2',
                      generation.REQUESTED_LEVEL_KEY: accel_use.LEVEL, generation.SET_KEY: at}
            with mock.patch.object(accel_use, 'machine', lambda root, wait=None: CARD), mock.patch('freevideo_engine.comfy_bridge.engine_model_root', return_value=self.root), \
                    mock.patch.object(accel_use, 'shown', return_value=patched.get('shown', True)):
                accel_use.stamp({'1': dict(class_type='FreeVideoGenerate', inputs=inputs)}, '1', lambda: self.root)
            return (inputs['two_pass'], inputs['base_steps'], inputs['refine_steps']), inputs.get(generation.REQUESTED_LEVEL_KEY)
        for two, steps in ((True, 8), (True, 4), (False, 4), (False, 8), (False, 20)):
            for shown in (True, False):
                self.assertEqual(stamped('as-0123456789', two, steps, shown=shown), (usual, None), (two, steps, shown))
        # One that is known is made as it says, and so are the steps of a level of the person's own.
        said = dict(two_pass=False, base_steps=20, refine_steps=3, upscale_factor='2', step_cache='none', fast_mode='none', attention='')
        levels._remember('as-known', said)
        self.addCleanup(levels._seen.pop, 'as-known', None)
        self.assertEqual(stamped('as-known', False, 20), ((False, 20, 3), accel_use.LEVEL))
        self.assertEqual(stamped('gone', False, 20)[0], (False, 20, 3))

    def test_sparse_attention_is_marked_where_it_does_nothing(self):
        self.choose(('attention_view', SPARSE))
        idle = lambda: {row['id']: row['idle'] for row in self.page.view()['layers']}
        for seconds, nothing in ((5, True), (9, False), (10, False), (11, True), (13, True), (15, False)):      # from 15 on perhaps in parts, not known
            self.page.kept['ask']['seconds'] = seconds
            self.assertEqual(idle()[SPARSE], nothing, seconds)
        self.assertEqual({identity for identity, nothing in idle().items() if nothing}, set())

    def test_a_package_that_is_deleted_is_no_longer_named(self):
        self.choose(('attention_view', SPARSE))
        name = 'h3/turbo-8step/sparse-attention'
        self.assertTrue(self.there(name))
        self.assertIn('delete', self.rows()['beside-h3-sparse-attention']['can'])
        folder = beside_install.place(self.root, self.spec, 'h3', 'sparse-attention')
        self.assertTrue(folder.is_dir())
        self.store.act('beside-h3-sparse-attention', 'delete')
        self.assertEqual([path.name for path in folder.parent.glob(folder.name + '*')], [])
        self.assertEqual((self.there(name), self.there('h3/turbo-8step')), (False, True))
        self.assertEqual({key: row['state'] for key, row in self.rows().items()},
                         {'beside-h3-base': 'ready', 'beside-h3-turbo-8step': 'ready', 'beside-h3-pika-8step': 'absent', 'beside-h3-sparse-attention': 'absent'})
        with self.assertRaises(model_store.ModelError):
            self.store.act('beside-h3-base', 'delete')          # other weights may be made of it
        self.assertTrue(self.there('h3/turbo-8step'))

    def test_nothing_is_deleted_under_a_video_or_an_engine_that_holds_it(self):
        from freevideo_engine.locking import runtime_lock
        self.choose(('attention_view', SPARSE))
        def state():
            return (self.root / 'machine.json').read_text(), {str(path): path.stat().st_mtime_ns for path in (self.root / 'prepared').rglob('*')}
        before, asked = state(), []
        delete = lambda: self.store.act('beside-h3-sparse-attention', 'delete')
        def refused():
            with self.assertRaises(Exception) as found:
                delete()
            self.assertEqual((getattr(found.exception, 'reason', None), state()), ('in_use', before))
        with mock.patch('freevideo_engine.tasks.engine_executor.release_idle', side_effect=lambda reason: asked.append(reason) or answer):
            for name in ('engine.lock', 'another.lock'):
                with self.subTest(lock=name), mock.patch.dict(os.environ, {} if name == 'engine.lock' else dict(FREEVIDEO_LOCK_PATH=str(self.root / name))):
                    if name == 'engine.lock':
                        os.environ.pop('FREEVIDEO_LOCK_PATH', None)
                    with runtime_lock(self.root / name, inherit=False):
                        refused()
            self.assertEqual(asked, [])
            answer = dict(released=False, reason='busy')
            refused()
            answer = dict(released=False, reason='nothing_held')
            real = Path.rename
            with mock.patch.object(Path, 'rename', lambda path, to: (_ for _ in ()).throw(PermissionError()) if str(to).endswith('.removing') else real(path, to)):
                refused()                       # a program has a file of it open
            with mock.patch.object(beside_install, '_unnamed', side_effect=OSError('x')), self.assertRaises(OSError):
                delete()
            self.assertEqual(state(), before)
            delete()
        self.assertNotIn('sparse', json.loads((self.root / 'machine.json').read_text())['models']['h3'])

    def test_a_file_held_after_the_folder_was_taken_away_is_no_refusal(self):
        self.choose(('attention_view', SPARSE))
        folder = beside_install.place(self.root, self.spec, 'h3', 'sparse-attention').parent
        gone = folder.with_name(folder.name + '.removing')
        with mock.patch('freevideo_engine.tasks.engine_executor.release_idle', return_value=dict(released=True)), \
                mock.patch.object(beside_install.shutil, 'rmtree', side_effect=lambda path, ignore_errors=False: self.assertTrue(ignore_errors)):
            self.store.act('beside-h3-sparse-attention', 'delete')
        self.assertEqual((folder.exists(), gone.is_dir(), self.rows()['beside-h3-sparse-attention']['state']), (False, True, 'absent'))
        mine = self.root / 'prepared' / 'mine.removing'
        mine.mkdir()
        beside_install.put_back(self.root)                      # the next start
        self.assertEqual((gone.exists(), mine.is_dir()), (False, True))

    def test_what_every_video_of_this_computer_needs_is_not_deleted(self):
        self.choose()
        for own, kept in ((True, True), (False, False)):
            self.spec['default'] = dict(model='h3', lora='turbo-8step')
            with mock.patch.object(chosen_model, 'is_own', return_value=own), \
                    mock.patch('freevideo_engine.tasks.engine_executor.release_idle', return_value=dict(released=True)):
                if own:
                    with self.assertRaisesRegex(model_store.ModelError, 'in_use'):
                        self.store.act('beside-h3-turbo-8step', 'delete')
                else:
                    self.store.act('beside-h3-turbo-8step', 'delete')
            self.assertEqual(self.there('h3/turbo-8step'), kept)

    def test_a_small_package_counts_from_nothing_to_all(self):
        self.choose()
        said, row = [], 'beside-h3-pika-8step'
        self.assertEqual((self.rows()[row]['bytes'], self.rows()[row]['have_bytes']), (5, 0))
        self.provider.run(row, lambda done, total: said.append((done, total)), lambda: None)
        self.assertEqual((said[0], said[-1], {total for _, total in said}), ((0, 5), (5, 5), {5}))

    def test_what_stops_it_is_said_in_the_words_of_the_queue(self):
        self.page.act('put', 'model', MODEL)
        self.assertTrue(self.page.use())
        self.fails = PackError('offline')
        self.download()
        self.assertEqual((self.rows()['beside-h3-base']['state'], self.rows()['beside-h3-base']['reason']), ('failed', 'offline'))
        self.fails = None
        with mock.patch.object(beside_install, '_free', return_value=7):
            self.store.act('beside-h3-base', 'install')
            self.download()
        self.assertEqual(self.rows()['beside-h3-base']['reason'], 'disk_space')
        more = self.store.read()['rows']['beside-h3-base']['more']
        self.assertEqual((more['free'], more['need'] > 7), (7, True))
        from freevideo_engine import disk_space
        with mock.patch.object(disk_space, 'free_bytes', return_value=7):
            self.assertEqual(self.page._short('beside-h3-base'), more['need'] - 7)
        self.assertIsNone(self.page._short('beside-h3-base'))                               # the drive has been cleared since
        self.assertEqual(self.stamped(base_steps=8), '')

    def test_a_mac_is_not_offered_it(self):
        self.page.fact(dict(machine=dict(vendor='apple', arch=None, installed='int8', kernels=[])))
        self.assertEqual([(row['id'], row['can'], row['why']) for row in self.page.bench.options('model') if row['id'] == MODEL], [(MODEL, False, 'machine')])


class AddedLoras(Installation):
    """A LoRA from a link in place of the acceleration the new base comes with."""
    def setUp(self):
        super().setUp()
        self.loras = self.root / 'loras'
        self.loras.mkdir()
        head = json.dumps({'a.lora_A.weight': dict(dtype='F32', shape=[1], data_offsets=[0, 4])}).encode()
        self.bytes = len(head).to_bytes(8, 'little') + head + b'1234'       # whole, as the check of an added file asks
        provider = lora_repo.LoraProvider(self.root, checker=lambda path, **more: dict(usable=True), token=lambda: None, sites=lambda: lora_repo.SITES[:1])
        self.store = model_store.Store(self.root, [self.provider, provider])

        def fetch(entry, progress, check, **more):
            part = lora_repo.part_of(entry)
            part.parent.mkdir(parents=True, exist_ok=True)
            part.write_bytes(self.bytes)
            return part
        self.enterContext(mock.patch.object(lora_repo, 'fetch', fetch))
        links = accel_link.Links(self.root, self.store, lambda: self.loras)
        links.look = lambda address: self.found
        self.page = accel_page.Page(self.root, self.data, self.store, links=links)
        self.page.fact(dict(machine=CARD))
        sha = hashlib.sha256(self.bytes).hexdigest()
        row = lambda file, sha256, **more: dict(file=file, bytes=len(self.bytes), sha256=sha256, kind='lora', usable=True, reason=None, target='video', **more)
        self.found = dict(kind='repo', host='huggingface', repo='some/swift', revision='a' * 40, license=dict(name='apache-2.0', url=None, base=None),
                          public=True, official=True, chosen='swift-8steps.safetensors',
                          files=[row('swift-8steps.safetensors', sha), row('swift-4steps.safetensors', 'b' * 64), row('deep-8steps.safetensors', 'c' * 64, partial=3)])
        self.name = 'lora-' + sha[:12]
        self.known(dict(steps=8, shifts=(6, 3), files=(sha,)), dict(steps=4, shifts=(6, 3), files=('b' * 64,)),
                   dict(steps=8, shifts=(6, 3), moves_times=True, files=('c' * 64,)))
        self.sha = sha

    def offered(self):
        """An installation whose model is published and none of the small differences: DMAD's 8 steps are this file, straight from its maker."""
        packages = self.spec['models']['h3']['packages']
        for name in ('turbo-8step', 'pika-8step'):
            packages.pop(name)
        rows = read.loras()
        next(row for row in rows if row['id'] == DMAD)['source'].update(sha256=self.sha, bytes=len(self.bytes))
        self.enterContext(mock.patch.object(read, 'loras', lambda *root: rows))
        self.known(*accel_known.known(rows))
        self.enterContext(mock.patch.object(accel_known, 'tables', lambda: {(row['steps'], tuple(row['shifts'])) for row in rows}))
        links = self.page.links
        self.page = accel_page.Page(self.root, read.load(), self.store, links=links)
        self.page.fact(dict(machine=CARD))

    def test_a_piece_with_a_newer_one_of_its_maker_leaves_the_list_when_that_is_offered(self):
        listed = lambda: [row['id'] for row in self.page.options('sampler') if row['name'] == 'lightx2v' and row['steps'] == 8]
        self.offered()
        pieces = self.page.bench.data['pieces']
        newer = pieces[TURBO]['followed_by']
        pieces[TURBO].pop('state', None)            # as where its package is there
        pieces[newer]['state'] = 'planned'
        self.assertEqual(listed(), [TURBO])
        del pieces[newer]['state']
        self.assertEqual(listed(), [newer])

    def test_the_makers_loras_are_offered_beside_those_of_the_other_model(self):
        self.offered()
        rows = self.page.options('sampler')
        self.assertEqual([row['id'] for row in rows if row['recommended']], ['sampler/turbo'])       # as the recommended set has it
        self.assertEqual([(row['id'], row['steps'], row['with_model'], row['own'], row['can']) for row in rows if row['id'] != 'sampler/h3-plain'],
                         [(PIKA, 8, 'MiniMax H3', False, True), ('sampler/h3-lightx2v-8', 8, 'MiniMax H3', False, True), (DMAD, 8, 'MiniMax H3', False, True),
                          ('sampler/h3-larryvrh', 8, 'MiniMax H3', False, True), ('sampler/h3-lightx2v-4', 4, 'MiniMax H3', False, True),
                          ('sampler/h3-dmad-4', 4, 'MiniMax H3', False, True), ('sampler/h3-alibaba-pai', 8, 'MiniMax H3', False, True), ('sampler/h3-pika-4', 4, 'MiniMax H3', False, True), ('sampler/turbo', 8, None, False, True), ('sampler/pi-h3', 2, None, False, True)])
        for other in (dict(vendor='apple', arch='apple'), dict(vendor='amd', arch='rdna4')):       # none of them runs there: nothing is shown that cannot be used
            page = accel_page.Page(self.root, read.load(), self.store, links=self.page.links)
            page.fact(dict(machine=dict(CARD, **other)))
            self.assertEqual([row['id'] for row in page.options('sampler') if row['id'].startswith('sampler/h3')], [])
        before = self.page.bench.stack
        self.assertTrue(self.page.act('put', 'sampler', DMAD))
        on = lambda: {row['slot']: row['id'] for row in self.page.bench.stack if row['slot'] in ('model', 'sampler')}
        self.assertEqual(on(), dict(model=MODEL, sampler=DMAD))
        self.assertEqual([(item['code'], item['id'], item['other']) for item in self.page.bench.said['items']],
                         [('replaced', 'sampler/turbo', DMAD)])       # the weights it brings are not told
        self.assertEqual({row['id']: row['with_model'] for row in self.page.options('sampler')}['sampler/turbo'], 'MiniMax H3')
        self.assertTrue(self.page.act('put', 'sampler', 'sampler/turbo'))
        self.assertEqual(on(), dict(model='model/vdn', sampler='sampler/turbo'))
        self.page.act('undo'), self.page.act('undo')            # the model and its way of sampling are one step
        self.assertEqual(self.page.bench.stack, before)
        self.assertTrue(self.page.act('put', 'step_cache', 'step_cache/easycache-av'))      # chosen by the person, and not for the other model
        self.assertTrue(self.page.act('put', 'sampler', DMAD))
        self.assertEqual([(item['code'], item['id']) for item in self.page.bench.said['items']],
                         [('replaced', 'sampler/turbo'), ('went_along', 'step_cache/easycache-av')])

    def test_an_offered_one_is_fetched_from_its_maker_and_sampled_as_it_says(self):
        self.offered()
        self.page.act('put', 'sampler', DMAD)
        self.assertEqual(self.page.view()['added'], [])
        self.page.use()
        self.assertEqual(self.rows()[self.name]['state'], 'queued')
        self.download()
        self.page.poll()
        self.assertEqual(self.page.view()['apply']['state'], 'same')
        self.assertEqual([row['id'] for row in self.page.bench.using if row['slot'] == 'sampler'], [DMAD])
        machine = json.loads((self.root / 'machine.json').read_text())
        self.assertEqual(chosen_model.choose(machine, 'h3', self.name)[1][2:], ['--model-lora', str(self.loras / 'dmad_minimax_h3_8step_full_critic.safetensors'),
                                                                               '--shifts', '12', '2', '--renoise', 'both', '--own-points'])

    def with_tables(self):
        """Tables as they are published: for 8 steps at DMAD's time shifts, by what a video is given, and for 4 steps; DMAD's row."""
        def times(steps, both, more=()):
            even = 1 / (steps - 1)
            return [[0., *more], *([even / (even + shift) for shift in both] + [*more] for _ in range(steps - 1))]

        def table(task, steps, more=(), **said):
            name = '%s-%d' % (task, steps)
            return dict(task=task, steps=steps, directory=name, identity=dict(weights='w', timesteps=times(steps, (12, 2), more)),
                        files=[dict(index=0, file=name + '/00.safetensors', bytes=dict(t2va=1000, i2va=2000).get(task, 50000), sha256='d' * 64)], **said)
        self.spec['models']['h3']['tables'] = dict(prefix='base/cache', sets=[
            table('t2va', 8), table('i2va', 8, (.999,)), table('ref2va_audio', 8, (1.,)), table('t2va', 4), table('t2va', 8, package='another')])
        machine = json.loads((self.root / 'machine.json').read_text())
        (self.root / 'machine.json').write_text(json.dumps(dict(machine, model_root=str(self.root / 'models'))))
        method_tables._published.cache_clear()
        self.addCleanup(method_tables._published.cache_clear)
        self.offered()
        self.page.act('put', 'sampler', DMAD)
        self.brought = []

    def bring(self, root, cache, shared, tables, *, progress, interrupted):
        for table in tables:
            interrupted()
            for row in table['files']:
                path = shared / row['file']
                path.parent.mkdir(parents=True)
                path.write_bytes(b'x' * row['bytes'])
            self.brought.append((table['task'], table['steps'], table['download']['prefix']))
            progress(dict(done=sum(row['bytes'] for _, each in enumerate(tables[:len(self.brought)]) for row in each['files']), total=3000))

    def test_what_the_first_videos_need_comes_with_an_acceleration_and_is_in_its_size(self):
        before = self.page._missing(self.page.bench.stack)
        self.with_tables()
        size, stack = len(self.bytes), self.page.bench.stack
        self.assertEqual(self.page._missing(stack)[DMAD], size + 3000)          # before anything was asked for
        self.assertNotIn(DMAD, before)
        told, report = [], self.store.report
        with mock.patch.object(sampling_assets, 'bring', self.bring), mock.patch.object(self.store, 'report', lambda row, *rest, **more: (
                told.append((row, *rest[:2])), report(row, *rest, **more))[1]):
            self.assertTrue(self.page.use())
            row = self.rows()[self.name]
            self.assertEqual((row['bytes'], row['have_bytes'], row['state']), (size + 3000, 0, 'queued'))
            self.download()
        self.assertEqual(self.brought, [('t2va', 8, 'base/cache'), ('i2va', 8, 'base/cache')])       # not those of other steps, of sound, or of another one's weights
        mine = [(done, total) for name, done, total in told if name == self.name]
        self.assertEqual((mine[-1], {total for _, total in mine}, mine), ((size + 3000,) * 2, {size + 3000}, sorted(mine)))
        self.page.poll()
        self.assertEqual(self.page.view()['apply']['state'], 'same')
        row = self.rows()[self.name]
        self.assertEqual((row['state'], row['bytes'], row['have_bytes']), ('ready', size, size))    # what deleting it gives back

    def test_the_disk_is_asked_once_for_the_tables_of_a_view(self):
        """Every stack that is weighed asks for them; at a hundred files each that made the page wait for the disk for half a minute."""
        self.with_tables()
        asked, lacking = [], method_tables.lacking
        with mock.patch.object(method_tables, 'lacking', lambda root, tables: (asked.append(len(tables)), lacking(root, tables))[1]):
            self.page.rows = {}
            for _ in range(20):
                self.assertEqual(self.page._missing(self.page.bench.stack)[DMAD], len(self.bytes) + 3000)
            self.assertEqual(asked, [2])
            self.page.rows = {}                 # the next view reads the disk anew
            self.page._missing(self.page.bench.stack)
            self.assertEqual(asked, [2, 2])

    def test_an_acceleration_whose_tables_cannot_be_fetched_is_used_all_the_same(self):
        for error in (OSError(28, 'full'), sampling_assets._DownloadFailure(OSError('away')), model_store.Cancelled(), model_store.Paused()):
            with self.subTest(error=type(error).__name__):
                self.setUp()
                self.with_tables()
                with mock.patch.object(sampling_assets, 'bring', side_effect=error), self.assertLogs(level='WARNING') as logged:
                    self.assertTrue(self.page.use())
                    self.download()
                self.assertNotIn(str(self.root), ''.join(logged.output))
                self.page.poll()
                self.assertEqual((self.rows()[self.name]['state'], self.page.view()['apply']['state']), ('ready', 'same'))

    def test_one_that_is_here_is_not_asked_for_again_for_its_tables(self):
        """Who had it before fetches nothing by itself, and is told of nothing: the video that needs one brings it, as it always did."""
        self.offered()
        self.page.act('put', 'sampler', DMAD)
        self.page.use()
        self.download()
        self.page.poll()
        with mock.patch.object(self, 'offered'):
            self.with_tables()
        self.assertEqual((self.page._missing(self.page.bench.stack), self.rows()[self.name]['bytes']), ({}, len(self.bytes)))
        self.assertEqual(self.page.view()['apply']['state'], 'same')

    def test_a_package_brings_its_tables_too(self):
        self.with_tables()
        for table in self.spec['models']['h3']['tables']['sets']:
            table.setdefault('package', 'pika-8step')
        self.spec['models']['h3']['packages']['pika-8step'] = dict(ABOUT['pika-8step'], folder='pika-8step', files=published()['models']['h3']['packages']['pika-8step']['files'])
        method_tables._published.cache_clear()
        self.provider.looked.clear()
        size = sum(len(data) for data in FILES['pika-8step'].values())
        self.assertEqual(self.rows()['beside-h3-pika-8step']['bytes'], size + 3000)
        with mock.patch.object(sampling_assets, 'bring', self.bring):
            self.store.act('beside-h3-base', 'install')
            self.store.act('beside-h3-pika-8step', 'install')
            self.download()
        row = self.rows()['beside-h3-pika-8step']
        self.assertEqual((row['state'], row['bytes'], len(self.brought)), ('ready', size, 2))

    def test_the_link_of_an_offered_one_puts_that_one_on(self):
        self.offered()
        self.page.look_link('some/swift')
        self.assertEqual(self.page.view()['link']['rows'][0]['id'], DMAD)
        self.assertEqual(self.page.add_link(), DMAD)
        self.assertEqual((self.page.kept.get('added') or [], self.page.view()['added'], self.page.view()['link']), ([], [], None))
        text = self.page.code()
        self.assertEqual(text['left_out'], [])
        self.assertEqual([row['id'] for row in accel_code.scan(self.page.data, text['text'])['stack'] if row['slot'] == 'sampler'], [DMAD])

    def known(self, *rows):
        self.enterContext(mock.patch.object(accel_known, 'KNOWN', rows))

    def says(self, **metadata):
        """The LoRA of the link and its file on the disk, with this in its header."""
        head = json.dumps({'__metadata__': metadata, 'a.lora_A.weight': dict(dtype='F32', shape=[1], data_offsets=[0, 4])}).encode()
        self.bytes = len(head).to_bytes(8, 'little') + head + b'1234'
        self.sha = hashlib.sha256(self.bytes).hexdigest()
        self.name = 'lora-' + self.sha[:12]
        self.found['files'][0].update(sha256=self.sha, bytes=len(self.bytes), sampling=accel_known.told(metadata))

    def given(self):
        """What `generate` is given for the LoRA of the link once it is here; None when no video is made with it."""
        self.page.look_link('some/swift')
        self.page.add_link()
        self.page.use()
        self.download()
        self.page.poll()
        try:
            return chosen_model.choose(json.loads((self.root / 'machine.json').read_text()), 'h3', self.name)[1][4:]
        except chosen_model.NotInstalled:
            return None

    def first(self):
        self.assertTrue(self.page.look_link('some/swift'))
        row = next(row for row in self.page.view()['link']['rows'] if row['file'] == 'swift-8steps.safetensors')
        return row['can'], row['why'], row['sure']

    def test_a_file_nobody_knows_is_taken_with_the_usual_settings_and_that_is_said(self):
        self.assertEqual(self.first(), (True, None, True))
        self.known()
        self.assertEqual(self.first(), (True, None, False))
        self.assertEqual(self.given(), ['--shifts', '6', '3', '--own-points'])

    def test_what_its_own_header_says_counts(self):
        self.known()
        self.says(sampling='8 steps, video shift 12, audio shift 2, re-noise step rule, 1344x768')
        self.assertEqual(self.first(), (False, 'unsupported', True))         # there is no table for those times yet
        with mock.patch.object(accel_known, 'tables', lambda: {(8, (12, 2))}):
            self.assertEqual(self.first(), (True, None, True))
            self.assertEqual(self.given(), ['--shifts', '12', '2', '--renoise', 'both', '--own-points'])

    def test_new_noise_that_is_not_understood_is_not_left_out_without_a_word(self):
        self.known()
        self.says(sampling='8 steps, video shift 6, audio shift 3, stochastic')
        self.assertEqual(self.first(), (False, 'unsupported', True))

    def test_what_a_header_says(self):
        for metadata, said in ((dict(steps='4'), dict(steps=4)), (dict(num_inference_steps='6', video_shift='12', audio_shift='3.0'), dict(steps=6, shifts=(12., 3.))),
                               (dict(recommended_settings=json.dumps(dict(steps=4, video_shift=12, audio_shift=2., sampler='lcm'))), dict(steps=4, shifts=(12., 2.), renoise='both')),
                               (dict(recommended_settings="{'num_inference_steps': 6, 'video-shift': 6}"), dict(steps=6)),
                               (dict(sampler='lcm'), dict(renoise='both')), (dict(sampler='euler_ancestral'), dict(renoise='unclear')), (dict(sampling='Euler, not re-noise'), dict(renoise='unclear')),
                               (dict(ss_max_train_steps='1600', ss_noise_offset='0.1', checkpoint='trained for 8-step sampling'), {}), (dict(sampling='0 steps', steps=8), {}), ({}, {}), (None, {})):
            with self.subTest(metadata):
                self.assertEqual(accel_known.told(metadata), said)

    def test_one_that_was_added_before_is_not_used_when_it_cannot_be_sampled_as_it_is_meant_to_be(self):
        self.assertIsNotNone(self.given())
        self.assertTrue(self.there('h3/' + self.name))
        self.known(dict(steps=8, shifts=(12, 2), renoise='both', files=(self.sha,)))
        self.assertFalse(self.there('h3/' + self.name))

    def test_it_is_sampled_as_its_maker_says(self):
        """Known by what is in it: other time shifts and new noise at every step, though its name says nothing of them."""
        self.known(dict(steps=8, shifts=(12, 2), renoise='both', files=(self.sha,)))
        with mock.patch.object(accel_known, 'tables', lambda: {(8, (12, 2))}):
            self.assertEqual(self.given(), ['--shifts', '12', '2', '--renoise', 'both', '--own-points'])
            machine = json.loads((self.root / 'machine.json').read_text())
            self.assertEqual(chosen_model.names(machine, chosen_model.choose(machine, 'h3', self.name)[1]), ('h3', self.name))

    def test_one_that_names_the_steps_of_its_second_pass_runs_with_those_only(self):
        """Three steps at noise levels it was not made for spoil its picture; its own last one does not."""
        self.known(dict(steps=4, shifts=(6, 3), refine_steps=1, files=(self.sha,)))
        with mock.patch.object(accel_known, 'tables', lambda: {(4, (6, 3))}):
            self.assertEqual(self.given()[-2:], ['--made-for-steps', '4'])
            machine = json.loads((self.root / 'machine.json').read_text())
            self.assertEqual(chosen_model.second_pass(machine, 'h3', self.name), 1)
            asked = accel_page.as_request(self.page.data, self.page.bench.stack, CARD)
        self.assertEqual((asked['two_pass'], asked['base_steps'], asked['refine_steps']), (True, 4, 1))
        piece = next(piece for name, piece in self.page.data['pieces'].items() if name.startswith(read.USER))
        self.assertEqual({key: piece['params']['refine_steps'][key] for key in ('min', 'max', 'default')}, dict(min=1, max=1, default=1))

    def test_a_four_step_one_runs_with_four_steps_only(self):
        self.known(dict(steps=4, shifts=(6, 3), files=(self.sha,)))         # the name says 8: what is in it counts
        with mock.patch.object(accel_known, 'tables', lambda: {(4, (6, 3))}):
            self.page.look_link('some/swift')
            piece = self.page.data['pieces'][self.page.add_link()]
        self.assertEqual({key: piece['params']['steps'][key] for key in ('min', 'max', 'default')}, dict(min=4, max=4, default=4))
        self.assertEqual([rule['steps'] for rule in piece['rules'] if rule['rule'] == 'two_pass_needs_steps'], [4])
        self.assertEqual(accel_page.as_request(self.page.data, self.page.bench.stack, CARD)['base_steps'], 4)

    def test_one_whose_second_pass_breaks_the_picture_makes_it_in_one(self):
        self.known(dict(steps=8, shifts=(6, 3), passes=1, files=(self.sha,)))
        self.page.look_link('some/swift')
        piece = self.page.data['pieces'][self.page.add_link()]
        self.assertEqual((set(piece['params']), piece['rules']), ({'steps'}, []))
        request = accel_page.as_request(self.page.data, self.page.bench.stack, CARD)
        self.assertEqual((request['base_steps'], request['two_pass']), (8, False))
        self.assertEqual(self.given(), ['--shifts', '6', '3'])

    def test_it_is_used_with_the_new_base(self):
        self.assertTrue(self.page.look_link('some/swift'))
        self.assertEqual({row['file']: row['why'] for row in self.page.view()['link']['rows']},
                         {'swift-8steps.safetensors': None, 'swift-4steps.safetensors': 'steps', 'deep-8steps.safetensors': 'layers'})
        added = self.page.add_link()
        self.assertEqual({row['slot']: row['id'] for row in self.page.bench.stack if row['slot'] in ('model', 'sampler')}, dict(model=MODEL, sampler=added))
        self.assertTrue(self.page.use())
        self.download()
        self.page.poll()
        self.assertEqual(sorted(self.fetched), ['base/cache/blocks/00.safetensors', 'base/cache/manifest.json'])
        self.assertEqual(self.stamped(base_steps=8, two_pass=True, refine_steps=3), 'h3/' + self.name)

        machine = json.loads((self.root / 'machine.json').read_text())
        self.assertTrue(self.there('h3/' + self.name))
        _, given = chosen_model.choose(machine, 'h3', self.name)
        file = self.loras / 'swift-8steps.safetensors'
        self.assertEqual(given[2:], ['--model-lora', str(file), '--shifts', '6', '3', '--own-points'])
        self.assertEqual(chosen_model.names(machine, given), ('h3', self.name))         # a preview of it can be gone on with
        file.write_bytes(self.bytes[:-4] + b'4321')                   # another file of that size and name
        self.assertFalse(self.there('h3/' + self.name))
        file.unlink()
        self.assertFalse(self.there('h3/' + self.name))
        self.assertEqual(self.page.view()['apply']['state'], 'download')                # it can be fetched again

    def test_a_file_of_this_computer_reaches_the_video_too(self):
        mine = self.root / 'mine' / 'swift-8steps.safetensors'
        mine.parent.mkdir()
        mine.write_bytes(self.bytes)
        self.page.links.look_file = lambda path: dict(self.found, kind='file', host=None, repo='', revision=None, license={}, public=False, official=False,
                                                      path=str(path), stamp=accel_file._stamp(path))
        self.enterContext(mock.patch.object(lora_repo, 'checker_for', lambda target, sha256=None: lambda path, **more: dict(usable=True)))
        self.enterContext(mock.patch.object(accel_link, 'loras', lambda root: self.loras))
        self.assertTrue(self.page.look_file(str(mine)))
        self.page.add_link()
        added = next(row['id'] for row in self.page.bench.stack if row['slot'] == 'sampler')
        self.assertEqual(added[5:], self.name[5:])
        self.assertIn(MODEL, [row['id'] for row in self.page.bench.stack])          # with the model it goes with
        self.assertTrue(self.page.use())
        self.download()
        self.page.poll()
        self.assertEqual(sorted(self.fetched), ['base/cache/blocks/00.safetensors', 'base/cache/manifest.json'])       # the LoRA is not fetched
        self.assertEqual(self.stamped(base_steps=8, two_pass=True, refine_steps=3), 'h3/' + self.name)
        machine, file = json.loads((self.root / 'machine.json').read_text()), self.loras / mine.name
        _, given = chosen_model.choose(machine, 'h3', self.name)
        self.assertEqual(given[2:], ['--model-lora', str(file), '--shifts', '6', '3', '--own-points'])
        self.assertEqual(chosen_model.names(machine, given), ('h3', self.name))
        mine.unlink()                                                   # theirs may go: the folder has its own name for it
        self.assertTrue(self.there('h3/' + self.name))
        file.write_bytes(self.bytes[:-4] + b'4321')                     # another file of that size and name
        self.assertFalse(self.there('h3/' + self.name))
        file.unlink()
        self.assertFalse(self.there('h3/' + self.name))
        with mock.patch.object(accel_link, 'loras', side_effect=FileNotFoundError):         # the folder's disk was taken out
            self.assertFalse(self.there('h3/' + self.name))

    def test_one_that_cannot_be_put_on_is_not_kept(self):
        self.page.look_link('some/swift')
        before = self.page.bench.stack
        with mock.patch.object(self.page.bench, 'put_all', return_value=False):
            self.assertIsNone(self.page.add_link())
        self.assertEqual((self.page.bench.stack, [row for row in self.page.data['pieces'] if self.name[5:] in row], self.page.sets.read().get('added') or []), (before, [], []))

    def test_undo_restore_and_taking_it_off_the_list_leave_a_whole_set(self):
        before = self.page.bench.stack
        for back in (self.page.restore, lambda: self.page.act('undo')):       # after undo it is still on the list
            self.page.look_link('some/swift')
            added = self.page.add_link()
            self.assertEqual(self.page.view()['said']['items'][0]['code'], 'added')
            self.assertIn(MODEL, [item['id'] for item in self.page.view()['said']['items'][1:]] + [row['id'] for row in self.page.bench.stack])
            back()
            self.assertEqual(self.page.bench.stack, before)
        self.page.look_link('some/swift')
        added = self.page.add_link()
        self.assertTrue(self.page.drop_added(added))
        self.assertEqual({row['slot']: row['id'] for row in self.page.bench.stack if row['slot'] in ('model', 'sampler')}, {row['slot']: row['id'] for row in before if row['slot'] in ('model', 'sampler')})     # what this level recommends
        self.assertIsNone(self.page.view()['apply']['reason'])

    def test_a_computer_that_cannot_run_the_base_gets_no_link_box(self):
        self.page.fact(dict(machine=dict(CARD, vendor='apple', arch='apple')))
        self.assertFalse(self.page.view()['links'])
        self.assertFalse(self.page.look_link('some/swift'))

    def test_a_lost_one_is_not_replaced_without_a_word(self):
        self.page.look_link('some/swift')
        self.page.add_link()
        stack = self.page.bench.stack
        self.assertIsNotNone(accel_page.as_request(self.page.data, stack, CARD))
        self.assertIsNone(accel_page.as_request(read.load(), stack, CARD))

    def test_the_layers_it_is_put_on(self):
        layers = accel_link.int8_layers()
        with mock.patch.object(lora_repo, 'look') as look:
            accel_link.Links(self.root, self.store, lambda: self.loras).look('some/swift')
        self.assertEqual(look.call_args.kwargs['targets'], layers)
        self.assertEqual(len(layers), 313)                  # as many as the INT8 weights of the base list
        def judged(*names):
            shapes = {}
            for name, (rows, columns) in names:
                shapes[name + '.lora_A.weight'], shapes[name + '.lora_B.weight'] = (8, columns), (rows, 8)
            skipped = []
            self.assertIsNone(lora_check.assess(shapes, int8_targets=layers, skipped=skipped))
            return len(skipped)
        q = 'transformer_blocks.0.attn.to_q', (7168, 5376)
        self.assertEqual(judged(q, ('transformer_blocks.49.ff.net.2', (5376, 14336))), 0)
        self.assertEqual(judged(q, ('transformer_blocks.0.adaln_proj.linear', (96, 2688)), ('norm_out.linear', (10752, 2688))), 2)
        self.assertEqual(judged(q, ('transformer_blocks.0.attn.orig.to_k', (7168, 5376))), 1)      # another model's own attention


class NoLinksBeforeTheBase(unittest.TestCase):
    def test_there_is_no_link_box_while_the_base_cannot_be_installed(self):
        for packages, model in (({}, None), (published(), MODEL)):
            with mock.patch.object(read, 'packages', lambda: packages):
                self.assertEqual((accel_link.base(read.load()) or {}).get('id'), model)


class Ways(unittest.TestCase):
    def test_what_can_be_used_is_what_there_are_sampling_tables_for(self):
        """Each way needs the tables of everything a video can be given; one that is missing would fetch the whole of the original model."""
        from freevideo_engine.sampling_assets import shifts
        there = accel_known.tables()
        self.assertLessEqual({(8, (6, 3)), (8, (12, 2)), (4, (6, 3)), (4, (12, 2))}, there)
        offered = [row for row in read.loras() if row.get('state') != 'planned' and not row.get('moves_times') and 'source' in row]        # else its package brings its own
        self.assertLessEqual({(row['steps'], tuple(row['shifts'])) for row in offered}, there)
        spec = copy.deepcopy(beside_install.catalog())
        sets = spec['models']['h3']['tables']['sets']
        sets.remove(next(table for table in sets if table['steps'] == 4 and table['task'] == 'ref2va_av' and shifts(table)[1] < 2.5))
        with mock.patch.object(beside_install, 'catalog', return_value=spec):
            self.assertEqual(there - accel_known.tables(), {(4, (12, 2))})


class Shipped(unittest.TestCase):
    """The list of packages as it is shipped, with its address filled in."""
    def setUp(self):
        self.spec = dict(beside_install.catalog(), repo='owner/name', revision='a' * 40)
        self.enterContext(mock.patch.object(read, 'packages', lambda: self.spec))
        self.data = read.load()
        self.planned = lambda identity: 'planned' if self.data['pieces'][identity].get('state') == 'planned' else None

    def test_each_count_of_a_maker_is_its_newest_lora(self):
        rows = {row['name']: {one['steps']: one['piece'] for one in row['first']} for row in level_choices.choices(self.data, usable=self.planned) if row['model'] == MODEL}
        self.assertEqual(rows['lightx2v'], {4: 'sampler/h3-lightx2v-4', 8: 'sampler/h3-lightx2v-8'})        # not the 8-step file before it
        self.assertEqual(rows['Pika'], {4: 'sampler/h3-pika-4', 8: PIKA})

    def test_one_that_names_the_steps_of_its_second_pass_offers_those_or_none(self):
        row = next(row for row in level_choices.choices(self.data, usable=self.planned) if row['name'] == 'Pika' and row['model'] == MODEL)
        self.assertEqual({one['steps']: (one['second'], one['second_default']) for one in row['first']}, {4: ([0, 1], 1), 8: ([0, 3], 3)})

    def test_what_stands_in_for_an_acceleration_is_one_that_can_be_downloaded(self):
        slot = next(slot for slot in self.data['specs']['h3']['slots'] if slot['id'] == 'sampler')
        self.assertEqual([identity for identity in slot['fallback'] if not self.planned(identity)], [PIKA])
        packages = self.spec['models']['h3']['packages']
        for identity, piece in self.data['pieces'].items():
            if 'package' in piece and not self.planned(identity):
                self.assertIn(piece['package']['name'], packages, identity)


if __name__ == '__main__':
    unittest.main()
