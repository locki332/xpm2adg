import fx
import gzip
import math
import struct
import tempfile
import unittest
from unittest import mock
import xml.etree.ElementTree as ET
from pathlib import Path

import keygroup
from engine import Pending
from convert import build as convert
from keygroup import build, VOICES
from test_gui import SG
from test_v18 import write_wav


def zone(low, high, layers, **fields):
    values = {'LowNote': low, 'HighNote': high, 'Volume': .707946, 'Pan': .5, 'VelocitySensitivity': 1, 'OneShot': 'False',
              'ZonePlay': 1, 'VolumeSustain': 1, 'VolumeRelease': .5, **fields}
    return ('<Instrument>' + ''.join(f'<{k}>{v}</{k}>' for k, v in values.items()) + '<Layers>' + ''.join(
        '<Layer number="1">' + ''.join(f'<{k}>{v}</{k}>' for k, v in {
            'SampleName': 'A', 'Volume': 1, 'Pan': .5, 'VelStart': 0, 'VelEnd': 127, 'RootNote': 61, 'SliceIndex': 128,
            'Direction': 0, 'SliceStart': 0, 'SliceEnd': 0, **layer}.items()) + '</Layer>' for layer in layers) + '</Layers></Instrument>')


class Keygroup(unittest.TestCase):
    loop = None  # (type, start, end) written to the WAV

    def convert(self, *zones, **fields):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        (home / 'src').mkdir()
        write_wav(home / 'src/A.wav', 1)
        if self.loop:
            data = (home / 'src/A.wav').read_bytes() + b'smpl' + struct.pack('<I', 60) + struct.pack('<15I', *[0] * 3, 60, *[0] * 3, 1, 0, 0, *self.loop, 0, 0)
            (home / 'src/A.wav').write_bytes(data)
        fields = {'Volume': .707946, 'Pan': .5, 'KeygroupNumKeygroups': len(zones), **fields}
        (home / 'src/K.xpm').write_text('<X><Program type="Keygroup">' + ''.join(f'<{k}>{v}</{k}>' for k, v in fields.items())
                                        + '<Instruments>' + ''.join(zones) + '</Instruments></Program></X>')
        adg, self.note = build(home / 'src/K.xpm', home / 'out')
        self.live = ET.fromstring(gzip.open(adg).read())
        for chain in self.live.iter('DevicePresets'):  # Live does not open a file with a number twice
            numbers = [preset.get('Id') for preset in chain]
            self.assertEqual(len(numbers), len(set(numbers)))
        self.samplers = list(self.live.iter('MultiSampler'))
        sampler = self.samplers[0]
        return sampler, list(sampler.iter('MultiSamplePart'))

    def value(self, node, path):
        return float(node.find(path).get('Value'))

    def test_root_off_the_keyboard(self):
        for tune, keys, roots, shift in ((25, (22, 40), (0, 18), 3), (-23, (100, 109), (118, 127), -5)):
            sampler, parts = self.convert(*(zone(low, high, [{'RootNote': key + 1, 'TuneCoarse': tune}])
                                            for low, high, key in ((0, 59, keys[0]), (60, 127, keys[1]))))
            self.assertEqual(tuple(self.value(p, 'RootKey') for p in parts), roots)
            self.assertEqual(self.value(sampler, 'Pitch/TransposeKey/Manual'), shift)
        # Two fixed layers a semitone apart: only key 0 of the tuned one is off. The same overflow of a whole zone stays out.
        _, parts = self.convert(zone(0, 127, [{'TuneCoarse': 1}, {}], IgnoreBaseNote='True'))
        self.assertEqual([self.value(p, 'RootKey') for p in parts], [0, *range(127), *range(128)])
        with self.assertRaises(Pending):
            self.convert(zone(0, 60, [{'RootNote': 1, 'TuneCoarse': 1}]), zone(61, 127, [{'RootNote': 128}]))
        # Within the keyboard nothing is transposed.
        sampler, _ = self.convert(zone(0, 127, [{'TuneCoarse': 25}]))
        self.assertEqual(self.value(sampler, 'Pitch/TransposeKey/Manual'), 0)

    def test_mute_group(self):
        voices = lambda: [int(self.value(s, 'Globals/NumVoices')) for s in self.samplers]
        # One group for the whole program is a mono instrument.
        self.convert(zone(0, 59, [{}], MuteGroup=1), zone(60, 127, [{}], MuteGroup=1), Program_Polyphony=8)
        self.assertEqual(voices(), [VOICES.index(1)])
        # A noise layer that cuts itself off leaves the other keygroups polyphonic.
        self.convert(zone(0, 127, [{}]), zone(0, 127, [{}], MuteGroup=1), Program_Polyphony=8)
        self.assertEqual(voices(), [VOICES.index(8), VOICES.index(1)])
        for zones in ([zone(0, 59, [{}], MuteGroup=1), zone(60, 127, [{}], MuteGroup=1, VolumeSustain=.5)],
                      [zone(0, 60, [{}], MuteGroup=1), zone(60, 127, [{}], MuteGroup=1)],
                      [zone(0, 127, [{}], MuteTarget1=3)]):
            with self.assertRaises(Pending):
                self.convert(*zones)

    def test_zones(self):
        _, parts = self.convert(zone(0, 49, [{'VelEnd': 64}, {'VelStart': 65, 'RootNote': 0}]), zone(50, 127, [{'TuneCoarse': 2, 'TuneFine': 10}]))
        got = [[self.value(p, f) for f in ('KeyRange/Min', 'KeyRange/Max', 'VelocityRange/Min', 'VelocityRange/Max', 'RootKey', 'Detune')] for p in parts]
        self.assertEqual(got, [[0, 49, 1, 64, 60, 0], [0, 49, 65, 127, 60, 0], [50, 127, 1, 127, 58, 10]])

    def test_start_counts_for_all(self):
        _, parts = self.convert(zone(0, 127, [{'SliceStart': 4272, 'SliceEnd': 40000}]))
        self.assertEqual([self.value(parts[0], f) for f in ('SampleStart', 'SampleEnd')], [4272, 40000])

    def test_program(self):
        for fields, voices, bend in (({'Mono': 'True', 'KeygroupPitchBendRange': .17}, 0, 2),
                                     ({'Program_Polyphony': 20, 'KeygroupPitchBendRange': 1}, 12, 12), ({}, 14, 0)):
            sampler, _ = self.convert(zone(0, 127, [{}]), **fields)
            self.assertEqual((self.value(sampler, 'Globals/NumVoices'), self.value(sampler, 'Globals/PitchBendRange')), (voices, bend))

    def test_same_name_as_drum_kit(self):
        # The app sends both kinds through convert.build; neither may replace the other.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        pack = home / 'Pack'
        (pack / 'Instruments').mkdir(parents=True)
        for wav in SG.parent.glob('*.WAV'):
            (pack / wav.name).symlink_to(wav)
        (pack / 'Kit.xpm').write_bytes(SG.read_bytes())
        write_wav(pack / 'Instruments/A.wav', 1)
        (pack / 'Instruments/Kit.xpm').write_text('<X><Program type="Keygroup"><Volume>.7</Volume><Instruments>'
                                                  + zone(0, 127, [{}]) + '</Instruments></Program></X>')
        for source in ('Kit.xpm', 'Instruments/Kit.xpm'):
            convert(pack / source, home / 'out', expansion=pack, separate=False, auto_warp=True)
        found = {p.relative_to(home / 'out/Pack').as_posix() for p in (home / 'out/Pack').rglob('Kit.*') if 'Ableton Folder Info' not in p.parts}
        self.assertEqual(found, {'Drums/Kit.adg', 'Instruments/Kit.adg', 'Reports/Kit.csv', 'Reports/Instruments/Kit.csv'})

    def test_transpose(self):
        for stored, root in ((.333333, 72), (.5, 60), (.666667, 48), (.833333, 36)):
            _, parts = self.convert(zone(0, 127, [{}]), KeygroupMasterTranspose=stored)
            self.assertEqual(self.value(parts[0], 'RootKey'), root)

    def test_loop(self):
        _, parts = self.convert(zone(0, 60, [{'SliceLoop': 1, 'SliceStart': 10, 'SliceLoopStart': 20000, 'SliceEnd': 40000}]), zone(61, 127, [{}]))
        got = [[self.value(p, f) for f in ('SampleStart', 'SampleEnd', 'SustainLoop/Start', 'SustainLoop/End', 'SustainLoop/Mode')] for p in parts]
        self.assertEqual(got, [[10, 40000, 20000, 40000, 1], [0, 44099, 0, 44099, 0]])

    def test_wav_loop(self):
        fields = 'SustainLoop/Start', 'SustainLoop/End', 'SustainLoop/Mode'
        for self.loop, layer, wanted in (((0, 30000, 44099), {}, [30000, 44099, 1]), ((0, 0, 44100), {}, [0, 44099, 0]), ((0, 0, 44099), {}, [0, 44099, 1]),
                                         ((0, 30000, 44099), {'SliceEnd': 44099}, [0, 44099, 0]),
                                         # A loop behind the end of the sample: MPC drops the whole stored range.
                                         ((0, 30000, 44099), {'SliceLoop': 1, 'SliceStart': 9, 'SliceLoopStart': 50000, 'SliceEnd': 90000},
                                          [30000, 44099, 1])):
            _, parts = self.convert(zone(0, 127, [layer]))
            self.assertEqual(self.value(parts[0], 'SampleStart'), 0)
            self.assertEqual([self.value(parts[0], f) for f in fields], wanted)

    def test_fixed_pitch(self):
        _, parts = self.convert(zone(40, 42, [{'RootNote': 0}], IgnoreBaseNote='True'), zone(43, 127, [{'RootNote': 44}]), KeygroupMasterTranspose=.333333)
        self.assertEqual([[self.value(p, f) for f in ('KeyRange/Min', 'KeyRange/Max', 'RootKey')] for p in parts],
                         [[40, 40, 52], [41, 41, 53], [42, 42, 54], [43, 127, 55]])

    def test_zone_effects(self):
        insert = lambda name: f'<Name>{name}</Name><Data></Data>'
        self.convert(zone(0, 60, [{}], Insert1=insert('Nothing')), zone(61, 127, [{}], Insert1=insert('Nothing')))
        self.assertIn('Nothing', self.note)
        # Different effects: each Sampler keeps its own chain, the common ones follow a rack around them.
        self.assertEqual(len(self.samplers), 1)
        self.convert(zone(0, 60, [{}], Insert1=insert('MPC60')), zone(61, 127, [{}]))
        chains = [[d.tag for d in c.findall('DevicePresets/AbletonDevicePreset/Device/*')] for c in self.live.iter('InstrumentBranchPreset')]
        self.assertEqual(chains, [['MultiSampler', 'Saturator'], ['MultiSampler']])
        self.convert(zone(0, 60, [{}]), zone(61, 127, [{}], VolumeRelease=.1), Insert1=insert('MPC60'))
        outer = self.live.find('GroupDevicePreset/BranchPresets/InstrumentBranchPreset/DevicePresets')
        self.assertEqual([d.tag for d in outer], ['GroupDevicePreset', 'AbletonDevicePreset'])
        self.assertEqual(len(outer[0].findall('BranchPresets/InstrumentBranchPreset')), 2)

    def test_filter(self):
        sampler, _ = self.convert(zone(0, 127, [{}], FilterType=4, Cutoff=.5, Resonance=.25, FilterKeytrack=.5, FilterEnvAmt=.25, FilterDecay=.5, FilterSustain=.1))
        node = sampler.find('Filter/Slot/Value/SimplerFilter')
        self.assertEqual(sampler.find('Filter/IsOn/Manual').get('Value'), 'true')
        self.assertEqual([node.find(f + '/Manual').get('Value') for f in ('Type', 'Slope', 'Res', 'ModByPitch', 'Envelope/IsOn', 'Envelope/Amount', 'Envelope/SustainLevel')],
                         ['0', 'true', '0.577', '0.472', 'true', '30.0', '0.1'])
        self.assertAlmostEqual(self.value(node, 'Envelope/DecayTime/Manual'), 173.2, 1)
        # Fully open, and a type Live lacks: no filter, the second one with a note.
        for fields, note in (({'FilterType': 2, 'Cutoff': 1}, ''), ({'FilterType': 22, 'Cutoff': .5}, 'BB (필터 22) [Cutoff 64 Reso 0]')):
            sampler, _ = self.convert(zone(0, 127, [{}], **fields))
            self.assertEqual(sampler.find('Filter/IsOn/Manual').get('Value'), 'false')
            self.assertIn(note, self.note)
            self.assertEqual(bool(self.note), bool(note))

    def test_band_boost(self):
        # BB 4: the dry sound and a band pass, in two Samplers that move alike.
        pad = dict(FilterType=20, Cutoff=.5, Resonance=.25, FilterEnvAmt=.36, FilterDecay=.6, FilterSustain=0)
        self.convert(zone(0, 60, [{}], **pad), zone(61, 127, [{}], **pad), Mono='True')
        self.assertEqual((len(self.samplers), self.note), (2, ''))
        dry, band = self.samplers
        self.assertEqual([s.find('Filter/IsOn/Manual').get('Value') for s in (dry, band)], ['false', 'true'])
        value = lambda field: self.value(band, f'Filter/Slot/Value/SimplerFilter/{field}/Manual')
        self.assertEqual((value('Type'), value('Freq')), (2, 622))
        self.assertAlmostEqual(value('Envelope/Amount'), .36 * 117.4, 0)
        # The band pass is 5.98 times the dry sound at its peak, 2.91 of that from its resonance.
        levels = [self.value(next(s.iter('MultiSamplePart')), 'Volume') * 10 ** (self.value(s, 'VolumeAndPan/Volume/Manual') / 20) for s in (dry, band)]
        self.assertAlmostEqual(levels[1] / levels[0], 5.98 / 2.91, 2)

    def test_filter_reach(self):
        def frequency(**fields):
            sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, **fields))
            return self.value(sampler, 'Filter/Slot/Value/SimplerFilter/Freq/Manual')
        self.assertEqual(frequency(Cutoff=0, FilterKeytrack=1), 510)  # position 60 of the knob at C3
        self.assertEqual(frequency(Cutoff=.35, FilterEnvAmt=1), frequency(Cutoff=.35))  # opens far enough
        # Deeper than Live's filter envelope: the closed end stays, the Aux envelope adds the rest.
        self.assertEqual(frequency(Cutoff=.12, FilterEnvAmt=.75), frequency(Cutoff=.12))

    def test_deep_filter_envelope(self):
        for amount, more in ((.5, None), (.75, 25)):
            sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=.12, FilterEnvAmt=amount, FilterDecay=.5, FilterSustain=.1))
            aux = sampler.find('AuxEnv')
            self.assertEqual(aux.find('IsOn/Manual').get('Value'), str(more is not None).lower())
            if more:
                node, own = aux.find('Slot/Value/SimplerAuxEnvelope'), sampler.find('Filter/Slot/Value/SimplerFilter/Envelope')
                link = self.named(node.find('ModDst'), 'ModConnections.0')
                self.assertEqual([self.value(link, f) for f in ('Connection', 'Amount')], [12, more])
                self.assertEqual(self.value(own, 'Amount/Manual'), 72)
                for field in ('AttackTime', 'DecayTime', 'SustainLevel', 'ReleaseTime', 'DecaySlope'):
                    self.assertEqual(self.value(node, field + '/Manual'), self.value(own, field + '/Manual'))

    def test_aftertouch_left_out(self):
        sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=.3, AfterTouchToFilter=.56))
        links = [self.value(link, 'Amount') for link in self.named(sampler, 'MidiCtrl.0') if link.tag.startswith('ModConnections')]
        self.assertEqual(links, [0] * len(links))
        self.assertIn('필터 애프터터치', self.note)

    def test_program_fader(self):
        """Program effects sit in front of the fader: it moves no threshold, and behind a compressor it stays."""
        def chain(volume):
            effects = lambda node: (fx.compressor(-13, 10, .1, 200, 20, 1) if node.tag == 'Program' else [], [], [])
            with mock.patch.object(fx, 'convert', effects):
                self.convert(zone(0, 127, [{}]), Volume=volume)
            gain = [self.value(g, 'Gain/Manual') for g in self.live.iter('StereoGain')]
            return self.value(next(self.live.iter('Compressor2')), 'Threshold/Manual'), 20 * math.log10(math.prod(gain))
        usual, low = chain(1), chain(.1)
        self.assertAlmostEqual(usual[0], low[0], 5)
        self.assertLess(low[1], usual[1] - 6)

    def test_limiter_and_fader(self):
        # A limited kit is brought up to the level first, then a lowered fader counts in full.
        limiter = [('Limiter', {'Gain': 0, 'Ceiling': -12})]
        last = lambda trim: 20 * math.log10(fx.finish(limiter, 0, -6, -6, trim=trim)[-1][1]['Gain'])
        self.assertAlmostEqual(last(0), 6)
        self.assertAlmostEqual(last(-2), 4)
        # A clipper takes the peak down: the make-up gain behind it is then not trimmed.
        fold = fx.distortion({0: 1, 1: .5, 2: .5, 3: .328, 5: 1, 6: 1, 8: .758})
        self.assertEqual(len(fx.finish(fold + fx.compressor(0, 2, 20, 100, 7, 1), -5, -6)), 2)

    def test_filter_velocity(self):
        def settings(**fields):
            sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, **fields))
            return [self.value(sampler, f'Filter/Slot/Value/SimplerFilter/{f}/Manual') for f in ('Freq', 'ModByVelocity', 'Envelope/Amount')]
        # Live turns around velocity 70: the knob position there is .3 + .5 * 70/127, step 73.
        self.assertEqual(settings(Cutoff=.3, VelocityToFilter=.5), [1041, .472, 0])
        # A flat envelope is plain velocity; a moving one follows velocity in the MIDI tab.
        self.assertEqual(settings(Cutoff=.3, VelocityToFilterEnvelope=.5, FilterSustain=1), [1041, .472, 0])
        self.assertEqual(self.note, '')
        self.assertEqual(settings(Cutoff=.3, VelocityToFilterEnvelope=.5, FilterDecay=.5)[2], 60)
        self.assertEqual(self.note, '')
        # Already open at velocity 70: the soft notes keep their cutoff, so the range shrinks.
        self.assertEqual(settings(Cutoff=.8, VelocityToFilter=1)[:2], [20000, round(.2 * 127 / 70 * 120 / 127, 3)])

    def test_layer_play(self):
        ranges = [{'VelStart': 0, 'VelEnd': 127}, {'VelStart': 127, 'VelEnd': 127, 'Volume': .5}]
        for stored, mode in ((0, 0), (2, 2)):
            sampler, parts = self.convert(zone(0, 60, ranges, ZonePlay=stored), zone(61, 127, ranges, ZonePlay=stored))
            self.assertEqual(sampler.find('Player/MultiSampleMap/RoundRobin').get('Value'), 'true')
            self.assertEqual(self.value(sampler, 'Player/MultiSampleMap/RoundRobinMode'), mode)
            self.assertEqual([[self.value(p, f'VelocityRange/{f}') for f in ('Min', 'Max')] for p in parts], [[1, 127]] * 4)
        # Layers in turn never add up, so the level is that of a single layer.
        level = lambda *zones: self.value(self.convert(*zones)[0], 'VolumeAndPan/Volume/Manual')
        self.assertAlmostEqual(level(zone(0, 127, [{}, {}], ZonePlay=0)), level(zone(0, 127, [{}])), 6)
        sampler, _ = self.convert(zone(0, 127, [{}, {}]))
        self.assertEqual(sampler.find('Player/MultiSampleMap/RoundRobin').get('Value'), 'false')

    def test_layer_play_needs_free_keys(self):
        # Round Robin runs over a whole Sampler, so what sounds together gets a Sampler of its own.
        turns = zone(0, 60, [{}, {}], ZonePlay=0)
        for other, count in ((turns, 2), (zone(50, 127, [{}]), 2), (zone(61, 127, [{}, {}], ZonePlay=2), 2), (zone(61, 127, [{}, {}], ZonePlay=0), 1)):
            self.convert(turns, other)
            self.assertEqual(len(self.samplers), count)
        # One of the pair and the zone below it add up, the pair itself does not.
        level = lambda *zones: self.value(self.convert(*zones)[0], 'VolumeAndPan/Volume/Manual')
        self.assertAlmostEqual(level(turns, zone(0, 60, [{}])), level(zone(0, 60, [{}, {}])), 6)

    def named(self, parent, tag):
        return next(node for node in parent if node.tag == tag)

    def test_lfo(self):
        for pad in (zone(0, 127, [{}], LfoPitch=.1, LFO='<Type>Sine</Type><Rate>.62</Rate>'),
                    zone(0, 127, [{}], LFO='<Type>Sine</Type><Rate>.62</Rate><LfoPitch>.1</LfoPitch>')):
            for wheel, amount in ((0, 0), (1, 100), (.9, 90)):
                sampler, _ = self.convert(pad, KeygroupWheelToLfo=wheel)
                self.assertEqual(sampler.find('Lfo/IsOn/Manual').get('Value'), 'true')
                self.assertAlmostEqual(self.value(sampler, 'Lfo/Slot/Value/SimplerLfo/Frequency/Manual'), 6.04, 2)
                # 1.2 semitones: Live's knob moves the speed by half its value.
                self.assertAlmostEqual(12 * math.log2(1 + self.value(sampler, 'Pitch/PitchLfoAmount/Manual') / 2), 1.2, 2)
                link = self.named(self.named(sampler, 'MidiCtrl.2'), 'ModConnections.0')
                self.assertEqual((self.value(link, 'Connection'), self.value(link, 'Amount')), (25 if wheel else 0, amount))
                self.assertEqual(self.note, '')
        sampler, _ = self.convert(zone(0, 127, [{}]))
        self.assertEqual(sampler.find('Lfo/IsOn/Manual').get('Value'), 'false')

    def test_lfo_destinations(self):
        lfo = lambda **f: '<Type>Triangle</Type><Rate>.5</Rate><Sync>11</Sync>' + ''.join(f'<{k}>{v}</{k}>' for k, v in f.items())
        sampler, _ = self.convert(zone(0, 127, [{}], LFO=lfo(LfoPan=.2, LfoVolume=.5)))
        node = sampler.find('Lfo/Slot/Value/SimplerLfo')
        self.assertEqual([self.value(node, f + '/Manual') for f in ('Type', 'RateType', 'BeatRate')], [2, 1, 5])
        pan, volume = (self.value(sampler, f'VolumeAndPan/{f}LfoAmount/Manual') for f in ('Panorama', 'Volume'))
        self.assertAlmostEqual(math.tan((1 + pan) * math.pi / 4), 1 / .8, 3)
        self.assertAlmostEqual(1 - volume, (1 - 1.5 * .5) / 1.25, 3)
        # The filter LFO switches an open filter on; beyond 24 semitones the second LFO takes over.
        for depth, first, second in ((.1, 12, 0), (.4, 0, 66.67)):
            sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=1, LFO=lfo(LfoCutoff=depth)))
            self.assertEqual(sampler.find('Filter/IsOn/Manual').get('Value'), 'true')
            self.assertEqual(self.value(sampler, 'Filter/Slot/Value/SimplerFilter/ModByLfo/Manual'), first)
            aux = self.named(sampler, 'AuxLfos.0').find('Slot/Value/SimplerAuxLfo')
            link = None if aux is None else self.named(aux.find('ModDst'), 'ModConnections.0')
            self.assertEqual(0 if link is None else self.value(link, 'Amount'), second)
        # Without a filter there is nothing to move.
        sampler, _ = self.convert(zone(0, 127, [{}], LFO=lfo(LfoCutoff=.4)))
        self.assertEqual(sampler.find('Lfo/IsOn/Manual').get('Value'), 'false')

    def test_lfo_limits_are_logged(self):
        self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=.5, LfoPitch=.1, LfoCutoff=.2, LfoVolume=.3), KeygroupWheelToLfo=1)
        self.assertIn('휠 LFO 일부', self.note)

    def test_wide_lfo_and_pressure(self):
        # A pitch LFO beyond 7 semitones takes LFO 2, which reaches 24.
        sampler, _ = self.convert(zone(0, 127, [{}], LfoPitch=.9), KeygroupWheelToLfo=0)
        self.assertEqual(self.note, '')
        second = next(x for x in sampler.iter('AuxLfos.0'))
        links = [(self.value(c, 'Connection'), self.value(c, 'Amount')) for c in second.iter() if c.tag.startswith('ModConnections.')]
        self.assertTrue(any(c == keygroup.PITCH and abs(a - 100 * .9 * 12 / 24) < .1 for c, a in links), links)

    def test_widest_filter_lfo(self):
        # What is over the 72 semitones of the second LFO goes to the third one, in the same shape and speed.
        def links(depth, wheel=0, shape='Sine', **fields):
            sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=.5, LFO=f'<Type>{shape}</Type><Rate>.5</Rate><LfoCutoff>{depth}</LfoCutoff>', **fields),
                                      KeygroupWheelToLfo=wheel)
            result = []
            for slot in ('AuxLfos.0', 'AuxLfos.1'):
                aux = self.named(sampler, slot).find('Slot/Value/SimplerAuxLfo')
                link = None if aux is None else self.named(aux.find('ModDst'), 'ModConnections.0')
                result.append(None if aux is None else (self.value(link, 'Connection'), round(self.value(link, 'Amount'), 1), self.value(aux, 'Frequency/Manual')))
            held = [(self.value(c, 'Connection'), self.value(c, 'Amount')) for c in self.named(sampler, 'MidiCtrl.2') if c.tag.startswith('ModConnections.')]
            return *result, held[:2]
        second, third, held = links(1)
        self.assertEqual((second, third, held), ((12, 100, 2), (12, 66.7, 2), [(0, 0), (0, 0)]))
        self.assertEqual(self.note, '')
        self.assertEqual(links(.6)[1], None)
        self.assertEqual(links(.8, wheel=1)[1:], ((12, 33.3, 2), [(27, 100), (30, 100)]))
        self.assertEqual(self.note, '')
        # Two random LFOs are not alike: as one swing they are wider by the square root of two.
        self.assertEqual([link[1] for link in links(.8, shape='SampHold')[:2]], [94.3, 94.3])
        # The wheel has no room for a third amount.
        second, third, held = links(1, wheel=1, LfoPitch=.1)
        self.assertEqual((second[1], third, len(held)), (100, None, 2))
        self.assertIn('LFO 필터 폭', self.note)

    def test_one_shot(self):
        shot = dict(OneShot='True', VolumeADEnvelope='True', VolumeRelease=0)
        times = lambda s: [round(self.value(s, f'VolumeAndPan/Envelope/{f}/Manual')) for f in ('DecayTime', 'SustainLevel', 'ReleaseTime')]
        sampler, _ = self.convert(zone(0, 127, [{}], **shot, VolumeDecayType='False', VolumeDecay=.6))
        self.assertEqual(times(sampler), [486, 0, 486])
        sampler, _ = self.convert(zone(0, 127, [{}], **shot, VolumeDecayType='True', VolumeDecay=.05))
        self.assertEqual(times(sampler), [1, 1, 60000])
        for bad in (zone(0, 127, [{}], **shot, VolumeDecay=.55), zone(0, 127, [{'SliceLoop': 1, 'SliceEnd': 40000}], **shot)):
            with self.assertRaises(Pending):
                self.convert(bad)

    def test_one_shot_decay_as_long_as_the_sample(self):
        shot = dict(OneShot='True', VolumeADEnvelope='True', VolumeRelease=0, VolumeDecayType='True')
        for hold in (0, .6):
            sampler, parts = self.convert(zone(0, 127, [{}], **shot, VolumeDecay=.9, VolumeHold=hold))
            length = 1000 * (self.value(parts[0], 'SampleEnd') + 1) / self.value(parts[0], 'SampleRef/DefaultSampleRate')
            times = [self.value(sampler, f'VolumeAndPan/Envelope/{f}/Manual') for f in ('DecayTime', 'SustainLevel')]
            self.assertAlmostEqual(times[0], length, 0)
            self.assertEqual(times[1], 0)

    def test_velocity_to_attack(self):
        bands = keygroup.attack_bands(0, .71875)
        self.assertEqual([bands[0][0], bands[-1][1]], [1, 127])
        self.assertTrue(all(a[1] + 1 == b[0] for a, b in zip(bands, bands[1:])))
        self.assertLessEqual(len(bands), 13)
        self.assertEqual(keygroup.attack_bands(0, .1), [(1, 127, 64)])
        fields = dict(VelocityToVolumeAttack=.71875, VolumeSustain=.25, VolumeDecay=.86)
        keys = ET.fromstring(zone(0, 127, [{}], **fields))
        found = [('K001', keys, keys.find('Layers/Layer'), None)]
        split = keygroup.split_attacks(found)
        self.assertEqual(len(split), len(bands))
        for (low, high, middle), (_, own, layer, _) in zip(bands, split):
            self.assertEqual([int(layer.findtext(f)) for f in ('VelStart', 'VelEnd')], [low, high])
            self.assertAlmostEqual(float(own.findtext('VolumeAttack')), .71875 * (1 - middle / 127))
            self.assertEqual(own.findtext('VolumeDecay'), '0.86')
        self.assertEqual(found[0][1].findtext('VelocityToVolumeAttack'), '0.71875')
        self.convert(zone(0, 127, [{}], **fields))
        self.assertEqual(len(self.samplers), len(bands))
        attacks = [self.value(s, 'VolumeAndPan/Envelope/AttackTime/Manual') for s in self.samplers]
        self.assertEqual(attacks, sorted(attacks, reverse=True))
        with self.assertRaises(Pending):
            self.convert(zone(0, 127, [{}], VelocityToVolumeAttack=-.5))

    def test_velocity_to_attack_in_turn(self):
        """Layers in turn: every velocity band has all of them, whatever velocities they store, and takes turns on its own."""
        fields = dict(VelocityToVolumeAttack=.3, ZonePlay=2)
        self.convert(zone(0, 127, [{'VelEnd': 60}, {'VelStart': 61}], **fields))
        bands = keygroup.attack_bands(0, .3)
        self.assertGreater(len(bands), 1)
        self.assertEqual(len(self.samplers), len(bands))
        for (low, high, _), sampler in zip(bands, self.samplers):
            parts = list(sampler.iter('MultiSamplePart'))
            self.assertEqual([[self.value(p, f'VelocityRange/{f}') for f in ('Min', 'Max')] for p in parts], [[low, high]] * 2)
            self.assertEqual(sampler.find('Player/MultiSampleMap/RoundRobin').get('Value'), 'true')
        # One lone layer beside them needs Samplers of its own: fewer bands, but never more Samplers than the limit.
        fields['VelocityToVolumeAttack'] = .55
        self.assertGreater(2 * len(keygroup.attack_bands(0, .55)), keygroup.MOST_SAMPLERS)
        self.convert(zone(0, 60, [{}, {}], **fields), zone(61, 127, [{}], **fields))
        self.assertLessEqual(len(self.samplers), keygroup.MOST_SAMPLERS)
        self.assertGreater(len(self.samplers), 8)

    def test_slices_of_one_recording(self):
        _, parts = self.convert(zone(0, 60, [{'SliceIndex': 0, 'SliceEnd': 9000}]),
                                zone(61, 127, [{'SliceIndex': 7, 'SliceStart': 9000, 'SliceEnd': 20000}]))
        self.assertEqual([[self.value(p, f) for f in ('SampleStart', 'SampleEnd')] for p in parts], [[0, 9000], [9000, 20000]])
        with self.assertRaises(Pending):
            self.convert(zone(0, 127, [{'SliceIndex': 130}]))

    def test_older_loop_switch(self):
        for loop in (0, 1):
            _, parts = self.convert(zone(0, 127, [{'Loop': 'True', 'LoopStart': 500, 'LoopEnd': 20000, 'SliceEnd': 20000,
                                                   'SliceLoop': loop, 'SliceLoopStart': 500}]))
            self.assertEqual(self.value(parts[0], 'SustainLoop/Mode'), loop)
        with self.assertRaises(Pending):
            self.convert(zone(0, 127, [{'Loop': 'True'}]))

    def test_lfo_saw_and_random(self):
        depth = []
        for shape, number in (('SawUp', 4), ('Random', 5), ('SampHold', 5)):
            sampler, _ = self.convert(zone(0, 127, [{}], LFO=f'<Type>{shape}</Type><Rate>.5</Rate><LfoPitch>.1</LfoPitch>'))
            self.assertEqual(self.value(sampler, 'Lfo/Slot/Value/SimplerLfo/Type/Manual'), number)
            depth.append(self.value(sampler, 'Pitch/PitchLfoAmount/Manual'))
            self.assertEqual('LFO Random' in self.note, shape == 'Random')
        self.assertGreater(depth[1], 1.2 * depth[2])
        self.assertAlmostEqual(depth[0], depth[2])

    def test_open_resonant_filter(self):
        for resonance, hz in ((1, 16750), (.05, 18375)):
            sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=1, Resonance=resonance))
            self.assertEqual(self.value(sampler, 'Filter/Slot/Value/SimplerFilter/Freq/Manual'), hz)

    def test_mono_in_one_sampler(self):
        lfo = '<Type>Sine</Type><Rate>{}</Rate><LfoPitch>.1</LfoPitch>'
        # 1.6 and 1.7 ms: nobody hears that, so one Sampler does.
        near = zone(0, 60, [{}], VolumeAttack=.0469), zone(61, 90, [{}], VolumeAttack=.05), zone(91, 127, [{}], VolumeAttack=.05)
        self.convert(*near, Mono='True')
        self.assertEqual((len(self.samplers), self.note), (1, ''))
        self.assertAlmostEqual(self.value(self.samplers[0], 'VolumeAndPan/Envelope/AttackTime/Manual'), 30000 ** .05, 1)
        self.convert(*near)
        self.assertEqual(len(self.samplers), 2)
        # Other settings keep their Sampler. A silent zone on the keys of the other one takes its only voice there.
        wheel = zone(0, 60, [{}], LFO=lfo.format(.4)), zone(61, 127, [{}], LFO=lfo.format(.5))
        for amount in (0, 1):
            self.convert(*wheel, Mono='True', KeygroupWheelToLfo=amount)
            self.assertEqual(len(self.samplers), 2)
            self.assertEqual(self.note, '')
            zones = [[tuple(self.value(part, f'KeyRange/{end}') for end in ('Min', 'Max')) + (self.value(part, 'Volume') > 0,) for part in s.iter('MultiSamplePart')]
                     for s in self.samplers]
            self.assertEqual(zones, [[(0, 60, True), (61, 127, False)], [(61, 127, True), (0, 60, False)]])
        self.convert(*wheel, KeygroupWheelToLfo=1)
        self.assertEqual(sum(len(list(s.iter('MultiSamplePart'))) for s in self.samplers), 2)

    def test_loop_crossfade(self):
        # As MPC cuts it: no more than what lies before the loop, or in it.
        for start, fade, wanted in ((20000, 3000, 3000), (2000, 3000, 2000), (43000, 3000, 1099), (20000, -1, 0), (20000, 0, 0)):
            sampler, parts = self.convert(zone(0, 127, [{'SliceEnd': 44100, 'SliceLoop': 1, 'SliceLoopStart': start, 'SliceLoopCrossFadeLength': fade}]))
            self.assertEqual((self.value(parts[0], 'SustainLoop/Start'), self.value(parts[0], 'SustainLoop/Crossfade')), (start, wanted))
            self.assertEqual(sampler.find('Player/UseConstPowCrossfade').get('Value'), 'false' if wanted else 'true')

    def test_silent_areas(self):
        areas = keygroup.silent_areas
        self.assertEqual(areas([((0, 127), (1, 50))], [((0, 127), (1, 50)), ((0, 127), (51, 127))]), [((0, 127), (51, 127))])
        # Nothing where the Sampler plays itself or where nobody does.
        self.assertEqual(areas([((40, 50), (1, 127))], [((40, 50), (1, 127)), ((45, 60), (1, 127))]), [((51, 60), (1, 127))])
        self.assertEqual(areas([((0, 9), (20, 30))], [((0, 9), (1, 127))]), [((0, 9), (1, 19)), ((0, 9), (31, 127))])

    def test_vocal_filter(self):
        settings = dict(FilterType=26, Cutoff=.3, Resonance=.4, FilterEnvAmt=.3, FilterSustain=1)
        self.convert(zone(0, 127, [{}], **settings))
        self.assertEqual((len(self.samplers), self.note), (3, ''))
        self.assertTrue(all(self.value(s, 'Filter/Slot/Value/SimplerFilter/Type/Manual') == 2 for s in self.samplers))
        # Two layers at random take turns in MPC, so all three parts can do it alike; more of them cannot.
        self.convert(zone(0, 127, [{}, {}], ZonePlay=2, **settings))
        self.assertEqual((len(self.samplers), {self.value(s, 'Player/MultiSampleMap/RoundRobinMode') for s in self.samplers}), (3, {0}))
        self.convert(zone(0, 127, [{}, {}, {}], ZonePlay=2, **settings))
        self.assertEqual(len(self.samplers), 1)
        self.assertIn('Vocal 1', self.note)

    def test_wheel_keeps_the_vibrato(self):
        lfo = '<Type>{}</Type><Rate>.5</Rate><LfoPitch>.05</LfoPitch><LfoVolume>.12</LfoVolume><LfoPan>.6</LfoPan>'
        amounts = lambda: [self.value(self.samplers[0], path) > 0 for path in ('Pitch/PitchLfoAmount/Manual', 'VolumeAndPan/PanoramaLfoAmount/Manual', 'VolumeAndPan/VolumeLfoAmount/Manual')]
        self.convert(zone(0, 127, [{}], LFO=lfo.format('Triangle')), KeygroupWheelToLfo=1)
        self.assertEqual(amounts(), [True, True, False])
        self.assertIn('휠 LFO 일부', self.note)
        # An Auto Pan makes room for all three; the wheel holds .8 of its .6 back.
        self.convert(zone(0, 127, [{}], LFO=lfo.format('Sine')), KeygroupWheelToLfo=.8)
        self.assertEqual((amounts(), self.note), ([True, False, True], ''))
        root = self.live
        chain = next(chain for chain in root.iter('DevicePresets') if chain.find('AbletonDevicePreset/Device/MxDeviceMidiEffect') is not None)
        self.assertEqual([preset.find('Device')[0].tag for preset in chain][:3], ['MxDeviceMidiEffect', 'MultiSampler', 'AutoPan'])
        control, pan = next(root.iter('MxDeviceMidiEffect')), next(root.iter('AutoPan'))
        target = pan.find('Lfo/LfoAmount/LomId').get('Value')
        self.assertEqual([link.find('LomId').get('Value') for link in control.iter('MxDIdRef')], [target] * 3 + ['0'])
        self.assertNotEqual(target, '0')
        self.assertAlmostEqual(self.value(pan, 'Lfo/LfoAmount/Manual'), .12)
        held = next(item for item in control.iter('MxDFloatParameter') if item.find('Name').get('Value') == 'Modulation Amount 1')
        self.assertAlmostEqual(self.value(held, 'Timeable/Manual'), 48)
        # One such device to a kit: with two Samplers the pan stays inside.
        two = [zone(low, high, [{}], LFO=lfo.format('Sine'), VolumeRelease=release) for low, high, release in ((0, 60, 0), (61, 127, .5))]
        self.convert(*two, KeygroupWheelToLfo=1)
        self.assertEqual((len(self.samplers), list(self.live.iter('MxDeviceMidiEffect'))), (2, []))
        self.assertIn('휠 LFO 일부', self.note)

    def test_hold_and_offset(self):
        sampler, parts = self.convert(zone(0, 127, [{'Offset': 2220}], VolumeHold=.1, VolumeSustain=0, VolumeDecay=.5))
        self.assertAlmostEqual(self.value(sampler, 'VolumeAndPan/Envelope/DecayTime/Manual'), 173.2 + 2.8, 1)
        self.assertEqual(self.value(parts[0], 'SampleStart'), 2220)
        # A negative offset delays the sample: a copy with silence in front. The layer beside it keeps the plain one.
        _, parts = self.convert(zone(0, 127, [{'Offset': -800}, {}], ZonePlay=0))
        frames = [self.value(part, 'SampleRef/DefaultDuration') for part in parts]
        self.assertEqual((frames[0] - frames[1], [self.value(part, 'SampleStart') for part in parts]), (800, [0, 0]))
        self.assertEqual(self.value(parts[0], 'SampleEnd') - self.value(parts[1], 'SampleEnd'), 800)
        self.assertEqual(self.note, '')
        for bad in (zone(0, 127, [{'Offset': 50000}]), zone(0, 127, [{}], VolumeHold=.5, VolumeSustain=0)):
            with self.assertRaises(Pending):
                self.convert(bad)

    def test_filter_attack_velocity(self):
        sampler, _ = self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=.3, FilterEnvAmt=.5, FilterAttack=.2, VelocityToFilterAttack=1))
        # A Sampler per band of velocities, slower attacks for softer notes.
        times = [self.value(s, 'Filter/Slot/Value/SimplerFilter/Envelope/AttackTime/Manual') for s in self.samplers]
        self.assertTrue(2 <= len(times) <= keygroup.MOST_FILTER_BANDS)
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertGreater(times[0], times[-1])
        # So does a mono instrument, with silent zones that stop the last note.
        for extra in ({}, {'MuteGroup': 1}):
            self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=.3, FilterEnvAmt=.5, FilterAttack=.2, VelocityToFilterAttack=1, **extra), Mono='True')
            self.assertEqual((len(self.samplers), self.note), (len(times), ''))
        self.convert(zone(0, 127, [{}], FilterType=2, Cutoff=.3, FilterEnvAmt=.5, FilterAttack=.2, VelocityToFilterAttack=1, MuteGroup=1))
        self.assertEqual(len(self.samplers), 1)

    def test_zones_with_other_settings(self):
        self.convert(zone(0, 60, [{}]), zone(61, 90, [{}], VolumeRelease=.1), zone(91, 127, [{}]), Mono='True')
        self.assertEqual([len(list(s.iter('MultiSamplePart'))) for s in self.samplers], [3, 3])
        self.assertEqual(self.note, '')
        with self.assertRaises(Pending):
            self.convert(*(zone(n, n, [{}], VolumeRelease=.1 + n / 100) for n in range(17)))

    def test_later(self):
        for bad in (zone(0, 127, [{}], FilterType=2, Cutoff=.5, VelocityToFilter=-.5), zone(0, 127, [{'SliceLoop': 2}]),
                    zone(0, 127, [{}], LFO='<Type>Noise</Type><LfoPan>.2</LfoPan>'), zone(0, 127, [{}], PitchEnvAmount=.7),
                    zone(0, 127, [{}, {}], ZonePlay=5)):
            with self.assertRaises(Pending):
                self.convert(bad)

    def test_resampler_and_decimator_follow_the_measured_rates(self):
        """Measured in MPC, 2026-12-26: 44.1 kHz * (1 - depth * Decim)^4, Rate is a low-pass in front."""
        rates = lambda chain: [s['SampleRate'] for tag, s in chain if tag == 'Redux2']
        for value, hold in ((.3, 1.668), (.73, 3.98), (1, 7.716)):
            chain = fx.CONVERTERS['Resampler']({'Decim': value, 'DryWet': 1, 'Rate': .42})
            self.assertEqual(chain[0][0], 'Eq8')
            self.assertAlmostEqual(chain[0][1]['Bands.0/ParameterA/Freq'], 6600)
            self.assertAlmostEqual(44100 / rates(chain)[-1], hold, places=2)
        for value, hold in ((.25, 2.441), (.54, 9.607), (.75, 39.06)):
            chain = fx.CONVERTERS['Decimator']({'BitReduc': 1, 'Decim': value, 'DryWet': 1})
            self.assertAlmostEqual(44100 / rates(chain)[-1], hold, places=2)
            self.assertTrue(all(s['BitDepth'] == 16 for _, s in chain))
        self.assertEqual(fx.CONVERTERS['Decimator']({'BitReduc': 1, 'Decim': 0, 'DryWet': 1}), [])
        # A light first hold at the beat of both clocks: 3.98 samples slip about 220 times a second.
        first = fx.CONVERTERS['Resampler']({'Decim': .73, 'DryWet': 1, 'Rate': .79})[1][1]
        self.assertTrue(200 < first['SampleRate'] < 500 and first['DryWet'] <= .2 and first['EnablePostFilter'] == 'true')
        for effect in ('Resampler', 'Decimator'):
            for step in range(101):
                for _, own in fx.CONVERTERS[effect]({'BitReduc': 1, 'Decim': step / 100, 'DryWet': 1, 'Rate': 1}):
                    self.assertTrue(20 <= own.get('SampleRate', 20) <= 44100)

    def test_lo_fi_follows_the_measured_knobs(self):
        """Measured in MPC, 2026-12-26: 500 Hz * 100^rate, 23 * depth^2 bits, filters at rate * 2^(4 * knob - 2)."""
        convert = fx.CONVERTERS['AIR Lo-Fi']
        base = [1, 0, 0, 0, 1, 0, .5, .75, 0, .5, 0, .5, .33, .33, .5, 1]
        knobs = lambda **v: [v.get(f'_{n}', x) for n, x in enumerate(base)]
        self.assertEqual(convert(base), [])
        for value, rate in ((.2, 1256), (.4, 3155), (.55, 6294), (.66, 10446), (.9, 31548)):
            (tag, own), = convert(knobs(_4=value))
            self.assertEqual(tag, 'Redux2')
            self.assertAlmostEqual(own['SampleRate'] / rate, 1, places=2)
        for value, bits in ((.35, 3.06), (.5, 5.89), (.68, 10.46)):
            self.assertAlmostEqual(convert(knobs(_0=value))[0][1]['BitDepth'], bits, delta=.4)
        before, _, after = convert(knobs(_4=.66, _5=1, _6=.25, _7=0))
        self.assertAlmostEqual(before[1]['Bands.0/ParameterA/Freq'] / after[1]['Bands.0/ParameterA/Freq'], 2)
        self.assertEqual([tag for tag, _ in convert(knobs(_4=.66, _5=1, _6=1, _7=1))], ['Redux2'])
        self.assertEqual(convert(knobs(_1=.5)), [('Note', 'Lo-Fi 일부')])
        self.assertEqual(convert(knobs(_15=0)), [])

    def test_bit_steps_keep_their_size_against_the_signal(self):
        depth = lambda bits, offset: fx.finish([('Redux2', {'BitDepth': bits, 'DryWet': 1})], offset, -6)[0][1]['BitDepth']
        self.assertAlmostEqual(depth(8, 0), 7)
        self.assertAlmostEqual(depth(8, -12.04), 9)
        self.assertEqual(depth(16, 6), 16)
        self.assertEqual(depth(1, 12), 1)

    def test_distortion_follows_the_measured_knobs(self):
        """Measured in MPC, 2026-12-26: wet = mix^2, output = knob^2 (6), high cut = 1 kHz * 20^knob (5), input 6 dB up."""
        convert = fx.CONVERTERS['AIR Distortion']
        (tag, blend), = convert([0, .5, .5, .5, 0, 1, 1, 1, .5])
        self.assertEqual((tag, blend['wet'], blend['dry']), ('Blend', .25, .75))
        (tag, own), = blend['devices']
        self.assertEqual((tag, own['PreDrive'], own['PostDrive']), ('Saturator', 31, -16))
        self.assertAlmostEqual(convert([0, .5, .5, .5, 0, 1, .5, 1, 1])[0][1]['PostDrive'], -28.04, places=2)
        shape, _, cut = convert([.5, .25, .5, .5, 0, .36, 1, 1, 1])
        self.assertAlmostEqual(cut[1]['Bands.0/ParameterA/Freq'], 2940, delta=5)
        self.assertAlmostEqual(shape[1]['Bands.0/ParameterA/Gain'], -10.9)
        self.assertAlmostEqual(convert([.5, .5, .5, .5, 0, 1, 1, 1, 1])[0][1]['PreDrive'], 35.9)
        # Wrap is clipped at the threshold, then folded: .79 sin(2.98 u) in MPC, sin(pi / 2 x) in Live.
        (_, clip), (_, fold) = convert([1, .5, .5, .5, 0, 1, 1, 1, 1])
        self.assertEqual((clip['Type'], clip['PreDrive'], clip['PostDrive'], fold['Type']), (5, 31, 0, 4))
        self.assertAlmostEqual(fold['PreDrive'], 5.56, places=2)
        self.assertAlmostEqual(fold['PostDrive'], -18.05, places=2)
        self.assertEqual(convert([0, .5, .5, .5, 0, 1, 1, 1, 0]), [])


if __name__ == '__main__':
    unittest.main()
