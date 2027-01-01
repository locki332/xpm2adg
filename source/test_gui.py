from pathlib import Path
import csv
import gzip
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import time
from gui import Window, QApplication, QFileDialog, QSettings
from engine import build, Pending, digest_file
from made_kit import write_kit
from preview import INFO

MADE = tempfile.TemporaryDirectory()
SG = write_kit(Path(MADE.name).resolve())  # a kit of plain tones
EDM = (Path(__file__).resolve().parents[1] / 'mpc content/EDM + Future House 2/EDM-Multi-Multi Bank Kit 2.xpm')


def run_gui(paths, output):
    Path(output).mkdir(parents=True, exist_ok=True)
    app = QApplication.instance() or QApplication([])
    prefs = tempfile.TemporaryDirectory()
    w = Window(QSettings(prefs.name+"/test.ini", QSettings.IniFormat))
    w.show()
    with patch.object(QFileDialog, 'getOpenFileNames', return_value=(list(map(str,paths)), '')):
        w.files()
    with patch.object(QFileDialog, 'getExistingDirectory', return_value=str(output)):
        w.save()
    w.start.click()
    for i in range(1200):
        app.processEvents(); time.sleep(0.05)
        if w.start.isEnabled():
            break
    assert w.start.isEnabled()
    print(w.status.text(), w.log.toPlainText(), flush=True)
    assert w.bar.value() == 100
    assert w.open_btn.isEnabled()
    w.close()
    prefs.cleanup()
    return w.status.text()


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root/'out'
        self.src = self.root/'src'
        self.src.mkdir()

    def check(self, path, pads, refs, layered, waves, phrases):
        moved = self.root/'moved'
        self.out.rename(moved)
        with gzip.open(moved/'Drums'/path.name) as f:
            tree = ET.parse(f)
        branches = tree.findall('./GroupDevicePreset/BranchPresets/DrumBranchPreset')
        self.assertEqual(len(branches),pads)
        self.assertEqual(len(tree.findall('.//SampleRef')),refs)
        self.assertEqual(sum(len(b.findall('.//SampleRef'))>1 for b in branches),layered)
        self.assertEqual(len([p for p in moved.rglob('*') if p.suffix.lower()=='.wav' and INFO not in p.parts]), waves)
        for ref in tree.findall('.//SampleRef/FileRef/RelativePath'):
            self.assertTrue((moved/'Drums'/ref.get('Value')).is_file())
        with (moved/'Reports'/(path.stem+'.csv')).open(encoding='utf-8-sig') as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r['Pad'] for r in rows if r['Status']=='Phrase'],phrases)
        return rows,branches

    def test_sg(self):
        path,_ = build(SG,self.out,separate=True)
        with self.assertRaises(FileExistsError):
            build(SG,self.out)
        rows,branches = self.check(path,12,12,0,16,['A13','A14','A15','A16'])
        roll = next(r for r in rows if r['Pad']=='A04')
        self.assertEqual(roll['SHA256'],digest_file(SG.parent/Path(roll['WAV']).name))
        part = branches[3].find('.//MultiSamplePart')
        self.assertEqual(int(part.find('SampleEnd').get('Value')),int(roll['Frames'])-1)
        self.assertEqual(int(part.find('SampleStart').get('Value')),0)

    @unittest.skipUnless(EDM.exists(),'mpc content')
    def test_edm(self):
        path,_ = build(EDM,self.out,separate=True)
        rows,b = self.check(path,110,122,10,85,['A16','H16'])
        notes = {128-int(item.find('ZoneSettings/ReceivingNote').get('Value')) for item in b}
        self.assertTrue({127,0,34,67} <= notes)
        self.assertFalse({12,35,51,108} & notes)

    def test_generic(self):
        for wav in SG.parent.glob('*.WAV'):
            (self.src/wav.name).symlink_to(wav)
        src = self.src/'Custom.xpm'
        src.write_bytes(SG.read_bytes()+b'\n')
        path,_ = build(src,self.out)
        self.assertEqual(path.name,'Custom.adg')
        self.check(path,16,16,0,16,[])

    def test_128_129(self):
        for wav in SG.parent.glob('*.WAV'):
            (self.src/wav.name).symlink_to(wav)
        src = self.src/'Ranges.xpm'
        tree = ET.parse(SG)
        pads = list(tree.iter('Instrument'))
        for i, pad in enumerate(pads):
            for layer in pad.iter('Layer'):
                if not layer.findtext('SampleName'):
                    layer.find('SliceIndex').text = '129' if i%2 else '128'
                    layer.find('SliceEnd').text = '800'
                    continue
                layer.find('SliceIndex').text = '129' if i%2 else '128'
                if i < 2:
                    layer.find('SliceStart').text = '32'
                    layer.find('SliceEnd').text = '999'
                elif i in (4,5):
                    layer.find('SampleStart').text = '4'
                    layer.find('SampleEnd').text = '70'
                elif i in (6,7):
                    layer.find('SliceEnd').text = '9999999'
        tree.write(src)
        path,_ = build(src,self.out)
        rows,branches = self.check(path,16,16,0,16,[])
        for i,b in enumerate(branches):
            part = b.find('.//MultiSamplePart')
            expected = (32,999) if i==1 else (4,70) if i==5 else (0,int(rows[i]['Frames'])-1)
            self.assertEqual(tuple(int(part.find(k).get('Value')) for k in ('SampleStart','SampleEnd')),expected)
            self.assertEqual(int(rows[i]['PlayFrames']),expected[1]-expected[0]+1)
            self.assertEqual(rows[i]['EndClamped'],str(i==7))
        self.assertEqual(rows[16]['Status'],'Empty')
        pads[1].find('Layers/Layer/SliceStart').text = '1000'
        tree.write(src)
        with self.assertRaisesRegex(Pending,'구간 오류'):
            build(src,self.out)

    def test_reverse_partial(self):
        for wav in SG.parent.glob('*.WAV'):
            (self.src/wav.name).symlink_to(wav)
        src = self.src/'Reverse.xpm'
        tree = ET.parse(SG)
        pad = tree.find('.//Instrument')
        layer = pad.find('Layers/Layer')
        layer.find('Direction').text = '1'
        layer.find('SliceIndex').text = '129'
        layer.find('SliceStart').text = '23'
        layer.find('SliceEnd').text = '430'
        pad.find('FilterType').text = '8'
        pad.find('Resonance').text = '0.25'
        tree.write(src)
        path,_ = build(src,self.out)
        rows,b = self.check(path,16,16,0,16,[])
        part = b[0].find('.//MultiSamplePart')
        n = int(rows[0]['Frames'])
        self.assertEqual(int(part.find('SampleStart').get('Value')),n-431)
        self.assertEqual(int(part.find('SampleEnd').get('Value')),n-24)
        self.assertEqual(rows[0]['PlayFrames'],'408')
        self.assertEqual(b[0].find('.//SimplerFilter/Type/Manual').get('Value'),'1')
        self.assertEqual(b[0].find('.//SimplerFilter/Res/Manual').get('Value'),'0.577')
        pad.find('FilterType').text = '99'
        tree.write(src)
        _,message = build(src,self.root/'unknown')
        self.assertRegex(message, r'\.adg · \(A01 필터 99 \[Cutoff \d+ Reso 32\], 비슷한 Live 필터가 없어서 끔\)$')
        pad.find('FilterType').text = '26'
        tree.write(src)
        path,message = build(src,self.root/'vocal')
        self.assertNotIn('Vocal 1',message)
        with gzip.open(path) as preset:
            racks = [r.find('BranchPresets') for r in ET.parse(preset).iter('GroupDevicePreset')]
        self.assertTrue(any(len(r)==3 and all(b.find('.//AutoFilter') is not None for b in r) for r in racks))
        pad.find('Resonance').text = '0.1'
        tree.write(src)
        path,_ = build(src,self.root/'vocal eq')
        with gzip.open(path) as preset:
            self.assertEqual(sum(1 for _ in ET.parse(preset).iter('Eq8')),1)
        # A moving filter and Vocal 3 are still left out.
        amount = pad.find('FilterEnvAmt')
        amount.text = '0.5'
        tree.write(src)
        self.assertIn(' · (A01 Vocal 1 [',build(src,self.root/'vocal moving')[1])
        amount.text, pad.find('FilterType').text = '0', '28'
        tree.write(src)
        self.assertIn(' · (A01 Vocal 3 [',build(src,self.root/'vocal 3')[1])

    def test_float_wav(self):
        import struct
        from reverse_pcm import read_audio, reverse_pcm
        src, dst = self.src/'float.wav', self.src/'reverse.wav'
        frames = [struct.pack('<ff', n/4, -n/2) for n in range(5)]
        data = b''.join(frames)
        fmt = struct.pack('<HHIIHH', 3, 2, 44100, 352800, 8, 32)
        chunk = lambda k, v: k + struct.pack('<I',len(v)) + v + bytes(len(v)%2)
        body = b'WAVE'+chunk(b'fmt ',fmt)+chunk(b'JUNK',b'odd')+chunk(b'data',data)
        src.write_bytes(b'RIFF'+struct.pack('<I',len(body)-12)+body)
        self.assertEqual(read_audio(src).frames,5)
        reverse_pcm(src,dst)
        meta = read_audio(dst)
        self.assertEqual((meta.tag,meta.bits,meta.frames),(3,32,5))
        self.assertEqual(dst.read_bytes()[meta.offset:],b''.join(reversed(frames)))
        src.write_bytes(src.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError,'길이 불일치'):
            read_audio(src)

    def test_errors(self):
        with self.assertRaises(ValueError):
            build(SG,SG.parent)
        src = self.src/'missing.xpm'
        src.write_bytes(SG.read_bytes())
        with self.assertRaisesRegex(ValueError,'할당된 WAV가 모두 없음'):
            build(src,self.out)
        for wav in SG.parent.glob('*.WAV'):
            (self.src/wav.name).symlink_to(wav)
        src.write_bytes(SG.read_bytes().replace(b'<SliceIndex>128',b'<SliceIndex>127',1))
        with self.assertRaises(Pending):
            build(src,self.out)
        src.write_text('bad')
        with self.assertRaises(ET.ParseError):
            build(src,self.out)
        self.assertFalse(list(self.out.iterdir()))

    def test_nested(self):
        for group in ['Trap','House']:
            folder = self.src/'Drums'/group
            folder.mkdir(parents=True)
            for wav in SG.parent.glob('*.WAV'):
                (folder/wav.name).symlink_to(wav)
            (folder/'Kit.xpm').write_bytes(SG.read_bytes()+b'\n')
        self.assertEqual(run_gui([self.src],self.out),'성공 2    보류 0    실패 0')
        moved = self.root/'moved'
        (self.out/'src').rename(moved)
        self.assertEqual(len([p for p in moved.rglob('*') if p.suffix=='.WAV' and INFO not in p.parts]),16)
        for group in ['Trap','House']:
            rack = moved/'Drums'/group/'Kit.adg'
            with gzip.open(rack) as f:
                refs = ET.parse(f).findall('.//SampleRef/FileRef')
            self.assertEqual(len(refs),16)
            for ref in refs:
                target = (rack.parent/ref.find('RelativePath').get('Value')).resolve(strict=True)
                self.assertEqual(target.parent,moved/'Samples'/'One-Shots'/'Drums')
                self.assertFalse(Path(ref.find('Path').get('Value')).exists())

    def test_gui(self):
        src = self.root/'batch'
        src.mkdir()
        (src/'bad.xpm').write_text('bad')
        (src/'keys.xpm').write_text('<X><Program type="Clip"/></X>')
        self.assertEqual(run_gui([SG,src],self.out),'성공 1    보류 1    실패 1')
        log, = (self.out/'XPM2ADG Logs').glob('*.txt')
        head, body = log.read_text(encoding='utf-8').split('\n\n')
        self.assertIn('결과  성공 1  실패 1  보류 1',head)
        failed, other = body.splitlines()
        self.assertTrue(failed.startswith(f'[실패] {src.name}/bad.xpm · '), failed)
        self.assertEqual(other,'드럼이나 키그룹이 아니라서 넘어감 · Clip 1개')

    def run_job(self, build_kit, kits=4):
        import gui
        QApplication.instance() or QApplication([])
        src = self.root/'many'
        src.mkdir(); self.out.mkdir(exist_ok=True)
        for n in range(kits):
            (src/f'{n}.xpm').write_text('x')
        job = gui.Job([src], self.out, False, -6)
        seen = []
        job.status.connect(seen.append)
        with patch.object(gui, 'build', lambda path, output, **options: build_kit(job, path)):
            job.run()  # in this thread: the signals arrive at once
        log, = (self.out/'XPM2ADG Logs').glob('*.txt')
        return seen, log.read_text(encoding='utf-8')

    def test_cancel_stops_after_the_kit_in_progress(self):
        done = []
        def kit(job, path):
            done.append(path.name)
            if len(done) == 2:
                job.cancel()
            return self.out/'Drums'/path.name, ''
        seen, log = self.run_job(kit)
        self.assertEqual(done, ['0.xpm', '1.xpm'])
        self.assertEqual(seen[-1], '취소함    성공 2    보류 0    실패 0')
        self.assertIn('[취소] 4개 중 2개까지 하고 멈춤', log)

    def test_cancel_during_the_last_kit_is_a_finished_run(self):
        def kit(job, path):
            if path.name == '3.xpm':
                job.cancel()
            return self.out/'Drums'/path.name, ''
        seen, log = self.run_job(kit)
        self.assertEqual(seen[-1], '성공 4    보류 0    실패 0')
        self.assertNotIn('취소', log)

    @unittest.skipUnless(sys.platform == 'darwin', 'caffeinate is part of macOS')
    def test_mac_stays_awake_only_while_converting(self):
        def awake():
            found = subprocess.run(['pgrep', '-f', f'caffeinate -i -m -w {os.getpid()}'], capture_output=True, text=True)
            return found.stdout.split()
        during = []
        def kit(job, path):
            during.append(len(awake()))
            return self.out/'Drums'/path.name, ''
        self.run_job(kit, kits=2)
        self.assertEqual(during, [1, 1])
        self.assertEqual(awake(), [])

    @unittest.skipUnless(sys.platform == 'darwin', 'App Nap is part of macOS')
    def test_no_app_nap_while_converting(self):
        import gui
        calls = []
        class Info:
            def beginActivityWithOptions_reason_(self, options, reason):
                calls.append('begin'); return 'activity'
            def endActivity_(self, activity):
                calls.append(activity)
        with patch('Foundation.NSProcessInfo') as info:
            info.processInfo.return_value = Info()
            self.run_job(lambda job, path: calls.append('kit') or (self.out/'Drums'/path.name, ''), kits=1)
        self.assertEqual(calls, ['begin', 'kit', 'activity'])
        gui.full_speed()()  # the real one

    def test_hidden_mac_files(self):
        # "._name" files come along when a Mac copies a pack to another drive.
        for path in list(SG.parent.iterdir()):
            (self.src/path.name).write_bytes(path.read_bytes())
            (self.src/('._'+path.name)).write_bytes(b'\x00\x05\x16\x07')
        self.assertEqual(run_gui([self.src/SG.name], self.out), '성공 1    보류 0    실패 0')
        import gui
        self.assertEqual([p.name for p in self.src.iterdir() if gui.is_xpm(p)], [SG.name])

    def test_window_in_the_middle(self):
        import gui
        QApplication.instance() or QApplication([])
        area = QApplication.primaryScreen().availableGeometry()
        for size in ((600, 400), (99_999, 99_999)):
            w = gui.QWidget()
            w.resize(*size)
            w.move(-5000, -5000)
            gui.centre(w)
            self.assertTrue(area.contains(w.geometry()))
            self.assertLessEqual((w.geometry().center() - area.center()).manhattanLength(), 2)

    def test_time_left(self):
        import gui
        # Kits of a folder with many samples count for more.
        big, small = self.root/'big', self.root/'small'
        for folder, size in ((big, 8_000_000), (small, 0)):
            folder.mkdir()
            (folder/'a.wav').write_bytes(bytes(size))
        self.assertEqual(gui.kit_work([big/'1.xpm', big/'2.xpm', small/'3.xpm']), [34_000_000, 34_000_000, 30_000_000])
        self.assertEqual([gui.duration(s) for s in (5, 660, 1400, 3500, 3600, 5400, 7500)], ['1분', '11분', '25분', '1시간', '1시간', '1시간 30분', '2시간'])
        clock = iter(range(0, 10_000, 25))
        with patch.object(gui.time, 'monotonic', lambda: next(clock)):
            seen, _ = self.run_job(lambda job, path: (self.out/'Drums'/path.name, ''))
        self.assertIn('계산 중', seen[1])  # half a minute says too little
        shutil.rmtree(self.root/'many')
        shutil.rmtree(self.out/'XPM2ADG Logs')
        clock = iter(range(0, 10_000, 60))
        with patch.object(gui.time, 'monotonic', lambda: next(clock)):
            seen, _ = self.run_job(lambda job, path: (self.out/'Drums'/path.name, ''))
        self.assertIn('폴더 접근' if sys.platform == 'darwin' else '계산 중', seen[0])  # nothing to go by yet
        self.assertEqual([s.split('    ')[1].split(' · ')[0] for s in seen[1:4]], ['약 6분 남음', '약 3분 남음', '약 1분 남음'])

    def test_cancel_button(self):
        app = QApplication.instance() or QApplication([])
        w = Window(QSettings(str(self.root/'t.ini'), QSettings.IniFormat))
        self.assertFalse(w.cancel_btn.isEnabled())
        w.job = type('Stub', (), {'result': None, 'cancel': lambda job: setattr(job, 'cancelled', True), 'isRunning': lambda job: False})()
        w.cancel_btn.setEnabled(True)
        w.cancel_btn.click()
        self.assertTrue(w.job.cancelled)
        self.assertEqual((w.cancel_btn.isEnabled(), w.cancel_btn.text()), (False, '멈추는 중…'))
        w.done()
        self.assertEqual((w.cancel_btn.isEnabled(), w.cancel_btn.text()), (False, '변환 취소'))
        w.close()

    def test_donate_opens_the_page(self):
        import gui
        app = QApplication.instance() or QApplication([])
        w = Window(QSettings(str(self.root/'d.ini'), QSettings.IniFormat))
        with patch.object(gui.QDesktopServices, 'openUrl', return_value=True) as opened:
            w.donate_btn.click()
        self.assertEqual(opened.call_args[0][0].toString(), gui.DONATE)
        self.assertIn('GitHub Issues', w.contact.text())
        self.assertNotIn('@', w.contact.text())  # no mail address in a public app
        with patch.object(gui, 'ISSUES', 'https://github.com/a/b/issues'):
            linked = Window(QSettings(str(self.root/'t2.ini'), QSettings.IniFormat))
        self.assertIn('<a href="https://github.com/a/b/issues">', linked.contact.text())
        w.close()

    def test_vocal_filter(self):
        import vocal
        # The peaks measured in MPC: Vocal 1 at cutoff .5, resonance .43, against the dry sound.
        import cmath, math
        at = lambda hz: cmath.exp(-2j*math.pi*hz/44100)
        for hz, db in ((425,11.2),(1225,4.1),(2475,-.3)):
            self.assertAlmostEqual(vocal.response(26,.5,.43,[at(hz)])[0],db,delta=.15)
        for cutoff, resonance in ((.7,.19),(.85,.08),(.44,.1),(.8,.08),(.1,.2),(1,.2),(.5,0)):
            bands, output, error = vocal.equalizer(cutoff,resonance)
            self.assertLess(error,.35)
            self.assertLessEqual(abs(output),12)
            self.assertTrue(all(30 <= hz <= 20000 and abs(gain) <= 15 and .3 <= q <= 18 for _,hz,gain,q in bands))
        self.assertAlmostEqual(vocal.band_pass_resonance(2.11),.45,places=3)

    def test_empty_program(self):
        import gui
        from engine import Empty
        from runlog import RunLog
        source = self.root/'Pack/Program 001.xpm'
        source.parent.mkdir()
        for kind in ('Drum', 'Keygroup'):
            source.write_text(f'<X><Program type="{kind}"><Volume>.707946</Volume><Pan>.5</Pan><Instruments>'
                              '<Instrument number="1"><Layers><Layer number="1"><SampleName></SampleName></Layer></Layers></Instrument></Instruments></Program></X>')
            with self.assertRaises(Empty):
                gui.build(source, self.root/'empty')
        log = RunLog('1', self.root, self.root)
        self.assertEqual(log.add('넘어감', 'Program 001.xpm', '빈 프로그램', 'Pack'), '')
        self.assertEqual(log.add('실패', 'Program 001.xpm', '이유', 'Pack'), '[실패] Pack/Program 001.xpm · 이유')
        self.assertIn('샘플이 없는 빈 프로그램이라서 넘어감 · 1개', log.summary())

    def test_run_log(self):
        from runlog import RunLog
        from unittest.mock import patch
        app, out = self.root/'app', self.root/'result'
        app.mkdir(); out.mkdir()
        logs = [RunLog('1', out, app) for _ in range(2)]
        self.assertNotEqual(logs[0].path, logs[1].path)
        self.assertEqual(logs[0].path.parent, app/'XPM2ADG Logs')
        note = 'Drums/B.adg · (A14 Vocal 1 [Cutoff 70 Reso 0], 비슷한 Live 필터가 없어서 끔)'
        self.assertEqual(logs[0].add('성공','A.xpm',''),'')
        self.assertEqual(logs[0].path.read_text(encoding='utf-8'),'')
        self.assertEqual(logs[0].summary(),['문제 없음'])
        self.assertEqual(logs[0].add('성공','B.xpm',note),note)
        self.assertEqual(logs[0].add('보류','C.xpm','A01 · 이유'),'[보류] C.xpm · A01 · 이유')
        self.assertEqual(logs[0].path.read_text(encoding='utf-8').splitlines()[0],note)
        text = logs[0].finish().read_text(encoding='utf-8')
        self.assertTrue(text.endswith(f'\n\n{note}\n[보류] C.xpm · A01 · 이유\n'))
        self.assertNotIn('A.xpm',text)
        blocked = app/'blocked'
        blocked.mkdir()
        (blocked/'XPM2ADG Logs').touch()  # no folder can be made here
        self.assertEqual(RunLog('1', out, blocked).path.parent, out/'XPM2ADG Logs')
        with patch('sys.frozen', True, create=True), patch('sys.executable', '/x/Tools/XPM2ADG 1.app/Contents/MacOS/XPM2ADG 1'):
            from runlog import app_folder
            self.assertEqual(app_folder(), Path('/x/Tools').resolve())


if __name__ == '__main__':
    unittest.main()
