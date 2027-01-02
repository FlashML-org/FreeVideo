"""What Windows says of the memory of a graphics adapter, read by FreeVideo's own code on a real Windows.

    python room_budget.py <source>

There is no NVIDIA card here, so two things are looked at, and no more than these:
1. without one, the reading says "not known" and nothing stops or hangs;
2. with Windows' own software adapter in its place (only the two calls of NVIDIA's library that name the adapter are stood in for), the calls into
   Windows are the real ones: the layout of what goes in and out, the numbers, and that closing it gives it back.
It says nothing of whether a film stays inside the memory of a card."""
import ctypes as c
import os
import sys
import time
import types
from unittest import mock

source = os.path.abspath(sys.argv[1])
sys.path.insert(0, source)
bad = []


def say(ok, text, more=''):
    print(('PASS ' if ok else 'FAIL ') + text, more, flush=True)
    ok or bad.append(text)


def end():
    print('VERDICT:', 'FAIL' if bad else 'PASS')
    sys.exit(bool(bad))


if os.name != 'nt':
    print('VERDICT: CANNOT TELL, this is not Windows')
    sys.exit(2)
from freevideo_engine.room import budget, windows      # noqa: E402

# A stand-in for torch with one card: what `read` asks of it before it asks Windows.
class Inside:
    def __enter__(self): return self
    def __exit__(self, *_): return False


torch = types.ModuleType('torch')
torch.cuda = types.SimpleNamespace(is_available=lambda: True, current_device=lambda: 0, device=lambda card: Inside(), mem_get_info=lambda card=0: (8 << 30, 12 << 30),
                                   memory_reserved=lambda card=0: 0)
sys.modules['torch'] = torch

# 1. No such card.
began = time.monotonic()
said = [budget.read(0) for _ in range(budget.WRONG + 2)]
say(said == [None] * len(said), 'without an NVIDIA card the answer is "not known", each time', said)
say(time.monotonic() - began < 5, 'and it comes at once', '%.2f s' % (time.monotonic() - began))
say(budget._wrong.get(0) == budget.WRONG, 'after some times in a row it is not asked again', budget._wrong)
budget._wrong.clear()
budget._readers.clear()


# 2. Windows' own software adapter.
class Description(c.Structure):
    _fields_ = [('name', c.c_wchar * 128), ('vendor', c.c_uint32), ('device', c.c_uint32), ('subsystem', c.c_uint32), ('revision', c.c_uint32),
                ('video', c.c_size_t), ('system', c.c_size_t), ('shared', c.c_size_t), ('luid', windows.Luid), ('flags', c.c_uint32)]


dxgi, found = c.WinDLL('dxgi.dll'), []
factory, kind = c.c_void_p(), windows.Guid.parse('770aae78-f26f-4dba-a829-253c83d1b387')       # IDXGIFactory1
windows.check(dxgi.CreateDXGIFactory1(c.byref(kind), c.byref(factory)), 'CreateDXGIFactory1')
for number in range(16):
    adapter = c.c_void_p()
    if windows.method(factory, 12, c.c_int32, c.c_uint32, c.POINTER(c.c_void_p))(factory, number, c.byref(adapter)):
        break
    what = Description()
    windows.check(windows.method(adapter, 10, c.c_int32, c.POINTER(Description))(adapter, c.byref(what)), 'GetDesc1')
    found.append((what.name, bool(what.flags & 2), (what.luid.high, what.luid.low), what.video, what.shared))
    windows.method(adapter, 2, c.c_uint32)(adapter)
windows.method(factory, 2, c.c_uint32)(factory)
print('adapters:', found)
say(bool(found), 'Windows names an adapter')
if not found:
    end()
name, software, luid, video, shared = next((row for row in found if row[1]), found[0])


def named(pointer, mask, device):
    pointer._obj.low, pointer._obj.high, mask._obj.value = luid[1], luid[0], 1
    return 0


def first(pointer):
    pointer._obj.value = 0
    return 0


nvidia, real = types.SimpleNamespace(cuCtxGetDevice=first, cuDeviceGetLuid=named), c.WinDLL
with mock.patch.object(windows.c, 'WinDLL', lambda path, *a, **k: nvidia if 'nvcuda' in str(path).lower() else real(path, *a, **k)):
    reader = windows.AdapterMemory()
    say(reader.identity['adapter_luid'] == '%08x:%08x' % (luid[0] & 0xffffffff, luid[1]), 'the adapter is the one that was named', reader.identity)
    rows = [reader.sample() for _ in range(200)]
    row = rows[-1]
    print('said:', row)
    say(all(set(one) == {'local', 'nonlocal'} for one in rows), 'two hundred readings, each of both kinds of memory')
    most = max(video, shared, 1 << 30) * 4
    numbers = [one[group][key] for one in rows for group in one for key in ('budget_bytes', 'usage_bytes')]
    say(all(0 <= n < most for n in numbers), 'every number is one that there can be', '%d .. %d' % (min(numbers), max(numbers)))
    say(max(row['local']['budget_bytes'], row['nonlocal']['budget_bytes']) > 0, 'there is a budget')
    began = time.monotonic()
    for _ in range(1000):
        reader.sample()
    say(time.monotonic() - began < 2, 'a reading costs next to nothing', '%.3f ms' % (time.monotonic() - began))
    reader.close()
    reader.close()
    try:
        reader.sample()
        say(False, 'once closed it says so')
    except OSError as error:
        say(True, 'once closed it says so', error)
    said = budget.read(0)
    say(said is None or set(said) == {'local', 'nonlocal'}, 'the shared reading takes it as it is', said)
    say(not budget._wrong.get(0), 'and nothing was wrong with it', budget._wrong)
    for one in list(budget._readers.values()):
        one.close()
end()
