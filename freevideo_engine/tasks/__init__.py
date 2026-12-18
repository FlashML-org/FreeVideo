"""The unified task interface: one way to submit, follow, cancel and collect any generation.

Pages, the remote gateway and later the ComfyUI adapter all submit a versioned request document with
named fields and get back a task object with a fixed set of fields. Tasks live in the engine's durable
job store (agent/jobs.py), so a restart does not lose them. On by default since 0.7.0, with the Agent features it
lives in (FREEVIDEO_AGENT); FREEVIDEO_TASK_API=0 (or false, no, off) turns it off: no task routes, no queue feed, and
the Agent's job store keeps no shared GPU activity register.
"""
import os

SWITCH = 'FREEVIDEO_TASK_API'


def enabled(environ=None):
    """On by default; only FREEVIDEO_TASK_API=0/false/no/off explicitly turns it off."""
    value = (os.environ if environ is None else environ).get(SWITCH, '')
    return value.strip().lower() not in ('0', 'false', 'no', 'off')
