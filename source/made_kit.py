"""A drum kit made of plain tones for the tests: no sample and no program of anyone else. write_kit(folder) returns the .xpm."""
import math
from pathlib import Path
import sys
import wave

RATE = 44100
# name, seconds, Hz, warp, mute group. The four phrases last four bars at 140 BPM.
BARS = 4 * 4 * 60 / 140
PADS = (('Trap-Kick-Made Kick', .9, 55, False, 0), ('Trap-Snare-Made Snare', 1.6, 180, False, 0), ('Trap-HiHat-Made Hat 2', .1, 6000, False, 1),
        ('Trap-HiHat-Made Hat 1', .84, 7000, True, 1), ('Trap-Kick-Made Low', 1.4, 45, False, 0), ('Trap-Snare-Made Snare 2', .38, 220, False, 0),
        ('Trap-Perc-Made Perc', .52, 900, False, 0), ('Trap-HiHat-Made Hat 3', .32, 8000, False, 0), ('Trap-Cymbal-Made Crash', 3.1, 5000, False, 0),
        ('Trap-Clap-Made Clap ', 1.6, 1200, False, 0), ('Trap-Stab-Made Stab', 1.2, 330, False, 0), ('Trap-Tom-Made Tom', .2, 110, False, 0),
        ('Trap-Melodic-Made Phrase 1', BARS, 262, True, 2), ('Trap-Melodic-Made Phrase 2', BARS, 330, True, 2),
        ('Trap-Melodic-Made Phrase 3', BARS, 392, True, 2), ('Trap-Melodic-Made Phrase 4', 2 * BARS, 523, True, 2))
PROGRAM = {'Volume': '0.700000', 'Mute': 'False', 'Pan': '0.500000', 'Pitch': '0.000000', 'TuneCoarse': 0, 'TuneFine': 0, 'Mono': 'False', 'Program_Polyphony': 0}
ZERO = '0.000000'
PAD = {**dict.fromkeys(('Send1', 'Send2', 'Send3', 'Send4'), ZERO), 'Volume': '0.707946', 'Mute': 'False', 'Pan': '0.500000', 'TuneCoarse': 0, 'TuneFine': 0,
       'Mono': 'True', 'Polyphony': 1, 'FilterKeytrack': ZERO, 'LowNote': 0, 'HighNote': 127, 'IgnoreBaseNote': 'False', 'ZonePlay': 1, 'MuteGroup': 0,
       **{f'MuteTarget{n}': 0 for n in range(1, 5)}, **{f'SimultTarget{n}': 0 for n in range(1, 5)},
       **dict.fromkeys(('LfoPitch', 'LfoCutoff', 'LfoVolume', 'LfoPan'), ZERO), 'OneShot': 'True', 'FilterType': 0, 'Cutoff': '1.000000',
       **dict.fromkeys(('Resonance', 'FilterEnvAmt', 'AfterTouchToFilter', 'VelocityToStart', 'VelocityToFilterAttack', 'VelocityToFilter',
                        'VelocityToFilterEnvelope', 'FilterAttack'), ZERO), 'FilterDecay': '0.050000', 'FilterSustain': '1.000000', 'FilterRelease': ZERO,
       'FilterHold': ZERO, 'FilterDecayType': 'True', 'FilterADEnvelope': 'True', 'VolumeHold': ZERO, 'VolumeDecayType': 'True', 'VolumeADEnvelope': 'True',
       'VolumeAttack': ZERO, 'VolumeDecay': '0.050000', 'VolumeSustain': '1.000000', 'VolumeRelease': ZERO, 'VelocityToPitch': ZERO,
       'VelocityToVolumeAttack': ZERO, 'VelocitySensitivity': '1.000000', 'VelocityToPan': ZERO, 'WarpTempo': '120.000000', 'BpmLock': 'True',
       'WarpEnable': 'False', 'StretchPercentage': 100}
LFO = '<LFO><Type>Sine</Type><Rate>0.500000</Rate><Sync>0</Sync><Reset>False</Reset></LFO>'
LAYER = {'Active': 'True', 'Volume': '1.000000', 'Pan': '0.500000', 'Pitch': ZERO, 'TuneCoarse': 0, 'TuneFine': 0, 'VelStart': 0, 'VelEnd': 127,
         'SampleStart': 0, 'SampleEnd': 0, 'Loop': 'False', 'LoopStart': 0, 'LoopEnd': 0, 'LoopTune': 0, 'Mute': 'False', 'RootNote': 0, 'KeyTrack': 'False',
         'SampleName': '', 'SampleFile': '', 'SliceIndex': 128, 'Direction': 0, 'Offset': 0, 'SliceStart': 0, 'SliceEnd': 0, 'SliceLoopStart': 0, 'SliceLoop': 0}


def fields(values):
    return ''.join(f'<{name}>{value}</{name}>' for name, value in values.items())


def tone(path, seconds, hertz, bits):
    frames = round(seconds * RATE)
    data = bytearray()
    for n in range(frames):
        value = .5 * math.exp(-3 * n / frames) * math.sin(math.tau * hertz * n / RATE)
        for side in (1, .8):
            data += round(side * value * (2 ** (bits - 1) - 1)).to_bytes(bits // 8, 'little', signed=True)
    with wave.open(str(path), 'wb') as f:
        f.setnchannels(2)
        f.setsampwidth(bits // 8)
        f.setframerate(RATE)
        f.writeframes(bytes(data))


def write_kit(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    pads = []
    for number in range(1, 129):
        pad, layers = dict(PAD), [dict(LAYER) for _ in range(4)]
        if number <= len(PADS):
            name, seconds, hertz, warp, group = PADS[number - 1]
            tone(folder / (name + '.WAV'), seconds, hertz, 16 if number == 3 else 24)
            layers[0]['SampleName'] = name
            pad.update(MuteGroup=group, WarpEnable=warp, WarpTempo='140.000000' if group == 2 else PAD['WarpTempo'])
        pads.append(f'<Instrument number="{number}">{fields(pad)}{LFO}<Layers>'
                    + ''.join(f'<Layer number="{n}">{fields(layer)}</Layer>' for n, layer in enumerate(layers, 1)) + '</Layers></Instrument>')
    notes = ''.join(f'<PadNote number="{n}"><Note>{(35 + n) % 128}</Note></PadNote>' for n in range(1, 129))
    path = folder / 'Trap-Kit-Made 140 BPM.xpm'
    path.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<MPCVObject><Version><File_Version>2.1</File_Version></Version><Program type="Drum">'
                    f'<Name>{path.stem}</Name>{fields(PROGRAM)}<Instruments>{"".join(pads)}</Instruments><PadNoteMap>{notes}</PadNoteMap></Program></MPCVObject>',
                    encoding='utf-8')
    return path


if __name__ == '__main__':
    print(write_kit(sys.argv[1]))
