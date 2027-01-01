import audioop
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from convert import build
import preview
from preview import INFO
from reverse_pcm import read_audio
from test_gui import SG
from test_keygroup import write_wav, zone


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.out, self.pack = self.home / '저장 A', self.home / 'Pack'
        self.pack.mkdir()
        for wav in SG.parent.glob('*.WAV'):
            (self.pack / wav.name).symlink_to(wav)
        self.kit = self.pack / 'Kit.xpm'
        self.kit.write_bytes(SG.read_bytes())
        self.place = self.out / 'Pack' / INFO / 'Previews/Drums'

    def convert(self, source=None, **options):
        return build(source or self.kit, self.out, expansion=self.pack, on_conflict=lambda *_: True, **options)

    def names(self):
        return sorted(path.name for path in self.place.iterdir())

    def level(self, path, start, seconds):
        with wave.open(str(path)) as file:
            file.setpos(round(start * 44100))
            return audioop.rms(file.readframes(round(seconds * 44100)), 2)

    def test_made_from_the_pads(self):
        adg, info = self.convert()
        self.assertEqual((info, self.names()), ('', ['Kit.adg.wav']))
        self.assertEqual(self.place.relative_to(self.out / 'Pack' / INFO / 'Previews') / 'Kit.adg', adg.relative_to(self.out / 'Pack'))
        self.assertFalse((self.out / INFO).exists())  # each expansion has its own
        audio = read_audio(self.place / 'Kit.adg.wav')
        self.assertEqual((audio.channels, audio.rate, audio.bits), (2, 44100, 16))
        self.assertTrue(4 < audio.frames / audio.rate < 12)
        with wave.open(str(self.place / 'Kit.adg.wav')) as file:
            self.assertAlmostEqual(audioop.max(file.readframes(audio.frames), 2) / 32768, .5, 2)
        for start in range(4):
            self.assertGreater(self.level(self.place / 'Kit.adg.wav', start, .25), 100)

    def test_takes_the_mpc_preview(self):
        folder = self.pack / '[Previews]'
        folder.mkdir()
        self.convert()
        (self.place / 'Kit.adg.wav.asd').write_text('analysis of the old one')
        (folder / 'kit.xpm.mp3').write_bytes(b'ID3 sound')
        (folder / 'Other.xpm.mp3').write_bytes(b'other')
        self.convert()
        self.assertEqual(self.names(), ['Kit.adg.mp3'])
        self.assertEqual((self.place / 'Kit.adg.mp3').read_bytes(), b'ID3 sound')
        # One folder up, as in packs that sort their kits into folders. A damaged file does not count.
        (folder / 'kit.xpm.mp3').rename(folder / 'Kit.xpm.wav')
        self.assertIsNone(preview.mpc_preview(self.kit))
        write_wav(folder / 'Kit.xpm.wav', 1)
        self.assertEqual(preview.mpc_preview(self.pack / 'Kits/Kit.xpm'), folder / 'Kit.xpm.wav')

    def test_pack_file(self):
        self.convert()
        settings = self.out / 'Pack' / INFO / 'Properties.cfg'
        first = settings.read_text(encoding='utf-8')
        self.assertTrue(first.startswith('Ableton#04I\n'))
        self.assertIn('PackDisplayName = "Pack";', first)
        self.convert()
        self.assertEqual(settings.read_text(encoding='utf-8'), first)  # the ID stays
        if os.name != 'nt':  # Windows has no such names
            preview.pack_folder(self.home / 'My "Kits"')
            self.assertIn('''PackDisplayName = "My 'Kits'";''', (self.home / 'My "Kits"' / INFO / 'Properties.cfg').read_text())
        preview.pack_folder(self.home / 'other')
        self.assertNotEqual((self.home / 'other' / INFO / 'Properties.cfg').read_text().split('"')[1], first.split('"')[1])

    def test_leaves_other_live_folders_alone(self):
        for name, files in {'User Library': ('Ableton Project Info/x', f'{INFO}/12/x'), 'Pack of someone': (f'{INFO}/Properties.cfg',)}.items():
            self.out = self.home / name
            for file in files:
                (self.out / file).parent.mkdir(parents=True)
                (self.out / file).write_text('PackVendor = "Ableton"')
            before = sorted(self.out.rglob('Ableton*'))
            adg, info = self.convert()
            self.assertTrue(adg.exists())
            self.assertEqual((info, sorted(self.out.rglob('Ableton*'))), ('', before))

    def test_kit_without_an_expansion(self):
        adg, _ = build(self.kit, self.out)
        self.assertTrue((self.out / INFO / 'Previews' / adg.relative_to(self.out).parent / 'Kit.adg.wav').is_file())

    def test_failure_keeps_the_kit(self):
        with patch('preview.mix', side_effect=OSError('disk full')):
            adg, info = self.convert()
        self.assertTrue(adg.exists())
        self.assertIn('프리뷰, 만들지 못함: disk full', info)
        self.assertFalse(list(self.out.rglob('*.tmp')))

    def test_keygroup(self):
        write_wav(self.pack / 'A.wav', 1)
        source = self.pack / 'Bass.xpm'
        source.write_text('<X><Program type="Keygroup"><Volume>.7</Volume><Instruments>' + zone(0, 127, [{}]) + '</Instruments></Program></X>')
        self.place = self.out / 'Pack' / INFO / 'Previews/Instruments'
        self.assertEqual(self.convert(source)[1], '')
        self.assertEqual(self.names(), ['Bass.adg.wav'])

    def test_notes_and_loop(self):
        voice = dict(keys=(0, 127), vel=(1, 127), root=60, cents=0, turn=None)
        self.assertEqual([event[2] for event in preview.key_events([voice])], [0, 700, 1200])
        low = {**voice, 'keys': (24, 40)}
        self.assertEqual([event[2] for event in preview.key_events([low])], [-2000])
        # Layers in turn sound one at a time; soft layers stay out.
        self.assertEqual(len(preview.key_events([{**voice, 'turn': 0}, {**voice, 'turn': 0}, {**voice, 'vel': (1, 50)}])), 3)
        path = self.home / 'loop.wav'
        write_wav(path, 1)
        frames = read_audio(path).frames
        sound = dict(file=path, start=0, end=frames - 1, gain=0, pan=0)
        self.assertEqual(len(preview.stereo(sound, 0, 2)) // 8, frames)
        self.assertEqual(len(preview.stereo({**sound, 'loop': (1000, 1100)}, 0, 2)) // 8, 88200)
        self.assertAlmostEqual(len(preview.stereo(sound, 1200, 2)) // 8, frames / 2, delta=3)
        self.assertIsNone(preview.mix([(0, {**sound, 'gain': float('-inf')}, 0, 1)]))

    def test_sample_formats(self):
        import struct
        for tag, bits, one in ((1, 8, b'\xc0'), (1, 16, struct.pack('<h', 16384)), (1, 24, b'\x00\x00\x40'), (1, 32, struct.pack('<i', 2 ** 30)), (3, 32, struct.pack('<f', .5))):
            for channels in (1, 2, 4):
                data = one * channels * 2000
                path = self.home / 'format.wav'
                size = channels * bits // 8
                path.write_bytes(struct.pack('<4sI4s4sIHHIIHH4sI', b'RIFF', 36 + len(data), b'WAVE', b'fmt ', 16, tag, channels, 44100, 44100 * size, size, bits, b'data', len(data)) + data)
                sound = preview.stereo(dict(file=path, start=0, end=1999, gain=0, pan=0), 0, 1)
                self.assertEqual(len(sound), 2000 * 8)
                self.assertAlmostEqual(audioop.max(sound, 4) * preview.HEADROOM / 2 ** 31, .5, 2, (tag, bits, channels))


if __name__ == '__main__':
    unittest.main()
