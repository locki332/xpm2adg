"""Convert MPC Keygroup programs to Live Samplers in an Instrument Rack.

Keygroups with the same envelope, filter, LFO and effects share one Sampler.

Settings outside that range raise Pending instead of being dropped silently.
"""
import csv
from collections import Counter
from copy import deepcopy
import gzip
import math
from pathlib import Path
import struct
import tempfile
import xml.etree.ElementTree as ET

import fx
import vocal
from engine import (DEFAULT_HEADROOM_DB, Empty, FILTER_FAMILY, FILTER_LEFT_OUT, LAYER_PLAY, MPC_SLOPE, NO_RESONANCE, SIMPLER_FILTER, STEEP_FILTERS, live_resonance, resonant_cutoff, VELOCITY_BOOST, VELOCITY_SCALE, Pending, assign,
                    assigned_name, cutoff_hz, envelope_ms, fader_db, note_on_envelope, playback_direction, playback_range, plays_note_on,
                    problem_text, round_robin, set_file_ref)
from layout import Pack
import preview
from reverse_pcm import peak_db, read_audio
from samples import KitSamples
from warp import sample_tune, wave_hints

# Live stores the position in the Voices menu.
VOICES = (1, 2, 3, 4, 5, 6, 7, 8, 10, 12, 14, 16, 20, 24, 32)
# Modulation Live has no confirmed counterpart for yet, with the version that is meant to add it.
LATER = {'VelocityToStart': '벨로시티 모듈레이션', 'VelocityToPitch': '벨로시티 모듈레이션',
         'VelocityToVolumeAttack': '벨로시티 모듈레이션', 'VelocityToPan': '벨로시티 모듈레이션'}
ZONE_RANDOM = ('AttackRandom', 'DecayRandom', 'CutoffRandom', 'ResonanceRandom')
LAYER_RANDOM = ('PitchRandom', 'VolumeRandom', 'PanRandom', 'OffsetRandom')


def number(node, field, default=0):
    return float(node.findtext(field) or default)


def lfo_depth(zone, field):
    """MPC 2.10 moved the LFO amounts from the keygroup into its LFO node."""
    return abs(number(zone, 'LFO/' + field) or number(zone, field))


# Measured on MPC 3 and Live 12 with the same tones, 2026-12-25 (archive/work-scripts/lfo-1225).
# MPC: rate .02 * 10^(4 * value) Hz, full depth 12 semitones of pitch, 120 of cutoff, a linear pan and
# a gain of 1 - depth/2 +- depth. Wheel To LFO is the share of the depth that waits for the wheel.
# SawUp and Random were measured on 2026-12-25 (archive/work-scripts/pending-1225). Random leaps to a new value once a cycle
# and slides on from there; Live's nearest is sample and hold, whose average swing is smaller by RANDOM_SWING.
LFO_TYPES = {'Sine': 0, 'Triangle': 2, 'SampHold': 5, 'Square': 1, 'SawUp': 4, 'Random': 5}
RANDOM_SWING = 1.23
UNHEARD_CUTOFF = 2  # semitones
# MPC Sync to Live's rate menu; 10 is 1/16D, which Live lacks.
LFO_SYNC = {1: 15, 2: 14, 3: 13, 4: 12, 5: 11, 6: 9, 7: 8, 8: 7, 9: 6, 10: 5, 11: 5, 12: 4, 13: 3, 14: 2,
            15: 21, 16: 20, 17: 19, 18: 18, 19: 17, 20: 16}
LFO_FASTEST = 30
# Semitones: the reach of the first LFO on the filter, and of the second one at 100 % on filter and pitch.
LFO_CUTOFF, LFO_CUTOFF_WIDE, LFO_PITCH_WIDE = 24, 72, 24
# The Sampler's mod wheel and its destinations LFO 1 Amount Vol, Pan, Filter, Pitch. At amount 100 the wheel
# moves the LFO from nothing to its full depth, at 50 from half.
WHEEL, LFO_AMOUNTS = 'MidiCtrl.2', {'volume': 22, 'pan': 23, 'cutoff': 24, 'pitch': 25}
# The second LFO has two destinations of its own, with amounts the wheel can hold back in the same way.
FILTER_FREQUENCY, PITCH, FILTER_ENVELOPE, WIDE_AMOUNTS = 12, 6, 17, (27, 28)
# The third LFO runs in step with the second one and adds to it (measured 2026-12-26, archive/work-scripts/lfowide-1226).
# Two random ones differ, so together they swing like one that is wider by the square root of two. The wheel holds two amounts.
MORE_CUTOFF, MORE_AMOUNT, MOST_HELD = 'cutoff 2', 30, 2  # 29 is the speed of the third LFO
RANDOM_TYPES = ('SampHold', 'Random')


# The wheel holds two amounts of a Sampler. A pan too many goes to an Auto Pan behind it, for the waves both have: sine and square.
PAN_WAVES = {'Sine': 0, 'Square': 1}


def lfo_settings(zone, wheel, label, pan_behind=True):
    """(Live LFO settings or None, notes for the log)."""
    depth = {name: lfo_depth(zone, field) for name, field in
             (('pitch', 'LfoPitch'), ('cutoff', 'LfoCutoff'), ('volume', 'LfoVolume'), ('pan', 'LfoPan'))}
    part = filter_part(zone)
    if int(number(zone, 'FilterType')) not in FILTER_FAMILY and not part:
        depth['cutoff'] = 0
    depth = {name: value for name, value in depth.items() if value}
    if not depth:
        return None, []
    notes, kind, sync = [], zone.findtext('LFO/Type', 'Sine'), int(number(zone, 'LFO/Sync'))
    if kind not in LFO_TYPES or (sync and sync not in LFO_SYNC) or max(depth.values()) > 1 or not 0 <= wheel <= 1:
        raise Pending(f'{label} · LFO 종류 {kind} · Sync {sync} 미지원')
    if kind == 'Random':
        depth = {name: min(1, RANDOM_SWING * value) for name, value in depth.items()}
        if set(depth) != {'cutoff'} or CUTOFF_SPAN * depth['cutoff'] > UNHEARD_CUTOFF:
            notes.append('LFO Random 모양')
    behind, reach = None, (part_span(part) if part else CUTOFF_SPAN) * depth.get('cutoff', 0)
    if wheel and pan_behind and 'pan' in depth and kind in PAN_WAVES and len(depth) + (reach > LFO_CUTOFF_WIDE) > MOST_HELD:
        behind = {'Lfo/LfoAmount': depth.pop('pan'), 'Lfo/LfoShape': PAN_WAVES[kind], 'Lfo/RateType': int(bool(sync)), 'Wheel': wheel}
    if wheel and len(depth) > 2:
        # Vibrato is what one hears first, however small its number is next to a pan or a filter.
        depth = dict(sorted(depth.items(), key=lambda d: (d[0] != 'pitch', -d[1]))[:2])
        notes.append('휠 LFO 일부')
    rate = .02 * 10 ** (4 * number(zone, 'LFO/Rate', .5))
    if not sync and rate > LFO_FASTEST:
        notes.append('LFO 속도')
    if sync == 10:
        notes.append('LFO 박자 1/16D')
    if behind:
        behind.update({'Lfo/BeatRate': LFO_SYNC[sync]} if sync else {'Lfo/Frequency': round(max(.05, min(LFO_FASTEST, rate)), 4)})
    lfo = {'Type': LFO_TYPES[kind], 'RateType': int(bool(sync)), 'BeatRate': LFO_SYNC.get(sync, 0),
           'Frequency': round(min(LFO_FASTEST, rate), 4)}
    amounts, wide = {}, {}
    if 'pitch' in depth:
        amounts['pitch'] = 2 * (2 ** depth['pitch'] - 1)
        if amounts['pitch'] > 1:
            del amounts['pitch']
            wide['pitch'] = 100 * 12 * depth['pitch'] / LFO_PITCH_WIDE
    if 'volume' in depth:
        amounts['volume'] = 2 * depth['volume'] / (1 + depth['volume'] / 2)
    if 'pan' in depth:
        amounts['pan'] = 4 / math.pi * math.atan2(1, 1 - depth['pan']) - 1
    amounts = {name: min(1, value) for name, value in amounts.items()}
    if 'cutoff' in depth:
        if reach > LFO_CUTOFF:
            wide['cutoff'] = min(100, 100 * reach / LFO_CUTOFF_WIDE)
        else:
            amounts['cutoff'] = reach
        if reach > LFO_CUTOFF_WIDE:
            if wheel and len(depth) > MOST_HELD - 1:
                notes.append('LFO 필터 폭')
            elif kind in RANDOM_TYPES:
                wide['cutoff'] = wide[MORE_CUTOFF] = min(100, 100 * reach / math.sqrt(2) / LFO_CUTOFF_WIDE)
            else:
                wide[MORE_CUTOFF] = 100 * (reach / LFO_CUTOFF_WIDE - 1)
    return dict(lfo=lfo, amounts={name: round(value, 4) for name, value in amounts.items()}, wide={name: round(value, 2) for name, value in wide.items()}, wheel=100 * wheel, **({'behind': behind} if behind else {})), notes


def child(parent, tag):
    """ElementTree reads a dot in a path as a step, so the numbered nodes are looked up by tag."""
    return next(node for node in parent if node.tag == tag)


def add_lfo(sampler, settings, templates):
    """The filter must be in place already."""
    def switch_on(slot, tag):
        node = deepcopy(templates[tag])
        for field, value in settings['lfo'].items():
            assign(node, field + '/Manual', value)
        assign(slot, 'IsOn/Manual', 'true')
        slot.find('Slot/Value').append(node)
        return node
    amounts = settings['amounts']
    if amounts:
        switch_on(sampler.find('Lfo'), 'SimplerLfo')
    for name, path in (('pitch', 'Pitch/PitchLfoAmount'), ('volume', 'VolumeAndPan/VolumeLfoAmount'),
                       ('pan', 'VolumeAndPan/PanoramaLfoAmount'), ('cutoff', 'Filter/Slot/Value/SimplerFilter/ModByLfo')):
        if name in amounts:
            assign(sampler, path + '/Manual', amounts[name])
    wide = {name: amount for name, amount in settings['wide'].items() if name != MORE_CUTOFF}
    if settings['wheel']:
        held = [LFO_AMOUNTS[name] for name in amounts] + list(WIDE_AMOUNTS[:len(wide)]) + [MORE_AMOUNT] * (MORE_CUTOFF in settings['wide'])
        for n, connection in enumerate(held):
            link = child(child(sampler, WHEEL), f'ModConnections.{n}')
            assign(link, 'Connection', connection)
            assign(link, 'Amount', settings['wheel'])
    if MORE_CUTOFF in settings['wide']:
        link = child(switch_on(child(sampler, 'AuxLfos.1'), 'SimplerAuxLfo').find('ModDst'), 'ModConnections.0')
        assign(link, 'Connection', FILTER_FREQUENCY)
        assign(link, 'Amount', settings['wide'][MORE_CUTOFF])
    if wide:
        targets = switch_on(child(sampler, 'AuxLfos.0'), 'SimplerAuxLfo').find('ModDst')
        for n, (name, amount) in enumerate(wide.items()):
            link = child(targets, f'ModConnections.{n}')
            assign(link, 'Connection', {'cutoff': FILTER_FREQUENCY, 'pitch': PITCH}[name])
            assign(link, 'Amount', amount)


def transpose(program):
    """Semitones of Master Transpose: 0 to 1 covers -36 to +36 (MPC shows -12 for .3333 and +12 for .6667)."""
    return round(72 * (number(program, 'KeygroupMasterTranspose', .5) - .5))


def left_out(program, found):
    """Settings that are dropped but do not change the sound at rest, for the log."""
    names = []
    if any(number(zone, 'RandomizationScale', 1) and (any(number(zone, f) for f in ZONE_RANDOM) or any(number(layer, f) for f in LAYER_RANDOM))
           for _, zone, layer, _ in found):
        names.append('랜덤')
    # MPC moves the filter with the pressure of a single pad (120 semitones at full depth, measured 2026-12-30) and ignores
    # that of a whole keyboard. Live takes both alike, so a usual keyboard would open a filter that MPC keeps still.
    if any(filter_works(zone) and number(zone, 'AfterTouchToFilter') for _, zone, *_ in found):
        names.append('필터 애프터터치')
    if any(filter_works(zone) and envelope_velocity(zone) == 'fixed' and not envelope_grows(zone) for _, zone, *_ in found):
        names.append('필터 엔벌로프 벨로시티')
    if any(number(layer, 'Offset') < 0 and playback_direction(layer.findtext('Direction', '0'), wave_hints(sample))[0] for _, _, layer, sample in found):
        names.append('샘플 지연')
    if any(filter_works(zone) and number(zone, 'VelocityToFilterAttack') and moving_envelope(zone) for _, zone, *_ in found):
        names.append('필터 어택 벨로시티')
    if number(program, 'PortamentoTime'):
        names.append('포르타멘토')
    return names


def smpl_chunk(path):
    """(MIDI root, first loop as (type, start, last frame) or None) from the WAV's smpl chunk, None without one."""
    with path.open('rb') as f:
        f.seek(12)
        while len(header := f.read(8)) == 8:
            tag, size = struct.unpack('<4sI', header)
            pos = f.tell()
            if tag == b'smpl' and size >= 36:
                data = f.read(min(size, 60))
                loops = struct.unpack_from('<I', data, 28)[0]
                loop = struct.unpack_from('<3I', data, 40) if loops and len(data) == 60 else None
                return min(127, struct.unpack_from('<I', data, 12)[0]), loop
            f.seek(pos + size + size % 2)
    return None


def smpl_root(path):
    chunk = smpl_chunk(path)
    return chunk[0] if chunk else 60


def sustain_loop(layer, start, end, wav, frames, label):
    """First and last frame of the forward sustain loop, None without a loop.

    A layer that stores no range at all takes the loop of its WAV (heard in MPC on Talkboxer 100, 2026-12-24).
    With a stored range SliceLoop decides and the WAV's loop is ignored.
    """
    mode = layer.findtext('SliceLoop', '0')
    # MPC drops the older Loop switch when the layer has a SliceLoop (seen in MPC on Pluck-VP Praeey, 2026-12-25).
    old_loop = layer.find('SliceLoop') is None and layer.findtext('Loop', 'False') != 'False'
    if old_loop or mode not in ('0', '1') or (mode == '1' and number(layer, 'LoopTune')):
        raise Pending(f'{label} · 샘플 루프 종류 {mode} 미지원')
    if mode == '1':
        first, last = max(start, int(number(layer, 'SliceLoopStart'))), end
    elif any(number(layer, field) for field in ('SliceStart', 'SliceEnd', 'SampleStart', 'SampleEnd')):
        return None
    else:
        chunk = smpl_chunk(wav)
        if not chunk or not chunk[1]:
            return None
        kind, first, last = chunk[1]
        # Akai files without a loop mark the whole sample with an end behind the last frame. MPC plays those once,
        # but does repeat a whole sample when the end is the last frame (measured).
        if first == 0 and last >= frames:
            return None
        last = min(last, frames - 1)
        if first >= last:
            return None
        if kind:
            raise Pending(f'{label} · WAV 루프 종류 {kind} 미지원')
    if first >= last or layer.findtext('Direction', '0') == '1':
        raise Pending(f'{label} · 샘플 루프 구간 또는 역재생 루프 미지원')
    return first, last


def loop_crossfade(layer, loop, start):
    """Frames in front of the loop that fade in over its end. There are no more than lie before the loop, or in it.

    Measured in MPC and Live on test tones, 2026-12-31 (auto-compare/projects/Loop 1230): same place, length and limits.
    """
    if not loop or layer.findtext('SliceLoop', '0') != '1':
        return 0
    return max(0, min(int(number(layer, 'SliceLoopCrossFadeLength')), loop[0] - start, loop[1] - loop[0]))


def voices(program):
    if program.findtext('Mono') == 'True':
        return 1
    # 0 is no limit in MPC. Take the next larger menu entry.
    wanted = int(number(program, 'Program_Polyphony')) or VOICES[-1]
    return next((n for n in VOICES if n >= wanted), VOICES[-1])


# Filters that need a Sampler for each of their parts: the dry sound and a band pass (BB), or three band passes (Vocal).
SPLIT_FILTERS = {20, 21, 26, 27}


def filter_part(zone):
    """The band pass of a split filter, None for its dry part, False for a filter in one piece."""
    index = int(number(zone, 'FilterPart'))
    return vocal.parts(int(number(zone, 'FilterType')), number(zone, 'Resonance'))[index - 1] if index else False


def part_span(part):
    """Semitones the cutoff knob moves the band pass."""
    return 12 * math.log2(part[2] / part[1])


def split_filters(found):
    """Every layer once for each part of its filter. Mute groups and random layers cannot sound twice at once.

    MPC's Random never repeats a layer, so two of them simply take turns, and that every part does alike.
    """
    result, layers = [], Counter(label for label, *_ in found)
    for label, zone, layer, sample in found:
        kind = int(number(zone, 'FilterType'))
        random = layers[label] > 1 and LAYER_PLAY.get(zone.findtext('ZonePlay', '1')) == 'Random'
        if kind in SPLIT_FILTERS and random and layers[label] == 2:
            zone, random = with_fields(zone, ZonePlay=next(value for value, play in LAYER_PLAY.items() if play == 'Cycle')), False
        if kind in SPLIT_FILTERS and not number(zone, 'MuteGroup') and not random:
            result += [(f'{label} P{n}', with_fields(zone, FilterPart=n), layer, sample)
                       for n in range(1, 1 + len(vocal.parts(kind, number(zone, 'Resonance'))))]
        else:
            result.append((label, zone, layer, sample))
    return result


def filter_works(zone):
    """False when a low-pass is fully open and nothing moves it."""
    if filter_part(zone) is None:
        return False
    kind = int(number(zone, 'FilterType'))
    if not kind:
        return False
    moved = any(number(zone, field) for field in ('FilterEnvAmt', 'VelocityToFilter', 'VelocityToFilterEnvelope', 'Resonance')) or lfo_depth(zone, 'LfoCutoff')
    return moved or FILTER_FAMILY.get(kind) != 'LP' or number(zone, 'Cutoff', 1) < 1


# Everything below was measured on MPC 3 and Live 12 with the same test tones, 2026-12-25
# (archive/work-scripts/filter-1225). The MPC cutoff knob covers ten octaves. Key, velocity and envelope all
# move that knob: position + key * note/127 + velocity * vel/127 + (envelope + envelope velocity * vel/127).
# In Live key tracking turns around note 60, velocity around 70, both one semitone a step, and the envelope stops at 72.
CUTOFF_SPAN, ENVELOPE_LIMIT = 120, 72
# Not a field of the filter but a row of the Sampler's MIDI page: velocity to envelope amount.
ENVELOPE_VELOCITY = 'EnvelopeVelocity'
# What the filter envelope lacks comes from the Aux envelope, which reaches AUX_CUTOFF semitones at 100 %.
MORE_ENVELOPE, AUX_CUTOFF = 'MoreEnvelope', 72
TRACK_CENTER, VELOCITY_CENTER, USUAL_VELOCITY = 60 / 127, 70 / 127, 100 / 127
# Opening a filter beyond this knob position (about 14 kHz) is hardly heard.
OPEN_ENOUGH = 120 / 127
# These fall at least as steeply as 24 dB as well; the drum converter still uses 12 dB for them.
STEEP = STEEP_FILTERS | {23, 24, 25, 30, 31}


def envelope_velocity(zone):
    """How velocity reaches the filter through its envelope: '' not at all, 'cutoff' when the envelope is flat, else 'fixed'."""
    if not number(zone, 'VelocityToFilterEnvelope'):
        return ''
    flat = not number(zone, 'FilterEnvAmt') and not number(zone, 'FilterAttack') and number(zone, 'FilterSustain') == 1
    return 'cutoff' if flat else 'fixed'


def envelope_grows(zone):
    """Velocity only opens the filter further: the Sampler scales its envelope from 1 - amount to 1 in the same straight line."""
    return number(zone, 'FilterEnvAmt') >= 0 and number(zone, 'VelocityToFilterEnvelope') > 0


def moving_envelope(zone):
    return number(zone, 'FilterEnvAmt') or envelope_velocity(zone) == 'fixed'


def part_settings(zone, part):
    """Live filter fields for the band pass of a split filter. It moves over a span of its own."""
    _, low, high, q = part
    span, amount, velocity, track = part_span(part), number(zone, 'FilterEnvAmt'), number(zone, 'VelocityToFilter'), number(zone, 'FilterKeytrack')
    way, more = envelope_velocity(zone), number(zone, 'VelocityToFilterEnvelope')
    if way == 'cutoff':
        velocity, more = velocity + more, 0
    centre = number(zone, 'Cutoff', 1) + track * TRACK_CENTER + velocity * VELOCITY_CENTER
    settings = {'Type': SIMPLER_FILTER['BP'], 'Slope': 'false', 'Freq': round(max(30, min(20000, low * (high / low) ** centre))),
                'Res': round(vocal.band_pass_resonance(q), 3),
                'ModByPitch': round(max(0, min(1, track * span / 127)), 3), 'ModByVelocity': round(max(0, min(1, velocity * span / 127)), 3)}
    full = span * (amount + more)  # at full velocity
    if full:
        attack = envelope_ms(max(0, min(1, number(zone, 'FilterAttack') + number(zone, 'VelocityToFilterAttack') * (1 - USUAL_VELOCITY))))
        decay, release = (envelope_ms(zone.findtext('Filter' + field)) for field in ('Decay', 'Release'))
        settings.update({'Envelope/IsOn': 'true', 'Envelope/Amount': max(-ENVELOPE_LIMIT, min(ENVELOPE_LIMIT, full)),
                         'Envelope/AttackTime': max(.1, attack), 'Envelope/DecayTime': max(1, decay),
                         'Envelope/SustainLevel': number(zone, 'FilterSustain'), 'Envelope/ReleaseTime': max(1, release),
                         **{f'Envelope/{side}Slope': MPC_SLOPE for side in ('Attack', 'Decay', 'Release')}})
        if more > 0 and amount >= 0:
            settings[ENVELOPE_VELOCITY] = round(100 * more / (amount + more), 2)
        if full > ENVELOPE_LIMIT:
            settings[MORE_ENVELOPE] = round(min(100, 100 * (full - ENVELOPE_LIMIT) / AUX_CUTOFF), 2)
    return settings


def filter_settings(zone, label):
    """Live filter fields of a keygroup, None when it is open, or a text for the log when Live has no such filter."""
    if not filter_works(zone):
        return None
    kind = int(number(zone, 'FilterType'))
    cutoff, resonance = number(zone, 'Cutoff', 1), number(zone, 'Resonance')
    if not (0 <= cutoff <= 1 and 0 <= resonance <= 1):
        raise Pending(f'{label} · 필터 값 범위 오류 {cutoff} · {resonance}')
    if filter_part(zone):
        return part_settings(zone, filter_part(zone))
    if kind not in FILTER_FAMILY:
        return f"{FILTER_LEFT_OUT.get(kind, f'필터 {kind}')} [Cutoff {round(127 * cutoff)} Reso {round(127 * resonance)}]"
    amount, velocity = number(zone, 'FilterEnvAmt'), number(zone, 'VelocityToFilter')
    by_velocity = envelope_velocity(zone)
    if by_velocity == 'cutoff':
        velocity += number(zone, 'VelocityToFilterEnvelope')
    elif by_velocity:
        # The depth of a usual hit; softer and harder ones follow below.
        amount += number(zone, 'VelocityToFilterEnvelope') * USUAL_VELOCITY
    track = number(zone, 'FilterKeytrack')
    if track < 0 or velocity < 0:
        raise Pending(f'{label} · 필터 키 트래킹 또는 벨로시티 음수 미지원')
    # Where the filter would be open at Live's turning point anyway, the lower end decides.
    track = min(track, (1 - cutoff) / TRACK_CENTER)
    centre = cutoff + track * TRACK_CENTER
    velocity = min(velocity, max(0, 1 - centre) / VELOCITY_CENTER)
    centre += velocity * VELOCITY_CENTER
    # What the envelope lacks in Live comes from a second one, so that the filter also closes as far as in MPC.
    rise = min(CUTOFF_SPAN * amount, CUTOFF_SPAN * max(0, OPEN_ENOUGH - centre))
    raised = min(AUX_CUTOFF, max(0, rise - ENVELOPE_LIMIT))
    full, follow = CUTOFF_SPAN * amount, 0
    if by_velocity == 'fixed' and envelope_grows(zone):
        # A straight line through the depths of the softest and of a usual hit.
        softest = max(0, CUTOFF_SPAN * number(zone, 'FilterEnvAmt') - raised)
        usual = max(softest, rise - raised)
        full = min(ENVELOPE_LIMIT, softest + (usual - softest) / USUAL_VELOCITY)
        follow = round(100 * (1 - softest / full), 2) if full > .5 else 0
    step = CUTOFF_SPAN / 127
    settings = {'Type': SIMPLER_FILTER[FILTER_FAMILY[kind]], 'Slope': str(kind in STEEP).lower(),
                'Freq': max(30, resonant_cutoff(cutoff_hz(min(1, centre)), FILTER_FAMILY[kind], 0 if kind in NO_RESONANCE else resonance)), 'Res': live_resonance(kind, resonance, kind in STEEP),
                'ModByPitch': round(min(1, track * step), 3), 'ModByVelocity': round(min(1, velocity * step), 3)}
    if amount:
        decay, release = (envelope_ms(zone.findtext('Filter' + field)) for field in ('Decay', 'Release'))
        # MPC adds the setting times (1 - velocity/127) to the attack knob. Take a usual hit, as for the depth.
        attack = envelope_ms(max(0, min(1, number(zone, 'FilterAttack') + number(zone, 'VelocityToFilterAttack') * (1 - USUAL_VELOCITY))))
        sustain = number(zone, 'FilterSustain')
        if number(zone, 'FilterHold') and sustain < 1:
            raise Pending(f'{label} · 필터 Hold 미지원')
        settings.update({'Envelope/IsOn': 'true', 'Envelope/Amount': max(-ENVELOPE_LIMIT, min(ENVELOPE_LIMIT, full)),
                         'Envelope/AttackTime': max(.1, attack), 'Envelope/DecayTime': max(1, decay),
                         'Envelope/SustainLevel': sustain, 'Envelope/ReleaseTime': max(1, release),
                         **{f'Envelope/{part}Slope': MPC_SLOPE for part in ('Attack', 'Decay', 'Release')}})
        if follow > 0:
            settings[ENVELOPE_VELOCITY] = follow
        if raised:
            settings[MORE_ENVELOPE] = round(100 * raised / AUX_CUTOFF, 2)
    return settings


def spans(zone, layer):
    """((low, high note), (soft, hard velocity)) of a layer; Cycle and Random ignore the stored velocities."""
    keys = tuple(int(number(zone, field)) for field in ('LowNote', 'HighNote'))
    return keys, tuple(max(1, int(number(layer, field))) for field in ('VelStart', 'VelEnd'))


def layer_play(keygroups):
    """Per keygroup None when velocity picks its layers, or ('Cycle' or 'Random', Sampler number).

    Sampler's Round Robin covers all its zones, so keygroups in turn never share one with zones that
    MPC sounds at the same time.
    """
    plays, taken = {}, {}
    for label, (zone, layers) in keygroups.items():
        play = LAYER_PLAY.get(zone.findtext('ZonePlay', '1')) if len(layers) > 1 else 'Velocity'
        if play is None:
            raise Pending(f'{label} · ZonePlay {zone.findtext("ZonePlay")} 미지원')
        plays[label] = None
        if play != 'Velocity':
            (low, high), n = spans(zone, layers[0])[0], 0
            while any(low <= top and bottom <= high for bottom, top in taken.get((play, n), [])):
                n += 1
            taken.setdefault((play, n), []).append((low, high))
            plays[label] = play, n
    return plays


def loudest_note(zones):
    """Highest summed power of what sounds on one key at one velocity. Zones in turn count once, with the loudest."""
    best = 0
    for key in {z['keys'][0] for z in zones}:
        on_key = [z for z in zones if z['keys'][0] <= key <= z['keys'][1]]
        for vel in {z['vel'][0] for z in on_key}:
            total, turns = 0, {}
            for z in on_key:
                if z['vel'][0] <= vel <= z['vel'][1]:
                    if z['turn'] is None:
                        total += z['power']
                    else:
                        turns[z['turn']] = max(turns.get(z['turn'], 0), z['power'])
            best = max(best, total + sum(turns.values()))
    return best


MOST_SAMPLERS = 16
SHORT_HOLD_MS, SHORT_FADE_MS, ENDLESS_MS = 10, 20, 60000


def envelope(zone, label):
    """Volume envelope of a keygroup: attack, decay, sustain, release, release slope."""
    if plays_note_on(zone, label):
        return (*note_on_envelope(zone, label, SHORT_HOLD_MS), MPC_SLOPE)
    if zone.findtext('VolumeADEnvelope', 'True') != 'True':
        raise Pending(f'{label} · One-Shot AHDS 엔벌로프 미지원')
    attack, decay = (envelope_ms(zone.findtext('Volume' + field)) for field in ('Attack', 'Decay'))
    hold = envelope_ms(zone.findtext('VolumeHold')) if number(zone, 'VolumeHold') else 0
    if zone.findtext('VolumeDecayType', 'True') == 'False':
        if hold > SHORT_HOLD_MS:
            raise Pending(f'{label} · One-Shot Hold 미지원')
        # Letting go of the key keeps fading at the same pace.
        return attack, decay + hold, 0, decay + hold, MPC_SLOPE
    # This decay runs into the end of the sample, which Sampler cannot follow; a few ms are only a click guard.
    if decay > SHORT_FADE_MS:
        raise Pending(f'{label} · One-Shot 샘플 끝 디케이 미지원')
    # Sampler has no one-shot mode: a very long release lets the sample play to its end (3 s in, .4 dB down).
    return attack, 1, 1, ENDLESS_MS, 0


def zone_range(layer, frames, label):
    """Keygroups start at the stored slice even when SliceIndex is 128 (All); drum pads do not.

    Heard and seen in MPC on 1 2Trumpets, 2026-12-24: the note starts after the silent lead-in.
    """
    layer = deepcopy(layer)
    if layer.find('SliceIndex') is not None:
        layer.find('SliceIndex').text = '129'
    return playback_range(layer, frames, label)


def usable_range(layer, frames):
    """Without its stored range when the loop starts behind the end of the sample.

    MPC then plays the whole sample with the loop of the WAV (seen and heard on 808 Bass 2, 2026-12-25).
    """
    if layer.findtext('SliceLoop', '0') != '1' or number(layer, 'SliceLoopStart') < frames:
        return layer
    layer = deepcopy(layer)
    for field in ('SliceStart', 'SliceEnd', 'SliceLoopStart', 'SliceLoop'):
        if layer.find(field) is not None:
            layer.find(field).text = '0'
    return layer


def read_zones(program, files):
    """Assigned layers as (label, keygroup, layer, WAV), and report rows for the missing ones."""
    found, rows = [], []
    active = int(number(program, 'KeygroupNumKeygroups', 128))
    for index, zone in enumerate(program.findall('Instruments/Instrument')[:active], 1):
        for layer in zone.findall('Layers/Layer'):
            name = assigned_name(layer)
            if not name:
                continue
            label = f'K{index:03}'
            matches = files.get(name.casefold(), [])
            if not matches:
                rows.append({'Pad': label, 'Layer': layer.get('number'), 'Status': 'Missing', 'SourceWAV': name})
            elif len(matches) > 1:
                raise ValueError(f'{label} · 동명 WAV 중복 · {name}')
            else:
                found.append((label, zone, layer, matches[0]))
    if not found:
        if rows:
            raise ValueError('할당된 WAV가 모두 없음')
        raise Empty('빈 프로그램')
    return found, rows


def with_fields(zone, **fields):
    zone = deepcopy(zone)
    for field, value in fields.items():
        node = zone.find(field)
        (ET.SubElement(zone, field) if node is None else node).text = str(value)
    return zone


def fall_with_sample(found):
    """One-Shot decays as long as their sample become plain decays from the start.

    Measured in MPC, 2026-12-25: the decay is cut to the length of the sample at its own pitch, keeps that
    time on every key and ignores Hold. A shorter one starts late in the sample, which Sampler cannot follow.
    """
    lengths = {}
    for label, zone, layer, sample in found:
        decay = envelope_ms(zone.findtext('VolumeDecay'))
        if (plays_note_on(zone, label) or zone.findtext('VolumeADEnvelope', 'True') != 'True' or decay <= SHORT_FADE_MS
                or zone.findtext('VolumeDecayType', 'True') == 'False'):
            continue
        audio = read_audio(sample)
        start, end, *_ = zone_range(usable_range(layer, audio.frames), audio.frames, label)
        lengths.setdefault(label, []).append(1000 * (end - start + 1) / audio.rate)
    if not lengths:
        return found
    every = [length for own in lengths.values() for length in own]
    alike, zones = max(every) <= 1.1 * min(every), {}
    for label, zone, *_ in found:
        if label in lengths and label not in zones and envelope_ms(zone.findtext('VolumeDecay')) >= .95 * max(lengths[label]):
            time = min(envelope_ms(zone.findtext('VolumeDecay')), min(every if alike else lengths[label]))
            zones[label] = with_fields(zone, VolumeDecayType='False', VolumeHold=0, VolumeDecay=math.log(time) / math.log(30000))
    return [(label, zones.get(label, zone), layer, sample) for label, zone, layer, sample in found]


# Attacks up to this sound alike; above it neighbouring bands differ by no more than this factor.
FAST_ATTACK_MS, BAND_STEP, MOST_BANDS = 5, 1.6, 12
# The attack of the filter alone is heard less.
MOST_FILTER_BANDS = 6


def attack_bands(attack, amount, most=MOST_BANDS):
    """(soft, hard, middle velocity) ranges for MPC's attack knob, which gains amount * (1 - velocity/127)."""
    knob = lambda velocity: min(1, attack + amount * (1 - velocity / 127))
    top = next((v for v in range(1, 128) if envelope_ms(knob(v)) <= FAST_ATTACK_MS), 128) - 1
    bands = [(top + 1, 127)] if top < 127 else []
    if top:
        count = min(most, top, max(1, math.ceil((knob(1) - knob(top)) * math.log(30000) / math.log(BAND_STEP))))
        edges = [round(top * n / count) for n in range(count + 1)]
        bands = [(low + 1, high) for low, high in zip(edges, edges[1:])] + bands
    return [(low, high, (low + high) / 2) for low, high in bands]


def split_attacks(found, mono=False, most=MOST_BANDS):
    """Velocity to attack: Live has no such control for the attack alone, so every velocity band gets its own Sampler.

    A band also takes the filter envelope of its velocity. Measured in MPC, 2026-12-25.
    The filter attack alone is not worth it in a mute group: notes in two Samplers would sound together. A mono instrument has silent zones for that.
    """
    layers, result, bands = {}, [], {}
    for label, _, layer, _ in found:
        layers[label] = layers.get(label, 0) + 1
    for label, zone, layer, sample in found:
        amount, attack = number(zone, 'VelocityToVolumeAttack'), number(zone, 'VolumeAttack')
        in_turn = layers[label] > 1 and LAYER_PLAY.get(zone.findtext('ZonePlay', '1')) != 'Velocity'
        filter_only = (mono or not number(zone, 'MuteGroup')) and amount <= 0 and number(zone, 'VelocityToFilterAttack') > 0 and filter_works(zone) and moving_envelope(zone)
        if amount <= 0 and not filter_only:
            result.append((label, zone, layer, sample))
            continue
        if label not in bands:
            bands[label] = []
            ranges = attack_bands(number(zone, 'FilterAttack'), number(zone, 'VelocityToFilterAttack'), MOST_FILTER_BANDS) if filter_only else attack_bands(attack, amount, most)
            for low, high, middle in ranges:
                soft = 1 - middle / 127
                fields = {'FilterBand': 1} if filter_only else {'VolumeAttack': min(1, attack + amount * soft), 'VelocityToVolumeAttack': 0, 'AttackBand': 1}
                if filter_works(zone) and (number(zone, 'VelocityToFilterAttack') or moving_envelope(zone)):
                    fields.update(FilterAttack=max(0, min(1, number(zone, 'FilterAttack') + number(zone, 'VelocityToFilterAttack') * soft)),
                                  VelocityToFilterAttack=0)
                    if not envelope_grows(zone):
                        fields.update(FilterEnvAmt=number(zone, 'FilterEnvAmt') + number(zone, 'VelocityToFilterEnvelope') * middle / 127,
                                      VelocityToFilterEnvelope=0)
                bands[label].append((low, high, with_fields(zone, **fields)))
        for low, high, own in bands[label]:
            soft, hard = max(low, int(number(layer, 'VelStart'))), min(high, int(number(layer, 'VelEnd')))
            if in_turn:  # these ignore the stored velocities; every band takes turns on its own
                soft, hard = low, high
            if soft <= hard:
                result.append((f'{label} V{low}', own, with_fields(layer, VelStart=soft, VelEnd=hard), sample))
    return result


def check(label, zone, layer, wheel=0):
    """Raise Pending for settings outside the 2.0 range."""
    for field, reason in LATER.items():
        if number(zone, field):
            raise Pending(f'{label} · {reason}')
    lfo_settings(zone, wheel, label)
    if abs(number(zone, 'PitchEnvAmount', .5) - .5) > .001:
        raise Pending(f'{label} · 피치 엔벌로프 미지원')
    filter_settings(zone, label)
    envelope(zone, label)
    if not plays_note_on(zone, label) and layer.findtext('SliceLoop', '0') != '0':
        raise Pending(f'{label} · One-Shot 루프 미지원')
    if zone.findtext('WarpEnable') == 'True':
        raise Pending(f'{label} · Warp 미지원')
    if any(number(zone, f'MuteTarget{n}') for n in range(1, 5)):
        raise Pending(f'{label} · Mute Target 미지원')
    for field, value in {'Active': 'True', 'Mute': 'False'}.items():
        if layer.findtext(field, value) != value:
            raise Pending(f'{label} · {field}={layer.findtext(field)} 미지원')
    # 0 to 127 is one slice of a longer recording; its range is stored in the layer like any other.
    if (layer.findtext('SliceIndex') or '').strip() not in map(str, range(130)):
        raise Pending(f'{label} · SliceIndex {layer.findtext("SliceIndex")} 미지원')
    if layer.findtext('Direction', '0') not in ('0', '1'):
        raise Pending(f'{label} · Direction={layer.findtext("Direction")} 미지원')


# Times this close sound alike.
SAME_MS, SAME_SHARE = 2, .05


def alike_times(a, b):
    return abs(a - b) <= max(SAME_MS, SAME_SHARE * max(abs(a), abs(b)))


def sound_alike(a, b):
    """Two groups that differ by nothing one hears."""
    if any(a[field] != b[field] for field in ('sensitivity', 'inserts', 'play', 'band', 'split', 'mute')):
        return False
    (*times, slope), (*others, other_slope) = a['envelope'], b['envelope']
    if slope != other_slope or abs(times[2] - others[2]) > .01 or not all(alike_times(times[n], others[n]) for n in (0, 1, 3)):
        return False
    if isinstance(a['tone'], dict) and isinstance(b['tone'], dict):
        if a['tone'].keys() != b['tone'].keys() or not all(
                alike_times(value, b['tone'][field]) if field.endswith('Time') else value == b['tone'][field] for field, value in a['tone'].items()):
            return False
    elif a['tone'] != b['tone']:
        return False
    return a['lfo'] == b['lfo']


def one_sampler(groups, member):
    """The settings of most keygroups for all, when the others sound alike: fewer Samplers for a mono instrument or a mute group.

    The parts of a split filter sound together and keep a Sampler each.
    """
    result, place = [], {}
    for part in dict.fromkeys(group['part'] for group in groups):
        own = [n for n, group in enumerate(groups) if group['part'] == part]
        main = groups[max(own, key=lambda n: list(member.values()).count(n))]
        if all(sound_alike(groups[n], main) for n in own):
            place.update(dict.fromkeys(own, len(result)))
            result.append(main)
        else:
            for n in own:
                place[n] = len(result)
                result.append(groups[n])
    return result, {label: place[n] for label, n in member.items()}


def silent_areas(own, others):
    """((low, high note), (soft, hard velocity)) rectangles that sound in the other Samplers of a mono instrument but not in this one.

    A silent zone there takes the only voice of this Sampler, so that its last note stops like in MPC.
    """
    edges = sorted({edge for keys, _ in own + others for edge in (keys[0], keys[1] + 1)})
    columns = []
    for low, end in zip(edges, edges[1:]):
        def heard(zones):
            return {v for keys, vel in zones if keys[0] <= low <= keys[1] for v in range(vel[0], vel[1] + 1)}
        left = sorted(heard(others) - heard(own))
        runs = [v for n, v in enumerate(left) if not n or left[n - 1] != v - 1], [v for n, v in enumerate(left) if n + 1 == len(left) or left[n + 1] != v + 1]
        columns.append(((low, end - 1), list(zip(*runs))))
    result, last = [], []
    for (low, high), runs in columns:
        if result and runs == last and result[-1][0][1] == low - 1:
            result = [((keys[0], high), vel) if keys[1] == low - 1 else (keys, vel) for keys, vel in result]
        else:
            result += [((low, high), run) for run in runs]
        last = runs
    return result


def check_mute_groups(keygroups, member, mono=False):
    """A mute group cuts itself off, which is a Sampler with one voice: all of it has to fit in one Sampler."""
    seen = {}
    for label, (zone, layers) in keygroups.items():
        if not int(number(zone, 'MuteGroup')):
            continue
        low, high = number(zone, 'LowNote'), number(zone, 'HighNote')
        for other, bottom, top, others in seen.setdefault(int(number(zone, 'MuteGroup')), []):
            if member[other] != member[label] and not mono:
                raise Pending(f'{label} · Mute Group 안의 설정이 서로 다름')
            # Keygroups of one note would cut each other off in MPC and sound together in a Sampler.
            if low <= top and bottom <= high and any(
                    number(a, 'VelStart') <= number(b, 'VelEnd') and number(b, 'VelStart') <= number(a, 'VelEnd')
                    for a in layers for b in others):
                raise Pending(f'{label} · 같은 건반에 겹친 Mute Group 미지원')
        seen[int(number(zone, 'MuteGroup'))].append((label, low, high, layers))


def fit_roots(sampler):
    """Tuning can push root keys off the keyboard: move all of them back and let the Sampler's Transpose make up for it."""
    parts = list(sampler.iter('MultiSamplePart'))
    nodes = [part.find('RootKey') for part in parts]
    roots = [int(node.get('Value')) for node in nodes]
    # Fixed-pitch layers over all 128 keys, tuned a semitone apart, need 129 roots: key 0 alone gives way by a semitone.
    if min(roots) == -1 and max(roots) == 127 and all(
            part.find('KeyRange/Max').get('Value') == '0' for part, root in zip(parts, roots) if root < 0):
        for node in nodes:
            node.set('Value', str(max(0, int(node.get('Value')))))
        return 0
    shift = max(0, -min(roots)) or min(0, 127 - max(roots))
    if not shift:
        return 0
    if max(roots) - min(roots) > 127 or abs(shift) > 48:
        raise Pending(f'루트 음 범위 밖 {min(roots)}~{max(roots)}')
    for node, root in zip(nodes, roots):
        node.set('Value', str(root + shift))
    assign(sampler, 'Pitch/TransposeKey/Manual', shift)
    return shift


def make_sampler(group, kit, voice_count, pitch_bend, simpler_template, filter_preset, templates):
    """A Sampler preset with the settings of one group and no zones yet."""
    preset = deepcopy(simpler_template)
    sampler = preset.find('Device/OriginalSimpler')
    sampler.tag = 'MultiSampler'
    sampler.find('Player/MultiSampleMap/SampleParts').clear()
    if group['play']:
        round_robin(sampler, group['play'][0])
    for field, value in {
        'UserName': kit, 'Globals/IsSimpler': 'false', 'Globals/PlaybackMode': 0,
        'Globals/NumVoices': VOICES.index(voice_count), 'Globals/PitchBendRange': pitch_bend,
        # A repeated key leaves the release of the last note ringing.
        'Globals/RetriggerMode': 'false', 'Player/LoopModulators/IsModulated': 'false', 'Player/Snap/Manual': 'false',
        'VolumeAndPan/VolumeVelScale/Manual': VELOCITY_SCALE * group['sensitivity'],
    }.items():
        assign(sampler, field, value)
    attack, decay, sustain, release, slope = group['envelope']
    for field, value in {'AttackTime': max(.1, attack), 'DecayTime': max(1, decay), 'SustainLevel': sustain,
                         'ReleaseTime': max(1, release), 'DecaySlope': MPC_SLOPE, 'ReleaseSlope': slope,
                         # MPC attacks rise early; keygroups without bands keep the straight line the user approved.
                         'AttackSlope': MPC_SLOPE if group['band'] else 0}.items():
        assign(sampler, f'VolumeAndPan/Envelope/{field}/Manual', value)
    if isinstance(group['tone'], dict):
        tone = deepcopy(filter_preset)
        for field, value in group['tone'].items():
            if field == ENVELOPE_VELOCITY:
                link = child(child(sampler, 'VelDst'), 'ModConnections.0')
                assign(link, 'Connection', FILTER_ENVELOPE)
                assign(link, 'Amount', value)
                continue
            if field != MORE_ENVELOPE:
                assign(tone, field + '/Manual', value)
        assign(sampler, 'Filter/IsOn/Manual', 'true')
        sampler.find('Filter/Slot/Value').append(tone)
        if MORE_ENVELOPE in group['tone']:
            more = deepcopy(templates['SimplerAuxEnvelope'])
            for field in ('AttackTime', 'DecayTime', 'SustainLevel', 'ReleaseTime', 'AttackSlope', 'DecaySlope', 'ReleaseSlope'):
                assign(more, field + '/Manual', group['tone']['Envelope/' + field])
            link = child(more.find('ModDst'), 'ModConnections.0')
            assign(link, 'Connection', FILTER_FREQUENCY)
            assign(link, 'Amount', group['tone'][MORE_ENVELOPE])
            assign(sampler, 'AuxEnv/IsOn/Manual', 'true')
            sampler.find('AuxEnv/Slot/Value').append(more)
    if group['lfo']:
        add_lfo(sampler, group['lfo'], templates)
    return preset


def describe_lfo(settings):
    if not settings:
        return 'Off'
    values = {**settings['lfo'], **settings['amounts'], **{f'{name}2': value for name, value in settings['wide'].items()}, 'wheel': settings['wheel']}
    if 'behind' in settings:
        values['Auto Pan'] = round(settings['behind']['Lfo/LfoAmount'], 4)
    return ' '.join(f'{name}={value}' for name, value in values.items())


def build(source, output, level=-DEFAULT_HEADROOM_DB, progress=lambda n: None, expansion=None, on_conflict=None, catalogs=None):
    source, output = Path(source).resolve(strict=True), Path(output).resolve()
    if source.suffix.lower() != '.xpm' or not -36 <= level <= 0:
        raise ValueError('XPM 파일과 출력 레벨을 확인해 줘')
    raw = source.read_bytes()
    if raw.startswith(b'\x1f\x8b'):
        raise Pending('압축 XPM · MPC 3 형식 미지원')
    program = ET.fromstring(raw).find('Program')
    if program is None or program.get('type') != 'Keygroup':
        raise Pending('Keygroup이 아님')
    kit = source.stem
    if kit in ('', '.', '..') or kit.startswith('.'):
        raise ValueError('사용할 수 없는 킷 이름')

    files = {}
    for sample in source.parent.iterdir():
        if sample.suffix.lower() == '.wav' and not sample.name.startswith('._'):
            files.setdefault(sample.stem.casefold(), []).append(sample)
    found, rows = read_zones(program, files)
    whole, wheel = split_filters(fall_with_sample(found)), number(program, 'KeygroupWheelToLfo')
    # Fewer velocity bands when the instrument would need too many Samplers. One Max for Live device to a kit is enough:
    # with several Samplers the pan stays inside.
    for most, pan_behind in ((most, behind) for behind in (True, False) for most in range(MOST_BANDS, 3, -1)):
        found = split_attacks(whole, program.findtext('Mono') == 'True', most)
        keygroups = {}
        for label, zone, layer, _ in found:
            check(label, zone, layer, wheel)
            keygroups.setdefault(label, (zone, []))[1].append(layer)
        plays = layer_play(keygroups)
        # Everything a Sampler has only once decides which keygroups share one.
        groups, member = [], {}
        for label, (zone, _) in keygroups.items():
            lfo, lfo_notes = lfo_settings(zone, wheel, label, pan_behind)
            group = dict(envelope=envelope(zone, label), sensitivity=number(zone, 'VelocitySensitivity', 1),
                         tone=filter_settings(zone, label), lfo=lfo, notes=lfo_notes, inserts=fx.inserts(zone), play=plays[label], band=bool(number(zone, 'AttackBand')), split=bool(number(zone, 'AttackBand') or number(zone, 'FilterBand')),
                         mute=int(number(zone, 'MuteGroup')), part=int(number(zone, 'FilterPart')))
            if group not in groups:
                groups.append(group)
            member[label] = groups.index(group)
        if len(groups) <= MOST_SAMPLERS and (len(groups) == 1 or not any('behind' in (group['lfo'] or {}) for group in groups)):
            break
    if len(groups) > 1 and (program.findtext('Mono') == 'True' or any(group['mute'] for group in groups)):
        groups, member = one_sampler(groups, member)
    check_mute_groups(keygroups, member, program.findtext('Mono') == 'True')
    if len(groups) > MOST_SAMPLERS:
        raise Pending(f'구간마다 설정이 다름 · Sampler {len(groups)}개 필요')
    # The effects of the keygroups go behind everything when they are the same all over, else behind their Sampler.
    alike = all(group['inserts'] == groups[0]['inserts'] for group in groups)
    zone_effects = [fx.convert(next(zone for label, (zone, _) in keygroups.items() if member[label] == n)) for n in range(len(groups))]
    effects, effect_names, effects_left = (list(part) for part in fx.convert(program))
    if alike:
        effects, effect_names, effects_left = (own + whole for own, whole in zip(zone_effects[0], (effects, effect_names, effects_left)))
    else:
        for _, names, left in zone_effects:
            effect_names += names
            effects_left += left
    effects_left += left_out(program, found)
    for group in groups:
        effects_left += group['notes'] + ([group['tone']] if isinstance(group['tone'], str) else [])
    effects_left = list(dict.fromkeys(effects_left))
    shift_keys = transpose(program)
    pack = Pack(source, output, expansion, kit, on_conflict, kind='Instruments')

    with gzip.open(Path(__file__).with_name('templates.gz')) as preset:
        live, _, simpler_template, rack, chain, filter_preset = ET.parse(preset).getroot()
    templates = fx.load_templates()
    part_template = deepcopy(simpler_template.find('Device/OriginalSimpler/Player/MultiSampleMap/SampleParts/MultiSamplePart'))
    pitch_bend = round(12 * number(program, 'KeygroupPitchBendRange'))
    for group in groups:
        group['preset'] = make_sampler(group, kit, 1 if group['mute'] else voices(program), pitch_bend, simpler_template, filter_preset, templates)
        group['sampler'] = group['preset'].find('Device/MultiSampler')
        group['parts'] = group['sampler'].find('Player/MultiSampleMap/SampleParts')
        group['expected'] = []
    program_db = fader_db(program.findtext('Volume'))
    program_pan = 2 * number(program, 'Pan', .5) - 1
    zones, peaks, heard = [], {}, []
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output, prefix='.xpm2adg-') as scratch:
        assembly = Path(scratch)
        samples = KitSamples(pack, assembly, {} if catalogs is None else catalogs)
        for index, (label, zone, layer, sample) in enumerate(found):
            progress(int(95 * index / len(found)))
            low, high = (int(number(zone, field)) for field in ('LowNote', 'HighNote'))
            soft, hard = (int(number(layer, field)) for field in ('VelStart', 'VelEnd'))
            if not (0 <= low <= high <= 127 and 0 <= soft <= hard <= 127):
                raise Pending(f'{label} · 건반 또는 벨로시티 범위 오류 {low}~{high} · {soft}~{hard}')
            group = groups[member[label]]
            if group['play'] and not group['split']:
                soft, hard = 0, 127
            reverse, _ = playback_direction(layer.findtext('Direction', '0'), wave_hints(sample))
            relative, target, digest = samples.add(sample, reverse, False)
            audio = read_audio(target)
            layer = usable_range(layer, audio.frames)
            start, end, mode, clipped = zone_range(layer, audio.frames, label)
            # Measured: a negative offset delays the sample instead.
            offset = int(number(layer, 'Offset'))
            start += max(0, offset)
            if start >= end:
                raise Pending(f'{label} · Offset이 샘플보다 김')
            if reverse:
                start, end = audio.frames - 1 - end, audio.frames - 1 - start
            loop = sustain_loop(layer, start, end, sample, audio.frames, label)
            crossfade = loop_crossfade(layer, loop, start)
            if offset < 0 and not reverse:
                relative, target, digest = samples.add(sample, reverse, False, (start, -offset))
                audio, end = read_audio(target), end - offset
                loop = loop and [point - offset for point in loop]
            stat = target.stat()
            stored = int(number(layer, 'RootNote'))
            root = stored - 1 if stored else smpl_root(sample)
            cents = sum(100 * int(number(node, 'TuneCoarse')) + int(number(node, 'TuneFine'))
                        for node in (program, zone, layer)) + sample_tune(sample) + 100 * shift_keys
            semitones = (cents + 50) // 100
            gain = number(layer, 'Volume', 1)
            gain_db = program_db + fader_db(zone.findtext('Volume')) + (20 * math.log10(gain) if gain > 0 else -math.inf)
            pan = program_pan + 2 * number(zone, 'Pan', .5) - 1 + 2 * number(layer, 'Pan', .5) - 1
            if (target, start, end) not in peaks:  # velocity bands and filter parts use the same sample again
                peaks[target, start, end] = peak_db(target, audio, start, end)
            peak = gain_db + peaks[target, start, end]
            if filter_part(zone):
                gain_db += 20 * math.log10(filter_part(zone)[0])
            if number(zone, 'FilterPart') > 1:
                peak = -math.inf  # the level is that of the sound without its filter, as for the other filters

            # A fixed pitch gets one part per key, each with that key as its root.
            fixed = zone.findtext('IgnoreBaseNote') == 'True'
            roots = [(key, key, key) for key in range(low, high + 1)] if fixed else [(low, high, root)]
            for low, high, root in roots:
                part = deepcopy(part_template)
                if crossfade:  # MPC's two sides add up to one; Live would lift the middle by up to 3 dB
                    assign(group['sampler'], 'Player/UseConstPowCrossfade', 'false')
                part.set('Id', str(len(group['parts'])))
                for field, value in {
                    'Name': sample.stem, 'RootKey': root - semitones, 'Detune': cents - 100 * semitones, 'TuneScale': 100,
                    'Panorama': max(-1, min(1, pan)), 'SampleStart': start, 'SampleEnd': end,
                    'SustainLoop/Start': loop[0] if loop else start, 'SustainLoop/End': loop[1] if loop else end, 'SustainLoop/Mode': 1 if loop else 0, 'SustainLoop/Crossfade': crossfade, 'ReleaseLoop/Start': start, 'ReleaseLoop/End': end,
                    'SampleRef/DefaultDuration': audio.frames, 'SampleRef/DefaultSampleRate': audio.rate,
                    'SampleRef/LastModDate': int(stat.st_mtime),
                }.items():
                    assign(part, field, value)
                for name, bottom, top in (('KeyRange', low, high), ('VelocityRange', max(1, soft), max(1, hard))):
                    for field, value in (('Min', bottom), ('Max', top), ('CrossfadeMin', bottom), ('CrossfadeMax', top)):
                        assign(part, f'{name}/{field}', value)
                set_file_ref(part.find('SampleRef/FileRef'), output / relative, pack.reference(relative), stat.st_size)
                group['parts'].append(part)
                zones.append(dict(part=part, keys=(low, high), vel=(max(1, soft), max(1, hard)), gain=gain_db,
                                  power=10 ** (peak / 10), turn=member[label] if group['play'] else None))
                heard.append(dict(file=output / relative, start=start, end=end, loop=loop, gain=gain_db, pan=max(-1, min(1, pan)), keys=(low, high),
                                  vel=(max(1, soft), max(1, hard)), root=root, cents=cents, turn=member[label] if group['play'] else None))
                group['expected'].append((low, high, max(1, soft), max(1, hard), pack.reference(relative).as_posix(), start, end))
                rows.append(dict(Pad=label, Status='Rack', Layer=layer.get('number'), LowNote=low, HighNote=high,
                                 VelStart=soft, VelEnd=hard, RootNote=stored, LiveRoot=root - semitones,
                                 PitchCents=cents, SourceWAV=sample.name,
                                 WAV=relative.relative_to(pack.root.relative_to(output)).as_posix(), Frames=audio.frames, Hz=audio.rate,
                                 RangeSource=mode, LiveStart=start, LiveEnd=end, EndClamped=clipped, LiveReverse=reverse, LoopStart=loop[0] if loop else '', LoopEnd=loop[1] if loop else '', LoopCrossfade=crossfade or '', FixedPitch=fixed, Transpose=shift_keys,
                                 **{f: round(v, 1 if f != 'Sustain' else 6) for f, v in zip(('AttackMs', 'DecayMs', 'Sustain', 'ReleaseMs'), group['envelope'])},
                                 Voices=voices(program), PitchBend=pitch_bend, LayerPlay=group['play'][0] if group['play'] else 'Velocity', Sampler=member[label] + 1, LFO=describe_lfo(group['lfo']), SHA256=digest,
                                 Filter=' '.join(f'{f.rsplit("/")[-1]}={v}' for f, v in group['tone'].items()) if isinstance(group['tone'], dict) else group['tone'] or 'Off',
                                 KitEffects=' + '.join(effect_names), KitEffectsLeftOut=' + '.join(effects_left)))

        if program.findtext('Mono') == 'True':
            for group in groups:
                areas = [((z[0], z[1]), (z[2], z[3])) for z in group['expected']]
                everywhere = [((z[0], z[1]), (z[2], z[3])) for other in groups for z in other['expected']]
                group['silent'] = silent_areas(areas, everywhere)
            for group in groups:
                for keys, vel in group['silent']:
                    part, first = deepcopy(group['parts'][0]), group['expected'][0]
                    part.set('Id', str(len(group['parts'])))
                    assign(part, 'Name', 'Mono')
                    for name, (bottom, top) in (('KeyRange', keys), ('VelocityRange', vel)):
                        for field, value in (('Min', bottom), ('Max', top), ('CrossfadeMin', bottom), ('CrossfadeMax', top)):
                            assign(part, f'{name}/{field}', value)
                    assign(part, 'Volume', 0)
                    group['parts'].append(part)
                    group['expected'].append((*keys, *vel, *first[4:]))

        for n, group in enumerate(groups, 1):
            shift = fit_roots(group['sampler'])
            for row in rows:
                if shift and row.get('Sampler') == n:
                    row.update(LiveRoot=row['LiveRoot'] + shift, SamplerTranspose=shift)

        # The loudest key at full velocity reaches the level; the zones keep their own balance.
        loudest = loudest_note(zones)
        shift = level - 10 * math.log10(loudest) if loudest else 0
        top = max(z['gain'] for z in zones)
        used = [row for row in rows if row['Status'] == 'Rack']
        for z, row in zip(zones, used):
            assign(z['part'], 'Volume', 10 ** ((z['gain'] - top) / 20) if z['gain'] > -math.inf else 0)
            row.update(VolumeDb=round(z['gain'] + shift, 1) if z['gain'] > -math.inf else '',
                       PeakDb=round(10 * math.log10(z['power']) + shift, 1) if z['power'] else '')
        for group in groups:
            # Vol<Vel adds the boost at full velocity.
            boost = VELOCITY_BOOST * VELOCITY_SCALE * group['sensitivity']
            assign(group['sampler'], 'VolumeAndPan/Volume/Manual', max(-36, min(36, top + shift - boost)) if top > -math.inf else -36)

        rack.attrib.pop('Id', None)
        for field, value in {'UserName': kit, 'IsBranchesListVisible': 'false',
                             'Annotation': f'MPC Keygroup · {level:g} dB'}.items():
            assign(rack, f'Device/InstrumentGroupDevice/{field}', value)
        # Inserts sit in front of the program fader in MPC, so they see the kit without it.
        offset = max(-24, min(24, shift + program_db)) if program_db > -math.inf else 0
        # Where effects even out the level, a lowered fader takes their gain back. The kit then keeps
        # that fader instead of being brought up to the common level, but never ends below its level in MPC.
        lowered = min(0, max(program_db, -shift)) if program_db > -math.inf else 0
        for n, group in enumerate(groups):
            branch = deepcopy(chain)
            branch.set('Id', str(n))
            assign(branch, 'Name', kit if len(groups) == 1 else f'{kit} {n + 1}')
            own = [group['preset']]
            if 'behind' in (group['lfo'] or {}):
                control, pan = fx.wheel_pan(group['lfo']['behind'], templates)
                own = [control, group['preset'], pan]
            branch.find('DevicePresets').extend(own)
            if not alike and zone_effects[n][0]:
                branch.find('DevicePresets').extend(fx.device_presets(fx.finish(zone_effects[n][0], offset, level), templates))
            rack.find('BranchPresets').append(branch)
        effects = fx.without_trim(effects)
        if effects:
            devices = list(fx.device_presets(fx.finish(effects, offset, level, level, trim=lowered), templates))
            if len(groups) == 1:
                rack.find('BranchPresets')[0].find('DevicePresets').extend(devices)
            else:
                # Common effects follow the sum of the Samplers: one more rack around them.
                outer, branch = deepcopy(rack), deepcopy(chain)
                outer.find('BranchPresets').clear()
                branch.set('Id', '0')
                assign(branch, 'Name', kit)
                rack.set('Id', '0')
                branch.find('DevicePresets').extend([rack, *devices])
                outer.find('BranchPresets').append(branch)
                rack = outer
        for devices in rack.iter('DevicePresets'):  # Live refuses a chain with the same number twice
            for n, preset in enumerate(devices):
                preset.set('Id', str(n))
        # The file reference belongs to the outermost rack.
        drums = live.find('GroupDevicePreset')
        rack.find('PresetRef').extend(drums.find('PresetRef'))
        set_file_ref(rack.find('PresetRef/FilePresetRef/FileRef'), output / pack.adg, Path(f'{kit}.adg'))
        live.remove(drums)
        live.append(rack)

        adg = assembly / pack.adg
        adg.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(adg, 'wb') as archive:
            ET.ElementTree(live).write(archive, encoding='UTF-8', xml_declaration=True)
        with gzip.open(adg) as archive:
            reread = ET.parse(archive)
        actual = [(*(int(part.find(f'{name}/{field}').get('Value')) for name in ('KeyRange', 'VelocityRange')
                     for field in ('Min', 'Max')),
                   part.find('SampleRef/FileRef/RelativePath').get('Value'),
                   int(part.find('SampleStart').get('Value')), int(part.find('SampleEnd').get('Value')))
                  for part in reread.iter('MultiSamplePart')]
        if actual != [entry for group in groups for entry in group['expected']]:
            raise ValueError('구간 또는 샘플 참조 불일치')
        if not all((adg.parent / z[4]).is_file() or ((output / pack.adg).parent / z[4]).resolve().is_file() for z in actual):
            raise IOError('상대 경로 검증 실패')

        report = assembly / pack.report
        report.parent.mkdir(parents=True, exist_ok=True)
        with report.open('w', encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, list(dict.fromkeys(key for row in used + rows for key in row)))
            writer.writeheader()
            writer.writerows(rows)
        samples.publish()
    no_preview = preview.add(source, pack.root, pack.adg.relative_to(pack.base), lambda: preview.key_events(heard))
    progress(100)
    return output / pack.adg, problem_text(pack.adg, rows, effects_left, no_preview)
