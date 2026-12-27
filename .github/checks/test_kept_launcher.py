"""Restart and Stop by the launcher's own controller, with the real page service: after Restart the videos in line are there again, in
their order, and after Stop or Exit nothing comes back and nothing of them is left on the disk.

test_kept_service.py, beside this file, ends the service itself; here the launcher does it. Only the making of a video is a stand-in.
Not shown: the key in the window."""
import time

import test_kept_service as service
from freevideo_engine import kept_queue
from freevideo_engine.comfy_launcher_runtime import Controller


class LauncherTests(service.RealServiceTests):
    def controller(self, process):
        """As the launcher holds a FreeVideo it has started."""
        one = Controller(service.SOURCE)
        self.addCleanup(one.stop_owned_server, again=True)
        one.selection = dict(root=str(self.root), engine=str(self.root / 'home'), source=str(service.SOURCE), url=self.url, ready=True)
        one.server, one.server_url, one.server_address = process, self.url, self.url
        one.state = dict(status='open', url=self.url)
        return one

    def press(self, controller, *again):
        controller.run('stop_engine', *again)
        self.until(lambda: not controller.busy, 40)
        self.assertEqual((controller.state['status'], controller.state.get('error')), ('ready', None))
        self.assertIsNone(controller.server)

    def send(self, *names):
        for name in names:
            self.ask('/prompt', prompt=service.graph(name), prompt_id='id-' + name, client_id='page-1', extra_data={})

    def kept(self):
        where = kept_queue.folder(self.root / 'output')
        return sorted(path.name for path in where.glob('*') if path.name.startswith(kept_queue.FILE) or path.name == kept_queue.MARK)

    def test_restart_brings_the_line_back(self):
        process = self.start()
        self.send('one', 'two', 'three')
        self.until(lambda: self.started() == ['one'])
        self.press(self.controller(process), True)
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.kept(), sorted([kept_queue.FILE, kept_queue.MARK]))
        self.start()
        self.assertEqual(self.line(), ['id-one', 'id-two', 'id-three'])
        self.until(lambda: self.started() == ['one', 'one'])
        for name in ('one', 'two', 'three'):
            (self.root / ('end-' + name)).touch()
        self.until(lambda: not self.line())
        self.assertEqual(self.started(), ['one', 'one', 'two', 'three'])

    def test_after_stop_nothing_comes_back(self):
        process = self.start()
        self.send('one', 'two')
        self.until(lambda: self.started() == ['one'])
        self.press(self.controller(process))
        self.assertIsNotNone(process.poll())
        self.assertEqual(self.kept(), [])
        said = self.started()
        self.start()
        self.assertEqual(self.line(), [])
        time.sleep(2)
        self.assertEqual(self.started(), said)

    def test_exit_after_a_restart_that_did_not_come_to_its_end_gives_the_line_up(self):
        process = self.start()
        self.send('one', 'two')
        self.until(lambda: self.started() == ['one'])
        controller = self.controller(process)
        self.press(controller, True)
        self.assertEqual(self.kept(), sorted([kept_queue.FILE, kept_queue.MARK]))
        controller._give_up_restart()
        self.assertEqual(self.kept(), [])
        self.start()
        self.assertEqual(self.line(), [])


for name in dir(service.RealServiceTests):          # its cases are run from its own file
    if name.startswith('test_'):
        setattr(LauncherTests, name, None)
