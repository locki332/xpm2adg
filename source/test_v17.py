import gzip
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET
from unittest.mock import patch
from gui import QApplication, Window, QSettings, QFileDialog
from engine import build

TECH = (Path(__file__).resolve().parents[1] / 'mpc content/Tech-House/TechHouse-Kit-Tech Kit 15 124.xpm')


class V17(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_restore(self):
        app = QApplication.instance() or QApplication([])
        dest = self.home/'saved'
        dest.mkdir()
        def window():
            return Window(QSettings(str(self.home/'test.ini'),QSettings.IniFormat))
        a = window()
        with patch.object(QFileDialog,'getExistingDirectory',return_value=str(dest)):
            a.save()
        a.close()
        b = window()
        with patch('gui.select_expansions',return_value=[self.home/'one', self.home/'two']):
            b.folder()
        self.assertEqual(len(b.sources),2)
        self.assertEqual(b.output,dest)
        self.assertTrue(b.start.isEnabled())
        dest.rmdir()
        b.start.click()
        self.assertFalse(b.start.isEnabled())
        self.assertFalse(dest.exists())
        b.close()

    @unittest.skipUnless(TECH.exists(),'mpc content')
    def test_tech15(self):
        for active in [True, False]:
            path,_ = build(TECH, self.home/str(active), auto_warp=active)
            with gzip.open(path) as f:
                xml=ET.parse(f)
            on={}
            refs={}
            for b in xml.findall('GroupDevicePreset/BranchPresets/DrumBranchPreset'):
                pad=b.find('Name').get('Value')[:3]
                part=b.find('.//MultiSamplePart')
                props=part.find('SampleWarpProperties')
                refs[pad]=part.find('SampleRef/FileRef/RelativePath').get('Value')
                if props.find('IsWarped').get('Value')=='true':
                    markers=props.find('WarpMarkers')
                    if pad != 'A15':
                        self.assertEqual(float(markers[-2].get('BeatTime')),8)
                    on[pad]=(props.find('WarpMode').get('Value'),len(markers))
            self.assertEqual(on,{'A09':('4',14),'A10':('0',17),'A11':('0',11),'A16':('4',8),
                                  # +5 semitones with MPC Warp on: MPC keeps the length.
                                  'A15':('4',3)} if active else {})
            self.assertNotIn('[Reverse]', refs['A09'])
            self.assertEqual((path.parent / refs['A09']).read_bytes(),
                             (TECH.parent/'TechHouse-Loop-Rex-Vocal-07Vox124.WAV').read_bytes())
            self.assertEqual(refs['A13'],refs['C11'])
            self.assertIn('Falls 03',refs['A13'])

    def test_direction_metadata(self):
        from engine import playback_direction
        from warp import wave_hints
        import struct
        def chunk(name, data):
            return name+struct.pack('<I',len(data))+data
        slices=chunk(b'slic',struct.pack('<HI',1,2)+bytes(28))
        phrase=chunk(b'phrs',struct.pack('<HHHI',1,2,2,12402)+bytes(8))
        for name in ['arbitrary.wav','Loop-Rex-Vocal.wav']:
            sample=self.home/name
            for data,forward in [(b'',False),(slices,False),(phrase,False),
                                 (slices+phrase,True),(phrase+slices,True),
                                 (slices+phrase[:-4],False)]:
                sample.write_bytes(chunk(b'RIFF',b'WAVE'+data))
                hints=wave_hints(sample)
                self.assertEqual(playback_direction('1',hints)[0],not forward)
                self.assertFalse(playback_direction('0',hints)[0])

    @unittest.skipUnless(TECH.exists(),'mpc content')
    def test_all_one_shot(self):
        for kit, ends in [(20, {'A15':229845}), (24, {'A14':239161,'A15':466908}),
                          (25, {'A14':241228,'A15':238398})]:
            src = next(TECH.parent.glob(f'*Tech Kit {kit} *.xpm'))
            path,_ = build(src, self.home)
            with gzip.open(path) as f:
                branches = ET.parse(f).findall('GroupDevicePreset/BranchPresets/DrumBranchPreset')
            pads = {b.find('Name').get('Value')[:3]:b for b in branches}
            for label, end in ends.items():
                part = pads[label].find('.//MultiSamplePart')
                self.assertEqual(part.find('SampleStart').get('Value'), '0')
                self.assertEqual(part.find('SampleEnd').get('Value'), str(end))
                props = part.find('SampleWarpProperties')
                self.assertEqual(props.find('IsWarped').get('Value'), 'true')
                self.assertEqual(props.find('WarpMode').get('Value'), '0' if kit == 20 else '4')
            if kit == 20:
                markers = props.find('WarpMarkers')
                self.assertEqual(len(markers),21)
                self.assertEqual(float(markers[-2].get('BeatTime')),8)
                self.assertEqual(pads['A14'].find('.//SampleWarpProperties/IsWarped').get('Value'),'false')
                self.assertEqual(pads['A15'].find('.//Pitch/TransposeKey/Manual').get('Value'),'1')

                renamed = self.home/'input'/'Renamed.xpm'
                renamed.parent.mkdir()
                renamed.write_bytes(src.read_bytes())
                for wav in src.parent.glob('*.WAV'):
                    (renamed.parent/wav.name).symlink_to(wav)
                for active in (False, True):
                    rack,_ = build(renamed, self.home/str(active), auto_warp=active)
                    with gzip.open(rack) as f:
                        branches = ET.parse(f).findall('GroupDevicePreset/BranchPresets/DrumBranchPreset')
                    drum = next(b for b in branches if b.find('Name').get('Value').startswith('A15 '))
                    self.assertEqual(drum.find('.//SampleWarpProperties/IsWarped').get('Value'),str(active).lower())
                    self.assertEqual(drum.find('.//MultiSamplePart/SampleEnd').get('Value'),'229845')

    def test_rex_points(self):
        import struct
        from warp import rex_points, apply_warp
        slices = struct.pack('<HI',1,2)+struct.pack('<IIIH',0,400,0,0)+struct.pack('<IIIH',400,1000,400,0)
        phrase = struct.pack('<HHHIII',1,1,2,12000,0,1440)
        points, err = rex_points({b'slic':slices,b'phrs':phrase},1000,500)
        self.assertFalse(err)
        self.assertEqual(points[:3], [(0,0),(.8,1.5),(2,4)])
        self.assertAlmostEqual(points[-1][0],2+.48/32)
        for s,p in [(slices[:-1],phrase),(slices,phrase[:-1]),(slices,b''),
                    (slices,phrase[:-4]+bytes(4)),(slices,phrase[:-4]+struct.pack('<I',3840)),
                    (slices[:20]+bytes(4)+slices[24:],phrase)]:
            pts,err = rex_points({b'slic':s,b'phrs':p},1000,500)
            self.assertIsNone(pts)
            self.assertTrue(err)
            part = ET.fromstring('<Part><SampleWarpProperties><WarpMode/><IsWarped/><WarpMarkers/></SampleWarpProperties></Part>')
            apply_warp(part,'Complex',120,2,pts)
            self.assertEqual(len(part.find('.//WarpMarkers')),3)
            self.assertEqual(float(part.find('.//WarpMarkers')[1].get('BeatTime')),4)
