"""The GPU steward: the one place that makes room on the card before GPU work starts.

Before this, each service carried its own copy of the same steps (stop the idle compile, stop the warm-ups, give
back an idle picture worker, unload the host's own models), each in a slightly different order. They are here
now, one list per kind of work, in the order each service used, so every service makes room exactly as before:

    STEWARD.make_room(kind, server=..., ...)    the services call this right before their own GPU work
    STEWARD.hand_over()                         a video, at the moment it takes the card
    STEWARD.prepare(kind, task)                 the task queue (tasks/activity.py), before a queued task starts
    STEWARD.idle()                              the task queue, when it has nothing left
    STEWARD.keeps(staying, coming, ...)         the one residency budget: whether a kept model stays beside work
    STEWARD.room(kind, device)                  what the card holds, whose it is, and what work of a kind can take (card_room.py)

Models stay resident: nothing here unloads a model that the next job does not need room for, and when the queue
empties the models that made room are asked to come back (rewarm.py), still only into room that is free. Whether
a kept picture model stays while a video runs, and whether the video models stay while a picture is made, is
asked here (keeps), read off the same card and written to the same record (server_mode.note_keep).

No model belongs to a host: the steward manages every model there is, its own.
"""
import logging

_LOG = logging.getLogger(__name__)

# What each kind of work stops before it starts, in order. 'video' is a video request before it is placed;
# 'upscale' the 4K upscale, whose small model leaves pictures, prompt help, music and sound separation their models;
# 'part' a video of a model that runs in a process of its own (video_part), which gets the whole card;
# 'audio' is music, sound separation and dubbing; 'setup' is a model install that only needs engine.lock.
STEPS = dict(
    video=('compile_final', 'video_warm', 'vlm_prestart', 'image_prestart', 'music', 'stems'),
    upscale=('compile_final', 'video_warm'),
    part=('compile_final', 'video_warm', 'vlm_prestart', 'image_prestart', 'music', 'stems', 'prewarm', 'idle_encoder', 'image_worker', 'resident'),
    image=('compile_before_warm', 'video_busy', 'prewarm', 'video_warm', 'idle_encoder'),
    audio=('compile', 'image_worker', 'video_busy', 'prewarm', 'idle_encoder'),
    vlm=('compile', 'image_worker', 'video_busy', 'prewarm', 'video_warm', 'idle_encoder'),
    setup=('compile', 'image_worker'),
)

# (card, host) bytes free beside a kept picture model with which each kind of work runs exactly as on an empty card: the
# prompt model whole in its stored precision with pictures or frames to read, music with every part resident. With less,
# the picture model goes first, as before. An install needs neither.
GiB = 2 ** 30
ROOM = dict(vlm=(14 * GiB, 14 * GiB), audio=(21 * GiB, 16 * GiB), setup=(0, 2 * GiB))


class Steward:
    def __init__(self):
        self.server = None

    def attach(self, activity, server=None):
        """Become the steward of a task queue's activity register."""
        self.server = server
        activity.steward = self

    # The services ---------------------------------------------------------------------------------------
    def make_room(self, kind, *, server=None, video=None, video_busy=None, busy='busy', join=None,
                  cancelled=None, on_wait=None):
        """Stop what holds the card or engine.lock before ``kind`` work starts, as that service always did.

        ``server`` is the host's server object (None outside it); ``video`` the plan of a plain video, so an idle
        picture model that fits beside it stays; ``video_busy`` an extra "a video is running" check. Raises
        BlockingIOError(busy), the service's own busy code, while a video generates.
        ``join``, ``cancelled`` and ``on_wait`` go to the warm-up's stop: a video whose geometry (``join``) is the video
        model preload under way waits for it instead of stopping it (video_warm.VideoWarmer.stop)."""
        server = self.page_server(server)
        if kind != 'part':
            self._video_part(server, video, busy)
        for step in STEPS[kind]:
            if step == 'video_busy':
                from .resident_process import OWNER
                if (video_busy is not None and video_busy()) or OWNER.active:
                    raise BlockingIOError(busy)
            elif step == 'video_warm':
                self._video_warm(server, video, join=join, cancelled=cancelled, on_wait=on_wait)
            elif step == 'image_worker':
                self._image_worker(server, video, room=ROOM.get(kind))
            else:
                getattr(self, '_' + step)(server, video)

    def page_server(self, server=None):
        """The server the work is asked of: the one given, else FreeVideo's own page service in this process (None in a
        worker or the engine's command line). The services pass nothing; the steward knows where it is."""
        if server is not None:
            return server
        from . import host
        return host.server(load=False)

    # Steps that are this work's own, so it must not stop them when it gives the card over to itself.
    OWN = dict(video=('video_busy', 'resident'), image=('image_worker',), vlm=('video_busy',))

    def give_card(self, kind, *, server=None):
        """After ``kind`` work ran out of memory: let go of everything on the card that is not its own (the idle
        compile, warm-ups, idle encoder, the picture worker, the resident video worker with every model it holds) so
        that it runs again alone. Raises BlockingIOError while another video holds the card."""
        done = set(self.OWN.get(kind, ()))
        self._video_part(server, None, 'busy')
        for step in STEPS['audio'] + ('video_warm', 'resident'):
            if step in done:
                continue
            done.add(step)
            if step == 'video_busy':
                from .resident_process import OWNER
                if self.video_ahead(server, begun=True) or OWNER.active:
                    raise BlockingIOError('busy')
            elif step == 'video_warm':
                self._video_warm(server, None)
            else:
                getattr(self, '_' + step)(server, None)

    # The reading ---------------------------------------------------------------------------------------------
    def holders(self, server=None):
        """The processes of ours that may hold card memory, as card_room.Holder. A service that is not there, or was never
        opened, holds nothing; asking starts and stops nothing."""
        from .card_room import Holder
        found = []

        def add(name, process, idle):
            pid = getattr(process, 'pid', None)
            if type(pid) is int and process.poll() is None:
                found.append(Holder(name, pid, bool(idle)))

        def ask(name, look):
            try:
                add(name, *look())
            except Exception:  # noqa: BLE001 - a reading must not end the work it is made for
                _LOG.debug('Could not ask what %s holds on the card', name, exc_info=True)

        def video():
            from .resident_process import OWNER
            return OWNER.process, not OWNER.active

        def image():
            service = getattr(self.page_server(server), '_freevideo_image_gen', None)
            return getattr(service, 'process', None), service is not None and not service.busy()

        def prompt():
            service = getattr(self.page_server(server), '_freevideo_prompt_vlm', None)
            return getattr(service, 'process', None), False

        def sound(name):
            import sys
            module = sys.modules.get('%s.%s.service' % (__package__, name))      # one never used is not loaded for this
            return getattr(getattr(module, 'ACTIVE', None), 'process', None), False

        def compiling():
            from .background_compile import COMPILE
            return COMPILE.process, True

        def part():
            from .video_part import PART
            return PART.process, not PART.active
        for name, look in dict(video=video, image=image, prompt=prompt, music=lambda: sound('music'),
                               stems=lambda: sound('stems'), compile=compiling, part=part).items():
            ask(name, look)
        return found

    def room(self, kind, device=None, *, server=None):
        """(card_room.Room, the bytes work of ``kind`` can take) of the card now; (None, None) where it cannot be read."""
        import os
        from . import card_room
        found = card_room.read(device, self.holders(server), page=os.getpid())
        return (found, found.available(kind)) if found is not None else (None, None)

    def tell(self, environment, *, server=None):
        """Lets a process about to be started with this environment read the card by the same rules (card_room.told)."""
        from . import card_room
        card_room.tell(environment, self.holders(server))

    def hand_over(self):
        """A video takes the card: warm-ups stop. Returns what a warm-up had placed, so the video uses it."""
        from .encoder_prewarm import IDLE
        from .resident_process import OWNER
        cpu_prewarm = IDLE.stop()
        gpu_prewarm = OWNER.stop_prewarm()
        return gpu_prewarm or cpu_prewarm or {}

    # The task queue (tasks/activity.py) ---------------------------------------------------------------------
    def prepare(self, kind, task):
        """Before a queued task's GPU work: make room as its service will, without refusing. A video leaves the
        picture model and the warm-up to its own start, which knows the plan and whether it waits for the video model
        preload under way; the service repeats any step that is still owed."""
        steps = dict(video='video', image='image', vlm='vlm', audio='audio').get(kind)
        if steps is None:
            return
        try:
            if steps == 'video':
                for step in STEPS['video']:
                    if step not in ('image_prestart', 'video_warm'):
                        getattr(self, '_' + step)(self.server, None)
            else:
                self.make_room(steps, server=self.server)
        except BlockingIOError:
            pass   # the queue keeps the turns; the service refuses or waits as before
        _LOG.debug('Made room for %s task %s', kind, task)

    def idle(self):
        """The queue has nothing left: models that made room look for it again now rather than at their next poll."""
        from . import rewarm
        rewarm.nudge()

    def video_busy(self, server=None):
        """Whether a video runs or waits where work in this process would meet it: what the picture service, the
        prompt model, dubbing and setup ask before they start. The GPU activity register answers, except under a
        scheduler for several cards, whose queue holds the videos of every card: there only this process's own
        queue is asked, as these services always did, so they go on beside a video on another card."""
        from .gpu_probes import own_queue
        own = own_queue(server) if server is not None else None
        if own is not None:
            return own
        from .tasks.activity import ACTIVITY
        return ACTIVITY.busy('video')

    def video_ahead(self, server=None, *, begun=False):
        """Whether work that needs the card waits for a video: not for one that only waits for what other programs hold (card_wait).
        `begun`: asked again by work that began meanwhile. What changes the installation asks video_busy."""
        from .card_wait import aside
        return not aside(begun) and self.video_busy(server)

    # The residency budget ----------------------------------------------------------------------------------
    def keeps(self, staying, coming, *, pids=(), video=None, machine=None, files=0):
        """Whether the kept ``staying`` models stay on the card while ``coming`` works; the answer is recorded.

        image beside video: ``pids`` are the kept picture worker's processes and ``video`` the request
        (width, height, seconds, ...); it stays when the planner places that video the same with what the worker
        holds on the card and in host memory as without it. The video models that wait on the card count as free there.
        video beside image: ``files`` are the bytes of the picture model's files; the video models stay when the
        card (``machine['gpu_uuid']``) has room for them and the picture's reserve beside everything on it now."""
        from . import server_mode
        if (staying, coming) == ('image', 'video'):
            try:
                from .background_room import Gpu
                from .comfy_capabilities import _machine_context
                from .other_usage import _rss, fits_beside
                # machine.json keeps the card and host totals only in its setup plan; the planner needs them, as
                # the capabilities route reads them.
                machine = _machine_context()
                gpu = Gpu(machine.get('gpu_uuid'))
                try:
                    rows = gpu.processes()
                    memory = gpu.memory()
                finally:
                    gpu.close()
                if memory is None:
                    return False
                card_free = memory[1] - memory[0]
                if rows is None or any(rows.get(pid) is None for pid in pids if pid in rows):
                    return False
                vram = sum(rows[pid] for pid in pids if pid in rows)
                # What the waiting video worker holds is the coming video's own: it uses those models again, or lets them go first.
                card_free += self._waiting_video(rows)
                from .background_room import available_memory
                fits = fits_beside(machine, vram, _rss(pids), free=(card_free, available_memory()), **video)
            except Exception:  # an unreadable card or plan keeps the earlier behaviour: the picture worker goes
                _LOG.warning('[FreeVideo] Could not plan the video beside the picture model', exc_info=True)
                return False
            server_mode.note_keep('image', fits, reason='video_start', card_bytes=vram, free=card_free)
            return fits
        if (staying, coming) == ('video', 'image'):
            from .image_gen import keep
            from .resident_process import gpu_memory
            memory = gpu_memory((machine or {}).get('gpu_uuid'))
            if not memory:
                return False
            need = files + keep.RESERVE_BYTES
            keeps = files > 0 and memory[1] - memory[0] >= need
            server_mode.note_keep('image', keeps, free=memory[1] - memory[0], need=need)
            return keeps
        raise ValueError('No residency rule for %s beside %s' % (staying, coming))

    @staticmethod
    def _waiting_video(rows):
        """The card bytes of the models in the waiting video worker, from a reading of the card's processes (pid: bytes)."""
        from .background_room import family
        from .resident_process import OWNER, PRELOAD_CONTEXT_BYTES
        process = OWNER.process
        if OWNER.active or process is None or process.poll() is not None:
            return 0
        held = [rows[pid] for pid in family(process.pid) if rows.get(pid)]
        return max(0, sum(held) - PRELOAD_CONTEXT_BYTES)        # the process and its card context stay

    # The steps --------------------------------------------------------------------------------------------
    @staticmethod
    def _video_part(server, video, busy):
        # The process of another video model holds the card and much of the memory between its videos.
        from .video_part import PART
        if PART.active:
            raise BlockingIOError(busy)
        PART.release_idle()

    @staticmethod
    def _compile(server, video):
        from .background_compile import COMPILE
        COMPILE.stop()

    @staticmethod
    def _compile_before_warm(server, video):
        from .background_compile import COMPILE
        from . import video_warm
        # A lease the video warm-up holds is not waited for: the warm-up is stopped by a later step.
        COMPILE.stop(lease_held=video_warm.lease_held)

    @staticmethod
    def _compile_final(server, video):
        from .background_compile import COMPILE
        from . import video_warm
        # Returns once the idle compile released the GPU and the engine lease; a lease the warm-up holds is not
        # waited for, as the warm-up is stopped (or joined) by the next step.
        COMPILE.stop(final=True, lease_held=video_warm.lease_held)

    @staticmethod
    def _video_warm(server, video, join=None, cancelled=None, on_wait=None):
        from . import video_warm
        # A warm-up gives the lease back; the worker and the encoder it placed stay for what comes next. A video with
        # the geometry of the video model preload under way (join) waits for it instead.
        video_warm.stop(join=join, cancelled=cancelled, on_wait=on_wait)

    @staticmethod
    def _prewarm(server, video):
        from .resident_process import OWNER
        OWNER.stop_prewarm()

    @staticmethod
    def _resident(server, video):
        # Stopping a warm-up leaves what it placed (the text encoder, the video model) in the resident worker.
        from .resident_process import OWNER
        OWNER.release_idle('memory')

    @staticmethod
    def _idle_encoder(server, video):
        from .encoder_prewarm import IDLE
        IDLE.stop()

    @staticmethod
    def _image_worker(server, video, room=None):
        # An image worker that is only waiting out its idle time still holds the engine lease, except with
        # co-residency: there it stays where ``room`` is free beside it.
        try:
            from .image_gen.service import release_idle_worker
            release_idle_worker(server, **(dict(room=room) if room is not None else {}))
        except Exception:  # noqa: BLE001 - the work runs whether or not the image option is installed
            pass

    @staticmethod
    def _vlm_prestart(server, video):
        from .prompt_vlm.service import stop_prestart_for_generation
        stop_prestart_for_generation(server)

    def _image_prestart(self, server, video):
        try:   # the image option must never keep a video from starting
            from .image_gen.service import stop_prestart_for_generation
            # An idle picture model stays when the planner places this video the same beside it. Only a video
            # planned here keeps it through the hand-over: server mode's keep without a plan (video None) does not.
            stop_prestart_for_generation(server, video=video)
        except Exception as error:  # noqa: BLE001
            _LOG.warning('[FreeVideo] Could not stop image generation before the video: %s', error)

    @staticmethod
    def _music(server, video):
        try:   # nor music for a cut, which composes again after the video
            from .music.service import stop_for_generation
            stop_for_generation(server)
        except Exception as error:  # noqa: BLE001
            _LOG.warning('[FreeVideo] Could not stop music before the video: %s', error)

    @staticmethod
    def _stems(server, video):
        try:   # nor splitting a clip's sound, which starts again after the video
            from .stems.service import stop_for_generation
            stop_for_generation(server)
        except Exception as error:  # noqa: BLE001
            _LOG.warning('[FreeVideo] Could not stop sound separation before the video: %s', error)


STEWARD = Steward()
