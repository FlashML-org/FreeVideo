"""Native staged process ownership with tiny CPU fixtures, not generation capacity."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import psutil

from freevideo_engine import macos_process_host
from freevideo_engine.geometry import geometry
from freevideo_engine.two_pass import plan

SOURCE = Path(os.environ.get('FREEVIDEO_STAGE_TEST_SOURCE', Path(__file__).resolve().parents[1]))

WORKER = r'''
import json, os, subprocess, sys, time
from pathlib import Path
root, request, mode = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
value = json.loads(request.read_text())
stage = value['phase']
fd = int(os.environ['FREEVIDEO_RUNTIME_LOCK_FD'])
actual, expected = os.fstat(fd), (root/'engine.lock').stat()
assert (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino)
import fcntl
with (root/'engine.lock').open('a+b') as competitor:
    try: fcntl.flock(competitor.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError: pass
    else: raise AssertionError('The controller did not retain its lease')
order = ['first-pass', 'upscale', 'refinement', 'decode']
index = order.index(stage)
if index: assert (root/(order[index-1]+'.done')).is_file()
(root/(stage+'.pid')).write_text(str(os.getpid()))
(root/(stage+'.input.json')).write_text(json.dumps(value))
print('stdout-stage:'+stage,flush=True)
print('stderr-stage:'+stage,file=sys.stderr,flush=True)
if stage == 'upscale' and mode in ('cancel','parent-death'):
    child = subprocess.Popen([sys.executable, str(root/'leaf.py'), str(root/'leaf.pid')], start_new_session=True)
    while not (root/'leaf.pid').exists(): time.sleep(.01)
    time.sleep(60)
result = dict(success=True, phase=stage, work_seconds=.01)
if stage == 'refinement' and mode == 'failure':
    result.update(success=False,error_type='RuntimeError',error_message='fixture refinement failure')
elif stage in ('first-pass','refinement'):
    # As many as the request asks for; how many that are is a matter of its plan.
    steps=value['sampling']['base_steps' if stage=='first-pass' else 'refine_steps']
    if mode=='short' and stage=='refinement': steps-=1
    result.update(sampling=dict(step_seconds=[.001]*steps),load_seconds=.01,latent_save_seconds=.001)
    (root/('first-pass.pt' if stage=='first-pass' else 'latents.pt')).write_bytes(b'CPU fixture')
elif stage == 'upscale': result['upscale'] = dict(stage_seconds=.01)
else:
    result['decode'] = dict(frames=39)
    Path(value['output']).write_bytes(b'CPU fixture; not a generated video')
Path(value['report']).write_text(json.dumps(result))
if not result['success']: raise RuntimeError(result['error_message'])
(root/(stage+'.done')).touch()
assert 'torch' not in sys.modules
'''

CONTROLLER = r'''
import json, os, sys
from pathlib import Path
from freevideo_engine import macos_generate, processes
root, mode = Path(sys.argv[1]), sys.argv[2]
(root/'controller.pid').write_text(str(os.getpid()))
original = processes.run
def fixture(command, **options):
    assert command[1:3] == ['-m','freevideo_engine.macos_stages']
    return original([sys.executable, str(root/'worker.py'), str(root), command[-1], mode], **options)
processes.run=fixture
assert 'torch' not in sys.modules
macos_generate.worker(json.loads((root/'request.json').read_text()))
assert 'torch' not in sys.modules
'''


@unittest.skipUnless(sys.platform == 'darwin', 'Native Mac stage process ownership required')
class MacStageProcessTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='FreeVideo 分阶段 ')))
        (self.root/'worker.py').write_text(WORKER)
        (self.root/'controller.py').write_text(CONTROLLER)
        (self.root/'leaf.py').write_text(
            'import os,signal,sys,time\nfrom pathlib import Path\n'
            'signal.signal(signal.SIGTERM,signal.SIG_IGN)\n'
            'Path(sys.argv[1]).write_text(str(os.getpid()))\ntime.sleep(60)\n')
        canvas = geometry(512, 512, frames=39)
        self.request = dict(phase='engine', output=str(self.root/'video.mp4'), artifacts=str(self.root),
            seed=71, canvas=canvas, sampling=plan(canvas, True),
            resources=dict(allocator_bytes=3*2**30,allocator_capacity_bytes=4*2**30,reserve_bytes=2*2**30))
        (self.root/'request.json').write_text(json.dumps(self.request))
        self.env = dict(os.environ, FREEVIDEO_HOME=str(self.root), FREEVIDEO_LOCK_PATH=str(self.root/'engine.lock'),
                        PYTHONPATH=str(SOURCE), PYTHONUNBUFFERED='1')
        for name in ('FREEVIDEO_RUNTIME_LOCK_FD','FREEVIDEO_RUNTIME_LOCK_HANDLE'):
            self.env.pop(name,None)

    def launch(self, mode):
        stream = self.enterContext((self.root/'engine.log').open('w'))
        return subprocess.Popen(macos_process_host.command(
            [sys.executable,str(self.root/'controller.py'),str(self.root),mode], ()),
            env=self.env,start_new_session=True,stdout=stream,stderr=subprocess.STDOUT)

    def wait_for(self, predicate, seconds=25):
        until=time.monotonic()+seconds
        while not predicate():
            if time.monotonic()>until:
                self.fail('Native stage did not settle: '+(self.root/'engine.log').read_text()[-4000:])
            time.sleep(.03)

    def assert_released(self):
        observed=[int(path.read_text()) for path in self.root.glob('*.pid')]
        def alive(pid):
            try: return psutil.Process(pid).status()!=psutil.STATUS_ZOMBIE
            except psutil.NoSuchProcess: return False
        self.wait_for(lambda:not any(alive(pid) for pid in observed))
        import fcntl
        with (self.root/'engine.lock').open('a+b') as lock:
            fcntl.flock(lock.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)

    def test_real_sequential_children_preserve_streams_and_release_the_lease(self):
        with self.launch('success') as process:
            try: self.assertEqual(process.wait(timeout=30),0,(self.root/'engine.log').read_text())
            finally: macos_process_host.stop(process,grace=.1)
        result=json.loads((self.root/'video.engine.json').read_text())
        self.assertTrue(result['success'])
        stages=['first-pass','upscale','refinement','decode']
        pids=[int((self.root/(stage+'.pid')).read_text()) for stage in stages]
        self.assertEqual(len(set(pids)),4)
        log=(self.root/'engine.log').read_text()
        for stage in stages:
            self.assertIn('stdout-stage:'+stage,log)
            self.assertIn('stderr-stage:'+stage,log)
            request=json.loads((self.root/(stage+'.input.json')).read_text())
            for field in ('seed','resources','canvas','sampling'):
                self.assertEqual(request[field],self.request[field])
        self.assert_released()

    def test_a_video_that_lacks_one_step_is_not_taken_for_a_whole_one(self):
        with self.launch('short') as process:
            try: self.assertNotEqual(process.wait(timeout=30),0)
            finally: macos_process_host.stop(process,grace=.1)
        self.assertFalse(json.loads((self.root/'video.engine.json').read_text())['success'])
        self.assertIn('did not produce the complete requested video',(self.root/'engine.log').read_text())
        self.assert_released()

    def test_failed_child_stops_the_plan_and_preserves_its_error(self):
        with self.launch('failure') as process:
            try: self.assertNotEqual(process.wait(timeout=30),0)
            finally: macos_process_host.stop(process,grace=.1)
        result=json.loads((self.root/'video.engine.json').read_text())
        self.assertFalse(result['success'])
        self.assertEqual(result['phase'],'refinement')
        self.assertEqual(result['stages']['refinement']['error_message'],'fixture refinement failure')
        self.assertFalse((self.root/'decode.pid').exists())
        self.assertTrue((self.root/'first-pass.pt').exists())
        self.assert_released()

    def interrupted(self, mode, sig):
        with self.launch(mode) as process:
            try:
                self.wait_for(lambda:(self.root/'leaf.pid').exists())
                time.sleep(.25)  # Allow the watcher to observe the separate session.
                os.kill(int((self.root/'controller.pid').read_text()),sig)
                self.assertNotEqual(process.wait(timeout=25),0)
                self.assert_released()
            finally: macos_process_host.stop(process,grace=.1)
        self.assertFalse((self.root/'refinement.pid').exists())
        self.assertFalse((self.root/'decode.pid').exists())
        if sig==signal.SIGTERM:
            result=json.loads((self.root/'video.engine.json').read_text())
            self.assertFalse(result['success'])
            self.assertTrue(result['cancelled'])

    def test_cancel_cleans_stubborn_separate_session_descendant(self):
        self.interrupted('cancel',signal.SIGTERM)

    def test_controller_death_cleans_descendants_and_releases_lease(self):
        self.interrupted('parent-death',signal.SIGKILL)


if __name__=='__main__':
    unittest.main()
