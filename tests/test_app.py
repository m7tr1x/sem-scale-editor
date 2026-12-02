import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image
from PySide6.QtCore import QEventLoop, QPoint, QPointF, Qt, QTimer
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from app import MainWindow, STYLE


class AppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setStyle("Fusion")
        cls.app.setStyleSheet(STYLE)

    def wait_for_export(self, window):
        loop = QEventLoop()
        worker = window.worker
        self.assertIsNotNone(worker)
        worker.finished.connect(loop.quit)
        timeout = QTimer()
        timeout.setSingleShot(True)
        timeout.timeout.connect(loop.quit)
        timeout.start(10000)
        loop.exec()
        timeout.stop()
        if window.worker is not None:
            worker.wait()
            self.app.processEvents()
            self.fail("Экспорт не завершился за 10 секунд.")

    def test_manual_pixel_selection_and_export(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "снимок.tif"
            Image.new("L", (1024, 768), 185).save(source)
            window = MainWindow()
            self.addCleanup(window.close)
            window.resize(920, 640)
            window.show()
            window.set_files([source], root, False)
            self.assertFalse(window.save_button.isEnabled())
            window.manual_button.click()

            def pick(x, y):
                point = window.before.mapFromScene(QPointF(x, y))
                self.assertTrue(window.before.viewport().rect().contains(point))
                QTest.mouseClick(window.before.viewport(), Qt.MouseButton.LeftButton, pos=point)

            window.start_picking("length")
            pick(23, 736)
            pick(363, 736)
            self.assertEqual(window.manual_bar_pixels, 340)
            window.start_picking("crop")
            pick(140, 691)
            self.assertEqual(window.manual_crop_y, 691)
            self.assertEqual(window.before.crop_guide.line().y1(), 691)

            window.value_field.setText("100")
            window.apply_correction()
            self.assertTrue(window.save_button.isEnabled())
            self.assertTrue(window.manual_panel.isHidden())
            self.assertIsNone(window.before.crop_guide)
            self.app.processEvents()
            self.assertFalse(window.fit_button.isVisible())
            for preview in (window.before, window.after):
                center = preview.viewport().rect().center()
                event = QWheelEvent(
                    QPointF(center), QPointF(preview.viewport().mapToGlobal(center)),
                    QPoint(), QPoint(0, 120), Qt.MouseButton.NoButton,
                    Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
                )
                before = preview.transform().m11()
                self.app.sendEvent(preview.viewport(), event)
                self.assertGreater(preview.transform().m11(), before)
                self.assertTrue(window.fit_button.isVisible())
                window.fit_button.click()
                self.app.processEvents()
                self.assertAlmostEqual(preview.transform().m11(), before)
                self.assertFalse(window.fit_button.isVisible())
            with patch("app.QFileDialog.getExistingDirectory", return_value=str(root / "результат")) as chooser:
                window.save_button.click()
            chooser.assert_called_once()

            self.wait_for_export(window)

            jpeg_path = root / "результат" / "снимок.jpg"
            self.assertEqual(window.totals["saved"], 1)
            with Image.open(jpeg_path) as jpeg:
                self.assertEqual(jpeg.size, (1024, 691))
                self.assertEqual(jpeg.info["dpi"], (300, 300))

            second_folder = root / "другой результат"
            with patch("app.QFileDialog.getExistingDirectory", side_effect=("", str(second_folder))) as chooser:
                window.save_button.click()
                self.assertIsNone(window.worker)
                self.assertEqual(window.destination, jpeg_path.parent)
                window.save_button.click()
                self.wait_for_export(window)
            self.assertEqual(chooser.call_count, 2)
            self.assertTrue((second_folder / jpeg_path.name).is_file())

    def test_folder_controls_and_journal_appear_when_needed(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "снимок.tif"
            Image.new("L", (1024, 768), 185).save(source)
            window = MainWindow()
            self.addCleanup(window.close)
            window.show()
            self.assertFalse(window.split.isVisible())
            self.assertFalse(any(
                button.text() == "Папка сохранения" for button in window.findChildren(QPushButton)
            ))

            window.set_files([source], root, True)
            self.assertTrue(window.sidebar.isVisible())
            self.assertTrue(window.batch_button.isVisible())
            self.assertFalse(window.log_button.isVisible())
            with patch(
                "app.QFileDialog.getExistingDirectory", side_effect=(str(root / "результат"), ""),
            ) as chooser:
                window.batch_button.click()
                self.wait_for_export(window)
                self.assertEqual(window.totals["review"], 1)
                window.batch_button.click()
                self.assertIsNone(window.worker)
            self.assertEqual(chooser.call_count, 2)
            self.assertTrue(window.log_button.isVisible())
            window.log_button.click()
            self.assertTrue(window.journal.isVisible())

            window.set_files([source], root, False)
            self.assertFalse(window.sidebar.isVisible())
            self.assertFalse(window.batch_button.isVisible())
            self.assertFalse(window.log_button.isVisible())
            self.assertFalse(window.journal.isVisible())


if __name__ == "__main__":
    unittest.main()
