"""crash_seen.py COMMAND ...: runs it, and where Windows ends it for a fault, says which library it was in and how it came there. (Windows)

Windows' own list leaves some crashes out, an exception inside a window's procedure among them (0xC000041D). This is a small debugger instead: it is told
of every exception first. Nothing is said of a program that ends with 0. The exit code is the program's own.

crash_seen.py --try: a program that reads address 0 is ended by Windows, and this says so; anything else is red."""
import ctypes as c
from ctypes import wintypes as w
import os
import subprocess
import sys

ONLY_THIS, GOES_ON, NOT_MINE = 2, 0x10002, 0x80010001
# What programs raise and answer themselves all the time: a breakpoint, C++ exceptions, a thread's name, debug output, a call COM puts off.
USUAL = {0x80000003, 0xE06D7363, 0x406D1388, 0x40010006, 0x4001000A, 0x8001010D, 0x20474343, 0x6BA, 0x6A6}
DEPTH, KEPT = 48, 4


class Event(c.Structure):
    _fields_ = [('kind', w.DWORD), ('process', w.DWORD), ('thread', w.DWORD), ('more', c.c_uint64 * 20)]


class Looks:
    def __init__(self):
        self.k, self.d, self.open = c.WinDLL('kernel32', use_last_error=True), c.WinDLL('dbghelp', use_last_error=True), False
        k, d, p, n = self.k, self.d, c.c_void_p, c.c_uint64
        for lib, name, back, takes in (
                (k, 'WaitForDebugEvent', w.BOOL, [p, w.DWORD]), (k, 'ContinueDebugEvent', w.BOOL, [w.DWORD, w.DWORD, w.DWORD]), (k, 'CloseHandle', w.BOOL, [p]),
                (k, 'OpenThread', p, [w.DWORD, w.BOOL, w.DWORD]), (k, 'GetThreadContext', w.BOOL, [p, p]),
                (k, 'K32GetModuleFileNameExW', w.DWORD, [p, p, c.c_wchar_p, w.DWORD]), (d, 'SymSetOptions', w.DWORD, [w.DWORD]),
                (d, 'SymInitialize', w.BOOL, [p, c.c_char_p, w.BOOL]), (d, 'SymRefreshModuleList', w.BOOL, [p]), (d, 'SymGetModuleBase64', n, [p, n]),
                (d, 'SymFunctionTableAccess64', p, [p, n]), (d, 'SymFromAddr', w.BOOL, [p, n, p, p]), (d, 'StackWalk64', w.BOOL, [w.DWORD, p, p, p, p, p, p, p, p])):
            one = getattr(lib, name)
            one.restype, one.argtypes = back, takes

    def place(self, process, address):
        """library!the nearest name it gives out+distance. Only what the library exports is known: the true function may be another one near it."""
        base = self.d.SymGetModuleBase64(process, address)
        if not base:
            return '0x%x, in no library: code that is gone, or made while running' % address
        path = c.create_unicode_buffer(600)
        self.k.K32GetModuleFileNameExW(process, base, path, 600)
        symbol, off = c.create_string_buffer(88 + 512), c.c_uint64()
        c.c_uint32.from_buffer(symbol, 0).value, c.c_uint32.from_buffer(symbol, 80).value = 88, 500
        name = ''
        if self.d.SymFromAddr(process, address, c.byref(off), symbol):
            name = '!%s+0x%x' % (c.string_at(c.addressof(symbol) + 84).decode('latin-1')[:150], off.value)
        return '%s+0x%x%s' % (os.path.basename(path.value) or '?', address - base, name)

    def stack(self, process, identity):
        if not self.open:
            self.d.SymSetOptions(0x2 | 0x4 | 0x200 | 0x80000)
            self.open = bool(self.d.SymInitialize(process, None, True))
        else:
            self.d.SymRefreshModuleList(process)
        thread = self.k.OpenThread(0x8 | 0x40, False, identity)
        raw = c.create_string_buffer(1232 + 16)
        at = (c.addressof(raw) + 15) & ~15
        c.c_uint32.from_address(at + 48).value = 0x10000B           # CONTEXT_FULL
        if not thread or not self.k.GetThreadContext(thread, at):
            return ['its stack could not be read: %d' % c.get_last_error()]
        frame = (c.c_uint64 * 64)()
        begin = c.addressof(frame)
        for where, register in ((0, 248), (32, 160), (48, 152)):    # Rip, Rbp, Rsp
            c.c_uint64.from_address(begin + where).value = c.c_uint64.from_address(at + register).value
            c.c_uint32.from_address(begin + where + 12).value = 3   # a flat address
        found, pointer = [], lambda one: c.cast(one, c.c_void_p)
        while len(found) < DEPTH and self.d.StackWalk64(0x8664, process, thread, begin, at, None, pointer(self.d.SymFunctionTableAccess64),
                                                        pointer(self.d.SymGetModuleBase64), None) and frame[0]:
            found.append(self.place(process, frame[0]))
        self.k.CloseHandle(thread)
        return found


def run(command):
    looks, event, seen, first, process = Looks(), Event(), [], None, None
    child = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr, creationflags=ONLY_THIS,
                             env=dict(os.environ, _NO_DEBUG_HEAP='1'))      # the heap as it is without a debugger
    while looks.k.WaitForDebugEvent(c.byref(event), 0xffffffff):
        answer, more = GOES_ON, event.more
        if event.kind == 3:
            first, process = event.thread, more[1]
            more[0] and looks.k.CloseHandle(more[0])
        elif event.kind == 6:
            more[0] and looks.k.CloseHandle(more[0])
        elif event.kind == 1:
            code = more[0] & 0xffffffff
            if code != 0x80000003:
                answer = NOT_MINE
            if code not in USUAL:
                try:
                    stack = looks.stack(process, event.thread)
                except Exception as error:      # noqa: BLE001 - the program goes on whatever this cannot read
                    stack = ['its stack could not be read: %s' % error]
                seen = seen[-(KEPT - 1):] + [('0x%08X at the %s look, %s thread, information %s' % (
                    code, 'first' if more[19] & 0xffffffff else 'last', 'the first' if event.thread == first else 'another',
                    [hex(more[4 + n]) for n in range(min(4, more[3] & 0xffffffff))]), stack)]
        ended = event.kind == 5
        looks.k.ContinueDebugEvent(event.process, event.thread, answer)
        if ended:
            break
    code = child.wait()
    if code:
        told = ['crash_seen: ended with 0x%08X; the last exceptions before it:' % (code & 0xffffffff)]
        for words, stack in seen:
            told += ['crash_seen: ' + words, *('crash_seen:    ' + place for place in stack)]
        folder = os.environ.get('CRASH_SEEN_TO')
        if folder:
            with open(os.path.join(folder, '%d.txt' % child.pid), 'w', encoding='utf-8') as out:
                out.write('\n'.join(told) + '\n')
        else:
            print(*told, sep='\n', file=sys.stderr, flush=True)
    return code


if __name__ == '__main__':
    if sys.argv[1:] == ['--try']:
        # It goes down inside Python's own library, with Python's own names above it.
        done = subprocess.run([sys.executable, __file__, sys.executable, '-c', 'import faulthandler; faulthandler._read_null()'], capture_output=True, text=True)
        good = subprocess.run([sys.executable, __file__, sys.executable, '-c', 'print("well")'], capture_output=True, text=True)
        print(done.stderr)
        right = (done.returncode & 0xffffffff == 0xC0000005 and 'crash_seen: 0xC0000005' in done.stderr and done.stderr.lower().count('python312.dll') > 2
                 and (good.returncode, good.stdout.strip(), good.stderr) == (0, 'well', ''))
        print('VERDICT:', 'PASS' if right else 'FAIL: %s %s' % (done.returncode, (good.returncode, good.stdout, good.stderr[-800:])))
        sys.exit(not right)
    code = run(sys.argv[1:])
    c.windll.kernel32.ExitProcess(code & 0xffffffff)
