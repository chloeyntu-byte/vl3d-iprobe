"""Choose the time window, find the period, and resample with one linear operator for all signals.

Every signal goes through the same weights, so currents that sum to zero before resampling still do
afterwards.
"""
from __future__ import print_function

import numpy as np


class Window(object):
    def __init__(self):
        self.mode = 'tail'
        self.t0 = self.dt = 0.0
        self.count = 0
        self.period = None
        self.periods = None
        self.per_period = None
        self.note = ''
        self.steady = None

    @property
    def times(self):
        return self.t0 + self.dt * np.arange(self.count)


def _uniform(time, x, n):
    grid = np.linspace(time[0], time[-1], n)
    return grid, np.interp(grid, time, x)


def _autocorrelation_period(time, x):
    """The shortest lag at which the signal repeats itself, or None."""
    n = int(min(16384, max(512, 4 * len(time))))
    grid, y = _uniform(time, x, n)
    y = y - y.mean()
    power = float(np.dot(y, y))
    if power <= 0:
        return None
    spectrum = np.fft.rfft(y, 2 * n)
    r = np.fft.irfft(spectrum * np.conj(spectrum), 2 * n)[:n]
    square = np.cumsum(y * y)
    lags = np.arange(n)
    head = square[n - 1 - lags]                        # energy of the leading part y[0 : n-lag]
    tail = power - np.concatenate(([0.0], square[:-1]))[lags]
    r = r / np.maximum(np.sqrt(np.maximum(head, 0) * np.maximum(tail, 0)), 1e-300)
    limit = int(0.67 * n)                              # at least 1.5 periods must overlap
    below = np.nonzero(r[:limit] < 0.5)[0]
    if not len(below):
        return None
    start = below[0]
    seg = r[start:limit]
    if len(seg) < 3 or seg.max() < 0.9:
        return None
    level = max(0.9, seg.max() - 0.02)
    peaks = np.nonzero((seg[1:-1] >= level) & (seg[1:-1] >= seg[:-2]) & (seg[1:-1] >= seg[2:]))[0]
    if not len(peaks):
        return None
    return (start + 1 + peaks[0]) * (grid[1] - grid[0])


def _mismatch(time, x, period):
    """RMS change over one period, relative to the AC RMS, judged on the last part of the record.

    A difference that a shift of about one time step explains does not count: steep edges are never
    sampled at the same phase twice.
    """
    end = time[-1]
    span = min(4 * period, end - time[0] - period)
    if span <= 0:
        return 1.0
    t = np.linspace(end - span, end, 1024)
    slack = min(1.5 * float(np.median(np.diff(time))), 0.03 * period)
    a = np.interp(t, time, x)
    b = np.array([np.interp(t - period + k * slack, time, x) for k in (-1, -0.5, 0, 0.5, 1)])
    off = np.maximum(np.maximum(a - b.max(axis=0), b.min(axis=0) - a), 0)
    ac = np.sqrt(np.mean((a - a.mean()) ** 2))
    return float(np.sqrt(np.mean(off ** 2)) / ac) if ac > 0 else 0.0


def _crossings(time, x, period):
    """One rising mid-level crossing per period, refined by interpolation."""
    level = 0.5 * (x.max() + x.min())
    up = np.nonzero((x[:-1] < level) & (x[1:] >= level))[0]
    if len(up) < 2:
        return np.array([])
    t = time[up] + (level - x[up]) * (time[up + 1] - time[up]) / (x[up + 1] - x[up])
    keep = [t[-1]]
    for value in t[-2::-1]:                            # walk back one period at a time
        step = keep[-1] - value
        if abs(step - period) < 0.2 * period:
            keep.append(value)
        elif step > 1.2 * period:
            break
    return np.array(keep[::-1])


def find_period(time, signals, tolerance=0.06):
    """(period, index of the reference signal) common to the given signals, or (None, None)."""
    found = []
    for i, x in enumerate(signals):
        period = _autocorrelation_period(time, x)
        if period:
            found.append((period, i))
    if not found:
        return None, None
    longest, ref = max(found)
    span = time[-1] - time[0]
    for k in (1, 2, 3, 4, 5, 6, 8, 10, 12, 16):
        period = k * longest
        if period * 1.5 > span:
            break
        t = _crossings(time, signals[ref], longest)
        if len(t) >= 3:                                # least-squares slope of the crossing times
            n = np.arange(len(t))
            period = k * float(np.polyfit(n, t, 1)[0])
        if all(_mismatch(time, x, period) < tolerance for x in signals):
            return period, ref
    return None, None


def steady_report(time, x, period, periods):
    """Frequency and amplitude period by period over the last `periods` periods of the reference."""
    end = time[-1]
    amplitude, mean = [], []
    for k in range(periods):
        lo, hi = end - (periods - k) * period, end - (periods - k - 1) * period
        t = np.linspace(lo, hi, 257)
        y = np.interp(t, time, x)
        part = x[(time >= lo) & (time <= hi)]
        amplitude.append(float(max(y.max(), part.max() if len(part) else y.max())
                               - min(y.min(), part.min() if len(part) else y.min())))
        mean.append(float(y[:-1].mean()))
    t = _crossings(time, x, period)
    freq = 1.0 / np.diff(t) if len(t) > 1 else np.array([1.0 / period])
    freq = freq[-periods:]
    size = max(np.mean(amplitude), 1e-300)
    return {
        'peakToPeak': [float('%.6g' % a) for a in amplitude],
        'frequencyHz': [float('%.8g' % f) for f in freq],
        'amplitudeDrift': float('%.3g' % ((max(amplitude) - min(amplitude)) / size)),
        'frequencyDrift': float('%.3g' % ((freq.max() - freq.min()) / freq.mean())),
        'meanDrift': float('%.3g' % ((max(mean) - min(mean)) / size)),
    }


def choose(time, references, names, mode='auto', periods=10, max_points=4000, per_period=128, span=None):
    """Pick the window. `references` are the signals that decide on periodicity (rows)."""
    win = Window()
    end, start = float(time[-1]), float(time[0])
    period = ref = None
    if mode in ('auto', 'periods') and len(references) and len(time) > 16:
        period, ref = find_period(time, references)
    if period:
        available = int((end - start) / period + 1e-6)
        count = min(periods, available)
        if count < 1:
            period = None
    if period:
        win.mode, win.period, win.periods = 'periods', period, count
        win.per_period = int(max(16, min(per_period, max_points // count)))
        win.count = win.per_period * count
        win.dt = period / win.per_period
        win.t0 = end - count * period
        win.steady = steady_report(time, references[ref], period, count)
        win.steady['signal'] = names[ref]
        win.steady['steady'] = bool(win.steady['amplitudeDrift'] < 0.03 and win.steady['frequencyDrift'] < 0.01)
        win.note = 'last %d whole periods; period found on %s' % (count, names[ref])
        if count < periods:
            win.note += ' (only %d of %d requested periods are in the result)' % (count, periods)
        if not win.steady['steady']:
            win.note += '; NOT settled: amplitude drifts %.2g %% and frequency %.2g %% over the window' % (
                100 * win.steady['amplitudeDrift'], 100 * win.steady['frequencyDrift'])
        return win
    if mode == 'full':
        win.mode, begin, win.note = 'full', start, 'the whole saved record'
    else:
        begin = start if span is None else max(start, end - span)
        win.note = 'the last %.4g s of the transient' % (end - begin)
        if mode != 'tail':
            win.note = 'no common period found; ' + win.note
    inside = int(np.count_nonzero(time >= begin))
    win.count = int(min(max_points, max(2, inside)))
    win.t0 = begin
    win.dt = (end - begin) / (win.count - 1)
    return win


class Resampler(object):
    """Cubic Hermite weights on the solver's time points; linear where the step size jumps (edges)."""

    def __init__(self, time, target):
        n = len(time)
        i = np.clip(np.searchsorted(time, target, side='right') - 1, 0, n - 2)
        h = np.diff(time)
        s = np.clip((target - time[i]) / h[i], 0.0, 1.0)
        self.lo = int(max(0, i.min() - 1))
        self.hi = int(min(n, i.max() + 3))
        w = np.zeros((len(target), 4))                 # on points i-1, i, i+1, i+2
        w[:, 1], w[:, 2] = 1 - s, s
        inner = (i >= 1) & (i + 2 < n)
        k = i[inner]
        ratio = np.maximum(np.maximum(h[k - 1] / h[k], h[k] / h[k - 1]),
                           np.maximum(h[k + 1] / h[k], h[k] / h[k + 1]))
        rows = np.nonzero(inner)[0][ratio < 2.6]
        k = i[rows]
        if len(rows):
            u = s[rows]
            a, b, c = h[k - 1], h[k], h[k + 1]
            h10, h11 = u * (1 - u) ** 2 * b, u * u * (u - 1) * b
            h01 = u * u * (3 - 2 * u)
            w[rows, 0] = -h10 * b / (a * (a + b))
            w[rows, 1] = (1 - h01) + h10 * (b - a) / (a * b) - h11 * c / (b * (b + c))
            w[rows, 2] = h01 + h10 * a / (b * (a + b)) + h11 * (c - b) / (b * c)
            w[rows, 3] = h11 * b / (c * (b + c))
        self.weights = w
        self.index = np.clip(np.stack([i - 1, i, i + 1, i + 2], axis=1), 0, n - 1) - self.lo

    def __call__(self, values):
        """`values`: solver points [lo, hi) x signals -> target points x signals."""
        out = self.weights[:, 0:1] * values[self.index[:, 0]]
        for j in (1, 2, 3):
            out += self.weights[:, j:j + 1] * values[self.index[:, j]]
        return out


def strictly_increasing(time):
    """Mask of the points to keep so that time rises strictly (breakpoints can repeat a time)."""
    keep = np.ones(len(time), dtype=bool)
    keep[:-1] = np.diff(time) > 0
    return keep
