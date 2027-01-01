"""A plugin node run as a queued job in its own process (internal): media in by path, media out inside its folder."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from freevideo_engine import plugin_host as host, plugin_node_run as runner

CODE = '''
from pathlib import Path
def tint(values, context):
    assert isinstance(context.out, Path)   # the guide's example writes context.out / name
    target = context.out / 'tinted.png'
    target.write_bytes(Path(values['picture']).read_bytes() + b'+tint')
    return dict(picture=str(target), note='ok')
def outside(values, context):
    return dict(picture=values['picture'], note='x')
def boom(values):
    raise RuntimeError('broken')
def register(api):
    ports = dict(inputs=[dict(name='picture', type='image')],
                 outputs=[dict(name='picture', type='image'), dict(name='note', type='text')])
    api.node('tint', label='Tint', run=tint, gpu=True, **ports)
    api.node('outside', label='Outside', run=outside, **ports)
    api.node('boom', label='Boom', inputs=[], outputs=[], run=boom)
'''


def setUpModule():
    """The plugins here are put into the plugins folder by the tests themselves, as ones from elsewhere are: they run
    only while those may (plugin_stop.outside; tests/test_plugin_outside.py has the other case)."""
    allowed = mock.patch.dict(os.environ, {'FREEVIDEO_PLUGIN_GITHUB': '1'})
    allowed.start()
    unittest.addModuleCleanup(allowed.stop)


class NodeRunTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / 'plugins'
        folder = self.root / 'paint'
        folder.mkdir(parents=True)
        (folder / 'engine.py').write_text(CODE, encoding='utf-8')
        (folder / 'plugin.json').write_text(json.dumps(dict(id='paint', name='Paint', version='1.0.0', api=1,
                                                             kinds=['node'], engine=dict(entry='engine.py'))), encoding='utf-8')
        self.picture = self.base / 'in.png'
        self.picture.write_bytes(b'PNG')
        patch = mock.patch.dict(os.environ, {'FREEVIDEO_PLUGINS_DIR': str(self.root), 'FREEVIDEO_PLUGINS': '1'})
        patch.start()
        self.addCleanup(patch.stop)

    def result(self, out):
        return json.loads((Path(out) / 'result.json').read_text(encoding='utf-8'))

    def test_a_media_node_in_its_own_process(self):
        out = self.base / 'out'
        inputs = self.base / 'inputs.json'
        inputs.write_text(json.dumps(dict(picture=str(self.picture))), encoding='utf-8')
        done = subprocess.run([sys.executable, '-m', 'freevideo_engine.plugin_node_run', '--plugin', 'paint', '--node', 'tint',
                               '--inputs', str(inputs), '--out', str(out)], env=dict(os.environ), capture_output=True,
                              cwd=Path(__file__).resolve().parents[1], timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-500:])
        outputs = self.result(out)['outputs']
        self.assertEqual(outputs['note'], 'ok')
        self.assertEqual(Path(outputs['picture']).read_bytes(), b'PNG+tint')

    @unittest.skipIf(os.name == 'nt', 'a path of this computer that is written as one of the network')
    def test_a_node_runs_where_freevideos_own_folders_read_as_network_paths(self):
        out, inputs = '/' + str(self.base / 'out'), self.base / 'inputs.json'
        made = dict(outputs=dict(picture=str(self.base.resolve() / 'out' / 'tinted.png'), note='ok'))
        for lead, own, wanted in (('', [], made), ('/', [], dict(error='bad_value', port='picture')), ('/', ['--own', '/' + str(self.base)], made)):
            inputs.write_text(json.dumps(dict(picture=lead + str(self.picture))), encoding='utf-8')
            with self.subTest(lead=lead, own=own):
                runner.main(['--plugin', 'paint', '--node', 'tint', '--inputs', str(inputs), '--out', out, *own])
                self.assertEqual(self.result(out), wanted)
        self.assertNotIn('queue_failures', host.read_state().get('freevideo/paint') or {})

    def test_outputs_outside_its_folder_and_bad_inputs_are_refused(self):
        self.assertEqual(runner.run('paint', 'outside', dict(picture=str(self.picture)), self.base / 'o1'), 1)
        self.assertEqual(self.result(self.base / 'o1'), dict(error='bad_value'))
        self.assertEqual(runner.run('paint', 'tint', dict(picture='relative.png'), self.base / 'o2'), 1)
        self.assertEqual(self.result(self.base / 'o2'), dict(error='bad_value', port='picture'))
        self.assertEqual(runner.run('paint', 'none', {}, self.base / 'o3'), 1)
        self.assertEqual(self.result(self.base / 'o3'), dict(error='not_found'))

    def test_from_interface_2_on_a_result_is_what_its_output_says(self):
        folder = self.root / 'made'
        folder.mkdir()
        (folder / 'engine.py').write_text('''
def make(kind, **more):
    def run(values, context):
        target = context.out / ('made' + values['ending'])
        target.write_bytes(b'x')
        return dict(made=str(target))
    return dict(run=run, inputs=[dict(name='ending', type='text')], outputs=[dict(name='made', type=kind, **more)])
def register(api):
    for kind in ('image', 'video', 'audio'):
        api.node(kind, label=kind, **make(kind))
    api.node('file', label='file', **make('file', accept=['.gif', '.webp']))
''', encoding='utf-8')
        for api in (2, 1):
            (folder / 'plugin.json').write_text(json.dumps(dict(id='made', name='Made', version='1.0.%d' % api, api=api,
                                                                 kinds=['node'], engine=dict(entry='engine.py'))), encoding='utf-8')
            for node, ending, fits in (('image', '.png', True), ('image', '.JPG', True), ('image', '.gif', False), ('image', '.webp', False),
                                       ('video', '.mp4', True), ('video', '.mov', False), ('audio', '.wav', True), ('audio', '.txt', False),
                                       ('file', '.gif', True), ('file', '.exe', False), ('image', '', False)):
                with self.subTest(api=api, node=node, ending=ending):
                    out = self.base / ('%d%s%s' % (api, node, ending))
                    returned, result = runner.run('made', node, dict(ending=ending), out), self.result(out)
                    if fits or api == 1:       # one made for interface 1 goes on as it did
                        self.assertEqual((returned, list(result)), (0, ['outputs']))
                    else:
                        self.assertEqual((returned, result['error']), (1, 'bad_value'))
                        self.assertIn('output made is ' + node, result['detail'])
                        self.assertEqual('accept is .gif and .webp' in result['detail'], ending in ('.gif', '.webp'))

    def test_which_memory_was_short(self):
        class OutOfMemoryError(RuntimeError):
            pass
        for error, said in ((OutOfMemoryError('no room'), 'out_of_memory'), (RuntimeError('CUDA error: out of memory'), 'out_of_memory'),
                            (MemoryError(), 'ram_pressure'), (OSError(12, 'Cannot allocate memory'), 'ram_pressure'),
                            (RuntimeError("DefaultCPUAllocator: can't allocate memory: you tried to allocate 9 bytes"), 'ram_pressure'),
                            (OSError('The paging file is too small for this operation to complete'), 'ram_pressure'),
                            (RuntimeError('MPS backend out of memory (MPS allocated: 5.1 GB, max allowed: 6.8 GB)'), 'ram_pressure'),
                            (NotImplementedError("The operator 'aten::x' is not currently implemented for the MPS device."), None),
                            (RuntimeError('CUDA error: device-side assert triggered'), None), (OSError(28, 'No space left on device'), None),
                            (ValueError('broken'), None)):
            with self.subTest(error=error):
                self.assertEqual(runner.memory_short(error), said)
                self.assertEqual(runner.host_problem(error), not isinstance(error, ValueError))

    def test_a_library_windows_refused_to_load_is_not_the_plugins_fault(self):
        error = ImportError('DLL load failed while importing _x', path='C:/plugins/a/.deps/_x.pyd')
        self.assertFalse(runner.host_problem(error))      # a library that is broken, or not for this computer
        wrapped = RuntimeError('the package could not start')
        wrapped.__cause__ = error
        with mock.patch('freevideo_engine.app_control.blocked_file', lambda one: one.path if one is error else None):
            self.assertTrue(runner.host_problem(error) and runner.host_problem(wrapped))
            wrapped.__cause__ = None
            self.assertFalse(runner.host_problem(wrapped))
        loaded = OSError(22, 'blocked')      # one the plugin loads by hand
        loaded.winerror = 4551
        self.assertTrue(runner.host_problem(loaded))

    def test_a_model_that_could_not_be_fetched_is_said_and_never_counts_against_the_plugin(self):
        from freevideo_engine.plugin_download import NotFetched
        from freevideo_engine.plugin_models import NoSpace

        def raised(cause):
            try:
                try:
                    raise cause
                except RuntimeError as error:
                    raise ValueError('the weights are not there') from error
            except ValueError as error:
                return error
        for error, said in ((NotFetched('x'), 'download_failed'), (raised(NotFetched('x')), 'download_failed'), (NoSpace(9, 1), 'no_space'),
                            (raised(NoSpace(9, 1)), 'no_space'), (RuntimeError('the model could not be downloaded'), None)):
            self.assertEqual(runner.not_fetched(error), said and dict(error=said))
        with mock.patch.object(runner, 'not_fetched', return_value=dict(error='download_failed')):
            for index in range(2 * host.ERRORS_IN_A_ROW):
                self.assertEqual(runner.run('paint', 'boom', {}, self.base / ('n%d' % index)), 1)
        self.assertEqual(self.result(self.base / 'n0'), dict(error='download_failed'))
        self.assertEqual({row['id']: row['state'] for row in host.listing()}['freevideo/paint'], 'enabled')

    def test_a_plugin_of_the_persons_is_not_run_while_plugins_are_closed(self):
        with mock.patch.dict(os.environ, {'FREEVIDEO_PLUGINS': '0'}):
            self.assertEqual(runner.run('paint', 'tint', dict(picture=str(self.picture)), self.base / 'shut'), 1)
        self.assertEqual(self.result(self.base / 'shut'), dict(error='stopped'))

    def test_failures_in_a_row_across_runs_stop_the_plugin(self):
        for index in range(2 * host.ERRORS_IN_A_ROW):
            self.assertEqual(runner.run('paint', 'boom', {}, self.base / ('b%d' % index)), 1)
        rows = {row['id']: row for row in host.listing()}
        self.assertEqual((rows['freevideo/paint']['state'], rows['freevideo/paint']['reason']), ('safe_mode', 'repeated_errors'))
        self.assertEqual(runner.run('paint', 'boom', {}, self.base / 'after'), 1)
        self.assertEqual(self.result(self.base / 'after'), dict(error='stopped'))
        self.assertEqual(host.report('paint')['fields']['stage'], 'run')

    PICKY = '''
from pathlib import Path
def picky(values, context):
    if values['ending'] == 'write':
        Path(values['picture']).write_bytes(b'mine')
    if values['ending'] == 'boom':
        raise RuntimeError('broken')
    raise context.refuse({'zh': '缺英文'} if values['ending'] == 'zh' else {'en': 'No marmalade here.', 'zh': '没有。'}, at='ending')
def register(api):
    api.node('picky', label='Picky', run=picky, outputs=[], inputs=[dict(name='ending', type='text'), dict(name='picture', type='image')])
'''

    def picky(self, api=2):
        folder = self.root / 'picky'
        folder.mkdir(exist_ok=True)
        (folder / 'engine.py').write_text(self.PICKY, encoding='utf-8')
        (folder / 'plugin.json').write_text(json.dumps(dict(id='picky', name='Picky', version='1.0.0', api=api,
                                                             kinds=['node'], engine=dict(entry='engine.py'))), encoding='utf-8')
        self.runs = 0

        def run(ending):
            self.runs += 1
            out = self.base / ('p%d' % self.runs)
            self.assertEqual(runner.run('picky', 'picky', dict(ending=ending, picture=str(self.picture)), out), 1)
            return self.result(out)['error']
        return run

    def state(self):
        return next(row for row in host.listing() if row['id'] == 'freevideo/picky')['state']

    def counted(self):
        return ((host.read_state().get('freevideo/picky') or {}).get('queue_failures') or {}).get('count', 0)

    def test_what_a_node_refuses_is_no_failure_of_it_and_clears_none(self):
        run = self.picky()
        self.assertEqual({run('') for _ in range(4 * host.ERRORS_IN_A_ROW)}, {'plugin_refused'})
        self.assertEqual((self.counted(), self.state()), (0, 'enabled'))
        for failure in range(2 * host.ERRORS_IN_A_ROW):      # failures with refusals among them still stop it
            self.assertEqual((run('boom'), run('') if failure < 2 * host.ERRORS_IN_A_ROW - 1 else 'plugin_refused'), ('plugin_failed', 'plugin_refused'))
        self.assertEqual(self.state(), 'safe_mode')

    def test_a_refusal_that_changed_a_file_or_has_no_english_is_a_failure(self):
        run = self.picky()
        self.assertEqual((run('write'), self.counted()), ('plugin_failed', 1))
        self.assertEqual((run('zh'), self.counted()), ('plugin_failed', 2))
        self.assertIn('English', host.read_state()['freevideo/picky']['last_error']['error'])

    def test_one_made_for_interface_1_has_no_refuse(self):
        run = self.picky(api=1)
        self.assertEqual((run(''), self.counted()), ('plugin_failed', 1))

    def test_the_words_stay_out_of_the_log(self):
        import contextlib
        import io
        run, said = self.picky(), io.StringIO()
        with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
            self.assertEqual(run(''), 'plugin_refused')
        self.assertIn('refused', said.getvalue())
        self.assertNotIn('marmalade', said.getvalue())


if __name__ == '__main__':
    unittest.main()
