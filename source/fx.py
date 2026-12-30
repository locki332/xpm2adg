"""Approximate MPC insert effects with Live stock devices.

Values were read from the MPC 3 effect windows. Knobs that only show 0-100 there
(Akai reverb times, compressor attack and release, modulation rates) are estimates.
"""
from functools import partial
import gzip
import itertools
import json
import math
import struct
from copy import deepcopy
from pathlib import Path
import xml.etree.ElementTree as ET

JUCE = '.ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+'


def decode(text):
    size, _, body = text.partition('.')
    data, pos = bytearray(int(size)), 0
    for char in body:
        value = JUCE.index(char)
        for bit in range(6):
            if value >> bit & 1 and pos + bit < len(data) * 8:
                data[(pos + bit) // 8] |= 1 << (pos + bit) % 8
        pos += 6
    return bytes(data)


def parameters(text, low=0):
    """Parameter values by number (AIR and VST2 layout) or by short name. low is the least value of a knob."""
    data = decode(text)
    start = 164 if data[:4] == b'CcnK' else 80 if data[8:12] == b'AIR ' else 0
    if start:
        count = (len(data) - start) // 4
        values = dict(enumerate(struct.unpack_from(f'<{count}f', data, start)))
    else:
        values, pos = {}, 0
        while pos + 12 <= len(data):
            size = int.from_bytes(data[pos:pos + 8], 'little')
            name = data[pos + 8:pos + 8 + size]
            if 1 <= size <= 24 and pos + 12 + size <= len(data) and all(32 <= c < 127 for c in name):
                values[name.decode()], = struct.unpack_from('<f', data, pos + 8 + size)
                pos += 12 + size
            else:
                pos += 1
    if not values or not all(math.isfinite(v) and low - .001 <= v <= 1.001 for v in values.values()):
        raise ValueError('unknown effect data')
    return {k: min(1, max(low, v)) for k, v in values.items()}


def named(values, order):
    """Give the numbered Akai layout the names of the newer one."""
    return values if 0 not in values else {name: values[i] for name, i in order.items()}


def geometric(low, high, value):
    return low * (high / low) ** value


def curve(points, value):
    for (a, low), (b, high) in zip(points, points[1:]):
        if value <= b:
            return geometric(low, high, (value - a) / (b - a))
    return points[-1][1]


# Beat rates of the Live 12.0 Auto Filter and Auto Pan in bars, indexes 0-21.
RATES = (1/64, 1/48, 1/32, 1/24, 1/16, 1/12, 1/8, 1/6, 3/16, 1/4, 5/16, 1/3, 3/8, 1/2, 3/4, 1, 1.5, 2, 3, 4, 6, 8)
# 1, 1/2, 1/4D, 1/4, 1/8D, 1/8, 1/16D, 1/16, 1/32D in sixteenths (measured on the synced Akai delays).
DELAY_STEPS = (16, 8, 6, 4, 3, 2, 1.5, 1, .75)
# Steps of the synced AIR Delay in sixteenths: 1/32, 1/16T, 1/32D ... 1/1, 5/4, 3/2, 2/1 (measured).
AIR_STEPS = (1/2, 2/3, 3/4, 1, 4/3, 3/2, 2, 8/3, 3, 4, 16/3, 6, 8, 10, 12, 14, 16, 20, 24, 32)
# Sync steps of the Akai sweeps and pans in bars, first to last (measured).
SWEEP_BARS = (8, 6, 4, 3, 2, 1, 1/2, 3/8, 1/4, 3/16, 1/8, 3/32, 1/16, 3/64, 1/32)
SIXTEENTHS = (1, 2, 3, 4, 5, 6, 8, 16)


def rate_index(bars):
    return min(range(len(RATES)), key=lambda i: abs(math.log(RATES[i] / bars)))


def room_gain(target, seconds):
    """Gain that brings the Reverb of Live, louder the longer it is (measured), to target dB over the dry signal."""
    return 10 ** ((target + 10.9 - 14.2 * math.log10(max(.2, seconds))) / 20)


def reverb(seconds, predelay, low, high, mix, width=1):
    low, high = max(20, low), min(20000, high)
    span = max(.5, min(9, math.log2(max(high / low, 1.01))))
    return 'Reverb', {
        'DecayTime': max(200, min(60000, seconds * 1000)), 'PreDelay': max(.5, min(249, predelay)),
        # Live names these by the band they keep: High is its Lo Cut button.
        'BandHighOn': str(low > 25).lower(), 'BandLowOn': str(high < 18000).lower(),
        'BandFreq': max(50, min(18000, math.sqrt(low * high))), 'BandWidth': span,
        'StereoSeparation': 100 * width, 'MixDirect': mix}


def akai_reverb(low, high, soft, loud):
    """Seconds and wet level at both ends of Decay."""
    order = {'DryWet': 12, 'Decay': 9, 'PreDel': 8, 'Lo Cut': 5, 'Hi Cut': 1}

    def convert(values):
        v = named(values, order)
        seconds = geometric(low, high, v['Decay'])
        room = reverb(seconds, 100 * v['PreDel'] ** 2, geometric(20, 1000, v['Lo Cut']),
                      geometric(20000, 1000, v['Hi Cut']), 1)
        return akai_blend([room], v['DryWet'], 'Reverb', room_gain(soft + (loud - soft) * v['Decay'], seconds))
    return convert


LARGE_REVERB = akai_reverb(.52, 4.4, -6.2, -2)


def spring_reverb(v):
    seconds = curve(((0, 1.3), (.25, 2.2), (.5, 2.9), (.75, 4.5), (1, 8)), v[1])
    # The spring itself passes about 300 to 2000 Hz.
    room = reverb(seconds, 250 * v[0] ** 2, max(300, geometric(20, 1000, v[2])), 2000, 1, v[4])
    return akai_blend([room], min(v[5], 2 * v[5] ** 2), 'Spring Reverb', room_gain(5.5 + 2.4 * v[1], seconds), 1 - v[5] ** 2)


def air_reverb(v):
    seconds = curve(((0, .9), (.25, 2.1), (.5, 3), (.75, 6.7), (1, 60)), v[4])
    room = reverb(seconds, 250 * v[1] ** 2, geometric(1, 1000, v[0]), geometric(1000, 20000, v[7]), 1, v[17])
    level = room_gain(curve(((0, 16.5), (.5, 18.5), (.75, 20.8), (1, 23)), v[4]) - 20, seconds)
    return akai_blend([room], math.sin(v[8] * math.pi / 2), 'AIR Reverb', level, math.cos(v[8] * math.pi / 2))


# The template is an old Ping Pong Delay: in that mode Live ignores the free times (71 and 1 ms, measured).
PLAIN_DELAY = {'DelayLine_CompatibilityMode': 0}


def free(seconds):
    """One side of the Delay at a time of its own."""
    return {'Sync': 'false', 'Time': max(.001, min(5, seconds))}


SHORTEST = 2 / 3  # sixteenths: a sixteenth minus a third


def tempo(length, short=False):
    """One side of the Delay in sixteenths; Live reaches from a sixteenth minus a third to a bar plus a third.

    With short, lengths below that are left to Echo.
    """
    if short and .12 < length < SHORTEST:
        return {'Short': length}
    if not .6 < length < 21.4:
        raise ValueError('delay length outside Live')
    step = min(range(8), key=lambda i: (abs(length / SIXTEENTHS[i] - 1), i))
    return {'Sync': 'true', 'SyncedSixteenth': step, 'Offset': max(-.333, min(.333, length / SIXTEENTHS[step] - 1))}


# Echo counts in divisions from 1/64 (-6) to 1/1 (0), as notes, triplets or dotted.
ECHO_LENGTHS = [(2 ** (division + 4) * factor, division, mode) for division in range(-6, 1) for mode, factor in enumerate((1, 2 / 3, 1.5))]
# Echo's filter is 6 dB down at its frequency, the one of Delay 3 dB: this far apart they sound alike.
ECHO_FILTER = 1.3


def echo(left, feedback, mix, right, low, high):
    """The Live Echo as a plain delay, for sides shorter than Delay has. Times, levels and repeats match Delay (measured)."""
    settings = {'Feedback': min(.95, feedback), 'DryWet': mix}
    for side, own in (('L', left), ('R', right or left)):
        length = own.get('Short') or SIXTEENTHS[own['SyncedSixteenth']] * (1 + own['Offset'])
        step, division, mode = min(ECHO_LENGTHS, key=lambda e: (abs(length / e[0] - 1), e[2]))
        settings.update({f'Delay_SyncedDivision{side}': division, f'Delay_SyncMode{side}': mode, f'Delay_Offset{side}': length / step - 1})
    if low or high:
        settings.update(Filter_On='true', Filter_HighPassFrequency=max(20, (low or 20) / ECHO_FILTER),
                        Filter_LowPassFrequency=min(20000, (high or 20000) * ECHO_FILTER))
    return [('Echo', settings)]


def delay(left, feedback, mix, right=None, low=None, high=None):
    """low and high are the edges of the filter, which works on every echo."""
    if 'Short' in left or 'Short' in (right or left):
        return echo(left, feedback, mix, right, low, high)
    sides = {f'DelayLine_{field}{side}': value for side, own in (('L', left), ('R', right or left)) for field, value in own.items()}
    if low or high:
        high = min(18000, high or 18000)
        low = max(20, low or 20, 2500 / high, high / 512)
        sides.update(Filter_On='true', Filter_Frequency=math.sqrt(low * high), Filter_Bandwidth=max(.5, min(9, math.log2(high / low))))
    return [('Delay', {**PLAIN_DELAY, **sides, 'Feedback': min(.95, feedback), 'DryWet': mix})]


def mixed(wet, dry):
    """Dry/Wet of the Delay for these two levels, and the gain that goes with it: Live uses cos^2 and sin^2 (measured)."""
    return 2 / math.pi * math.atan2(math.sqrt(wet), math.sqrt(dry)), utility(decibels(wet + dry))


def echoes(name, wet, dry, feedback, left, right=None, loop=None, low=None, high=None, every=False, before=(), after=(), shape=()):
    """A delay as MPC mixes it. loop holds the sides of the repeats when they differ from the first echo.

    The Akai loops filter from the second echo on, but Live from the first. Unless every echo is filtered,
    the first one gets a chain of its own, where shape gives it its tone.
    """
    before, after = list(before), list(after)
    filtered = {'low': low, 'high': high}
    if feedback < .02:
        loop, filtered = None, filtered if every else {}
    if not loop and (every or not (low or high)):
        if not before and not after:
            mix, trim = mixed(wet, dry)
            if 'Short' in left or 'Short' in (right or left):
                mix = wet / max(.001, wet + dry)  # Echo fades both in a straight line
            return delay(left, feedback, mix, right, **filtered) + trim
        return [('Blend', {'wet': wet, 'dry': dry, 'devices': before + delay(left, feedback, 1, right, **filtered), 'name': name})]
    first = before + delay(left, 0, 1, right, **(filtered if every else {}))
    back = loop or (left, right)
    again = delay(back[0], feedback, 1, back[1], **filtered)
    return [('Blend', {'chains': [('First', wet, first + list(shape) + after), ('Repeats', wet * feedback, first + again + after), ('Dry', dry, [])],
                       'name': name})]


def damping(v):
    # One pole in the loop, 300 Hz to open; the steeper filter of Live meets it 6 dB down.
    return None if v.get('Damping', 1) > .95 else 1.33 * geometric(300, 20000, v['Damping'])


def synced_delay(mono):
    def convert(values):
        v = {**values, **named(values, {'DryWet': 12, 'Time': 8, 'Feedbk': 4})}
        return echoes('Delay', v['DryWet'], 1 - v['DryWet'], v['Feedbk'], tempo(DELAY_STEPS[round(v['Time'] * 8)]),
                      high=damping(v), before=[('StereoGain', {'Mono': 'true'})] if mono else ())
    return convert


# 1/64, 1/32, 1/16T, 1/32D, 1/16, 1/8T, 1/16D, 1/8 ... 1/1 in sixteenths.
DIFF_STEPS = (1/4, 1/2, 2/3, 3/4, 1, 4/3, 3/2, 2, 8/3, 3, 4, 16/3, 6, 8, 32/3, 12, 16)


# Where the energy of a smeared echo lies, in parts of its delay time at full Diffusion, and the sign of each part.
# The signs keep the sum of the five as loud as one echo at every pitch.
DIFFUSION = ((-.5, 1), (-.225, 1), (0, 1), (.19, -1), (.54, 1))
SIXTEENTH_SECONDS = .125  # at 120 BPM


def diff_delay(v):
    # The older layout has five values and always follows the tempo.
    if v.get(8, 1) < .5:
        raise ValueError('unsynced time not measured')
    length = DIFF_STEPS[round(v[1] * 16)]
    once = tempo(length)
    wet, dry, spread, high = 1 - (1 - v[0]) ** 2, 1 - v[0] ** 2, v[4] ** 2, 1.33 * geometric(700, 4100, v[3])
    if spread < .01:
        return echoes('AIR Diff Delay', wet, dry, v[2], once, high=high, every=True)

    # MPC smears each echo over a time that grows with the square of the knob, earlier on the left (measured).
    # One delay would be a clear second hit, so five softer ones share the echo.
    def side(share, seconds):
        return tempo(max(.67, min(21.3, length * (1 + spread * (share + seconds / (length * SIXTEENTH_SECONDS))))))
    chains = []
    for number, (share, sign) in enumerate(DIFFUSION, 1):
        turned = [] if sign > 0 else [('StereoGain', {'PhaseInvertL': 'true', 'PhaseInvertR': 'true'})]
        chains.append((f'Echo {number}', wet / math.sqrt(len(DIFFUSION)),
                       delay(side(share, -.04), v[2] if v[2] >= .02 else 0, 1, side(share, .04), high=high) + turned))
    return [('Blend', {'chains': chains + [('Dry', dry, [])], 'name': 'AIR Diff Delay'})]


def air_delay(v):
    """0 time, 1 sync, 2 left/right ratio, 3 feedback, 4 high damp, 7 low cut, 8 width, 9 mix."""
    clock, base = (partial(tempo, short=True), AIR_STEPS[round(v[0] * 19)]) if v[1] > .5 else (free, 2 * v[0] ** 2)
    feedback, shift, note = .86 * v[3], abs(v[2] - .5), []
    if v[1] > .5:
        # Lengths Live does not have go to the next octave.
        longest = base
        while base > 21.3:
            base /= 2
        note = [('Note', '딜레이 박자')] if base != longest else []
    settings = dict(low=None if v[7] < .1 else geometric(20, 1000, v[7]) / 1.33, high=None if v[4] > .95 else 1.33 * geometric(450, 15000, v[4]),
                    every=True)
    wet, dry = min(1, 4 * v[9] ** 2), min(1, 4 * (1 - v[9]) ** 2)
    if shift < .02:
        return echoes('AIR Delay', wet, dry, feedback, clock(base), **settings) + note
    # One side starts early and the other one gets softer; both repeat at the full time.
    # Width mixes the sides like a Utility and also decides how much softer (measured from 0 to 1).
    sides, width = (clock(base * (1 - shift)), clock(base)), max(0, min(1, v.get(8, 1)))
    angle = math.atan(1 - (1 - v[3]) * width * (2 * shift) ** 1.6)
    way = -1 if v[2] < .5 else 1
    turn = [('StereoGain', {'Balance': way * (1 - angle / (math.pi / 4)), 'Gain': 1 / (math.sqrt(2) * math.cos(angle)),
                            **({'StereoWidth': width} if width < .99 else {})})]
    left, right = sides if way < 0 else sides[::-1]
    return echoes('AIR Delay', wet, dry, feedback, left, right, (clock(base), None), **settings, after=turn) + note


def auto_filter(kind, frequency, resonance, **extra):
    # The Live 12.0 device counts cutoff and sweeps in semitones.
    note = 69 + 12 * math.log2(max(20, min(19900, frequency)) / 440)
    return 'AutoFilter', {'FilterType': kind, 'Cutoff': max(20, min(135, note)), 'Resonance': resonance, **extra}


def blend(device, wet, name):
    """Auto Filter has no dry/wet control: mix it with a dry rack chain."""
    return device if wet > .995 else ('Blend', {'wet': wet, 'devices': [device], 'name': name})


def akai_blend(devices, wet, name, gain=1, dry=None):
    """Dry and wet chains at the levels of MPC. Akai effects fade both in a straight line (measured)."""
    dry = 1 - wet if dry is None else dry
    if dry < .005:
        return devices + utility(decibels(wet * gain))
    return [('Blend', {'wet': wet, 'dry': dry, 'devices': devices + utility(decibels(gain)), 'name': name})]


def akai_filter(kind):
    def convert(values):
        v = named(values, {'Freq': 12, 'Res': 8})
        frequency = geometric(10, 20000, v['Freq'])
        # At the end of its travel the filter passes everything.
        return [auto_filter(kind, frequency, v['Res'])] if (frequency > 20 if kind else frequency < 19000) else []
    return convert


def equalizer(bands, output=0):
    """bands: (Eq8 mode, Hz, dB or None for a cut, width)."""
    settings = {}
    for number, (mode, frequency, gain, band) in enumerate(b for b in bands if b[2] is None or abs(b[2]) > .1):
        path = f'Bands.{number}/ParameterA/'
        settings.update({path + 'IsOn': 'true', path + 'Mode': mode, path + 'Freq': max(30, frequency),
                         path + 'Gain': max(-15, min(15, gain or 0)), path + 'Q': geometric(.3, 18, band)})
    if abs(output) > .1:
        settings['GlobalGain'] = max(-12, min(12, output))
    return [('Eq8', settings)] if settings else []


EQ_RANGES = ((22, 1000), (82, 3900), (220, 10000), (560, 20000))


def eq_four(values):
    v = named(values, {f'{field}{n + 1}': 12 - 4 * n + i for n in range(4) for i, field in enumerate(('Freq', 'Q', 'Gain'))})
    return equalizer([(3, geometric(*EQ_RANGES[n], v[f'Freq{n + 1}']), 36 * v[f'Gain{n + 1}'] - 18, v[f'Q{n + 1}'])
                      for n in range(4)])


def eq_shelves(values):
    # The numbered layout runs from the high shelf down, as read in MPC on Vintage-Kit-8 Oh 8 Kit 1.
    v = named(values, {'HiFreq': 0, 'HiGain': 2, 'Freq2': 4, 'Q2': 5, 'Gain2': 6, 'Freq1': 8, 'Q1': 9, 'Gain1': 10,
                       'LowFreq': 12, 'LowGain': 14})
    peaks = [(3, geometric(*EQ_RANGES[n], v[f'Freq{n}']), 36 * v[f'Gain{n}'] - 18, v[f'Q{n}']) for n in (1, 2)]
    return equalizer([(2, geometric(*EQ_RANGES[0], v['LowFreq']), 36 * v['LowGain'] - 18, .21), *peaks,
                      (5, geometric(*EQ_RANGES[3], v['HiFreq']), 36 * v['HiGain'] - 18, .21)])


def chain(name, gain, devices):
    """One chain of a Blend; a chain fader stops at +6 dB, a Utility goes on from there."""
    return (name, gain, devices) if gain <= 1.99 else (name, 1, devices + utility(decibels(gain)))


def high_shelf(v):
    """HP Shelving Filter: the dry sound plus or minus its own high pass (measured in MPC, 2026-12-26, within .1 dB at the kits' settings)."""
    gain = 10 ** ((36 * v['Gain'] - 18) / 20) - 1
    if abs(gain) < .02:
        return []
    turned = [('StereoGain', {'PhaseInvertL': 'true', 'PhaseInvertR': 'true'})] if gain < 0 else []
    high = auto_filter(1, geometric(22, 19560, v['Freq']), vocal.band_pass_resonance(.5 + 7.5 * v['Res']), Slope='false')
    return [('Blend', {'name': 'HP Shelving Filter', 'chains': [('Dry', 1, []), chain('High', abs(gain), [high] + turned)]})]


def drive(amount, mix, threshold=-8, output=1):
    """Clip at the MPC threshold; Saturator clips at 0 dB, so shift the signal there and back."""
    return 'Saturator', {'PreDrive': min(36, 60 * amount ** 2 - threshold),
                         'PostDrive': max(-36, threshold + 20 * math.log10(max(.02, output))), 'DryWet': mix}


PRE_SHAPE = {'bell': ((0, 405), (.25, 450), (.5, 470), (.75, 491), (1, 475)), 'width': ((0, .85), (.25, 2), (.5, 1.3), (.75, .85), (1, .72)),
             'shelf': ((0, 717), (.25, 409), (.5, 740), (.75, 1345), (1, 2654)), 'slope': ((0, 1.34), (.25, .92), (.5, .75), (.75, .62), (1, .7))}
PRE_SHAPE_GAIN = {'bell': (-4.4, -10.9, 0, 4.6, 7.2), 'shelf': (5.4, 3.3, 0, -5.3, -15)}


AIR_INPUT = 6  # AIR effects with a threshold read their input 6 dB louder than it is (measured in three of them)
SINOID_FOLD, DIGITAL_CLIP = 4, 5  # Saturator shapes in the 12.0 format of our files; 12.1 moved them up by one


def distortion(v):
    """Measured in MPC. Edge is left out: it hardly matters below .5.

    Wrap clips u at the threshold and folds it: .79 sin(2.98 u). Live's Sinoid Fold is sin(pi/2 x).
    """
    wet = v[8] ** 2
    if wet < .005:
        return []
    threshold = 20 * v[3] - 20 - AIR_INPUT
    wrap = v[0] >= .75
    before, after = (4.9, -1) if .25 <= v[0] < .75 else (0, 0)  # Soft against Analog Clip
    chain = []
    if abs(v[1] - .5) > .02:
        at = {k: curve(points, v[1]) for k, points in PRE_SHAPE.items()}
        n = min(3, int(4 * v[1]))
        gain = {k: g[n] + (4 * v[1] - n) * (g[n + 1] - g[n]) for k, g in PRE_SHAPE_GAIN.items()}
        chain.append(('Eq8', {f'Bands.{n}/ParameterA/{k}': x for n, band in enumerate((
            {'IsOn': 'true', 'Mode': 3, 'Freq': at['bell'], 'Gain': gain['bell'], 'Q': at['width']},
            {'IsOn': 'true', 'Mode': 5, 'Freq': at['shelf'], 'Gain': gain['shelf'], 'Q': at['slope']})) for k, x in band.items()}))
    # Saturator clips at 0 dB: shift the signal there and back.
    drive, out = Into(60 * v[2] ** 2 - threshold + before), threshold + decibels(v[6] ** 2) + after
    if wrap:
        chain += [('Saturator', {'Type': DIGITAL_CLIP, 'PreDrive': drive, 'PostDrive': 0, 'DryWet': 1}),
                  ('Saturator', {'Type': SINOID_FOLD, 'PreDrive': decibels(2.98 / (math.pi / 2)),
                                 'PostDrive': Level(out + decibels(.79)), 'DryWet': 1})]
    else:
        chain.append(('Saturator', {'PreDrive': drive, 'PostDrive': Level(out), 'DryWet': 1}))
    cut = 1000 * 20 ** v[5]
    if cut < 18000:
        chain.append(('Eq8', {'Bands.0/ParameterA/IsOn': 'true', 'Bands.0/ParameterA/Mode': 6, 'Bands.0/ParameterA/Freq': cut, 'Bands.0/ParameterA/Q': .71}))
    return akai_blend(chain, wet, 'AIR Distortion')


def fuzz_wah(v):
    chain = []
    if v[2] >= .5 and v[0] * v[3] > .005:
        chain.append(drive(v[4], v[0] * v[3]))
    if v[7] >= .5 and v[0] * v[8] > .005:
        ends = geometric(50, 4000, v[10]), geometric(50, 4000, v[11])
        sweep = v[17] * 12 * abs(math.log2(ends[0] / ends[1]))
        motion = ({'ModHub': min(127, sweep)} if v[15] >= .5 else
                  {'LfoAmount': min(30, sweep / 2), 'Lfo/RateType': 1, 'Lfo/BeatRate': rate_index(geometric(2, 1/16, v[16]))})
        device = auto_filter((0, 2, 1)[round(v[14] * 2)], math.sqrt(ends[0] * ends[1]), (v[12] + v[13]) / 2, **motion)
        chain.append(blend(device, v[0] * v[8], 'AIR Distortion Filter'))
    return chain if v[1] < .5 else chain[::-1]


def autopan(values):
    v = named(values, {'DryWet': 12, 'Rate': 8})
    return [('AutoPan', {'Lfo/LfoAmount': v['DryWet'], 'Lfo/BeatRate': rate_index(SWEEP_BARS[round(v['Rate'] * 14)])})]


class Level(float):
    """A level in MPC dBFS; finish() moves it to the level the pad has in Live."""


class Into(float):
    """Gain in front of a fixed threshold, in MPC dB; finish() makes up for the level the pad has in Live."""


def decibels(gain):
    return 20 * math.log10(max(1e-6, gain))


def nearest(value, options):
    return min(range(len(options)), key=lambda i: abs(math.log(value / options[i])))


def utility(gain):
    return [('StereoGain', {'Gain': 10 ** (gain / 20)})] if abs(gain) > .1 else []


def compressor(threshold, ratio, attack, release, gain, mix, knee=0):
    return [('Compressor2', {
        'Threshold': Level(threshold), 'Ratio': max(1, ratio), 'Attack': max(.01, attack), 'Release': max(1, min(3000, release)),
        'Gain': max(-36, min(36, gain)), 'Knee': 18 * knee, 'Model': 0, 'DryWet': mix})]


# Positions of the Glue Compressor switches; its last release step is Auto.
GLUE_RATIO, GLUE_ATTACK = (2, 4, 10), (.01, .1, .3, 1, 3, 10, 30)
GLUE_RELEASE = (100, 200, 400, 600, 800, 1200)


def glue(threshold, ratio, attack, release, gain, mix):
    if ratio < 1.5:  # below the smallest Glue ratio
        return compressor(threshold, ratio, attack, release, gain, mix)
    return [('GlueCompressor', {
        'Threshold': Level(threshold), 'Ratio': nearest(ratio, GLUE_RATIO), 'Attack': nearest(attack, GLUE_ATTACK),
        'Release': nearest(release, GLUE_RELEASE), 'Makeup': max(0, min(20, gain)), 'DryWet': mix}), *utility(min(0, gain))]


def bus_compressor(values):
    v = named(values, {'DryWet': 12, 'Ratio': 13, 'Attack': 8, 'Rels': 4, 'Output': 5, 'Thresh': 0})
    return glue(50 * v['Thresh'] - 50, 1 + 19 * v['Ratio'], geometric(.1, 100, v['Attack']), geometric(20, 2000, v['Rels']),
                30 * v['Output'] - 6, v['DryWet'])


def akai_compressor(kind):
    def convert(values):
        v = named(values, {'DryWet': 12, 'Thresh': 13, 'Input': 8, 'Ratio': 9, 'Attack': 4, 'Knee': 5, 'Rels': 0, 'Output': 1})
        push = 24 * v['Input'] - 6
        # Live has no input knob: lower the threshold and add the gain behind it.
        settings = (50 * v['Thresh'] - 50 - push, 1 + 19 * v['Ratio'], geometric(.1, 100, v['Attack']),
                    geometric(20, 2000, v['Rels']) * (2 if kind == 'opto' else 1), push + 30 * v['Output'] - 6, v['DryWet'])
        return glue(*settings) if kind == 'vintage' else compressor(*settings, v['Knee'])
    return convert


def air_compressor(v):
    return compressor(60 * v[0] - 60, curve(((0, 1), (.5, 2), (1, 100)), v[1]), curve(((0, .1), (.5, 6), (1, 300)), v[3]),
                      curve(((0, 10), (.5, 200), (1, 4000)), v[4]), 30 * v[5], v[6], v[2])


def limiter(gain, ceiling, release):
    return [('Limiter', {'Gain': max(-24, min(24, gain)), 'Ceiling': Level(ceiling),
                         'Release': min(3000, curve(((0, .1), (.5, 320), (1, 10000)), release))})]


def air_maximizer(v):
    threshold, ceiling = 40 * v[0] - 40 - AIR_INPUT, 20 * v[1] - 20
    return limiter(ceiling - threshold, ceiling, v[3])


def air_limiter(v):
    ceiling = 24 * v[1] - 24
    return limiter(48 * v[0] - 18 + AIR_INPUT + ceiling, ceiling, v[3])


def vintage(_):
    """MPC3000 and MPC60 store no settings: one light saturation for all."""
    return [('Saturator', {'PreDrive': 4, 'PostDrive': -4, 'DryWet': 1})]


# MPC does not hold a plain sample: it mixes it with the last one by the phase of its counter, which tears the
# sound. A plain hold in front comes closest: its share of the rate and its mix, by how far Decim turns the rate
# down (steps of .004; computed from the law of MPC and the holds of Live's Redux). A third number is the post
# filter of that hold, which lets a slow one be mixed louder without hiss: it cuts at rate * 2^(value - 1).
FIRST_HOLD = {
    5: (0.0842, 0.25), 6: (0.102, 0.25), 7: (0.12, 0.3), 8: (0.12, 0.3), 9: (0.12, 0.3), 10: (0.12, 0.3), 11: (0.1533,
    0.3), 12: (0.3926, 1), 13: (0.3926, 1), 14: (0.3589, 1), 15: (0.3926, 1), 16: (0.3589, 1), 17: (0.3281, 1), 18:
    (0.4697, 1), 19: (0.3589, 1), 20: (0.4294, 1), 21: (0.4294, 1), 22: (0.562, 1), 23: (0.4697, 1), 24: (0.6724, 1),
    25: (0.4697, 1), 26: (0.4294, 1), 27: (0.1533, 0.3), 28: (0.7355, 1), 29: (0.562, 1), 30: (0.6724, 1), 31: (0.1533,
    0.3), 32: (0.7355, 1), 33: (0.7355, 1), 34: (0.7355, 1), 35: (0.1719, 0.25), 36: (0.88, 1), 37: (0.88, 1), 38:
    (0.0662, 0.2, 3), 39: (0.0293, 0.12, 3), 40: (0.0257, 0.25), 41: (0.0473, 0.25), 42: (0.0869, 0.25), 43: (0.12,
    0.3), 44: (0.12, 0.3), 45: (0.3926, 1), 46: (0.3281, 1), 47: (0.3589, 1), 48: (0.3281, 1), 49: (0.3926, 1), 50:
    (0.562, 1), 51: (0.5138, 1), 52: (0.4697, 1), 53: (0.562, 1), 54: (0.4697, 1), 55: (0.562, 1), 56: (0.1958, 0.3),
    57: (0.1847, 0.25), 58: (0.1255, 0.25, 2.3), 59: (0.0649, 0.12), 60: (0.0078, 0.06), 61: (0.0613, 0.25), 62: (0.12,
    0.3), 63: (0.3926, 1), 64: (0.3926, 1), 65: (0.6724, 1), 66: (0.6147, 1), 67: (0.5138, 1), 68: (0.562, 1), 69:
    (0.6147, 1), 70: (0.7355, 1), 71: (0.7355, 1), 72: (0.1088, 0.2, 3), 73: (0.0403, 0.2, 2.3), 74: (0.0711, 0.25), 75:
    (0.12, 0.3), 76: (0.6147, 1), 77: (0.6147, 1), 78: (0.4697, 1), 79: (0.562, 1), 80: (0.7355, 1), 81: (0.1533, 0.3),
    82: (0.0963, 0.2, 3), 83: (0.12, 0.3), 84: (0.3926, 1), 85: (0.562, 1), 86: (0.25, 0.3), 87: (0.562, 1), 88:
    (0.5138, 1), 89: (0.1862, 0.25), 90: (0.0791, 0.12, 3), 91: (0.12, 0.3), 92: (0.4294, 1), 93: (0.562, 1), 94:
    (0.7355, 1), 95: (0.2324, 0.25), 96: (0.0549, 0.12), 97: (0.4294, 1), 98: (0.6147, 1), 99: (0.562, 1), 100: (0.8045,
    1), 102: (0.4294, 1), 104: (0.8045, 1), 106: (0.12, 0.3), 108: (0.8045, 1), 110: (0.4294, 1), 112: (0.2293, 0.25),
    114: (0.7355, 1), 116: (0.12, 0.3), 118: (0.1334, 0.25, 3), 120: (0.3194, 0.3), 122: (0.3194, 0.3), 124: (0.4981,
    0.25), 126: (0.1958, 0.3), 128: (0.1958, 0.3), 130: (0.1533, 0.3), 132: (0.1533, 0.3), 134: (0.25, 0.3), 136:
    (0.1958, 0.3), 138: (0.3194, 0.3), 140: (0.1533, 0.3), 142: (0.25, 0.3), 144: (0.0588, 0.25), 146: (0.1533, 0.3),
    148: (0.1958, 0.3), 150: (0.25, 0.3), 152: (0.4697, 1), 154: (0.1533, 0.3), 156: (0.25, 0.3), 158: (0.25, 0.3), 160:
    (0.25, 0.3), 162: (0.25, 0.3), 164: (0.3, 1), 166: (0.4079, 0.3), 168: (0.3, 1), 170: (0.3589, 1), 172: (0.3589, 1),
    174: (0.3, 1), 176: (0.3281, 1), 178: (0.3281, 1), 180: (0.3926, 1), 182: (0.3926, 1), 184: (0.5138, 1), 186:
    (0.3281, 1), 188: (0.5138, 1),
}


def redux(rate, bits, mix):
    if mix < .005 or (rate > 39000 and bits > 15.5):
        return []
    return [('Redux2', {'SampleRate': rate, 'BitDepth': bits, 'DryWet': mix})]


def torn_hold(depth, value, bits=16):
    """The sample and hold of Resampler (depth .4) and Decimator (.8): 44.1 kHz * (1 - depth * Decim)^4, measured."""
    rate = 44100 * (1 - depth * value) ** 4
    share, mix, *post = FIRST_HOLD.get(round(depth * value / .004), (0, 0))
    first = redux(max(20, share * rate), 16, mix)
    if first and post:
        first[0][1].update(EnablePostFilter='true', PostFilterValue=post[0])
    if rate > 44000 and bits > 15.5:
        return []
    return first + [('Redux2', {'SampleRate': max(20, rate), 'BitDepth': bits, 'DryWet': 1})]


def sp1200(_):
    return redux(26040, 12, 1)


def sp1200_ring(values):
    v = named(values, {'DryWet': 0, 'Decim': 1, 'BitReduc': 2})
    return redux(geometric(40000, 1000, v['Decim']), 16 - 15 * v['BitReduc'], v['DryWet'])


def resampler(v):
    """A steep low-pass at Rate, then a sample and hold (both measured)."""
    cutoff = curve(((0, 1350), (.42, 6600), (.79, 10400), (1, 12900)), v['Rate'])
    width = curve(((0, 1.7), (.42, 1.3), (.79, .9), (1, .65)), v['Rate'])
    band = {'IsOn': 'true', 'Mode': 7, 'Freq': cutoff, 'Q': width}
    chain = [('Eq8', {f'Bands.0/ParameterA/{k}': x for k, x in band.items()})] + torn_hold(.4, v['Decim'])
    return akai_blend(chain, v['DryWet'], 'Resampler') if v['DryWet'] >= .005 else []


def lo_fi(v):
    """Bit Depth, Sample Rate, Anti-Alias and Mix, all but Mix measured in MPC. Noise Mod is left out: the kits keep it 29 dB down."""
    rate, bits, mix = 500 * 100 ** v[4], max(1, min(16, 23 * v[0] ** 2)), v[15]
    if mix < .005:
        return []
    note = [('Note', 'Lo-Fi 일부')] if max(v[1], v[2]) > .05 or max(abs(v[11] - .5), abs(v[14] - .5)) > .02 or v[3] > .5 else []
    if rate >= 44100 and bits > 14:
        return note  # what is left lies below -80 dB

    def low_pass(octaves):
        cutoff = .96 * rate * 2 ** octaves
        return [('Eq8', {f'Bands.{n}/ParameterA/{k}': x for n in range(3) for k, x in
                         (('IsOn', 'true'), ('Mode', 6), ('Freq', cutoff), ('Q', 1))})] if cutoff < 19000 else []
    hold = ('Redux2', {'SampleRate': min(44100, rate), 'BitDepth': bits, 'DryWet': 1})
    before, after = (low_pass(4 * v[n] - 2) if v[5] >= .5 else [] for n in (6, 7))
    if not before + after:
        return [('Redux2', {**hold[1], 'DryWet': mix})] + note
    return akai_blend(before + [hold] + after, mix, 'AIR Lo-Fi') + note


def chorus(voices):
    def convert(values):
        v = named(values, {'DryWet': 12, 'Feedback': 13, 'Rate': 9, 'Amount': 4, 'Width': 0})
        device = ('Chorus2', {'Rate': max(.1, .01 * 100 ** v['Rate']), 'Amount': v['Amount'], 'Feedback': .99 * abs(2 * v['Feedback'] - 1),
                             'InvertFeedback': str(v['Feedback'] < .5).lower(), 'Width': v['Width'],
                             'ChorusTapCount': int(voices > 2), 'DryWet': 1})
        # The dry signal stays as it is and the voices are added to it.
        # The two voices of MPC are darker than the four.
        tone = [auto_filter(0, 4800, 0)] if voices < 4 else []
        return akai_blend([device] + tone, v['DryWet'], 'Chorus', 1, 1)
    return convert


def ensemble_amount(depth):
    # The delay of MPC moves by 19.5 ms times the square of the depth, the one of Live by 5.1 ms (measured).
    return min(1, 1.95 * depth)


def multi_chorus(v):
    cut = geometric(20, 1000, v[4])
    # The Ensemble mode starts at 14 ms, about where MPC does; the Classic mode touches the dry signal.
    device = ('Chorus2', {'Mode': 1, 'Rate': max(.1, geometric(.08, 8, v[0])), 'Amount': ensemble_amount(v[1]), 'Width': v[3],
                          'HighpassEnabled': str(cut > 25).lower(), 'HighpassFrequency': cut, 'DryWet': 1})
    return akai_blend([device], math.sin(v[7] * math.pi / 2), 'AIR Multi-Chorus', 1.36, math.cos(v[7] * math.pi / 2))


def air_ensemble(v):
    # 0 rate, 1 depth, 2 delay, 3 shimmer, 4 width, 5 mix. Live has no shimmer or base delay here.
    device = ('Chorus2', {'Mode': 1, 'Rate': max(.1, geometric(.08, 8, v[0])), 'Amount': ensemble_amount(v[1]), 'Width': v[4], 'DryWet': 1})
    return akai_blend([device], 1 - (1 - v[5]) ** 2, 'AIR Ensemble', 1, 1 - v[5] ** 2)


def phaser_flanger(mode, mix, amount=.75, hertz=None, bars=None, feedback=0, **extra):
    rate = ({'Modulation_Sync': 'false', 'Modulation_Frequency': hertz} if hertz else
            {'Modulation_Sync': 'true', 'Modulation_SyncedRate': rate_index(bars)})
    return [('PhaserNew', {'Mode': mode, 'Modulation_Amount': amount, 'Feedback': .99 * abs(feedback),
                           'InvertWet': str(feedback < 0).lower(), 'DryWet': mix, **rate, **extra})]


# Flanger Sync steps read in MPC at every eighth of the knob, in bars.
FLANGER_BARS = (8, 6, 3, 1, 1/3, 1/4, 1/8, 1/16, 1/24)


def flanger(sync):
    def convert(values):
        v = named(values, {'DryWet': 12, 'Width': 13, 'Rate': 8, 'Feedbk': 4, 'Delay': 0})
        rate = {'bars': FLANGER_BARS[round(v['Rate'] * 8)]} if sync else {'hertz': .04 * 100 ** v['Rate']}
        # The dry signal stays as it is and the moving one is added to it. The full Dry/Wet of Live is an even mix (measured).
        wet = v['DryWet']
        return phaser_flanger(1, 2 * wet / (1 + wet), v['Width'], feedback=2 * v['Feedbk'] - 1,
                              FlangerDelayTime=max(.0001, .02 * v['Delay']), **rate) + utility(decibels(1 + wet))
    return convert


def air_flanger(v):
    # Live goes as far as an even mix, the middle of the knob here.
    return phaser_flanger(1, min(1, 2 * v[4]), v[1], geometric(.032, 20, v[0]), feedback=v[2])


def air_phaser(v):
    return phaser_flanger(0, v[6], v[1], geometric(.1, 10, v[0]), feedback=v[2])


def phaser(notches, sync=False):
    def convert(values):
        v = named(values, {'DryWet': 12, 'Rate': 8})
        rate = {'bars': DELAY_STEPS[round(v['Rate'] * 8)] / 16} if sync else {'hertz': .04 * 100 ** v['Rate']}
        return phaser_flanger(0, v['DryWet'], Notches=notches, **rate)
    return convert


def free_autopan(values):
    v = named(values, {'DryWet': 12, 'Rate': 8})
    return [('AutoPan', {'Lfo/LfoAmount': v['DryWet'], 'Lfo/RateType': 0, 'Lfo/Frequency': max(.05, .04 * 400 ** v['Rate'])})]


def tremolo(values):
    v = named(values, {'DryWet': 12, 'Rate': 8, 'Sin->Sqr': 4})
    return [('AutoPan', {'Lfo/LfoAmount': v['DryWet'], 'Lfo/BeatRate': rate_index(DELAY_STEPS[round(v['Rate'] * 8)] / 16),
                         'Lfo/Phase': 0, 'Lfo/LfoShape': v['Sin->Sqr']})]


def transient(attack, sustain, mix=1, gain=1):
    """Drum Buss has one knob for both: use the stronger of the two."""
    amount = max(2 * attack - 1, 2 * sustain - 1, key=abs)
    return [('DrumBuss', {'TransientShaping': amount, 'OutputGain': max(.01, min(1.41, gain)), 'DryWet': mix})] if abs(amount) > .02 else []


def transient_shaper(values):
    v = named(values, {'DryWet': 12, 'Attack': 8, 'Release': 4})
    return transient(v['Attack'], v['Release'], v['DryWet'])


def width(q):
    return math.log(q / .3) / math.log(60)


def para_eq(v):
    bands = []
    if v[2] >= .5:
        bands.append((1, geometric(20, 8000, v[0]), None, width(.71)))
    for on, low, high, field, kind, shelf in ((7, 20, 1000, 3, 6, 2), (11, 40, 8000, 8, None, 3), (15, 120, 16000, 12, None, 3),
                                              (20, 1200, 20000, 16, 19, 5)):
        if v[on] >= .5:
            mode = shelf if kind and v[kind] < .5 else 3
            bands.append((mode, geometric(low, high, v[field]), 36 * v[field + 1] - 18,
                          width(geometric(.4, 10, v[field + 2])) if mode == 3 else width(.71)))
    if v[23] >= .5:
        bands.append((6, geometric(120, 20000, v[21]), None, width(.71)))
    return equalizer(bands, 40 * v[24] - 20)


# AIR Enhancer adds a low pass to the signal, which dips above it: a shelf and a bell draw that within .1 dB.
# By the gain knob: shelf and bell frequency against the low pass, bell gain in dB and its Q.
ENHANCER_KNOBS = (.25, .5, .7, 1)
ENHANCER_FIT = {'shelf': (.94, .98, 1.14, 1.37), 'bell': (1.17, 1.47, 1.7, 2.13), 'dip': (.73, 2.1, 3.74, 5.93), 'q': (.65, .715, .81, .86)}
ENHANCER_SHELF = .5  # matches best in Live, within .7 dB


def enhancer(v):
    """Measured in MPC, 2026-12-26: low boost = signal + 3.37 knob^2 * low pass, output = knob^2.

    The high boost is an estimate; the harmonics have no counterpart."""
    low, bands = geometric(36.5, 585, v[1]), []
    if v[0] > .05:
        fit = {k: curve(tuple(zip((0, *ENHANCER_KNOBS), (row[0], *row))), v[0]) for k, row in ENHANCER_FIT.items()}
        dip = fit['dip'] * min(1, (v[0] / ENHANCER_KNOBS[0]) ** 2)
        bands = [(2, low * fit['shelf'], decibels(1 + 3.37 * v[0] ** 2), width(ENHANCER_SHELF)),
                 (3, low * fit['bell'], -dip, width(fit['q']))]
    return equalizer(bands + [(5, geometric(1000, 16000, v[3]), 12 * v[2], width(.71))]) + utility(decibels(v.get(6, 1) ** 2))


def channel_strip(v):
    """0 high pass, 1-2 low shelf frequency and gain, 3-5 mid frequency, Q and gain, 6-7 high shelf,
    8-11 gate attack, release, depth and threshold, 12-15 compressor attack, release, ratio and threshold,
    16-18 gate, compressor and EQ off, 19 output. In that order: EQ, gate, compressor, output.
    Measured on MPC 3, 2026-12-25 (archive/work-scripts/strip-1225); the gate's release is an estimate."""
    chain = []
    if v[18] < .5:
        high_pass, mid = geometric(.5, 500, v[0]), 36 * v[5] - 18
        bands = [(1, high_pass, None, width(.67))] if high_pass > HIGH_PASS_AUDIBLE else []
        # The bell gets wider with its gain, boost or cut.
        bands += [(2, geometric(20, 1000, v[1]), 24 * v[2] - 12, width(STRIP_SHELF)),
                  (3, geometric(40, 16000, v[3]), mid, width(max(.3, geometric(.4, 10, v[4]) / 10 ** (abs(mid) / 40)))),
                  (5, geometric(1200, 20000, v[6]), 24 * v[7] - 12, width(STRIP_SHELF))]
        chain += equalizer(bands)
    if v[16] < .5 and v[11] > .005 and v[10] > .005:
        chain.append(('Gate', {'Threshold': Level(120 * v[11] - 120), 'Attack': geometric(.1, 1000, v[8]), 'Hold': 1,
                               'Release': geometric(10, 2000, v[9]), 'Return': 0, 'Gain': max(-75, -120 * v[10])}))
    if v[17] < .5 and v[14] > .005 and v[15] < .995:
        # Times and knee that make Live's compressor follow the measured curves.
        chain += compressor(60 * v[15] - 59.6, 1 / max(.01, 1 - v[14]), curve(((0, .1), (.25, .5), (.5, 3), (.75, 15), (1, 70)), v[12]),
                            curve(((0, 7), (.5, 140), (1, 3000)), v[13]), 0, 1, STRIP_KNEE / 18)
    return chain + utility(max(-36, min(35, 124 * v[19] - 100)))


HIGH_PASS_AUDIBLE, STRIP_KNEE = 22, 6.5  # Hz, dB
STRIP_SHELF = 1.62  # Live's shelves are flatter than MPC's at the same Q


def kill_eq(v):
    def gain(value):
        return min(1.995, 10 ** ((24 * value - 12) / 20)) if value >= .5 else max(.00032, (2 * value) ** 2)
    return [('FilterEQ3', {'FreqLo': geometric(50, 800, v[4]), 'FreqHi': geometric(500, 8000, v[6]),
                           'GainLo': gain(v[3]), 'GainMid': gain(v[5]), 'GainHi': gain(v[7]),
                           **{f'{band}On': str(v[n] < .5).lower() for n, band in enumerate(('Low', 'Mid', 'High'))}})]


def grimey(values):
    v = named(values, {'DryWet': 12, 'Drive': 8, 'Output': 5})
    return [('Saturator', {'PreDrive': 24 * v['Drive'], 'PostDrive': max(-36, decibels(2 * v['Output']) - 12 * v['Drive']),
                           'DryWet': v['DryWet']})]


def amp(values):
    v = named(values, {'DryWet': 12, 'Output': 13, 'Drive': 8, 'Tone': 4})
    return [('Amp', {'Gain': 10 * v['Drive'], 'Volume': 5 * v['Output'], 'Treble': 10 * v['Tone'], 'DryWet': v['DryWet']})]


def fuzz(values):
    v = named(values, {'DryWet': 12, 'Low': 13, 'Drive': 8, 'Lo-Mid': 9, 'Output': 4, 'High-Mid': 5, 'High': 1})
    return [('Pedal', {'Gain': v['Drive'], 'Bass': 2 * v['Low'] - 1, 'Mid': v['Lo-Mid'] + v['High-Mid'] - 1,
                       'Treble': 2 * v['High'] - 1, 'Output': max(-20, decibels(2 * v['Output']) - 6 - 8 * v['Drive']), 'DryWet': v['DryWet']})]


def tube_drive(v):
    return [('Tube', {'PreDrive': 15 * v[0], 'PostDrive': -7.5 * v[0], 'Bias': v[2] / 2})]


def auto_wah(values):
    v = named(values, {'DryWet': 12, 'Center': 13, 'Res': 8, 'Sens': 9, 'Attack': 4, 'Rels': 0})
    device = auto_filter(0, geometric(50, 8000, v['Center']), v['Res'], ModHub=60 * v['Sens'],
                         Attack=geometric(.1, 30, v['Attack']), Release=geometric(5, 400, v['Rels']))
    return [blend(device, v['DryWet'], 'Auto Wah')]


# AIR Talk Box with the vowel and size of the one kit that has it, at 36 % mix: a filter that stands still, drawn by EQ Eight within
# .5 dB below 12 kHz (measured in MPC, 2026-12-30). It has two vowels and goes to this one above about -28 dB at its input. The chords
# and the melody recorded from that kit at velocity 70 and 85 were all there, so the vowel of very soft notes is left out.
TALK_VOWEL, TALK_SIZE, TALK_MIX = .254, .815, .36
TALK_BANDS = ((837, 8.2, 2.04), (1061, -7.1, 3.45), (1882, -13, 6.96), (2538, -6.6, 4.37), (3854, -4.4, 7.16), (5308, -4.7, 2.33), (8614, -4.8, 1.95), (12248, -4.2, 4.29))


def talk_box(v):
    """0 vowel, 1 size, 4 LFO, 10 mix."""
    if v[10] < .01:
        return []
    if abs(v[0] - TALK_VOWEL) > .05 or abs(v[1] - TALK_SIZE) > .08 or v[4] > .05 or v[10] > .5:
        raise ValueError('only one vowel is measured')
    share = v[10] / TALK_MIX
    return equalizer([(3, hz, share * gain, width(q)) for hz, gain, q in TALK_BANDS]) + [('Note', 'AIR Talk Box 모음')]


# AIR Filter, measured in MPC and Live, 2026-12-30 (auto-compare/projects/Rest Measure 1230 b): cutoff by its knob, and by resonance
# the setting of Live and the level it takes (all of it at cutoffs up to .5, less above).
AIR_CUTOFF = (0, 55), (.2, 183), (.29, 314), (.414, 671), (.5, 1147), (.6, 2145), (.67, 3355), (.83, 10259), (.93, 17544), (1, 20000)
AIR_RESONANCE = (0, 0, .5), (.1, .1, 2.7), (.28, .225, 4.35), (.5, .32, 5), (.8, .45, 5.4), (1, .47, 5.4)
AIR_OPEN = .97


def straight(points, value):
    """The other columns of a table at value, on straight lines between its rows."""
    for low, high in zip(points, points[1:]):
        if value <= high[0]:
            break
    part = min(1, (value - low[0]) / (high[0] - low[0]))
    return [a + (b - a) * part for a, b in zip(low[1:], high[1:])]


def air_filter(v):
    """1 shape, from low pass over band pass (.25) and high pass (.5) to notch; 3 drive, 4 cutoff, 5 resonance, 6 level."""
    low_pass, high_pass = v[1] < .1, abs(v[1] - .5) < .03
    if v[0] > .01 or not (low_pass or high_pass):
        raise ValueError('only the low pass and the high pass are known')
    frequency, level = curve(AIR_CUTOFF, v[4]), decibels(v[6])
    if high_pass:
        # 6 dB an octave: two real poles, the lower one out of the way, and a bump at the corner.
        frequency *= 1.02
        return equalizer([(1, frequency / 10 ** .5, None, width(10 ** .5 / 11)), (3, .72 * frequency, 2.5, width(1.4))], 1.3 + level)
    if v[4] < AIR_OPEN:
        resonance, loss = straight(AIR_RESONANCE, v[5])
        level += .8 - loss * max(0, min(1, (1 - v[4]) / .4))
        chain = [auto_filter(0, frequency, resonance, Slope='true')]
    else:
        chain = []
    # Little drive is a gain; more of it distorts by level, which is not measured.
    return chain + utility(level + 9 * min(.25, v[3])) + ([('Note', 'AIR Filter 드라이브')] if v[3] > .3 else [])


# The step pattern of the Filter Gate opens on the song's beat, whatever the level or the start of the note
# (measured in MPC). 'shaper': Max for Live Shaper on the threshold of a Gate. 'autopan': Auto Pan at phase 0.
GATE_MODE = 'shaper'
# Patterns whose steps were all within 3 dB of each other, 2026-12-26.
EVEN_PATTERNS = (0, 2, 12)
# Length of the LFO in gate steps by its knob in twentieths; 0 is a random value for every step.
GATE_LFO_STEPS = {**{n: n + 1 for n in range(1, 12)}, 14: 32}
GATE_QUANTIZE = {1/16: 1, 1/8: 2, 1/4: 4, 1/2: 7}  # places in Auto Filter's menu .5, 1, 2, 3, 4, 5, 6, 8, 12, 16


def filter_gate(v):
    """0 pattern, 1 rate, 2 swing, 3-5 gate attack, hold, release, 6 type, 7 cutoff, 8 resonance,
    9 envelope, 10 LFO depth, 11 LFO length, 12 mix. All curves are measured in MPC; hold is the open
    part of a step. Pattern 0 is Straight, rate .5 is 1/8.
    The LFO is a sine that starts low with the song, moves once a step and reaches 70 * depth^2 semitones."""
    pattern, step = round(31 * v[0]), {5: 1/2, 6: 1/4, 7: 1/8, 8: 1/16}.get(round(14 * v[1]))
    if not step or abs(14 * v[1] - round(14 * v[1])) > .2 or v[2] > .01:
        raise ValueError('this rate or swing is not known')
    moves, length = 70 * v[10] ** 2 if round(4 * v[6]) else 0, GATE_LFO_STEPS.get(round(20 * v[11]))
    moves, lfo = moves > 1, {}
    if moves and length and min(abs(math.log(length * step / bars)) for bars in RATES) < .01:
        lfo = {'LfoAmount': min(30, 70 * v[10] ** 2), 'Lfo/RateType': 1, 'Lfo/BeatRate': rate_index(length * step), 'Lfo/Type': 0,
               'Lfo/Offset': (270 + 360 / length) % 360,  # Live's Quantize moves one step late (measured)
               'Lfo/Quantize': 'true', 'Lfo/BeatQuantize': GATE_QUANTIZE[step]}
    # Factory pads with other patterns open the gate on every step too, at levels of their own (measured on three pads).
    # Those levels, the LFO and the envelope of the filter are left out.
    notes = [('Note', f'Filter Gate {text}') for text, wanted in
             (('패턴 세기', pattern not in EVEN_PATTERNS), ('LFO', moves and not lfo), ('엔벌로프', abs(v[9] - .5) > .01 and round(4 * v[6]))) if wanted]
    hold = max(.05, v[4]) if pattern else v[4]
    attack = curve(((0, .5), (.25, 5), (.5, 44), (.75, 163), (1, 248)), v[3])  # ms, a straight ramp; Live's is a curve that is half way after .69 of its time
    release = curve(((0, .5), (.25, 9), (.5, 42), (.75, 170), (1, 250)), v[5])  # ms, time constant
    if hold > .995:
        chain = []
    elif GATE_MODE == 'shaper':
        chain = [('Shaper', {'Rate': rate_index(step), 'Shape': [0, 0, 0, 1000 * hold, 0, 0, 1000 * hold, 1, 0, 1000, 1, 0]}),
                 ('Gate', {'Threshold': 0, 'Attack': .72 * attack, 'Hold': 1, 'Release': release, 'Return': 0})]
    elif abs(hold - .5) > .01:
        raise ValueError('Auto Pan is open for half of each step')
    else:
        chain = [('AutoPan', {'Lfo/LfoAmount': 1, 'Lfo/BeatRate': rate_index(step), 'Lfo/Phase': 0, 'Lfo/Offset': 270,
                              'Lfo/LfoShape': max(0, 1 - (attack + 2 * release) / 250)})]
    kind = round(4 * v[6])
    if kind == 4:
        raise ValueError('the last filter type has three notches')
    if kind:
        chain.append(auto_filter((0, 2, 1)[kind - 1], 520 * 2 ** (14.5 * (v[7] - .5)), v[8], **lfo))
    return notes + (chain if v[12] > .995 else [('Blend', {'wet': v[12], 'devices': chain, 'name': 'AIR Filter Gate'})])


def frequency_shifter(values):
    v = named(values, {'DryWet': 12, 'Frequency': 8})
    return [('FrequencyShifter', {'Coarse': 2000 * v['Frequency'] - 1000, 'Amount': v['DryWet']})]


def air_shift(v):
    mode = round(v[0] * 3)
    if mode == 3:  # down on the left, up on the right (measured); a full Balance adds 3 dB
        side = lambda way: [('FrequencyShifter', {'Coarse': way * geometric(.01, 10000, v[1]), 'Amount': v[3]}), ('StereoGain', {'Balance': way})]
        return [('Blend', {'chains': [('Left', .707, side(-1)), ('Right', .707, side(1))], 'name': 'AIR Freq Shift'})]
    if mode == 2:
        raise ValueError('double shift is unsupported')
    return [('FrequencyShifter', {'Coarse': (1, -1)[mode] * geometric(.01, 10000, v[1]), 'Amount': v[3]})]


def ping_pong(values):
    """Each side has a first echo at its own time and then takes turns with the other one."""
    v = {**values, **named(values, {'DryWet': 12, 'Time L': 8, 'Time R': 4, 'Feedbk': 0})}
    left, right = free(2 * v['Time L']), free(2 * v['Time R'])
    return echoes('Delay Ping Pong', v['DryWet'], 1 - v['DryWet'], v['Feedbk'], left, right, (right, left), high=damping(v))


def analog_delay(values):
    """The same tone on every echo, with a little more than the feedback knob says (measured)."""
    v = named(values, {'DryWet': 12, 'Time': 8, 'Feedbk': 4})
    return echoes('Delay Analog', v['DryWet'], 1 - v['DryWet'], 1.19 * v['Feedbk'], free(2 * v['Time']), low=150, high=3200, every=True)


def analog_sync(values):
    v = named(values, {'DryWet': 12, 'Time': 8, 'Feedbk': 4})
    return echoes('Delay Analog', v['DryWet'], 1 - v['DryWet'], 1.19 * v['Feedbk'], tempo(DELAY_STEPS[round(v['Time'] * 8)]),
                  low=150, high=3200, every=True)


def tape_delay(v):
    """Up to four heads, each .628 of the time of the one before. A head repeats itself; echoes between heads are left out."""
    # Every older kit seen has head 1 alone and the tone in the middle; the other places follow the pattern.
    v = named(v, {'DryWet': 12, 'Time': 8, 'Feedbk': 4, 'Tone': 0, 'Head1': 13, 'Head2': 9, 'Head3': 5, 'Head4': 1})
    base, heads = DELAY_STEPS[round(v['Time'] * 8)], []
    for number in range(4):
        gain = v[f'Head{number + 1}']
        if gain > .02 and base * .628 ** number > .6:
            heads.append((f'Head {number + 1}', v['DryWet'] * gain, delay(
                tempo(base * .628 ** number), 1.17 * v['Feedbk'] * gain, 1,
                low=curve(((0, 170), (.5, 95), (1, 20)), v['Tone']), high=curve(((0, 2300), (.5, 3900), (1, 7000)), v['Tone']))))
    if not heads:
        raise ValueError('no head')
    return [('Blend', {'chains': heads + [('Dry', 1 - v['DryWet'], [])], 'name': 'Delay Tape'})]


def low_pass_delay(v):
    # Resonance takes level out of every echo.
    loss = 10 ** (-16 * v['Res'] / 20)
    return echoes('Delay LP', v['DryWet'] * loss, 1 - v['DryWet'], 1.3 * v['Feedbk'] * loss, free(2 * v['Time']),
                  high=geometric(108, 10200, v['Cutoff']), every=True)


# Everything from here to the gated reverbs was measured on MPC 3 and Live 12, 2026-12-25 (archive/work-scripts/rest-1225).
def damped_delay(mono):
    def convert(v):
        return echoes('Delay Mono' if mono else 'Delay', v['DryWet'], 1 - v['DryWet'], v['Feedbk'], free(2 * v['Time']), high=damping(v),
                      before=[('StereoGain', {'Mono': 'true'})] if mono else ())
    return convert


def high_pass_delay(v):
    # Resonance also takes level out of the loop.
    points = ((0, 0), (.33, 3.6), (.78, 10.7), (1, 20))
    fade = next(low + (high - low) * (v['Res'] - a) / (b - a) for (a, low), (b, high) in zip(points, points[1:]) if v['Res'] <= b)
    cutoff = geometric(15.3, 15300, v['Cutoff'])
    # The first echo keeps some of its lows, the next ones do not.
    tone = equalizer([(2, max(30, .55 * cutoff), -min(15, 9 + 24 * max(0, v['Cutoff'] - .6)), .5), (3, .9 * cutoff, 8 * min(1, 2 * v['Res']), .5)])
    level = 10 ** ((2.5 * v['Cutoff'] - 3.6) / 20)
    return echoes('Delay HP', v['DryWet'] * level, 1 - v['DryWet'], v['Feedbk'] * 10 ** (-fade / 20), free(2 * v['Time']), low=cutoff,
                  shape=tone)


# Resonance of the MPC sweeps to the one of Auto Filter with the same peak.
SWEEP_RESONANCE = ((0, 0), (.33, .5), (.7, .68), (1, .77))
# Beyond this the ends of a sweep are not heard. Auto Filter reaches 30 semitones to each side.
SWEEP_LOW, SWEEP_HIGH, SWEEP_REACH = 40, 14000, 30


def sweep(kind, sync=False):
    """Akai LP and HP Filter Sweep (a sine) and their Sync versions (a triangle)."""
    def convert(values):
        v = named(values, {'DryWet': 12, 'Rate': 13, 'LowFreq': 8, 'HiFreq': 4, 'Res': 0})
        ends = sorted(max(SWEEP_LOW, min(SWEEP_HIGH, geometric(20, 20000, v[k]))) for k in ('LowFreq', 'HiFreq'))
        reach = 6 * math.log2(ends[1] / ends[0])
        rate = ({'Lfo/RateType': 1, 'Lfo/BeatRate': rate_index(SWEEP_BARS[round(v['Rate'] * 14)]), 'Lfo/Type': 2} if sync else
                {'Lfo/RateType': 0, 'Lfo/Frequency': .04 * 100 ** v['Rate']})
        resonance = next(low + (high - low) * (v['Res'] - a) / (b - a)
                         for (a, low), (b, high) in zip(SWEEP_RESONANCE, SWEEP_RESONANCE[1:]) if v['Res'] <= b)
        device = auto_filter(kind, math.sqrt(ends[0] * ends[1]), resonance, LfoAmount=min(SWEEP_REACH, reach), **rate)
        return (akai_blend([device], v['DryWet'], 'HP Filter' if kind else 'LP Filter')
                + ([('Note', '필터 스윕 폭')] if reach > SWEEP_REACH + 6 else []))
    return convert


def free_tremolo(v):
    return [('AutoPan', {'Lfo/LfoAmount': v['DryWet'], 'Lfo/RateType': 0, 'Lfo/Frequency': max(.05, .04 * 400 ** v['Rate']),
                         'Lfo/Phase': 0, 'Lfo/LfoShape': v['Sin->Sqr']})]


def decimator(v):
    chain = torn_hold(.8, v['Decim'], min(16, 4.8 + 28 * v['BitReduc']))
    return akai_blend(chain, v['DryWet'], 'Decimator') if chain and v['DryWet'] >= .005 else []


def overdrive(v):
    """A band-pass around Tone, then a gain that clips at about -11 dBFS."""
    if v['Output'] < .01:
        raise ValueError('silent')
    centre = curve(((0, 270), (.25, 550), (.5, 1000), (.75, 1800), (1, 3000)), v['Tone'])
    gain = max(-23, 25.2 + decibels(v['Drive']))
    clip = -10.7
    chain = [auto_filter(2, centre, .2), ('Saturator', {'PreDrive': Into(gain - clip), 'PostDrive': Level(clip + decibels(2 * v['Output']))})]
    return akai_blend(chain, v['DryWet'], 'Overdrive')


def custom_distortion(data):
    """Its soft-clip knobs go below 0. The curve and the three bands are measured with one kit's settings."""
    v = parameters(data, -1)
    if v['Output'] < .01:
        raise ValueError('silent')
    clip = -18
    gain = curve(((0, .24), (.5, 16), (1, 40)), v['Drive'])
    chain = [('Saturator', {'PreDrive': Into(decibels(gain) - clip), 'PostDrive': Level(clip + decibels(2 * v['Output']))})]
    # 0 and 1 are 12 dB down and up, .5 is flat.
    chain += equalizer([(3, 110, 5 * (v['Low'] - .5) / .081, .35), (3, 2300, -3 * (v['Mid'] - .5) / -.031, .35), (3, 8700, 3.6 if v['High'] else 0, .35)])
    return akai_blend(chain, v['DryWet'], 'Distortion Custom')


def stereo_width(v):
    """0 width, 1-3 width of the lows, mids and highs, 4 delay of the right side, 5 level, 6 balance; .5 is neutral."""
    if v[5] < .01:
        raise ValueError('silent')
    side = [(mode, frequency, decibels(2 * v[n]), q) for n, mode, frequency, q in ((1, 2, 200, .5), (2, 3, 1000, .4), (3, 5, 4500, .5))
            if abs(v[n] - .5) > .01]
    chain = []
    if side:
        bands = {f'Bands.{n}/ParameterB/{field}': value for n, (mode, frequency, gain, q) in enumerate(side)
                 for field, value in (('IsOn', 'true'), ('Mode', mode), ('Freq', frequency), ('Gain', max(-15, min(15, gain))), ('Q', q))}
        chain.append(('Eq8', {'Mode': 2, **bands}))  # middle and side
    settings = {}
    if abs(v[0] - .5) > .01:
        settings['StereoWidth'] = 2 * v[0]
    if abs(v[6] - .5) > .01:
        settings['Balance'] = 2 * v[6] - 1
    if abs(v[5] - .5) > .01:
        settings['Gain'] = 3.38 * v[5] ** 1.757
    if settings:
        chain.append(('StereoGain', settings))
    if v[4] > .01:
        (tag, line), = delay({'Sync': 'false', 'Time': .001}, 0, 1)
        chain.append((tag, {**line, 'DelayLine_TimeR': .001 + .008 * v[4] ** 2}))
    return chain


# When the sound of AIR Non-Lin Reverb is half as loud as in its middle, by length: ms from the start, first and last.
# It swells, stays level and stops (measured in MPC, 2026-12-30, auto-compare/projects/Rest Measure 1230).
NONLINEAR_START = (0, 22), (.2, 22), (.35, 25), (.47, 70), (.5, 70), (.65, 110), (.8, 180), (1, 290)
NONLINEAR_END = (0, 56), (.2, 60), (.35, 98), (.47, 245), (.5, 247), (.65, 410), (.8, 700), (1, 1500)
MOST_TAPS, TAP_STEP = 7, 35


def nonlinear_reverb(v):
    """1 predelay, 2 length, 4 low cut, 5 high cut, 6 width, 8 mix. Delays side by side in front of a short reverb hold the level and stop."""
    start, end = (curve(points, v[2]) for points in (NONLINEAR_START, NONLINEAR_END))
    count = max(2, min(MOST_TAPS, round((end - start) / TAP_STEP)))
    step = (end - start) / count
    seconds = max(.2, 5 * step / 1000)
    taps = [(f'Tap {n + 1}', count ** -.5, delay(free((start + n * step) / 1000), 0, 1)) for n in range(count)]
    # A short reverb of Live has little bass of its own, so its low cut goes lower.
    room = reverb(seconds, 250 * v[1] ** 2, geometric(8, 400, v[4]), geometric(1500, 20000, v[5]), 1, v[6])
    # The reverb of Live is 22 dB softer at .6 s, and its level grows with the length.
    wet = [('Blend', {'name': 'Taps', 'chains': taps}), room, *utility(curve(((0, 12.3), (.5, 15.1), (1, 13.7)), v[2]) - 10 * math.log10(seconds / .6))]
    return [('Blend', {'wet': min(v[8], 2 * v[8] ** 2), 'dry': 1 - v[8] ** 2, 'devices': wet, 'name': 'AIR Non-Lin Reverb'})]


def multi_tap(values):
    """Three taps with a level and a place each. The last one that sounds also feeds the loop (measured)."""
    v = {**values, **named(values, {'DryWet': 12, 'Feedbk': 13, 'Time 1': 8, 'Gain 1': 10, 'Gain 2': 6, 'Gain 3': 2})}
    if 'Time 2' not in v:  # the older layout: only these places are known, so one tap has the level of all
        v = {**v, 'Gain 1': min(1, v['Gain 1'] + v['Gain 2'] + v['Gain 3']), 'Gain 2': 0, 'Gain 3': 0}
    taps = [(v[f'Time {n}'], v[f'Gain {n}'], 2 * v.get(f'Pan {n}', .5) - 1) for n in (1, 2, 3) if v[f'Gain {n}'] > .02]
    if not taps:
        raise ValueError('no tap')
    chains, (back, gain, _), high = [], taps[-1], damping(v)
    for number, (time, level, side) in enumerate(taps, 1):
        level *= .298 * (1 + .41 * abs(side)) * v['DryWet']
        first = delay(free(2 * time), 0, 1, high=high) + ([('StereoGain', {'Balance': side})] if abs(side) > .02 else [])
        chains.append((f'Tap {number}', level, first))
        if gain * v['Feedbk'] > .1:
            chains.append((f'Repeats {number}', level * gain * v['Feedbk'], first + delay(free(2 * back), gain * v['Feedbk'], 1, high=high)))
    return [('Blend', {'chains': chains + [('Dry', 1 - v['DryWet'], [])], 'name': 'Delay Multi-Tap'})]


def gated_reverb(gate_name):
    order = {'DryWet': 12, 'Decay': 9, 'PreDel': 8, 'Lo Cut': 5, 'Hi Cut': 1, gate_name: 14}

    def convert(values):
        v = named(values, order)
        # The threshold was never measured, and a guess silenced a whole kit, so the gate stays out.
        # Only one kit of the 3300 looked at turns it up.
        return LARGE_REVERB(v) + ([('Note', '리버브 게이트')] if v[gate_name] >= .05 else [])
    return convert


def ducker(v):
    """Compressor keyed by the pad that holds Mother Ducker Input on the same bus."""
    threshold, gain = decibels(v['Thresh']), decibels(4 * v['MuG'])
    if v['AMG'] >= .5:  # read once in MPC: 3.3 dB at a threshold of -6.6 dB
        gain -= threshold / 2
    (tag, settings), = compressor(threshold, 1 / (1 - .99 * v['Ratio']), 1 + 999 * v['Att'], 1 + 999 * v['Rel'], gain, 1, v['KeyRad'])
    return [(tag, {**settings, 'SideChain/OnOff': 'true', 'Key': bus(v)})]


def bus(v):
    return round(v['Bus'], 3)


def key_bus(node):
    """Bus this pad feeds as a ducker source, or None."""
    for name, data in inserts(node):
        if name == KEY_INPUT:
            try:
                return bus(parameters(data))
            except (KeyError, ValueError, struct.error):
                pass


KEY_INPUT = 'Mother Ducker Input'
# Measured on Twilight Gm 85 (0 dBFS kick, 6:1, 10 ms): the MPC meter shows 5, 24 and 51 dB for
# thresholds of -2.3, -6.6 and -11.2 dB, about 0.6 * ratio * excess. Beyond 30 dB nothing is left to hear.
# Live's external sidechain reads the same kick about 6 dB above its channel peak.
DUCK_DEPTH, KEY_GAIN = .6, 6
DUCK_LIMIT = 30
# Predicted peaks after compressors and limiters stay below this.
SAFE_PEAK = -1
SOURCE = 'SideChain/RoutedInput/Routable/Target'
LINEAR = {'Compressor2', 'Gate'}


FAST_ATTACK = 1  # ms


def finish(devices, offset, peak, target=None, keys=None, trim=0):
    """Move thresholds to Live levels and keep make-up gain from clipping.

    offset is the Live level minus the MPC level, peak the peak that goes in. Compressors
    count without gain reduction because an attack can pass before they react, except
    with an attack of 1 ms or less.
    keys gives each ducker bus its own level offset, the position of its chain and its peak.
    A limiter fixes the peak, so a whole kit (target given) is brought back up to it.
    trim is a gain for behind compressors and limiters, the lowered fader of an instrument.
    """
    result, dynamics, limited = [], False, False
    for tag, settings in devices:
        settings, shift, after = dict(settings), offset, []
        if tag == 'Blend':
            if 'chains' in settings:
                settings['chains'] = [(name, gain, finish(own, offset, peak)) for name, gain, own in settings['chains']]
            else:
                settings['devices'] = finish(settings['devices'], offset, peak)
                clips = [own for kind, own in settings['devices'] if kind == 'Saturator']
                if clips and settings.get('name') == 'AIR Distortion':
                    # A clipper takes the peak down, so the gain behind it needs less room.
                    wet = peak
                    for own in clips:
                        wet = min(0, wet + own['PreDrive']) + own['PostDrive']
                    peak = min(peak, decibels(settings['wet'] * 10 ** (wet / 20) + settings['dry'] * 10 ** (peak / 20)))
        if settings.get('BitDepth', 16) < 16:
            # The steps keep their size against the signal. Redux is one bit finer than its number (measured).
            settings['BitDepth'] = max(1, min(16, settings['BitDepth'] - 1 - offset / 6.02))
        if 'Key' in settings:
            shift, chain, key_peak = keys[settings.pop('Key')]
            # Live takes off less than the excess, so lower the threshold until the key's peak
            # is turned down as much as in MPC.
            ratio, key_peak = settings['Ratio'], key_peak + KEY_GAIN
            depth = min(DUCK_LIMIT, DUCK_DEPTH * ratio * max(0, key_peak - KEY_GAIN - shift - settings['Threshold']))
            if depth and ratio > 1:
                settings['Threshold'] = Level(key_peak - shift - depth / (1 - 1 / ratio))
            else:
                settings['Threshold'] = Level(settings['Threshold'] + KEY_GAIN)
            settings[SOURCE] = f'AudioIn/RELATIVE/DeviceOut.PARENT.B{chain},PostFxOut'
        for field, value in settings.items():
            if isinstance(value, Into):
                # A quiet pad can need more gain than the device has.
                result += utility(min(35, max(0, value - shift - 36)))  # the most that Utility gives
                settings[field] = max(-36, min(36, value - shift))
            elif isinstance(value, Level):
                low, high = {'GlueCompressor': (-40, 0), 'Limiter': (-24, 0), 'Saturator': (-36, 36)}.get(tag, (-70, 6))
                if tag == 'Saturator':
                    after = utility(min(0, value + shift + 36))
                value = max(low, min(high, value + shift))
                settings[field] = 10 ** (value / 20) if tag in LINEAR else value
        if tag in ('Compressor2', 'GlueCompressor'):
            peak += settings.get('Gain', settings.get('Makeup'))
            if tag == 'Compressor2' and SOURCE not in settings and settings['Attack'] <= FAST_ATTACK:
                over = max(0, peak - settings['Gain'] - decibels(settings['Threshold'])) * (1 - 1 / settings['Ratio'])
                wet, mix = 10 ** ((peak - over) / 20), settings['DryWet']
                peak = decibels(mix * wet + (1 - mix) * 10 ** ((peak - settings['Gain']) / 20))
            dynamics = True
        elif tag == 'Limiter':
            peak, dynamics = min(peak + settings['Gain'], settings['Ceiling']), True
            limited = True
        elif tag == 'StereoGain':
            peak += decibels(settings.get('Gain', 1))
        result += [(tag, settings), *after]
    gain = target - peak if limited and target is not None and peak < target else 0
    if dynamics:
        gain = min(gain + trim, SAFE_PEAK - peak)
    return result + utility(gain)


CONVERTERS = {
    'Reverb Small': akai_reverb(.4, 1.37, -5.4, -1.5), 'Reverb Medium': akai_reverb(.42, 2.25, -5.6, -3.4), 'Reverb Large': LARGE_REVERB,
    'AIR Reverb': air_reverb, 'AIR Spring Reverb': spring_reverb,
    'Delay Analog Sync': analog_sync, 'Delay Tape Sync': tape_delay, 'Delay Mono Sync': synced_delay(True),
    'AIR Delay': air_delay, 'HP Filter': akai_filter(1), 'LP Filter': akai_filter(0),
    'PEQ 4-Band': eq_four, 'PEQ 2-Band, 2-Shelf': eq_shelves,
    'Mother Ducker': ducker, 'AIR Diff Delay': diff_delay, 'AIR Distortion': distortion, 'AIR Fuzz-Wah': fuzz_wah, 'Autopan Sync': autopan,
    'Compressor Master': bus_compressor, 'Bus Compressor': bus_compressor, 'Compressor VCA': akai_compressor('vca'), 'Compressor Opto': akai_compressor('opto'),
    'Compressor Vintage': akai_compressor('vintage'), 'AIR Compressor': air_compressor, 'AIR Maximizer': air_maximizer,
    'AIR Limiter': air_limiter, 'SP1200 ring': sp1200_ring, 'Resampler': resampler, 'AIR Lo-Fi': lo_fi,
    'Chorus 2-voice': chorus(2), 'Chorus 4-voice': chorus(4), 'AIR Multi-Chorus': multi_chorus, 'AIR Ensemble': air_ensemble,
    'Flanger': flanger(False), 'Flanger Sync': flanger(True), 'AIR Flanger': air_flanger, 'AIR Phaser': air_phaser,
    'Phaser 1': phaser(4), 'Phaser 2': phaser(8), 'Phaser Sync': phaser(4, True),
    'Autopan': free_autopan, 'Tremolo Sync': tremolo, 'AIR Transient': lambda v: transient(v[0], v[2]),
    'Transient Shaper': transient_shaper, 'AIR Para EQ': para_eq, 'AIR Kill EQ': kill_eq, 'AIR Channel Strip': channel_strip, 'AIR Enhancer': enhancer,
    'Distortion Grimey': grimey, 'Distortion Amp': amp, 'Distortion Fuzz': fuzz, 'AIR Tube Drive': tube_drive,
    'Auto Wah': auto_wah, 'LP Filter Sync': sweep(0, True), 'AIR Filter': air_filter, 'AIR Talk Box': talk_box, 'AIR Filter Gate': filter_gate,
    'Frequency Shifter': frequency_shifter, 'AIR Freq Shift': air_shift,
    'Delay Ping Pong': ping_pong, 'Delay Analog': analog_delay, 'Delay Sync': synced_delay(False), 'Delay LP': low_pass_delay,
    'Delay Multi-Tap': multi_tap, 'Reverb Large 2': LARGE_REVERB,
    'Delay Stereo': damped_delay(False), 'Delay Mono': damped_delay(True), 'Delay HP': high_pass_delay, 'Tremolo': free_tremolo,
    'HP Shelving Filter': high_shelf, 'LP Filter Sweep': sweep(0), 'HP Filter Sweep': sweep(1), 'HP Filter Sync': sweep(1, True), 'Decimator': decimator,
    'Distortion Overdrive': overdrive, 'AIR Stereo Width': stereo_width, 'AIR Non-Lin Reverb': nonlinear_reverb,
    'Reverb In Gate': gated_reverb('InGate'), 'Reverb Out Gate': gated_reverb('OutGate'),
}
# These store only their on/off switch, or need their data as it is.
FIXED = {'Distortion Custom': custom_distortion, 'MPC3000': vintage, 'MPC60': vintage, 'SP1200': sp1200}


# Devices whose sound does not depend on the level.
LEVEL_FREE = {'Eq8', 'StereoGain', 'Reverb', 'Delay', 'Echo', 'AutoPan', 'Chorus2', 'FilterEQ3', 'PhaserNew'}


def level_free(tag, settings):
    if tag != 'Blend':
        return tag in LEVEL_FREE
    chains = [own for _, _, own in settings['chains']] if 'chains' in settings else [settings['devices']]
    return all(level_free(*device) for own in chains for device in own)


def without_trim(devices):
    """Drop plain gains from a chain that works the same at any level; the instrument has its own target level."""
    if not all(level_free(*device) for device in devices):
        return devices
    return [(tag, settings) for tag, settings in devices if tag != 'StereoGain' or set(settings) != {'Gain'}]


def inserts(node):
    """Enabled insert effects of a pad or program as (name, data), in order."""
    if node.findtext('AudioRoute/InsertsEnabled', 'True') != 'True':
        return []
    return [(node.findtext(f'Insert{n}/Name').strip(), node.findtext(f'Insert{n}/Data') or '') for n in range(1, 5)
            if (node.findtext(f'Insert{n}/Name') or '').strip() and node.findtext(f'InsertEnable{n}', 'True') == 'True']


def convert(node, keys=()):
    """Return Live devices, names of converted effects and names left out.

    keys are the ducker buses that a playable pad feeds.
    """
    devices, done, left = [], [], []
    for name, data in inserts(node):
        try:
            if name == KEY_INPUT and key_bus(node) in keys:
                done.append(name)  # only marks the source
                continue
            if name == 'Mother Ducker' and bus(parameters(data)) not in keys:
                raise ValueError('no source pad')
            result = FIXED[name](data) if name in FIXED else CONVERTERS[name](parameters(data))
        except (KeyError, ValueError, IndexError, struct.error):
            left.append(name)
            continue
        done.append(name)
        # A note says what of the effect is only close.
        left += [text for tag, text in result if tag == 'Note']
        devices += [item for item in result if item[0] != 'Note']
    return devices, done, left


def load_templates():
    with gzip.open(Path(__file__).with_name('effects.gz')) as preset:
        return {node.tag: node for node in ET.parse(preset).getroot()}


# Numbers that tie a Max for Live device to the parameter it moves; unique within a rack.
MAPPING = itertools.count(1)


def shaper(settings, target, templates):
    device = deepcopy(templates['MxDeviceAudioEffect'])
    for item in device.find('ParameterList/ParameterList'):
        if item.find('Name').get('Value') == 'Sync Rate':
            item.find('Timeable/Manual').set('Value', str(settings['Rate']))
    for item in device.iter('MxDIdRef'):
        if item.find('Name').get('Value').startswith('obj-28::'):  # the first of its eight targets
            item.find('LomId').set('Value', str(target))
    blob = next(b for b in device.find('BlobSlot').iter('Blob') if (b.text or '').strip())
    state = json.loads(bytes.fromhex(''.join(blob.text.split())).rstrip(b'\0'))
    for key in state:
        if key.startswith('TargetM'):
            state[key] = [100 if key.startswith('TargetMax') else 0]
    state['textedit'] = [0.0, 0.0, 0.0] + [float(n) for n in settings['Shape']]
    blob.text = (json.dumps(state, indent=1) + '\0').encode().hex().upper()
    return device


def device_preset(device, number):
    preset = ET.Element('AbletonDevicePreset', Id=str(number))
    ET.SubElement(preset, 'OverwriteProtectionNumber', Value='3073')
    device.set('Id', '0')
    ET.SubElement(preset, 'Device').append(device)
    ET.SubElement(preset, 'PresetRef')
    return preset


# What Expression Control ties to its first target, as Live saves it.
WHEEL_LINKS = ('obj-25.1::obj-16::obj-5', 'obj-25.1::obj-16::obj-130', 'obj-25.1::obj-10')


def wheel_pan(settings, templates):
    """Presets for in front of and behind a Sampler: the mod wheel moves the amount of an Auto Pan.

    Checked with MPC on two kits, 2026-12-30: a single note swings alike. The notes of a chord swing one by one in MPC, all together here.
    """
    settings, target = dict(settings), next(MAPPING)
    held = settings['Lfo/LfoAmount'] * settings.pop('Wheel')
    control, pan = deepcopy(templates['MxDeviceMidiEffect']), deepcopy(templates['AutoPan'])
    for item in control.find('ParameterList/ParameterList'):
        if item.find('Name').get('Value') == 'Modulation Amount 1':
            item.find('Timeable/Manual').set('Value', str(100 * held))
    for item in control.iter('MxDIdRef'):
        if item.find('Name').get('Value') in WHEEL_LINKS:
            item.find('LomId').set('Value', str(target))
    settings['Lfo/LfoAmount'] -= held
    for path, value in settings.items():
        pan.find(path + '/Manual').set('Value', str(value))
    pan.find('Lfo/LfoAmount/LomId').set('Value', str(target))
    return device_preset(control, 0), device_preset(pan, 0)


def device_presets(devices, templates, first_id=1):
    target = 0
    for number, (tag, settings) in enumerate(devices, first_id):
        if tag == 'Blend':
            yield blend_preset(settings, templates, number)
            continue
        if tag == 'Shaper':
            target = next(MAPPING)  # the device after the Shaper gets this number too
            device = shaper(settings, target, templates)
        else:
            device = deepcopy(templates[tag])
            for path, value in settings.items():
                # Automatable settings keep their value in Manual, the others in the node itself.
                node = device.find(path + '/Manual')
                (device.find(path) if node is None else node).set('Value', str(value))
            if tag == 'Gate' and target:
                device.find('Threshold/LomId').set('Value', str(target))
                target = 0
        yield device_preset(device, number)


def blend_preset(settings, templates, number):
    rack = deepcopy(templates['GroupDevicePreset'])
    rack.set('Id', str(number))
    # Open, with a name: a folded rack without one looks as if the effect were missing.
    group = rack.find('Device/AudioEffectGroupDevice')
    for field, value in {'UserName': settings['name'], 'IsFolded': 'false', 'IsExpanded': 'true', 'IsBranchesListVisible': 'true',
                         'AreDevicesVisible': 'true', 'ViewsToRestoreWhenUnfolding': '0'}.items():
        group.find(field).set('Value', value)
    # Live shows the devices of the first chain.
    chains = settings.get('chains') or (('Wet', settings['wet'], settings['devices']), ('Dry', settings.get('dry', 1 - settings['wet']), []))
    for index, (name, gain, devices) in enumerate(chains):
        chain = deepcopy(templates['AudioEffectBranchPreset'])
        chain.set('Id', str(index))
        chain.find('Name').set('Value', name)
        volume = chain.find('MixerPreset/AbletonDevicePreset/Device/AudioBranchMixerDevice/Volume/Manual')
        volume.set('Value', str(max(.0003162277571, gain)))
        chain.find('DevicePresets').extend(device_presets(devices, templates, 0))
        for device in chain.findall('DevicePresets/AbletonDevicePreset/Device/*'):
            device.find('IsExpanded').set('Value', 'true')
        rack.find('BranchPresets').append(chain)
    return rack


import vocal  # noqa: E402  it needs the helpers above
