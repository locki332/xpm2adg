from unittest.mock import patch
import csv
import gzip
import json
import math
import struct
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET
from pathlib import Path

import fx
from engine import Pending, build, envelope_ms, one_shot_envelope, plays_note_on
from reverse_pcm import peak_db, read_audio
from test_gui import SG
from warp import is_phrase, sample_tune, tempo_fallback


def write_wav(path, seconds, tune=None, root=60):
    with wave.open(str(path), 'wb') as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(44100)
        f.writeframes(b'\1\0' * round(seconds * 44100))
    if tune:
        body = struct.pack('<9I', 0, 0, 0, 60, 0, 0, 0, 1, 8) + bytes(24)
        body += bytes([2, 0, root]) + struct.pack('<bb', *tune) + bytes(3)
        data = path.read_bytes() + b'smpl' + struct.pack('<I', len(body)) + body
        path.write_bytes(data[:4] + struct.pack('<I', len(data) - 8) + data[8:])


class V18(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.src = self.home / 'source'
        self.src.mkdir()

    def convert(self, name='Pad', seconds=1, tune=None, layer=None, **fields):
        write_wav(self.src / f'{name}.wav', seconds, tune)
        tree = ET.parse(SG)
        for i, node in enumerate(tree.iter('Layer')):
            node.find('SampleName').text = '' if i else name
        pad = next(p for p in tree.iter('Instrument')
                   if any((n.text or '') == name for n in p.iter('SampleName')))
        for key, value in fields.items():
            node = pad.find(key)
            if node is None:
                node = ET.SubElement(pad, key)
            node.text = str(value)
        path = self.src / 'Kit.xpm'
        tree.write(path)
        out = self.home / f'out{len(list(self.home.iterdir()))}'
        adg, _ = build(path, out)
        with next(out.rglob('Kit.csv')).open(encoding='utf-8-sig') as f:
            row = next(csv.DictReader(f))
        with gzip.open(adg) as f:
            return row, ET.parse(f).find('.//OriginalSimpler')

    def value(self, simpler, path):
        return float(simpler.find(path).get('Value'))

    def test_note_on(self):
        row, simpler = self.convert(OneShot='False', VolumeAttack=0, VolumeDecay=.5,
                                    VolumeSustain=.75, VolumeRelease=.6, VolumeHold=0)
        env = 'VolumeAndPan/Envelope/'
        self.assertEqual(row['PlayMode'], 'NoteOn')
        self.assertEqual(self.value(simpler, 'Globals/PlaybackMode'), 0)
        self.assertAlmostEqual(self.value(simpler, env + 'DecayTime/Manual'), 30000 ** .5, 3)
        self.assertAlmostEqual(self.value(simpler, env + 'SustainLevel/Manual'), .75)
        self.assertAlmostEqual(self.value(simpler, env + 'ReleaseTime/Manual'), 30000 ** .6, 3)
        self.assertAlmostEqual(self.value(simpler, env + 'ReleaseSlope/Manual'), .38)
        row, simpler = self.convert(OneShot='True')
        self.assertEqual(row['PlayMode'], 'OneShot')
        self.assertEqual(self.value(simpler, 'Globals/PlaybackMode'), 1)
        with self.assertRaises(Pending):
            self.convert(OneShot='False', VolumeHold=.5, VolumeSustain=.75)
        row, simpler = self.convert(OneShot='False', VolumeHold=.5, VolumeDecay=.5, VolumeSustain=1)
        self.assertEqual(row['PlayMode'], 'NoteOn')
        self.assertEqual(self.value(simpler, env + 'SustainLevel/Manual'), 1)

    def test_envelope_time(self):
        self.assertEqual(envelope_ms(0), 0)
        self.assertAlmostEqual(envelope_ms(1), 30000)
        with self.assertRaises(Pending):
            envelope_ms(1.1)

    def test_embedded_tune(self):
        base = float(self.convert(name='Plain')[0]['PitchCents'])
        for tune in ((3, 0), (-1, -70)):
            row, _ = self.convert(name='Tuned', tune=tune)
            self.assertAlmostEqual(float(row['PitchCents']) - base, 100 * tune[0] + tune[1])
        path = self.src / 'odd.wav'
        write_wav(path, .1, (3, 0), root=61)
        self.assertEqual(sample_tune(path), 0)

    def test_kit_peak(self):
        """The loudest pad reaches the target, the others keep their distance."""
        def tone(name, level):
            with wave.open(str(self.src / f'{name}.wav'), 'wb') as f:
                f.setparams((1, 2, 44100, 0, 'NONE', ''))
                f.writeframes(struct.pack('<h', round(32768 * level)) * 4410)
        tone('Loud', .5), tone('Soft', .25)
        tree = ET.parse(SG)
        names = iter(('Loud', 'Soft'))
        for pad in tree.iter('Instrument'):
            for n, layer in enumerate(pad.iter('Layer')):
                layer.find('SampleName').text = next(names, '') if not n else ''
            pad.find('Volume').text = '0.35' if pad.get('number') == '2' else '0.7'
        path = self.src / 'Kit.xpm'
        tree.write(path)
        for level in (-6, -12):
            out = self.home / f'peak{level}'
            build(path, out, level=level)
            with next(out.rglob('Kit.csv')).open(encoding='utf-8-sig') as f:
                peaks = [float(r['PeakDb']) for r in csv.DictReader(f) if r['Status'] == 'Rack']
            self.assertEqual(len(peaks), 2)
            self.assertAlmostEqual(max(peaks), level, 1)
            # 6 dB in the WAVs and 40*log10(2) on the pad faders
            self.assertAlmostEqual(max(peaks) - min(peaks), 18.1, delta=.2)

    def layered(self, play, ranges, volumes=(1, 1, 1)):
        """One pad with a layer per velocity range."""
        names = [f'Hit{n}' for n in range(len(ranges))]
        for name in names:
            with wave.open(str(self.src / f'{name}.wav'), 'wb') as f:
                f.setparams((1, 2, 44100, 0, 'NONE', ''))
                f.writeframes(struct.pack('<h', 16384) * 4410)
        tree = ET.parse(SG)
        for n, pad in enumerate(tree.iter('Instrument')):
            for m, layer in enumerate(pad.iter('Layer')):
                used = not n and m < len(names)
                layer.find('SampleName').text = names[m] if used else ''
                if used:
                    for field, value in zip(('VelStart', 'VelEnd', 'Volume'), (*ranges[m], volumes[m])):
                        layer.find(field).text = str(value)
            pad.find('ZonePlay').text = play
        path = self.src / 'Kit.xpm'
        tree.write(path)
        out = self.home / f'layers{len(list(self.home.iterdir()))}'
        adg, _ = build(path, out)
        with next(out.rglob('Kit.csv')).open(encoding='utf-8-sig') as f:
            rows = [r for r in csv.DictReader(f) if r['Status'] == 'Rack']
        with gzip.open(adg) as f:
            return rows, ET.parse(f)

    def test_velocity_scale(self):
        _, simpler = self.convert(VelocitySensitivity=.5)
        self.assertAlmostEqual(self.value(simpler, 'VolumeAndPan/VolumeVelScale/Manual'), .14)

    def test_round_robin(self):
        """Cycle and Random become one Sampler whose zones take turns."""
        for play, mode in (('0', '0'), ('2', '2')):
            rows, rack = self.layered(play, [(0, 127), (0, 40), (90, 127)], (1, .5, 1))
            self.assertEqual({r['LayerPlay'] for r in rows}, {{'0': 'Cycle', '2': 'Random'}[play]})
            self.assertEqual({(r['VelStart'], r['VelEnd']) for r in rows}, {('0', '127')})
            self.assertIsNone(rack.find('.//OriginalSimpler'))
            sampler, = rack.iter('MultiSampler')
            zone = sampler.find('Player/MultiSampleMap')
            self.assertEqual((zone.find('RoundRobin').get('Value'), zone.find('RoundRobinMode').get('Value')), ('true', mode))
            parts = zone.findall('SampleParts/MultiSamplePart')
            self.assertEqual([p.find('Name').get('Value') for p in parts], ['Hit0', 'Hit1', 'Hit2'])
            self.assertEqual([round(float(p.find('Volume').get('Value')), 2) for p in parts], [1, .5, 1])

    def test_velocity_zones(self):
        """Velocity layers play in their own ranges, and only layers that share one add up."""
        rows, rack = self.layered('1', [(0, 63), (64, 127)])
        chains = [(r.find('Min').get('Value'), r.find('Max').get('Value')) for r in rack.iter('VelocityRange')
                  if r.find('Max').get('Value') != '127' or r.find('Min').get('Value') == '64']
        self.assertEqual(chains[:2], [('1', '63'), ('64', '127')])
        self.assertEqual(len(list(rack.iter('OriginalSimpler'))), 2)
        together, _ = self.layered('1', [(0, 127), (0, 127)])
        self.assertAlmostEqual(float(rows[0]['VolumeDb']) - float(together[0]['VolumeDb']), 3, delta=.2)

    def test_kit_effects_wrap_the_drum_rack(self):
        write_wav(self.src / 'Pad.wav', .1)
        tree = ET.parse(SG)
        for i, node in enumerate(tree.iter('Layer')):
            node.find('SampleName').text = '' if i else 'Pad'
        program = tree.getroot().find('Program')
        for tag in [c.tag for c in program if c.tag.startswith('Insert') and c.tag[-1:].isdigit()]:
            program.remove(program.find(tag))
        path = self.src / 'Kit.xpm'

        def root(name):
            tree.write(path)
            adg, message = build(path, self.home / name)
            with gzip.open(adg) as f:
                return ET.parse(f).getroot(), message
        plain, _ = root('plain')
        self.assertIsNotNone(plain.find('GroupDevicePreset/Device/DrumGroupDevice'))
        data = b''.join(struct.pack('<Q', len(k)) + k + struct.pack('<f', v)
                        for k, v in ((b'DryWet', .3), (b'Time', .375), (b'Feedbk', .4)))
        bits = ''.join(f'{b:08b}'[::-1] for b in data)
        bits += '0' * (-len(bits) % 6)
        text = f'{len(data)}.' + ''.join(fx.JUCE[int(bits[i:i + 6][::-1], 2)] for i in range(0, len(bits), 6))
        for n, (name, value) in enumerate((('Delay Mono Sync', text), ('XYFX', '0.')), 1):
            node = ET.SubElement(program, f'Insert{n}')
            ET.SubElement(node, 'Name').text, ET.SubElement(node, 'Data').text = name, value
            ET.SubElement(program, f'InsertEnable{n}').text = 'True'
        wrapped, message = root('wrapped')
        self.assertEqual(len(wrapped.findall('GroupDevicePreset')), 1)
        chain, = wrapped.findall('GroupDevicePreset/BranchPresets/InstrumentBranchPreset')
        drums, delay = chain.find('DevicePresets')
        self.assertIsNotNone(drums.find('Device/DrumGroupDevice'))
        gains = [float(n.get('Value')) for n in delay.findall('.//AudioBranchMixerDevice/Volume/Manual')]
        self.assertAlmostEqual(gains[-1], .7, 5)
        self.assertTrue(all(float(n.get('Value')) == 1 for n in delay.findall('.//Delay/DryWet/Manual')))
        self.assertEqual([drums.get('Id'), delay.get('Id')], ['0', '1'])
        self.assertIn('(킷 전체 XYFX, MPC 터치 화면 전용이라 뺌)', message)

    def test_peak_formats(self):
        for bits, data in ((8, bytes([128, 192])), (16, struct.pack('<2h', 0, -16384)),
                           (24, bytes(3) + (4194304).to_bytes(3, 'little')), (32, struct.pack('<2i', 0, 2 ** 30))):
            path = self.src / f'{bits}.wav'
            with wave.open(str(path), 'wb') as f:
                f.setparams((1, bits // 8, 44100, 0, 'NONE', ''))
                f.writeframes(data)
            audio = read_audio(path)
            self.assertAlmostEqual(peak_db(path, audio, 0, 1), -6.02, 2, bits)
            self.assertEqual(peak_db(path, audio, 0, 0), -math.inf)

    def test_channel_strip(self):
        # The library's usual settings: gate and compressor idle.
        flat = dict(enumerate((0, .4114, .5, .3038, .2839, .5, .5721, .5, .25, .25, 1, 0, .5, .5, .75, 1, 0, 0, 0, .8065)))
        self.assertEqual(fx.channel_strip(flat), [])
        chain = fx.channel_strip({**flat, 0: .75, 2: .8, 5: .8, 7: .25, 11: .5, 15: .6, 19: .9})
        self.assertEqual([tag for tag, _ in chain], ['Eq8', 'Gate', 'Compressor2', 'StereoGain'])
        eq, gate, comp, out = (settings for _, settings in chain)
        band = lambda n, field: eq[f'Bands.{n}/ParameterA/{field}']
        self.assertEqual([band(n, 'Mode') for n in range(4)], [1, 2, 3, 5])
        self.assertAlmostEqual(band(0, 'Freq'), 88.9, 1)
        self.assertEqual([round(band(n, 'Gain'), 2) for n in (1, 2, 3)], [7.2, 10.8, -6])
        self.assertAlmostEqual(band(2, 'Q'), .54, 2)
        self.assertEqual((gate['Threshold'], gate['Gain']), (-60, -75))
        self.assertAlmostEqual(comp['Threshold'], -23.6, 6)
        self.assertAlmostEqual(comp['Ratio'], 4)
        self.assertAlmostEqual(20 * math.log10(out['Gain']), 11.6, 6)
        # Each section has its own switch.
        self.assertEqual(fx.channel_strip({**flat, 5: .8, 11: .5, 15: .6, 16: 1, 17: 1, 18: 1}), [])
        # The output knob alone does not move an instrument away from its target level.
        self.assertEqual([t for t, _ in fx.without_trim(fx.channel_strip({**flat, 5: .8, 19: .7752}))], ['Eq8'])
        self.assertEqual(len(fx.without_trim(chain)), 4)

    def test_drive_and_diff_delay(self):
        soft = fx.distortion({0: 0, 1: .5, 2: .5, 3: .6, 5: 1, 6: 1, 8: 1})[0][1]
        self.assertAlmostEqual(soft['PreDrive'], 15 + 8 + 6)   # MPC shows 15 dB and -8 dB FS, its input reads 6 dB up
        self.assertAlmostEqual(soft['PostDrive'], -14)
        steps = {.167: 3/4, .25: 1, .438: 2, .5: 8/3, .625: 4, 1: 16}  # read in MPC
        for value, length in steps.items():
            self.assertEqual(fx.DIFF_STEPS[round(value * 16)], length)
        with self.assertRaises(ValueError):
            fx.diff_delay({0: 1, 1: 0, 2: 0, 8: 1})
        # The older layout has five values and no sync switch.
        self.assertEqual(fx.diff_delay({0: .3, 1: .25, 2: .5, 3: .35, 4: .4}), fx.diff_delay({0: .3, 1: .25, 2: .5, 3: .35, 4: .4, 8: 1}))
        self.assertEqual(fx.DELAY_STEPS, (16, 8, 6, 4, 3, 2, 1.5, 1, .75))  # recorded from MPC

    def test_warp_fallback(self):
        def mode(name, seconds, mpc='', bpm=0):
            return tempo_fallback(Path(name + '.wav'), seconds, mpc, (bpm,), 'x')[0]
        bar = 4 * 60 / 93
        self.assertEqual(mode('Bass Am 93', bar, '80.5'), 'Complex')
        self.assertEqual(mode('Bass Am 93', bar, '', 93), 'Complex')
        self.assertEqual(mode('Bass Am', bar, '', 93), 'Off')
        self.assertEqual(mode('Bass Am 93', bar * .8, '', 93), 'Off')
        self.assertEqual(mode('TechHouse-SFX-Falls 03', 3.78, '127'), 'Off')
        self.assertEqual(mode('TechHouse-Hits-Synth', 3.78, '100'), 'Off')
        self.assertEqual(mode('Trap-Snare-TR Snr 1', .4, '120'), 'Off')
        self.assertEqual(mode('Trap-Cymbal-RU Ride 04', 1, '120'), 'Off')
        self.assertEqual(mode('Trap-Drums-Break', 4, '120'), 'Beats')

    def test_high_shelf(self):
        import fx
        (tag, rack), = fx.high_shelf({'Freq': .32, 'Gain': .75, 'Res': 0})
        (_, dry, nothing), (_, high, devices) = rack['chains']
        self.assertEqual((tag, dry, nothing, len(devices)), ('Blend', 1, [], 1))
        self.assertAlmostEqual(high, 10 ** (9 / 20) - 1, 6)
        self.assertEqual((devices[0][1]['FilterType'], devices[0][1]['Resonance']), (1, 0))
        self.assertEqual(fx.high_shelf({'Freq': .32, 'Gain': .5, 'Res': 1}), [])
        # Beyond the fader of a chain.
        (_, rack), = fx.high_shelf({'Freq': .32, 'Gain': 1, 'Res': 0})
        (_, fader, devices) = rack['chains'][1]
        self.assertEqual(fader, 1)
        self.assertAlmostEqual(devices[-1][1]['Gain'], 10 ** (18 / 20) - 1, 3)
        # A cut takes the high pass away again.
        (_, rack), = fx.high_shelf({'Freq': .32, 'Gain': 0, 'Res': 0})
        self.assertEqual([device[0] for device in rack['chains'][1][2]], ['AutoFilter', 'StereoGain'])

    def test_gate_lfo(self):
        import fx
        v = {0: 0, 1: 8 / 14, 2: 0, 3: 0, 4: 1, 5: 0, 6: .5, 7: .5, 8: 0, 9: .5, 10: .375, 11: .7, 12: 1}
        (_, device), = fx.filter_gate(v)
        self.assertAlmostEqual(device['LfoAmount'], 9.84, 2)
        self.assertEqual((fx.RATES[device['Lfo/BeatRate']], device['Lfo/Quantize'], device['Lfo/Offset']), (2, 'true', 281.25))
        self.assertNotIn('LfoAmount', fx.filter_gate({**v, 10: 0})[0][1])

    def test_short_delays(self):
        import fx
        air = lambda step, ratio=.5, mix=1, **more: fx.air_delay({0: step / 19, 1: 1, 2: ratio, 3: .5, 4: 1, 7: 0, 9: mix, **more})
        # 1/32: too short for Delay, a division of Echo. No note that the length was changed.
        (tag, line), *rest = air(0)
        self.assertEqual((tag, line['Delay_SyncedDivisionL'], line['Delay_SyncModeL'], line['Delay_OffsetL']), ('Echo', -5, 0, 0))
        self.assertNotIn('Note', [t for t, _ in rest])
        # 1/16T is the shortest of Delay.
        (tag, line), *rest = air(1)
        self.assertEqual((tag, line['DelayLine_SyncedSixteenthL'], round(line['DelayLine_OffsetL'], 2)), ('Delay', 0, -.33))
        self.assertNotIn('Note', [t for t, _ in rest])
        # One side starts at half the time: 1/64 against 1/32, and the repeats follow the full time.
        def echoes(devices):
            for tag, settings in devices:
                if tag == 'Echo':
                    yield settings
                for _, _, own in settings.get('chains', ()) if isinstance(settings, dict) else ():
                    yield from echoes(own)
        first, again, back = echoes(air(0, 0))
        self.assertEqual({first['Delay_SyncedDivisionL'], first['Delay_SyncedDivisionR']}, {-6, -5})
        self.assertEqual((back['Delay_SyncedDivisionL'], back['Delay_SyncedDivisionR'], round(back['Feedback'], 2)), (-5, -5, .43))
        # Echo fades wet and dry in a straight line.
        (_, line), *_ = air(0, mix=.5)
        self.assertAlmostEqual(line['DryWet'], .5)
        for length in (.13, .2, .25, .3, .5, .6, 1, 5, 21):
            (_, line), = fx.echo({'Short': length}, .5, 1, None, None, 2000)
            step = 2 ** (line['Delay_SyncedDivisionL'] + 4) * (1, 2 / 3, 1.5)[line['Delay_SyncModeL']]
            self.assertAlmostEqual(step * (1 + line['Delay_OffsetL']), length)
            self.assertLessEqual(abs(line['Delay_OffsetL']), .33)
        preset, = fx.device_presets(air(0)[:1], fx.load_templates())
        self.assertEqual(preset.find('Device/Echo/Delay_SyncedDivisionL/Manual').get('Value'), '-5')

    def test_filters(self):
        for number, family, kind in ((1, 'LP', 0), (5, 'LP', 0), (23, 'LP', 0), (25, 'LP', 0), (29, 'LP', 0), (31, 'LP', 0),
                                     (6, 'HP', 1), (10, 'HP', 1), (11, 'BP', 2), (14, 'BP', 2), (15, 'Notch', 3), (18, 'Notch', 3)):
            row, simpler = self.convert(FilterType=number, Cutoff=.7, Resonance=.2)
            self.assertEqual(row['LiveFilter'], family)
            steep = number in (5, 10, 14, 18)
            self.assertEqual(row['FilterSlope'], '24' if steep else '12')
            self.assertEqual(simpler.find('Filter/Slot/Value/SimplerFilter/Slope/Manual').get('Value'), str(steep).lower())
            self.assertEqual(self.value(simpler, 'Filter/Slot/Value/SimplerFilter/Type/Manual'), kind)
        # Resonance follows the measured curves; none stays none, also where MPC peaks a little at 0.
        for number, resonance, wanted in ((2, .2, .43), (3, .2, .55), (29, .2, .625), (1, .2, 0), (2, 1, .785), (3, 0, 0), (29, 0, 0)):
            _, simpler = self.convert(FilterType=number, Cutoff=.7, Resonance=resonance)
            self.assertEqual(self.value(simpler, 'Filter/Slot/Value/SimplerFilter/Res/Manual'), wanted)
        for number in (19, 22, 26, 28, 32, 99):
            row, simpler = self.convert(FilterType=number, Cutoff=.7, Resonance=.2)
            self.assertEqual((row['LiveFilter'], row['FilterType']), ('Vocal' if number == 26 else 'Off', str(number)))
            self.assertEqual(row['FilterLeftOut'] == '', number == 26)
            self.assertEqual(simpler.find('Filter/IsOn/Manual').get('Value'), 'false')

    def test_missing(self):
        tree = ET.parse(SG)
        for wav in SG.parent.glob('*.WAV'):
            (self.src / wav.name).symlink_to(wav)
        next(n for n in tree.iter('SampleName') if (n.text or '').strip()).text = 'Not There'
        path = self.src / 'Kit.xpm'
        tree.write(path)
        adg, message = build(path, self.home / 'out')
        self.assertIn('(A01 Not There, WAV 파일이 없어서 비움)', message)
        with gzip.open(adg) as f:
            pads = ET.parse(f).findall('./GroupDevicePreset/BranchPresets/DrumBranchPreset')
        self.assertEqual(len(pads), 15)
        with next((self.home / 'out').rglob('Kit.csv')).open(encoding='utf-8-sig') as f:
            self.assertEqual([r['Pad'] for r in csv.DictReader(f) if r['Status'] == 'Missing'], ['A01'])

    def pad(self, **fields):
        node = ET.Element('Instrument')
        for key, value in fields.items():
            ET.SubElement(node, 'Volume' + key).text = str(value)
        return node

    def test_one_shot_envelope(self):
        ms = lambda raw: 30000 ** raw
        pad = self.pad(Attack=.425197, Hold=0, Decay=.417323, Sustain=1, DecayType='False', ADEnvelope='True')
        fade_in, fade_out, end = one_shot_envelope(pad, 0, 243896, 44100, 1)
        self.assertAlmostEqual(fade_in, ms(.425197))
        self.assertAlmostEqual(fade_out, ms(.417323) - 5)  # fades over the whole region would play 6 dB down
        self.assertAlmostEqual(end, (ms(.425197) + ms(.417323)) * 44.1, delta=2)
        held = self.pad(Attack=0, Hold=.3, Decay=.417323, Sustain=1, DecayType='False', ADEnvelope='True')
        self.assertAlmostEqual(one_shot_envelope(held, 0, 243896, 44100, 1)[1], ms(.417323))  # the hold is free already
        kick = self.pad(Attack=0, Hold=0, Decay=.464567, Sustain=1, DecayType='False', ADEnvelope='True')
        _, fade, last = one_shot_envelope(kick, 0, 10591, 44100, 2 ** (1 / 12))
        self.assertAlmostEqual((last + 1) / 44.1 / 2 ** (1 / 12) - fade, 5, delta=.1)
        # Without Warp an octave up reads twice the frames in the same time.
        self.assertAlmostEqual(one_shot_envelope(pad, 0, 243896, 44100, 2)[2], 2 * end, delta=3)
        pad.find('VolumeDecayType').text = 'True'
        # A decay into the end is shortened to follow MPC's curve, but not in loops.
        _, fade_out, end = one_shot_envelope(pad, 0, 243896, 44100, 1)
        self.assertAlmostEqual(fade_out, .7 * ms(.417323))
        self.assertAlmostEqual(243896 - end, .3 * ms(.417323) * 44.1, delta=1)
        self.assertEqual(one_shot_envelope(pad, 0, 243896, 44100, 1, False)[2], 243896)
        pad.find('VolumeDecay').text = '.05'  # 1.7 ms: too short to matter
        self.assertEqual(one_shot_envelope(pad, 0, 243896, 44100, 1)[2], 243896)
        pad.find('VolumeADEnvelope').text = 'False'
        self.assertEqual(one_shot_envelope(pad, 0, 243896, 44100, 1)[1:], (0, 243896))
        long = self.pad(Attack=0, Hold=0, Decay=1, DecayType='True')
        self.assertEqual(one_shot_envelope(long, 0, 441000, 44100, 1)[1], 2000)
        self.assertAlmostEqual(one_shot_envelope(long, 0, 44099, 44100, 1)[1], .7 * 995)

    def test_fades_in_rack(self):
        row, simpler = self.convert(VolumeAttack=.4, VolumeHold=0, VolumeDecay=.5, VolumeDecayType='False',
                                    VolumeADEnvelope='True')
        fades = 'VolumeAndPan/OneShotEnvelope/'
        self.assertAlmostEqual(self.value(simpler, fades + 'FadeInTime/Manual'), 30000 ** .4, 3)
        self.assertAlmostEqual(self.value(simpler, fades + 'FadeOutTime/Manual'), 30000 ** .5 - 5, 3)
        self.assertLess(int(row['LiveEnd']), int(row['Frames']) - 1)

    def test_effect_values(self):
        (tag, rack), = fx.spring_reverb({0: .088, 1: .405, 2: .675, 3: 1, 4: 0, 5: .546})
        room = dict(rack['devices'])['Reverb']
        self.assertEqual((tag, round(rack['dry'], 3)), ('Blend', .702))
        self.assertAlmostEqual(room['DecayTime'], 2600, delta=100)   # MPC shows 2.5 s
        self.assertAlmostEqual(room['PreDelay'], 2, delta=.1)      # 2 ms
        self.assertAlmostEqual(fx.geometric(20, 1000, .675), 280, delta=1)
        self.assertEqual((room['BandHighOn'], room['BandLowOn']), ('true', 'true'))
        self.assertAlmostEqual(fx.air_delay({0: 8 / 19, 1: 0, 2: .5, 3: .4, 4: 1, 7: 0, 9: .5})[0][1]['DelayLine_TimeL'], .355, 3)
        # Width: how loud the soft side is against the other one, and how much they mix (measured in MPC, 2026-12-30).
        for width, soft in ((1, .4), (.65, .61), (0, 1)):
            blend = fx.air_delay({0: .3, 1: 1, 2: 0, 3: .4, 4: 1, 7: 0, 8: width, 9: 1})[0][1]
            side = blend['chains'][0][2][-1][1]
            self.assertAlmostEqual(math.tan(math.pi / 4 * (1 + side['Balance'])), soft, 6)
            self.assertAlmostEqual(side.get('StereoWidth', 1), width)
        self.assertEqual(fx.air_delay({0: 9 / 19, 1: 1, 2: .5, 3: .4, 4: 1, 7: 0, 9: .5})[0][1]['DelayLine_SyncedSixteenthL'], 3)  # a quarter
        long = fx.air_delay({0: 1, 1: 1, 2: .5, 3: .4, 4: 1, 7: 0, 9: .5})  # two bars: Live ends at one
        self.assertEqual((long[0][1]['DelayLine_SyncedSixteenthL'], long[-1]), (7, ('Note', '딜레이 박자')))
        self.assertAlmostEqual(fx.geometric(50, 4000, .761), 1400, delta=5)
        self.assertEqual([fx.RATES[fx.autopan({'DryWet': 1, 'Rate': n / 14})[0][1]['Lfo/BeatRate']]
                          for n in (6, 7, 8, 10)], [1/2, 3/8, 1/4, 1/8])
        self.assertEqual((fx.rate_index(1/16), fx.rate_index(2)), (4, 17))  # read in Live
        quarter = fx.synced_delay(False)({'Time': .375, 'Feedbk': 1, 'DryWet': .2})[0][1]
        self.assertEqual((quarter['DelayLine_SyncedSixteenthL'], quarter['Feedback']), (3, .95))
        self.assertEqual(fx.akai_filter(1)({'Freq': 0, 'Res': 0}), [])

    def test_effect_chain(self):
        templates = fx.load_templates()
        named_only = {
            'PEQ 2-Band, 2-Shelf': ('LowFreq', 'LowGain', 'HiFreq', 'HiGain', 'Freq1', 'Gain1', 'Q1', 'Freq2', 'Gain2', 'Q2'),
            'Resampler': ('Decim', 'DryWet', 'Rate'), 'Delay LP': ('Cutoff', 'DryWet', 'Feedbk', 'Res', 'Time')}
        named_only.update({'Delay Stereo': ('Damping', 'DryWet', 'Feedbk', 'Time'), 'Delay Mono': ('Damping', 'DryWet', 'Feedbk', 'Time'),
                           'Delay HP': ('Cutoff', 'DryWet', 'Feedbk', 'Res', 'Time'), 'Tremolo': ('DryWet', 'Rate', 'Sin->Sqr'),
                           'Decimator': ('BitReduc', 'Decim', 'DryWet'), 'Distortion Overdrive': ('Drive', 'DryWet', 'Output', 'Tone')})
        named_only.update(dict.fromkeys(('LP Filter Sweep', 'HP Filter Sweep', 'HP Filter Sync'), ('DryWet', 'HiFreq', 'LowFreq', 'Rate', 'Res')))
        named_only['HP Shelving Filter'] = ('Freq', 'Gain', 'Res')
        named_only['Delay Tape Sync'] = ('DryWet', 'Feedbk', 'Head1', 'Head2', 'Head3', 'Head4', 'Time', 'Tone')
        named_only['Mother Ducker'] = ('AMG', 'Att', 'Bus', 'KeyRad', 'MuG', 'Ratio', 'Rel', 'Thresh')
        for name, convert in (*fx.CONVERTERS.items(), *fx.FIXED.items()):
            if name == 'Distortion Custom':
                continue  # reads its data itself
            for value in (0, .5, 1):
                try:
                    devices = convert(dict.fromkeys(named_only.get(name, range(25)), value))
                except ValueError:
                    # Unsynced or too short delays, filter types and shift directions not read in MPC.
                    self.assertIn((name, value), {('AIR Diff Delay', 0), ('Delay Tape Sync', 0), ('Delay Multi-Tap', 0), ('Distortion Overdrive', 0), ('AIR Stereo Width', 0), ('AIR Filter Gate', 0), ('AIR Filter Gate', .5), ('AIR Filter Gate', 1), ('AIR Filter', .5), ('AIR Filter', 1),
                                                  ('AIR Talk Box', .5), ('AIR Talk Box', 1),
                                                  ('AIR Freq Shift', .5), ('AIR Freq Shift', 1)})
                    continue
                devices = [item for item in devices if item[0] != 'Note']
                for preset in fx.device_presets(fx.finish(devices, -9, -6, keys={0: (-9, 0, -9), .5: (-9, 0, -9), 1: (-9, 0, -9)}), templates):
                    for node in preset.iter():
                        limits, manual = node.find('MidiControllerRange'), node.find('Manual')
                        if limits is not None and manual is not None:
                            low, high = (float(limits.find(k).get('Value')) for k in ('Min', 'Max'))
                            self.assertTrue(low - .001 <= float(manual.get('Value')) <= high * 1.001, (name, node.tag, manual.get('Value')))

    def test_air_filter(self):
        # Measured in MPC, 2026-12-30: this knob is 671 Hz, and resonance takes level.
        values = {0: 0, 1: 0, 2: 1, 3: 0, 4: .414, 5: .1, 6: 1}
        (tag, low_pass), (_, gain) = fx.air_filter(values)
        self.assertEqual((tag, low_pass['FilterType'], low_pass['Slope']), ('AutoFilter', 0, 'true'))
        self.assertAlmostEqual(440 * 2 ** ((low_pass['Cutoff'] - 69) / 12), 671, delta=1)
        self.assertAlmostEqual(low_pass['Resonance'], .1)
        self.assertAlmostEqual(20 * math.log10(gain['Gain']), -1.9, delta=.1)
        self.assertEqual(fx.air_filter({**values, 4: 1}), [])
        # A high pass is no low pass, and a band pass is left out.
        self.assertEqual(fx.air_filter({**values, 1: .5})[0][0], 'Eq8')
        with self.assertRaises(ValueError):
            fx.air_filter({**values, 1: .25})
        self.assertIn(('Note', 'AIR Filter 드라이브'), fx.air_filter({**values, 3: .66}))

    def test_nonlinear_reverb(self):
        (_, whole), = fx.nonlinear_reverb({0: 0, 1: 0, 2: .5, 3: .75, 4: .5, 5: .75, 6: .5, 7: 0, 8: .3})
        self.assertAlmostEqual(whole['wet'], .18)
        self.assertAlmostEqual(whole['dry'], .91)
        taps = whole['devices'][0][1]['chains']
        times = [1000 * own[0][1]['DelayLine_TimeL'] for _, _, own in taps]
        self.assertEqual((len(times), round(times[0])), (5, 70))
        self.assertLess(times[-1], 247)
        self.assertAlmostEqual(sum(gain ** 2 for _, gain, _ in taps), 1)

    def test_dynamics(self):
        # Values read in the MPC windows.
        values = {n: (n + 1) / 17 for n in range(16)}
        glue, = fx.bus_compressor(values)
        self.assertAlmostEqual(float(glue[1]['Threshold']), -47, delta=.1)
        self.assertEqual((glue[1]['Ratio'], round(glue[1]['Makeup'])), (2, 5))
        vca, = fx.akai_compressor('vca')(values)
        self.assertEqual(round(vca[1]['Ratio']), 12)
        self.assertAlmostEqual(float(vca[1]['Threshold']), -8.8 - 6.7, delta=.1)
        # A 1:1 bus compressor stays 1:1.
        self.assertEqual(fx.bus_compressor({**values, 13: 0})[0][0], 'Compressor2')
        limiter, = fx.air_maximizer({0: .5, 1: .85, 3: .5})
        # Measured in MPC, 2026-12-26: gain = ceiling - threshold + 6 = (20c - 20) - (40t - 40) + 6.
        self.assertAlmostEqual(limiter[1]['Gain'], 23)
        self.assertAlmostEqual(limiter[1]['Ceiling'], -3)
        akai, = fx.air_limiter({0: .5, 1: .8, 3: .5})
        self.assertAlmostEqual(akai[1]['Gain'], 7.2)
        self.assertAlmostEqual(akai[1]['Ceiling'], -4.8)
        # The threshold follows the pad level; make-up gain never clips.
        (_, moved), = fx.finish([limiter], -5, -6)
        self.assertAlmostEqual(moved['Ceiling'], -8)
        self.assertAlmostEqual(20 * math.log10(fx.finish([limiter], -5, -6, -6)[1][1]['Gain']), 2)
        loud = fx.finish(fx.compressor(-20, 4, 5, 100, 12, 1), -3, -6)
        self.assertAlmostEqual(20 * math.log10(loud[0][1]['Threshold']), -23)
        self.assertAlmostEqual(20 * math.log10(loud[1][1]['Gain']), -7)
        self.assertEqual(len(fx.finish(fx.compressor(-20, 4, 5, 100, 2, 1), 0, -6)), 1)
        # Nothing gets past a fast attack: -6 dB is held 12.75 dB down, so the gain needs no trim.
        self.assertEqual(len(fx.finish(fx.compressor(-20, 4, .5, 100, 12, 1), -3, -6)), 1)

    def test_ducker(self):
        # HipHop-Kit-Twilight Gm 85 A13, read in MPC: -6.595 dB, 6:1, 10 ms, 119.9 ms, gain 0 dB, Auto on.
        stored = {'AMG': 1, 'Att': .009, 'Bus': 0, 'KeyRad': 0, 'MuG': .25, 'Ratio': .842, 'Rel': .119, 'Thresh': .468}
        (tag, device), = fx.finish(fx.ducker(stored), 5, -10, keys={0: (-6, 3, -6)})
        # The 0 dBFS kick exceeds the threshold by 6.6 dB: MPC takes off 24 dB. Live reads the kick at 0 dB.
        self.assertAlmostEqual(20 * math.log10(device['Threshold']), -23.77 * 6 / 5, 1)
        (_, quiet), = fx.finish(fx.ducker(stored), 5, -10, keys={0: (-6, 3, -20)})
        self.assertAlmostEqual(20 * math.log10(quiet['Threshold']), -6.595, 1)
        self.assertEqual([round(device[k], 1) for k in ('Ratio', 'Attack', 'Release', 'Gain')], [6, 10, 119.9, 3.3])
        preset, = fx.device_presets([(tag, device)], fx.load_templates())
        self.assertEqual(preset.find('.//SideChain/RoutedInput/Routable/Target').get('Value'),
                         'AudioIn/RELATIVE/DeviceOut.PARENT.B3,PostFxOut')
        self.assertEqual(preset.find('.//SideChain/OnOff/Manual').get('Value'), 'true')

    def test_multi_chorus(self):
        # A listener matched depth .5 of MPC by ear with the Ensemble mode at 94 %.
        (_, rack), = fx.multi_chorus({0: .5, 1: .5, 2: .5, 3: 1, 4: 0, 5: .5, 6: 1, 7: .5})
        device = rack['devices'][0][1]
        self.assertEqual((device['Mode'], device['Amount'], device['Width']), (1, .975, 1))

    def test_tape_delay_layouts(self):
        """The older numbered layout gives the same devices as the named one."""
        old = {**dict.fromkeys(range(16), 0), 0: .5, 4: .37, 6: .5, 8: .375, 10: .5, 12: .2, 13: 1, 14: .5}
        new = {'DryWet': .2, 'Time': .375, 'Feedbk': .37, 'Tone': .5, 'Head1': 1, 'Head2': 0, 'Head3': 0, 'Head4': 0}
        self.assertEqual(fx.tape_delay(old), fx.tape_delay(new))

    def test_diffusion(self):
        values = {0: .1875, 1: .25, 2: 0, 3: .35, 4: .4}
        (_, rack), = fx.diff_delay(values)
        *smeared, dry = rack['chains']
        self.assertEqual(len(smeared), 5)
        self.assertAlmostEqual(sum(gain ** 2 for _, gain, _ in smeared), (1 - .8125 ** 2) ** 2)
        self.assertAlmostEqual(dry[1], 1 - .1875 ** 2)
        early, late = ([devices[0][1][f'DelayLine_Offset{side}'] for _, _, devices in smeared] for side in 'LR')
        for got, wanted in zip(early + late, (-.131, -.087, -.051, -.021, .035, -.029, .015, .051, .082, .138)):
            self.assertAlmostEqual(got, wanted, 2)
        self.assertEqual([tag for tag, _ in fx.diff_delay({**values, 4: 0})], ['Delay', 'StereoGain'][:len(fx.diff_delay({**values, 4: 0}))])
        fx.diff_delay({**values, 1: 1, 4: 1})

    def test_ensemble(self):
        # RnB-Kit-DSE Slick Talk Fm 90 A13; order checked against the MPC window.
        (tag, rack), = fx.air_ensemble({0: .5, 1: .5, 2: 0, 3: .68, 4: 1, 5: .75})
        (name, device), = rack['devices']
        self.assertEqual((tag, name, device['Mode'], device['Amount'], device['Width'], device['DryWet']), ('Blend', 'Chorus2', 1, .975, 1, 1))
        self.assertAlmostEqual(rack['wet'], .9375)
        self.assertAlmostEqual(rack['dry'], .4375)

    def test_numbered_shelves(self):
        # Vintage-Kit-8 Oh 8 Kit 1: MPC shows 220 Hz 0, 1947 Hz 1.8, 4842 Hz 2.2 and 8479 Hz 3.2 dB.
        old = dict.fromkeys(range(16), 0)
        old.update({0: .7600048, 2: .5888889, 4: .80999, 6: .5611111, 8: .8200308, 10: .55, 12: .6032929, 14: .5})
        new = {'HiFreq': .7600048, 'HiGain': .5888889, 'Freq2': .80999, 'Q2': 0, 'Gain2': .5611111, 'Freq1': .8200308,
               'Q1': 0, 'Gain1': .55, 'LowFreq': .6032929, 'LowGain': .5}
        self.assertEqual(fx.eq_shelves(old), fx.eq_shelves(new))
        for value, limits, hertz in ((.6032929, 0, 220), (.8200308, 1, 1947), (.80999, 2, 4842), (.7600048, 3, 8479)):
            self.assertAlmostEqual(fx.geometric(*fx.EQ_RANGES[limits], value), hertz, delta=2)

    def test_filter_gate(self):
        v = {0: 0, 1: .5, 2: 0, 3: .25, 4: .5, 5: .25, 6: .25, 7: .5, 8: .5, 9: .5, 10: 0, 11: 0, 12: .3359}
        templates = fx.load_templates()
        for mode, first in (('shaper', ['MxDeviceAudioEffect', 'Gate']), ('autopan', ['AutoPan'])):
            with patch.object(fx, 'GATE_MODE', mode):
                rack, = fx.device_presets(fx.finish(fx.filter_gate(v), -9, -6), templates)
                direct = fx.filter_gate({**v, 12: 1})
                always_open = fx.filter_gate({**v, 4: 1, 12: 1})
            chains = rack.findall('BranchPresets/AudioEffectBranchPreset')
            self.assertEqual([d.tag for d in chains[0].findall('DevicePresets/AbletonDevicePreset/Device/*')], first + ['AutoFilter'])
            self.assertEqual(len(chains[1].findall('DevicePresets/*')), 0)
            group = rack.find('Device/AudioEffectGroupDevice')
            self.assertEqual([group.find(k).get('Value') for k in ('UserName', 'IsFolded', 'AreDevicesVisible')],
                             ['AIR Filter Gate', 'false', 'true'])
            self.assertEqual(len(direct), len(first) + 1)
            self.assertEqual([d[0] for d in always_open], ['AutoFilter'])
            if mode == 'shaper':
                number = rack.find('.//Gate/Threshold/LomId').get('Value')
                self.assertNotEqual(number, '0')
                self.assertEqual([i.find('LomId').get('Value') for i in rack.iter('MxDIdRef')].count(number), 3)
                blob = next(b.text for b in rack.iter('Blob') if (b.text or '').strip())
                state = json.loads(bytes.fromhex(blob).rstrip(b'\0'))
                self.assertEqual(state['textedit'][6:9], [500, 0, 0])
        for change in ({0: 14 / 31}, {9: 0}, {10: .5, 11: 0}):  # close: what is missing goes to the log
            self.assertIn('Note', [tag for tag, _ in fx.filter_gate({**v, **change})])
        sixteenth = dict(fx.filter_gate({**v, 1: 8 / 14, 12: 1}))
        self.assertEqual(sixteenth['Shaper']['Rate'], 4)
        for change in ({1: 1}, {2: .5}):
            with self.assertRaises(ValueError):
                fx.filter_gate({**v, **change})

    def test_free_delay(self):
        v = {'Damping': 1, 'DryWet': 1, 'Feedbk': .5, 'Time': .1}
        (tag, line), *_ = fx.CONVERTERS['Delay Stereo'](v)
        self.assertEqual((tag, line['DelayLine_CompatibilityMode'], line['DelayLine_TimeL'], line['Feedback']), ('Delay', 0, .2, .5))
        # A filter in the loop leaves the first repeat alone.
        (tag, rack), = fx.CONVERTERS['Delay Stereo']({**v, 'Damping': .2, 'DryWet': .5})
        self.assertEqual([(name, round(gain, 2)) for name, gain, _ in rack['chains']], [('First', .5), ('Repeats', .25), ('Dry', .5)])
        self.assertNotIn('Filter_On', rack['chains'][0][2][0][1])

    def test_measured_mixes(self):
        # Akai effects fade dry and wet in a straight line; Live mixes with cos^2 and sin^2.
        for wet in (.1, .3, .5, .8):
            (_, line), *trim = fx.CONVERTERS['Delay Stereo']({'Damping': 1, 'DryWet': wet, 'Feedbk': .5, 'Time': .1})
            gain = trim[0][1]['Gain'] if trim else 1
            self.assertAlmostEqual(gain * math.sin(line['DryWet'] * math.pi / 2) ** 2, wet, 3)
            self.assertAlmostEqual(gain * math.cos(line['DryWet'] * math.pi / 2) ** 2, 1 - wet, 3)
        # Flanger: the whole dry signal and as much of the moving one as the knob says; full Dry/Wet in Live is half of each.
        (_, device), trim = fx.CONVERTERS['Flanger']({'DryWet': .5, 'Width': .5, 'Rate': .5, 'Feedbk': .5, 'Delay': .5})
        self.assertAlmostEqual(trim[1]['Gain'] * device['DryWet'] / 2, .5)
        self.assertAlmostEqual(trim[1]['Gain'] * (1 - device['DryWet'] / 2), 1)
        # Multi-tap: a chain for each tap that sounds, and its repeats.
        taps = {'DryWet': 1, 'Feedbk': .5, 'Damping': 1, 'Gain 1': 1, 'Gain 2': .5, 'Gain 3': 0, 'Pan 1': 0, 'Pan 2': .5, 'Pan 3': .5,
                'Time 1': .05, 'Time 2': .1, 'Time 3': .15}
        (_, rack), = fx.multi_tap(taps)
        self.assertEqual([name for name, _, _ in rack['chains']], ['Tap 1', 'Repeats 1', 'Tap 2', 'Repeats 2', 'Dry'])
        self.assertAlmostEqual(rack['chains'][2][1], .149)

    def test_gain_into_a_clip(self):
        # More gain than the Saturator has goes to a Utility in front of it.
        chain = fx.finish([('Saturator', {'PreDrive': fx.Into(30)})], -20, -6)
        self.assertEqual([tag for tag, _ in chain], ['StereoGain', 'Saturator'])
        self.assertAlmostEqual(20 * math.log10(chain[0][1]['Gain']) + chain[1][1]['PreDrive'], 50)

    def test_trigger_mode(self):
        def pad(**fields):
            node = ET.Element('Instrument')
            for key, value in fields.items():
                ET.SubElement(node, key).text = value
            return node
        self.assertFalse(plays_note_on(pad(TriggerMode='0'), 'A01'))
        self.assertTrue(plays_note_on(pad(TriggerMode='2'), 'A01'))
        self.assertTrue(plays_note_on(pad(OneShot='False'), 'A01'))
        for fields in ({'TriggerMode': '1'}, {'TriggerMode': '3'}, {}, {'OneShot': 'True', 'TriggerMode': '2'}):
            with self.assertRaises(Pending):
                plays_note_on(pad(**fields), 'A01')

    def test_read_ranges(self):
        self.assertAlmostEqual(fx.frequency_shifter({'DryWet': 1, 'Frequency': 9 / 17})[0][1]['Coarse'], 58.8, 1)
        self.assertAlmostEqual(fx.ping_pong({'DryWet': 1, 'Time L': 9 / 17, 'Time R': 5 / 17, 'Feedbk': 0})[0][1]['DelayLine_TimeL'], 1.059, 3)
        self.assertEqual(fx.kill_eq({**dict.fromkeys(range(9), .5), 0: 1, 1: 0})[0][1]['LowOn'], 'false')
        self.assertEqual(fx.transient(.5, .5), [])
        # Measured in MPC, 2026-12-26: a boost of 5.3 dB with a dip above it, output = knob^2.
        boost, output = fx.enhancer({0: .5, 1: 1, 2: 0, 3: .5, 6: .776})
        self.assertAlmostEqual(boost[1]['Bands.0/ParameterA/Gain'], 5.31, places=2)
        self.assertAlmostEqual(boost[1]['Bands.1/ParameterA/Gain'], -2.1)
        self.assertNotIn('Bands.2/ParameterA/Gain', boost[1])
        self.assertAlmostEqual(20 * math.log10(output[1]['Gain']), -4.4, places=1)
        self.assertEqual(fx.enhancer({0: 0, 1: 1, 2: 0, 3: .5, 6: 1}), [])

    def test_schema_and_blend(self):
        templates = fx.load_templates()
        # Live rejects classes newer than the rack schema.
        self.assertFalse({'AutoFilter2', 'AutoPan2'} & set(templates))
        rack, = fx.device_presets([fx.blend(fx.auto_filter(2, 440, .5), .25, 'Mix')], templates)
        gains = [float(n.get('Value')) for n in rack.findall('.//AudioBranchMixerDevice/Volume/Manual')]
        self.assertEqual(gains, [.25, .75])
        self.assertAlmostEqual(float(rack.find('.//AutoFilter/Cutoff/Manual').get('Value')), 69)

    def test_unknown_effect_is_reported(self):
        pad = ET.fromstring('<Instrument><AudioRoute><InsertsEnabled>True</InsertsEnabled></AudioRoute>'
                            '<Insert1><Name>XYFX</Name><Data>0.</Data></Insert1><InsertEnable1>True</InsertEnable1>'
                            '<Insert2><Name>HP Filter</Name><Data>0.</Data></Insert2><InsertEnable2>False</InsertEnable2></Instrument>')
        self.assertEqual(fx.convert(pad), ([], [], ['XYFX']))
        pad.find('.//Insert1/Name').text = 'XYFX'
        self.assertEqual(fx.convert(pad), ([], [], ['XYFX']))

    def test_transposed_hit_keeps_length(self):
        args = Path('BoomBap-Hits-Key 2 86.wav'), 5.5, '86', (0,), 'x'
        self.assertEqual(tempo_fallback(*args)[0], 'Off')
        self.assertEqual(tempo_fallback(*args, 1200)[0], 'Complex')
        self.assertEqual(tempo_fallback(*args[:2], '', *args[3:], 1200)[0], 'Off')

    def test_phrase_rule(self):
        bar = 4 * 60 / 120
        write_wav(self.src / 'Melodic-Syn.wav', 1)
        self.assertTrue(is_phrase(self.src / 'Melodic-Syn.wav', 4 * bar, '120'))
        self.assertFalse(is_phrase(self.src / 'Melodic-Syn.wav', 2 * bar, '120'))
        write_wav(self.src / 'Drums-Top.wav', 1)
        self.assertFalse(is_phrase(self.src / 'Drums-Top.wav', 4 * bar, '120'))


if __name__ == '__main__':
    unittest.main()
