import ast
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QWidget

import gui
import lang


def korean_texts():
    """Every Korean text in the app's code, with {} for the values of f-strings."""
    for path in sorted(Path(__file__).parent.glob('*.py')):
        if path.name.startswith(('test_', 'check_', 'prepare')) or path.name == 'lang.py':
            continue
        tree = ast.parse(path.read_text(encoding='utf-8'))
        parts = {id(value) for node in ast.walk(tree) if isinstance(node, ast.JoinedStr) for value in node.values}
        for node in ast.walk(tree):
            if id(node) in parts:
                continue
            if isinstance(node, ast.JoinedStr):
                text = ''.join(value.value if isinstance(value, ast.Constant) else '{}' for value in node.values)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            else:
                continue
            if re.search('[가-힣]', text):
                yield path.name, text


class Language(unittest.TestCase):
    def tearDown(self):
        lang.use('ko')

    def test_everything_is_translated(self):
        # Names of the languages stay as they are; the CSV texts are not shown.
        missing = {(name, text) for name, text in korean_texts() if text not in lang.EN and text != '한국어'}
        self.assertEqual(missing, set())
        for text in lang.EN.values():
            self.assertNotRegex(text, '[가-힣]')

    def test_values_keep_their_place(self):
        for text, english in lang.EN.items():
            count = text.count('{}')
            self.assertEqual(len(re.findall(r'\{\d?\}', english)), count, text)
        lang.use('en')
        self.assertEqual(lang.tr('A01 레이어 1 · 구간 오류 Slice 5~9 / 3프레임'), 'A01 레이어 1 · Wrong region: Slice 5-9 of 3 frames')
        self.assertEqual(lang.tr('7개 중 3개까지 하고 멈춤'), 'Stopped after 3 of 7')
        self.assertEqual(lang.tr('Clip 56개'), '56 Clip')
        self.assertEqual(lang.tr(' 외 3개'), ' and 3 more')
        self.assertEqual(lang.tr('약 1 h 10 min 남음'), 'about 1 h 10 min left')
        self.assertEqual(lang.tr('K001 · LFO 종류 9 · Sync 3 미지원'), 'K001 · LFO type 9 with Sync 3 is not supported')
        self.assertEqual(lang.tr('Kick.wav'), 'Kick.wav')

    def test_korean_stays(self):
        lang.use('ko')
        self.assertEqual(lang.tr('변환 시작'), '변환 시작')

    def test_english_window(self):
        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            preferences = QSettings(folder + '/p.ini', QSettings.IniFormat)
            lang.use('en')
            window = gui.Window(preferences)
            window.output = Path(folder)
            window.choose([Path(folder)])
            for widget in window.findChildren(QWidget):
                for text in (getattr(widget, 'text', str)(), widget.toolTip(), widget.accessibleName()):
                    if widget is not window.language_btn:
                        self.assertNotRegex(text, '[가-힣]')
            window.level.setValue(-9)
            window.switch_language()
            new = app.window
            self.assertEqual((lang.language, new.start.text(), new.sources, new.level.value()), ('ko', '변환 시작', window.sources, -9))
            self.assertEqual(gui.first_language(preferences), 'ko')
            new.close()

    @unittest.skipUnless(sys.platform == 'darwin', 'reads the macOS setting')
    def test_first_language_follows_the_mac(self):
        with tempfile.TemporaryDirectory() as folder:
            empty = QSettings(folder + '/p.ini', QSettings.IniFormat)
            for languages, expected in ((['ko-KR', 'en-US'], 'ko'), (['en-US', 'ko-KR'], 'en'), (['de-DE'], 'en')):
                with patch('Foundation.NSLocale') as locale:
                    locale.preferredLanguages.return_value = languages
                    self.assertEqual(gui.first_language(empty), expected)


if __name__ == '__main__':
    unittest.main()
