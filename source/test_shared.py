from pathlib import Path
import csv
import tempfile
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import patch
from engine import build, digest_file
from test_gui import SG


class SharedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.out = home/'result'
        self.src = home/'source'
        self.wav = next(SG.parent.glob('*.WAV')).read_bytes()

    def kit(self, group, name, payload):
        folder = self.src/group
        folder.mkdir(parents=True,exist_ok=True)
        tree = ET.parse(SG)
        for i,layer in enumerate(tree.iter('Layer')):
            layer.find('SampleName').text = name if not i else ''
        (folder/(name+'.wav')).write_bytes(payload)
        path = folder/'Kit.xpm'
        tree.write(path)
        return path

    def convert(self, group, name, payload, **opts):
        path = self.kit(group,name,payload)
        build(path,self.out,expansion=self.src,**opts)
        base = self.out/self.src.name
        with (base/'Reports'/group/'Kit.csv').open(encoding='utf-8-sig') as f:
            row = next(csv.DictReader(f))
        audio = base/row['WAV']
        self.assertEqual(audio.read_bytes(),payload)
        return audio

    def test_alias_and_isolation(self):
        original = self.convert('A','Kick',self.wav)
        self.assertEqual(original,self.convert('B','Bass Drum',self.wav))
        changed = self.wav[:-1]+bytes([self.wav[-1]^1])
        second = self.convert('A','Kick',changed,on_conflict=lambda *_:True)
        self.assertNotEqual(second,original)
        self.assertEqual(original.read_bytes(),self.wav)
        self.assertEqual(second,self.convert('C','Other',changed))
        self.assertEqual(len(list((self.out/self.src.name/'Samples').rglob('*.wav'))),2)
        self.src = self.src.with_name('another pack')
        self.assertNotEqual(self.convert('A','Kick',self.wav),original)

    def test_publish_error(self):
        catalogs={}
        original=self.convert('A','Kick',self.wav,catalogs=catalogs)
        before=digest_file(original)
        changed=self.wav[:-1]+bytes([self.wav[-1]^1])
        import os
        link=os.link
        def fail(a,b):
            if b.suffix=='.adg':
                raise RuntimeError('failure')
            return link(a,b)
        with patch('layout.os.link',side_effect=fail),self.assertRaises(RuntimeError):
            self.convert('B','Kick',changed,catalogs=catalogs)
        self.assertEqual(list((self.out/self.src.name/'Samples').rglob('*.wav')),[original])
        self.assertEqual(digest_file(original),before)
        self.convert('B','Kick',changed,catalogs=catalogs)
