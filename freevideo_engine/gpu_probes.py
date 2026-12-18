"""What the GPU activity register asks of the page's queue, the picture service and the prompt model.

The page's queue is where videos wait, so watch() puts it, with the picture service and the prompt model, on the GPU
activity register (tasks/activity.py); the services ask the register, never the queue."""


def queue_busy(server):
    """A video runs or waits in the host's queue (the page's scheduler when it has one). What the paused queue
    holds is not counted (tasks/queue_hold.at_work)."""
    from .tasks import queue_hold
    front = getattr(server, '_freevideo_front', None)
    running, pending = front.current_queue() if front is not None else server.prompt_queue.get_current_queue()
    return queue_hold.at_work(server, running, pending)


def own_queue(server):
    """Under the page's scheduler for several cards: whether a video runs or waits in this process's own queue.
    None without that scheduler (one queue holds every video, and the register answers)."""
    if getattr(server, '_freevideo_front', None) is None:
        return None
    from .tasks import queue_hold
    running, pending = server.prompt_queue.get_current_queue()
    return queue_hold.at_work(server, running, pending)


def watch(server, activity=None):
    """Put the host's queue, the picture service and the prompt model on the GPU activity register. The Agent's
    queue (agent/jobs.old_checks) puts the same checks by the same names, so each is asked once. Returns what takes
    them off again."""
    if server is None:
        return lambda: None
    if activity is None:
        from .tasks.activity import ACTIVITY as activity

    def image_busy():
        from .image_gen.service import get_service
        service = get_service(server)
        return service is not None and service.busy()

    def vlm_busy():
        service = getattr(server, '_freevideo_prompt_vlm', None)
        return service is not None and service.busy()

    removers = [activity.probe('video', lambda: queue_busy(server), name='queue_busy'),
                activity.probe('image', image_busy, name='image_busy'),
                activity.probe('vlm', vlm_busy, name='vlm_busy')]

    def remove():
        for remover in removers:
            remover()
    return remove
