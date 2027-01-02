"""The few SciPy signal and filter routines the page service uses, in NumPy alone.

The page service runs in a small environment without SciPy (page_environment), so dubbing, the mix's loudness, the
export's limiter and the score test use these. Each gives SciPy's result: the two filters and the window minimum
exactly, `resample_poly` and `lfilter` to rounding (tests/test_signal_numpy compares them where SciPy is installed).
"""
from math import gcd

import numpy as np


def minimum_filter1d(values, size):
    """scipy.ndimage.minimum_filter1d(values, size, mode='nearest') for a 1-D array."""
    values = np.asarray(values)
    if values.size == 0 or size <= 1:
        return values.copy()
    before = size // 2
    padded = np.pad(values, (before, size - 1 - before), mode='edge')
    return np.lib.stride_tricks.sliding_window_view(padded, size).min(axis=1)


def median_filter_rows(values, size):
    """scipy.ndimage.median_filter(values, size=(1, size)) (mode 'reflect') for a 2-D array: along each row."""
    values = np.asarray(values)
    if values.shape[1] == 0 or size <= 1:
        return values.copy()
    before = size // 2
    # SciPy's 'reflect' repeats the edge sample (d c b a | a b c d), which is NumPy's 'symmetric'.
    padded = np.pad(values, ((0, 0), (before, size - 1 - before)), mode='symmetric')
    return np.median(np.lib.stride_tricks.sliding_window_view(padded, size, axis=1), axis=2)


def _response(sections, tolerance=1e-17, longest=1 << 20):
    """Impulse response of second-order sections [(b, a), ...] run one after another, until it has died away."""
    states = [[0., 0.] for _ in sections]
    out, quiet, peak = [], 0, 0.
    for index in range(longest):
        value = 1. if index == 0 else 0.
        for (b, a), state in zip(sections, states):
            # Transposed direct form II, as scipy.signal.lfilter.
            b0, b1, b2 = (float(v) / float(a[0]) for v in b)
            a1, a2 = (float(v) / float(a[0]) for v in a[1:])
            result = b0 * value + state[0]
            state[0] = b1 * value - a1 * result + state[1]
            state[1] = b2 * value - a2 * result
            value = result
        out.append(value)
        peak = max(peak, abs(value))
        quiet = quiet + 1 if abs(value) <= tolerance * peak and max(abs(s) for st in states for s in st) <= tolerance * peak else 0
        if quiet >= 64:
            break
    return np.asarray(out[:len(out) - quiet + 1] if quiet else out)


def lfilter_sections(sections, values):
    """scipy.signal.lfilter applied for each (b, a) of `sections` in turn along the last axis, from rest.

    The filters FreeVideo uses here (K-weighting) are stable with poles well inside the unit circle, so their impulse
    response dies away within a few thousand samples: the result is the input convolved with it (FFT, in blocks), which
    differs from the recursion only by rounding."""
    values = np.asarray(values, dtype=np.float64)
    response = _response(sections)
    size = values.shape[-1]
    if size == 0:
        return values.copy()
    block = 1 << max(14, int(np.ceil(np.log2(response.size))) + 2)
    step = block - response.size + 1
    spectrum = np.fft.rfft(response, block)
    out = np.zeros(values.shape[:-1] + (size + block,))
    for start in range(0, size, step):
        piece = values[..., start:start + step]
        out[..., start:start + block] += np.fft.irfft(np.fft.rfft(piece, block, axis=-1) * spectrum, block, axis=-1)
    return out[..., :size]


def _kaiser_lowpass(taps, cutoff, beta=5.0):
    """scipy.signal.firwin(taps, cutoff, window=('kaiser', beta)): a low pass with unit gain at 0 Hz."""
    middle = (taps - 1) / 2
    m = np.arange(taps) - middle
    h = cutoff * np.sinc(cutoff * m) * np.kaiser(taps, beta)
    return h / h.sum()


def resample_poly(values, up, down):
    """scipy.signal.resample_poly(values, up, down) for a 1-D array (Kaiser window, beta 5, zero padding)."""
    values = np.asarray(values)
    divisor = gcd(int(up), int(down))
    up, down = int(up) // divisor, int(down) // divisor
    if up == down == 1:
        return values.copy()
    size = values.shape[0]
    wanted = size * up // down + bool(size * up % down)
    rate = max(up, down)
    half = 10 * rate
    h = _kaiser_lowpass(2 * half + 1, 1. / rate) * up
    pre = down - half % down
    remove = (half + pre) // down
    h = np.concatenate([np.zeros(pre), h])
    # SciPy pads the filter's end until upfirdn's output covers the samples kept; the gather below reads zeros there.
    taps = -(-h.size // up)
    phases = np.zeros((up, taps))
    for phase in range(up):
        row = h[phase::up]
        phases[phase, :row.size] = row
    # y[n] = sum_j h[p + j up] x[t // up - j] for t = n down, p = t mod up: each output, one phase of the filter.
    last = (wanted - 1 + remove) * down // up + taps + 1
    padded = np.zeros(max(last, size + taps) + 1)
    padded[taps:taps + size] = values
    out = np.empty(wanted)
    windows = np.lib.stride_tricks.sliding_window_view(padded, taps)
    for first in range(min(up, wanted)):
        # Every `up`-th output has the same phase, and its samples lie `down` further on.
        t, count = (first + remove) * down, (wanted - 1 - first) // up + 1
        at = t // up + 1
        out[first::up] = np.einsum('ij,j->i', windows[at:at + (count - 1) * down + 1:down], phases[t % up][::-1])
    return out.astype(np.result_type(values.dtype, np.float32), copy=False)
