"""Build templates.gz and effects.gz from Live's own default devices. No preset or pack content goes in.

DEFAULTS holds the presets saved by hand in an empty Live 12.4.17 set: a Drum Rack with a Simpler in an
Instrument Rack, a Sampler with every page on, and an Audio Effect Rack with the stock effects just as Live
inserts them. Racks must stay in schema 12.0_12049 so that every Live 12 opens them, so the saved devices are
cut down to the fields that schema lists (Live ships the lists in App-Resources/Schema). Devices that Live 12.4
no longer inserts, or whose fields moved, are written out from the same lists.
"""
from copy import deepcopy
import gzip
import json
from pathlib import Path
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
DEFAULTS = HERE.parent / 'archive/work-scripts/template-1230'
SCHEMA = Path('/Applications/Ableton Live 12 Suite.app/Contents/App-Resources/Schema/12.0_12049.txt')
HEADER = {'MajorVersion': '5', 'MinorVersion': '12.0_12049', 'SchemaChangeCount': '6', 'Creator': 'Ableton Live 12.0d1',
          'Revision': '44ab60506acf04d3d86244b9209eae754b409594'}
OVERWRITE = '3073'  # OverwriteProtectionNumber of this schema; 12.4 writes 3076
EFFECTS = ('Reverb', 'Delay', 'AutoFilter', 'Eq8', 'Saturator', 'AutoPan', 'GlueCompressor', 'Compressor2', 'Limiter', 'DrumBuss',
           'Amp', 'Tube', 'FilterEQ3', 'Gate', 'StereoGain', 'FrequencyShifter')
NEWER = ('Chorus2', 'PhaserNew', 'Redux2', 'Pedal')
NEUTRAL = {
    'Reverb': {'PreDelay': 2.5, 'BandHighOn': 'false', 'BandLowOn': 'false', 'SpinOn': 'false',
               'DiffuseDelay': .5, 'ShelfHighOn': 'true', 'HighFilterType': 0, 'ShelfHiFreq': 4500, 'ShelfHiGain': .7,
               'ShelfLowOn': 'false', 'ChorusOn': 'false', 'DecayTime': 1200, 'AllPassGain': .6, 'AllPassSize': .4,
               'FreezeOn': 'false', 'RoomSize': 100, 'StereoSeparation': 100, 'MixReflect': 1, 'MixDiffuse': 1,
               'MixDirect': .5, 'RoomType': 3, 'FlatOn': 'false', 'CutOn': 'false', 'SizeSmoothing': 0},
    'Delay': {'DelayLine_Link': 'false', 'DelayLine_PingPong': 'false', 'DelayLine_OffsetL': 0, 'DelayLine_OffsetR': 0,
              'Freeze': 'false', 'Filter_On': 'false', 'Modulation_AmountTime': 0, 'Modulation_AmountFilter': 0},
    'AutoFilter': {'CircuitLpHp': 0, 'CircuitBpNoMo': 0, 'Slope': 'false', 'Resonance': 0, 'Morph': 0, 'Drive': 0,
                   'ModHub': 0, 'LfoAmount': 0, 'Lfo/Type': 0, 'Lfo/RateType': 0, 'Lfo/StereoMode': 0, 'Lfo/Spin': 0,
                   'Lfo/Phase': 0, 'Lfo/Offset': 0, 'Lfo/IsOn': 'true', 'Lfo/Quantize': 'false', 'SideChain/OnOff': 'false'},
    'Eq8': {'GlobalGain': 0, 'Scale': 1, 'AdaptiveQ': 'false'},
    'Saturator': {'Type': 0, 'ColorOn': 'false', 'BaseDrive': 0, 'PostClip': 'false', 'DryWet': 1},
    'AutoPan': {'Lfo/Type': 0, 'Lfo/RateType': 1, 'Lfo/StereoMode': 0, 'Lfo/Spin': 0, 'Lfo/Phase': 180, 'Lfo/Offset': 0,
                'Lfo/IsOn': 'true', 'Lfo/Quantize': 'false', 'Lfo/LfoInvert': 'false', 'Lfo/LfoShape': 0},
    'GlueCompressor': {'Range': 70, 'Makeup': 0, 'DryWet': 1, 'PeakClipIn': 'false', 'SideChainEq/On': 'false',
                       'SideChain/OnOff': 'false'},
    'Compressor2': {'AutoReleaseControlOnOff': 'false', 'Gain': 0, 'GainCompensation': 'false', 'DryWet': 1, 'Model': 0,
                    'LogEnvelope': 'true', 'Knee': 0, 'LookAhead': 0, 'SideListen': 'false', 'SideChainEq/On': 'false',
                    'SideChain/OnOff': 'false'},
    'Limiter': {'Gain': 0, 'AutoRelease': 'false', 'LinkChannels': 'true', 'Lookahead': 1},
    'DrumBuss': {'EnableCompression': 'false', 'DriveAmount': 0, 'DriveType': 0, 'CrunchAmount': 0, 'DampingFrequency': 20000,
                 'TransientShaping': 0, 'BoomAmount': 0, 'BoomAudition': 'false', 'InputTrim': 1, 'OutputGain': 1, 'DryWet': 1},
    'Amp': {'AmpType': 0, 'Bass': 5, 'Middle': 5, 'Treble': 5, 'Presence': 5, 'DualMono': 'true', 'DryWet': 1},
    'Tube': {'DryWet': 1, 'Bias': 0, 'AutoBias': 0, 'Tone': 0, 'Type': 0},
    'FilterEQ3': {'Slope': 1},
    'Gate': {'Attack': .5, 'Hold': 50, 'Release': 100, 'Return': 3, 'Gain': -75, 'SideListen': 'false', 'FlipMode': 0,
             'SideChainEq/On': 'false', 'SideChain/OnOff': 'false'},
    'StereoGain': {'PhaseInvertL': 'false', 'PhaseInvertR': 'false', 'ChannelMode': 1, 'StereoWidth': 1, 'Mono': 'false',
                   'BassMono': 'false', 'Balance': 0, 'Gain': 1, 'Mute': 'false', 'DcFilter': 'false'},
    'FrequencyShifter': {'ModulationMode': 0, 'Coarse': 0, 'Fine': 0, 'InvertR': 'false', 'DriveOn': 'false', 'LfoAmount': 0},
    'Chorus2': {'Mode': 0, 'Shaping': 0, 'Feedback': 0, 'InvertFeedback': 'false', 'HighpassEnabled': 'false', 'Width': 1,
                'Warmth': 0, 'OutputGain': 1},
    'PhaserNew': {'Modulation_Waveform': 0, 'Modulation_PhaseOffset': 0, 'Modulation_SpinEnabled': 'false', 'Modulation_DutyCycle': 0,
                  'Modulation_LfoBlend': 0, 'Modulation_EnvelopeEnabled': 'false', 'ModulationBlend': 0, 'CenterFrequency': 1000,
                  'Notches': 4, 'Spread': .35, 'Warmth': 0, 'InvertWet': 'false', 'OutputGain': 1},
    'Redux2': {'Jitter': 0, 'QuantizerShape': 0, 'QuantizerDcShift': 'false', 'EnablePreFilter': 'false',
               'EnablePostFilter': 'false', 'DryWet': 1},
    'Pedal': {'Type': 2, 'MidFreq': 1, 'Sub': 'false'},
    'Echo': {'Delay_SyncL': 'true', 'Delay_SyncR': 'true', 'Delay_SyncedDivisionL': -4, 'Delay_SyncedDivisionR': -4, 'Delay_SyncModeL': 0,
             'Delay_SyncModeR': 0, 'Delay_OffsetL': 0, 'Delay_OffsetR': 0, 'Delay_TimeLink': 'false', 'Delay_Repitch': 'false', 'Feedback': 0,
             'FeedbackInvert': 'false', 'ChannelMode': 0, 'InputGain': 0, 'OutputGain': 1, 'Clipper_Dry': 'false', 'Gate_On': 'false',
             'Ducking_On': 'false', 'Filter_On': 'false', 'Filter_HighPassFrequency': 20, 'Filter_HighPassResonance': 0,
             'Filter_LowPassFrequency': 20000, 'Filter_LowPassResonance': 0, 'Modulation_AmountDelay': 0, 'Modulation_AmountFilter': 0,
             'Modulation_EnvelopeMix': 0, 'Modulation_AmountDelayTimesFour': 'false', 'Reverb_Level': 0, 'Noise_On': 'false',
             'Noise_Amount': 0, 'Wobble_On': 'false', 'Wobble_Amount': 0, 'StereoWidth': 1, 'DryWet': 1},
}

# Settings without a knob value: the measured mixes and delay lines used these.
MODES = {'Delay': {'DelayLine_CompatibilityMode': 2, 'DryWetMode': 0}}
# Newer than the schema, but fx.py sets it.
KEPT = {('Chorus2', 'ChorusDelayTime'), ('Chorus2', 'ChorusTapCount')}
FILTER = {'Type': 0, 'CircuitLpHp': 0, 'Slope': 'false', 'Drive': 0, 'ModByPitch': 0, 'ModByVelocity': 0, 'ModByLfo': 0, 'Envelope/Amount': 0,
          'Envelope/IsOn': 'false'}
SIMPLER = {'VolumeAndPan/Volume/Manual': 0, 'VolumeAndPan/OneShotEnvelope/FadeOutTime/Manual': 0, 'Globals/NumVoices': 1, 'Player/InterpolationMode': 2}


def read(name):
    with gzip.open(DEFAULTS / name) as preset:
        return ET.parse(preset).getroot()


CLASSES = {node.tag: {field.tag: field.get('Class') for field in node} for node in ET.parse(SCHEMA).getroot()}


def cut(node, kind=None):
    """Drop, in place, the fields that the older schema does not know."""
    fields = CLASSES.get(kind or node.tag)
    for child in list(node):
        if (kind or node.tag, child.tag) in KEPT:
            continue
        if not fields or child.tag in fields:
            inner = (fields or {}).get(child.tag)
            cut(child, inner if inner in CLASSES else child.tag)
        elif child.tag in CLASSES and child.tag != 'MidiControllerRange':  # newer list choices have a range too
            cut(child)  # an item of a list
        else:
            node.remove(child)
    return node


def element(tag, value=None, *children):
    node = ET.Element(tag, {} if value is None else {'Value': str(value)})
    node.extend(children)
    return node


def target(tag):
    node = element(tag, None, element('LockEnvelope', 0))
    node.set('Id', '0')
    return node


def knob(tag, value, low=None, high=None):
    """A parameter: a number with a range, an on/off switch ('true' or 'false') or a list choice."""
    node = element(tag, None, element('LomId', 0), element('Manual', value))
    if low is not None:
        node.append(element('MidiControllerRange', None, element('Min', low), element('Max', high)))
    node.append(target('AutomationTarget'))
    if low is not None:
        node.append(target('ModulationTarget'))
    elif value in ('true', 'false'):
        node.append(element('MidiCCOnOffThresholds', None, element('Min', 64), element('Max', 127)))
    return node


def device(tag, like, *fields):
    """A device Live 12.4 does not insert any more: the header every device has, then its own fields."""
    node = ET.Element(tag, {'Id': '0'})
    for item in like:
        node.append(deepcopy(item))
        if item.tag == 'OverwriteProtectionNumber':
            break
    node.extend(fields)
    assert [n.tag for n in fields] == [t for t in CLASSES[tag] if t not in {i.tag for i in node[:len(node) - len(fields)]}
                                       and t != 'RemoteSelectionKeyMidi'], tag
    return node


def lfo(shape, rate, low_rate, high_rate, phase, quantize, *more):
    return element('Lfo', None, knob('Type', shape), knob('Frequency', rate, low_rate, high_rate), knob('RateType', 0),
                   knob('BeatRate', 4, 0, 21), knob('StereoMode', 0), knob('Spin', 0, 0, .5), knob('Phase', phase, 0, 360),
                   knob('Offset', 0, 0, 360), knob('IsOn', 'true'), knob('Quantize', 'false'), knob('BeatQuantize', quantize),
                   knob('NoiseWidth', .5, 0, 1), *more)


def clean(node):
    """Forget where things were loaded from, every file name and every macro mapping."""
    for parent in list(node.iter()):
        for item in parent.findall('KeyMidi'):
            parent.remove(item)
        if parent.tag in ('LastPresetRef', 'SourceContext'):
            for item in list(parent):
                item.clear() if item.tag == 'Value' else parent.remove(item)
        elif parent.tag in ('PresetRef', 'WarpMarkers', 'InitialSlicePointsFromOnsets'):
            for item in list(parent):
                parent.remove(item)
        elif parent.tag in ('UserName', 'Annotation', 'Name', 'Path', 'RelativePath') and 'Value' in parent.attrib:
            parent.set('Value', '')
        elif parent.tag == 'OverwriteProtectionNumber':
            parent.set('Value', OVERWRITE)
        elif parent.tag == 'IsFolded':
            parent.set('Value', 'false')
    return node


def moved_fields(saved, node):
    """Fields that only the older schema has. saved is the device as Live 12.4 wrote it."""
    if node.tag == 'Limiter':
        node.insert([n.tag for n in node].index('Lookahead'), knob('LinkChannels', 'true'))
    elif node.tag == 'Compressor2':
        eq = element('SideChainEq')
        for field in CLASSES['SideChainEq']:
            item = deepcopy(saved.find('SideChainEq_' + field))
            item.tag = field
            cut(item, CLASSES['SideChainEq'][field])
            eq.append(item)
        node.append(eq)
    elif node.tag == 'Saturator':
        for tag, item in (('PreDcFilter', element('PreDcFilter', 'false')), ('PostClip', knob('PostClip', 'false')), ('Oversampling', element('Oversampling', 1))):
            place = [n.tag for n in node].index(tag)
            node.remove(node[place])
            node.insert(place, item)
        node.append(element('WaveShaper', None, knob('Drive', 1, 0, 1), knob('Lin', .5, 0, 1), knob('Curve', 0, 0, 1), knob('Damp', 0, 0, 1),
                            knob('Period', 0, 0, 1), knob('Depth', 0, 0, 1)))
    order = list(CLASSES[node.tag])
    node[:] = sorted(node, key=lambda item: order.index(item.tag) if item.tag in order else len(order))


def written_devices(like, side_chain):
    yield device('AutoFilter', like, element('LegacyMode', 'false'), knob('LegacyFilterType', 0), knob('FilterType', 0), knob('CircuitLpHp', 0),
                 knob('CircuitBpNoMo', 0), knob('Slope', 'false'), knob('Cutoff', 135, 20, 135), element('CutoffLimit', 135),
                 knob('LegacyQ', .7, .2, 3), knob('Resonance', 0, 0, 1.25), knob('Morph', 0, 0, 1), knob('Drive', 0, 0, 24),
                 knob('ModHub', 0, -127, 127), knob('Attack', 6, .1, 30), knob('Release', 200, .1, 400), knob('LfoAmount', 0, 0, 30),
                 lfo(0, 1, .01, 10, 0, 2), side_chain)
    yield device('AutoPan', like, lfo(0, 1, .05, 90, 180, 0, knob('LfoAmount', 0, 0, 1), knob('LfoInvert', 'false'), knob('LfoShape', 0, 0, 1)))
    yield device('FrequencyShifter', like, knob('ModulationMode', 0), knob('Coarse', 0, -10000, 10000), knob('Fine', 0, -500, 500),
                 knob('RingModCoarse', 1000, 1, 10000), knob('Amount', .5, 0, 1), knob('InvertR', 'false'), knob('DriveOn', 'false'),
                 knob('Drive', 0, 0, 24), lfo(0, .5, .01, 50, 180, 0), knob('LfoAmount', 0, 0, 5000))


RATES = '1/64 1/48 1/32 1/24 1/16 1/12 1/8 1/6 3/16 1/4 5/16 1/3 3/8 1/2 3/4 1 1.5 2 3 4 6 8 16 32'.split()
# Live 12.0's Shaper: kind, name, short name, low, high, default, value here (or the names of a list choice).
SHAPER = (('Float', 'Depth', 'Depth', 0, 100, 100, 100), ('Float', 'Freq Rate', 'Rate', .01, 10, 1, 1), ('Int', 'Grid Size', 'GridSize', 1, 16, 4, 4),
          ('Int', 'Jitter', 'Jitter', 0, 100, 0, 0), ('Int', 'Offset', 'Offset', -100, 100, 0, 0), ('Float', 'Phase', 'Phase', 0, 100, 0, 0),
          ('Enum', 'Re-Trigger', 'Re-Trigger', 0, 1, 0, 0, ['val1', 'val2']), ('Int', 'Smooth', 'Smooth', 0, 100, 0, 0),
          ('Enum', 'Sync Rate', 'Rate', 0, 23, 9, 9, RATES), ('Enum', 'Snap', 'Snap', 0, 1, 1, 0, ['Off', 'On']),
          ('Enum', 'Time Mode', 'Time Mode', 0, 1, 1, 1, ['Freq', 'Sync']))
SHAPER_LINKS = ('obj-28::obj-5', 'obj-28::obj-16::obj-5', 'obj-28::obj-16::obj-130',
                'obj-62::obj-1::obj-5', 'obj-62::obj-1::obj-16::obj-5', 'obj-62::obj-1::obj-16::obj-130')


def shaper(node):
    """Live's Max for Live Shaper with 12.0's parameters, mapped to nothing. fx.py fills in shape, rate and target."""
    for item in node.iter('RelativePath'):
        item.set('Value', 'Devices/Audio Effects/Shaper/Ableton Folder Info/Shaper.amxd')  # Live finds its own devices by this
    for tag in ('RelativePathType', 'LastModDate', 'OriginalFileSize', 'OriginalCrc'):
        for item in node.find('PatchSlot').iter(tag):
            item.set('Value', '7' if tag == 'RelativePathType' else '0')
    parameters = node.find('ParameterList/ParameterList')
    parameters.clear()
    for index, (kind, name, short, low, high, default, value, *names) in enumerate(SHAPER):
        item = element(f'MxD{kind}Parameter', None, element('Index', index), element('Type', ('Float', 'Int', 'Enum').index(kind)), element('Name', name),
                       element('ShortName', short), element('MinValue', low), element('MaxValue', high), element('Default', default),
                       element('ModType', 2 if name == 'Phase' else 0), element('MinMod', -1), element('MaxMod', 1), element('IsUndoable', 'true'),
                       knob('Timeable', value, *(() if kind == 'Enum' else (low, high))))
        item.set('Id', str(index))
        if kind == 'Int':
            item.extend((element('ScrollPosArranger', -1073741824), element('ScrollPosEnvelope', -1073741824)))
        if names:
            item.append(element('Names'))
            for place, text in enumerate(names[0]):
                choice = element('Name', None, element('Name', text))
                choice.set('Id', str(place))
                item[-1].append(choice)
        parameters.append(item)
    links = node.find('IdRefList/IdRefList')
    links.clear()
    for index, name in enumerate(SHAPER_LINKS):
        link = element('MxDIdRef', None, element('Name', name), element('LomId', 0), element('Property', 'id' if name.endswith('obj-16::obj-5') else ''))
        link.set('Id', str(index))
        links.append(link)
    state = {f'TargetMax[{n}]': [100] for n in (11, 12, 1, 2, 3, 4, 5, 6)}
    state.update({f'TargetMin[{n}]': [0] for n in (11, 12, 13, 14, 1, 2, 3, 4)})
    state.update({f'mode[{n}]': [0] for n in (11, 12, 1, 2, 3, 4, 5, 6)})
    state['textedit'] = [0, 0, 0, 1000, 1, 0]
    slot = node.find('BlobSlot/Value')
    slot.clear()
    blob = element('Blob')
    blob.text = (json.dumps(state, indent=1).encode() + b'\0').hex().upper()
    slot.append(element('MxDBlob', None, blob, element('HasData', 'true')))
    slot[0].set('Id', '0')
    return node


def expression_control():
    """Live's Max for Live Expression Control as Live inserts it, mapped to nothing. fx.py fills in the target and the amount."""
    node = cut(ET.parse(DEFAULTS / 'XPMT Expression Control.xml').getroot())
    for tag in ('LastPresetRef', 'SourceContext'):
        for item in list(node.find(tag)):
            item.clear() if item.tag == 'Value' else node.find(tag).remove(item)
    for tag, value in (('RelativePathType', '7'), ('Path', ''), ('LastModDate', '0'), ('OriginalFileSize', '0'), ('OriginalCrc', '0')):
        for item in node.find('PatchSlot').iter(tag):
            item.set('Value', value)
    parameters = node.find('ParameterList/ParameterList')
    for item in list(parameters):
        if 'Remoteable' in item.tag:  # unknown to the older schema; their defaults are what is wanted
            parameters.remove(item)
        else:
            wheel = item.find('Name').get('Value') == 'Source 1'
            item.find('Timeable/Manual').set('Value', '1' if wheel else item.find('Default').get('Value'))
    for item in node.iter():
        if item.tag in ('AutomationTarget', 'ModulationTarget', 'Pointee'):
            item.set('Id', '0')
        elif item.tag == 'LomId':
            item.set('Value', '0')
    node.find('OverwriteProtectionNumber').set('Value', OVERWRITE)
    node.set('Id', '0')
    return node


def write(name, nodes):
    root = ET.Element(name)
    root.extend(nodes)
    data = ET.tostring(root)
    for word in (b'/Users/', b'/Volumes/', b'XPMT', b'Factory Packs'):
        assert word not in data, word
    (HERE / f'{name.lower()}.gz').write_bytes(gzip.compress(data, mtime=0))


def own_file():
    """The reference of a preset to its own file, for engine.py to fill in."""
    file = element('FileRef', None, element('RelativePathType', 1), element('RelativePath', ''), element('Path', ''), element('Type', 2),
                   element('LivePackName', ''), element('LivePackId', ''), element('OriginalFileSize', 0), element('OriginalCrc', 0))
    reference = element('FilePresetRef', None, file)
    reference.set('Id', '0')
    return reference


def rack(preset):
    """Split a rack preset into the empty rack and its first chain, empty too."""
    branches = preset.find('BranchPresets')
    chain = branches[0]
    branches.clear()
    chain.find('DevicePresets').clear()
    chain.set('Id', '0')
    preset.set('Id', '0')
    return preset, chain


def prepare():
    drums = clean(cut(read('XPMT Drums.adg')))
    sampler = clean(cut(read('XPMT Sampler.adv')))
    saved = read('XPMT Effects.adg')
    effects = clean(cut(deepcopy(saved)))

    drums.attrib.update(HEADER)
    simpler = next(node for node in drums.iter('AbletonDevicePreset') if node.find('Device/OriginalSimpler') is not None)
    instruments, layer = rack(next(node for node in drums.iter('GroupDevicePreset') if node.find('Device/InstrumentGroupDevice') is not None))
    _, pad = rack(drums.find('GroupDevicePreset'))
    for path in ('PresetRef', 'Device/DrumGroupDevice/LastPresetRef/Value'):
        drums.find('GroupDevicePreset/' + path).append(own_file())
    simpler_device = simpler.find('Device/OriginalSimpler')
    for path, value in SIMPLER.items():
        simpler_device.find(path).set('Value', str(value))
    simpler_device.find('Player/MultiSampleMap/SampleParts/MultiSamplePart').set('HasImportedSlicePoints', 'false')
    tone = next(sampler.iter('SimplerFilter'))
    for path, value in FILTER.items():
        tone.find(path + '/Manual').set('Value', str(value))
    for node in (simpler, tone):
        node.set('Id', '0')
    named = instruments.find('Device/InstrumentGroupDevice')
    named.find('UserName').set('Value', '')
    named.find('IsBranchesListVisible').set('Value', 'true')
    write('Templates', [drums, pad, simpler, instruments, layer, tone])

    found = {}
    for node in effects.iter():
        if node.tag in EFFECTS + NEWER + ('Echo', 'MxDeviceAudioEffect'):
            moved_fields(next(saved.iter(node.tag)), node)
            found[node.tag] = node
    for node in written_devices(found['StereoGain'], deepcopy(found['Compressor2'].find('SideChain'))):
        found[node.tag] = node
    for tag, node in found.items():
        node.set('Id', '0')
        for field, value in NEUTRAL.get(tag, {}).items():
            node.find(field + '/Manual').set('Value', str(value))
        for field, value in MODES.get(tag, {}).items():
            node.find(field).set('Value', str(value))
        node.find('On/Manual').set('Value', 'true')
    for band in found['Eq8'].iter('IsOn'):
        band.find('Manual').set('Value', 'false')
    group, chain = rack(effects.find('GroupDevicePreset'))
    for field in ('Max', 'CrossfadeMax'):
        chain.find('BranchSelectorRange/' + field).set('Value', '127')
    pages = [next(sampler.iter(tag)) for tag in ('SimplerLfo', 'SimplerAuxLfo', 'SimplerAuxEnvelope')]
    for page in pages:
        page.set('Id', '0')
        if page.tag != 'SimplerAuxEnvelope':
            page.find('Retrigger/Manual').set('Value', 'false')
            page.find('Smooth/Manual').set('Value', '0')
    write('Effects', [found[tag] for tag in EFFECTS] + [group, chain] + [found[tag] for tag in NEWER] + [shaper(found['MxDeviceAudioEffect'])]
          + pages + [found['Echo'], expression_control()])


if __name__ == '__main__':
    prepare()
