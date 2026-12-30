from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from PySide6.QtCore import Qt, QPoint, QPointF, QMimeData
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PySide6.QtTest import QTest

from gui import QApplication, QSettings, QUrl, Window


class Sidebar(TestCase):
    def test_sources(self):
        app = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as temp:
            root = Path(temp)
            win = Window(QSettings(str(root/'prefs.ini'), QSettings.IniFormat))
            self.addCleanup(win.close)
            win.show()
            app.processEvents()
            table = win.source_list
            self.assertTrue(win.empty_list.isVisible())
            paths = [root/f'팩 {i}' for i in range(80)]
            for path in paths:
                path.mkdir()
            with patch('gui.select_expansions', return_value=paths):
                win.folder()
            app.processEvents()
            self.assertEqual(win.source_count.text(), '80개')
            self.assertFalse(win.empty_list.isVisible())
            self.assertGreater(table.verticalScrollBar().maximum(), 0)
            for i, path in enumerate(paths):
                item = table.topLevelItem(i)
                self.assertEqual((item.text(0),item.text(1),item.toolTip(1)),
                                 (str(i+1),path.name,str(path)))
            win.choose([])
            self.assertEqual(table.topLevelItemCount(), 80)
            xpm = root/('X'*140+'.xpm')
            xpm.touch()
            win.output = root
            extra = root/'sub'/paths[0].name
            extra.mkdir(parents=True)
            with patch('gui.select_expansions', return_value=[extra, paths[0],extra]):
                win.folder()
            self.assertEqual(win.sources,paths+[extra])
            def drop(*items):
                data = QMimeData()
                data.setUrls([QUrl.fromLocalFile(str(p)) for p in items])
                args = (Qt.CopyAction | Qt.MoveAction,data,Qt.LeftButton,Qt.NoModifier)
                for cls in (QDragEnterEvent,QDragMoveEvent,QDropEvent):
                    pos = QPointF(20,20) if cls==QDropEvent else QPoint(20,20)
                    event = cls(pos,*args)
                    app.sendEvent(table.viewport(),event)
                    if not event.isAccepted():
                        return False
                    self.assertEqual(event.dropAction(),Qt.CopyAction)
                return True
            self.assertTrue(drop(paths[2],xpm,root/'absent'))
            app.processEvents()
            self.assertEqual(table.topLevelItemCount(), 82)
            self.assertEqual(table.topLevelItem(81).toolTip(1), str(xpm))
            self.assertEqual(win.sources, paths+[extra,xpm])
            self.assertIn('폴더와 XPM',win.source_title.text())
            win.resize(800,580)
            app.processEvents()
            self.assertLess(win.start.mapTo(win,win.start.rect().topRight()).x(),
                            table.mapTo(win,table.rect().topLeft()).x())
            for i in (0,3,81):
                table.topLevelItem(i).setSelected(True)
            win.remove_btn.click()
            self.assertEqual(win.sources,paths[1:3]+paths[4:]+[extra])
            self.assertTrue(xpm.exists() and paths[0].exists() and paths[3].exists())
            self.assertEqual(table.topLevelItem(2).text(0),'3')
            self.assertFalse(win.remove_btn.isEnabled())
            win.settings.setEnabled(False)
            self.assertFalse(drop(paths[0]))
            win.settings.setEnabled(True)
            table.selectAll()
            QTest.keyClick(table, Qt.Key_Backspace)
            self.assertEqual(win.sources,[])
            self.assertTrue(win.empty_list.isVisible())
            self.assertFalse(win.start.isEnabled())
            self.assertEqual(win.source_count.text(),'0개')
            self.assertTrue(drop(paths[0]))
            self.assertEqual(win.sources,[paths[0]])
            self.assertTrue(win.start.isEnabled())
            win.choose([xpm])
            table.topLevelItem(0).setSelected(True)
            QTest.keyClick(table,Qt.Key_Delete)
            self.assertEqual(win.sources,[xpm])
            self.assertEqual(table.topLevelItemCount(),1)
            self.assertIn('XPM',win.source_title.text())
            win.close()
