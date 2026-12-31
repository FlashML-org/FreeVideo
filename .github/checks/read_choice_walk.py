"""The choice between the two ways of reading weight blocks, as the engine makes it: with much free memory, with little, and with much again.

    python read_choice_walk.py <source> <folder for the temporary files>

A made-up model of twelve blocks, each a file of its own, is read again and again by the engine's own reader, without a graphics card. Nothing
of the reader is replaced: the free memory it goes by is the computer's own, made scarce by a second process that holds some of it
(read_ways.py beside this file) and gives it back. What a reader has mapped by then it goes on reading from memory for as long as 1.5 GiB stay
free, so that nothing is chosen: two passes of the first reader show that. The choice is seen with a reader that begins while memory is
scarce, as a video does. Red is: a block that is not the bytes of its file, a way that is never chosen, one that is
chosen and never measured against the other again, or a memory that did not change, so that nothing was tried. How fast each way is, is only
printed. Nothing of the system is changed."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import zlib

import read_ways

GIB, BLOCKS, BIG = 1 << 30, 12, 256 << 20
LEAVE = 1.3             # GiB that stay free when memory is scarce: less than the reader wants before it keeps a block mapped
SCARCE = 2.4            # and never more than this in any pass with little memory: the twelve blocks need 3.5 to stay in it
AGAIN = 2               # so many times the way that was not chosen has to be measured again
MOST, MINUTES = 40, 12  # passes over the model with little memory, and the end of everything
wrong = []


def free():
    """Bytes of memory that are free for this check. Anywhere but on a Windows machine that is thrown away it is what is left of this
    group of processes' own limit, and without a limit nothing is held: the computer is somebody's."""
    if read_ways.WINDOWS:
        if os.environ.get('GITHUB_ACTIONS') != 'true' or os.environ.get('RUNNER_ENVIRONMENT') != 'github-hosted':
            raise SystemExit('This takes nearly all memory: only on a machine that is thrown away.')
        return read_ways.counters()[0]
    group = Path('/sys/fs/cgroup' + open('/proc/self/cgroup').read().strip().partition('::')[2])
    limit = (group / 'memory.max').read_text().strip()
    if limit == 'max' or int(limit) > 8 * GIB:
        raise SystemExit('This takes nearly all memory: only within a limit of its own, of at most 8 GiB.')
    stat = dict(line.split() for line in (group / 'memory.stat').read_text().splitlines())
    return int(limit) - int((group / 'memory.current').read_text()) + int(stat['inactive_file']) + int(stat['active_file'])


def judge(good, what):
    print('PASS' if good else 'FAIL', what, flush=True)
    if not good:
        wrong.append(what)


def write(folder):
    """The files, and what the reader has to give back for each block: {number: {name: checksum}}."""
    import torch
    from safetensors.torch import save_file
    noise, sums, paths = torch.Generator().manual_seed(5), {}, []
    base = torch.randint(-128, 127, (BIG + 12345,), dtype=torch.int8, generator=noise)
    for number in range(BLOCKS):
        base[::4096] = number + 1       # another block has other bytes in every page
        tensors = {'big': base, 'scale': torch.randn(333, generator=noise), 'norm': torch.randn(77, generator=noise).to(torch.bfloat16),
                   'tail': torch.randint(-128, 127, (5001,), dtype=torch.int8, generator=noise)}
        paths.append(folder / ('%02d.safetensors' % number))
        save_file({'%d.%s' % (number, name): value for name, value in tensors.items()}, str(paths[-1]))
        sums[number] = {name: zlib.crc32(memoryview(value.view(torch.uint8).numpy())) for name, value in tensors.items()}
    layout, sizes = [], {}
    for name, value in tensors.items():
        at = sizes.get(value.dtype, 5)
        layout.append((None, name, value.dtype, at, value.numel(), tuple(value.shape)))
        sizes[value.dtype] = at + value.numel()
    return paths, sums, layout, {dtype: torch.zeros(count + 5, dtype=dtype) for dtype, count in sizes.items()}


def squeeze():
    """A second process holds all memory but LEAVE. None: there is no more than that."""
    size = int(free() - LEAVE * GIB)
    if size <= 0:
        return None
    one = subprocess.Popen([sys.executable, '-B', read_ways.__file__, 'hold', str(size)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    judge(one.stdout.readline().strip() == 'held', 'a second process holds %.1f GiB' % (size / GIB))
    return one


def let_go(one):
    if one is not None and one.poll() is None:
        one.stdin.close()
        one.wait(60)


def reader(paths):
    from freevideo_engine import streamed_weights
    source = streamed_weights.SafetensorLayers(paths, ['%d.' % number for number in range(BLOCKS)], host_views=True, beside_compute=True)
    if not read_ways.WINDOWS:       # a trial on Linux, where the reader does not choose: made as Windows makes it
        source.find_out, source.host_views, source.reads_while_loading = True, {}, True
    return source


class Walk:
    def __init__(self, source, sums, layout, planes):
        import torch
        self.source, self.sums, self.layout, self.planes, self.uint8, self.other, self.passes = source, sums, layout, planes, torch.uint8, [], 0

    def begin(self, source):
        self.source = source

    def go(self, memory):
        """One pass over the model, as one step of a video; what it came from is told by the reader's own counts."""
        source, before, left, took = self.source, self.counts(), free(), 0.
        for number in range(BLOCKS):
            for plane in self.planes.values():
                plane.zero_()
            began = time.perf_counter()
            if not source.stage_into(number, self.layout, self.planes):
                self.other.append('block %d was not read' % number)
                continue
            took += time.perf_counter() - began
            for _, name, dtype, at, count, _ in self.layout:
                if zlib.crc32(memoryview(self.planes[dtype][at:at + count].view(self.uint8).numpy())) != self.sums[number][name]:
                    self.other.append('pass %d (%s memory), block %d, %s' % (self.passes + 1, memory, number, name))
        self.passes += 1
        after = self.counts()
        row = dict(memory=memory, turn=self.passes, free_gib=round(left / GIB, 1), seconds=round(took, 2), **{name: after[name] - before[name] for name in after},
                   mapped_now=len(source.host_views or ()), choice=source.read_choice.report() if source.read_choice else None)
        print('PASS OVER', json.dumps(row), flush=True)
        return row

    def counts(self):
        source, choice = self.source, self.source.read_choice
        return dict(from_memory=source.host_view_hits, kept=source.read_stats['kept_layers'], passed=source.read_stats['passed_layers'],
                    around=choice.reads[True] if choice else 0, through=choice.reads[False] if choice else 0)


def main():
    source, folder = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve() / ('read-choice-%d' % os.getpid())
    sys.path.insert(0, str(source))
    until, first, holder = time.monotonic() + MINUTES * 60, None, None
    free()      # refuses where it must not run, before anything is written
    if shutil.disk_usage(folder.parent).free < 3 * BLOCKS * BIG:
        judge(False, 'there is room for the files')
        return True
    folder.mkdir()
    try:
        paths, sums, layout, planes = write(folder)
        walk = Walk(reader(paths), sums, layout, planes)
        much = [walk.go('much') for _ in range(3)]
        judge(much[-1]['from_memory'] + much[-1]['kept'] == BLOCKS, 'with much memory the blocks stay in it')
        first = squeeze()
        for _ in range(2):
            walk.go('little, mapped before')
        walk.source.release_host_views()        # that video is over: what it had mapped is free for others, and is taken as well
        let_go(first)
        holder = squeeze()
        walk.begin(reader(paths))
        chosen, again, little = None, 0, []
        while len(little) < MOST and again < AGAIN and time.monotonic() < until:
            row = walk.go('little')
            little.append(row)
            now = {'around': True, 'cache': False}.get((row['choice'] or {}).get('chosen'))
            if chosen is not None:      # reads the other way since the pass in which one was chosen
                again += row['through' if chosen else 'around']
            if now != chosen:
                print('CHOSEN %s in pass %d' % (row['choice']['chosen'], row['turn']) + ('' if chosen is None else ', in place of the other'), flush=True)
            chosen = now
        judge(holder is not None and holder.poll() is None, 'the second process holds the memory to the end of these passes')
        most = max(row['free_gib'] for row in little)
        judge(most < SCARCE, 'memory is scarce in every one of them: at most %.1f GiB are free' % most)
        judge(len(little) > 1 and all(row['passed'] for row in little[1:]), 'with little memory blocks come from the drive in every pass after the first')
        judge(chosen is not None, 'one way is chosen by what the reads took')
        judge(again >= AGAIN, 'the other way is measured again after that: %d times' % again)
        let_go(holder)
        holder = None
        back = [walk.go('much again') for _ in range(4)]
        judge(back[-1]['from_memory'] + back[-1]['kept'] == BLOCKS, 'with much memory again the blocks stay in it again')
        judge(not walk.other, 'every block of all %d passes has the bytes of its file%s' % (walk.passes, ''.join('\n  ' + line for line in walk.other[:10])))
        walk.source.release_host_views()
    finally:
        let_go(first)
        let_go(holder)
        shutil.rmtree(folder, ignore_errors=True)
    print('VERDICT:', 'FAIL' if wrong else 'PASS')
    return bool(wrong)


if __name__ == '__main__':
    sys.exit(main())
