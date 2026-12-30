"""MPC filters that are a sum of parts: Vocal and BB (band boost). The devices here are for filters that stand still.

Measured in MPC 3, 2026-12-26 (archive/work-scripts/vocal-1226): three band passes side by side, Q = .5 + 7.5 * resonance,
each as loud at its peak as its share * Q. Level, key and sample pitch change nothing.
"""
from functools import lru_cache
import cmath
import math

import fx

# Filter number: the share of each band pass and its frequency at cutoff 0 and 1. Vocal 3 (28) follows another law.
FORMANTS = {26: ((1, 75, 2640), (.4, 212, 6800), (.2, 550, 9600)), 27: ((.6, 20, 902), (.3, 38, 7470), (.2, 106, 10000))}
# BB 4 and BB 6 (BB 2 and BB 8 are not matched yet): the dry sound plus a band pass. By resonance: Q of the band pass and its
# peak against the dry sound. Measured 2026-12-26 (archive/work-scripts/mpc-1226), within .5 dB (BB 4) and 1 dB (BB 6) on average.
BOOSTS = {20: ((0, 1.03, 1.98), (.05, 1.46, 2.88), (.13, 2.07, 4.18), (.25, 2.91, 5.98), (.5, 4.55, 9.57), (.75, 6.09, 13.03), (1, 7.54, 16.36)),
          21: ((0, 1.7, 5.23), (.05, 2.31, 7.31), (.13, 3.15, 10.22), (.25, 4.26, 14.15), (.5, 6.27, 21.49), (.75, 8, 27.98), (1, 9.55, 33.86))}
BOOST_RANGE = 21, 18450
STILL = {*FORMANTS, *BOOSTS}
# Up to here one EQ Eight draws Vocal 1 within .3 dB on average; sharper peaks take three Auto Filters.
EQ_RESONANCE = .2
RATE = 44100
# Auto Filter's 12 dB band pass, resonance against Q. Its peak is as loud as its Q, like in MPC.
BAND_PASS_Q = ((0, .5), (.1, .72), (.2, .98), (.3, 1.35), (.45, 2.11), (.6, 3.47), (.8, 8.53))
BANDS = 'llbbbhh'  # two low shelves, three bells, two high shelves
SHELF_Q, BELL_Q = (.5, 1.15), (.35, 8)
# Where the fit starts, by cutoff and resonance: log Hz, gain and Q of each band before their limits, output.
STARTS = {
    (0.45, 0): (3.434, 4.598, 5.844, 7.799, 8.617, 9.008, 9.670, -1.31, -0.661, 0.157, -0.0144, -0.293, -4.44, -4.26, -3.54, -4.64, -2.22, -1.38, -2.35, -1.78, -2.74, -0.528),
    (0.45, 0.1): (4.006, 6.283, 5.867, 6.971, 7.743, 8.818, 9.595, -7.07, 0.247, 0.813, 0.373, 0.38, -0.524, -5.45, -3.14, 11.5, -1.48, -0.341, -1.01, -1.38, -2.51, -7.06),
    (0.45, 0.2): (4.327, 6.272, 5.908, 6.965, 7.735, 8.727, 9.495, -3.72, 0.471, 0.93, 0.794, 0.525, -0.348, -3.22, -1.77, 5.38, -0.654, 0.117, -0.479, 0.00454, -1.55, -3.93),
    (0.75, 0): (3.638, 6.499, 5.258, 6.090, 8.162, 9.108, 9.723, -5.21, -2.97, 0.071, 0.646, 0.0188, -0.711, -1.36, -8.05, -1.89, -1.96, -4.01, -1.56, -4.82, -3.42, -0.531),
    (0.75, 0.1): (3.818, 5.302, 6.989, 7.965, 8.540, 7.329, 9.634, -4.81, -1.13, 0.653, 0.303, 0.68, -0.543, -0.823, -4.11, -8.92, -1.48, -0.284, -1.66, 1.6, -1.52, -0.673),
    (0.75, 0.2): (5.636, 4.025, 6.980, 7.599, 7.950, 8.858, 9.456, -2, -4.56, 1.06, -0.511, 0.296, -0.276, -2.28, -9.29, -2.95, -0.657, -0.233, 0.615, 7.73, -0.73, -0.251),
}


def frequencies(kind, cutoff):
    return [low * (high / low) ** cutoff for _, low, high in FORMANTS[kind]]


def parts(kind, resonance):
    """(share, Hz at cutoff 0 and 1, Q) of the band passes that make a filter; None stands for the dry sound."""
    if kind in FORMANTS:
        return [(share, low, high, .5 + 7.5 * resonance) for share, low, high in FORMANTS[kind]]
    low, high = next(pair for pair in zip(BOOSTS[kind], BOOSTS[kind][1:]) if resonance <= pair[1][0])
    q, peak = (a + (b - a) * (resonance - low[0]) / (high[0] - low[0]) for a, b in zip(low[1:], high[1:]))
    return [None, (peak / q, *BOOST_RANGE, q)]


def decibels(value):
    return 20 * math.log10(max(1e-9, abs(value)))


def response(kind, cutoff, resonance, points):
    """dB of the MPC filter at points on the unit circle."""
    q, result = .5 + 7.5 * resonance, [0] * len(points)
    for (share, _, _), frequency in zip(FORMANTS[kind], frequencies(kind, cutoff)):
        angle = 2 * math.pi * min(frequency, 21500) / RATE
        alpha, cosine = math.sin(angle) / 2 / q, math.cos(angle)
        for n, z in enumerate(points):
            result[n] += share * q * alpha * (1 - z * z) / (1 + alpha - 2 * cosine * z + (1 - alpha) * z * z)
    return [decibels(value) for value in result]


def band(shape, frequency, gain, q, points):
    a, angle = 10 ** (gain / 40), 2 * math.pi * frequency / RATE
    alpha, c = math.sin(angle) / 2 / q, math.cos(angle)
    if shape == 'b':
        top, bottom = (1 + alpha * a, -2 * c, 1 - alpha * a), (1 + alpha / a, -2 * c, 1 - alpha / a)
    else:
        way, slope = 1 if shape == 'l' else -1, 2 * math.sqrt(a) * alpha
        top = (a * (a + 1 - way * (a - 1) * c + slope), way * 2 * a * (a - 1 - way * (a + 1) * c), a * (a + 1 - way * (a - 1) * c - slope))
        bottom = (a + 1 + way * (a - 1) * c + slope, way * -2 * (a - 1 + way * (a + 1) * c), a + 1 + way * (a - 1) * c - slope)
    return [10 * math.log10(abs((top[0] + (top[1] + top[2] * z) * z) / (bottom[0] + (bottom[1] + bottom[2] * z) * z)) ** 2) for z in points]


def settings(p):
    """The limited settings behind the free numbers of the fit."""
    count, result = len(BANDS), []
    for n, shape in enumerate(BANDS):
        low, high = BELL_Q if shape == 'b' else SHELF_Q
        result.append((shape, math.exp(max(math.log(31), min(math.log(19500), p[n]))), 15 * math.tanh(p[count + n]),
                       low * (high / low) ** (1 / (1 + math.exp(-p[2 * count + n])))))
    return result, 12 * math.tanh(p[-1])


def solve(matrix, vector):
    rows = [row[:] + [value] for row, value in zip(matrix, vector)]
    for n in range(len(rows)):
        pivot = max(range(n, len(rows)), key=lambda m: abs(rows[m][n]))
        rows[n], rows[pivot] = rows[pivot], rows[n]
        for m in range(n + 1, len(rows)):
            factor = rows[m][n] / rows[n][n]
            if factor:
                rows[m] = [x - factor * y for x, y in zip(rows[m], rows[n])]
    result = [0] * len(rows)
    for n in reversed(range(len(rows))):
        result[n] = (rows[n][-1] - sum(rows[n][m] * result[m] for m in range(n + 1, len(rows)))) / rows[n][n]
    return result


def fit(target, points, p, steps=40):
    """Least squares (Levenberg-Marquardt). Returns the mean square error in dB and the numbers."""
    count, damping = len(BANDS), .1

    def curves(p):
        bands, output = settings(p)
        return [band(*b, points) for b in bands], output

    def errors(parts, output):
        return [sum(column) + output - goal for goal, *column in zip(target, *parts)]
    parts, output = curves(p)
    error = errors(parts, output)
    cost = sum(x * x for x in error)
    for _ in range(steps):
        slopes = []
        for n in range(len(p)):
            moved = p[:]
            moved[n] += 1e-5
            bands, new_output = settings(moved)
            if n == len(p) - 1:
                slopes.append([(new_output - output) / 1e-5] * len(points))
            else:
                slopes.append([(x - y) / 1e-5 for x, y in zip(band(*bands[n % count], points), parts[n % count])])
        square = [[sum(x * y for x, y in zip(a, b)) for b in slopes] for a in slopes]
        right = [sum(x * y for x, y in zip(a, error)) for a in slopes]
        while damping < 1e8:
            step = solve([[x + damping * (n == m) for m, x in enumerate(row)] for n, row in enumerate(square)], right)
            trial = [x - y for x, y in zip(p, step)]
            new_parts, new_output = curves(trial)
            new_error = errors(new_parts, new_output)
            new_cost = sum(x * x for x in new_error)
            if new_cost < cost:
                break
            damping *= 3
        else:
            break
        done = cost - new_cost < 1e-4 * cost
        p, parts, output, error, cost, damping = trial, new_parts, new_output, new_error, new_cost, max(damping * .4, 1e-7)
        if done:
            break
    return cost / len(points), p


@lru_cache(maxsize=None)
def equalizer(cutoff, resonance):
    """Vocal 1 as the bands of one EQ Eight, and the root mean square error in dB."""
    points = [cmath.exp(-2j * math.pi * 40 * 2 ** (n / 4) / RATE) for n in range(35)]
    target, count = response(26, cutoff, resonance, points), len(BANDS)
    near = min((abs(resonance - r) for _, r in STARTS))
    tries = []
    for (start, r), p in STARTS.items():
        if abs(resonance - r) < near + .06:
            shift = math.log(frequencies(26, cutoff)[0] / frequencies(26, start)[0])
            tries.append(fit(target, points, [x + (shift * (1, 1, 1, 1, 1, .6, .3)[n] if n < count else 0) for n, x in enumerate(p)]))
    error, p = min(tries, key=lambda t: t[0])
    bands, output = settings(p)
    # Live's shelves change less with their Q than the textbook ones (measured).
    return sorted(((shape, hz, gain, .71 * (q / .72) ** 2.3 if shape != 'b' else q) for shape, hz, gain, q in bands),
                  key=lambda b: b[1]), output, math.sqrt(error)


def band_pass_resonance(q):
    for (r0, q0), (r1, q1) in zip(BAND_PASS_Q, BAND_PASS_Q[1:]):
        if q <= q1:
            break
    return r0 + (r1 - r0) * math.log(q / q0) / math.log(q1 / q0)


def vocal_filter(kind, cutoff, resonance):
    """Live devices for a Vocal or BB filter that does not move."""
    if kind == 26 and resonance <= EQ_RESONANCE:
        bands, output, _ = equalizer(cutoff, resonance)
        modes = {'l': 2, 'b': 3, 'h': 5}
        return fx.equalizer([(modes[shape], hz, gain, fx.width(q)) for shape, hz, gain, q in bands], output)
    chains = [('Dry', 1, []) if part is None else
              fx.chain(f'Band {n}', part[0], [fx.auto_filter(2, part[1] * (part[2] / part[1]) ** cutoff, band_pass_resonance(part[3]), Slope='false')])
              for n, part in enumerate(parts(kind, resonance), 1)]
    return [('Blend', {'name': f'Vocal {kind - 25}' if kind in FORMANTS else f'BB {2 * (kind - 18)}', 'chains': chains})]
