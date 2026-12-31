"""What a video read from the disk and wrote to it, as its page says it.

Each stage's worker is watched while it runs (ram.ProcessMemory), with the counters the system keeps of a process: on Linux what went to and
came from the disk, on Windows everything a process read and wrote, also what was still in memory. A Mac keeps none."""
import sys

CACHED = sys.platform == 'win32'


def said(read, written):
    """The two as a video keeps them. `disk_cached`: what came from memory is in them, so they are not the disk's alone."""
    return dict(disk_read=read, disk_written=written, **(dict(disk_cached=True) if CACHED else {}))


def _number(value):
    return value if type(value) is int and value >= 0 else None


def _stage(resources):
    """(read, written) of one stage, or None. A worker that is kept had read for earlier videos too: that is not this one's."""
    ram = resources.get('ram') if isinstance(resources, dict) else None
    if not isinstance(ram, dict):
        return None
    found = [_number(ram.get('process_tree_disk_%s_bytes' % way)) for way in ('read', 'write')]
    if None in found:
        return None
    earlier = ram.get('process_tree_earlier_disk_bytes')
    if not isinstance(earlier, (list, tuple)) or len(earlier) != 2 or None in map(_number, earlier):
        earlier = 0, 0
    return tuple(max(0, now - before) for now, before in zip(found, earlier))


def of_request(report):
    """{disk_read, disk_written} in bytes (said), of a finished request's report: its prompt, its LoRAs and every attempt at the video, also one
    that failed. Nothing where one of the attempts was not counted: a part of it would say less than there was."""
    attempts = report.get('resource_attempts')
    attempts = [row.get('resources') if isinstance(row, dict) else None for row in attempts] if isinstance(attempts, list) and attempts else [report.get('resources')]
    made = [_stage(row) for row in attempts]
    if None in made:
        return {}
    rows = made + [row for row in map(_stage, (report.get('encoding_resources'), report.get('lora_resources'))) if row]
    return said(sum(row[0] for row in rows), sum(row[1] for row in rows))
