"""Top-bar system status: GPU memory, load and temperature, free disk, and an immediate stop.

Stopping ends what is generating and pauses the waiting requests; it deletes none of them.
Readings that the driver cannot give are left out of the answer rather than reported as unknown.
"""
import ctypes
import logging
import os
import threading

from .current_card import current
from .monitoring import Memory, Utilization, nvml_device


class Reader:
    """The NVML readings of the card `card` names, on demand: another card's as soon as it names another. A machine
    without NVML, and a card that is not known, answer with no GPU rows."""
    def __init__(self, open_device=nvml_device, card=current):
        self.open_device, self.card, self.lock, self.opened = open_device, card, threading.Lock(), {}

    def _open(self):
        device = self.card()
        if device is not None and device not in self.opened:
            try:
                lib, handle, _ = self.open_device(device)
                name = ctypes.create_string_buffer(96)
                label = name.value.decode('utf-8', 'replace') if lib.nvmlDeviceGetName(handle, name, 96) == 0 else ''
                self.opened[device] = (lib, handle, label)
            except (OSError, RuntimeError, ValueError, AttributeError):
                self.opened[device] = None
        return self.opened.get(device)

    def read(self):
        with self.lock:
            state = self._open()
            if state is None:
                return {}
            lib, handle, label = state
            result = {}
            if label:
                result['name'] = label
            memory = Memory()
            if lib.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory)) == 0 and memory.total and memory.used <= memory.total:
                result['memory_used'], result['memory_total'] = int(memory.used), int(memory.total)
            load = Utilization()
            if lib.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(load)) == 0 and load.gpu <= 100:
                result['utilization'] = int(load.gpu)
            degrees = ctypes.c_uint()
            if lib.nvmlDeviceGetTemperature(handle, 0, ctypes.byref(degrees)) == 0 and 0 < degrees.value < 150:
                result['temperature'] = int(degrees.value)
            return result


class Gate:
    """Holds the waiting requests back while paused; the running one is not touched."""
    def __init__(self):
        self.paused = False
        self.changed = threading.Event()

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False
        self.changed.set()
        self.changed.clear()

    def hold(self, timeout):
        """True when a paused queue spent the wait, so the caller reports nothing to run."""
        if not self.paused:
            return False
        self.changed.wait(1.0 if timeout is None else min(timeout, 1.0))
        return True


def disk_free(path):
    from .disk_space import free_bytes
    try:
        free = free_bytes(path)
    except (OSError, ValueError):
        return None
    return int(free) if isinstance(free, (int, float)) and free >= 0 else None


def system_memory():
    """{'ram_used', 'ram_total'} of this computer, or nothing. What could be had at once is not counted as used: a model file
    that is only mapped is let go of when another program needs the room."""
    from . import system
    try:
        total, free = system.system_memory()['total_bytes'], system.effective_available()
    except Exception:       # a reading only: never what ends the answer
        return {}
    if not isinstance(total, int) or not isinstance(free, int) or total <= 0:
        return {}
    return {'ram_used': total - max(0, min(free, total)), 'ram_total': total}


def snapshot(reader, root, busy, paused, local=True, cards_missed=False, output=None):
    """local: the request came from this machine; others (the LAN) see only how much of the card another program
    held, never its name or pid. cards_missed: the multi-GPU queue did not start because not every card was read when
    FreeVideo started, so it works on one card until a restart (the Run status panel says so)."""
    result = {'busy': bool(busy), 'paused': bool(paused)}
    if cards_missed:
        result['cards_missed'] = True
    result.update(reader.read())
    result.update(system_memory())
    free = disk_free(root)
    if free is not None:
        result['disk_free'] = free
    try:
        from .performance import reading
        result['performance'] = reading(busy, output_directory=output)
    except Exception:
        pass
    try:
        from . import server_mode
        # Why the video or picture models last left the card, newest last.
        events = server_mode.releases()
        if not local:
            for event in events:
                others = event.pop('other_programs', None)
                if isinstance(others, list):
                    event['other_programs_gpu_bytes'] = [other.get('gpu_bytes') for other in others]
        result['model_releases'] = events
    except Exception:
        pass
    return result


def cards_missed(server):
    """The multi-GPU queue fell back to one card because the cards could not all be read at startup
    (engine_pool._single); not when multi-GPU was switched off."""
    fallback = getattr(server, '_freevideo_pool_fallback', None)
    return isinstance(fallback, dict) and fallback.get('reason') in ('no_card_read', 'one_card')


def from_this_machine(request):
    """A request made on this machine itself, not one the LAN access proxy forwarded from another device."""
    from .proxy_identity import HEADER
    return request.remote in ('127.0.0.1', '::1') and HEADER not in request.headers


def register():
    from aiohttp import web
    import asyncio
    from . import host
    folder_paths = host.folders()
    server = host.server()
    if server is None or getattr(server, '_freevideo_monitor', None) is not None:
        return
    reader, gate = Reader(), Gate()
    server._freevideo_monitor = gate
    root = folder_paths.base_path

    def running():
        queue = server.prompt_queue  # None only on the page service without its prompt routes: nothing runs
        return queue.get_current_queue()[0] if queue is not None else []

    def busy():
        return bool(running())

    def reply(value, status=200):
        return web.json_response(value, status=status, headers={'Cache-Control': 'no-store'})

    @server.routes.get('/freevideo/monitor')
    async def read(request):
        return reply(await asyncio.to_thread(snapshot, reader, root, busy(), gate.paused, from_this_machine(request),
                                             cards_missed(server), folder_paths.get_output_directory()))

    @server.routes.post('/freevideo/monitor/stop')
    async def stop(request):
        gate.pause()
        queue = server.prompt_queue
        for row in running():
            queue.cancel(row[1])
        from . import comfy_chain
        runner = comfy_chain.RUNNER
        if runner is not None:
            with runner.lock:
                active = [key for key, row in runner.records.items() if row['state'] in ('queued', 'running')]
            for key in active:
                try:
                    runner.cancel(key)
                except Exception:
                    logging.getLogger(__name__).warning('Could not stop chain %s', key, exc_info=True)
        return reply({'paused': True})

    @server.routes.post('/freevideo/monitor/resume')
    async def resume(request):
        gate.resume()
        return reply({'paused': False})
