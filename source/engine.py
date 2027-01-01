"""Convert verified XML drum playback modes to portable Live racks."""
import csv
import fx
from lang import tr
import vocal
from warp import apply_warp, detect, is_phrase, rex_points, sample_tune, wave_hints
from layout import Pack
import preview
from reverse_pcm import peak_db, read_audio
from samples import KitSamples, digest_file
import gzip
import math
from copy import deepcopy
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

class Pending(Exception):
    """Unsupported or unverified playback settings."""


class Empty(Pending):
    """A program that has no samples at all."""


# Order of the MPC 3 filter menu, 0 = Off: Low x5, High x5, Band x4, BS (band
# stop) x4, BB (band boost) x4, Model x3, Vocal x3, MPC LP, Jura LP, Iona LP.
# Vocal 1 and 2, BB 4 and 6 come from vocal.py; on drum pads only while the filter stands still. Four or more poles use 24 dB, the rest 12 dB.
FILTER_FAMILY = {**dict.fromkeys((*range(1, 6), *range(23, 26), 29, 30, 31), 'LP'),
                 **dict.fromkeys(range(6, 11), 'HP'),
                 **dict.fromkeys(range(11, 15), 'BP'),
                 **dict.fromkeys(range(15, 19), 'Notch')}
FILTER_LEFT_OUT = {**{n: f'BB (필터 {n})' for n in range(19, 23)}, 26: 'Vocal 1', 27: 'Vocal 2', 28: 'Vocal 3'}
STEEP_FILTERS = {3, 4, 5, 8, 9, 10, 12, 13, 14, 16, 17, 18}
SIMPLER_FILTER = {'LP': 0, 'HP': 1, 'BP': 2, 'Notch': 3}
# The loudest pad of a kit peaks here before effects.
DEFAULT_HEADROOM_DB = 6.0
CUTOFF_TABLE = [
    (1, 20), (10, 35), (20, 60), (30, 105), (40, 185), (50, 295),
    (60, 510), (70, 880), (80, 1540), (90, 2670), (100, 4650),
    (110, 8110), (120, 13800), (127, 20000),
]


def stands_still(pad):
    """Nothing moves the filter of this pad."""
    return not any(float(pad.findtext(field) or 0) for field in
                   ('FilterEnvAmt', 'FilterKeytrack', 'VelocityToFilter', 'VelocityToFilterEnvelope', 'AfterTouchToFilter', 'LfoCutoff'))


def assign(element, path, value):
    element.find(path).set('Value', str(value))


def cutoff_hz(raw):
    step = max(1, min(127, round(raw * 127)))
    for (start, lower), (end, upper) in zip(CUTOFF_TABLE, CUTOFF_TABLE[1:]):
        if step <= end:
            return round(lower * math.exp(math.log(upper / lower) * (step - start) / (end - start)))


# Closest Simpler slope to the MPC release (measured: exp(-2t), zero at the end).
MPC_SLOPE = 0.38


# Live resonance with the same peak as the MPC one, which rises much faster.
RESONANCE_STEPS = (0, .05, .1, .2, .35, .5, .75, 1)
RESONANCE = {'12': (0, .15, .275, .43, .565, .645, .725, .785), '24': (.15, .345, .435, .55, .63, .675, .75, .805),
             'MPC': (.2, .345, .48, .625, .725, .79, .885, .945)}
MPC_FILTER, NO_RESONANCE = 29, (1, 6, 23, 25, 30, 31)


def live_resonance(kind, resonance, steep):
    if kind in NO_RESONANCE:
        return 0
    curve = RESONANCE['MPC' if kind == MPC_FILTER else '24' if steep else '12']
    n = next(n for n in range(1, len(RESONANCE_STEPS)) if resonance <= RESONANCE_STEPS[n])
    lower, upper = RESONANCE_STEPS[n - 1], RESONANCE_STEPS[n]
    return round(curve[n - 1] + (curve[n] - curve[n - 1]) * (resonance - lower) / (upper - lower), 3)


def resonant_cutoff(hz, family, resonance):
    """Near the open end a resonant MPC filter lifts everything above 10 kHz, which Live does with a lower cutoff.

    Measured with resonance .1 to 1 on three filters, 2026-12-25: 16.75 kHz comes within 1 dB up to 17.5 kHz.
    """
    return min(hz, round(20000 - 3250 * min(1, resonance / .1))) if family == 'LP' and resonance else hz


def envelope_ms(raw):
    # MPC 3 display values: 0 stays 0, otherwise 30000 ** raw (1 ms to 30 s).
    raw = float(raw or 0)
    if not 0 <= raw <= 1:
        raise Pending(f'엔벌로프 범위 오류 {raw}')
    return 30000 ** raw if raw else 0


# MPC 2.10 replaced OneShot by the Sample Play menu number: 0 One-Shot, 1 Note-Off, 2 Note-On, 3 Toggle.
TRIGGER_MODES = {'0': False, '2': True}


def plays_note_on(pad, label):
    one_shot, trigger = pad.findtext('OneShot'), pad.findtext('TriggerMode')
    if one_shot is None and trigger in TRIGGER_MODES:
        return TRIGGER_MODES[trigger]
    if one_shot not in ('True', 'False') or trigger not in (None, '0'):
        raise Pending(f'{label} · OneShot={one_shot} · TriggerMode={trigger} 미지원')
    return one_shot == 'False'


def note_on_envelope(pad, label, short_hold=0):
    """Attack, decay, sustain, release. A hold of up to short_hold ms joins the decay."""
    sustain = float(pad.findtext('VolumeSustain') or 0)
    if not 0 <= sustain <= 1:
        raise Pending(f'{label} · 서스테인 범위 오류 {sustain}')
    # Simpler has no hold stage. At full sustain the level stays up either way, so hold changes nothing.
    attack, decay, release = (envelope_ms(pad.findtext('Volume' + field)) for field in ('Attack', 'Decay', 'Release'))
    if float(pad.findtext('VolumeHold') or 0) and sustain < 1:
        hold = envelope_ms(pad.findtext('VolumeHold'))
        if hold > short_hold:
            raise Pending(f'{label} · Note-On Hold 미지원')
        decay += hold
    return attack, decay, sustain, release


FADE_LIMIT_MS = 2000
FADE_GAP_MS = 5
# MPC's decay into the sample end falls like (1 - t)^2, Simpler's fade like 1 - t.
# A straight fade over 70 % of the time stays close to it; MPC is 21 dB down there.
FADE_SHAPE = .7


def one_shot_envelope(pad, start, end, rate, ratio, shape=True):
    """Fit the MPC one-shot envelope to Simpler fades: fade in, fade out, last frame.

    VolumeDecayType False decays right after attack and hold, so the pad falls
    silent there. True decays into the end of the sample. In AHDS mode only a
    zero sustain falls silent; other sustain levels keep playing.
    shape shortens a decay into the end to follow MPC's curve; loops keep their whole length.
    """
    attack, hold, decay = (envelope_ms(pad.findtext('Volume' + field)) for field in ('Attack', 'Hold', 'Decay'))
    from_start = pad.findtext('VolumeDecayType', 'True') == 'False'
    if pad.findtext('VolumeADEnvelope', 'True') == 'False':
        from_start = float(pad.findtext('VolumeSustain') or 0) < .01
        if not from_start:
            decay = 0
    per_ms = rate * ratio / 1000
    length = (end - start + 1) / per_ms
    if from_start:
        last = start + max(1, round((attack + hold + decay) * per_ms)) - 1
        if last < end:
            # The region now ends with the decay, so what the hold does not leave free comes out of the fade.
            end = last
            length = attack + decay + min(hold, FADE_GAP_MS)
        else:
            length -= hold
    # Simpler plays 6 dB down from the first sample when the fades cover the whole region
    # (measured in Live, 2026-12-24), so a little of it stays free.
    decay = min(decay, max(0, length - attack - min(FADE_GAP_MS, length / 10)))
    cut = (1 - FADE_SHAPE) * decay
    if shape and not from_start and cut >= FADE_GAP_MS:
        end -= round(cut * per_ms)
        decay *= FADE_SHAPE
    return min(attack, FADE_LIMIT_MS), min(decay, FADE_LIMIT_MS), end


# MPC faders give 40*log10(v/0.708) for programs and pads and 20*log10(v) for layers
# (measured on 210 pads of ten kits, 2026-12-24).
FADER_UNITY = .707946

# MPC gives 20*log10(velocity/127). Simpler's Vol<Vel moves the volume evenly in dB; at .28 it stays
# within 1.6 dB of that from velocity 40 up. At full velocity it adds 22.8 dB times the setting.
VELOCITY_SCALE, VELOCITY_BOOST = .28, 22.8

# ZonePlay in MPC; Cycle and Random ignore the velocity ranges of the layers.
LAYER_PLAY = {'0': 'Cycle', '1': 'Velocity', '2': 'Random'}
ROUND_ROBIN = {'Cycle': 0, 'Random': 2}  # Live's Forward and Other: MPC never repeats the last layer


# Why an effect is left out; anything else has no counterpart in Live.
EFFECT_REASON = {'필터 애프터터치': 'MPC에서도 패드로 누를 때만 움직여서 뺌', '필터 엔벌로프 벨로시티': '벨로시티 100 기준으로 고정', '필터 어택 벨로시티': '벨로시티 100 기준으로 고정',
                 '샘플 지연': '늦게 시작하는 레이어를 바로 시작함', 'LFO 음정 폭': 'Live 한계인 7반음까지만 옮김', 'LFO 필터 폭': 'Live 한계까지만 옮김', 'LFO Random 모양': '가장 가까운 Sample & Hold로 옮김', 'LFO 속도': 'Live 한계인 30 Hz로 옮김',
                 'LFO 박자 1/16D': '가까운 1/8T로 바꿈', '휠 LFO 일부': 'Live 휠은 두 곳만 움직여서 약한 쪽을 뺌',
                 '랜덤': '아직 옮기지 않아서 뺌', '포르타멘토': '아직 옮기지 않아서 뺌',
                 'XYFX': 'MPC 터치 화면 전용이라 뺌',
                 'Lo-Fi 일부': '클립, 정류, 노이즈, LFO, 엔벨로프는 빼고 옮김',
                 '리버브 게이트': '게이트는 빼고 리버브만 옮김', 'AIR Filter 드라이브': '드라이브는 빼고 옮김', 'AIR Talk Box 모음': '약하게 칠 때 모음이 바뀌는 것만 뺌', '필터 스윕 폭': 'Live 한계까지만 옮김', '딜레이 박자': 'Live에 없는 길이라 절반이나 두 배로 옮김', 'Filter Gate 패턴 세기': '모든 스텝을 같은 세기로 옮김',
                 'Mother Ducker': '신호를 줄 패드가 없어서 뺌', fx.KEY_INPUT: '신호를 줄 패드가 없어서 뺌'}


def problem_text(adg, rows, kit_left, no_preview=''):
    """'Drums/Kit.adg · (A13 Vocal 1 [...], reason)' for what differs from MPC; empty for a clean kit."""
    found = []
    for row in rows:
        if row['Status'] == 'Missing':
            found.append((row['Pad'], row['SourceWAV'], 'WAV 파일이 없어서 비움'))
        if row.get('FilterLeftOut'):
            name, *values = row['FilterLeftOut'].split(' [', 1)  # 'Vocal 1 [Cutoff 89 Reso 10]'
            found.append((row['Pad'], ' ['.join([tr(name), *values]), '비슷한 Live 필터가 없어서 끔'))
        for name in filter(None, (row.get('EffectsLeftOut') or '').split(' + ')):
            found.append((row['Pad'], tr(name), EFFECT_REASON.get(name, 'Live로 옮길 수 없어서 뺌')))
    found += [('킷 전체', tr(name), EFFECT_REASON.get(name, 'Live로 옮길 수 없어서 뺌')) for name in kit_left]
    if no_preview:
        found.append(('킷 전체', tr('프리뷰'), f'만들지 못함: {tr(no_preview)}'))
    if not found:
        return ''
    # Layers of one pad repeat its filter and effects.
    return ' · '.join([adg.as_posix(), *(f'({tr(place)} {what}, {tr(why)})' for place, what, why in dict.fromkeys(found))])


def fader_db(value):
    value = float(value)
    return 40 * math.log10(value / FADER_UNITY) if value > 0 else -math.inf


def round_robin(simpler, play):
    """Turn a Simpler into a Sampler that plays its zones in turn. Both store the same fields."""
    simpler.tag = 'MultiSampler'
    assign(simpler, 'Globals/IsSimpler', 'false')
    assign(simpler, 'Player/MultiSampleMap/RoundRobin', 'true')
    assign(simpler, 'Player/MultiSampleMap/RoundRobinMode', ROUND_ROBIN[play])


def set_file_ref(ref, path, relative, size=0):
    for field, value in {
        'Path': path.as_posix(), 'RelativePath': relative.as_posix(),  # Live writes slashes on Windows too
        'RelativePathType': 1,
        'OriginalFileSize': size, 'OriginalCrc': 0, 'LivePackId': '', 'LivePackName': '',
    }.items():
        assign(ref, field, value)


def assigned_name(layer):
    # Preserve real trailing spaces in filenames.
    name = layer.findtext('SampleName') or ''
    if name.strip():
        return name
    file = (layer.findtext('SampleFile') or '').strip().replace(chr(92), '/')
    if not file:
        return ''
    if Path(file).suffix.lower() != '.wav':
        raise Pending(f'지원하지 않는 샘플 · {file}')
    return Path(file).stem


def playback_range(layer, frames, label):
    # All keeps a dormant Pad interval in the XPM even when playing the full WAV.
    if (layer.findtext('SliceIndex') or '').strip() == '128':
        return 0, frames - 1, 'All', False
    for prefix in ('Slice', 'Sample'):
        start, end = (int((layer.findtext(prefix + field) or '').strip() or 0)
                      for field in ('Start', 'End'))
        if not start and not end:
            continue
        if not 0 <= start < frames or end < 0 or (end and end < start):
            raise Pending(f'{label} · 구간 오류 {prefix} {start}~{end} / {frames}프레임')
        last = min(end, frames - 1) if end else frames - 1
        return start, last, prefix, end >= frames
    return 0, frames - 1, 'Full', False


def playback_direction(direction, hints):
    # MPC audition: with matched slic/phrs metadata, both All and Pad play
    # the phrase forward. Removing the pair restores the layer direction.
    if direction == '1' and hints[1] > 0:
        return False, 'REXPhrase'
    return direction == '1', 'XPM'


def phrase_pads(pads, files):
    """Pads whose every layer plays four or more bars of a non-drum loop."""
    found, assigned = set(), 0
    for pad in pads:
        layers = [layer for layer in pad.findall('Layers/Layer') if assigned_name(layer)]
        matches = [files.get(assigned_name(layer).casefold(), []) for layer in layers]
        if not any(matches):
            continue
        assigned += 1
        warp = pad.findtext('WarpTempo') if pad.findtext('WarpEnable') == 'True' else ''
        for layer, match in zip(layers, matches):
            if len(match) != 1:
                break
            audio = read_audio(match[0])
            start, end, _, _ = playback_range(layer, audio.frames, '구절 확인')
            if not is_phrase(match[0], (end - start + 1) / audio.rate, warp):
                break
        else:
            found.add(int(pad.get('number')))
    # A kit made only of phrases stays playable.
    return found if len(found) < assigned else set()


def wrap_kit(live, devices, rack_template, chain_template, kit):
    """Put the Drum Rack and the whole-kit effects in one Instrument Rack chain."""
    drums = live.find('GroupDevicePreset')
    outer, chain = deepcopy(rack_template), deepcopy(chain_template)
    outer.attrib.pop('Id', None)
    chain.set('Id', '0')
    assign(outer, 'Device/InstrumentGroupDevice/UserName', kit)
    assign(outer, 'Device/InstrumentGroupDevice/IsBranchesListVisible', 'false')
    assign(chain, 'Name', kit)
    # The file reference belongs to the outermost rack.
    outer.find('PresetRef').extend(drums.find('PresetRef'))
    drums.find('PresetRef').clear()
    drums.find('Device/DrumGroupDevice/LastPresetRef/Value').clear()
    drums.set('Id', '0')
    chain.find('DevicePresets').extend([drums, *devices])
    outer.find('BranchPresets').append(chain)
    live.remove(drums)
    live.append(outer)


def build(source, output, separate=False, level=-DEFAULT_HEADROOM_DB, progress=lambda n: None, expansion=None, on_conflict=None, catalogs=None,
          auto_warp=True):
    source = Path(source).resolve(strict=True)
    output = Path(output).resolve()
    if source.suffix.lower() != '.xpm' or not -36 <= level <= 0:
        raise ValueError('XPM 파일과 출력 레벨을 확인해 줘')
    raw = source.read_bytes()
    if raw.startswith(b'\x1f\x8b'):
        raise Pending('압축 XPM · MPC 3 형식 미지원')
    program = ET.fromstring(raw).find('Program')
    if program is None or not program.get('type'):
        raise ValueError('XPM Program 정보 없음')
    if program.get('type') != 'Drum':
        raise Pending(f"{program.get('type')} · XML Drum만 지원")
    kit = source.stem
    if kit in ('', '.', '..') or kit.startswith('.'):
        raise ValueError('사용할 수 없는 킷 이름')
    pack = Pack(source, output, expansion, kit, on_conflict)
    notes = {int(n.get('number')): n.findtext('Note') for n in program.findall('PadNoteMap/PadNote')}
    files = {}
    for sample in source.parent.iterdir():
        if sample.suffix.lower() == '.wav' and not sample.name.startswith('._'):
            files.setdefault(sample.stem.casefold(), []).append(sample)

    with gzip.open(Path(__file__).with_name('templates.gz')) as preset:
        live, drum_template, simpler_template, rack_template, chain_template, filter_preset = ET.parse(preset).getroot()
    effects = fx.load_templates()
    document = ET.ElementTree(live)
    group = live.find('GroupDevicePreset')
    branches = group.find('BranchPresets')
    rack = group.find('Device/DrumGroupDevice')
    assign(rack, 'UserName', kit)
    assign(rack, 'Annotation', f'MPC Drum · {level:g} dB · Warp settings in Reports')
    for ref in (group.find('PresetRef/FilePresetRef/FileRef'),
                rack.find('LastPresetRef/Value/FilePresetRef/FileRef')):
        set_file_ref(ref, output / pack.adg, Path(f'{kit}.adg'))

    kit_effects, kit_names, kit_left = fx.convert(program)
    program_db = fader_db(program.findtext('Volume'))
    rows = []
    volumes, chains = [], []
    zones, boosts, samplers, heard = {}, {}, {}, []
    expected = {}
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output, prefix='.xpm2adg-') as scratch:
        assembly = Path(scratch)
        samples = KitSamples(pack, assembly, {} if catalogs is None else catalogs)
        pads = program.findall('Instruments/Instrument')
        phrases = phrase_pads(pads, files) if separate else set()
        seen = set()
        # Pads that can feed a ducker: they need a sample and a chain in the rack.
        keys = {fx.key_bus(pad) for pad in pads if int(pad.get('number')) not in phrases and
                any(assigned_name(layer).casefold() in files for layer in pad.findall('Layers/Layer') if assigned_name(layer))} - {None}
        key_chains = {}
        for pos, pad in enumerate(pads):
            progress(int(95 * pos / len(pads)))
            number = int(pad.get('number'))
            if number in seen or not 1 <= number <= 128:
                raise ValueError(f'패드 번호 오류 · {number}')
            seen.add(number)
            label = f'{chr(65 + (number - 1) // 16)}{(number - 1) % 16 + 1:02}'
            midi = (36 + number - 1) % 128
            layers = [layer for layer in pad.findall('Layers/Layer') if assigned_name(layer)]
            if not layers:
                rows.append({'Pad': label, 'LiveMIDI': midi, 'Status': 'Empty', 'PadNoteMap': notes.get(number)})
                continue
            # A WAV absent from the pack is silent in MPC too: skip only that layer.
            missing = [layer for layer in layers if assigned_name(layer).casefold() not in files]
            for layer in missing:
                rows.append({'Pad': label, 'LiveMIDI': midi, 'Status': 'Missing', 'PadNoteMap': notes.get(number),
                             'Layer': layer.get('number'), 'SourceWAV': assigned_name(layer)})
            layers = [layer for layer in layers if layer not in missing]
            if not layers:
                continue

            filter_type = int(pad.findtext('FilterType'))
            family = FILTER_FAMILY.get(filter_type)
            frequency = cutoff_hz(float(pad.findtext('Cutoff'))) if family else None
            resonance = float(pad.findtext('Resonance'))
            if family and not 0 <= resonance <= 1:
                raise Pending(f'{label} · 레조넌스 범위 오류 {resonance}')
            filter_left, vocal_devices = '', []
            if filter_type in vocal.STILL and 0 <= resonance <= 1 and stands_still(pad):
                vocal_devices = vocal.vocal_filter(filter_type, float(pad.findtext('Cutoff')), resonance)
            elif filter_type and not family:
                # The MPC values, to set a filter by hand.
                filter_left = (f"{FILTER_LEFT_OUT.get(filter_type, f'필터 {filter_type}')} "
                               f"[Cutoff {round(127 * float(pad.findtext('Cutoff')))} Reso {round(127 * resonance)}]")
            pad_db = program_db + fader_db(pad.findtext('Volume'))
            sensitivity = float(pad.findtext('VelocitySensitivity'))
            pad_pan = 2 * float(pad.findtext('Pan')) - 1
            choke = int(pad.findtext('MuteGroup'))
            layer_play = LAYER_PLAY.get(pad.findtext('ZonePlay')) if len(layers) > 1 else 'Velocity'
            if layer_play is None:
                raise Pending(f'{label} · ZonePlay 미지원')
            rotate = layer_play != 'Velocity'  # one layer per hit, whatever the velocity
            phrase = number in phrases
            note_on = plays_note_on(pad, label)
            envelope = note_on_envelope(pad, label) if note_on else ('', '', '', '')

            branch = deepcopy(drum_template)
            branch.set('Id', str(len(branches)))
            names = [assigned_name(layer).split('-', 2)[-1] for layer in layers]
            assign(branch, 'Name', f'{label} ' + ' + '.join(names))
            assign(branch, 'ZoneSettings/ReceivingNote', 128 - midi)
            assign(branch, 'ZoneSettings/ChokeGroup', choke)
            assign(branch, 'MixerPreset/AbletonDevicePreset/Device/AudioBranchMixerDevice/Volume/Manual', 1)
            devices = branch.find('DevicePresets')
            devices.clear()
            pad_effects, effect_names, effects_left = fx.convert(pad, keys)
            pad_effects = vocal_devices + pad_effects  # MPC filters before the inserts
            layered = len(layers) > 1 and not rotate
            layer_rack = deepcopy(rack_template) if layered else None
            if layered:
                devices.append(layer_rack)

            for index, layer in enumerate(layers):
                slice_index = (layer.findtext('SliceIndex') or '').strip()
                if slice_index not in ('128', '129'):
                    raise Pending(f'{label} · SliceIndex {slice_index} 미지원')
                direction = layer.findtext('Direction')
                if direction not in ('0', '1'):
                    raise Pending(f'{label} · Direction={direction} 미지원')
                required = {
                    'Loop': 'False', 'Offset': '0',
                    'Active': 'True', 'Mute': 'False',
                }
                # MPC 2.10 dropped Mute and Loop; SliceLoop is what remains of the latter.
                absent = {'Mute': 'False', 'Loop': 'False' if layer.findtext('SliceLoop') == '0' else None}
                for field, value in required.items():
                    found = layer.findtext(field, absent.get(field))
                    if found != value:
                        raise Pending(f'{label} · {field}={found} 미지원')
                low, high = (0, 127) if rotate else (int(layer.findtext(field)) for field in ('VelStart', 'VelEnd'))
                if not 0 <= low <= high <= 127:
                    raise Pending(f'{label} · 벨로시티 범위 오류 {low}~{high}')
                name = assigned_name(layer)
                matches = files.get(name.casefold(), [])
                if len(matches) != 1:
                    raise ValueError(f'{label} · 동명 WAV 중복 · {name}')
                sample = matches[0]
                if 'first hit' in str(sample.resolve()).casefold():
                    raise Pending(f'{label} · First Hit 사용 제외')
                chunks = {}
                hints = wave_hints(sample, chunks)
                reverse, direction_source = playback_direction(direction, hints)
                relative, target, digest = samples.add(sample, reverse, phrase)
                stat = target.stat()
                audio = read_audio(target)
                frames, rate = audio.frames, audio.rate
                start, end, mode, clipped = playback_range(layer, frames, label)
                if reverse:
                    start, end = frames - 1 - end, frames - 1 - start
                cents = sum(100 * int(node.findtext('TuneCoarse')) + int(node.findtext('TuneFine'))
                            for node in (program, pad, layer)) + sample_tune(sample)
                warp = pad.findtext('WarpTempo') if pad.findtext('WarpEnable') == 'True' else ''
                live_mode, bpm, reason = ('Off', '', 'Separated' if phrase else 'Disabled')
                # One-shot determines playback, not whether the audio follows tempo.
                points, fallback = None, ''
                if auto_warp and not phrase and not rotate:  # Sampler cannot warp
                    live_mode, bpm, reason = detect(sample, (end-start+1)/rate, warp, hints, cents)
                    if chunks:
                        if start or end != frames - 1:
                            fallback = 'PartialRange'
                        else:
                            points, fallback = rex_points(chunks, frames, rate)
                            if points:
                                reason = 'REXMarkers'
                fade_in = fade_out = 0
                if not note_on and not phrase:
                    # Warp keeps the length; without it the pitch changes the speed.
                    ratio = 1 if live_mode != 'Off' else 2 ** (cents / 1200)
                    fade_in, fade_out, end = one_shot_envelope(pad, start, end, rate, ratio,
                                                              live_mode == 'Off' and not rotate)
                rows.append(dict(Pad=label, LiveMIDI=midi, Status='Phrase' if phrase else 'Rack',
                                 PadNoteMap=notes.get(number), SliceIndex=slice_index,
                                 SliceStart=layer.findtext('SliceStart'), SliceEnd=layer.findtext('SliceEnd'),
                                 SampleStart=layer.findtext('SampleStart'), SampleEnd=layer.findtext('SampleEnd'),
                                 RangeSource=mode, LiveStart=start, LiveEnd=end, EndClamped=clipped,
                                 PlayFrames=end-start+1, PlaySeconds=round((end-start+1)/rate, 6),
                                 Layer=layer.get('number', index + 1), WAV=relative.relative_to(pack.root.relative_to(output)).as_posix(), Frames=frames, Hz=rate,
                                 Seconds=round(frames / rate, 6), PitchCents=cents, Choke=choke,
                                 Direction=direction, SourceWAV=sample.name,
                                 Format='Float' if audio.tag == 3 else 'PCM', Bits=audio.bits,
                                 LiveFilter=family or (('Vocal' if filter_type in vocal.FORMANTS else 'BB') if vocal_devices else 'Off'), FilterSlope=(24 if filter_type in STEEP_FILTERS else 12) if family else '',
                                 FilterType=filter_type, CutoffHz=frequency, Resonance=resonance, FilterLeftOut=filter_left,
                                 LayerPlay=layer_play, VelStart=low, VelEnd=high, PlayMode='NoteOn' if note_on else 'OneShot', AttackMs=envelope[0], DecayMs=envelope[1],
                                 Sustain=envelope[2], ReleaseMs=envelope[3], FadeInMs=round(fade_in, 1), FadeOutMs=round(fade_out, 1),
                                 Effects=' + '.join(effect_names), EffectsLeftOut=' + '.join(effects_left),
                                 KitEffects=' + '.join(kit_names), KitEffectsLeftOut=' + '.join(kit_left),
                                 MPCWarpBPM=warp, LiveWarp=live_mode, LiveBPM=bpm, WarpReason=reason,
                                 REXBeats=points[-2][1] if points else '', REXFallback=fallback,
                                 LiveReverse=reverse, DirectionSource=direction_source, SHA256=digest))
                if phrase:
                    continue
                semitones = (cents + 50) // 100
                if rotate and index:
                    # All layers of the pad are zones of one Sampler.
                    part = deepcopy(first_part)
                    part.set('Id', str(index))
                    simpler.find('Player/MultiSampleMap/SampleParts').append(part)
                    fresh = False
                else:
                    preset = deepcopy(simpler_template)
                    simpler = preset.find('Device/OriginalSimpler')
                    part = simpler.find('Player/MultiSampleMap/SampleParts/MultiSamplePart')
                    first_part, fresh = deepcopy(part), True
                    assign(simpler, 'UserName', names[index])
                    assign(simpler, 'VolumeAndPan/VolumeVelScale/Manual', VELOCITY_SCALE * sensitivity)
                    if rotate:
                        round_robin(simpler, layer_play)
                if rotate:
                    assign(part, 'RootKey', 60 - semitones)
                    assign(part, 'Detune', cents - semitones * 100)
                else:
                    assign(simpler, 'Pitch/TransposeKey/Manual', semitones)
                    assign(simpler, 'Pitch/TransposeFine/Manual', cents - semitones * 100)
                if family and fresh:
                    assign(simpler, 'Filter/IsOn/Manual', 'true')
                    new_filter = deepcopy(filter_preset)
                    assign(new_filter, 'Type/Manual', SIMPLER_FILTER[family])
                    assign(new_filter, 'Slope/Manual', str(filter_type in STEEP_FILTERS).lower())
                    assign(new_filter, 'Freq/Manual', resonant_cutoff(frequency, family, 0 if filter_type in NO_RESONANCE else resonance))
                    # Drum pads without resonance stay as the user approved them, though some MPC filters peak a little at 0.
                    assign(new_filter, 'Res/Manual', live_resonance(filter_type, resonance, filter_type in STEEP_FILTERS) if resonance else 0)
                    simpler.find('Filter/Slot/Value').append(new_filter)
                if note_on:
                    # Classic follows note-off; One-Shot ignores the ADSR.
                    attack, decay, sustain, release = envelope
                    assign(simpler, 'Globals/PlaybackMode', 0)
                    assign(simpler, 'Globals/NumVoices', 0)
                    for field, value in {'AttackTime': max(0.1, attack), 'DecayTime': max(1, decay),
                                         'SustainLevel': sustain, 'ReleaseTime': max(1, release),
                                         'DecaySlope': MPC_SLOPE, 'ReleaseSlope': MPC_SLOPE}.items():
                        assign(simpler, f'VolumeAndPan/Envelope/{field}/Manual', value)
                elif rotate:
                    # Sampler has no One-Shot mode; the template's 60 s release plays to the end. It has no fade-out.
                    assign(simpler, 'VolumeAndPan/Envelope/AttackTime/Manual', max(.1, fade_in))
                else:
                    assign(simpler, 'VolumeAndPan/OneShotEnvelope/FadeInTime/Manual', fade_in)
                    assign(simpler, 'VolumeAndPan/OneShotEnvelope/FadeOutTime/Manual', fade_out)
                assign(part, 'Name', sample.stem)
                if live_mode != 'Off':
                    apply_warp(part, live_mode, bpm, frames/rate, points)
                # Snap may pull the end in, under the fade.
                if start or end != frames - 1 or fade_out:
                    assign(simpler, './/Snap/Manual', 'false')
                for prefix in ('Sample', 'SustainLoop/', 'ReleaseLoop/'):
                    assign(part, prefix + 'Start', start)
                    assign(part, prefix + 'End', end)
                for field, value in {'DefaultDuration': frames, 'DefaultSampleRate': rate,
                                     'LastModDate': int(stat.st_mtime)}.items():
                    assign(part, 'SampleRef/' + field, value)
                set_file_ref(part.find('SampleRef/FileRef'), output / relative, pack.reference(relative), stat.st_size)
                layer_gain = float(layer.findtext('Volume'))
                layer_pan = 2 * float(layer.findtext('Pan')) - 1
                gain_db = pad_db + 20 * math.log10(layer_gain) if layer_gain else -math.inf
                volumes.append((part if rotate else simpler, rows[-1], gain_db, gain_db + peak_db(target, audio, start, end)))
                if low <= 100 <= high and not (rotate and index):
                    heard.append(dict(pad=number, file=output / relative, start=start, end=end, gain=gain_db, pan=max(-1, min(1, pad_pan + layer_pan)),
                                      cents=0 if live_mode != 'Off' else cents, seconds=(end - start + 1) / rate))
                zones[label] = zones.get(label, []) + [(low, high)]
                boosts[label] = VELOCITY_BOOST * VELOCITY_SCALE * sensitivity
                if rotate:
                    samplers[label] = simpler
                    assign(simpler, 'VolumeAndPan/Panorama/Manual', pad_pan)
                    assign(part, 'Panorama', max(-1, min(1, layer_pan)))
                else:
                    assign(simpler, 'VolumeAndPan/Panorama/Manual', max(-1, min(1, pad_pan + layer_pan)))
                if layered:
                    chain = deepcopy(chain_template)
                    chain.set('Id', str(index))
                    assign(chain, 'Name', names[index])
                    for field, value in {'Min': max(1, low), 'Max': max(1, high), 'CrossfadeMin': max(1, low), 'CrossfadeMax': max(1, high)}.items():
                        assign(chain, f'ZoneSettings/VelocityRange/{field}', value)
                    chain.find('DevicePresets').append(preset)
                    layer_rack.find('BranchPresets').append(chain)
                elif fresh:
                    devices.append(preset)
                expected.setdefault(midi, []).append((pack.reference(relative).as_posix(), start, end))
            if not phrase:
                chains.append((label, devices, pad_effects))
                if fx.key_bus(pad) in keys:
                    key_chains.setdefault(fx.key_bus(pad), (label, len(branches)))
                branches.append(branch)

        if all(row['Status'] in ('Empty', 'Missing') for row in rows):
            if any(row['Status'] == 'Missing' for row in rows):
                raise ValueError('할당된 WAV가 모두 없음')
            raise Empty('빈 프로그램')

        # Keep the kit's own pad balance and move the whole kit to the target peak.
        # Layers sound together but rarely peak together: add their power.
        # Even four equal layers in phase stay at 0 dB with the default level.
        pad_levels = {}
        for _, row, _, peak in volumes:
            pad_levels.setdefault(row['Pad'], []).append(10 ** (peak / 10))
        pad_peaks = {}
        for label, powers in pad_levels.items():
            together = ([[power] for power in powers] if label in samplers else
                        [[power for power, (low, high) in zip(powers, zones[label]) if low <= start <= high]
                         for start, _ in zones[label]])
            pad_peaks[label] = max(map(sum, together))
        loudest = max(pad_peaks.values(), default=0)
        shift = level - 10 * math.log10(loudest) if loudest else 0
        top = {}
        for _, row, gain_db, _ in volumes:
            top[row['Pad']] = max(top.get(row['Pad'], -math.inf), gain_db)
        for target, row, gain_db, peak in volumes:
            label = row['Pad']
            volume = max(-36, min(36, gain_db + shift)) if gain_db > -math.inf else gain_db
            if label in samplers:
                # The zones keep the balance between the layers, the Sampler carries the pad's level.
                assign(target, 'Volume', 10 ** ((gain_db - top[label]) / 20) if gain_db > -math.inf else 0)
                target, knob = samplers[label], max(-36, min(36, top[label] + shift)) if top[label] > -math.inf else -36
            else:
                knob = volume
            # A hit at full velocity adds the boost, so that hit reaches the level.
            assign(target, 'VolumeAndPan/Volume/Manual', max(-36, knob - boosts[label]) if knob > -math.inf else knob)
            row.update(VolumeDb=round(volume, 1), PeakDb=round(peak + volume - gain_db, 1) if peak > -math.inf else '')

        # Effects see the MPC level moved by the shift: gain_db is what MPC gives.
        inputs = {}
        for _, row, gain_db, peak in sorted((v for v in volumes if v[3] > -math.inf), key=lambda v: v[3]):
            inputs[row['Pad']] = max(-24, min(24, shift)), 10 * math.log10(pad_peaks[row['Pad']]) + shift
        sources = {}
        for bus, (label, chain) in key_chains.items():
            offset, peak = inputs.get(label, (0, level))
            sources[bus] = offset, chain, peak
        for label, devices, pad_effects in chains:
            devices.extend(fx.device_presets(fx.finish(pad_effects, *inputs.get(label, (0, level)), keys=sources), effects))
        if kit_effects:
            kit_effects = fx.finish(kit_effects, *max(inputs.values(), key=lambda v: v[1], default=(0, level)), level)
            wrap_kit(live, fx.device_presets(kit_effects, effects), rack_template, chain_template, kit)

        adg = assembly / pack.adg
        adg.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(adg, 'wb') as archive:
            document.write(archive, encoding='UTF-8', xml_declaration=True)
        with gzip.open(adg) as archive:
            reread = ET.parse(archive)
        actual = {}
        for branch in reread.iter('DrumBranchPreset'):
            midi = 128 - int(branch.find('ZoneSettings/ReceivingNote').get('Value'))
            if not 0 <= midi < 128 or midi in actual:
                raise ValueError('MIDI 검증 실패')
            actual[midi] = [
                (part.find('SampleRef/FileRef/RelativePath').get('Value'),
                 int(part.find('SampleStart').get('Value')), int(part.find('SampleEnd').get('Value')))
                for part in branch.iter('MultiSamplePart')
            ]
            if not all((adg.parent / rel).is_file() or
                       ((output / pack.adg).parent / rel).resolve().is_file() for rel, _, _ in actual[midi]):
                raise IOError('상대 경로 검증 실패')
        if not expected and any(r['Status'] == 'Missing' for r in rows):
            raise ValueError('할당된 WAV가 모두 없음')
        if not expected or actual != expected:
            raise ValueError('랙이 비어 있거나 샘플 참조 불일치')

        report_file = assembly / pack.report
        report_file.parent.mkdir(parents=True, exist_ok=True)
        with report_file.open('w', encoding='utf-8-sig', newline='') as report:
            columns = ('Pad', 'LiveMIDI', 'Status', 'PadNoteMap', 'SliceIndex', 'Layer', 'WAV', 'Frames', 'Hz', 'Seconds',
                       'SliceStart', 'SliceEnd', 'SampleStart', 'SampleEnd', 'RangeSource',
                       'LiveStart', 'LiveEnd', 'EndClamped', 'PlayFrames', 'PlaySeconds',
                       'PitchCents', 'Choke', 'Direction', 'SourceWAV', 'Format', 'Bits', 'LiveFilter', 'FilterSlope', 'FilterType', 'CutoffHz', 'Resonance', 'FilterLeftOut',
                       'LayerPlay', 'VelStart', 'VelEnd', 'PlayMode', 'AttackMs', 'DecayMs', 'Sustain', 'ReleaseMs', 'FadeInMs', 'FadeOutMs', 'VolumeDb', 'PeakDb', 'Effects', 'EffectsLeftOut', 'KitEffects', 'KitEffectsLeftOut', 'MPCWarpBPM',
                       'LiveWarp', 'LiveBPM', 'WarpReason', 'REXBeats', 'REXFallback', 'LiveReverse', 'DirectionSource', 'SHA256')
            writer = csv.DictWriter(report, columns)
            writer.writeheader()
            writer.writerows(rows)
        samples.publish()
    no_preview = preview.add(source, pack.root, pack.adg.relative_to(pack.base), lambda: preview.drum_events(heard))
    progress(100)
    return output / pack.adg, problem_text(pack.adg, rows, kit_left, no_preview)
