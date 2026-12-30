"""Release check: the leanest way a Mac runs a sampling pass holds what its plan says, less than the smallest partitions,
and computes what they compute.

    <the installed environment's python> mac_lean_pass.py <source> <folder of the VDN source>

Beside mac_retry_memory.py, whose processes and replay it uses. A new process for each row.
1. Memory. Metal is asked for memory in the order in which a second pass at 1344x768 asks for it, loading and one block,
   every request of 1 MiB or more, for fifteen seconds and for ten. Nothing is written into it, so this Mac needs not have as
   much. Under 6.1 GiB, what a 16 GB Mac with 7.6 GiB free gives that pass: fifteen seconds with the smallest partitions must
   not fit, and the leanest way must. Under 5.7 GiB the leanest way must stop at an allocation that really fails, and
   macos_stages must read that failure's numbers.
   It does not show the memory of MLX, of work that is still running, or of other programs.
2. Numbers. One hybrid attention with random weights, 12243 rows: as it is with room for everything, with the smallest
   partitions, and with the linear branch read out by rows. The last two need not give the same bytes; they must not lie
   further apart than twice what the smallest partitions already lie from the first.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import mac_retry_memory as base

GiB = 2**30
ROOM, SHORT = int(6.1 * GiB), int(5.7 * GiB)
SMALLEST_15 = (
    '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5<*cs*D_sCBjDq8Qc0g4wzE-L|lk_1)N7RWEJ*0A?cy^!`Mm5lg+hiqpFjEU~Dt*IEy+IdnSJ6`be;+9Jttn7_obMCUrp1JbTYA'
    'R3kywaBdiJ^-5B(Ze62ahL=t9Hu{URiYg=wE+)=Ie5VF?XD)?UnOx0SATokW)E-BEvL_Sz_%;ZNyIJpsXE0eKqOdky38#Uay!J#i7GeAXdvPDsGws@g_h^>ElVL{7@_@'
    '&hCcs@3A+fELJA^1QL?&@^vtVTX?eY&5Dm*TXqiS}RAcvrMmxT1&$lzZ|8PpzE;~is{<+L-V21(gF(4XajTIUcAVp2|6@M%-17}6lE<jeoQu>z_Y@;TnFb`;e(S7R8TX'
    's<X;s`SW$|_1iph2)R(A%4^>v~r8Yk@fzrKF<J&d++^cmCX+SFT&;9k1#aMlNtJk^Kx*wXrx?3`!K+rKi^Tj7@c6vaW>N<HAFjw&948E|YPaX^=%+9|kHDWG~>Oz~pgK'
    'R_LZj{SMO^*i(Qxf2-oRp<G_<igmLb2CQhs7Bk=4xA|jo}lUy<nXNZsNt*;3Gk94|wWi5h}$f|6bUh1&LwEIMu!&S6AqVTah1i4x^v`WchS$=02wQsyf!Z)VJiJ8=o4('
    'XgMN8S-ZVqfQD8XU=qrF4mZY3X3RTq?K>|dcuwX631$O8tIifCx$kud;mrCzTVt0JsyoEkk&+NCwrpPG?aeUcjlRIt;$d9@jrWl+1&wtSM?PPdtUH}ro@A3@dyJG0ZxD'
    'a7@C{1l-)XE&KbMhMTA<AmOWbFlrlU-X)7xp@3A)E_Y}Htfm9^dcp@f&bm?~)^)!p<!pWZL9HRp(h2a-MuU?A^Cs^_Obr3+<^u}PQ|5eFP*%r+^7tY!n!85TZ(W$mGmJ'
    'Wv<c@SC`KVsyu2&gm%hahF#EEyN>GrI~~P85csLQTe7}`;&hpKXZb&&}Codgw|<OG;Q{WMMRgmZUo!!`46Q$S$Wc}X(>VxSIa*hb@v&-2AEBl{n)S7kO(c~((1t}xg!L'
    'C1nx}XqXq!4%?woRnfo3ivs{b@000006m7~5L&Hxw00GAau-O&>gZfItvBYQl0ssI200dcD')
LEAN_15 = (
    '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5<@DhLF<k&HjDq8Qc0g4wzE-L|lk_1)N7RWEJ*0A?cy^!`Mm5lg+hiqpFjEU~Dt*IEy+IdnSJ6`be;+9Jttn7_obMCUrp1JbTYA'
    'R3kywaBdiJ^-5B(Ze62ahL=t9Hu{URiYg=wE+)=Ie5VF?XD)?UnOx0SATokW)E-BEvL_Sz_%;ZNyIJpsXE0eKqOdky38#Uay!J#i7GeAXdvPDsGws@g_h^>ElVL{7@_@'
    '&hCcs@3A+fELJA^1QL?&@^vtVTX?eY&5Dm*TXqiS}RAcvrMmxT1&$lzZ|8PpzE;~is{<+L-V21(gF(4XajTIUcAVp2|6@M%-17}6lE<jeoQu>z_Y@;TnFb`;e(S7R8TX'
    's<X;s`SW$|_1iph2)R(A%4^>v~r8Yk@fzrKF<J&d++^cmCX+SFT&;9k1#aMlNtJk^Kx*wXrx?3`!K+rKi^Tj7@c6vaW>N<HAFjw&948E|YPaX^=%+9|kHC>z+rG5aUHS'
    '}x-C3*Aa6IAJEmex+>P`Qvum-MtK4YAa_#oh-<uiBrAnyMWVkuTgyLfN2vcw8+JTV<?pyBa-'
    'sWnJ2FX;&*Cs`1uf=cg~&!=2%xt=XmBoLD{w7f7}-iey8$YvCwy0CH7#ONXQms`5R1Tqif_gn8yS-rbf;dlNbh+z7U&N4=S6@?5_;atpWB`=|mj)Qm?SRswyx<VOs<V6'
    'JK1F2$hCDO3`Cj+3ldS!WxjFOm}MH#;v0)<;Xl&}<juwJg)8dlU6cS2gfP|HjLQ9{cKDO{+mMxD@$aFf+UvG=g%Cd&~X)o-K48EE8eMV9D;bV&u-}Sf6y3!p==)wHRrQ'
    'Hl_0+IXUeT@r_MEWV*z$0Jf?jJgJbS{mfFG&RoYKf1Z1y#_=;!RL6Y&R>_lH3i%88Jgm)x=*5;0EN#*wW2m!!R@^wNhqb(M77Dm=zN&WCJt??GMKhW$6bqFr$SuK&P;p'
    'nc*xZiy^_?$Q$vbQfuw7=t=O3zLXK#d#BZFFmx-O*cXL3MNSib3YPXl=|+khIyi;f~5B#DC?G#pT9cgw$HzM+$@1>On(00000#|T4{Fz`SA00GSg;^`Lv9m=IXvBYQl0'
    'ssI200dcD')
SMALLEST_10 = (
    '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5<K=h*C|v+8jDq8Qc0g4wzE-L|lk_1)N7RWEJ*0A?cy^!`Mm5lg+hiqpFjEU~Dt*IEy+IdnSJ6`be;+9Jttn7_obMCUrp1JbTYA'
    'R3kywaBdiJ^-5B(Ze62ahL=t9Hu{URiYg=wE+)=Ie5VF?XD)?UnOx0SATokW)E-BEvL_Sz_%;ZNyIJpsXE0eKqOdky38#Uay!J#i7GeAXdvPDsGws@g_h^>ElVL{7@_@'
    '&hCcs@3A+fELJA^1QL?&@^#NTu=aW=|i0y3Z7L)JsSOCH9#Rp=5SHuN#X7Eb-mIosWm8@OYFhYP#BH3eqAlZLiW@`YrQvEi7Stum-UZKdIkNtCn^LABg>gr)(Zr3PLE@'
    '~nyA3}m($?6hFLyuHwjkAfG?us>{755R4m_Tl@k1fA2frZA90wSvl??Nn34oW)rGk1W>PURZZ7X`Mpy1Z{1GldKR@<9g^vm0=__84?t*6=zIAo)$Uu)$zF?cyre%RJzi'
    'Q}q9c;mtFY5e&ES`GARsC?O24b>H49~efb$#mk4g7tVDCn}hM}djYbl%V%;WDS!PpP;jxw&bcFgh^~fY~`O6LK2OajruR^wD-(+l+jaq#;rYA)%Ps{?&VTCQ>VQD?L&F'
    'e?pY9oynDw{x`Jyr4AwSDGM<gZ(_@r7$Fo`1(r*qWHZ!x2OIp)Ab((W!-u-cPPdhH(F)e<e@oV5_VCH&r!aiLLxVsSbv(n`%X6y`+kQ=1)LAEy@z=QIT}gUOmB-Kk#f&'
    'L$SF|!hXINR@8=yS!2MZ@ZGZ$RlG%5|Vvc1JWjOhQz&IBRbBkE@fsCSBXwn98U#LHk)uN#dCE@z=~tJRB+D~@d+F)VUCiN=%ktb_)Ink6Mjq{dsAfR~~()Mh`$n3vF$r'
    'tKa$9WIHD#iA5~guqz?xSgoh+l!x$vU9GRBWH&1k`M{IT&5c_mT2JgkfOs#>$aIY@i2kEV%CwKs-?EmT&AV<cNW~4bV<*Y(;fUBsKGs>p9_+~=UP!>l5{!9Xem%7P~HL'
    '<C(m5O@QMdh4JKLrYxiD&7=Qo(>>ZNwTvE)U00G1X`N|Ift1F@=vBYQl0ssI200dcD')
LEAN_10 = (
    '{Wp48S^xk9=GL@E0stWa8~^|S5YJf5<Pih|C|v+8jDq8Qc0g4wzE-L|lk_1)N7RWEJ*0A?cy^!`Mm5lg+hiqpFjEU~Dt*IEy+IdnSJ6`be;+9Jttn7_obMCUrp1JbTYA'
    'R3kywaBdiJ^-5B(Ze62ahL=t9Hu{URiYg=wE+)=Ie5VF?XD)?UnOx0SATokW)E-BEvL_Sz_%;ZNyIJpsXE0eKqOdky38#Uay!J#i7GeAXdvPDsGws@g_h^>ElVL{7@_@'
    '&hCcs@3A+fELJA^1QL?&@^#NTu=aW=|i0y3Z7L)JsSOCH9#Rp=5SHuN#X7Eb-mIosWm8@OYFhYP#BH3eqAlZLiW@`YrQvEi7Stum-UZKdIkNtCn^LABg>gr)(Zr3PLE@'
    '~nyA3}m($?6hFLyuHwjkAfG?us>{755R4m_Tl@k1fA2frZA90wSvl??Nn34oW)rGk1W>PURZZ7X`Mpy1Z{1GldKR@<9g^vm0=__8vq)Br>fBkDm+DBKu7XOVZgyhIKKY'
    'R&tf4YuoRn6XgtNUGv?FGJf9#l>lHxjn~9%z4}3pNscbzPHe$7OwNeQ@0sf3U$5xG_@JTH7v%zdcP{>Ve{vM=?bF)35QAt@EzG^{ST6aIiWeArGiNB#4u0`=t%CnpaWT'
    'm!)*Hw&3sY3jnQLjuIX-$Wpn&@ps9!QAhwPR1xGQ;)2JX?#IrndgkdvPNn?8NUO&DP><9GNg95<5cvD;{S8x5`*L66wshZ?-AfT%uDlpeyq;Dl@akZ}_P-mNd25vv=lJ'
    'w9O6Ug$(5KE3Kb|27*mk8EMPWY=8niJmu>8#qYZlQWE6DGwQrgdyd&U{r4#|yI7g@wfL!_U#4o~7bYXkrTExL;WpYRll1j<oEN=%C{<$%(Ev8ZdR=R7q^14)Fv-Qq#PJ'
    '2v*R)!+W$jZ%3aWp7P$xn_=7J;B!kDUmnp*@?ks6-SnQr3GsBkYKCdxlGXSm)2AGf*+#x0@hW45}L>PH9W_FKj8-7r(0HJx&<_YioT}fW&U#riTx|yGBFs*$OPVf2YyO'
    '|=yz$Bbm@h7GkbY6TIdQRL0SL+iWdZ3*$;a$00G1Xg`yAuiJ;YtvBYQl0ssI200dcD')
ORDERS = dict(smallest15=SMALLEST_15, lean15=LEAN_15, smallest10=SMALLEST_10, lean10=LEAN_10)
KINDS = ('whole', 'smallest', 'lean')


def memory(name, limit):
    base.LIMIT = limit
    row = base.memory(ORDERS[name])
    if row['error']:
        from freevideo_engine.macos_stages import memory_stop
        row['stop'] = memory_stop(RuntimeError(row['error']), dict(reserve_bytes=GiB * 3 // 2))
    return row


def numbers(kind, folder, device='mps'):
    """One attention's result is left in the folder; its seconds are returned."""
    import torch
    from freevideo_engine.backends import mps_attention, mps_grouped_qkv
    install = mps_grouped_qkv.install
    if kind == 'whole':
        mps_grouped_qkv.install = lambda module, window, *, head_chunk, row_chunk, qk_prepare: mps_attention.install_hybrid(
            module, window, head_chunk=5, row_chunk=4096, qk_prepare=qk_prepare)
    elif kind == 'lean':
        def install_lean(*args, **options):
            policy = install(*args, row_readout=True, **options)
            numbers.policy = policy
            return policy
        mps_grouped_qkv.install = install_lean

    def told(run, times=3):
        seconds = []
        for _ in range(times):
            tick = time.perf_counter()
            result = run().cpu()
            seconds.append(time.perf_counter() - tick)
        torch.save(result.float(), Path(folder) / (kind + '.pt'))
        return dict(seconds=min(seconds[1:]), finite=bool(result.isfinite().all()))
    base.told = told
    row = base.numbers(sys.argv[2], device)
    return dict(row, readouts=(getattr(numbers, 'policy', None) or {}).get('row_readouts', 0))


def side(name, *what, setting):
    environment = {key: value for key, value in os.environ.items() if key != base.RATIO}
    try:
        done = subprocess.run([sys.executable, '-B', __file__, *sys.argv[1:3], *map(str, what)], env=dict(environment, **setting),
                              capture_output=True, text=True, timeout=base.SECONDS)
        last = (done.stdout.strip().splitlines() or [''])[-1]
        row = (json.loads(last) if not done.returncode and last.startswith('{') else dict(failed=(done.stderr or done.stdout)[-1500:]))
    except subprocess.TimeoutExpired:
        row = dict(failed='not done after %d seconds' % base.SECONDS)
    print(name, json.dumps({key: '%.2f GiB' % (value / GiB) if key in ('heaps', 'used', 'start', 'recommended') else value
                            for key, value in row.items()}), flush=True)
    return row


def apart(folder):
    """How far the smallest partitions lie from the whole, and the leanest way from them: relative root mean square."""
    import torch
    whole, smallest, lean = (torch.load(Path(folder) / (kind + '.pt'), weights_only=True) for kind in KINDS)
    away = lambda a, b: float((a - b).square().mean().sqrt() / b.square().mean().sqrt())
    return away(smallest, whole), away(lean, smallest)


def planned(seconds, limit):
    """What the plan says the leanest way holds, its one decoded layer counted."""
    from freevideo_engine import macos_compute as compute
    from freevideo_engine.geometry import geometry
    canvas = geometry(1344, 768, seconds=seconds)
    rows = canvas['video_tokens'] + compute.generated_audio_tokens(canvas['frames']) + 271
    return compute.plan(limit, rows, frames=canvas['latent_frames'], allow_bounded=True, force_bounded=True,
                        lean=True)['estimated_working_bytes'] + compute.LAYER_BYTES


def judge(rows, numbers, distances):
    if any('failed' in row for row in (*rows.values(), *numbers.values())) or distances is None:
        return [], False
    memory_error = lambda row: row['error'] is not None and 'MPS backend out of memory' in row['error']
    if any(row['error'] is not None and not memory_error(row) for row in rows.values()):
        return [], False
    stop = rows['short'].get('stop') or {}
    first, second = distances
    return [('fifteen seconds with the smallest partitions do not fit in 6.1 GiB', memory_error(rows['smallest15'])),
            ('the leanest way fits', rows['lean15']['error'] is None),
            ('and holds at most 0.2 GiB more than planned', rows['lean15']['heaps'] <= rows['lean15']['planned'] + GiB // 5),
            ('in 5.7 GiB an allocation really fails', memory_error(rows['short'])),
            ('and its numbers are read', stop.get('reason') == 'allocation' and all(
                type(stop.get(key)) is int for key in ('allowed_bytes', 'requested_bytes', 'missing_bytes'))
             and abs(stop['allowed_bytes'] - SHORT) < GiB // 50),
            ('ten seconds fit both ways', rows['smallest10']['error'] is None and rows['lean10']['error'] is None),
            ('and the leanest way holds at least 0.5 GiB less', rows['lean10']['heaps'] < rows['smallest10']['heaps'] - GiB // 2),
            ('the numbers are finite and the linear branch was read out by rows',
             all(row['finite'] for row in numbers.values()) and numbers['lean']['readouts'] > 0),
            ('the leanest way computes what the smallest partitions compute', second <= 2 * first)], True


def main():
    from freevideo_engine.macos_stages import EXACT_HEAPS
    rows = {}
    for key, name, limit, seconds in (('smallest15', 'smallest15', ROOM, 15.1), ('lean15', 'lean15', ROOM, 15.1),
                                      ('short', 'lean15', SHORT, 15.1), ('smallest10', 'smallest10', ROOM, 10.1),
                                      ('lean10', 'lean10', ROOM, 10.1)):
        rows[key] = dict(side('memory, ' + key, 'memory', name, limit, setting=EXACT_HEAPS), planned=planned(seconds, limit))
    folder = tempfile.mkdtemp()
    numbers = {kind: side('attention, ' + kind, 'numbers', kind, folder, setting=EXACT_HEAPS) for kind in KINDS}
    distances = None if any('failed' in row for row in numbers.values()) else apart(folder)
    said, tried = judge(rows, numbers, distances)
    for what, holds in said:
        print('PASS' if holds else 'FAIL', what)
    if tried:
        print('NOTE planned for the leanest way: %.2f GiB at 15 s, %.2f GiB at 10 s'
              % (rows['lean15']['planned'] / GiB, rows['lean10']['planned'] / GiB))
        print('NOTE relative difference: smallest from whole %.2e, leanest from smallest %.2e%s'
              % (*distances, ' (the same bytes)' if not distances[1] else ''))
        print('NOTE one attention takes %.3f s whole, %.3f s smallest, %.3f s leanest, on this Mac'
              % tuple(numbers[kind]['seconds'] for kind in KINDS))
    verdict = 'CANNOT TELL (this Mac did not let it be tried)' if not tried else 'PASS' if all(x for _, x in said) else 'FAIL'
    print('VERDICT:', verdict, flush=True)
    return verdict != 'PASS'


if __name__ == '__main__':
    sys.path.insert(0, sys.argv[1])
    if len(sys.argv) > 3:
        print(json.dumps(memory(sys.argv[4], int(sys.argv[5])) if sys.argv[3] == 'memory' else numbers(*sys.argv[4:6])))
    else:
        sys.exit(main())
