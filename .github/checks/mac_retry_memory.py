"""Release check: a Mac's sampling retry holds less memory than the try before it, and computes the same.

    <the installed environment's python> mac_retry_memory.py <source> <folder of the VDN source>

A new process for each row, with the settings macos_stages gives a retry:
1. Memory. Metal is asked for memory in the order in which the fastest mode asks for it for ten seconds at 544x960, every
   request of 1 MiB or more, under a limit of 6.3 GiB. Nothing is written into it, so this Mac needs not have as much.
     first try:  loading and three blocks; the limit must be passed;
     heaps:      the same order with macos_stages.EXACT_HEAPS; it must reach its end;
     retry:      the order of the retry, with that setting and without blocks 46-49's whole matrices between their uses:
                 loading, two streamed blocks and two of those four; it must reach its end and hold less again.
   It does not show the memory of MLX, of work that is still running, or of the blocks that repeat these.
2. Numbers. One hybrid attention with random weights, 12243 rows: the same bytes with and without EXACT_HEAPS.
3. Matrices. One block's three whole matrices at their real size, random int8: kept, and read for each use as in the retry:
   the same bytes from both, and the seconds a use takes.
"process" is the most memory the whole process held at any time, as the system counts it. It is printed, not judged.
"""
import base64
import hashlib
import json
import lzma
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

GiB = 2**30
LIMIT = int(6.3 * GiB)
RATIO = 'PYTORCH_MPS_LOW_WATERMARK_RATIO'
SECONDS = 90        # for each process; the step has 15 minutes
# A number above 0 takes so many bytes, -n gives back the n-th last one taken, 0 empties the cache.
FIRST_TRY = (
    '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5<6>O{8eIS_jKTxRV>@M<8UnAr^*2y-du)V6cnV?3#u&t|-81Y!K#|ZG{G<YHM*NrcxBL<f-Fi<AJ!lUy=(%?+n5+f^'
    'j}=__e_IsQnS>6?$orZL7GQx;yOVohjKQ(r;i^2n7nzI-J5>Jd#Hf`Q5jbpTpm<q@zl6_*t;3eL;bLps6~J>MCKWI&Bj+bNhVL#^W<GBfCzMh?j$bzggHE}L'
    'Nfw3G1?XO9O_j(UhR^0#EU}+n<}-P>{2iF*H;r0oayMT^^FwEL;ew5_3FtfXu{lCCT+jsS-mK8{>OTBGl0^3fTkH15=%Xt37FFtIohMkXPMy`jZ9M$`r2$pm'
    'o<tAi6ANgVI-MP5=dYB3c_DA}ZPHgo{9n+1G0~OoTo=+kY^CNJ*$3JL&aDSe>5ZT1f3m$e@D5B%y$aMcg8u;fyu$WLS%UK@Z;P}Gb-0c1JEXPB)i`eH1)*eT'
    '7$yNz7?|Il`?w{&NZh2ndf;w(O<@~_e=X!g()L1epsC7_W;<Rw7=aQxTP`OmQ$Eg{Shr_pSL#iB*rrAK8l)+h-r2ZGB&u_k;QKlLLE=L?($Ybxh&S@jz>M6)'
    '?V@?skRT?q0PH=^Myga!Tu)e6?rFls;IwvGli0TxtJ(rzr-~8fKCI5TBxy!5c4zA9NT_kaxH*G5iC|x<AXBjo2CW<>-iW7cS1e4#=+9@-EwCfMEcfHIMCY!;'
    '5(;<^SJ~}{%PW9+Xn`XF+ouAP%G_Z<&}@ce{ZEZ31(}{R{O0}Ab%;*A_?459z%>HX#G9nXpu>eOL*u*4-!I>?&2g2c8}}n!wm0A=7CRU5sbsYVLdgEwR5B%R'
    '@!D>2L92v8HjGEmIaC?ijSc7Z-Or3_vl52T$><NQz2u*zp4aq@Ken~R-z5`zF6q!9iJR9tdFrT`tCBf(+f@)%YeYtT?esBIJt)#ug9xY6&Bm&MhVTVy3U(6L'
    'jvBmIc!BlIT|_ojCwja9Zb;&SgkUk^pOHls8|G<isHqg}BjM$ez$~S~AOPo<2F7hZee*A~00000)l)bQYPt*n00FiJ-oy<6ZeImuvBYQl0ssI200dcD'
)
RETRY = (
    '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5<bM|fv|Ru#jKTxRV>@M<8UnAr^*2y-du)V6cnV?3#u&t|-81Y!K#|ZG{G<YHM*NrcxBL<f-Fi<AJ!lRH`2vfiR$gWy'
    'M#o=+YwkAXk-cd}?Pym#cB6aKq3L=;1W<200agAkD=_t8#|$4*IF4;>8mZ7Iqfiih3GYSY{W8L=zyedPw7`=yKi^?1fNF8f&7XT4=*J&h65`@LCOd`vNn>4N'
    'iH=oBW52{@&F<l3C*PZwZRLeDrY(BiIK|Z-9xiV>Iy0hYRl-+p;e4A`58*ZM2Db}0vh9=_8dIQ%aqU_lmmWKSh9{`4X*aO+c<%5d^H~9ymTGDMQ*TGKsyV%t'
    'ft6TpZ*54sOD}L+LZq5uW_3$9U1ENk<@L9$b`}GDGFA$v>*Ne_VbE<u*~kK4i`00KobRkN)K#x}^xc8GWhEy<5Guvf6N@lp?!3%N5sZp@`o;prg?(LK%Loe&'
    'a8<)G?XP_@iTD(&OCV>%n0Tc?iA?gk=1fNY>q2bH$57oQtrJ547E`IhA=pi1G)i4u16#8=OC-0j6TS_)RY~u3foJoo1nRvUf<cx(6`*;9I-!nuC4z<kl9i({'
    's`S}_@SsafHlX<}Uy%+giaxN@ZM^o*5S&B>8`vT~Wa9OxRWk<`^9!@KbU}~-(%vX|Rz{1nPXGJA54{7Dnb7Vp`Sb^0q)Ja#PEI?@&QgfZ6~ONm+TMX$d00S$'
    'WRaAyM*-sDMb5ew_etIm4IhRFn}5G~LIIf)_Ujx|6b)TcW6WuY7C`48ptm0V7S*LD-!PbUQylEOd$Q7e*%qGx?1p5x_2^{<y8En{ng7`UaRKIz6fBL!8nhwp'
    'fskn)Joxg{a_v?e3ctlM$#ZYGW1J>Y=#8cb&tP_d9a_nh|G(F?Enwr%JZNt}OxmPGc#IZB8{5wGgZ<g7IC)`S7c(!Apw~ce>hEw(473W(F0B9F>W9I8*#Lx5'
    '5{K^e(w(5a<2C(ewS-H;RLs3KYA9~OpYdAT&MV^fIVd-$tWPik-19jaZL*s9A;@|>uB!Jqe^M3Sk}9NCtcoqYEW4OZ9%w?-22%t*W#3&cgpLcQLB}u}3#IBV'
    '5E=O#`3XA~TgW=ZNua7P14hn7X6yCv#U7^g!PxSINzk>!XUTan3?)awHCZRIzy6`Z0x2)wvfo+;#HhwfWVi!Vb3%-o%mH`#Tq*rC8z^+Ayd9eMAT<spb{2D2'
    'fA5;3PWLDDa|`$P1gpId7N!6Iv78BB^hZx?00GbknEnv}W1u|uvBYQl0ssI200dcD'
)


def order(text):
    return json.loads(lzma.decompress(base64.b85decode(text)))


def replay(rows, take, empty, look):
    """{done, of, error} after asking for memory in this order; look() is called after each request."""
    held, count = {}, 0
    for at, row in enumerate(rows):
        if row > 0:
            try:
                held[count] = take(row)
            except RuntimeError as error:
                return dict(done=at, of=len(rows), error=str(error)[:300])
            count += 1
            look()
        elif row < 0:
            del held[count + row]
        else:
            empty()
    return dict(done=len(rows), of=len(rows), error=None)


def memory(text):
    import torch
    mps = torch.mps
    recommended = mps.recommended_max_memory()
    mps.set_per_process_memory_fraction(LIMIT / recommended)
    start, most = mps.driver_allocated_memory(), dict(heaps=0, used=0)

    def look():
        most['heaps'] = max(most['heaps'], mps.driver_allocated_memory())
        most['used'] = max(most['used'], mps.current_allocated_memory())
    tick = time.perf_counter()
    said = replay(order(text), lambda size: torch.empty(size, dtype=torch.uint8, device='mps'), mps.empty_cache, look)
    return dict(said, start=start, recommended=recommended, seconds=time.perf_counter() - tick, **most)


def told(run, times=4):
    """The sums of what run() gives and the middle seconds of its later calls."""
    seconds, sums = [], []
    for _ in range(times):
        tick = time.perf_counter()
        result = run().cpu()
        seconds.append(time.perf_counter() - tick)
        if not bool(result.isfinite().all()):
            raise ValueError('The result is not finite')
        sums.append(hashlib.sha256(result.float().numpy().tobytes()).hexdigest())
    return dict(sums=sorted(set(sums)), seconds=sorted(seconds[1:])[(times - 1) // 2])


def numbers(vdn, device='mps', frames=24):
    import torch
    from functools import partial
    from freevideo_engine.backends import mps_delta, mps_features, mps_qk
    from freevideo_engine.backends.mps_grouped_qkv import install
    from freevideo_engine.macos_vdn import prepare
    folder = tempfile.mkdtemp()
    sys.path.insert(0, str(prepare(vdn, folder)))
    from diffusers.models.transformers.transformer_minimax_h3 import MiniMaxH3Attention
    from src.models.hybrid_attention import HybridAttention
    from src.models.sequence_layout import SequenceLayout
    if device == 'mps':
        from freevideo_engine.backends import get_backend
        from freevideo_engine.backends.mps_mlx_attention import MLXWindowAttention
        get_backend('mps').configure_budget(3 * GiB)       # at the most; it is what is free now where that is less, so nothing is kept back from it
        window = MLXWindowAttention(batch_bytes=64 * 2**20)
    else:
        from src.models.softmax_attention import window_softmax_reference as window
    torch.manual_seed(71)
    rows = 3 + frames * 510
    module = HybridAttention(MiniMaxH3Attention(64, 5, 128), 64, short_conv=('k', 'v'), softmax_impl='ref',
                             radius=1, anchor_frames='both')
    module.to(device=device, dtype=torch.bfloat16).eval().requires_grad_(False)
    module.layout = SequenceLayout(rows, 3, frames, 510, frame_height=30, frame_width=17, text_start=0, text_len=2)
    value = torch.randn(1, rows, 64).to(device=device, dtype=torch.bfloat16)
    angles = torch.randn(rows, 96).to(device)
    with torch.no_grad():
        mps_delta.install(module, stats={})
        mps_features.install(module, stats={})
        install(module, window, head_chunk=4, row_chunk=256, qk_prepare=partial(mps_qk.prepare_qk, stats={}))
        return told(lambda: module(value, (angles.cos(), angles.sin())))


def matrices(streamed, device='mps', width=5376, inner=14336, heads=7168):
    """The adapter's own reader and layers, on a file with one block's matrices."""
    import torch
    from safetensors.torch import save_file
    from freevideo_engine import fast_tier_runtime as fast
    folder = Path(tempfile.mkdtemp())
    torch.manual_seed(71)
    shapes = {'attn.out_proj': (width, heads), 'mlp.fc1': (2 * inner, width), 'mlp.fc2': (width, inner)}
    saved = {}
    for name, shape in shapes.items():
        saved[f'blocks.46.{name}.weight'] = torch.randint(-127, 128, shape, dtype=torch.int8)
        saved[f'blocks.46.{name}.weight_scale'] = (torch.rand(shape[0], 1) + .5) / 4096
    save_file(saved, str(folder / 'adapter.safetensors'))
    del saved

    class Block(torch.nn.Module):
        def __init__(self):
            super().__init__()
            make = lambda name: torch.nn.Linear(shapes[name][1], shapes[name][0], device='meta')
            self.attn, self.ff, first = torch.nn.Module(), torch.nn.Module(), torch.nn.Module()
            self.attn.orig = torch.nn.Module()
            self.attn.orig.to_out = torch.nn.ModuleList([make('attn.out_proj')])
            first.proj = make('mlp.fc1')
            self.ff.net = torch.nn.ModuleList([first, torch.nn.Identity(), make('mlp.fc2')])

        def forward(self, x):
            gate, up = self.ff.net[0].proj(self.attn.orig.to_out[0](x)).chunk(2, -1)
            return self.ff.net[2](torch.nn.functional.silu(gate) * up)
    runtime, block = object.__new__(fast.Runtime), Block()
    runtime.device, runtime.adapter = device, folder / 'adapter.safetensors'
    names = {f'transformer_blocks.46.{name}.weight' for name, _ in fast.REPLACED}
    x = torch.randn(256, heads).to(device, torch.bfloat16)
    with torch.no_grad():
        if streamed:
            runtime.streamed = names
            put = runtime.stream_block(46, block)
        else:
            runtime.matrices = fast.adapter_tensors(runtime.adapter, names.__contains__)
            put = runtime.replace_matrices(46, block, True)
        if put != 3:
            raise ValueError('Not all three matrices were replaced')
        return told(lambda: block(x), times=3)


def side(name, what, setting, times=3):
    environment = {key: value for key, value in os.environ.items() if key != RATIO}
    try:
        done = subprocess.run([sys.executable, '-B', __file__, *sys.argv[1:3], what], env=dict(environment, **setting),
                              capture_output=True, text=True, timeout=SECONDS)
        last = (done.stdout.strip().splitlines() or [''])[-1]
        row = (json.loads(last) if not done.returncode and last.startswith('{')
               else dict(failed=(done.stderr or done.stdout)[-1500:]))
    except subprocess.TimeoutExpired:
        row = dict(failed='not done after %d seconds' % SECONDS)
    shown = {key: '%.2f GiB' % (value / GiB) if key in ('heaps', 'used', 'start', 'recommended', 'process') else value
             for key, value in row.items()}
    print(name, json.dumps(shown), flush=True)
    if what not in ('first', 'retry') and 'MPS backend out of memory' in row.get('failed', '') and times > 1:
        time.sleep(20)      # its limit is what was free as it began, which is little right after the process before it: once more
        return side(name, what, setting, times - 1)
    return row


def judge(first, heaps, retry, plain, exact, kept, read):
    """[(what, whether it holds)] and whether it could be tried at all."""
    if any('failed' in row for row in (first, heaps, retry, plain, exact, kept, read)):
        return [], False
    passed = first['error'] is not None and 'MPS backend out of memory' in first['error']
    if first['error'] is not None and not passed:
        return [], False
    if first['error'] is None and 1.4 * first['recommended'] < LIMIT:
        return [], False        # Torch itself makes heaps of the buffer's size from there on, below the limit
    same = lambda a, b: len(a['sums']) == 1 and a['sums'] == b['sums']
    return [('the order of the first try does not fit the limit', passed),
            ('with the setting it fits', heaps['error'] is None),
            ('and holds less than was held without it', heaps['heaps'] < first['heaps']),
            ('what is held is close to what is used', heaps['heaps'] - heaps['used'] < GiB / 2),
            ('the order of the retry fits', retry['error'] is None),
            ('and holds at least 1.5 GiB less again', retry['heaps'] < heaps['heaps'] - 1.5 * GiB),
            ('the attention gives the same bytes with the setting', same(plain, exact)),
            ('matrices read for each use give the same bytes', same(kept, read))], True


def main():
    from freevideo_engine.macos_stages import EXACT_HEAPS
    if set(EXACT_HEAPS) != {RATIO}:
        raise SystemExit('The setting of the retry has another name: change this check')
    said = [side('memory, first try', 'first', {}), side('memory, heaps', 'first', EXACT_HEAPS),
            side('memory, retry', 'retry', EXACT_HEAPS),
            side('attention without the setting', 'numbers', {}), side('attention with it', 'numbers', EXACT_HEAPS),
            side('matrices kept', 'kept', EXACT_HEAPS), side('matrices read for each use', 'read', EXACT_HEAPS)]
    rows, tried = judge(*said)
    for what, holds in rows:
        print('PASS' if holds else 'FAIL', what)
    if tried:
        plain, exact, kept, read = said[3:]
        print('NOTE one attention takes %.3f s without and %.3f s with the setting' % (plain['seconds'], exact['seconds']))
        print('NOTE reading the matrices takes %.2f s more for each of the four blocks in each step, on this Mac'
              % (read['seconds'] - kept['seconds']))
    verdict = 'CANNOT TELL (this Mac did not let it be tried)' if not tried else 'PASS' if all(x for _, x in rows) else 'FAIL'
    print('VERDICT:', verdict, flush=True)
    return verdict != 'PASS'


CHILDREN = dict(first=lambda: memory(FIRST_TRY), retry=lambda: memory(RETRY), numbers=lambda: numbers(sys.argv[2]),
                kept=lambda: matrices(False), read=lambda: matrices(True))

if __name__ == '__main__':
    sys.path.insert(0, sys.argv[1])
    if len(sys.argv) > 3:
        import resource
        said = CHILDREN[sys.argv[3]]()
        most = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024)
        print(json.dumps(dict(said, process=most)))
    else:
        sys.exit(main())
