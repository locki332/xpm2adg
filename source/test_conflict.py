import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QTimer, QEventLoop
from gui import QApplication, Window, ConflictDialog
from engine import build, digest_file
from test_gui import SG


class ConflictTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.out = home/'output'
        self.src = home/'input'
        self.src.mkdir()
        for sample in SG.parent.glob('*.WAV'):
            (self.src/sample.name).symlink_to(sample)
        self.paths = [self.src/(name+'.xpm') for name in ['One','Two','Three']]
        for path in self.paths:
            path.write_bytes(SG.read_bytes()+b'\n')
        for path in self.paths[:2]:
            build(path,self.out)
        self.one = self.out/'Drums/One.adg'
        self.two = self.out/'Drums/Two.adg'

    def batch(self, answers, paths=None):
        window = Window()
        window.show()
        window.output = self.out
        window.choose(paths or self.paths)
        window.level.setValue(-15)
        seen = []
        loop = QEventLoop()
        timer = QTimer()
        def choose():
            box = self.app.activeModalWidget()
            if not isinstance(box, ConflictDialog):
                return
            i = len(seen)
            seen.append(box.skip.isDefault() and not box.all.isChecked())
            overwrite, all_items = answers[i] if i < len(answers) else (False,False)
            box.all.setChecked(all_items)
            (box.replace if overwrite else box.skip).click()
        timer.timeout.connect(choose)
        timer.start(20)
        window.start.click()
        window.job.finished.connect(loop.quit)
        loop.exec()
        timer.stop()
        status = window.status.text()
        print(status, flush=True)
        window.close()
        self.assertEqual(seen,[True]*len(answers))
        return status

    def test_individual(self):
        one,two = digest_file(self.one), digest_file(self.two)
        result = self.batch([(False,False),(True,False)])
        self.assertIn('건너뜀 1',result)
        self.assertEqual(digest_file(self.one),one)
        self.assertNotEqual(digest_file(self.two),two)
        self.assertTrue((self.out/'Drums/Three.adg').exists())

    def test_skip_all_then_replace_all(self):
        before = self.files()
        self.assertIn('건너뜀 2', self.batch([(False,True)]))
        self.assertTrue(all(self.files()[p]==v for p,v in before.items()))
        self.assertTrue((self.out/'Drums/Three.adg').exists())
        self.assertIn('성공 3', self.batch([(True,True)]))
        for adg in (self.one,self.two):
            self.assertNotEqual(before[adg],digest_file(adg))

    def files(self):
        return {p:digest_file(p) for p in self.out.rglob('*') if p.is_file()}

    def test_rollback_and_extra(self):
        extra = self.out/'Samples/One-Shots/Drums/keep.txt'
        extra.write_text('keep')
        before = self.files()
        import os
        link = os.link
        def fail(src,dst):
            if dst == self.one:
                raise RuntimeError('simulated failure')
            return link(src,dst)
        with patch('layout.os.link',side_effect=fail), self.assertRaises(RuntimeError):
            build(self.paths[0],self.out,level=-14,on_conflict=lambda *_:True)
        self.assertEqual(self.files(),before)
        self.assertFalse(list(self.out.glob('.xpm2adg*')))
        build(self.paths[0],self.out,level=-14,on_conflict=lambda *_:True)
        self.assertEqual(extra.read_text(),'keep')

    def test_link(self):
        link = self.out/'Samples/One-Shots/Drums/link.wav'
        link.symlink_to(self.one)
        with self.assertRaisesRegex(FileExistsError,'링크'):
            build(self.paths[0],self.out,on_conflict=lambda *_:True)
        self.assertTrue(link.is_symlink())

if __name__ == '__main__':
    unittest.main()
